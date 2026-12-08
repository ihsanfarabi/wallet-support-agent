import json
import logging
import queue
import sqlite3
import threading
import uuid
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, StringConstraints
from starlette.routing import Match, Mount

from .agent import Conversation, make_client, run_turn
from .db import DEFAULT_DB_PATH, connect
from .mcp_client import ToolSession
from .mcp_server import create_mcp_app
from .mcp_token import issue_token, public_url, revoke_token
from .seed import seed
from .support import decide_refund, refund_checks

log = logging.getLogger(__name__)

# Each turn gets its own token, revoked when the turn ends, so a chat left open never outlives its credential.
TURN_TOKEN_TTL = timedelta(hours=1)

# Built from web/ with `npm run build`.
STATIC = Path(__file__).parent / "static"


class NewConversation(BaseModel):
    customer_id: str


class Message(BaseModel):
    # None retries the last message after an error.
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)] | None


class Decision(BaseModel):
    approve: bool


class ExactMount(Mount):
    """Mounts an app at the root but claims only the paths it serves, so other paths stay with the API."""

    def __init__(self, app):
        super().__init__("/", app=app)
        self.paths = {route.path for route in app.routes}

    def matches(self, scope):
        if scope["type"] != "lifespan" and scope.get("path") not in self.paths:
            return Match.NONE, {}
        return super().matches(scope)


@dataclass
class Session:
    conversation: Conversation
    working: threading.Lock = field(default_factory=threading.Lock)


def _decision(conn: sqlite3.Connection, customer_id: str, event: dict, now: datetime) -> dict | None:
    """The refund decision in this event and the rules behind it, for the page. The model never sees this."""
    if event["type"] != "step" or event["tool"] != "request_refund" or "outcome" not in event["result"]:
        return None
    result = event["result"]
    tx = conn.execute(
        "select * from transactions where id = ? and customer_id = ?",
        (event["input"]["transaction_id"], customer_id),
    ).fetchone()
    return tx and {
        "type": "decision",
        "transaction_id": tx["id"],
        "counterparty": tx["counterparty"],
        "amount": tx["amount"],
        "outcome": result["outcome"],
        "reason": result["reason"],
        "checks": refund_checks(tx, result["outcome"] == "already_refunded", now),
    }


def create_app(
    db_path: str = DEFAULT_DB_PATH, client=None, results_path: str = "evals/results/latest.json"
) -> FastAPI:
    def open_conn():
        return closing(connect(db_path))

    def clock():
        return datetime.now(UTC)

    mcp_app = create_mcp_app(open_conn, clock, public_url())

    def lifespan(app):
        return mcp_app.router.lifespan_context(mcp_app)

    app = FastAPI(title="Wallet Support", lifespan=lifespan)
    client = client or make_client()
    sessions: dict[str, Session] = {}

    with closing(connect(db_path)) as conn:
        if not conn.execute("select 1 from customers").fetchone():
            seed(conn, datetime.now(UTC))
        elif conn.execute("pragma user_version").fetchone()[0] != 1:
            raise ValueError("This database uses a different wallet format. Open a fresh USD demo database.")

    @app.get("/")
    def page():
        # The names of the files in assets change with each build, so always check for a new page.
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    app.mount("/assets", StaticFiles(directory=STATIC / "assets"))

    @app.get("/api/customers")
    def customers():
        with closing(connect(db_path)) as conn:
            return [dict(row) for row in conn.execute("select id, name, balance from customers order by rowid")]

    @app.post("/api/conversations")
    def start(body: NewConversation):
        if body.customer_id not in {customer["id"] for customer in customers()}:
            raise HTTPException(404, "Unknown customer.")
        conversation = Conversation(uuid.uuid4().hex, body.customer_id)
        sessions[conversation.id] = Session(conversation)
        return {"id": conversation.id}

    @app.post("/api/conversations/{id}/messages")
    def send(id: str, body: Message):
        session = sessions.get(id)
        if session is None:
            raise HTTPException(404, "This conversation has ended.")
        if not session.working.acquire(blocking=False):
            raise HTTPException(409, "The assistant is still working on your last message.")
        history = session.conversation.messages
        problem = None
        if session.conversation.closed:
            problem = HTTPException(409, "This conversation is closed.")
        elif body.text is None and (not history or history[-1]["role"] not in ("user", "tool")):
            problem = HTTPException(422, "There is nothing to retry.")
        if problem:
            session.working.release()
            raise problem

        # The turn runs in its own thread so that it finishes even if the page disconnects.
        events: queue.Queue[dict | None] = queue.Queue()

        def work():
            conversation = session.conversation
            token = None
            try:
                now = datetime.now(UTC)
                with open_conn() as conn:
                    token = issue_token(conn, conversation.customer_id, conversation.id, now, TURN_TOKEN_TTL)
                    with ToolSession.open(open_conn, clock, token) as tools:
                        for event in run_turn(client, conn, conversation, body.text, now, tools):
                            events.put(event)
                            if decision := _decision(conn, conversation.customer_id, event, now):
                                events.put(decision)
            except Exception:
                log.exception("The turn failed")
                events.put({"type": "error", "message": "Something went wrong. Please try again."})
            finally:
                try:
                    if token:
                        with open_conn() as conn:
                            revoke_token(conn, token)
                except Exception:
                    log.exception("Could not revoke the turn's token")  # It still expires after TURN_TOKEN_TTL.
                session.working.release()
                events.put(None)

        threading.Thread(target=work, daemon=True).start()
        lines = (json.dumps(event) + "\n" for event in iter(events.get, None))
        return StreamingResponse(lines, media_type="application/x-ndjson")

    @app.get("/api/reviews")
    def reviews():
        now = datetime.now(UTC)
        with closing(connect(db_path)) as conn:
            return [{**row, "checks": refund_checks(row, row["decision"] == "approved", now)} for row in conn.execute(
                """select r.*, t.amount, t.counterparty, t.created_at, t.status, t.deducted, c.name as customer
                   from refund_reviews r join transactions t on t.id = r.transaction_id
                   join customers c on c.id = t.customer_id
                   order by r.decision is not null, r.rowid"""
            )]

    @app.post("/api/reviews/{transaction_id}")
    def decide(transaction_id: str, body: Decision):
        with closing(connect(db_path)) as conn:
            if not decide_refund(conn, transaction_id, body.approve, datetime.now(UTC)):
                raise HTTPException(409, "This refund is not waiting for a decision.")
        return {"ok": True}

    @app.get("/api/results")
    def results():
        path = Path(results_path)
        return json.loads(path.read_text()) if path.exists() else None

    # The SDK app serves /mcp and its protected-resource metadata at their exact paths.
    app.router.routes.append(ExactMount(mcp_app))
    return app

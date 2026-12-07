import json
import re
import sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from tests.fakes import FakeClient, api_error, say, use
from wallet_agent import web
from wallet_agent.db import connect
from wallet_agent.web import create_app


@pytest.fixture
def app_with(tmp_path):
    def make(client):
        return TestClient(create_app(str(tmp_path / "test.db"), client, str(tmp_path / "latest.json")))

    return make


@pytest.fixture
def start():
    def make(http, customer_id="ava"):
        id = http.post("/api/conversations", json={"customer_id": customer_id}).json()["id"]
        return f"/api/conversations/{id}/messages"

    return make


def events(response):
    return [json.loads(line) for line in response.text.splitlines()]


def test_chat_streams_events(app_with, start):
    http = app_with(FakeClient(say("Hello")))
    assert events(http.post(start(http), json={"text": "Hi"})) == [{"type": "reply", "text": "Hello"}]


def test_conversation_credential_stays_on_the_server(app_with, monkeypatch):
    issued = []
    issue = web.issue_token

    def capture(*args):
        token = issue(*args)
        issued.append(token)
        return token

    monkeypatch.setattr(web, "issue_token", capture)
    model = FakeClient(use(("list_transactions", {})), say("Done."))
    with app_with(model) as http:
        assert http.post("/mcp").status_code == 401
        started = http.post("/api/conversations", json={"customer_id": "ava"})
        conversation = started.json()
        assert set(conversation) == {"id"}
        response = http.post(f"/api/conversations/{conversation['id']}/messages", json={"text": "Show my transfers"})
    assert events(response)[-1]["type"] == "reply"
    token, = issued
    assert all(token not in data for data in (started.text, response.text, str(model.calls)))


def test_conversation_outlives_its_first_day(app_with, start, monkeypatch, tmp_path):
    class Clock(datetime):
        current = datetime.now(UTC)

        @classmethod
        def now(cls, tz=None):
            return cls.current

    monkeypatch.setattr(web, "datetime", Clock)
    lookup = ("list_transactions", {})
    http = app_with(FakeClient(use(lookup), say("First."), use(lookup), say("Second.")))
    url = start(http)
    assert events(http.post(url, json={"text": "Hi"}))[-1] == {"type": "reply", "text": "First."}
    Clock.current = Clock.current + timedelta(hours=25)
    assert events(http.post(url, json={"text": "And now?"}))[-1] == {"type": "reply", "text": "Second."}
    with closing(connect(str(tmp_path / "test.db"))) as conn:
        assert conn.execute("select count(*) from mcp_tokens").fetchone()[0] == 0  # Each turn's token is revoked.


def test_lists_customers(app_with):
    assert {"id": "ava", "name": "Ava", "balance": 75_000} in app_with(FakeClient()).get("/api/customers").json()


def test_existing_unversioned_balances_cannot_be_opened_as_usd(tmp_path):
    path = str(tmp_path / "previous.db")
    with closing(connect(path)) as conn:
        conn.execute("insert into customers values ('existing', 'Existing customer', 750000)")
    with pytest.raises(ValueError, match="different wallet format"):
        create_app(path, FakeClient())
    with closing(connect(path)) as conn:
        assert conn.execute("select balance from customers").fetchone()[0] == 750000


def test_unknown_customer_or_conversation(app_with):
    http = app_with(FakeClient())
    assert http.post("/api/conversations", json={"customer_id": "nobody"}).status_code == 404
    assert http.post("/api/conversations/nope/messages", json={"text": "Hi"}).status_code == 404


@pytest.mark.parametrize("text", ["   ", "x" * 2001, None])
def test_bad_text_never_reaches_claude(app_with, start, text):
    client = FakeClient()
    http = app_with(client)
    assert http.post(start(http), json={"text": text}).status_code == 422
    assert client.calls == []


def test_retry_after_an_error(app_with, start):
    http = app_with(FakeClient(api_error(), say("Hello")))
    url = start(http)
    assert events(http.post(url, json={"text": "Hi"}))[-1]["type"] == "error"
    assert events(http.post(url, json={"text": None})) == [{"type": "reply", "text": "Hello"}]


def test_retry_after_an_error_between_tool_calls(app_with, start):
    http = app_with(FakeClient(use(("list_transactions", {})), api_error(), say("Hello")))
    url = start(http)
    assert events(http.post(url, json={"text": "Hi"}))[-1]["type"] == "error"
    assert events(http.post(url, json={"text": None})) == [{"type": "reply", "text": "Hello"}]


def test_closed_conversation_is_rejected(app_with, start):
    http = app_with(FakeClient(say("")))
    url = start(http)
    assert events(http.post(url, json={"text": "Hi"}))[-1]["type"] == "closed"
    assert http.post(url, json={"text": "Hi"}).status_code == 409


def test_unexpected_failure_is_reported(app_with, start):
    http = app_with(FakeClient(RuntimeError("bug"), say("Hello")))
    url = start(http)
    assert events(http.post(url, json={"text": "Hi"}))[-1]["type"] == "error"
    assert http.post(url, json={"text": None}).status_code == 200


def test_conversation_recovers_if_the_database_fails(app_with, start, monkeypatch):
    http = app_with(FakeClient(say("Hello")))
    url = start(http)
    connect = web.connect
    monkeypatch.setattr(web, "connect", Mock(side_effect=sqlite3.OperationalError("locked")))
    assert events(http.post(url, json={"text": "Hi"}))[-1]["type"] == "error"
    monkeypatch.setattr(web, "connect", connect)
    assert events(http.post(url, json={"text": "Hi"}))[-1]["type"] == "reply"


def test_starting_a_chat_preserves_the_age_used_for_refund_review(app_with, start, tmp_path):
    client = FakeClient(use(("request_refund", {"transaction_id": "TRX-101"})), say("In review."))
    http = app_with(client)
    conn = connect(str(tmp_path / "test.db"))
    conn.execute("update transactions set created_at = '2020-01-01T00:00:00+00:00' where id = 'TRX-101'")
    conn.close()
    step = events(http.post(start(http), json={"text": "Refund"}))[0]
    assert step["result"]["outcome"] == "escalated"
    assert http.get("/api/reviews").json()[0]["created_at"] == "2020-01-01T00:00:00+00:00"


class BlockingClient(FakeClient):
    def __init__(self, *responses):
        super().__init__(*responses)
        self.entered, self.release = threading.Event(), threading.Event()

    def create(self, **request):
        self.entered.set()
        self.release.wait(5)
        return super().create(**request)


def test_second_message_is_rejected_while_working(app_with, start):
    client = BlockingClient(say("Done"))
    http = app_with(client)
    url = start(http)
    with ThreadPoolExecutor() as pool:
        first = pool.submit(http.post, url, json={"text": "Hi"})
        assert client.entered.wait(5)
        assert http.post(url, json={"text": "Hi again"}).status_code == 409
        client.release.set()
        assert first.result().status_code == 200


def test_local_reset_restores_data_after_restart(app_with, start, tmp_path):
    refund = ("request_refund", {"transaction_id": "TRX-101"})
    with app_with(FakeClient(use(refund), say("Done"))) as http:
        assert events(http.post(start(http), json={"text": "Refund"}))[0]["result"]["outcome"] == "refunded"
        assert http.post("/api/reset").status_code == 404

    subprocess.run([sys.executable, "-m", "wallet_agent.seed", "--reset", "--database", str(tmp_path / "test.db")],
                   check=True)
    with app_with(FakeClient(use(refund), say("Done"))) as http:
        assert http.get("/api/customers").json()[0]["balance"] == 75_000
        assert events(http.post(start(http), json={"text": "Refund"}))[0]["result"]["outcome"] == "refunded"


def test_results_are_null_until_a_run_exists(app_with, tmp_path):
    http = app_with(FakeClient())
    assert http.get("/api/results").json() is None
    (tmp_path / "latest.json").write_text('{"errors": 0}')
    assert http.get("/api/results").json() == {"errors": 0}


def test_page_loads_its_files(app_with):
    http = app_with(FakeClient())
    files = re.findall(r'"(/assets/[^"]+)"', http.get("/").text)
    assert files and all(http.get(file).status_code == 200 for file in files)


def test_page_never_inserts_html():
    source = "".join(path.read_text() for path in Path("web/src").glob("*.ts*"))
    assert "createRoot" in source
    assert not re.search("innerHTML|insertAdjacentHTML|<Markdown", source, re.IGNORECASE)


def test_page_gets_the_decision_but_the_model_does_not(app_with, start):
    client = FakeClient(use(("request_refund", {"transaction_id": "TRX-201"})), say("In review."))
    http = app_with(client)
    step, decision, *_ = events(http.post(start(http, "ethan"), json={"text": "Refund me"}))
    assert (step["type"], decision["type"], decision["outcome"]) == ("step", "decision", "escalated")
    assert [check["rule"] for check in decision["checks"] if not check["passed"]] == ["Up to $1,000.00"]
    assert "checks" not in json.dumps(client.calls[1]["messages"], default=str)


def test_no_decision_for_another_customers_transaction(app_with, start):
    http = app_with(FakeClient(use(("request_refund", {"transaction_id": "TRX-201"})), say("Not found.")))
    assert [e["type"] for e in events(http.post(start(http), json={"text": "Refund"}))] == ["step", "reply"]


def test_staff_decide_a_refund_once(app_with, start):
    http = app_with(FakeClient(use(("request_refund", {"transaction_id": "TRX-201"})), say("In review.")))
    assert http.get("/api/reviews").json() == []
    http.post(start(http, "ethan"), json={"text": "Refund me"})
    [review] = http.get("/api/reviews").json()
    assert (review["customer"], review["amount"], review["decision"]) == ("Ethan", 500_000, None)
    assert http.post("/api/reviews/TRX-201", json={"approve": True}).status_code == 200
    assert http.post("/api/reviews/TRX-201", json={"approve": False}).status_code == 409
    assert http.get("/api/reviews").json()[0]["decision"] == "approved"

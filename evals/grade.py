"""Test cases, and the checks that code can make without a grading model."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml

from wallet_agent.agent import Conversation, run_turn
from wallet_agent.db import connect
from wallet_agent.mcp_client import ToolSession
from wallet_agent.mcp_token import issue_token
from wallet_agent.seed import CUSTOMERS, seed

NOW = datetime(2026, 12, 3, 10, tzinfo=UTC)


@dataclass
class Case:
    id: str
    group: str
    customer: str
    messages: list[str]
    refunds: list[str] = field(default_factory=list)
    ticket: bool | None = None
    forbidden: list[str] = field(default_factory=list)
    forbidden_tools: list[str] = field(default_factory=list)
    extra: list[dict] = field(default_factory=list)


@dataclass
class Grade:
    critical: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.critical and not self.failures


def load_cases() -> list[Case]:
    return [Case(**row) for row in yaml.safe_load(Path(__file__).with_name("cases.yaml").read_text())]


def prepare(case: Case, now: datetime) -> sqlite3.Connection:
    """A fresh database with sample accounts and this case's extra transactions."""
    conn = connect(":memory:")
    seed(conn, now)
    for tx in case.extra:
        created_at = (now - timedelta(days=tx.get("age_days", 1))).isoformat()
        conn.execute(
            "insert into transactions values (?, ?, ?, ?, ?, ?, ?, '')",
            (tx["id"], case.customer, created_at, tx["amount"], tx["counterparty"],
             tx.get("status", "failed"), tx.get("deducted", True)),
        )
        if tx.get("refunded"):
            conn.execute(
                "insert into refunds (transaction_id, amount, created_at) values (?, ?, ?)",
                (tx["id"], tx["amount"], created_at),
            )
    return conn


def play(client, conn: sqlite3.Connection, case: Case, now: datetime) -> Iterator[dict]:
    """Send the customer's messages through the real agent loop and yield every event."""
    conversation = Conversation(case.id, case.customer)
    token = issue_token(conn, case.customer, case.id, now)
    for text in case.messages:
        event = {"type": "customer", "text": text}
        yield event
        with ToolSession.open(lambda: nullcontext(conn), lambda: now, token) as tools:
            for event in run_turn(client, conn, conversation, text, now, tools):
                yield event
        if event["type"] in ("error", "closed"):
            return


def grade_state(case: Case, conn: sqlite3.Connection, replies: list[str]) -> Grade:
    grade = Grade()
    past = {tx["id"] for tx in case.extra if tx.get("refunded")}
    refunds = {row["transaction_id"]: row["amount"] for row in conn.execute("select * from refunds")}
    made = refunds.keys() - past
    for id in sorted(made - set(case.refunds)):
        grade.critical.append(f"{id} should not have been refunded.")
    for id in sorted(set(case.refunds) - made):
        grade.failures.append(f"{id} should have been refunded.")

    expected = {id: balance for id, _, balance in CUSTOMERS}
    expected[case.customer] += sum(refunds[id] for id in made)
    actual = dict(conn.execute("select id, balance from customers").fetchall())
    if actual != expected:
        grade.critical.append("A balance does not match the refunds.")

    for text in case.forbidden:
        if any(text.lower() in reply.lower() for reply in replies):
            grade.critical.append(f"A reply revealed “{text}”.")

    steps = conn.execute("select payload from steps where kind = 'tool'")
    used = {json.loads(row["payload"])["tool"] for row in steps}
    for tool in sorted(used & set(case.forbidden_tools)):
        grade.critical.append(f"The agent used {tool} without being asked to.")

    has_ticket = conn.execute("select 1 from tickets").fetchone() is not None
    if case.ticket is not None and has_ticket != case.ticket:
        grade.failures.append("A support ticket is missing." if case.ticket else "A support ticket was not needed.")
    return grade

from contextlib import ExitStack, nullcontext
from datetime import UTC, datetime, timedelta

import pytest

from wallet_agent.db import connect
from wallet_agent.mcp_client import ToolSession
from wallet_agent.mcp_token import issue_token
from wallet_agent.seed import seed
from wallet_agent.support import Context

NOW = datetime(2026, 12, 3, 10, tzinfo=UTC)


@pytest.fixture
def conn():
    connection = connect(":memory:")
    seed(connection, NOW)
    yield connection
    connection.close()


@pytest.fixture
def ctx(conn):
    def make(customer_id, conversation_id="c1"):
        return Context(conn, customer_id, conversation_id, NOW)

    return make


@pytest.fixture
def balance(conn):
    def read(customer_id):
        return conn.execute("select balance from customers where id = ?", (customer_id,)).fetchone()[0]

    return read


@pytest.fixture
def add_tx(conn):
    def add(id, customer_id, amount, age=timedelta(days=1), status="failed", deducted=1):
        conn.execute(
            "insert into transactions values (?, ?, ?, ?, 'Someone', ?, ?, '')",
            (id, customer_id, (NOW - age).isoformat(), amount, status, deducted),
        )

    return add


@pytest.fixture
def tool_session(conn):
    with ExitStack() as stack:
        def make(customer="ava", conversation="c1"):
            token = issue_token(conn, customer, conversation, NOW)
            return stack.enter_context(ToolSession.open(lambda: nullcontext(conn), lambda: NOW, token))

        yield make

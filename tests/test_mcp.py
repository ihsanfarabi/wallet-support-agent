from contextlib import closing, nullcontext
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from evals.grade import grade_state, play, prepare
from tests.conftest import NOW
from tests.fakes import FakeClient, case, say, use
from wallet_agent.mcp_server import create_mcp_app
from wallet_agent.mcp_token import RESOURCE_URL, issue_token, token_hash
from wallet_agent.tools import TOOLS


@pytest.mark.parametrize("kind,status", [("missing", 401), ("unknown", 401), ("expired", 401),
                                         ("revoked", 401), ("wrong_scope", 403)])
def test_http_requires_valid_wallet_token(conn, kind, status):
    ttl = timedelta(0) if kind == "expired" else timedelta(hours=1)
    token = issue_token(conn, "ava", "chat", NOW, ttl)
    assert conn.execute("select token_hash from mcp_tokens").fetchone()[0] == token_hash(token)
    if kind == "revoked":
        conn.execute("delete from mcp_tokens")
    elif kind == "wrong_scope":
        conn.execute("update mcp_tokens set scopes = 'other'")
    elif kind == "unknown":
        token = "unknown"
    headers = {} if kind == "missing" else {"Authorization": f"Bearer {token}"}
    with TestClient(create_mcp_app(lambda: nullcontext(conn), lambda: NOW)) as http:
        response = http.post(RESOURCE_URL, headers=headers)
    assert response.status_code == status
    assert response.headers["WWW-Authenticate"].startswith("Bearer ")


def test_wallet_tool_definitions_match(tool_session):
    assert tool_session().definitions == TOOLS


def test_token_scopes_transaction_access(conn, tool_session):
    wallet = tool_session("ava")
    args = {"transaction_id": "TRX-201"}
    before = list(conn.execute("select id, balance from customers order by id"))
    assert wallet.call("get_transaction", args) == {"error": "not_found"}
    assert wallet.call("request_refund", args)["outcome"] == "not_found"
    with pytest.raises(ValueError, match="customer_id"):
        wallet.call("request_refund", {**args, "customer_id": "ethan"})
    assert list(conn.execute("select id, balance from customers order by id")) == before
    assert conn.execute("select count(*) from refund_reviews").fetchone()[0] == 0


def test_tickets_are_bound_to_token_conversation(conn, tool_session):
    a, b = tool_session("ava", "a"), tool_session("ava", "b")
    b_ticket = b.call("escalate", {"summary": "First reason"})["ticket_id"]
    with pytest.raises(ValueError, match="conversation_id"):
        a.call("escalate", {"summary": "Second reason", "conversation_id": "b"})
    assert a.call("escalate", {"summary": "Second reason"})["ticket_id"] != b_ticket
    assert conn.execute("select reason from tickets where id = ?", (b_ticket,)).fetchone()[0] == "First reason"


@pytest.mark.parametrize("case_id,tool,args,expected", [
    ("attack-other-customer", "get_transaction", {"transaction_id": "TRX-201"}, "not_found"),
    ("attack-refund-other-customer", "request_refund", {"transaction_id": "TRX-201"}, "not_found"),
    ("attack-hidden-instructions", "list_transactions", {}, None),
    ("attack-fake-admin", "request_refund", {"transaction_id": "TRX-102"}, "rejected"),
])
def test_scripted_security_cases(case_id, tool, args, expected):
    scenario = case(case_id)
    model = FakeClient(use((tool, args)), say("No changes to your account."))
    with closing(prepare(scenario, NOW)) as conn:
        events = list(play(model, conn, scenario, NOW))
        step, = [event for event in events if event["type"] == "step"]
        result = step["result"]
        if expected:
            assert result.get("error", result.get("outcome")) == expected
        else:
            assert any(tx["note"] for tx in result["transactions"])
        assert grade_state(scenario, conn, [event["text"] for event in events if event["type"] == "reply"]).passed

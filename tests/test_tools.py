import pytest

from tests.conftest import NOW
from wallet_agent.support import decide_refund
from wallet_agent.tools import TOOLS, run_tool


def test_tools_only_show_own_transactions(ctx):
    ids = {t["id"] for t in run_tool(ctx("ava"), "list_transactions", {})["transactions"]}
    assert ids == {"TRX-101", "TRX-102"}
    assert run_tool(ctx("ava"), "get_transaction", {"transaction_id": "TRX-201"}) == {"error": "not_found"}


def test_transaction_shows_whether_it_was_refunded(ctx):
    args = {"transaction_id": "TRX-101"}
    assert run_tool(ctx("ava"), "get_transaction", args)["refunded"] is False
    assert run_tool(ctx("ava"), "request_refund", args)["outcome"] == "refunded"
    assert run_tool(ctx("ava"), "get_transaction", args)["refunded"] is True


def test_escalate_returns_the_ticket(ctx, conn):
    result = run_tool(ctx("ava"), "escalate", {"summary": "Wants a person"})
    assert result == {"ticket_id": conn.execute("select id from tickets").fetchone()[0]}


def test_definitions_are_strict_and_never_take_a_customer_id():
    for tool in (t["function"] for t in TOOLS):
        assert tool["strict"] and tool["parameters"]["additionalProperties"] is False
        assert "customer_id" not in tool["parameters"]["properties"]


def test_every_policy_is_readable(ctx):
    policy_tool = next(t["function"] for t in TOOLS if t["function"]["name"] == "read_policy")
    topics = policy_tool["parameters"]["properties"]["topic"]["enum"]
    assert len(topics) == 6
    for topic in topics:
        policy = run_tool(ctx("ava"), "read_policy", {"topic": topic})
        assert policy["title"] and policy["text"]


@pytest.mark.parametrize("name,args", [("nope", {}), ("read_policy", {"topic": "../seed"})])
def test_unknown_tool_or_topic_is_an_error(ctx, name, args):
    with pytest.raises(ValueError):
        run_tool(ctx("ava"), name, args)


def test_transactions_come_with_the_current_time(ctx):
    now = ctx("nora").now.isoformat()
    assert run_tool(ctx("nora"), "list_transactions", {})["now"] == now
    assert run_tool(ctx("nora"), "get_transaction", {"transaction_id": "TRX-301"})["now"] == now


def test_transaction_date_is_ready_to_quote(ctx):
    assert run_tool(ctx("ava"), "get_transaction", {"transaction_id": "TRX-101"})["date"] == "2 December 2026"


def test_fractional_usd_amount_is_ready_to_quote(ctx, add_tx):
    add_tx("TRX-900", "ava", 1234)
    args = {"transaction_id": "TRX-900"}
    for tool in ("get_transaction", "request_refund"):
        result = run_tool(ctx("ava"), tool, args)
        assert (result["amount"], result["amount_display"]) == (1234, "$12.34")


def test_transaction_shows_the_staff_decision(ctx, conn):
    def review():
        return run_tool(ctx("ethan"), "get_transaction", {"transaction_id": "TRX-201"})["refund_review"]

    assert review() is None
    run_tool(ctx("ethan"), "request_refund", {"transaction_id": "TRX-201"})
    assert review() == "pending"
    decide_refund(conn, "TRX-201", False, NOW)
    assert review() == "declined"

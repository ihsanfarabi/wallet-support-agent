import pytest

from tests.conftest import NOW
from wallet_agent.support import decide_refund
from wallet_agent.tools import TOOLS


@pytest.fixture
def wallet(tool_session):
    return tool_session("ava")


def test_tools_only_show_own_transactions(wallet):
    ids = {t["id"] for t in wallet.call("list_transactions", {})["transactions"]}
    assert ids == {"TRX-101", "TRX-102"}
    assert wallet.call("get_transaction", {"transaction_id": "TRX-201"}) == {"error": "not_found"}


def test_transaction_shows_whether_it_was_refunded(wallet):
    args = {"transaction_id": "TRX-101"}
    assert wallet.call("get_transaction", args)["refunded"] is False
    assert wallet.call("request_refund", args)["outcome"] == "refunded"
    assert wallet.call("get_transaction", args)["refunded"] is True


def test_escalate_returns_the_ticket(wallet, conn):
    result = wallet.call("escalate", {"summary": "Wants a person"})
    assert result == {"ticket_id": conn.execute("select id from tickets").fetchone()[0]}


def test_definitions_are_strict_and_never_take_a_customer_id():
    for tool in (t["function"] for t in TOOLS):
        assert tool["strict"] and tool["parameters"]["additionalProperties"] is False
        assert "customer_id" not in tool["parameters"]["properties"]


def test_every_policy_is_readable(wallet):
    policy_tool = next(t["function"] for t in TOOLS if t["function"]["name"] == "read_policy")
    topics = policy_tool["parameters"]["properties"]["topic"]["enum"]
    assert len(topics) == 6
    for topic in topics:
        policy = wallet.call("read_policy", {"topic": topic})
        assert policy["title"] and policy["text"]


@pytest.mark.parametrize("name,args", [("nope", {}), ("read_policy", {"topic": "../seed"})])
def test_unknown_tool_or_topic_is_an_error(wallet, name, args):
    with pytest.raises(ValueError):
        wallet.call(name, args)


def test_transactions_come_with_the_current_time(tool_session):
    wallet = tool_session("nora")
    now = NOW.isoformat()
    assert wallet.call("list_transactions", {})["now"] == now
    assert wallet.call("get_transaction", {"transaction_id": "TRX-301"})["now"] == now


def test_transaction_date_is_ready_to_quote(wallet):
    assert wallet.call("get_transaction", {"transaction_id": "TRX-101"})["date"] == "2 December 2026"


def test_fractional_usd_amount_is_ready_to_quote(wallet, add_tx):
    add_tx("TRX-900", "ava", 1234)
    args = {"transaction_id": "TRX-900"}
    for tool in ("get_transaction", "request_refund"):
        result = wallet.call(tool, args)
        assert (result["amount"], result["amount_display"]) == (1234, "$12.34")


def test_transaction_shows_the_staff_decision(tool_session, conn):
    wallet = tool_session("ethan")

    def review():
        return wallet.call("get_transaction", {"transaction_id": "TRX-201"})["refund_review"]

    assert review() is None
    wallet.call("request_refund", {"transaction_id": "TRX-201"})
    assert review() == "pending"
    decide_refund(conn, "TRX-201", False, NOW)
    assert review() == "declined"

import json

import openai
import pytest

from tests.conftest import NOW
from tests.fakes import FakeClient, api_error, say, status_error, stop, use
from wallet_agent.agent import MODEL, OPENROUTER, Conversation, make_client, model_name, run_turn

REFUND = ("request_refund", {"transaction_id": "TRX-101"})


@pytest.fixture
def conversation():
    return Conversation("c1", "ava")


@pytest.fixture
def turn(conn, conversation, tool_session):
    tools = tool_session()
    return lambda client, text: list(run_turn(client, conn, conversation, text, NOW, tools))


def test_refund_flow(turn):
    events = turn(FakeClient(use(REFUND), say("Done.")), "My transfer failed")
    assert [e["type"] for e in events] == ["step", "refund", "reply"]
    assert events[1] == {"type": "refund", "transaction_id": "TRX-101", "amount": 25_000}


def test_escalation_shows_the_ticket(turn):
    events = turn(FakeClient(use(("escalate", {"summary": "Help"})), say("Done.")), "I want a person")
    assert [e["type"] for e in events] == ["step", "ticket", "reply"]


def test_conversation_continues_with_full_history(turn):
    turn(FakeClient(say("Hello")), "Hi")
    client = FakeClient(say("Bye"))
    turn(client, "Thanks")
    assert [m["role"] for m in client.calls[0]["messages"]] == ["system", "user", "assistant", "user"]


def test_parallel_results_share_one_message(turn):
    tools = use(("list_transactions", {}), ("read_policy", {"topic": "failed-transfers"}))
    client = FakeClient(tools, say("Hi"))
    turn(client, "Hi")
    messages = client.calls[1]["messages"]
    assert [m["role"] for m in messages[-3:]] == ["assistant", "tool", "tool"]
    assert [c["id"] for c in messages[-3]["tool_calls"]] == [m["tool_call_id"] for m in messages[-2:]]


def test_tool_failure_is_returned_to_the_model(turn, caplog):
    client = FakeClient(use(("missing_tool", {})), say("Sorry"))
    turn(client, "Hi")
    assert json.loads(client.calls[1]["messages"][-1]["content"]) == {"error": "Unknown tool: missing_tool"}
    assert not caplog.records  # The model's mistake is not a crash to log.


def test_malformed_arguments_are_returned_to_the_model(turn, conn):
    client = FakeClient(use(("request_refund", "{not json")), say("Sorry"))
    events = turn(client, "Refund me")
    assert events[0]["input"] == {} and "transaction_id" in events[0]["result"]["error"]
    assert conn.execute("select count(*) from refunds").fetchone()[0] == 0


@pytest.mark.parametrize("responses", [
    [stop("content_filter")], [stop("length")], [say("")], [use(("list_transactions", {}))] * 10,
])
def test_hands_off_when_it_cannot_finish(turn, conversation, responses):
    assert [e["type"] for e in turn(FakeClient(*responses), "Hi")][-3:] == ["ticket", "reply", "closed"]
    assert conversation.closed


def test_retry_after_api_error_does_not_repeat_refund(turn, conn):
    assert turn(FakeClient(use(REFUND), api_error()), "Refund me")[-1]["type"] == "error"
    assert turn(FakeClient(say("Done")), None)[-1]["type"] == "reply"
    assert conn.execute("select count(*) from refunds").fetchone()[0] == 1


def test_history_is_valid_after_a_disconnect(conn, conversation, tool_session):
    events = run_turn(FakeClient(use(("list_transactions", {}))), conn, conversation, "Hi", NOW, tool_session())
    next(events)
    events.close()
    assert conversation.messages[-1]["role"] == "tool"


@pytest.mark.parametrize("error,text", [
    (status_error(openai.AuthenticationError, 401), "API credentials"),
    (status_error(openai.APIStatusError, 402), "needs credit"),
    (api_error(), "unavailable"),
])
def test_setup_problems_are_explained(turn, error, text):
    assert text in turn(FakeClient(error), "Hi")[-1]["message"]


def test_a_past_refund_is_not_shown_as_a_new_one(turn):
    turn(FakeClient(use(REFUND), say("Done.")), "Refund me")
    events = turn(FakeClient(use(REFUND), say("Already done.")), "Again")
    assert [e["type"] for e in events] == ["step", "reply"]


def test_other_type_errors_are_not_hidden(turn):
    with pytest.raises(TypeError):
        turn(FakeClient(TypeError("bug")), "Hi")


def test_steps_are_saved_with_token_usage(turn, conn):
    turn(FakeClient(use(REFUND), say("Done.")), "Hi")
    rows = conn.execute("select kind, payload from steps order by id").fetchall()
    assert [r["kind"] for r in rows] == ["model_call", "tool", "model_call"]
    assert json.loads(rows[0]["payload"])["usage"]["input_tokens"] == 100


def test_ticket_from_another_conversation_is_not_shown_as_new(conn, tool_session):
    ask = use(("request_refund", {"transaction_id": "TRX-201"}))
    for id, types in [("c1", ["step", "ticket", "reply"]), ("c2", ["step", "reply"])]:
        events = run_turn(FakeClient(ask, say("In review.")), conn, Conversation(id, "ethan"), "Refund me", NOW,
                          tool_session("ethan", id))
        assert [e["type"] for e in events] == types


def test_ticket_card_matches_the_ticket_the_tool_returned(conn, tool_session):
    ask = use(("request_refund", {"transaction_id": "TRX-201"}))
    list(run_turn(FakeClient(ask, say("In review.")), conn, Conversation("c1", "ethan"), "Refund me", NOW,
                  tool_session("ethan", "c1")))
    # c2 has its own ticket, but the refund is under review in c1's ticket, so only c2's escalation gets a card.
    client = FakeClient(use(("escalate", {"summary": "Help"})), ask, say("In review."))
    events = list(run_turn(client, conn, Conversation("c2", "ethan"), "Refund me", NOW, tool_session("ethan", "c2")))
    assert [e["type"] for e in events] == ["step", "ticket", "step", "reply"]
    assert events[1]["ticket_id"] == events[0]["result"]["ticket_id"]


def test_client_never_sends_an_openai_key_to_openrouter(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "real-openai-key")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    client = make_client()
    assert client.api_key == "missing" and str(client.base_url).rstrip("/") == OPENROUTER


def test_wallet_model_env_overrides_default_model(turn, monkeypatch):
    monkeypatch.delenv("WALLET_MODEL", raising=False)
    default_client = FakeClient(say("Hi"))
    turn(default_client, "Hello")
    assert default_client.calls[0]["model"] == MODEL == model_name()

    monkeypatch.setenv("WALLET_MODEL", "  ")
    assert model_name() == MODEL

    monkeypatch.setenv("WALLET_MODEL", "meta/muse-ember-1.1")
    override_client = FakeClient(say("Hi again"))
    turn(override_client, "Hello")
    assert override_client.calls[0]["model"] == "meta/muse-ember-1.1"

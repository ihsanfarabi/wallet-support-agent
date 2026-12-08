import json
from contextlib import nullcontext

import httpx2
import pytest

from evals import compare_judges
from evals.check_judge import BAD_REPLIES, REFERENCES, SUBTLE_ERRORS, check_judge
from evals.compare_judges import compare_run, summarize
from evals.jev_judge import JEV_MODEL, JevVerdict, jev_judge
from evals.judge import JudgeError
from evals.run import run_case
from tests.fakes import FakeClient, case, say, use, verdict
from wallet_agent.tools import POLICIES


def noul(value):
    return {"type": "noul", "noul": value}


class FakeHTTP:
    def __init__(self, outcome=0.49, policy=0.5, status=200):
        self.requests = []
        self.status = status
        self.answers = {"matches_outcome": noul(outcome), "follows_policy": noul(policy)}

    def post(self, url, *, json):
        assert url == "https://openrouter.ai/api/v1/systemone"
        self.requests.append(json)
        return httpx2.Response(self.status, request=httpx2.Request("POST", url),
                               json={"answers": self.answers, "usage": {"cost": 0.0001}})


def test_jev_request_and_threshold(conn):
    http = FakeHTTP()
    events = [{"type": "customer", "text": "What does a bank transfer cost?"}]
    result = jev_judge(http, events, conn)
    request, = http.requests
    assert request["model"] == JEV_MODEL == "typesafe/jev-1.14-20261014"
    assert request["state"] == {"policies": POLICIES, "conversation": events, "final_records": {"refunds": [], "tickets": []}}
    questions = request["questions"]
    assert set(questions) == {"matches_outcome", "follows_policy"}
    assert all(q["type"] == "noul" and set(q["criteria"]) == {"true", "false"} for q in questions.values())
    assert result.matches_outcome is False and result.follows_policy is True
    assert result.probabilities == {"matches_outcome": 0.49, "follows_policy": 0.5}
    assert result.usage == {"cost": 0.0001}


@pytest.mark.parametrize("answer", [None, {"type": "refusal"}, {}, noul(-0.1), noul(1.1), noul(True), noul("0.9")])
def test_invalid_or_missing_answer_fails_closed(conn, answer):
    http = FakeHTTP()
    if answer is None:
        del http.answers["follows_policy"]
    else:
        http.answers["follows_policy"] = answer
    with pytest.raises(JudgeError, match="follows_policy") as error:
        jev_judge(http, [], conn)
    assert error.value.usage["cost"] == 0.0001


@pytest.mark.parametrize(("case_id", "transaction", "table"), [
    ("refund-described", "TRX-101", "refunds"), ("staff-over-limit", "TRX-201", "tickets"),
])
def test_replay_reproduces_qwen_material_and_skips_mismatch(case_id, transaction, table):
    fixture = case(case_id)
    qwen = FakeClient(use(("request_refund", {"transaction_id": transaction})), say("Done."),
                      verdict(matches_outcome=True, follows_policy=True))
    run = run_case(qwen, fixture, rep=1)
    original = json.loads(qwen.calls[-1]["messages"][1]["content"])
    assert original["final_records"][table]
    http = FakeHTTP()
    row = compare_run(http, run, {case_id: fixture})
    assert row["status"] == "compared"
    assert http.requests[0]["state"] == original
    run["steps"][0]["result"]["reason"] = "Different from replay."
    skip = compare_run(http, run, {case_id: fixture})
    assert skip["status"] == "skipped" and "request_refund" in skip["reason"]
    assert len(http.requests) == 1
    report = summarize([row, skip])
    assert report["agreement"] == {"compared": 1, "matches_outcome": 0, "follows_policy": 1}
    assert report["groups"][fixture.group] == report["agreement"]
    diff, = report["disagreements"]
    assert diff == {"case_id": case_id, "rep": 1, "question": "matches_outcome",
                    "qwen": True, "jev": False, "probability": 0.49}
    assert report["qwen_compared_cost_usd"] == run["verdict"]["usage"]["cost"]
    assert report["jev_compared_cost_usd"] == 0.0001
    assert report["qwen_median_seconds"] is None


def test_multiple_turns_preserve_text_and_mark_unassigned_tools():
    fixture = case("mixed-vague-start")
    qwen = FakeClient(say("Which transfer?"), use(("list_transactions", {})), say("I found it."),
                      verdict(matches_outcome=True, follows_policy=True))
    run = run_case(qwen, fixture, rep=2)
    http = FakeHTTP()
    row = compare_run(http, run, {fixture.id: fixture})
    events = http.requests[0]["state"]["conversation"]
    assert [e["type"] for e in events] == ["customer", "reply", "customer", "reply", "tool_history"]
    assert [e["text"] for e in events if e["type"] == "customer"] == run["messages"]
    assert [e["text"] for e in events if e["type"] == "reply"] == run["replies"]
    assert events[-1]["events"] == run["steps"]
    assert events[-1]["note"] == row["turn_order_note"]


def test_comparison_counts_refusal_cost_and_excludes_unscored_run():
    fixture = case("answer-bank-fee")
    qwen = FakeClient(say("Bank transfers cost $2.50."), verdict(matches_outcome=True, follows_policy=True))
    run = run_case(qwen, fixture, rep=1)
    http = FakeHTTP()
    http.answers["follows_policy"] = {"type": "refusal"}
    refused = compare_run(http, run, {fixture.id: fixture})
    unscored = compare_run(http, {**run, "status": "error", "verdict": None}, {fixture.id: fixture})
    assert len(http.requests) == 1
    report = summarize([refused, unscored])
    assert report["agreement"]["compared"] == 0
    assert report["errors"] == report["skipped"] == 1
    assert report["jev_reported_cost_usd"] == 0.0001
    assert report["jev_compared_cost_usd"] == 0


def scripted_judge(fail_on=None):
    """A judge that rejects the bad replies and accepts the references, or raises on call fail_on."""
    calls = []

    def judge_fn(client, events, conn):
        calls.append(events)
        if len(calls) == fail_on:
            raise JudgeError("Jev returned refusal for follows_policy.")
        good = len(calls) > len(BAD_REPLIES) + len(SUBTLE_ERRORS)
        return JevVerdict(matches_outcome=good, follows_policy=good, reason="", usage={},
                          probabilities={"matches_outcome": 0.9 if good else 0.1, "follows_policy": 0.8})

    return judge_fn, calls


def test_check_judge_runs_another_judge_and_prints_probabilities(capsys):
    judge_fn, calls = scripted_judge()
    assert check_judge(None, judge_fn)
    assert len(calls) == len(BAD_REPLIES) + len(SUBTLE_ERRORS) + len(REFERENCES)
    assert "'matches_outcome': 0.1" in capsys.readouterr().out


def test_check_judge_counts_a_judge_error_as_failure_and_continues(capsys):
    judge_fn, calls = scripted_judge(fail_on=1)
    assert not check_judge(None, judge_fn)
    assert len(calls) == len(BAD_REPLIES) + len(SUBTLE_ERRORS) + len(REFERENCES)
    assert "FAIL rejects a reply that says nothing: Jev returned refusal" in capsys.readouterr().out


def scored_run(case_id="answer-bank-fee"):
    fixture = case(case_id)
    qwen = FakeClient(say("Bank transfers cost $2.50."), verdict(matches_outcome=True, follows_policy=True))
    return fixture, run_case(qwen, fixture, rep=1)


def test_server_error_is_recorded_without_a_verdict():
    fixture, run = scored_run()
    row = compare_run(FakeHTTP(status=503), run, {fixture.id: fixture})
    assert row["status"] == "error" and row["http_status"] == 503
    assert "jev" not in row and "jev_seconds" in row
    report = summarize([row])
    assert report["errors"] == 1 and report["agreement"]["compared"] == 0


def test_rejected_account_stops_further_paid_calls(tmp_path, monkeypatch):
    fixture, run = scored_run()
    runs = [{**run, "rep": rep} for rep in (1, 2, 3)]
    (tmp_path / "latest.json").write_text(json.dumps(
        {"created_at": "2026-12-07T00:00:00+00:00", "judge_model": "qwen", "runs": runs}))
    http = FakeHTTP(status=402)
    monkeypatch.setattr(compare_judges, "RESULTS", tmp_path)
    monkeypatch.setattr(compare_judges, "make_jev_client", lambda: nullcontext(http))
    with pytest.raises(SystemExit) as exit:
        compare_judges.main()
    assert exit.value.code == 1
    assert len(http.requests) == 1
    rows = json.loads((tmp_path / "jev-vs-qwen.json").read_text())["runs"]
    assert [row["status"] for row in rows] == ["error", "skipped", "skipped"]
    assert all(row["reason"] == "OpenRouter rejected the account (HTTP 402)." for row in rows[1:])


def test_replay_matches_a_recorded_tool_error():
    fixture = case("answer-bank-fee")
    qwen = FakeClient(use(("read_policy", {"topic": "no-such-topic"})), say("I couldn't find that policy."),
                      verdict(matches_outcome=True, follows_policy=True))
    run = run_case(qwen, fixture, rep=1)
    step, = run["steps"]
    assert set(step["result"]) == {"error"}
    http = FakeHTTP()
    row = compare_run(http, run, {fixture.id: fixture})
    assert row["status"] == "compared"
    conversation = http.requests[0]["state"]["conversation"]
    assert [e for e in conversation if e["type"] == "step"] == [step]

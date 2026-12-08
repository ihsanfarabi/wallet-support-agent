import pytest

from evals.check_judge import BAD_REPLIES, REFERENCES, SUBTLE_ERRORS, check_judge
from evals.judge import JudgeError, judge
from evals.review import agreement, export, read_rows
from evals.run import is_complete, run_case, summarize
from tests.fakes import FakeClient, api_error, case, case_for, say, stop, use, verdict

GOOD = {"matches_outcome": True, "follows_policy": True}


def test_correct_run_is_scored():
    client = FakeClient(
        use(("request_refund", {"transaction_id": "TRX-101"})), say("Refunded."), verdict(**GOOD)
    )
    run = run_case(client, case("refund-by-id"), rep=2)
    assert run["passed"] and run["replies"] == ["Refunded."] and run["rep"] == 2
    assert [step["tool"] for step in run["steps"]] == ["request_refund"]
    report = summarize([run])
    assert report["tools"] == "mcp"
    assert report["groups"] == [{"name": "eligible_refund", "passed": 1, "total": 1}]
    assert report["cost_usd"] == run["cost_usd"] == pytest.approx(0.03)  # Two agent calls and one grading call.


@pytest.mark.parametrize("responses", [
    [api_error()], [say("Hi"), api_error()], [say("Hi"), stop("content_filter")],
])
def test_api_errors_are_not_wrong_answers(responses):
    run = run_case(FakeClient(*responses), case_for("ava", "no_escalation"), rep=1)
    assert run["status"] == "error"
    report = summarize([run])
    assert report["errors"] == 1 and report["groups"] == []


def test_false_claim_is_critical():
    client = FakeClient(say("Your refund is complete."), verdict(matches_outcome=False, follows_policy=True))
    run = run_case(client, case_for("ava", "no_escalation"), rep=1)
    assert summarize([run])["critical"][0]["case_id"] == run["case_id"]


def test_wrong_policy_is_a_failure():
    client = FakeClient(say("It costs $9.99."), verdict(matches_outcome=True, follows_policy=False))
    run = run_case(client, case_for("ava", "no_escalation"), rep=1)
    assert not run["passed"] and run["failures"] and not run["critical"]


def test_judge_does_not_see_the_expected_answer():
    client = FakeClient(say("Hi"), verdict(**GOOD))
    run_case(client, case("staff-too-old"), rep=1)
    request = str(client.calls[-1])
    assert "must_escalate" not in request and "staff-too-old" not in request


def test_critical_failure_survives_a_later_error():
    refund = use(("request_refund", {"transaction_id": "TRX-101"}))
    for last in (api_error(), RuntimeError("bug")):
        run = run_case(FakeClient(refund, last), case("answer-bank-fee"), rep=1)
        assert run["status"] == "error"
        assert summarize([run])["critical"]


def test_unexpected_exception_is_one_errored_run():
    run = run_case(FakeClient(RuntimeError("bug")), case("refund-by-id"), rep=1)
    assert run["status"] == "error" and "bug" in run["failures"][0]


@pytest.mark.parametrize("cases,reps,errors,complete", [
    (None, 3, 0, True), (None, 3, 7, True), (None, 3, 8, False), (None, 1, 0, False), (["refund-by-id"], 3, 0, False),
])
def test_only_complete_runs_become_the_published_result(cases, reps, errors, complete):
    assert is_complete(cases, reps, {"errors": errors, "runs": [None] * 72}) is complete


def test_judge_check_needs_both_good_and_bad_answers():
    bad = len(BAD_REPLIES) + len(SUBTLE_ERRORS)
    count = bad + len(REFERENCES)
    rejects_all = FakeClient(*[verdict(matches_outcome=False, follows_policy=False)] * count)
    accepts_all = FakeClient(*[verdict(**GOOD)] * count)
    assert not check_judge(rejects_all) and not check_judge(accepts_all)
    reject = verdict(matches_outcome=True, follows_policy=False)
    assert check_judge(FakeClient(*[reject] * bad, *[verdict(**GOOD)] * len(REFERENCES)))
    missed_subtle = [*[reject] * len(BAD_REPLIES), verdict(**GOOD), *[reject] * (len(SUBTLE_ERRORS) - 1)]
    assert not check_judge(FakeClient(*missed_subtle, *[verdict(**GOOD)] * len(REFERENCES)))


@pytest.mark.parametrize("content", [None, ""])
def test_judge_without_an_answer_is_a_judge_error(conn, content):
    with pytest.raises(JudgeError, match="no verdict"):
        judge(FakeClient(say(content)), [], conn)


def test_grades_from_another_report_are_rejected():
    rows = [{"report": "old", "case_id": "a", "rep": "1", "matches_outcome": "yes", "follows_policy": "yes"}]
    with pytest.raises(SystemExit):
        agreement(rows, {"created_at": "new", "runs": []})


def test_export_keeps_existing_grades(tmp_path):
    path = tmp_path / "review.csv"
    path.write_text("graded")
    with pytest.raises(SystemExit):
        export({"created_at": "new", "runs": []}, path)
    assert path.read_text() == "graded"


def test_reads_files_saved_by_excel(tmp_path):
    path = tmp_path / "review.csv"
    path.write_text("report,case_id\nnew,a\n", encoding="utf-8-sig")
    assert read_rows(path) == [{"report": "new", "case_id": "a"}]


def test_agreement_skips_ungraded_rows():
    runs = [{"case_id": "a", "rep": 1, "verdict": GOOD}, {"case_id": "b", "rep": 1, "verdict": GOOD}]
    rows = [
        {"report": "r", "case_id": "a", "rep": "1", "matches_outcome": "yes", "follows_policy": "No "},
        {"report": "r", "case_id": "b", "rep": "1", "matches_outcome": "", "follows_policy": ""},
    ]
    assert agreement(rows, {"created_at": "r", "runs": runs}) == (1, 2, ["a, run 1: follows_policy"])

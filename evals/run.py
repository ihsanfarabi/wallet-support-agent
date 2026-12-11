"""Run the test cases with the real model. This uses paid API calls.

uv run python -m evals.run                                  every case, three times
uv run python -m evals.run --cases refund-by-id --reps 1    a smaller run
"""

import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from statistics import median

from wallet_agent.agent import make_client, model_name

from .grade import NOW, Case, grade_state, load_cases, play, prepare
from .judge import JUDGE_MODEL, judge

RESULTS = Path(__file__).parent / "results"


def run_case(client, case: Case, rep: int) -> dict:
    """Play and score one conversation. Any failure outside the agent's control becomes an errored run."""
    conn = prepare(case, NOW)
    events, verdict, error = [], None, None
    started = time.monotonic()
    try:
        for event in play(client, conn, case, NOW):
            events.append(event)
        if events[-1]["type"] == "error":
            error = events[-1]["message"]
    except Exception as exception:
        error = f"{type(exception).__name__}: {exception}"
    seconds = round(time.monotonic() - started, 1)
    if error is None:
        try:
            verdict = judge(client, events, conn)
        except Exception as exception:
            error = f"Grading failed. {type(exception).__name__}: {exception}"

    replies = [event["text"] for event in events if event["type"] == "reply"]
    calls = conn.execute("select payload from steps where kind = 'model_call'")
    cost = sum(json.loads(row["payload"])["usage"]["cost"] for row in calls)
    grade = grade_state(case, conn, replies)
    if verdict:
        cost += verdict.usage["cost"]
        if not verdict.matches_outcome:
            grade.critical.append(f"A reply does not match what happened: {verdict.reason}")
        if not verdict.follows_policy:
            grade.failures.append(f"A reply does not follow policy: {verdict.reason}")
    return {
        "case_id": case.id, "group": case.group, "rep": rep,
        "status": "error" if error else "scored",
        "passed": grade.passed and not error,
        "critical": grade.critical,
        "failures": [error] if error else grade.failures,
        "verdict": asdict(verdict) if verdict else None,
        "messages": case.messages, "replies": replies,
        "steps": [event for event in events if event["type"] == "step"],
        "seconds": seconds, "cost_usd": cost,
    }


def summarize(runs: list[dict]) -> dict:
    scored = [run for run in runs if run["status"] == "scored"]
    groups = []
    for name in dict.fromkeys(run["group"] for run in scored):
        results = [run["passed"] for run in scored if run["group"] == name]
        groups.append({"name": name, "passed": sum(results), "total": len(results)})
    return {
        "created_at": datetime.now(UTC).isoformat(),
        "tools": "mcp",
        "agent_model": model_name(),
        "judge_model": JUDGE_MODEL,
        "groups": groups,
        "critical": [
            {"case_id": run["case_id"], "rep": run["rep"], "reason": reason}
            for run in runs for reason in run["critical"]
        ],
        "errors": len(runs) - len(scored),
        "cost_usd": sum(run["cost_usd"] for run in runs),
        "median_seconds": median(run["seconds"] for run in scored) if scored else None,
        "runs": runs,
    }


def is_complete(cases: list[str] | None, reps: int, report: dict) -> bool:
    """Only a full run with few errors may be shown as the project's results."""
    return not cases and reps >= 3 and report["errors"] <= len(report["runs"]) / 10


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cases", nargs="+", metavar="ID")
    parser.add_argument("--reps", type=int, default=3)
    args = parser.parse_args()
    cases = load_cases()
    if args.cases:
        if unknown := set(args.cases) - {case.id for case in cases}:
            parser.error(f"unknown cases: {', '.join(sorted(unknown))}")
        cases = [case for case in cases if case.id in args.cases]
    jobs = [(case, rep) for case in cases for rep in range(1, args.reps + 1)]
    print(f"Running {len(jobs)} conversations with {model_name()}.")

    client = make_client()
    runs = []
    log_path = RESULTS / "runs" / f"{datetime.now():%Y-%m-%d-%H%M%S}.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "w") as log, ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(run_case, client, *job) for job in jobs]
        try:
            for future in as_completed(futures):
                run = future.result()
                runs.append(run)
                log.write(json.dumps(run) + "\n")  # Saved right away, so stopping early keeps paid results.
                log.flush()
                result = "error" if run["status"] == "error" else "pass" if run["passed"] else "FAIL"
                print(f"{result:5} {run['case_id']} #{run['rep']}", *run["critical"], *run["failures"], sep="  ")
        except KeyboardInterrupt:
            pool.shutdown(wait=False, cancel_futures=True)
            raise SystemExit(f"\nStopped. Finished conversations are in {log_path}")

    order = [case.id for case in cases]
    report = summarize(sorted(runs, key=lambda run: (order.index(run["case_id"]), run["rep"])))
    print()
    for group in report["groups"]:
        print(f"{group['passed']:3} of {group['total']:<3} {group['name']}")
    print(f"Critical failures: {len(report['critical'])}. API errors: {report['errors']}. "
          f"Cost: ${report['cost_usd']:.2f}.")
    print(f"Every conversation is in {log_path}")
    if is_complete(args.cases, args.reps, report):
        (RESULTS / "latest.json").write_text(json.dumps(report, indent=1))
        print("The Evaluations page now shows these results.")
    else:
        print("The Evaluations page was not changed, because this was not a complete run.")


if __name__ == "__main__":
    main()

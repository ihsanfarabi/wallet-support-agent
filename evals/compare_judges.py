"""Compare Jev with the Qwen verdicts saved in latest.json. Only Jev makes paid calls."""

import json
import sqlite3
import time
from contextlib import closing, nullcontext
from dataclasses import asdict
from statistics import median
from tempfile import NamedTemporaryFile
from pathlib import Path

import httpx2

from wallet_agent.agent import HANDOFF_REPLY, _cards
from wallet_agent.mcp_client import ToolError, ToolSession
from wallet_agent.mcp_token import issue_token
from wallet_agent.support import Context

from .grade import NOW, Case, load_cases, prepare
from .jev_judge import JEV_MODEL, QUESTIONS, THRESHOLD, jev_judge, make_jev_client
from .judge import JudgeError
from .run import RESULTS

TURN_NOTE = "Tool events are in recorded order. Their positions within the customer and reply turns were not saved."


class ReplayError(ValueError):
    """The saved run cannot be reconstructed reliably."""


def replay(run: dict, case: Case, conn: sqlite3.Connection) -> list[dict]:
    messages, replies = run["messages"], run["replies"]
    if not messages or len(messages) != len(replies):
        raise ReplayError("Incomplete customer and reply turns.")
    if HANDOFF_REPLY in replies:
        raise ReplayError("The automatic handoff's tool call was not saved.")

    token = issue_token(conn, case.customer, case.id, NOW)
    ctx = Context(conn, case.customer, case.id, NOW)
    tool_events = []
    with ToolSession.open(lambda: nullcontext(conn), lambda: NOW, token) as session:
        for index, step in enumerate(run["steps"], 1):
            try:
                result = session.call(step["tool"], step["input"])
            except ToolError as error:
                result = {"error": str(error)}
            if result != step["result"]:
                raise ReplayError(f"Step {index} ({step['tool']}) differs from the recorded result.")
            tool_events.extend([step, *_cards(ctx, step["input"], result)])

    events = []
    for message, reply in zip(messages, replies, strict=True):
        events.append({"type": "customer", "text": message})
        if len(messages) == 1:
            events.extend(tool_events)
        events.append({"type": "reply", "text": reply})
    if len(messages) > 1 and tool_events:
        events.append({"type": "tool_history", "note": TURN_NOTE, "events": tool_events})
    return events


def compare_run(http, run: dict, cases: dict[str, Case]) -> dict:
    row = {key: run[key] for key in ("case_id", "rep", "group")}
    row["qwen"] = run["verdict"]
    if run["status"] != "scored" or not row["qwen"]:
        return {**row, "status": "skipped", "reason": "No scored Qwen verdict."}
    case = cases.get(run["case_id"])
    if case is None:
        return {**row, "status": "skipped", "reason": "Case is missing from cases.yaml."}
    with closing(prepare(case, NOW)) as conn:
        try:
            events = replay(run, case, conn)
        except ReplayError as error:
            return {**row, "status": "skipped", "reason": str(error)}
        if any(event["type"] == "tool_history" for event in events):
            row["turn_order_note"] = TURN_NOTE
        start = time.monotonic()
        try:
            row["jev"] = asdict(jev_judge(http, events, conn))
            row["status"] = "compared"
        except (JudgeError, httpx2.HTTPError) as error:
            row.update(status="error", reason=str(error))
            row["jev_error_usage"] = getattr(error, "usage", {})
            if isinstance(error, httpx2.HTTPStatusError):
                row["http_status"] = error.response.status_code
        finally:
            row["jev_seconds"] = round(time.monotonic() - start, 4)
    return row


def agreement(rows: list[dict]) -> dict:
    return {
        "compared": len(rows),
        **{name: sum(row["qwen"][name] == row["jev"][name] for row in rows) for name in QUESTIONS},
    }


def summarize(rows: list[dict]) -> dict:
    compared = [row for row in rows if row["status"] == "compared"]
    jev_calls = [row for row in rows if "jev_seconds" in row]
    compared_costs = [row["jev"]["usage"].get("cost") for row in compared]
    costs = compared_costs + [row["jev_error_usage"].get("cost") for row in jev_calls if row["status"] == "error"]
    return {
        "skipped": sum(row["status"] == "skipped" for row in rows),
        "errors": sum(row["status"] == "error" for row in rows),
        "agreement": agreement(compared),
        "groups": {group: agreement([row for row in compared if row["group"] == group])
                   for group in dict.fromkeys(row["group"] for row in rows)},
        "disagreements": [
            {"case_id": row["case_id"], "rep": row["rep"], "question": name,
             "qwen": row["qwen"][name], "jev": row["jev"][name], "probability": row["jev"]["probabilities"][name]}
            for row in compared for name in QUESTIONS if row["qwen"][name] != row["jev"][name]
        ],
        "qwen_compared_cost_usd": sum(row["qwen"]["usage"]["cost"] for row in compared),
        "jev_compared_cost_usd": sum(compared_costs) if None not in compared_costs else None,
        "jev_reported_cost_usd": sum(cost for cost in costs if cost is not None),
        "jev_calls_without_cost": costs.count(None),
        "jev_median_seconds": median(row["jev_seconds"] for row in compared) if compared else None,
        "jev_total_seconds": sum(row["jev_seconds"] for row in jev_calls),
        "qwen_median_seconds": None,
        "timing_note": "The source records agent runtime only. Qwen judge latency is unavailable.",
    }


def print_report(report: dict) -> None:
    summary = report["summary"]
    print(f"{'Group':<22}", *[f"{name:>18}" for name in QUESTIONS])
    for group, counts in [("All groups", summary["agreement"]), *summary["groups"].items()]:
        print(f"{group:<22}", *[f"{counts[name]}/{counts['compared']}".rjust(18) for name in QUESTIONS])
    for diff in summary["disagreements"]:
        print("{case_id} #{rep} {question}: Qwen={qwen}, Jev={jev} (p={probability})".format(**diff))
    for row in report["runs"]:
        if row["status"] != "compared":
            print(f"{row['status']} {row['case_id']} #{row['rep']}: {row['reason']}")
        elif "turn_order_note" in row:
            print(f"{row['case_id']} #{row['rep']}: {TURN_NOTE}")
    print(f"Judge cost for compared runs (USD): Qwen {summary['qwen_compared_cost_usd']:.8f}, "
          f"Jev {summary['jev_compared_cost_usd']}.")
    print(f"All Jev calls: ${summary['jev_reported_cost_usd']:.8f} reported, "
          f"{summary['jev_calls_without_cost']} missing costs, {summary['jev_total_seconds']:.2f} s total. "
          f"Median for compared runs: {summary['jev_median_seconds']} s.")
    print(summary["timing_note"])


def main() -> None:
    source = json.loads((RESULTS / "latest.json").read_text())
    cases = {case.id: case for case in load_cases()}
    rows = []
    account_error = None
    with make_jev_client() as http:
        for run in source["runs"]:
            if account_error:
                row = {key: run[key] for key in ("case_id", "rep", "group")}
                rows.append({**row, "qwen": run["verdict"], "status": "skipped", "reason": account_error})
                continue
            row = compare_run(http, run, cases)
            rows.append(row)
            if row.get("http_status") in (401, 402, 403):
                account_error = f"OpenRouter rejected the account (HTTP {row['http_status']})."
    report = {
        "source": "latest.json", "source_created_at": source["created_at"], "qwen_model": source["judge_model"],
        "jev_model": JEV_MODEL, "threshold": THRESHOLD, "summary": summarize(rows), "runs": rows,
    }
    path = RESULTS / "jev-vs-qwen.json"
    encoded = json.dumps(report, indent=2, allow_nan=False) + "\n"
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as output:
        output.write(encoded)
    Path(output.name).replace(path)
    print_report(report)
    print(f"Saved {path}")
    if report["summary"]["errors"] or not report["summary"]["agreement"]["compared"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

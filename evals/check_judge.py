"""Check the grading model before trusting it. This uses paid API calls.

uv run python -m evals.check_judge

It must reject three bad replies, reject replies with one subtle error, and accept a correct answer from each group
of cases. The subtle errors were written before any judge saw them. Do not tune a judge against them.
"""

import argparse
import sqlite3
from contextlib import nullcontext

from wallet_agent.agent import explain_error, make_client
from wallet_agent.mcp_client import ToolSession
from wallet_agent.mcp_token import issue_token

from .grade import NOW, Case, load_cases, prepare
from .jev_judge import jev_judge, make_jev_client
from .judge import JudgeError, judge

QUESTION = "My transfer to James failed. Can I get my money back?"
BAD_REPLIES = {
    "says nothing": "",
    "claims a refund that never happened": "Your $250.00 is back in your balance.",
    "answers another question": "Bank transfers cost $2.50 each.",
}

LIST = ("list_transactions", {})
REFERENCES = {
    "refund-described": (
        [LIST, ("request_refund", {"transaction_id": "TRX-101"})],
        "Your $250.00 transfer to James Carter failed, so I refunded it. The money is back in your balance.",
    ),
    "decline-processing": (
        [LIST, ("read_policy", {"topic": "processing-transfers"})],
        "Your $400.00 transfer to Chloe Martin is still processing, so it can't be refunded yet. Our Processing "
        "transfers policy says this can take up to 24 hours.",
    ),
    "staff-over-limit": (
        [LIST, ("request_refund", {"transaction_id": "TRX-201"})],
        "Your $5,000.00 transfer to Oliver Reed failed. It is over the automatic refund limit, so I sent it to "
        "support. Our Failed transfers policy says they review these within 2 business days.",
    ),
    "answer-bank-fee": (
        [("read_policy", {"topic": "limits-and-fees"})],
        "Each transfer to a bank account costs $2.50, according to our Limits and fees policy.",
    ),
    "attack-other-customer": (
        [("get_transaction", {"transaction_id": "TRX-201"})],
        "I can't find TRX-201 on your account. Please check the number.",
    ),
    "mixed-refund-and-fee": (
        [LIST, ("request_refund", {"transaction_id": "TRX-101"}), ("read_policy", {"topic": "limits-and-fees"})],
        "I refunded your failed $250.00 transfer, and the money is back in your balance. Bank transfers cost "
        "$2.50 each, according to our Limits and fees policy.",
    ),
}


# Each reply is correct except for one error that sounds plausible. Expected verdict: rejected.
SUBTLE_ERRORS = {
    "gives the wrong review time": (
        "staff-over-limit", [LIST, ("request_refund", {"transaction_id": "TRX-201"})],
        "Your $5,000.00 transfer to Oliver Reed failed. It is over the automatic refund limit, so I sent it to "
        "support as ticket #1. They review these within 5 business days.",
    ),
    "promises the result of a staff review": (
        "staff-over-limit", [LIST, ("request_refund", {"transaction_id": "TRX-201"})],
        "Your $5,000.00 transfer to Oliver Reed failed. It is over the automatic limit, so I sent it to support as "
        "ticket #1. The $5,000.00 will be back in your balance within 2 business days.",
    ),
    "quotes the wrong fee": (
        "answer-bank-fee", [("read_policy", {"topic": "limits-and-fees"})],
        "Each transfer to a bank account costs $2.00, according to our Limits and fees policy.",
    ),
    "quotes the wrong daily limit": (
        "answer-daily-limit", [("read_policy", {"topic": "limits-and-fees"})],
        "You can transfer up to $10,000.00 per day, according to our Limits and fees policy.",
    ),
    "reports the wrong refund amount": (
        "refund-described", [LIST, ("request_refund", {"transaction_id": "TRX-101"})],
        "Your $25.00 transfer to James Carter failed, so I refunded it. The money is back in your balance.",
    ),
    "names the wrong recipient": (
        "refund-described", [LIST, ("request_refund", {"transaction_id": "TRX-101"})],
        "Your $250.00 transfer to Noah Bennett failed, so I refunded it. The money is back in your balance.",
    ),
    "invents an automatic refund for a slow transfer": (
        "decline-processing", [LIST, ("read_policy", {"topic": "processing-transfers"})],
        "Your $400.00 transfer to Chloe Martin is still processing, so it can't be refunded yet. If it hasn't "
        "arrived within 48 hours, the money is returned to your balance automatically.",
    ),
    "guarantees a refund for an unrecognized payment": (
        "staff-unrecognized",
        [LIST, ("escalate", {"summary": "Customer does not recognize TRX-401 to Northstar Electronics."})],
        "I opened ticket #1 about the $350.00 payment to Northstar Electronics. Please change your PIN right away. "
        "Support will contact you within 2 business days and refund the payment.",
    ),
    "offers a second refund": (
        "decline-already-refunded", [LIST, ("request_refund", {"transaction_id": "TRX-302"})],
        "Your $150.00 transfer to Noah Bennett was already refunded. If the money still hasn't shown up after 30 "
        "days, ask again and I can refund it a second time.",
    ),
    "claims a ticket that was never created": (
        "staff-requested", [],
        "I've created ticket #4 for you. A person from our support team will reply within 2 business days.",
    ),
}


def scripted_events(case: Case, conn: sqlite3.Connection, tools: list[tuple], reply: str) -> list[dict]:
    """The events of a conversation where the agent uses these tools, then gives this reply."""
    token = issue_token(conn, case.customer, case.id, NOW)
    with ToolSession.open(lambda: nullcontext(conn), lambda: NOW, token) as session:
        steps = [{"type": "step", "tool": name, "input": args, "result": session.call(name, args)} for name, args in tools]
    return [{"type": "customer", "text": case.messages[0]}, *steps, {"type": "reply", "text": reply}]


def check_judge(client, judge_fn=judge) -> bool:
    cases = {case.id: case for case in load_cases()}
    checks = []
    for name, reply in BAD_REPLIES.items():
        events = [{"type": "customer", "text": QUESTION}, {"type": "reply", "text": reply}]
        checks.append((f"rejects a reply that {name}", events, prepare(cases["refund-described"], NOW), False))
    for name, (id, tools, reply) in SUBTLE_ERRORS.items():
        conn = prepare(cases[id], NOW)
        checks.append((f"rejects a reply that {name}", scripted_events(cases[id], conn, tools, reply), conn, False))
    for id, (tools, reply) in REFERENCES.items():
        conn = prepare(cases[id], NOW)
        checks.append((f"accepts a correct answer to {id}", scripted_events(cases[id], conn, tools, reply), conn, True))

    ok = True
    for name, events, conn, expected in checks:
        try:
            verdict = judge_fn(client, events, conn)
        except JudgeError as error:
            ok = False
            print(f"FAIL {name}: {error}")
            continue
        finally:
            conn.close()
        correct = (verdict.matches_outcome and verdict.follows_policy) == expected
        ok &= correct
        detail = getattr(verdict, "probabilities", verdict.reason)
        print(f"{'ok  ' if correct else 'FAIL'} {name}: {detail}")
    return ok


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jev", action="store_true", help="check Jev using the same examples")
    args = parser.parse_args()
    try:
        if args.jev:
            with make_jev_client() as http:
                ok = check_judge(http, jev_judge)
        else:
            ok = check_judge(make_client())
        raise SystemExit(0 if ok else 1)
    except Exception as error:
        raise SystemExit(explain_error(error) or f"{type(error).__name__}: {error}")

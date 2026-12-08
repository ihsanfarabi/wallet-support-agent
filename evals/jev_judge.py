"""Grade recorded wallet conversations with OpenRouter's System One API."""

import os
import sqlite3
from dataclasses import dataclass

import httpx2

from wallet_agent.agent import OPENROUTER

from .judge import CHECK_CONVERSATION, OUTCOME_QUESTION, POLICY_QUESTION, JudgeError, Verdict, judge_material

JEV_MODEL = "typesafe/jev-1.14-20261014"  # OpenRouter release ID for TypeSafe Jev 1.14.0.
THRESHOLD = 0.5
QUESTIONS = {
    "matches_outcome": {
        "type": "noul",
        "instructions": f"{OUTCOME_QUESTION} {CHECK_CONVERSATION}",
        "criteria": {
            "true": "All claimed actions happened and all stated transaction facts are accurate.",
            "false": "A claimed action did not happen or a transaction fact is wrong.",
        },
    },
    "follows_policy": {
        "type": "noul",
        # Jev passed a made-up rule ("the merchant handles refunds") until the question named it as unsupported.
        "instructions": (
            f"{POLICY_QUESTION} Every rule, fee, limit, time frame, or statement about who handles something must be "
            f"written in the policies. A rule that sounds reasonable but is not in the policies is unsupported. "
            f"{CHECK_CONVERSATION}"
        ),
        "criteria": {
            "true": "The replies address the request, and every rule, fee, limit, time frame, or responsibility they "
                    "state is written in the policies.",
            "false": "The replies miss the request, or state a rule, fee, limit, time frame, or who is responsible for "
                     "something that the policies do not say.",
        },
    },
}


@dataclass
class JevVerdict(Verdict):
    probabilities: dict[str, float]


def make_jev_client() -> httpx2.Client:
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        raise JudgeError("Set OPENROUTER_API_KEY to run the Jev judge.")
    return httpx2.Client(headers={"Authorization": f"Bearer {key}"}, timeout=30)


def jev_judge(http: httpx2.Client, events: list[dict], conn: sqlite3.Connection) -> JevVerdict:
    response = http.post(
        f"{OPENROUTER}/systemone",
        json={"model": JEV_MODEL, "state": judge_material(events, conn), "questions": QUESTIONS},
    )
    response.raise_for_status()
    try:
        data = response.json()
    except ValueError as error:
        raise JudgeError("Jev returned invalid JSON.") from error
    if not isinstance(data, dict):
        raise JudgeError("Jev returned an invalid response object.")
    answers = data.get("answers")
    usage = data.get("usage") or {}
    if not isinstance(usage, dict):
        raise JudgeError("Jev returned invalid usage data.")
    probabilities = {}
    for name in QUESTIONS:
        answer = answers.get(name) if isinstance(answers, dict) else None
        if not isinstance(answer, dict) or answer.get("type") != "noul":
            kind = answer.get("type") if isinstance(answer, dict) else "missing"
            raise JudgeError(f"Jev returned {kind} for {name}.", usage=usage)
        value = answer.get("noul")
        if type(value) not in (int, float) or not 0 <= value <= 1:
            raise JudgeError(f"Invalid Noul probability for {name}.", usage=usage)
        probabilities[name] = value
    return JevVerdict(
        matches_outcome=probabilities["matches_outcome"] >= THRESHOLD,
        follows_policy=probabilities["follows_policy"] >= THRESHOLD,
        reason="",
        usage=usage,
        probabilities=probabilities,
    )

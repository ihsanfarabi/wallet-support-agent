from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from .support import Context, escalate, format_usd, request_refund

POLICIES = {path.stem: path.read_text() for path in sorted((Path(__file__).parent / "policies").glob("*.md"))}


def _tool(name: str, description: str, **properties: dict) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "strict": True,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": list(properties),
                "additionalProperties": False,
            },
        },
    }


TRANSACTION_ID = {"type": "string", "description": "For example, TRX-101"}

TOOLS = [
    _tool("list_transactions", "List the signed-in customer's 20 most recent transactions."),
    _tool(
        "get_transaction",
        "Get one of the signed-in customer's transactions, including whether it was refunded.",
        transaction_id=TRANSACTION_ID,
    ),
    _tool(
        "read_policy",
        "Read a company policy. Use this before answering a question about rules, fees, limits, or timing.",
        topic={"type": "string", "enum": list(POLICIES)},
    ),
    _tool(
        "request_refund",
        "Request a refund for a failed transfer. The system checks the rules and decides. It may refund the "
        "money, reject the request, or create a support ticket. The result says which one happened.",
        transaction_id=TRANSACTION_ID,
    ),
    _tool(
        "escalate",
        "Create a ticket for support staff. Use this when a policy requires their review or the customer asks "
        "for a person. If request_refund already created a ticket for the problem, do not create another.",
        summary={"type": "string", "description": "What the customer needs and what you found"},
    ),
]


def run_tool(ctx: Context, name: str, args: dict) -> dict:
    match name:
        case "list_transactions":
            rows = ctx.conn.execute(
                "select * from transactions where customer_id = ? order by created_at desc limit 20",
                (ctx.customer_id,),
            )
            return {"now": ctx.now.isoformat(), "transactions": [_transaction(ctx, row) for row in rows.fetchall()]}
        case "get_transaction":
            row = ctx.conn.execute(
                "select * from transactions where id = ? and customer_id = ?",
                (args["transaction_id"], ctx.customer_id),
            ).fetchone()
            return {"now": ctx.now.isoformat(), **_transaction(ctx, row)} if row else {"error": "not_found"}
        case "read_policy":
            if args["topic"] not in POLICIES:
                raise ValueError(f"Unknown policy: {args['topic']}")
            title, text = POLICIES[args["topic"]].split("\n", 1)
            return {"title": title.removeprefix("# "), "text": text.strip()}
        case "request_refund":
            refund = request_refund(ctx, args["transaction_id"])
            result = asdict(refund)
            if refund.amount is not None:
                result["amount_display"] = format_usd(refund.amount)
            return result
        case "escalate":
            return {"ticket_id": escalate(ctx, args["summary"])}
    raise ValueError(f"Unknown tool: {name}")


def _transaction(ctx: Context, row) -> dict:
    refund = ctx.conn.execute("select 1 from refunds where transaction_id = ?", (row["id"],)).fetchone()
    review = ctx.conn.execute(
        "select coalesce(decision, 'pending') from refund_reviews where transaction_id = ?", (row["id"],)
    ).fetchone()
    created = datetime.fromisoformat(row["created_at"])
    return {
        "id": row["id"],
        "created_at": row["created_at"],
        "date": f"{created.day} {created:%B %Y}",  # Ready to quote, so the model doesn't have to convert it.
        "amount": row["amount"],
        "amount_display": format_usd(row["amount"]),
        "counterparty": row["counterparty"],
        "status": row["status"],
        "deducted": bool(row["deducted"]),
        "note": row["note"],
        "refunded": refund is not None,
        "refund_review": review and review[0],
    }

"""Issue a local wallet token bound to a customer and conversation."""

import argparse
import hashlib
import os
import secrets
import shlex
import sqlite3
import uuid
from contextlib import closing
from datetime import UTC, datetime, timedelta

from .db import DEFAULT_DB_PATH, connect

RESOURCE_URL = "http://localhost:8000/mcp"


def public_url() -> str:
    """The address external MCP clients use. Set WALLET_MCP_URL when the app runs on another host or port."""
    return os.environ.get("WALLET_MCP_URL", RESOURCE_URL)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue_token(conn: sqlite3.Connection, customer_id: str, conversation_id: str, now: datetime,
                ttl: timedelta = timedelta(hours=24)) -> str:
    token = secrets.token_urlsafe(32)
    conn.execute(
        "insert into mcp_tokens (token_hash, customer_id, conversation_id, scopes, expires_at) values (?, ?, ?, 'wallet', ?)",
        (token_hash(token), customer_id, conversation_id, int((now + ttl).timestamp())),
    )
    return token


def revoke_token(conn: sqlite3.Connection, token: str) -> None:
    conn.execute("delete from mcp_tokens where token_hash = ?", (token_hash(token),))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("customer")
    parser.add_argument("--database", default=DEFAULT_DB_PATH)
    args = parser.parse_args()
    with closing(connect(args.database)) as conn:
        if not conn.execute("select 1 from customers where id = ?", (args.customer,)).fetchone():
            parser.error("Unknown customer. Start the wallet app to create the sample accounts.")
        token = issue_token(conn, args.customer, uuid.uuid4().hex, datetime.now(UTC))
    print(token)
    print(shlex.join(["claude", "mcp", "add", "--transport", "http", "wallet", public_url(),
                      "--header", f"Authorization: Bearer {token}"]))


if __name__ == "__main__":
    main()

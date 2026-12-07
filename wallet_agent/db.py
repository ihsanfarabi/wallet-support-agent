import sqlite3

DEFAULT_DB_PATH = "wallet-usd.db"  # Keep earlier demo databases in their original currency.

SCHEMA = """
create table if not exists customers (
    id text primary key,
    name text not null,
    balance integer not null
);
create table if not exists mcp_tokens (
    token_hash text primary key,
    customer_id text not null references customers(id) on delete cascade,
    conversation_id text not null,
    scopes text not null,
    expires_at integer not null
);
create table if not exists transactions (
    id text primary key,
    customer_id text not null references customers(id),
    created_at text not null,
    amount integer not null,
    counterparty text not null,
    status text not null check (status in ('completed', 'processing', 'failed')),
    deducted integer not null,
    note text not null
);
create table if not exists refunds (
    id integer primary key,
    transaction_id text not null unique references transactions(id),
    amount integer not null,
    created_at text not null
);
create table if not exists tickets (
    id integer primary key,
    conversation_id text not null unique,
    customer_id text not null references customers(id),
    reason text not null,
    created_at text not null
);
create table if not exists refund_reviews (
    transaction_id text primary key references transactions(id),
    ticket_id integer not null references tickets(id),
    reason text not null,
    decision text check (decision in ('approved', 'declined'))
);
create table if not exists steps (
    id integer primary key,
    conversation_id text not null,
    kind text not null,
    payload text not null,
    created_at text not null
);
"""


def connect(path: str) -> sqlite3.Connection:
    # A streamed response can move between worker threads, one at a time.
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("pragma foreign_keys = on")
    conn.executescript(SCHEMA)
    return conn

"""Expose the customer wallet tools over authenticated MCP Streamable HTTP."""

import json
import sqlite3
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import datetime

from jsonschema import Draft202012Validator
from mcp.server import Server
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

from .mcp_token import RESOURCE_URL, token_hash
from .support import Context
from .tools import TOOLS, run_tool

type OpenConnection = Callable[[], AbstractContextManager[sqlite3.Connection]]
type Clock = Callable[[], datetime]

WALLET_TOOLS = [
    Tool(name=fn["name"], description=fn["description"], input_schema=fn["parameters"])
    for fn in (tool["function"] for tool in TOOLS)
]
VALIDATORS = {tool.name: Draft202012Validator(tool.input_schema) for tool in WALLET_TOOLS}


class WalletVerifier:
    def __init__(self, open_conn: OpenConnection, clock: Clock, resource_url: str):
        self.open_conn = open_conn
        self.clock = clock
        self.resource_url = resource_url

    async def verify_token(self, token: str) -> AccessToken | None:
        with self.open_conn() as conn:
            row = conn.execute(
                "select * from mcp_tokens where token_hash = ? and expires_at > ?",
                (token_hash(token), self.clock().timestamp()),
            ).fetchone()
        if row is None:
            return None
        # SQLite checks expiry against the same clock used for the wallet or replay.
        return AccessToken(token=token, client_id=row["conversation_id"], subject=row["customer_id"],
                           resource=self.resource_url, scopes=row["scopes"].split())


def tool_error(message: str) -> CallToolResult:
    return CallToolResult(is_error=True, content=[TextContent(type="text", text=message)])


def create_mcp_app(open_conn: OpenConnection, clock: Clock, resource_url: str = RESOURCE_URL):
    async def list_tools(ctx, params):
        return ListToolsResult(tools=WALLET_TOOLS)

    async def call_tool(ctx, params):
        identity = get_access_token()
        if identity is None or not identity.subject or "wallet" not in identity.scopes:
            return tool_error("A wallet token is required.")
        validator = VALIDATORS.get(params.name)
        if validator is None:
            return tool_error(f"Unknown tool: {params.name}")
        args = params.arguments or {}
        if error := next(validator.iter_errors(args), None):
            return tool_error(error.message)
        with open_conn() as conn:
            context = Context(conn, identity.subject, identity.client_id, clock())
            try:
                result = run_tool(context, params.name, args)
            except ValueError as error:
                return tool_error(str(error))
        return CallToolResult(structured_content=result, content=[TextContent(type="text", text=json.dumps(result))])

    server = Server("wallet-support", on_list_tools=list_tools, on_call_tool=call_tool)
    return server.streamable_http_app(
        stateless_http=True, json_response=True,
        token_verifier=WalletVerifier(open_conn, clock, resource_url),
        auth=AuthSettings(issuer_url=resource_url, resource_server_url=resource_url,
                          required_scopes=["wallet"], validate_token_resource=True),
    )

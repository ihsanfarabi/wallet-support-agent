"""A synchronous wallet tool session for one agent turn."""

from contextlib import ExitStack, asynccontextmanager, closing, contextmanager

import httpx2
from anyio.from_thread import BlockingPortal, start_blocking_portal
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from .mcp_server import Clock, OpenConnection, create_mcp_app
from .mcp_token import RESOURCE_URL


@asynccontextmanager
async def _connect(open_conn: OpenConnection, clock: Clock, token: str):
    app = create_mcp_app(open_conn, clock)
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app),
                           headers={"Authorization": f"Bearer {token}"}) as http,
        streamable_http_client(RESOURCE_URL, http_client=http) as streams,
        ClientSession(*streams) as client,
    ):
        await client.initialize()
        yield client


class ToolError(ValueError):
    """A wallet tool refused the call, for example over its arguments. Its message is meant for the model."""


class ToolSession:
    def __init__(self, portal: BlockingPortal, client: ClientSession):
        self.portal = portal
        self.client = client
        self.definitions = [
            {"type": "function", "function": {"name": tool.name, "description": tool.description,
                                              "parameters": tool.input_schema, "strict": True}}
            for tool in portal.call(client.list_tools).tools
        ]

    @classmethod
    @contextmanager
    def open(cls, open_conn: OpenConnection, clock: Clock, token: str):
        # Keep model exceptions in the calling thread when closing the transport task group.
        with start_blocking_portal() as portal, closing(ExitStack()) as transport:
            session = portal.wrap_async_context_manager(_connect(open_conn, clock, token))
            client = transport.enter_context(session)
            yield cls(portal, client)

    def call(self, name: str, args: dict) -> dict:
        result = self.portal.call(self.client.call_tool, name, args)
        if result.is_error:
            raise ToolError(result.content[0].text)
        if result.structured_content is None:
            raise ValueError("The wallet tool returned no structured result.")
        return result.structured_content

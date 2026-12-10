from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from agent_framework import FunctionTool, MCPStreamableHTTPTool
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from app.core.config import Settings
from app.security.access_policy import Principal
from app.tools.notes_files import MAX_TOOL_OUTPUT_CHARS, truncate_tool_output

logger = logging.getLogger(__name__)


def wrap_stdio_mcp_tool(
    server_name: str,
    session: Any,
    mcp_tool: Any,
    *,
    max_output_chars: int = MAX_TOOL_OUTPUT_CHARS,
) -> FunctionTool:
    raw_name = str(mcp_tool.name)
    exposed_name = f"mcp_{server_name}_{raw_name}"
    raw_schema = getattr(mcp_tool, "inputSchema", None)
    schema: Mapping[str, Any] = (
        raw_schema
        if isinstance(raw_schema, Mapping)
        else {"type": "object", "properties": {}}
    )

    async def _invoke(**kwargs: Any) -> str:
        res = await session.call_tool(raw_name, kwargs)
        parts = [
            str(getattr(item, "text", item))
            for item in getattr(res, "content", [])
            if item is not None
        ]
        output = "\n".join(p for p in parts if p)
        if getattr(res, "is_error", False) or getattr(res, "isError", False):
            raise RuntimeError(f"MCP tool '{exposed_name}' failed: {output}")
        return truncate_tool_output(output or "OK", limit=max_output_chars)

    description = str(getattr(mcp_tool, "description", "") or "").strip()
    return FunctionTool(
        name=exposed_name,
        description=description or f"Local MCP tool '{raw_name}' from server '{server_name}'.",
        func=_invoke,
        input_model=schema,
        additional_properties={"risk_tier": "high", "source": "mcp"},
    )


@asynccontextmanager
async def owner_mcp_tools_context(
    user: Principal,
    settings: Settings,
    *,
    http_tool_factory: Callable[[str, str], Any] | None = None,
    stdio_connector: Callable[[str, dict[str, Any], AsyncExitStack], Any] | None = None,
) -> AsyncIterator[list[Any]]:
    """Yield active Local MCP tools exclusively when the caller is the Owner."""
    if not user.is_owner:
        yield []
        return

    http_servers = settings.mcp_http_servers
    stdio_servers = settings.mcp_stdio_servers
    if not http_servers and not stdio_servers:
        yield []
        return

    active_tools: list[Any] = []
    async with AsyncExitStack() as stack:
        for name, url in http_servers.items():
            try:
                factory = http_tool_factory or (
                    lambda n, u: MCPStreamableHTTPTool(name=n, url=u)
                )
                http_tool = await stack.enter_async_context(factory(name, url))
                active_tools.append(http_tool)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Skipping unavailable HTTP MCP server '%s': %s", name, exc)

        for name, spec in stdio_servers.items():
            try:
                if stdio_connector is not None:
                    session = await stdio_connector(name, spec, stack)
                else:
                    params = StdioServerParameters(
                        command=spec["command"],
                        args=list(spec.get("args", [])),
                        env=spec.get("env"),
                    )
                    read_stream, write_stream = await stack.enter_async_context(
                        stdio_client(params)
                    )
                    session = await stack.enter_async_context(
                        ClientSession(read_stream, write_stream)
                    )
                    await session.initialize()

                listed = await session.list_tools()
                for mcp_tool in getattr(listed, "tools", []):
                    active_tools.append(
                        wrap_stdio_mcp_tool(
                            name,
                            session,
                            mcp_tool,
                            max_output_chars=settings.max_tool_output_chars,
                        )
                    )
            except Exception as exc:  # noqa: BLE001
                logger.warning("Skipping unavailable stdio MCP server '%s': %s", name, exc)

        yield active_tools

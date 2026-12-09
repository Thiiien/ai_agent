from dataclasses import dataclass
from typing import Any

from app.core.config import Settings
from app.security.access_policy import Principal
from app.tools.mcp_bridge import owner_mcp_tools_context


@dataclass
class _FakeMcpToolDef:
    name: str
    description: str
    inputSchema: dict[str, Any]


@dataclass
class _FakeTextContent:
    text: str


@dataclass
class _FakeCallResult:
    content: list[_FakeTextContent]
    is_error: bool = False


class _FakeStdioSession:
    async def list_tools(self) -> Any:
        return type(
            "Res",
            (),
            {
                "tools": [
                    _FakeMcpToolDef(
                        name="git_status",
                        description="Check repo status",
                        inputSchema={
                            "type": "object",
                            "properties": {"repo": {"type": "string"}},
                        },
                    )
                ]
            },
        )()

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> _FakeCallResult:
        return _FakeCallResult(content=[_FakeTextContent(text=f"{name}:{arguments.get('repo')}")])


async def test_mcp_bridge_blocks_non_owner_and_wraps_owner_tools() -> None:
    settings = Settings(
        _env_file=None,
        MCP_STDIO_SERVERS='{"git":{"command":"fake-mcp","args":[]}}',
    )

    async def _fake_connector(name: str, spec: dict[str, Any], stack: Any) -> _FakeStdioSession:
        return _FakeStdioSession()

    # Non-owner ('alice') never sees or initializes Local MCP servers
    async with owner_mcp_tools_context(
        Principal.from_user_id("alice"),
        settings,
        stdio_connector=_fake_connector,
    ) as alice_tools:
        assert alice_tools == []

    # Owner receives wrapped FunctionTool with 1500-char safety & high risk metadata
    async with owner_mcp_tools_context(
        Principal.from_user_id("owner"),
        settings,
        stdio_connector=_fake_connector,
    ) as owner_tools:
        assert len(owner_tools) == 1
        tool_obj = owner_tools[0]
        assert tool_obj.name == "mcp_git_git_status"
        assert tool_obj.additional_properties.get("risk_tier") == "high"
        out = await tool_obj.invoke(arguments={"repo": "ai_agent"})
        assert out[0].text == "git_status:ai_agent"


async def test_mcp_bridge_degrades_gracefully_when_server_fails() -> None:
    settings = Settings(
        _env_file=None,
        MCP_STDIO_SERVERS='{"broken":{"command":"nonexistent-binary-xyz","args":[]}}',
    )
    async with owner_mcp_tools_context(
        Principal.from_user_id("owner"),
        settings,
    ) as tools:
        assert tools == []

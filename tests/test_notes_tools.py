from pathlib import Path

import pytest

from app.core.config import Settings
from app.security.access_policy import Principal
from app.tools.notes_files import MAX_TOOL_OUTPUT_CHARS, build_notes_tools


def _text(result: object) -> str:
    if isinstance(result, list) and result:
        return "".join(str(getattr(item, "text", item)) for item in result)
    return str(result)


async def test_notes_tools_lifecycle_truncation_and_closed_user_id(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
    )
    events: list[tuple[str, str, str]] = []

    async def _hook(action: str, uid: str, target: Path) -> None:
        events.append((action, uid, target.name))

    tools = build_notes_tools(
        Principal.from_user_id("alice"),
        settings,
        on_note_changed=_hook,
    )
    by_name = {t.name: t for t in tools}

    # Ensure user_id is NEVER exposed in any tool input schema
    for tool_obj in tools:
        schema_props = tool_obj.parameters().get("properties", {})
        assert "user_id" not in schema_props

    # Write + append
    res1 = await by_name["write_personal_note"].invoke(
        arguments={"filename": "ideas/api.md", "content": "Ý tưởng 1", "append": True}
    )
    assert "ideas/api.md" in _text(res1)

    await by_name["write_personal_note"].invoke(
        arguments={"filename": "ideas/api.md", "content": "Ý tưởng 2", "append": True}
    )

    listing = _text(await by_name["list_sandbox_files"].invoke(arguments={"sub_dir": "."}))
    assert "ideas/api.md" in listing

    read_back = _text(
        await by_name["read_sandbox_file"].invoke(arguments={"path": "ideas/api.md"})
    )
    assert "Ý tưởng 1\nÝ tưởng 2" in read_back

    # Verify 1,500-char hard cap on large file reads
    long_text = "A" * 4000
    await by_name["write_personal_note"].invoke(
        arguments={"filename": "long.txt", "content": long_text, "append": False}
    )
    truncated = _text(await by_name["read_sandbox_file"].invoke(arguments={"path": "long.txt"}))
    assert len(truncated) <= MAX_TOOL_OUTPUT_CHARS
    assert truncated.endswith("...[truncated]")

    # Disallow executable/unsafe extensions
    with pytest.raises(ValueError):
        await by_name["write_personal_note"].invoke(
            arguments={"filename": "bad.bat", "content": "dir", "append": False}
        )

    # Delete fires hook and removes file
    await by_name["delete_sandbox_file"].invoke(arguments={"path": "ideas/api.md"})
    assert not (settings.sandbox_dir / "alice" / "ideas" / "api.md").exists()
    assert ("upsert", "alice", "api.md") in events
    assert ("delete", "alice", "api.md") in events

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

_PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"


@lru_cache(maxsize=8)
def load_prompt_file(filename: str) -> str:
    return (_PROMPTS_DIR / filename).read_text(encoding="utf-8").strip()


def create_personal_assistant(
    chat_client: Any,
    *,
    instructions_extra: str = "",
    tools: list[Any] | None = None,
    middleware: list[Any] | None = None,
) -> Any:
    soul = load_prompt_file("SOUL.md")
    instructions = f"{soul}\n\n{instructions_extra.strip()}" if instructions_extra.strip() else soul
    return chat_client.as_agent(
        name="PersonalAssistant",
        instructions=instructions,
        tools=tools or [],
        middleware=middleware or [],
    )

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated, Any

from agent_framework import tool
from pydantic import Field

from app.core.config import Settings
from app.security.access_policy import Principal
from app.tools.sandbox import is_sensitive_path, resolve_user_sandbox_path

MAX_TOOL_OUTPUT_CHARS = 1500
ALLOWED_NOTE_SUFFIXES = frozenset({".md", ".txt", ".json", ".csv"})

NoteChangedHook = Callable[[str, str, Path], Awaitable[None]]


def truncate_tool_output(text: str, limit: int = MAX_TOOL_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    marker = "\n...[truncated]"
    return text[: max(0, limit - len(marker))] + marker


def build_notes_tools(
    user: Principal,
    settings: Settings,
    on_note_changed: NoteChangedHook | None = None,
) -> list[Any]:
    bound_uid = user.user_id
    sandbox_base = settings.sandbox_dir
    out_limit = settings.max_tool_output_chars

    @tool(description="Liệt kê các tệp ghi chú trong vùng làm việc cá nhân (sandbox).")
    async def list_sandbox_files(
        sub_dir: Annotated[
            str,
            Field(description="Thư mục con tương đối trong sandbox, mặc định '.'"),
        ] = ".",
    ) -> str:
        user_root = resolve_user_sandbox_path(sandbox_base, bound_uid, ".")
        folder = resolve_user_sandbox_path(sandbox_base, bound_uid, sub_dir)
        if not folder.exists():
            return f"Thư mục '{sub_dir}' chưa tồn tại."
        if not folder.is_dir():
            raise ValueError(f"'{sub_dir}' không phải là thư mục.")

        def _scan() -> list[str]:
            entries: list[str] = []
            for item in sorted(folder.rglob("*")):
                if item.is_file() and not is_sensitive_path(item, user_root):
                    entries.append(item.relative_to(user_root).as_posix())
            return entries

        files = await asyncio.to_thread(_scan)
        if not files:
            return "Sandbox hiện chưa có tệp nào."
        return truncate_tool_output("\n".join(files), limit=out_limit)

    @tool(description="Đọc nội dung văn bản của một tệp trong sandbox cá nhân.")
    async def read_sandbox_file(
        path: Annotated[
            str,
            Field(description="Đường dẫn tương đối của tệp cần đọc trong sandbox"),
        ],
    ) -> str:
        target = resolve_user_sandbox_path(sandbox_base, bound_uid, path)
        if not target.is_file():
            raise FileNotFoundError(
                f"Tệp '{path}' không tồn tại. Hãy gọi list_sandbox_files() để kiểm tra tên tệp."
            )
        content = await asyncio.to_thread(target.read_text, "utf-8")
        return truncate_tool_output(content, limit=out_limit)

    @tool(description="Tạo mới hoặc ghi nối nội dung vào tệp ghi chú cá nhân (.md, .txt, .json, .csv).")
    async def write_personal_note(
        filename: Annotated[
            str,
            Field(description="Đường dẫn tệp ghi chú tương đối (.md, .txt, .json, .csv)"),
        ],
        content: Annotated[
            str,
            Field(description="Nội dung văn bản cần lưu"),
        ],
        append: Annotated[
            bool,
            Field(description="True để ghi nối vào cuối tệp, False để ghi đè"),
        ] = True,
    ) -> str:
        user_root = resolve_user_sandbox_path(sandbox_base, bound_uid, ".")
        target = resolve_user_sandbox_path(sandbox_base, bound_uid, filename)
        if target == user_root or target.suffix.lower() not in ALLOWED_NOTE_SUFFIXES:
            allowed = ", ".join(sorted(ALLOWED_NOTE_SUFFIXES))
            raise ValueError(f"Chỉ cho phép ghi tệp văn bản có đuôi: {allowed}")

        def _write() -> int:
            target.parent.mkdir(parents=True, exist_ok=True)
            if append and target.exists():
                existing = target.read_text(encoding="utf-8")
                sep = "" if not existing or existing.endswith("\n") else "\n"
                updated = f"{existing}{sep}{content}"
            else:
                updated = content
            target.write_text(updated, encoding="utf-8")
            return len(updated)

        total_chars = await asyncio.to_thread(_write)
        if on_note_changed is not None:
            await on_note_changed("upsert", bound_uid, target)
        rel = target.relative_to(user_root).as_posix()
        return f"Đã lưu ghi chú '{rel}' ({total_chars} ký tự)."

    @tool(description="Xóa một tệp trong sandbox cá nhân.")
    async def delete_sandbox_file(
        path: Annotated[
            str,
            Field(description="Đường dẫn tương đối của tệp cần xóa trong sandbox"),
        ],
    ) -> str:
        user_root = resolve_user_sandbox_path(sandbox_base, bound_uid, ".")
        target = resolve_user_sandbox_path(sandbox_base, bound_uid, path)
        if target == user_root or not target.is_file():
            raise FileNotFoundError(f"Tệp '{path}' không tồn tại để xóa.")
        await asyncio.to_thread(target.unlink)
        if on_note_changed is not None:
            await on_note_changed("delete", bound_uid, target)
        rel = target.relative_to(user_root).as_posix()
        return f"Đã xóa tệp '{rel}'."

    return [
        list_sandbox_files,
        read_sandbox_file,
        write_personal_note,
        delete_sandbox_file,
    ]

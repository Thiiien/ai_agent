from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Literal

from agent_framework import tool
from pydantic import Field

from app.memory.db import connect_db, run_db
from app.security.access_policy import Principal
from app.tools.notes_files import MAX_TOOL_OUTPUT_CHARS, truncate_tool_output

_VI_WEEKDAYS = (
    "Thứ Hai",
    "Thứ Ba",
    "Thứ Tư",
    "Thứ Năm",
    "Thứ Sáu",
    "Thứ Bảy",
    "Chủ Nhật",
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def build_tasks_time_tools(
    user: Principal,
    db_path: Path,
    *,
    max_output_chars: int = MAX_TOOL_OUTPUT_CHARS,
) -> list[Any]:
    bound_uid = user.user_id

    @tool(description="Lấy ngày, giờ, múi giờ và thứ hiện tại của hệ thống.")
    def get_current_datetime() -> str:
        now = datetime.now().astimezone()
        weekday = _VI_WEEKDAYS[now.weekday()]
        return f"{now.strftime('%Y-%m-%d %H:%M:%S %z')} ({weekday})"

    @tool(
        description=(
            "Quản lý danh sách công việc (Task) thụ động của người dùng: "
            "thêm mới ('add'), liệt kê ('list'), đánh dấu hoàn thành ('complete'), hoặc xóa ('delete')."
        )
    )
    async def manage_todo_task(
        action: Annotated[
            Literal["add", "list", "complete", "delete"],
            Field(description="Hành động cần thực hiện: 'add', 'list', 'complete', hoặc 'delete'"),
        ],
        title: Annotated[
            str,
            Field(description="Tiêu đề công việc (bắt buộc khi action='add')"),
        ] = "",
        task_id: Annotated[
            int,
            Field(description="Mã số ID của Task (bắt buộc khi action='complete' hoặc 'delete')"),
        ] = 0,
        due_date: Annotated[
            str,
            Field(description="Hạn dự kiến hoàn thành dạng YYYY-MM-DD (tùy chọn)"),
        ] = "",
    ) -> str:
        if action == "add":
            clean_title = title.strip()
            if not clean_title:
                raise ValueError("Tham số 'title' không được để trống khi thêm Task mới.")
            clean_due = due_date.strip()
            now = _utc_now_iso()

            def _insert() -> int:
                with connect_db(db_path) as conn:
                    cur = conn.execute(
                        "INSERT INTO tasks (user_id, title, status, due_date, created_at, updated_at) "
                        "VALUES (?, ?, 'pending', ?, ?, ?)",
                        (bound_uid, clean_title, clean_due, now, now),
                    )
                    conn.commit()
                    return int(cur.lastrowid or 0)

            new_id = await run_db(_insert)
            due_note = f" (hạn: {clean_due})" if clean_due else ""
            return f"Đã tạo Task #{new_id}: '{clean_title}'{due_note}."

        if action == "list":
            def _list() -> list[dict[str, Any]]:
                with connect_db(db_path) as conn:
                    rows = conn.execute(
                        "SELECT id, title, status, due_date FROM tasks "
                        "WHERE user_id = ? "
                        "ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END, "
                        "CASE WHEN due_date = '' THEN '9999-99-99' ELSE due_date END ASC, id DESC",
                        (bound_uid,),
                    ).fetchall()
                    return [dict(r) for r in rows]

            items = await run_db(_list)
            if not items:
                return "Hiện chưa có Task nào."
            lines = [
                f"#{item['id']} [{'x' if item['status'] == 'done' else ' '}] {item['title']}"
                + (f" (hạn: {item['due_date']})" if item["due_date"] else "")
                for item in items
            ]
            return truncate_tool_output("\n".join(lines), limit=max_output_chars)

        if task_id <= 0:
            raise ValueError("Tham số 'task_id' phải là số nguyên dương.")

        if action == "complete":
            now = _utc_now_iso()

            def _complete() -> bool:
                with connect_db(db_path) as conn:
                    cur = conn.execute(
                        "UPDATE tasks SET status = 'done', updated_at = ? "
                        "WHERE id = ? AND user_id = ?",
                        (now, task_id, bound_uid),
                    )
                    conn.commit()
                    return cur.rowcount > 0

            if not await run_db(_complete):
                return f"Không tìm thấy Task #{task_id}."
            return f"Đã đánh dấu hoàn thành Task #{task_id}."

        def _delete() -> bool:
            with connect_db(db_path) as conn:
                cur = conn.execute(
                    "DELETE FROM tasks WHERE id = ? AND user_id = ?",
                    (task_id, bound_uid),
                )
                conn.commit()
                return cur.rowcount > 0

        if not await run_db(_delete):
            return f"Không tìm thấy Task #{task_id}."
        return f"Đã xóa Task #{task_id}."

    return [get_current_datetime, manage_todo_task]

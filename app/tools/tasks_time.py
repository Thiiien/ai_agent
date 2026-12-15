from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Literal

from agent_framework import tool
from pydantic import Field

from app.memory.db import connect_db, init_db, run_db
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


async def list_tasks_for_user(db_path: Path, user_id: str) -> list[dict[str, Any]]:
    def _query() -> list[dict[str, Any]]:
        init_db(db_path)
        with connect_db(db_path) as conn:
            rows = conn.execute(
                "SELECT id, title, status, due_date, created_at, updated_at FROM tasks "
                "WHERE user_id = ? "
                "ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END, "
                "CASE WHEN due_date = '' THEN '9999-99-99' ELSE due_date END ASC, id DESC",
                (user_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    return await run_db(_query)


async def create_task_for_user(
    db_path: Path,
    user_id: str,
    *,
    title: str,
    due_date: str = "",
) -> dict[str, Any]:
    clean_title = title.strip()
    if not clean_title:
        raise ValueError("Tham số 'title' không được để trống khi thêm Task mới.")
    clean_due = due_date.strip()
    now = _utc_now_iso()

    def _insert() -> dict[str, Any]:
        init_db(db_path)
        with connect_db(db_path) as conn:
            cur = conn.execute(
                "INSERT INTO tasks (user_id, title, status, due_date, created_at, updated_at) "
                "VALUES (?, ?, 'pending', ?, ?, ?)",
                (user_id, clean_title, clean_due, now, now),
            )
            conn.commit()
            new_id = int(cur.lastrowid or 0)
        return {
            "id": new_id,
            "title": clean_title,
            "status": "pending",
            "due_date": clean_due,
            "created_at": now,
            "updated_at": now,
        }

    return await run_db(_insert)


async def update_task_status_for_user(
    db_path: Path,
    user_id: str,
    *,
    task_id: int,
    task_status: Literal["pending", "done"],
) -> dict[str, Any] | None:
    now = _utc_now_iso()

    def _update() -> dict[str, Any] | None:
        init_db(db_path)
        with connect_db(db_path) as conn:
            cur = conn.execute(
                "UPDATE tasks SET status = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                (task_status, now, task_id, user_id),
            )
            conn.commit()
            if cur.rowcount == 0:
                return None
            row = conn.execute(
                "SELECT id, title, status, due_date, created_at, updated_at FROM tasks "
                "WHERE id = ? AND user_id = ?",
                (task_id, user_id),
            ).fetchone()
            return dict(row) if row is not None else None

    return await run_db(_update)


async def delete_task_for_user(
    db_path: Path,
    user_id: str,
    *,
    task_id: int,
) -> bool:
    def _delete() -> bool:
        init_db(db_path)
        with connect_db(db_path) as conn:
            cur = conn.execute(
                "DELETE FROM tasks WHERE id = ? AND user_id = ?",
                (task_id, user_id),
            )
            conn.commit()
            return cur.rowcount > 0

    return await run_db(_delete)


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
            created = await create_task_for_user(
                db_path,
                bound_uid,
                title=title,
                due_date=due_date,
            )
            due_note = f" (hạn: {created['due_date']})" if created["due_date"] else ""
            return f"Đã tạo Task #{created['id']}: '{created['title']}'{due_note}."

        if action == "list":
            items = await list_tasks_for_user(db_path, bound_uid)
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
            updated = await update_task_status_for_user(
                db_path,
                bound_uid,
                task_id=task_id,
                task_status="done",
            )
            if updated is None:
                return f"Không tìm thấy Task #{task_id}."
            return f"Đã đánh dấu hoàn thành Task #{task_id}."

        if not await delete_task_for_user(db_path, bound_uid, task_id=task_id):
            return f"Không tìm thấy Task #{task_id}."
        return f"Đã xóa Task #{task_id}."

    return [get_current_datetime, manage_todo_task]

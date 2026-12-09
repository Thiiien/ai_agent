from pathlib import Path

from app.memory.db import init_db
from app.security.access_policy import Principal
from app.tools.tasks_time import build_tasks_time_tools


def _text(result: object) -> str:
    if isinstance(result, list) and result:
        return "".join(str(getattr(item, "text", item)) for item in result)
    return str(result)


async def test_tasks_lifecycle_and_user_isolation(tmp_path: Path) -> None:
    db_path = tmp_path / "ai_agent.db"
    init_db(db_path)

    owner_tools = {t.name: t for t in build_tasks_time_tools(Principal.from_user_id("owner"), db_path)}
    alice_tools = {t.name: t for t in build_tasks_time_tools(Principal.from_user_id("alice"), db_path)}

    for tool_obj in owner_tools.values():
        assert "user_id" not in tool_obj.parameters().get("properties", {})

    dt_str = _text(await owner_tools["get_current_datetime"].invoke(arguments={}))
    assert "Thứ" in dt_str or "Chủ Nhật" in dt_str

    added = _text(
        await owner_tools["manage_todo_task"].invoke(
            arguments={"action": "add", "title": "Ôn lại kiến trúc MCP", "due_date": "2026-12-10"}
        )
    )
    assert "Task #1" in added

    # Alice sees empty list and cannot complete or delete Owner's Task #1
    assert "chưa có Task" in _text(
        await alice_tools["manage_todo_task"].invoke(arguments={"action": "list"})
    )
    assert "Không tìm thấy" in _text(
        await alice_tools["manage_todo_task"].invoke(
            arguments={"action": "complete", "task_id": 1}
        )
    )
    assert "Không tìm thấy" in _text(
        await alice_tools["manage_todo_task"].invoke(
            arguments={"action": "delete", "task_id": 1}
        )
    )

    # Owner completes and deletes Task #1
    done_msg = _text(
        await owner_tools["manage_todo_task"].invoke(
            arguments={"action": "complete", "task_id": 1}
        )
    )
    assert "hoàn thành Task #1" in done_msg

    listed = _text(await owner_tools["manage_todo_task"].invoke(arguments={"action": "list"}))
    assert "#1 [x] Ôn lại kiến trúc MCP (hạn: 2026-12-10)" in listed

    del_msg = _text(
        await owner_tools["manage_todo_task"].invoke(
            arguments={"action": "delete", "task_id": 1}
        )
    )
    assert "Đã xóa Task #1" in del_msg

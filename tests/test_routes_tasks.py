from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from tests.test_api_mvp import _MemoryAwareFakeChatClient


def test_user_tasks_rest_crud_and_per_user_isolation(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        API_TOKENS="tok_owner:owner,tok_alice:alice,tok_bob:bob",
    )
    alice_headers = {"Authorization": "Bearer tok_alice"}
    bob_headers = {"Authorization": "Bearer tok_bob"}

    app = create_app(settings=settings, chat_client=_MemoryAwareFakeChatClient())
    with TestClient(app) as client:
        # Initially empty for alice
        r_list0 = client.get("/api/v1/tasks", headers=alice_headers)
        assert r_list0.status_code == 200
        assert r_list0.json() == []

        # Create task for alice
        r_create = client.post(
            "/api/v1/tasks",
            headers=alice_headers,
            json={"title": "Chuẩn bị báo cáo tuần", "due_date": "2026-12-20"},
        )
        assert r_create.status_code == 201
        created = r_create.json()
        assert created["title"] == "Chuẩn bị báo cáo tuần"
        assert created["status"] == "pending"
        assert created["due_date"] == "2026-12-20"
        task_id = created["id"]

        # Bob cannot see, complete, or delete Alice's task
        assert client.get("/api/v1/tasks", headers=bob_headers).json() == []
        assert (
            client.patch(
                f"/api/v1/tasks/{task_id}",
                headers=bob_headers,
                json={"status": "done"},
            ).status_code
            == 404
        )
        assert client.delete(f"/api/v1/tasks/{task_id}", headers=bob_headers).status_code == 404

        # Alice marks task done
        r_done = client.patch(
            f"/api/v1/tasks/{task_id}",
            headers=alice_headers,
            json={"status": "done"},
        )
        assert r_done.status_code == 200
        assert r_done.json()["status"] == "done"

        # Alice lists and sees updated status
        listed = client.get("/api/v1/tasks", headers=alice_headers).json()
        assert len(listed) == 1
        assert listed[0]["id"] == task_id
        assert listed[0]["status"] == "done"

        # Alice deletes task
        r_del = client.delete(f"/api/v1/tasks/{task_id}", headers=alice_headers)
        assert r_del.status_code == 200
        assert r_del.json() == {"deleted": True, "task_id": task_id}
        assert client.get("/api/v1/tasks", headers=alice_headers).json() == []

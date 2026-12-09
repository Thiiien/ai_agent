from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


def test_memory_crud_endpoints_and_user_isolation(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        API_TOKENS="tok_owner:owner,tok_alice:alice",
    )
    owner_hdr = {"Authorization": "Bearer tok_owner"}
    alice_hdr = {"Authorization": "Bearer tok_alice"}

    with TestClient(create_app(settings=settings)) as client:
        # Empty payload rejected
        assert client.post("/api/v1/memory", headers=owner_hdr, json={}).status_code == 422

        created = client.post(
            "/api/v1/memory",
            headers=owner_hdr,
            json={
                "profile": "Chủ hệ thống ai_agent",
                "category": "preference",
                "fact": "Ưu tiên viết test pytest gọn nhẹ",
            },
        )
        assert created.status_code == 200
        mem_id = created.json()["memory_id"]
        assert created.json()["created"] is True

        # Query filter works for Owner
        queried = client.get("/api/v1/memory?q=pytest", headers=owner_hdr)
        assert queried.status_code == 200
        assert queried.json()["profile"] == "Chủ hệ thống ai_agent"
        assert len(queried.json()["facts"]) == 1

        # Alice sees clean empty memory and cannot delete Owner's memory_id
        alice_view = client.get("/api/v1/memory", headers=alice_hdr).json()
        assert alice_view == {"profile": "", "facts": []}
        assert client.delete(f"/api/v1/memory/{mem_id}", headers=alice_hdr).status_code == 404

        # Owner exercises Right to Forget
        assert client.delete(f"/api/v1/memory/{mem_id}", headers=owner_hdr).status_code == 200
        assert client.get("/api/v1/memory", headers=owner_hdr).json()["facts"] == []

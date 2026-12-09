from pathlib import Path

import chromadb
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


async def _unit_embed(texts: list[str]) -> list[list[float]]:
    return [[0.3, 0.4, 0.5] for _ in texts]


def test_knowledge_ingest_upload_and_search_permissions(tmp_path: Path) -> None:
    uploads = tmp_path / "data" / "knowledge_uploads"
    uploads.mkdir(parents=True)
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
        API_TOKENS="tok_owner:owner,tok_alice:alice,tok_bob:bob",
    )
    app = create_app(
        settings=settings,
        embed_fn=_unit_embed,
    )
    owner_hdr = {"Authorization": "Bearer tok_owner"}
    alice_hdr = {"Authorization": "Bearer tok_alice"}
    bob_hdr = {"Authorization": "Bearer tok_bob"}

    with TestClient(app) as client:
        # Non-owner cannot call /ingest or /upload
        assert (
            client.post(
                "/api/v1/knowledge/ingest",
                headers=alice_hdr,
                json={"path": str(uploads)},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/knowledge/upload",
                headers=alice_hdr,
                files={"file": ("doc.md", b"# Test", "text/markdown")},
            ).status_code
            == 403
        )

        # Owner uploads a restricted Markdown document shared only with Alice
        up = client.post(
            "/api/v1/knowledge/upload",
            headers=owner_hdr,
            files={"file": ("shared_plan.md", "# Kế hoạch\nMã dự án PRJ_ALPHA_99.".encode("utf-8"), "text/markdown")},
            data={"visibility": "restricted", "allowed_users": "alice"},
        )
        assert up.status_code == 200
        assert up.json()["total_chunks"] >= 1

        # Owner rejected if trying to ingest outside ALLOWED_INGEST_DIRS
        outside = tmp_path / "outside.md"
        outside.write_text("Outside", encoding="utf-8")
        assert (
            client.post(
                "/api/v1/knowledge/ingest",
                headers=owner_hdr,
                json={"path": str(outside)},
            ).status_code
            == 403
        )

        # Alice finds PRJ_ALPHA_99; Bob gets empty hits
        alice_hits = client.post(
            "/api/v1/knowledge/search",
            headers=alice_hdr,
            json={"query": "PRJ_ALPHA_99"},
        ).json()["hits"]
        assert len(alice_hits) == 1
        assert alice_hits[0]["source"] == "shared_plan.md"

        bob_hits = client.post(
            "/api/v1/knowledge/search",
            headers=bob_hdr,
            json={"query": "PRJ_ALPHA_99"},
        ).json()["hits"]
        assert bob_hits == []

from pathlib import Path

import pytest

from app.tools.sandbox import resolve_allowed_ingest_path, resolve_user_sandbox_path


@pytest.mark.parametrize(
    "malicious_path",
    [
        "../../.env",
        "../alice/secret.md",
        ".env",
        ".env.production",
        ".git/config",
        ".ssh/id_rsa",
        "keys/agent.pem",
        "notes/private.key",
        "backup/ai_agent.db",
        "backup/dump.sqlite3",
        "C:/Windows/System32/drivers/etc/hosts",
        "/etc/passwd",
    ],
)
def test_sandbox_blocks_traversal_and_sensitive_files(
    tmp_path: Path, malicious_path: str
) -> None:
    with pytest.raises(PermissionError):
        resolve_user_sandbox_path(tmp_path / "sandbox", "owner", malicious_path)


def test_sandbox_isolates_per_user_subdirectories(tmp_path: Path) -> None:
    base = tmp_path / "sandbox"
    owner_note = resolve_user_sandbox_path(base, "owner", "notes/plan.md")
    alice_note = resolve_user_sandbox_path(base, "alice", "notes/plan.md")

    assert owner_note != alice_note
    assert owner_note.parent.parent.name == "owner"
    assert alice_note.parent.parent.name == "alice"


def test_allowed_ingest_path_whitelist_and_sensitive_filter(tmp_path: Path) -> None:
    uploads = tmp_path / "knowledge_uploads"
    uploads.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()

    ok_doc = uploads / "guide.md"
    ok_doc.write_text("# Guide", encoding="utf-8")
    assert resolve_allowed_ingest_path(ok_doc, [uploads]) == ok_doc.resolve()

    with pytest.raises(PermissionError):
        resolve_allowed_ingest_path(outside / "leak.md", [uploads])

    with pytest.raises(PermissionError):
        resolve_allowed_ingest_path(uploads / ".env.local", [uploads])

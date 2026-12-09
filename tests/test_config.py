from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import Settings


def test_default_settings_and_dir_creation(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
    )
    assert settings.api_tokens == {}
    assert settings.local_llm_model_id == "ai-agent-llm"
    assert settings.local_embedding_model_id == "bge-m3"

    settings.ensure_data_dirs()
    assert (tmp_path / "data" / "workspace_sandbox" / "owner").is_dir()
    assert (tmp_path / "data" / "knowledge_uploads").is_dir()
    assert (tmp_path / "data" / "chroma").is_dir()
    assert (tmp_path / "data" / "keys").is_dir()


def test_parse_api_tokens_and_allowed_ingest_dirs() -> None:
    settings = Settings(
        _env_file=None,
        ALLOWED_INGEST_DIRS="./docs_a, C:/notes/b ; ./docs_c",
        API_TOKENS="tok_owner:owner, tok_alice:alice_01",
    )
    assert settings.allowed_ingest_dirs == [
        Path("./docs_a"),
        Path("C:/notes/b"),
        Path("./docs_c"),
    ]
    assert settings.api_tokens == {
        "tok_owner": "owner",
        "tok_alice": "alice_01",
    }


@pytest.mark.parametrize(
    "bad_tokens",
    [
        "missing_colon_entry",
        ":owner",
        "tok_bad:../owner",
        "tok_bad:alice/../../root",
    ],
)
def test_rejects_malformed_or_traversal_api_tokens(bad_tokens: str) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, API_TOKENS=bad_tokens)

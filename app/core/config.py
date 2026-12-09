from __future__ import annotations

import re
from pathlib import Path

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

USER_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


def validate_user_id(user_id: str) -> str:
    if not USER_ID_PATTERN.fullmatch(user_id):
        raise ValueError(f"Invalid user_id '{user_id}': must match ^[a-zA-Z0-9_-]{{1,64}}$")
    return user_id


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    local_llm_base_url: str = "http://localhost:11434/v1"
    local_llm_api_key: str = "local-not-required"
    local_llm_model_id: str = "ai-agent-llm"
    local_embedding_model_id: str = "bge-m3"
    local_llm_timeout_seconds: float = 120.0

    data_dir: Path = Path("./data")
    sandbox_dir: Path = Path("./data/workspace_sandbox")
    allowed_ingest_dirs_raw: str = Field(
        default="./data/knowledge_uploads",
        validation_alias=AliasChoices("allowed_ingest_dirs_raw", "ALLOWED_INGEST_DIRS"),
    )

    backend_host: str = "127.0.0.1"
    backend_port: int = 8000
    api_tokens_raw: str = Field(
        default="",
        validation_alias=AliasChoices("api_tokens_raw", "API_TOKENS"),
    )

    @property
    def allowed_ingest_dirs(self) -> list[Path]:
        parts = re.split(r"[,;]", self.allowed_ingest_dirs_raw)
        return [Path(p.strip()) for p in parts if p.strip()]

    @property
    def api_tokens(self) -> dict[str, str]:
        raw = self.api_tokens_raw.strip()
        if not raw:
            return {}
        mapping: dict[str, str] = {}
        for entry in raw.split(","):
            item = entry.strip()
            if not item:
                continue
            if ":" not in item:
                raise ValueError("Invalid API_TOKENS entry: expected 'token:user_id'")
            token, user_id = item.split(":", 1)
            token = token.strip()
            user_id = validate_user_id(user_id.strip())
            if not token:
                raise ValueError("API token cannot be empty")
            mapping[token] = user_id
        return mapping

    @model_validator(mode="after")
    def _validate_trust_boundaries(self) -> Settings:
        _ = self.api_tokens
        return self

    def ensure_data_dirs(self) -> None:
        for directory in (
            self.data_dir,
            self.sandbox_dir / "owner",
            self.data_dir / "knowledge_uploads",
            self.data_dir / "chroma",
            self.data_dir / "keys",
        ):
            directory.mkdir(parents=True, exist_ok=True)

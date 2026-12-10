from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from pydantic import AliasChoices, Field, PrivateAttr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

USER_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
DOMAIN_PATTERN = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)
_BLOCKED_DOMAIN_SUFFIXES = (".local", ".internal", ".lan", ".home", ".arpa", ".localhost")


def validate_user_id(user_id: str) -> str:
    if not USER_ID_PATTERN.fullmatch(user_id):
        raise ValueError(f"Invalid user_id '{user_id}': must match ^[a-zA-Z0-9_-]{{1,64}}$")
    return user_id


def normalize_domain_entry(raw: str) -> str:
    item = raw.strip().lower()
    if item.startswith(("https://", "http://")):
        item = item.split("://", 1)[1]
    item = item.split("/", 1)[0].split(":", 1)[0].lstrip(".")
    if not item:
        return ""
    if item == "localhost" or item.endswith(_BLOCKED_DOMAIN_SUFFIXES):
        raise ValueError(f"Local/internal domain '{raw}' is not allowed in ALLOWED_WEB_DOMAINS")
    if all(part.isdigit() for part in item.split(".")):
        raise ValueError(f"IP literal '{raw}' is not allowed in ALLOWED_WEB_DOMAINS; use domain names")
    if not DOMAIN_PATTERN.fullmatch(item):
        raise ValueError(f"Invalid domain '{raw}' in ALLOWED_WEB_DOMAINS")
    return item


def parse_domain_allowlist(raw_items: str | list[str]) -> list[str]:
    parts = (
        re.split(r"[,;\s]+", raw_items)
        if isinstance(raw_items, str)
        else [str(x) for x in raw_items]
    )
    cleaned: list[str] = []
    seen: set[str] = set()
    for part in parts:
        if not part.strip():
            continue
        dom = normalize_domain_entry(part)
        if dom and dom not in seen:
            seen.add(dom)
            cleaned.append(dom)
    return cleaned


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
    local_llm_timeout_seconds: float = 180.0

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
    mcp_http_servers_raw: str = Field(
        default="",
        validation_alias=AliasChoices("mcp_http_servers_raw", "MCP_HTTP_SERVERS"),
    )
    mcp_stdio_servers_json: str = Field(
        default="",
        validation_alias=AliasChoices("mcp_stdio_servers_json", "MCP_STDIO_SERVERS"),
    )
    enable_web_search: bool = Field(
        default=False,
        validation_alias=AliasChoices("enable_web_search", "ENABLE_WEB_SEARCH"),
    )
    allowed_web_domains_raw: str = Field(
        default="",
        validation_alias=AliasChoices("allowed_web_domains_raw", "ALLOWED_WEB_DOMAINS"),
    )
    searxng_base_url: str = Field(
        default="",
        validation_alias=AliasChoices("searxng_base_url", "SEARXNG_BASE_URL"),
    )
    _web_transport: Any = PrivateAttr(default=None)
    _dns_resolver: Any = PrivateAttr(default=None)

    @property
    def allowed_web_domains(self) -> list[str]:
        return parse_domain_allowlist(self.allowed_web_domains_raw)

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

    @property
    def mcp_http_servers(self) -> dict[str, str]:
        raw = self.mcp_http_servers_raw.strip()
        if not raw:
            return {}
        servers: dict[str, str] = {}
        for entry in raw.split(","):
            item = entry.strip()
            if not item:
                continue
            if "=" not in item:
                raise ValueError("Invalid MCP_HTTP_SERVERS entry: expected 'name=url'")
            name, url = item.split("=", 1)
            clean_name = validate_user_id(name.strip())
            clean_url = url.strip()
            if not clean_url.startswith(("http://", "https://")):
                raise ValueError(f"Invalid MCP HTTP URL '{clean_url}'")
            servers[clean_name] = clean_url
        return servers

    @property
    def mcp_stdio_servers(self) -> dict[str, dict[str, Any]]:
        raw = self.mcp_stdio_servers_json.strip()
        if not raw:
            return {}
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError("MCP_STDIO_SERVERS must be a JSON object")
        validated: dict[str, dict[str, Any]] = {}
        for name, spec in parsed.items():
            clean_name = validate_user_id(str(name))
            if not isinstance(spec, dict) or not isinstance(spec.get("command"), str):
                raise ValueError(f"MCP stdio server '{clean_name}' requires string 'command'")
            validated[clean_name] = spec
        return validated

    @model_validator(mode="after")
    def _validate_trust_boundaries(self) -> Settings:
        _ = self.api_tokens
        _ = self.mcp_http_servers
        _ = self.mcp_stdio_servers
        _ = self.allowed_web_domains
        if self.searxng_base_url.strip() and not self.searxng_base_url.strip().startswith(
            ("http://", "https://")
        ):
            raise ValueError("SEARXNG_BASE_URL must start with http:// or https://")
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

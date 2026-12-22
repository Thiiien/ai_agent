from __future__ import annotations

import ipaddress
import json
import os
import re
from pathlib import Path
from typing import Any, Literal

from dotenv import dotenv_values
from pydantic import AliasChoices, Field, PrivateAttr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

USER_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
OLLAMA_KEEP_ALIVE_PATTERN = re.compile(r"^-?(?:(?:\d+(?:\.\d+)?|\.\d+)(?:ns|us|ms|s|m|h))+$")
DOMAIN_PATTERN = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)
_BLOCKED_DOMAIN_SUFFIXES = (".local", ".internal", ".lan", ".home", ".arpa", ".localhost")
_LOOPBACK_HOST_NAMES = frozenset({"localhost", "127.0.0.1", "::1", "testclient"})
_PACKAGE_ROOT = Path(__file__).resolve().parents[2]


def _read_dotenv_value(env_path: Path, key: str) -> str:
    if not env_path.is_file():
        return ""
    val = dotenv_values(env_path, encoding="utf-8").get(key)
    return val.strip() if isinstance(val, str) else ""


def resolve_runtime_dir(
    subdir: str,
    configured_root: str | Path | None = None,
) -> Path:
    candidates: list[Path] = []
    runtime_root = str(configured_root).strip() if configured_root is not None else ""
    if not runtime_root:
        runtime_root = os.environ.get("AEGIS_RUNTIME_DIR", "").strip()
    if not runtime_root and configured_root is None:
        runtime_root = _read_dotenv_value(Path.cwd() / ".env", "AEGIS_RUNTIME_DIR")
    if runtime_root:
        candidates.append(Path(runtime_root).expanduser() / subdir)
    candidates.append(_PACKAGE_ROOT / subdir)
    candidates.append(Path.cwd() / subdir)
    for candidate in candidates:
        if candidate.is_dir():
            return candidate.resolve()
    return candidates[0].resolve()


def is_loopback_host(raw_host: str) -> bool:
    token = (raw_host or "").strip().lower()
    if token.startswith("[") and "]" in token:
        token = token[1 : token.index("]")]
    elif token.count(":") == 1:
        host_part, port_part = token.rsplit(":", 1)
        if port_part.isdigit():
            token = host_part
    if not token:
        return False
    if token in _LOOPBACK_HOST_NAMES:
        return True
    try:
        return ipaddress.ip_address(token).is_loopback
    except ValueError:
        return False


def validate_user_id(user_id: str) -> str:
    if not USER_ID_PATTERN.fullmatch(user_id):
        raise ValueError(f"Invalid user_id '{user_id}': must match ^[a-zA-Z0-9_-]{{1,64}}$")
    return user_id


def validate_ollama_keep_alive(raw: str) -> str:
    if isinstance(raw, str) and not any(ord(ch) < 32 for ch in raw):
        clean = raw.strip()
        if clean in {"-1", "0"} or OLLAMA_KEEP_ALIVE_PATTERN.fullmatch(clean):
            return clean
    raise ValueError(
        f"Invalid LOCAL_LLM_KEEP_ALIVE {raw!r}: must be '-1', '0', or an Ollama duration (e.g. '30m', '1.5h', '-1m')"
    )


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
    local_embedding_base_url: str = Field(
        default="",
        validation_alias=AliasChoices("local_embedding_base_url", "LOCAL_EMBEDDING_BASE_URL"),
    )
    local_embedding_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("local_embedding_api_key", "LOCAL_EMBEDDING_API_KEY"),
    )
    local_llm_timeout_seconds: float = 180.0
    local_llm_keep_alive: str = Field(
        default="30m",
        validation_alias=AliasChoices("local_llm_keep_alive", "LOCAL_LLM_KEEP_ALIVE"),
    )
    embedding_connect_timeout_seconds: float = Field(
        default=0.25,
        ge=0.05,
        le=30.0,
        validation_alias=AliasChoices(
            "embedding_connect_timeout_seconds",
            "EMBEDDING_CONNECT_TIMEOUT_SECONDS",
        ),
    )
    embedding_circuit_cooldown_seconds: float = Field(
        default=60.0,
        ge=0.1,
        le=3600.0,
        validation_alias=AliasChoices(
            "embedding_circuit_cooldown_seconds",
            "EMBEDDING_CIRCUIT_COOLDOWN_SECONDS",
        ),
    )
    model_knowledge_cutoff: str = Field(
        default="10/2023",
        min_length=2,
        max_length=32,
        validation_alias=AliasChoices("model_knowledge_cutoff", "MODEL_KNOWLEDGE_CUTOFF"),
    )

    aegis_runtime_dir: str = Field(
        default="",
        validation_alias=AliasChoices("aegis_runtime_dir", "AEGIS_RUNTIME_DIR"),
    )
    data_dir: Path = Path("./data")
    sandbox_dir: Path = Path("./data/workspace_sandbox")
    allowed_ingest_dirs_raw: str = Field(
        default="./data/knowledge_uploads",
        validation_alias=AliasChoices("allowed_ingest_dirs_raw", "ALLOWED_INGEST_DIRS"),
    )

    backend_host: str = "127.0.0.1"
    backend_port: int = 8000
    public_base_url: str = Field(
        default="",
        validation_alias=AliasChoices("public_base_url", "PUBLIC_BASE_URL"),
    )
    api_tokens_raw: str = Field(
        default="",
        validation_alias=AliasChoices("api_tokens_raw", "API_TOKENS"),
    )
    voice_station_token: str = Field(
        default="",
        validation_alias=AliasChoices("voice_station_token", "VOICE_STATION_TOKEN"),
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
    web_search_html_url: str = Field(
        default="https://html.duckduckgo.com/html/",
        validation_alias=AliasChoices("web_search_html_url", "WEB_SEARCH_HTML_URL"),
    )
    rag_child_max_chars: int = Field(
        default=450,
        ge=150,
        le=2000,
        validation_alias=AliasChoices("rag_child_max_chars", "RAG_CHILD_MAX_CHARS"),
    )
    rag_parent_max_chars: int = Field(
        default=1600,
        ge=300,
        le=6000,
        validation_alias=AliasChoices("rag_parent_max_chars", "RAG_PARENT_MAX_CHARS"),
    )
    rag_query_planner: Literal["direct", "llm_multi_query"] = Field(
        default="direct",
        validation_alias=AliasChoices("rag_query_planner", "RAG_QUERY_PLANNER"),
    )
    rag_reranker_mode: Literal["heuristic", "cross_encoder"] = Field(
        default="heuristic",
        validation_alias=AliasChoices("rag_reranker_mode", "RAG_RERANKER_MODE"),
    )
    rag_reranker_url: str = Field(
        default="",
        validation_alias=AliasChoices("rag_reranker_url", "RAG_RERANKER_URL"),
    )
    rag_reranker_model: str = Field(
        default="BAAI/bge-reranker-v2-m3",
        validation_alias=AliasChoices("rag_reranker_model", "RAG_RERANKER_MODEL"),
    )
    max_history_approx_tokens: int = Field(
        default=2200,
        ge=400,
        le=64000,
        validation_alias=AliasChoices("max_history_approx_tokens", "MAX_HISTORY_APPROX_TOKENS"),
    )
    target_post_compact_tokens: int = Field(
        default=1200,
        ge=200,
        le=32000,
        validation_alias=AliasChoices("target_post_compact_tokens", "TARGET_POST_COMPACT_TOKENS"),
    )
    max_history_messages: int = Field(
        default=16,
        ge=4,
        le=200,
        validation_alias=AliasChoices("max_history_messages", "MAX_HISTORY_MESSAGES"),
    )
    max_tool_output_chars: int = Field(
        default=1500,
        ge=300,
        le=32000,
        validation_alias=AliasChoices("max_tool_output_chars", "MAX_TOOL_OUTPUT_CHARS"),
    )
    max_plan_steps: int = Field(
        default=4,
        ge=1,
        le=12,
        validation_alias=AliasChoices("max_plan_steps", "MAX_PLAN_STEPS"),
    )
    google_oauth_client_id: str = Field(
        default="",
        validation_alias=AliasChoices("google_oauth_client_id", "GOOGLE_OAUTH_CLIENT_ID"),
    )
    google_oauth_client_secret: str = Field(
        default="",
        validation_alias=AliasChoices("google_oauth_client_secret", "GOOGLE_OAUTH_CLIENT_SECRET"),
    )
    google_oauth_redirect_uri: str = Field(
        default="",
        validation_alias=AliasChoices("google_oauth_redirect_uri", "GOOGLE_OAUTH_REDIRECT_URI"),
    )
    connector_vault_key_path: str = Field(
        default="",
        validation_alias=AliasChoices("connector_vault_key_path", "CONNECTOR_VAULT_KEY_PATH"),
    )
    agent_desktop_binary: str = Field(
        default="agent-desktop",
        validation_alias=AliasChoices("agent_desktop_binary", "AGENT_DESKTOP_BINARY"),
    )
    agent_desktop_call_timeout_seconds: float = Field(
        default=15.0,
        ge=0.1,
        le=120.0,
        validation_alias=AliasChoices(
            "agent_desktop_call_timeout_seconds",
            "AGENT_DESKTOP_CALL_TIMEOUT_SECONDS",
        ),
    )
    agent_desktop_max_output_chars: int = Field(
        default=6000,
        ge=256,
        le=32000,
        validation_alias=AliasChoices(
            "agent_desktop_max_output_chars",
            "AGENT_DESKTOP_MAX_OUTPUT_CHARS",
        ),
    )
    agent_desktop_session: str = Field(
        default="",
        validation_alias=AliasChoices("agent_desktop_session", "AGENT_DESKTOP_SESSION"),
    )
    _web_transport: Any = PrivateAttr(default=None)
    _dns_resolver: Any = PrivateAttr(default=None)
    _rerank_transport: Any = PrivateAttr(default=None)
    _bridge_transport: Any = PrivateAttr(default=None)

    @property
    def effective_embedding_base_url(self) -> str:
        return (self.local_embedding_base_url.strip() or self.local_llm_base_url).rstrip("/")

    @property
    def effective_embedding_api_key(self) -> str:
        return self.local_embedding_api_key.strip() or self.local_llm_api_key

    @property
    def resolved_connector_vault_key_path(self) -> Path:
        raw = self.connector_vault_key_path.strip()
        if raw:
            candidate = Path(raw).expanduser()
            return candidate if candidate.is_absolute() else (self.data_dir / candidate)
        return self.data_dir / "keys" / "connector_vault.key"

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
        self.local_llm_keep_alive = validate_ollama_keep_alive(self.local_llm_keep_alive)
        if self.public_base_url.strip() and not self.public_base_url.strip().startswith(
            ("http://", "https://")
        ):
            raise ValueError("PUBLIC_BASE_URL must start with http:// or https://")
        if self.local_embedding_base_url.strip() and not self.local_embedding_base_url.strip().startswith(
            ("http://", "https://")
        ):
            raise ValueError("LOCAL_EMBEDDING_BASE_URL must start with http:// or https://")
        if self.searxng_base_url.strip() and not self.searxng_base_url.strip().startswith(
            ("http://", "https://")
        ):
            raise ValueError("SEARXNG_BASE_URL must start with http:// or https://")
        if self.web_search_html_url.strip() and not self.web_search_html_url.strip().startswith(
            "https://"
        ):
            raise ValueError("WEB_SEARCH_HTML_URL must start with https://")
        if self.rag_reranker_url.strip() and not self.rag_reranker_url.strip().startswith(
            ("http://", "https://")
        ):
            raise ValueError("RAG_RERANKER_URL must start with http:// or https://")
        if self.google_oauth_redirect_uri.strip() and not self.google_oauth_redirect_uri.strip().startswith(
            ("http://", "https://")
        ):
            raise ValueError("GOOGLE_OAUTH_REDIRECT_URI must start with http:// or https://")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in self.agent_desktop_binary):
            raise ValueError("AGENT_DESKTOP_BINARY must not contain control characters")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in self.agent_desktop_session):
            raise ValueError("AGENT_DESKTOP_SESSION must not contain control characters")
        if self.rag_parent_max_chars < self.rag_child_max_chars:
            self.rag_parent_max_chars = self.rag_child_max_chars
        if self.target_post_compact_tokens > self.max_history_approx_tokens:
            self.target_post_compact_tokens = max(200, self.max_history_approx_tokens // 2)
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

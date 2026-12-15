from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=16000)
    session_id: str | None = Field(default=None, max_length=128)
    mode: Literal["auto", "fast", "plan"] = "auto"


class ToolCallDTO(BaseModel):
    tool_name: str
    risk_tier: Literal["low", "medium", "high"] = "low"
    receipt_seq: int | None = None


class CitationDTO(BaseModel):
    source: str
    chunk_id: str


class ApprovalRequestDTO(BaseModel):
    approval_id: str
    tool_name: str
    arguments: dict[str, Any]
    risk_tier: Literal["low", "medium", "high"] = "high"
    expires_at: str


class ChatMetricsDTO(BaseModel):
    latency_ms: int
    model: str


class ChatResponse(BaseModel):
    session_id: str
    status: Literal["completed", "pending_approval"] = "completed"
    reply: str
    execution_mode: str = "fast"
    tool_calls: list[ToolCallDTO] = Field(default_factory=list)
    citations: list[CitationDTO] = Field(default_factory=list)
    approval_request: ApprovalRequestDTO | None = None
    metrics: ChatMetricsDTO


class SessionMessageDTO(BaseModel):
    role: str
    text: str


class SessionItemDTO(BaseModel):
    session_id: str
    title: str
    summary: str
    turn_count: int
    created_at: str
    updated_at: str


class SessionDetailDTO(SessionItemDTO):
    messages: list[SessionMessageDTO] = Field(default_factory=list)


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    sqlite_ready: bool
    llm: dict[str, Any]


class MemoryFactDTO(BaseModel):
    id: int
    category: str
    fact: str
    created_at: str


class MemoryOverviewDTO(BaseModel):
    profile: str
    facts: list[MemoryFactDTO] = Field(default_factory=list)


class MemoryUpsertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fact: str | None = Field(default=None, max_length=1000)
    category: str = Field(default="general", max_length=64)
    profile: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _require_fact_or_profile(self) -> MemoryUpsertRequest:
        has_fact = self.fact is not None and bool(self.fact.strip())
        has_profile = self.profile is not None
        if not has_fact and not has_profile:
            raise ValueError("Phải cung cấp ít nhất 'fact' (khác rỗng) hoặc 'profile'.")
        return self


class KnowledgeIngestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=1024)
    visibility: Literal["private", "restricted", "public"] = "private"
    allowed_users: list[str] = Field(default_factory=list)


class KnowledgeSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=1000)
    top_k: int = Field(default=4, ge=1, le=20)


class KnowledgeHitDTO(BaseModel):
    chunk_id: str
    source: str
    section: str
    citation_id: str
    content: str
    score: float


class KnowledgeSearchResponse(BaseModel):
    hits: list[KnowledgeHitDTO] = Field(default_factory=list)


class PendingApprovalItemDTO(BaseModel):
    approval_id: str
    session_id: str
    user_id: str
    tool_name: str
    arguments: dict[str, Any]
    risk_tier: str
    requires_owner: bool
    status: str
    created_at: str
    expires_at: str


class ApprovalDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject"]
    reason: str = Field(default="", max_length=500)


class ApprovalDecisionResponse(BaseModel):
    approval_id: str
    session_id: str
    status: Literal["approved", "rejected"]
    tool_output: str = ""
    reply: str
    approval_receipt_seq: int
    execution_receipt_seq: int | None = None


class AuditVerifyResponse(BaseModel):
    valid: bool
    verified_receipts: int
    error: str | None = None


class OwnerSetupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str | None = Field(default=None, max_length=256)


class OwnerLoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=1, max_length=256)


class OwnerCreateUserRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(min_length=1, max_length=64)
    display_name: str = Field(default="", max_length=120)
    token: str | None = Field(default=None, max_length=256)


class OwnerUpdateUserRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str | None = Field(default=None, max_length=120)
    is_active: bool | None = None


class OwnerRotateTokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str | None = Field(default=None, max_length=256)


class OwnerUpdatePolicyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    visibility: Literal["private", "restricted", "public"]
    allowed_users: list[str] = Field(default_factory=list)


class OwnerSelectModelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model_id: str = Field(min_length=1, max_length=128)
    knowledge_cutoff: str | None = Field(default=None, max_length=32)


class OwnerWebPolicyUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enable_web_search: bool
    allowed_web_domains: list[str] = Field(default_factory=list)





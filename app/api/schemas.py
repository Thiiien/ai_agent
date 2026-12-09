from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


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

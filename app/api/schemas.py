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
    taint_source: str | None = None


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


class TaskItemDTO(BaseModel):
    id: int
    title: str
    status: Literal["pending", "done"] = "pending"
    due_date: str = ""
    created_at: str
    updated_at: str


class CreateTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=500)
    due_date: str = Field(default="", max_length=32)


class UpdateTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["pending", "done"]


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
    taint_source: str | None = None
    companion_device_id: str | None = None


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
    pending_approval: PendingApprovalItemDTO | None = None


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


ConnectedControlType = Literal["toggle", "slider", "sensor", "button"]
BridgeRiskTier = Literal["low", "medium", "high"]
ConnectedDeviceActionName = Literal["turn_on", "turn_off", "set_value", "trigger"]
ScheduleRepeatMode = Literal["once", "weekly"]
ScheduleWeekday = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
OnboardingTransport = Literal["wifi", "bluetooth"]
OnboardingFieldType = Literal["text", "password", "integer", "number", "boolean", "select"]
OnboardingStepType = Literal["form", "menu", "external", "create_entry", "abort"]


class DiscoveryHintDTO(BaseModel):
    model_config = ConfigDict(extra="ignore")

    transport: OnboardingTransport
    handler: str = Field(min_length=1, max_length=120)
    label: str = Field(min_length=1, max_length=160)
    mdns_services: list[str] = Field(default_factory=list)
    ssdp_terms: list[str] = Field(default_factory=list)
    ble_service_uuids: list[str] = Field(default_factory=list)
    ble_name_prefixes: list[str] = Field(default_factory=list)


class OnboardingScanCandidateInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    candidate_id: str = Field(default="", max_length=160)
    transport: OnboardingTransport
    name: str = Field(default="", max_length=160)
    host: str | None = Field(default=None, max_length=256)
    port: int | None = None
    mdns_service: str | None = Field(default=None, max_length=256)
    ssdp_server: str | None = Field(default=None, max_length=256)
    ssdp_st: str | None = Field(default=None, max_length=256)
    ssdp_usn: str | None = Field(default=None, max_length=256)
    ble_address: str | None = Field(default=None, max_length=128)
    ble_service_uuids: list[str] = Field(default_factory=list)
    rssi: int | None = None
    protocol_hint: str | None = Field(default=None, max_length=120)


class OnboardingMatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidates: list[OnboardingScanCandidateInput] = Field(default_factory=list, max_length=200)


class OnboardingStartFlowRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    handler: str = Field(min_length=1, max_length=120)
    flow_id: str | None = Field(default=None, max_length=128)
    discovery_data: dict[str, Any] = Field(default_factory=dict)


class OnboardingSubmitStepRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_input: dict[str, Any] = Field(default_factory=dict)
    next_step_id: str | None = Field(default=None, max_length=120)


class ConnectedDeviceCatalogInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    device_id: str | None = Field(default=None, max_length=160)
    external_id: str | None = Field(default=None, max_length=120)
    name: str = Field(default="", max_length=160)
    area: str = Field(default="", max_length=120)
    control_type: ConnectedControlType = "sensor"
    state: str = Field(default="unknown", max_length=256)
    attributes: dict[str, Any] = Field(default_factory=dict)
    risk_tier: BridgeRiskTier = "low"


class ConnectedDeviceDTO(BaseModel):
    bridge_id: str
    device_id: str
    external_id: str
    name: str
    area: str = ""
    control_type: ConnectedControlType
    state: str
    attributes: dict[str, Any] = Field(default_factory=dict)
    risk_tier: BridgeRiskTier = "low"
    supports_schedules: bool = False


class DeviceScheduleDTO(BaseModel):
    schedule_id: str
    device_id: str
    label: str = ""
    enabled: bool = True
    time: str
    repeat_mode: ScheduleRepeatMode = "once"
    weekdays: list[ScheduleWeekday] = Field(default_factory=list)
    action: ConnectedDeviceActionName
    value: Any = None
    next_run_hint: str | None = None


class CreateDeviceScheduleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(default="", max_length=160)
    enabled: bool = True
    time: str = Field(default="", max_length=16)
    repeat_mode: str = Field(default="once", max_length=16)
    weekdays: list[str] = Field(default_factory=list)
    action: str = Field(default="", max_length=32)
    value: Any = None


class UpdateDeviceScheduleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str | None = Field(default=None, max_length=160)
    enabled: bool | None = None
    time: str | None = Field(default=None, max_length=16)
    repeat_mode: str | None = Field(default=None, max_length=16)
    weekdays: list[str] | None = None
    action: str | None = Field(default=None, max_length=32)
    value: Any = None


class OwnerRegisterBridgeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bridge_id: str = Field(min_length=1, max_length=64)
    display_name: str = Field(default="", max_length=120)
    base_url: str = Field(min_length=1, max_length=512)
    bridge_token: str | None = Field(default=None, max_length=512)
    webhook_secret: str | None = Field(default=None, max_length=512)
    is_enabled: bool = True
    supports_schedules: bool | None = None
    supports_onboarding: bool | None = None
    discovery_hints: list[DiscoveryHintDTO] | None = None
    devices: list[ConnectedDeviceCatalogInput] | None = None


class OwnerSyncBridgeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    devices: list[ConnectedDeviceCatalogInput] | None = None


class OwnerDeviceRiskTierRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    risk_tier: BridgeRiskTier


class OwnerBridgeAccessPolicyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bridge_ids: list[str] = Field(default_factory=list)
    areas: list[str] = Field(default_factory=list)
    device_ids: list[str] = Field(default_factory=list)
    risk_tier_overrides: dict[str, BridgeRiskTier] = Field(default_factory=dict)


class ConnectedDeviceActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: ConnectedDeviceActionName
    value: Any = None
    session_id: str | None = Field(default=None, max_length=128)


class BridgeWebhookAlertRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    device_id: str = Field(min_length=1, max_length=160)
    severity: Literal["info", "warning", "critical"] = "info"
    title: str = Field(min_length=1, max_length=240)
    message: str = Field(default="", max_length=2000)
    state: str | None = Field(default=None, max_length=256)
    attributes: dict[str, Any] | None = None


CompanionPlatform = Literal["android", "ios"]


class CompanionDeviceRegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device_id: str = Field(min_length=1, max_length=128)
    device_name: str = Field(default="", max_length=160)
    platform: CompanionPlatform
    capabilities: list[str | dict[str, Any]] = Field(default_factory=list)


class CompanionDeviceDTO(BaseModel):
    device_id: str
    user_id: str
    device_name: str
    platform: CompanionPlatform
    capabilities: list[str] = Field(default_factory=list)
    online: bool = False
    revoked: bool = False
    last_seen_at: str = ""
    created_at: str = ""
    updated_at: str = ""


WeatherIconKey = Literal[
    "sunny",
    "clear_night",
    "partly_cloudy",
    "partly_cloudy_night",
    "cloudy",
    "fog",
    "drizzle",
    "rain",
    "snow",
    "thunderstorm",
]


class WeatherSnapshotResponse(BaseModel):
    temperature_c: float
    apparent_temperature_c: float
    humidity_percent: int
    wind_speed_kmh: float
    pressure_hpa: float
    weather_code: int
    is_day: bool
    condition_label: str
    icon_key: WeatherIconKey
    location_name: str
    latitude: float
    longitude: float
    updated_at: str
    cached: bool








from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

BRIDGE_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
EXTERNAL_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_.-]{1,120}$")
SCHEDULE_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_.:-]{1,120}$")
SCHEDULE_TIME_PATTERN = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
ONBOARDING_FLOW_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_.:-]{1,128}$")
ONBOARDING_HANDLER_PATTERN = re.compile(r"^[a-zA-Z0-9_.-]{1,120}$")

ControlType = Literal["toggle", "slider", "sensor", "button"]
RiskTier = Literal["low", "medium", "high"]
ConnectedDeviceAction = Literal["turn_on", "turn_off", "set_value", "trigger"]
AlertSeverity = Literal["info", "warning", "critical"]
ScheduleRepeatMode = Literal["once", "weekly"]
ScheduleWeekday = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
OnboardingTransport = Literal["wifi", "bluetooth"]
OnboardingFieldType = Literal["text", "password", "integer", "number", "boolean", "select"]
OnboardingStepType = Literal["form", "menu", "external", "create_entry", "abort"]

VALID_CONTROL_TYPES: frozenset[str] = frozenset({"toggle", "slider", "sensor", "button"})
VALID_RISK_TIERS: frozenset[str] = frozenset({"low", "medium", "high"})
VALID_CONNECTED_DEVICE_ACTIONS: frozenset[str] = frozenset(
    {"turn_on", "turn_off", "set_value", "trigger"}
)
VALID_ALERT_SEVERITIES: frozenset[str] = frozenset({"info", "warning", "critical"})
VALID_SCHEDULE_REPEAT_MODES: frozenset[str] = frozenset({"once", "weekly"})
VALID_ONBOARDING_TRANSPORTS: frozenset[str] = frozenset({"wifi", "bluetooth"})
VALID_ONBOARDING_FIELD_TYPES: frozenset[str] = frozenset(
    {"text", "password", "integer", "number", "boolean", "select"}
)
VALID_ONBOARDING_STEP_TYPES: frozenset[str] = frozenset(
    {"form", "menu", "external", "create_entry", "abort"}
)
SCHEDULE_WEEKDAYS_ORDER: tuple[ScheduleWeekday, ...] = (
    "mon",
    "tue",
    "wed",
    "thu",
    "fri",
    "sat",
    "sun",
)
VALID_SCHEDULE_WEEKDAYS: frozenset[str] = frozenset(SCHEDULE_WEEKDAYS_ORDER)
ALLOWED_ACTIONS_BY_CONTROL: dict[str, frozenset[str]] = {
    "sensor": frozenset(),
    "toggle": frozenset({"turn_on", "turn_off"}),
    "slider": frozenset({"set_value", "turn_on", "turn_off"}),
    "button": frozenset({"trigger", "turn_on"}),
}


class DeviceNotFoundError(LookupError):
    """Raised when an external_id does not exist on the Device Bridge."""


class ScheduleNotFoundError(LookupError):
    """Raised when a schedule_id does not exist on the Device Bridge."""


class OnboardingFlowNotFoundError(LookupError):
    """Raised when an onboarding flow_id does not exist on the Device Bridge."""


class BridgeActionError(ValueError):
    """Raised when an execution action or value is invalid for a Connected Device."""


@dataclass(frozen=True)
class ExecuteCommand:
    bridge_id: str
    device_id: str
    external_id: str
    action: ConnectedDeviceAction
    value: Any = None


class ExecuteRequest(BaseModel):
    bridge_id: str | None = None
    device_id: str | None = None
    external_id: str = ""
    action: str = ""
    value: Any = None


def is_real_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def coerce_finite_number(value: Any) -> int | float:
    if isinstance(value, bool) or value is None:
        raise BridgeActionError("Slider value must be a finite number, not boolean or null")
    if isinstance(value, int):
        return value
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise BridgeActionError(f"Slider value '{value}' is not a valid number") from exc
    if not math.isfinite(num):
        raise BridgeActionError("Slider value must be finite")
    return int(num) if isinstance(value, str) and num.is_integer() and "." not in value else num


def validate_bridge_id(bridge_id: str) -> str:
    clean = (bridge_id or "").strip()
    if not BRIDGE_ID_PATTERN.fullmatch(clean):
        raise ValueError(f"Invalid bridge_id '{bridge_id}': must match ^[a-zA-Z0-9_-]{{1,64}}$")
    return clean


def validate_external_id(external_id: str) -> str:
    clean = (external_id or "").strip()
    if not EXTERNAL_ID_PATTERN.fullmatch(clean):
        raise ValueError(
            f"Invalid external_id '{external_id}': must match ^[a-zA-Z0-9_.-]{{1,120}}$"
        )
    return clean


class DeviceState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: str
    attributes: dict[str, Any] = Field(default_factory=dict)

    @field_validator("state", mode="before")
    @classmethod
    def _clean_state(cls, raw: Any) -> str:
        text = str(raw).strip() if raw is not None else ""
        if not text:
            raise ValueError("Device state must be a non-empty string")
        return text


class DeviceDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    external_id: str
    name: str
    area: str = ""
    control_type: ControlType
    risk_tier: RiskTier = "low"
    state: str = "unknown"
    attributes: dict[str, Any] = Field(default_factory=dict)

    @field_validator("external_id", mode="before")
    @classmethod
    def _check_external_id(cls, raw: Any) -> str:
        if not isinstance(raw, str):
            raise ValueError("external_id must be a string")
        return validate_external_id(raw)

    @field_validator("name", mode="before")
    @classmethod
    def _check_name(cls, raw: Any) -> str:
        text = str(raw or "").strip()
        if not text or len(text) > 160:
            raise ValueError("Device name must be 1..160 non-whitespace characters")
        return text

    @field_validator("area", mode="before")
    @classmethod
    def _check_area(cls, raw: Any) -> str:
        text = str(raw or "").strip()
        if len(text) > 120:
            raise ValueError("Device area must be at most 120 characters")
        return text

    @field_validator("control_type", mode="before")
    @classmethod
    def _check_control_type(cls, raw: Any) -> str:
        val = str(raw or "").strip().lower()
        if val not in VALID_CONTROL_TYPES:
            raise ValueError(
                f"Invalid control_type '{raw}': expected one of {sorted(VALID_CONTROL_TYPES)}"
            )
        return val

    @field_validator("risk_tier", mode="before")
    @classmethod
    def _check_risk_tier(cls, raw: Any) -> str:
        val = str(raw or "").strip().lower()
        if val not in VALID_RISK_TIERS:
            raise ValueError(
                f"Invalid risk_tier '{raw}': expected one of {sorted(VALID_RISK_TIERS)}"
            )
        return val

    @field_validator("state", mode="before")
    @classmethod
    def _check_state(cls, raw: Any) -> str:
        text = str(raw if raw is not None else "unknown").strip()
        return text or "unknown"

    @model_validator(mode="after")
    def _validate_control_schema(self) -> DeviceDefinition:
        attrs = dict(self.attributes)
        if self.control_type == "slider":
            min_v = attrs.get("min")
            max_v = attrs.get("max")
            if not is_real_number(min_v) or not is_real_number(max_v):
                raise ValueError(
                    f"Device '{self.external_id}' with control_type='slider' requires numeric 'min' and 'max' bounds"
                )
            if float(min_v) >= float(max_v):
                raise ValueError(
                    f"Slider '{self.external_id}' requires min < max (got min={min_v}, max={max_v})"
                )
            step_v = attrs.get("step")
            if step_v is not None and (not is_real_number(step_v) or float(step_v) <= 0):
                raise ValueError(f"Slider '{self.external_id}' step must be > 0")
            if "value" not in attrs:
                try:
                    num_state = float(self.state)
                    attrs["value"] = int(num_state) if num_state.is_integer() else num_state
                except ValueError:
                    pass
            if "value" in attrs:
                cur_v = attrs["value"]
                if not is_real_number(cur_v) or not (float(min_v) <= float(cur_v) <= float(max_v)):
                    raise ValueError(
                        f"Slider '{self.external_id}' initial value {cur_v} outside [{min_v}, {max_v}]"
                    )
        self.attributes = attrs
        return self

    def to_catalog_dict(self, *, state: str | None = None, attributes: dict[str, Any] | None = None) -> dict[str, Any]:
        merged_attrs = dict(self.attributes)
        if attributes is not None:
            merged_attrs.update(attributes)
        return {
            "external_id": self.external_id,
            "name": self.name,
            "area": self.area,
            "control_type": self.control_type,
            "state": (state.strip() if state and state.strip() else self.state),
            "attributes": merged_attrs,
            "risk_tier": self.risk_tier,
        }


def validate_device_command(
    definition: DeviceDefinition,
    action: str,
    value: Any = None,
) -> Any:
    clean_action = str(action or "").strip()
    if clean_action not in VALID_CONNECTED_DEVICE_ACTIONS:
        raise BridgeActionError(f"Unsupported action '{action}'")
    ctrl = definition.control_type
    if ctrl == "sensor":
        raise BridgeActionError(
            f"Read-only sensor '{definition.external_id}' does not accept control actions"
        )
    if clean_action not in ALLOWED_ACTIONS_BY_CONTROL[ctrl]:
        raise BridgeActionError(
            f"Action '{clean_action}' is not valid for control_type='{ctrl}' on '{definition.external_id}'"
        )
    if clean_action == "set_value":
        num_val = coerce_finite_number(value)
        min_v = float(definition.attributes["min"])
        max_v = float(definition.attributes["max"])
        if not (min_v <= float(num_val) <= max_v):
            raise BridgeActionError(
                f"Value {num_val} outside slider bounds [{min_v}, {max_v}] for '{definition.external_id}'"
            )
        return num_val
    return value


def validate_schedule_id(schedule_id: str) -> str:
    clean = (schedule_id or "").strip()
    if not SCHEDULE_ID_PATTERN.fullmatch(clean):
        raise ValueError(
            f"Invalid schedule_id '{schedule_id}': must match ^[a-zA-Z0-9_.:-]{{1,120}}$"
        )
    return clean


def validate_schedule_time(raw_time: Any) -> str:
    if not isinstance(raw_time, str):
        raise ValueError("Schedule time must be a string in 24-hour 'HH:MM' format")
    clean = raw_time.strip()
    if not SCHEDULE_TIME_PATTERN.fullmatch(clean):
        raise ValueError(f"Invalid schedule time '{raw_time}': expected 24-hour 'HH:MM'")
    return clean


def validate_schedule_weekdays(raw_weekdays: Any) -> list[ScheduleWeekday]:
    if raw_weekdays is None:
        return []
    if not isinstance(raw_weekdays, (list, tuple, set)):
        raise ValueError("weekdays must be a list of weekday codes ('mon'..'sun')")
    seen: set[str] = set()
    for item in raw_weekdays:
        if not isinstance(item, str):
            raise ValueError(f"Invalid weekday '{item}': expected one of {list(SCHEDULE_WEEKDAYS_ORDER)}")
        code = item.strip().lower()
        if code not in VALID_SCHEDULE_WEEKDAYS:
            raise ValueError(f"Invalid weekday '{item}': expected one of {list(SCHEDULE_WEEKDAYS_ORDER)}")
        seen.add(code)
    return [day for day in SCHEDULE_WEEKDAYS_ORDER if day in seen]


class DeviceScheduleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = ""
    enabled: bool = True
    time: str
    repeat_mode: ScheduleRepeatMode = "once"
    weekdays: list[ScheduleWeekday] = Field(default_factory=list)
    action: ConnectedDeviceAction
    value: Any = None

    @field_validator("label", mode="before")
    @classmethod
    def _clean_label(cls, raw: Any) -> str:
        text = str(raw or "").strip()
        if len(text) > 160:
            raise ValueError("Schedule label must be at most 160 characters")
        return text

    @field_validator("time", mode="before")
    @classmethod
    def _clean_time(cls, raw: Any) -> str:
        return validate_schedule_time(raw)

    @field_validator("repeat_mode", mode="before")
    @classmethod
    def _clean_repeat_mode(cls, raw: Any) -> str:
        val = str(raw or "").strip().lower()
        if val not in VALID_SCHEDULE_REPEAT_MODES:
            raise ValueError(
                f"Invalid repeat_mode '{raw}': expected one of {sorted(VALID_SCHEDULE_REPEAT_MODES)}"
            )
        return val

    @field_validator("weekdays", mode="before")
    @classmethod
    def _clean_weekdays(cls, raw: Any) -> list[ScheduleWeekday]:
        return validate_schedule_weekdays(raw)

    @field_validator("action", mode="before")
    @classmethod
    def _clean_action(cls, raw: Any) -> str:
        val = str(raw or "").strip()
        if val not in VALID_CONNECTED_DEVICE_ACTIONS:
            raise ValueError(
                f"Invalid schedule action '{raw}': expected one of {sorted(VALID_CONNECTED_DEVICE_ACTIONS)}"
            )
        return val

    @model_validator(mode="after")
    def _check_consistency(self) -> DeviceScheduleCreate:
        if self.repeat_mode == "weekly" and not self.weekdays:
            raise ValueError("Weekly schedule requires at least one weekday ('mon'..'sun')")
        if self.repeat_mode == "once":
            self.weekdays = []
        if self.action == "set_value" and (self.value is None or isinstance(self.value, bool)):
            raise ValueError("Action 'set_value' requires a non-null non-boolean 'value'")
        return self


class DeviceScheduleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str | None = None
    enabled: bool | None = None
    time: str | None = None
    repeat_mode: ScheduleRepeatMode | None = None
    weekdays: list[ScheduleWeekday] | None = None
    action: ConnectedDeviceAction | None = None
    value: Any = None

    @field_validator("label", mode="before")
    @classmethod
    def _clean_label(cls, raw: Any) -> str | None:
        if raw is None:
            return None
        text = str(raw).strip()
        if len(text) > 160:
            raise ValueError("Schedule label must be at most 160 characters")
        return text

    @field_validator("time", mode="before")
    @classmethod
    def _clean_time(cls, raw: Any) -> str | None:
        if raw is None:
            return None
        return validate_schedule_time(raw)

    @field_validator("repeat_mode", mode="before")
    @classmethod
    def _clean_repeat_mode(cls, raw: Any) -> str | None:
        if raw is None:
            return None
        val = str(raw).strip().lower()
        if val not in VALID_SCHEDULE_REPEAT_MODES:
            raise ValueError(
                f"Invalid repeat_mode '{raw}': expected one of {sorted(VALID_SCHEDULE_REPEAT_MODES)}"
            )
        return val

    @field_validator("weekdays", mode="before")
    @classmethod
    def _clean_weekdays(cls, raw: Any) -> list[ScheduleWeekday] | None:
        if raw is None:
            return None
        return validate_schedule_weekdays(raw)

    @field_validator("action", mode="before")
    @classmethod
    def _clean_action(cls, raw: Any) -> str | None:
        if raw is None:
            return None
        val = str(raw).strip()
        if val not in VALID_CONNECTED_DEVICE_ACTIONS:
            raise ValueError(
                f"Invalid schedule action '{raw}': expected one of {sorted(VALID_CONNECTED_DEVICE_ACTIONS)}"
            )
        return val

    @model_validator(mode="after")
    def _check_patch(self) -> DeviceScheduleUpdate:
        if not self.model_fields_set:
            raise ValueError("Schedule update must specify at least one field")
        if self.repeat_mode == "weekly" and not self.weekdays:
            raise ValueError("Weekly schedule requires at least one weekday ('mon'..'sun')")
        if self.repeat_mode == "once":
            self.weekdays = []
        if self.action == "set_value" and (
            "value" not in self.model_fields_set
            or self.value is None
            or isinstance(self.value, bool)
        ):
            raise ValueError("Action 'set_value' requires a non-null non-boolean 'value'")
        return self


class DeviceSchedule(DeviceScheduleCreate):
    schedule_id: str
    device_id: str = ""
    next_run_hint: str | None = None

    @field_validator("schedule_id", mode="before")
    @classmethod
    def _clean_schedule_id(cls, raw: Any) -> str:
        if not isinstance(raw, str):
            raise ValueError("schedule_id must be a string")
        return validate_schedule_id(raw)

    @field_validator("device_id", mode="before")
    @classmethod
    def _clean_device_id(cls, raw: Any) -> str:
        return str(raw or "").strip()

    @field_validator("next_run_hint", mode="before")
    @classmethod
    def _clean_next_run_hint(cls, raw: Any) -> str | None:
        if raw is None:
            return None
        text = str(raw).strip()
        return text or None


def validate_flow_id(flow_id: str) -> str:
    clean = (flow_id or "").strip()
    if (
        not ONBOARDING_FLOW_ID_PATTERN.fullmatch(clean)
        or ".." in clean
        or clean.startswith(".")
        or clean.endswith(".")
    ):
        raise ValueError(
            f"Invalid flow_id '{flow_id}': must match ^[a-zA-Z0-9_.:-]{{1,128}}$ without path segments"
        )
    return clean


def validate_handler_id(handler: str) -> str:
    clean = (handler or "").strip()
    if (
        not ONBOARDING_HANDLER_PATTERN.fullmatch(clean)
        or ".." in clean
        or clean.startswith(".")
        or clean.endswith(".")
    ):
        raise ValueError(
            f"Invalid handler '{handler}': must match ^[a-zA-Z0-9_.-]{{1,120}}$ without path segments"
        )
    return clean


def _clean_str_list(raw: Any, *, field_name: str, max_len: int = 160) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple, set)):
        raise ValueError(f"{field_name} must be a list of strings")
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        text = str(item or "").strip()
        if not text:
            continue
        if len(text) > max_len:
            raise ValueError(f"Item in {field_name} exceeds {max_len} characters")
        key = text.casefold()
        if key not in seen:
            seen.add(key)
            out.append(text)
    return out


class DiscoveryHint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    transport: OnboardingTransport
    handler: str
    label: str
    mdns_services: list[str] = Field(default_factory=list)
    ssdp_terms: list[str] = Field(default_factory=list)
    ble_service_uuids: list[str] = Field(default_factory=list)
    ble_name_prefixes: list[str] = Field(default_factory=list)

    @field_validator("transport", mode="before")
    @classmethod
    def _check_transport(cls, raw: Any) -> str:
        val = str(raw or "").strip().lower()
        if val not in VALID_ONBOARDING_TRANSPORTS:
            raise ValueError(
                f"Invalid transport '{raw}': expected one of {sorted(VALID_ONBOARDING_TRANSPORTS)}"
            )
        return val

    @field_validator("handler", mode="before")
    @classmethod
    def _check_handler(cls, raw: Any) -> str:
        if not isinstance(raw, str):
            raise ValueError("handler must be a string")
        return validate_handler_id(raw)

    @field_validator("label", mode="before")
    @classmethod
    def _check_label(cls, raw: Any) -> str:
        text = str(raw or "").strip()
        if not text or len(text) > 160:
            raise ValueError("DiscoveryHint label must be 1..160 non-whitespace characters")
        return text

    @field_validator("mdns_services", mode="before")
    @classmethod
    def _check_mdns(cls, raw: Any) -> list[str]:
        return _clean_str_list(raw, field_name="mdns_services")

    @field_validator("ssdp_terms", mode="before")
    @classmethod
    def _check_ssdp(cls, raw: Any) -> list[str]:
        return _clean_str_list(raw, field_name="ssdp_terms")

    @field_validator("ble_service_uuids", mode="before")
    @classmethod
    def _check_ble_uuids(cls, raw: Any) -> list[str]:
        return _clean_str_list(raw, field_name="ble_service_uuids")

    @field_validator("ble_name_prefixes", mode="before")
    @classmethod
    def _check_ble_prefixes(cls, raw: Any) -> list[str]:
        return _clean_str_list(raw, field_name="ble_name_prefixes")

    @model_validator(mode="after")
    def _require_matcher(self) -> DiscoveryHint:
        if not any(
            (
                self.mdns_services,
                self.ssdp_terms,
                self.ble_service_uuids,
                self.ble_name_prefixes,
            )
        ):
            raise ValueError(
                "DiscoveryHint requires at least one matcher (mdns_services, ssdp_terms, ble_service_uuids, or ble_name_prefixes)"
            )
        return self


class OnboardingOption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    handler: str
    label: str
    description: str = ""
    transports: list[OnboardingTransport] = Field(default_factory=list)
    discovered: bool = False
    flow_id: str | None = None
    host: str | None = None
    context: dict[str, Any] = Field(default_factory=dict)

    @field_validator("handler", mode="before")
    @classmethod
    def _check_handler(cls, raw: Any) -> str:
        if not isinstance(raw, str):
            raise ValueError("handler must be a string")
        return validate_handler_id(raw)

    @field_validator("label", mode="before")
    @classmethod
    def _check_label(cls, raw: Any) -> str:
        text = str(raw or "").strip()
        if not text or len(text) > 160:
            raise ValueError("OnboardingOption label must be 1..160 non-whitespace characters")
        return text

    @field_validator("description", mode="before")
    @classmethod
    def _check_description(cls, raw: Any) -> str:
        return str(raw or "").strip()[:500]

    @field_validator("transports", mode="before")
    @classmethod
    def _check_transports(cls, raw: Any) -> list[str]:
        if raw is None:
            return []
        if not isinstance(raw, (list, tuple, set)):
            raise ValueError("transports must be a list of 'wifi' or 'bluetooth'")
        out: list[str] = []
        for item in raw:
            val = str(item or "").strip().lower()
            if val not in VALID_ONBOARDING_TRANSPORTS:
                raise ValueError(
                    f"Invalid transport '{item}': expected one of {sorted(VALID_ONBOARDING_TRANSPORTS)}"
                )
            if val not in out:
                out.append(val)
        return out

    @field_validator("flow_id", mode="before")
    @classmethod
    def _check_flow_id(cls, raw: Any) -> str | None:
        if raw is None or not str(raw).strip():
            return None
        return validate_flow_id(str(raw))

    @field_validator("host", mode="before")
    @classmethod
    def _check_host(cls, raw: Any) -> str | None:
        if raw is None:
            return None
        text = str(raw).strip()
        return text[:256] or None


class OnboardingField(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    label: str = ""
    field_type: OnboardingFieldType = "text"
    required: bool = True
    default: Any = None
    description: str = ""
    options: list[dict[str, str]] = Field(default_factory=list)
    min_value: int | float | None = None
    max_value: int | float | None = None

    @field_validator("name", mode="before")
    @classmethod
    def _check_name(cls, raw: Any) -> str:
        text = str(raw or "").strip()
        if not text or len(text) > 120:
            raise ValueError("OnboardingField name must be 1..120 non-whitespace characters")
        return text

    @field_validator("field_type", mode="before")
    @classmethod
    def _check_field_type(cls, raw: Any) -> str:
        val = str(raw or "text").strip().lower()
        if val not in VALID_ONBOARDING_FIELD_TYPES:
            raise ValueError(
                f"Invalid field_type '{raw}': expected one of {sorted(VALID_ONBOARDING_FIELD_TYPES)}"
            )
        return val

    @field_validator("options", mode="before")
    @classmethod
    def _check_options(cls, raw: Any) -> list[dict[str, str]]:
        if raw is None:
            return []
        if not isinstance(raw, (list, tuple)):
            raise ValueError("OnboardingField options must be a list")
        out: list[dict[str, str]] = []
        for item in raw:
            if isinstance(item, dict):
                val = str(item.get("value", "")).strip()
                lbl = str(item.get("label", val)).strip() or val
                if val:
                    out.append({"value": val, "label": lbl})
            else:
                text = str(item or "").strip()
                if text:
                    out.append({"value": text, "label": text})
        return out

    @model_validator(mode="after")
    def _default_label(self) -> OnboardingField:
        self.label = (self.label or "").strip()[:160] or self.name
        self.description = (self.description or "").strip()[:500]
        return self


class OnboardingMenuOption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    label: str = ""
    description: str = ""

    @field_validator("id", mode="before")
    @classmethod
    def _check_id(cls, raw: Any) -> str:
        text = str(raw or "").strip()
        if not text or len(text) > 120:
            raise ValueError("OnboardingMenuOption id must be 1..120 non-whitespace characters")
        return text

    @model_validator(mode="after")
    def _default_label(self) -> OnboardingMenuOption:
        self.label = (self.label or "").strip()[:160] or self.id
        self.description = (self.description or "").strip()[:500]
        return self


class OnboardingStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    flow_id: str
    handler: str
    step_type: OnboardingStepType
    step_id: str = ""
    title: str = ""
    description: str = ""
    fields: list[OnboardingField] = Field(default_factory=list)
    menu_options: list[OnboardingMenuOption] = Field(default_factory=list)
    external_url: str | None = None
    errors: dict[str, str] = Field(default_factory=dict)
    reason: str | None = None
    entry_title: str | None = None
    created_device_ids: list[str] = Field(default_factory=list)

    @field_validator("flow_id", mode="before")
    @classmethod
    def _check_flow_id(cls, raw: Any) -> str:
        if not isinstance(raw, str):
            raise ValueError("flow_id must be a string")
        return validate_flow_id(raw)

    @field_validator("handler", mode="before")
    @classmethod
    def _check_handler(cls, raw: Any) -> str:
        if not isinstance(raw, str):
            raise ValueError("handler must be a string")
        return validate_handler_id(raw)

    @field_validator("step_type", mode="before")
    @classmethod
    def _check_step_type(cls, raw: Any) -> str:
        val = str(raw or "").strip().lower()
        if val not in VALID_ONBOARDING_STEP_TYPES:
            raise ValueError(
                f"Invalid step_type '{raw}': expected one of {sorted(VALID_ONBOARDING_STEP_TYPES)}"
            )
        return val

    @field_validator("errors", mode="before")
    @classmethod
    def _check_errors(cls, raw: Any) -> dict[str, str]:
        if raw is None:
            return {}
        if not isinstance(raw, dict):
            raise ValueError("errors must be a dict mapping field names to error messages")
        return {str(k).strip(): str(v).strip() for k, v in raw.items() if str(k).strip()}


class OnboardingStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    handler: str
    flow_id: str | None = None
    discovery_data: dict[str, Any] = Field(default_factory=dict)

    @field_validator("handler", mode="before")
    @classmethod
    def _check_handler(cls, raw: Any) -> str:
        if not isinstance(raw, str):
            raise ValueError("handler must be a string")
        return validate_handler_id(raw)

    @field_validator("flow_id", mode="before")
    @classmethod
    def _check_flow_id(cls, raw: Any) -> str | None:
        if raw is None or not str(raw).strip():
            return None
        return validate_flow_id(str(raw))


class OnboardingSubmitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_input: dict[str, Any] = Field(default_factory=dict)
    next_step_id: str | None = None

    @field_validator("next_step_id", mode="before")
    @classmethod
    def _check_next_step_id(cls, raw: Any) -> str | None:
        if raw is None:
            return None
        text = str(raw).strip()
        return text[:120] or None

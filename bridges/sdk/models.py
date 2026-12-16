from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

BRIDGE_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
EXTERNAL_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_.-]{1,120}$")

ControlType = Literal["toggle", "slider", "sensor", "button"]
RiskTier = Literal["low", "medium", "high"]
ConnectedDeviceAction = Literal["turn_on", "turn_off", "set_value", "trigger"]
AlertSeverity = Literal["info", "warning", "critical"]

VALID_CONTROL_TYPES: frozenset[str] = frozenset({"toggle", "slider", "sensor", "button"})
VALID_RISK_TIERS: frozenset[str] = frozenset({"low", "medium", "high"})
VALID_CONNECTED_DEVICE_ACTIONS: frozenset[str] = frozenset(
    {"turn_on", "turn_off", "set_value", "trigger"}
)
VALID_ALERT_SEVERITIES: frozenset[str] = frozenset({"info", "warning", "critical"})
ALLOWED_ACTIONS_BY_CONTROL: dict[str, frozenset[str]] = {
    "sensor": frozenset(),
    "toggle": frozenset({"turn_on", "turn_off"}),
    "slider": frozenset({"set_value", "turn_on", "turn_off"}),
    "button": frozenset({"trigger", "turn_on"}),
}


class DeviceNotFoundError(LookupError):
    """Raised when an external_id does not exist on the Device Bridge."""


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

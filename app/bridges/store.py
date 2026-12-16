from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import uuid4

import httpx

from app.api.schemas import (
    BridgeRiskTier,
    ConnectedControlType,
    ConnectedDeviceCatalogInput,
    ConnectedDeviceDTO,
    CreateDeviceScheduleRequest,
    DeviceScheduleDTO,
    UpdateDeviceScheduleRequest,
)
from app.core.config import validate_user_id
from app.core.llm_client import should_trust_proxy_env
from app.memory.db import connect_db, init_db, run_db
from app.security.access_policy import OWNER_USER_ID, Principal

BRIDGE_TIMEOUT_SECONDS = 6.0
EXTERNAL_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_.-]{1,120}$")
SCHEDULE_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_.:-]{1,120}$")
SCHEDULE_TIME_PATTERN = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
VALID_CONTROL_TYPES: frozenset[str] = frozenset({"toggle", "slider", "sensor", "button"})
VALID_RISK_TIERS: frozenset[str] = frozenset({"low", "medium", "high"})
VALID_DEVICE_ACTIONS: frozenset[str] = frozenset({"turn_on", "turn_off", "set_value", "trigger"})
VALID_SCHEDULE_REPEAT_MODES: frozenset[str] = frozenset({"once", "weekly"})
SCHEDULE_WEEKDAYS_ORDER: tuple[str, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
VALID_SCHEDULE_WEEKDAYS: frozenset[str] = frozenset(SCHEDULE_WEEKDAYS_ORDER)
ALLOWED_ACTIONS_BY_CONTROL: dict[str, frozenset[str]] = {
    "sensor": frozenset(),
    "toggle": frozenset({"turn_on", "turn_off"}),
    "slider": frozenset({"set_value", "turn_on", "turn_off"}),
    "button": frozenset({"trigger", "turn_on"}),
}
_RISK_RANK: dict[str, int] = {"low": 0, "medium": 1, "high": 2}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def hash_bridge_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def validate_bridge_id(bridge_id: str) -> str:
    return validate_user_id(bridge_id.strip())


def validate_base_url(base_url: str) -> str:
    clean = base_url.strip().rstrip("/")
    if not clean.startswith(("http://", "https://")):
        raise ValueError("Bridge base_url must start with http:// or https://")
    return clean


def _is_real_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def validate_schedule_id(schedule_id: str) -> str:
    clean = (schedule_id or "").strip()
    if not SCHEDULE_ID_PATTERN.fullmatch(clean):
        raise ValueError(
            f"Invalid schedule_id '{schedule_id}': must match ^[a-zA-Z0-9_.:-]{{1,120}}$"
        )
    return clean


def validate_schedule_time(raw_time: str) -> str:
    clean = (raw_time or "").strip()
    if not SCHEDULE_TIME_PATTERN.fullmatch(clean):
        raise ValueError(f"Giờ hẹn '{raw_time}' không hợp lệ (yêu cầu định dạng 24 giờ HH:MM).")
    return clean


def validate_schedule_weekdays(raw_weekdays: Sequence[str] | None) -> list[str]:
    if raw_weekdays is None:
        return []
    seen: set[str] = set()
    for raw in raw_weekdays:
        code = str(raw or "").strip().lower()
        if code not in VALID_SCHEDULE_WEEKDAYS:
            raise ValueError(
                f"Ngày trong tuần '{raw}' không hợp lệ (hợp lệ: {', '.join(SCHEDULE_WEEKDAYS_ORDER)})."
            )
        seen.add(code)
    return [day for day in SCHEDULE_WEEKDAYS_ORDER if day in seen]


def _validate_schedule_action_for_device(
    device: ConnectedDeviceDTO,
    action: str,
    value: Any,
    *,
    value_provided: bool,
) -> tuple[str, Any]:
    if device.control_type == "sensor":
        raise ValueError("Thiết bị cảm biến chỉ đọc không hỗ trợ thiết lập lịch điều khiển.")
    clean_action = (action or "").strip()
    if clean_action not in VALID_DEVICE_ACTIONS:
        raise ValueError(f"Hành động '{action}' không được hỗ trợ.")
    allowed = ALLOWED_ACTIONS_BY_CONTROL.get(device.control_type, frozenset())
    if clean_action not in allowed:
        raise ValueError(
            f"Hành động '{clean_action}' không phù hợp với loại điều khiển '{device.control_type}'."
        )
    if clean_action == "set_value":
        if not value_provided or value is None or isinstance(value, bool):
            raise ValueError("Hành động 'set_value' yêu cầu giá trị số hợp lệ.")
        if device.control_type == "slider":
            return clean_action, _coerce_slider_value(device, value)
    return clean_action, value


def _coerce_slider_value(device: ConnectedDeviceDTO, value: Any) -> int | float:
    if isinstance(value, bool) or value is None:
        raise ValueError("Giá trị thanh trượt phải là số hợp lệ.")
    if isinstance(value, int):
        num: int | float = value
    else:
        try:
            fval = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Giá trị '{value}' không phải là số hợp lệ.") from exc
        if not math.isfinite(fval):
            raise ValueError("Giá trị thanh trượt phải là số hữu hạn.")
        num = int(fval) if isinstance(value, str) and fval.is_integer() and "." not in value else fval
    min_v = device.attributes.get("min")
    max_v = device.attributes.get("max")
    if _is_real_number(min_v) and _is_real_number(max_v):
        if not (float(min_v) <= float(num) <= float(max_v)):
            raise ValueError(
                f"Giá trị {num} nằm ngoài phạm vi cho phép [{min_v}, {max_v}]."
            )
    return num


def validate_create_schedule_payload(
    device: ConnectedDeviceDTO,
    req: CreateDeviceScheduleRequest,
) -> dict[str, Any]:
    clean_time = validate_schedule_time(req.time)
    clean_mode = (req.repeat_mode or "").strip().lower()
    if clean_mode not in VALID_SCHEDULE_REPEAT_MODES:
        raise ValueError("Chế độ lặp không hợp lệ (chỉ hỗ trợ 'once' hoặc 'weekly').")
    clean_weekdays = validate_schedule_weekdays(req.weekdays)
    if clean_mode == "weekly" and not clean_weekdays:
        raise ValueError("Lịch lặp hằng tuần ('weekly') yêu cầu chọn ít nhất một ngày trong tuần.")
    if clean_mode == "once":
        clean_weekdays = []
    clean_action, clean_value = _validate_schedule_action_for_device(
        device,
        req.action,
        req.value,
        value_provided=("value" in req.model_fields_set and req.value is not None),
    )
    clean_label = (req.label or "").strip()[:160]
    return {
        "label": clean_label,
        "enabled": bool(req.enabled),
        "time": clean_time,
        "repeat_mode": clean_mode,
        "weekdays": clean_weekdays,
        "action": clean_action,
        "value": clean_value if clean_action == "set_value" else None,
    }


def validate_update_schedule_payload(
    device: ConnectedDeviceDTO,
    req: UpdateDeviceScheduleRequest,
) -> dict[str, Any]:
    if not req.model_fields_set:
        raise ValueError("Yêu cầu cập nhật lịch phải cung cấp ít nhất một trường thay đổi.")
    if device.control_type == "sensor":
        raise ValueError("Thiết bị cảm biến chỉ đọc không hỗ trợ thiết lập lịch điều khiển.")

    patch: dict[str, Any] = {}
    if "label" in req.model_fields_set and req.label is not None:
        patch["label"] = req.label.strip()[:160]
    if "enabled" in req.model_fields_set and req.enabled is not None:
        patch["enabled"] = bool(req.enabled)
    if "time" in req.model_fields_set and req.time is not None:
        patch["time"] = validate_schedule_time(req.time)
    if "repeat_mode" in req.model_fields_set and req.repeat_mode is not None:
        clean_mode = req.repeat_mode.strip().lower()
        if clean_mode not in VALID_SCHEDULE_REPEAT_MODES:
            raise ValueError("Chế độ lặp không hợp lệ (chỉ hỗ trợ 'once' hoặc 'weekly').")
        patch["repeat_mode"] = clean_mode
    if "weekdays" in req.model_fields_set and req.weekdays is not None:
        patch["weekdays"] = validate_schedule_weekdays(req.weekdays)

    if patch.get("repeat_mode") == "weekly":
        if not patch.get("weekdays"):
            raise ValueError(
                "Lịch lặp hằng tuần ('weekly') yêu cầu chọn ít nhất một ngày trong tuần."
            )
    elif patch.get("repeat_mode") == "once":
        patch["weekdays"] = []

    if "action" in req.model_fields_set and req.action is not None:
        clean_action, clean_value = _validate_schedule_action_for_device(
            device,
            req.action,
            req.value,
            value_provided=("value" in req.model_fields_set and req.value is not None),
        )
        patch["action"] = clean_action
        if clean_action == "set_value":
            patch["value"] = clean_value
        elif "value" in req.model_fields_set:
            patch["value"] = None
    elif "value" in req.model_fields_set and req.value is not None:
        if device.control_type == "slider":
            patch["value"] = _coerce_slider_value(device, req.value)
        else:
            patch["value"] = req.value

    if not patch:
        raise ValueError("Yêu cầu cập nhật lịch không có trường hợp lệ nào.")
    return patch


def max_risk_tier(*tiers: str) -> BridgeRiskTier:
    best = "low"
    best_rank = 0
    for raw in tiers:
        t = (raw or "").strip().lower()
        if t in _RISK_RANK and _RISK_RANK[t] > best_rank:
            best = t
            best_rank = _RISK_RANK[t]
    return best  # type: ignore[return-value]


def normalize_catalog_item(
    bridge_id: str,
    raw_item: ConnectedDeviceCatalogInput | dict[str, Any],
) -> dict[str, Any]:
    item = (
        raw_item
        if isinstance(raw_item, ConnectedDeviceCatalogInput)
        else ConnectedDeviceCatalogInput.model_validate(raw_item)
    )
    raw_ext = (item.external_id or "").strip()
    raw_dev = (item.device_id or "").strip()
    prefix = f"{bridge_id}:"
    if raw_ext:
        external_id = raw_ext[len(prefix) :] if raw_ext.startswith(prefix) else raw_ext
    elif raw_dev:
        external_id = raw_dev[len(prefix) :] if raw_dev.startswith(prefix) else raw_dev
    else:
        raise ValueError("Each Connected Device requires 'external_id' or 'device_id'")

    if not EXTERNAL_ID_PATTERN.fullmatch(external_id):
        raise ValueError(
            f"Invalid external_id '{external_id}': must match ^[a-zA-Z0-9_.-]{{1,120}}$"
        )
    canonical_device_id = f"{bridge_id}:{external_id}"
    control_type: ConnectedControlType = item.control_type
    if control_type not in VALID_CONTROL_TYPES:
        raise ValueError(f"Unsupported control_type '{control_type}'")
    risk_tier: BridgeRiskTier = item.risk_tier
    if risk_tier not in VALID_RISK_TIERS:
        raise ValueError(f"Unsupported risk_tier '{risk_tier}'")

    return {
        "bridge_id": bridge_id,
        "device_id": canonical_device_id,
        "external_id": external_id,
        "name": item.name.strip() or external_id,
        "area": item.area.strip(),
        "control_type": control_type,
        "state": str(item.state).strip() or "unknown",
        "attributes": dict(item.attributes or {}),
        "default_risk_tier": risk_tier,
    }


def _row_to_device_dto(
    row: Any,
    *,
    user_override_tier: str = "",
    supports_schedules: bool | None = None,
) -> ConnectedDeviceDTO:
    attrs_raw = json.loads(str(row["attributes_json"] or "{}"))
    attrs = attrs_raw if isinstance(attrs_raw, dict) else {}
    effective_tier = max_risk_tier(
        str(row["default_risk_tier"] or "low"),
        str(row["risk_tier_override"] or ""),
        user_override_tier,
    )
    if supports_schedules is None:
        row_keys = row.keys() if hasattr(row, "keys") else ()
        resolved_supports = bool(row["supports_schedules"]) if "supports_schedules" in row_keys else False
    else:
        resolved_supports = bool(supports_schedules)
    return ConnectedDeviceDTO(
        bridge_id=str(row["bridge_id"]),
        device_id=str(row["device_id"]),
        external_id=str(row["external_id"]),
        name=str(row["name"]),
        area=str(row["area"] or ""),
        control_type=str(row["control_type"]),  # type: ignore[arg-type]
        state=str(row["state"]),
        attributes=attrs,
        risk_tier=effective_tier,
        supports_schedules=resolved_supports,
    )


def _format_bridge_summary(row: Any, devices: list[ConnectedDeviceDTO]) -> dict[str, Any]:
    has_token = bool(str(row["bridge_token"] or ""))
    has_secret = bool(str(row["webhook_secret_hash"] or ""))
    row_keys = row.keys() if hasattr(row, "keys") else ()
    supports_sched = bool(row["supports_schedules"]) if "supports_schedules" in row_keys else False
    return {
        "bridge_id": str(row["bridge_id"]),
        "display_name": str(row["display_name"]),
        "base_url": str(row["base_url"]),
        "is_enabled": bool(row["is_enabled"]),
        "supports_schedules": supports_sched,
        "has_bridge_token": has_token,
        "bridge_token_masked": "***REDACTED***" if has_token else "",
        "has_webhook_secret": has_secret,
        "webhook_secret_masked": "***REDACTED***" if has_secret else "",
        "device_count": len(devices),
        "devices": [d.model_dump() for d in devices],
        "last_sync_at": str(row["last_sync_at"] or ""),
        "last_health_status": str(row["last_health_status"] or "unknown"),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }


class BridgeStore:
    """SQLite-backed registry for external Device Bridges and Connected Devices."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    def _ensure_schema(self) -> None:
        init_db(self.db_path)

    async def upsert_bridge(
        self,
        *,
        bridge_id: str,
        display_name: str,
        base_url: str,
        bridge_token: str | None = None,
        webhook_secret: str | None = None,
        is_enabled: bool = True,
        supports_schedules: bool | None = None,
        devices: Sequence[ConnectedDeviceCatalogInput | dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        clean_id = validate_bridge_id(bridge_id)
        clean_url = validate_base_url(base_url)
        clean_name = display_name.strip() or clean_id
        normalized_devices = (
            [normalize_catalog_item(clean_id, d) for d in devices]
            if devices is not None
            else None
        )
        now = _utc_now_iso()

        def _save() -> dict[str, Any]:
            self._ensure_schema()
            with connect_db(self.db_path) as conn:
                existing = conn.execute(
                    "SELECT * FROM device_bridges WHERE bridge_id = ?",
                    (clean_id,),
                ).fetchone()
                if existing is None:
                    tok = (bridge_token or "").strip()
                    wh_hash = (
                        hash_bridge_secret(webhook_secret.strip())
                        if webhook_secret and webhook_secret.strip()
                        else ""
                    )
                    last_sync = now if normalized_devices is not None else ""
                    sched_int = 1 if supports_schedules else 0
                    conn.execute(
                        """
                        INSERT INTO device_bridges (
                            bridge_id, display_name, base_url, bridge_token,
                            webhook_secret_hash, is_enabled, supports_schedules,
                            last_sync_at, last_health_status, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'unknown', ?, ?)
                        """,
                        (
                            clean_id,
                            clean_name,
                            clean_url,
                            tok,
                            wh_hash,
                            1 if is_enabled else 0,
                            sched_int,
                            last_sync,
                            now,
                            now,
                        ),
                    )
                else:
                    tok = (
                        bridge_token.strip()
                        if bridge_token is not None and bridge_token.strip()
                        else str(existing["bridge_token"] or "")
                    )
                    wh_hash = (
                        hash_bridge_secret(webhook_secret.strip())
                        if webhook_secret is not None and webhook_secret.strip()
                        else str(existing["webhook_secret_hash"] or "")
                    )
                    last_sync = (
                        now
                        if normalized_devices is not None
                        else str(existing["last_sync_at"] or "")
                    )
                    sched_int = (
                        (1 if supports_schedules else 0)
                        if supports_schedules is not None
                        else int(existing["supports_schedules"] or 0)
                    )
                    conn.execute(
                        """
                        UPDATE device_bridges
                        SET display_name = ?, base_url = ?, bridge_token = ?,
                            webhook_secret_hash = ?, is_enabled = ?,
                            supports_schedules = ?, last_sync_at = ?, updated_at = ?
                        WHERE bridge_id = ?
                        """,
                        (
                            clean_name,
                            clean_url,
                            tok,
                            wh_hash,
                            1 if is_enabled else 0,
                            sched_int,
                            last_sync,
                            now,
                            clean_id,
                        ),
                    )

                if normalized_devices is not None:
                    self._replace_bridge_catalog_sync(conn, clean_id, normalized_devices, now)
                conn.commit()

                row = conn.execute(
                    "SELECT * FROM device_bridges WHERE bridge_id = ?",
                    (clean_id,),
                ).fetchone()
                dev_rows = conn.execute(
                    "SELECT * FROM connected_devices WHERE bridge_id = ? ORDER BY device_id",
                    (clean_id,),
                ).fetchall()
                b_supports = bool(row["supports_schedules"])
                return _format_bridge_summary(
                    row,
                    [_row_to_device_dto(r, supports_schedules=b_supports) for r in dev_rows],
                )

        return await run_db(_save)

    def _replace_bridge_catalog_sync(
        self,
        conn: Any,
        bridge_id: str,
        normalized_devices: Sequence[dict[str, Any]],
        now_iso: str,
    ) -> list[ConnectedDeviceDTO]:
        existing_overrides = {
            str(r["device_id"]): str(r["risk_tier_override"] or "")
            for r in conn.execute(
                "SELECT device_id, risk_tier_override FROM connected_devices WHERE bridge_id = ?",
                (bridge_id,),
            ).fetchall()
        }
        incoming_ids = {d["device_id"] for d in normalized_devices}
        for old_id in set(existing_overrides) - incoming_ids:
            conn.execute("DELETE FROM connected_devices WHERE device_id = ?", (old_id,))

        for dev in normalized_devices:
            preserved_override = existing_overrides.get(dev["device_id"], "")
            conn.execute(
                """
                INSERT INTO connected_devices (
                    device_id, bridge_id, external_id, name, area,
                    control_type, state, attributes_json,
                    default_risk_tier, risk_tier_override, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(device_id) DO UPDATE SET
                    external_id = excluded.external_id,
                    name = excluded.name,
                    area = excluded.area,
                    control_type = excluded.control_type,
                    state = excluded.state,
                    attributes_json = excluded.attributes_json,
                    default_risk_tier = excluded.default_risk_tier,
                    risk_tier_override = excluded.risk_tier_override,
                    updated_at = excluded.updated_at
                """,
                (
                    dev["device_id"],
                    bridge_id,
                    dev["external_id"],
                    dev["name"],
                    dev["area"],
                    dev["control_type"],
                    dev["state"],
                    json.dumps(dev["attributes"], ensure_ascii=False),
                    dev["default_risk_tier"],
                    preserved_override,
                    now_iso,
                ),
            )
        rows = conn.execute(
            """
            SELECT cd.*, db.supports_schedules AS supports_schedules
            FROM connected_devices cd
            JOIN device_bridges db ON db.bridge_id = cd.bridge_id
            WHERE cd.bridge_id = ?
            ORDER BY cd.device_id
            """,
            (bridge_id,),
        ).fetchall()
        return [_row_to_device_dto(r) for r in rows]

    async def list_bridges_for_owner(self) -> list[dict[str, Any]]:
        def _query() -> list[dict[str, Any]]:
            self._ensure_schema()
            with connect_db(self.db_path) as conn:
                b_rows = conn.execute(
                    "SELECT * FROM device_bridges ORDER BY bridge_id"
                ).fetchall()
                d_rows = conn.execute(
                    """
                    SELECT cd.*, db.supports_schedules AS supports_schedules
                    FROM connected_devices cd
                    JOIN device_bridges db ON db.bridge_id = cd.bridge_id
                    ORDER BY cd.device_id
                    """
                ).fetchall()
            by_bridge: dict[str, list[ConnectedDeviceDTO]] = {}
            for dr in d_rows:
                by_bridge.setdefault(str(dr["bridge_id"]), []).append(_row_to_device_dto(dr))
            return [
                _format_bridge_summary(br, by_bridge.get(str(br["bridge_id"]), []))
                for br in b_rows
            ]

        return await run_db(_query)

    async def delete_bridge(self, bridge_id: str) -> bool:
        clean_id = validate_bridge_id(bridge_id)

        def _del() -> bool:
            self._ensure_schema()
            with connect_db(self.db_path) as conn:
                conn.execute("DELETE FROM connected_devices WHERE bridge_id = ?", (clean_id,))
                cur = conn.execute("DELETE FROM device_bridges WHERE bridge_id = ?", (clean_id,))
                conn.commit()
                return cur.rowcount > 0

        return await run_db(_del)

    async def _get_bridge_record(self, bridge_id: str) -> dict[str, Any] | None:
        clean_id = validate_bridge_id(bridge_id)

        def _get() -> dict[str, Any] | None:
            self._ensure_schema()
            with connect_db(self.db_path) as conn:
                row = conn.execute(
                    "SELECT * FROM device_bridges WHERE bridge_id = ?",
                    (clean_id,),
                ).fetchone()
                return dict(row) if row is not None else None

        return await run_db(_get)

    @staticmethod
    def _build_bridge_headers(bridge_token: str) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if bridge_token.strip():
            headers["Authorization"] = f"Bearer {bridge_token.strip()}"
        return headers

    async def check_bridge_health(
        self,
        bridge_id: str,
        *,
        transport: Any | None = None,
    ) -> dict[str, Any]:
        bridge = await self._get_bridge_record(bridge_id)
        if bridge is None:
            raise LookupError(f"Device Bridge '{bridge_id}' not found")
        base_url = str(bridge["base_url"]).rstrip("/")
        headers = self._build_bridge_headers(str(bridge["bridge_token"] or ""))

        reachable = False
        detail: Any = ""
        try:
            async with httpx.AsyncClient(
                transport=transport,
                timeout=BRIDGE_TIMEOUT_SECONDS,
                trust_env=should_trust_proxy_env(base_url),
            ) as client:
                resp = await client.get(f"{base_url}/health", headers=headers)
                if resp.status_code == 404:
                    resp = await client.get(f"{base_url}/devices", headers=headers)
                reachable = 200 <= resp.status_code < 300
                detail = resp.json() if resp.content else {"http_status": resp.status_code}
                if not reachable:
                    detail = f"HTTP {resp.status_code}"
        except (httpx.HTTPError, ValueError) as exc:
            reachable = False
            detail = str(exc)

        status_label = "ok" if reachable else "unreachable"
        reported_supports: bool | None = None
        if reachable and isinstance(detail, dict) and "supports_schedules" in detail:
            reported_supports = bool(detail["supports_schedules"])
        effective_supports = (
            reported_supports
            if reported_supports is not None
            else bool(bridge.get("supports_schedules", 0))
        )
        now = _utc_now_iso()

        def _update_health() -> None:
            with connect_db(self.db_path) as conn:
                if reported_supports is not None:
                    conn.execute(
                        """
                        UPDATE device_bridges
                        SET last_health_status = ?, supports_schedules = ?, updated_at = ?
                        WHERE bridge_id = ?
                        """,
                        (status_label, 1 if reported_supports else 0, now, bridge["bridge_id"]),
                    )
                else:
                    conn.execute(
                        "UPDATE device_bridges SET last_health_status = ?, updated_at = ? WHERE bridge_id = ?",
                        (status_label, now, bridge["bridge_id"]),
                    )
                conn.commit()

        await run_db(_update_health)
        return {
            "bridge_id": bridge["bridge_id"],
            "reachable": reachable,
            "status": status_label,
            "supports_schedules": effective_supports,
            "detail": detail,
        }

    async def sync_bridge_devices(
        self,
        bridge_id: str,
        *,
        inline_devices: Sequence[ConnectedDeviceCatalogInput | dict[str, Any]] | None = None,
        transport: Any | None = None,
    ) -> dict[str, Any]:
        bridge = await self._get_bridge_record(bridge_id)
        if bridge is None:
            raise LookupError(f"Device Bridge '{bridge_id}' not found")
        clean_id = str(bridge["bridge_id"])

        reported_supports: bool | None = None
        if inline_devices is not None:
            raw_list: Sequence[Any] = inline_devices
        else:
            base_url = str(bridge["base_url"]).rstrip("/")
            headers = self._build_bridge_headers(str(bridge["bridge_token"] or ""))
            try:
                async with httpx.AsyncClient(
                    transport=transport,
                    timeout=BRIDGE_TIMEOUT_SECONDS,
                    trust_env=should_trust_proxy_env(base_url),
                ) as client:
                    resp = await client.get(f"{base_url}/devices", headers=headers)
                    resp.raise_for_status()
                    payload = resp.json()
            except (httpx.HTTPError, ValueError) as exc:
                raise RuntimeError(f"Failed to sync Device Bridge '{clean_id}': {exc}") from exc

            if isinstance(payload, dict) and isinstance(payload.get("devices"), list):
                raw_list = payload["devices"]
                if "supports_schedules" in payload:
                    reported_supports = bool(payload["supports_schedules"])
            elif isinstance(payload, list):
                raw_list = payload
            else:
                raise ValueError("Bridge /devices endpoint must return {'devices': [...]} or [...]")

        normalized = [normalize_catalog_item(clean_id, item) for item in raw_list]
        now = _utc_now_iso()

        def _save_catalog() -> tuple[dict[str, Any], list[ConnectedDeviceDTO]]:
            with connect_db(self.db_path) as conn:
                if reported_supports is not None:
                    conn.execute(
                        """
                        UPDATE device_bridges
                        SET last_sync_at = ?, last_health_status = 'ok',
                            supports_schedules = ?, updated_at = ?
                        WHERE bridge_id = ?
                        """,
                        (now, 1 if reported_supports else 0, now, clean_id),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE device_bridges
                        SET last_sync_at = ?, last_health_status = 'ok', updated_at = ?
                        WHERE bridge_id = ?
                        """,
                        (now, now, clean_id),
                    )
                dtos = self._replace_bridge_catalog_sync(conn, clean_id, normalized, now)
                conn.commit()
                b_row = conn.execute(
                    "SELECT * FROM device_bridges WHERE bridge_id = ?",
                    (clean_id,),
                ).fetchone()
                return _format_bridge_summary(b_row, dtos), dtos

        summary, dtos = await run_db(_save_catalog)
        return {
            "bridge": summary,
            "devices": [d.model_dump() for d in dtos],
            "synced_count": len(dtos),
        }

    async def list_connected_devices_for_user(self, user: Principal) -> list[ConnectedDeviceDTO]:
        def _query() -> list[ConnectedDeviceDTO]:
            if not self.db_path.is_file():
                return []
            self._ensure_schema()
            with connect_db(self.db_path) as conn:
                rows = conn.execute(
                    """
                    SELECT cd.*, db.supports_schedules AS supports_schedules
                    FROM connected_devices cd
                    JOIN device_bridges db ON db.bridge_id = cd.bridge_id
                    WHERE db.is_enabled = 1
                    ORDER BY cd.device_id
                    """
                ).fetchall()
                if user.is_owner:
                    return [_row_to_device_dto(r) for r in rows]
                policy = self._load_policy_sync(conn, user.user_id)
                overrides = policy["risk_tier_overrides"]
                return [
                    _row_to_device_dto(
                        r,
                        user_override_tier=overrides.get(str(r["device_id"]), ""),
                    )
                    for r in rows
                    if self._row_matches_policy(r, policy)
                ]

        return await run_db(_query)

    @staticmethod
    def _load_policy_sync(conn: Any, user_id: str) -> dict[str, Any]:
        row = conn.execute(
            "SELECT * FROM bridge_access_policies WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        if row is None:
            return {
                "user_id": user_id,
                "bridge_ids": [],
                "areas": [],
                "device_ids": [],
                "risk_tier_overrides": {},
                "updated_at": "",
            }
        b_ids = json.loads(str(row["bridge_ids_json"] or "[]"))
        areas = json.loads(str(row["areas_json"] or "[]"))
        d_ids = json.loads(str(row["device_ids_json"] or "[]"))
        ov_raw = json.loads(str(row["risk_tier_overrides_json"] or "{}"))
        return {
            "user_id": user_id,
            "bridge_ids": [str(x) for x in b_ids] if isinstance(b_ids, list) else [],
            "areas": [str(x) for x in areas] if isinstance(areas, list) else [],
            "device_ids": [str(x) for x in d_ids] if isinstance(d_ids, list) else [],
            "risk_tier_overrides": (
                {str(k): str(v) for k, v in ov_raw.items() if str(v) in VALID_RISK_TIERS}
                if isinstance(ov_raw, dict)
                else {}
            ),
            "updated_at": str(row["updated_at"] or ""),
        }

    @staticmethod
    def _row_matches_policy(row: Any, policy: dict[str, Any]) -> bool:
        b_id = str(row["bridge_id"])
        d_id = str(row["device_id"])
        area_cf = str(row["area"] or "").strip().casefold()
        allowed_bridges = set(policy.get("bridge_ids") or [])
        if "*" in allowed_bridges or b_id in allowed_bridges:
            return True
        allowed_devices = set(policy.get("device_ids") or [])
        if "*" in allowed_devices or d_id in allowed_devices:
            return True
        if area_cf:
            allowed_areas = {
                str(a).strip().casefold()
                for a in (policy.get("areas") or [])
                if str(a).strip()
            }
            if area_cf in allowed_areas:
                return True
        return False

    async def get_user_access_policy(self, user_id: str) -> dict[str, Any]:
        clean_uid = validate_user_id(user_id.strip())

        def _get() -> dict[str, Any]:
            self._ensure_schema()
            with connect_db(self.db_path) as conn:
                if clean_uid == OWNER_USER_ID:
                    return {
                        "user_id": OWNER_USER_ID,
                        "bridge_ids": ["*"],
                        "areas": [],
                        "device_ids": ["*"],
                        "risk_tier_overrides": {},
                        "updated_at": "",
                    }
                return self._load_policy_sync(conn, clean_uid)

        return await run_db(_get)

    async def save_user_access_policy(
        self,
        user_id: str,
        *,
        bridge_ids: Sequence[str] = (),
        areas: Sequence[str] = (),
        device_ids: Sequence[str] = (),
        risk_tier_overrides: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        clean_uid = validate_user_id(user_id.strip())
        if clean_uid == OWNER_USER_ID:
            raise ValueError("Owner inherently has full access to all Device Bridges")

        clean_bridges = list(
            dict.fromkeys(
                "*" if b.strip() == "*" else validate_bridge_id(b)
                for b in bridge_ids
                if b and b.strip()
            )
        )
        clean_areas = list(
            dict.fromkeys(a.strip()[:120] for a in areas if a and a.strip())
        )
        clean_devices = list(
            dict.fromkeys(d.strip()[:160] for d in device_ids if d and d.strip())
        )
        clean_overrides: dict[str, BridgeRiskTier] = {}
        for dev_key, raw_tier in (risk_tier_overrides or {}).items():
            clean_key = dev_key.strip()
            clean_tier = str(raw_tier).strip().lower()
            if not clean_key:
                continue
            if clean_tier not in VALID_RISK_TIERS:
                raise ValueError(f"Invalid risk_tier '{raw_tier}' in risk_tier_overrides")
            clean_overrides[clean_key] = clean_tier  # type: ignore[assignment]

        now = _utc_now_iso()

        def _save() -> dict[str, Any]:
            self._ensure_schema()
            with connect_db(self.db_path) as conn:
                if clean_overrides:
                    placeholders = ",".join("?" for _ in clean_overrides)
                    dev_rows = conn.execute(
                        f"SELECT device_id, default_risk_tier, risk_tier_override "  # noqa: S608
                        f"FROM connected_devices WHERE device_id IN ({placeholders})",
                        tuple(clean_overrides.keys()),
                    ).fetchall()
                    for dr in dev_rows:
                        did = str(dr["device_id"])
                        floor_tier = max_risk_tier(
                            str(dr["default_risk_tier"] or "low"),
                            str(dr["risk_tier_override"] or ""),
                        )
                        requested_tier = clean_overrides[did]
                        if _RISK_RANK[requested_tier] < _RISK_RANK[floor_tier]:
                            raise ValueError(
                                f"Risk tier override for '{did}' cannot downgrade below '{floor_tier}'"
                            )

                conn.execute(
                    """
                    INSERT INTO bridge_access_policies (
                        user_id, bridge_ids_json, areas_json,
                        device_ids_json, risk_tier_overrides_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(user_id) DO UPDATE SET
                        bridge_ids_json = excluded.bridge_ids_json,
                        areas_json = excluded.areas_json,
                        device_ids_json = excluded.device_ids_json,
                        risk_tier_overrides_json = excluded.risk_tier_overrides_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        clean_uid,
                        json.dumps(clean_bridges, ensure_ascii=False),
                        json.dumps(clean_areas, ensure_ascii=False),
                        json.dumps(clean_devices, ensure_ascii=False),
                        json.dumps(clean_overrides, ensure_ascii=False),
                        now,
                    ),
                )
                conn.commit()
                return self._load_policy_sync(conn, clean_uid)

        return await run_db(_save)

    async def update_device_risk_tier(
        self,
        device_id: str,
        risk_tier: str,
    ) -> ConnectedDeviceDTO:
        clean_did = device_id.strip()
        clean_tier = risk_tier.strip().lower()
        if clean_tier not in VALID_RISK_TIERS:
            raise ValueError(f"Unsupported risk_tier '{risk_tier}'")
        now = _utc_now_iso()

        def _update() -> ConnectedDeviceDTO:
            self._ensure_schema()
            with connect_db(self.db_path) as conn:
                row = conn.execute(
                    "SELECT * FROM connected_devices WHERE device_id = ?",
                    (clean_did,),
                ).fetchone()
                if row is None:
                    raise LookupError(f"Connected Device '{clean_did}' not found")
                base_tier = str(row["default_risk_tier"] or "low").strip().lower()
                if _RISK_RANK[clean_tier] < _RISK_RANK.get(base_tier, 0):
                    raise ValueError(
                        f"Cannot downgrade Connected Device '{clean_did}' below default risk_tier '{base_tier}'"
                    )
                override_val = "" if clean_tier == base_tier else clean_tier
                conn.execute(
                    "UPDATE connected_devices SET risk_tier_override = ?, updated_at = ? WHERE device_id = ?",
                    (override_val, now, clean_did),
                )
                conn.commit()
                updated = conn.execute(
                    """
                    SELECT cd.*, db.supports_schedules AS supports_schedules
                    FROM connected_devices cd
                    JOIN device_bridges db ON db.bridge_id = cd.bridge_id
                    WHERE cd.device_id = ?
                    """,
                    (clean_did,),
                ).fetchone()
                return _row_to_device_dto(updated)

        return await run_db(_update)

    async def get_authorized_device_for_user(
        self,
        user: Principal,
        device_id: str,
    ) -> ConnectedDeviceDTO:
        clean_did = device_id.strip()

        def _lookup() -> ConnectedDeviceDTO:
            self._ensure_schema()
            with connect_db(self.db_path) as conn:
                row = conn.execute(
                    """
                    SELECT cd.*, db.supports_schedules AS supports_schedules
                    FROM connected_devices cd
                    JOIN device_bridges db ON db.bridge_id = cd.bridge_id
                    WHERE cd.device_id = ? AND db.is_enabled = 1
                    """,
                    (clean_did,),
                ).fetchone()
                if user.is_owner:
                    if row is None:
                        raise LookupError(f"Connected Device '{clean_did}' not found")
                    return _row_to_device_dto(row)

                if row is None:
                    raise PermissionError(
                        f"Access Policy denies access to Connected Device '{clean_did}'"
                    )
                policy = self._load_policy_sync(conn, user.user_id)
                if not self._row_matches_policy(row, policy):
                    raise PermissionError(
                        f"Access Policy denies access to Connected Device '{clean_did}'"
                    )
                return _row_to_device_dto(
                    row,
                    user_override_tier=policy["risk_tier_overrides"].get(clean_did, ""),
                )

        return await run_db(_lookup)

    async def has_authorized_devices(self, user: Principal) -> bool:
        devices = await self.list_connected_devices_for_user(user)
        return len(devices) > 0

    async def execute_device_action(
        self,
        user: Principal,
        *,
        device_id: str,
        action: str,
        value: Any = None,
        transport: Any | None = None,
    ) -> ConnectedDeviceDTO:
        device = await self.get_authorized_device_for_user(user, device_id)
        if device.control_type == "sensor":
            raise ValueError("Read-only sensor Connected Device does not accept control actions")
        clean_action = action.strip()
        if clean_action not in VALID_DEVICE_ACTIONS:
            raise ValueError(f"Unsupported action '{action}'")
        if clean_action == "set_value" and value is None:
            raise ValueError("Action 'set_value' requires a non-null 'value'")

        bridge = await self._get_bridge_record(device.bridge_id)
        if bridge is None or not bool(bridge.get("is_enabled", 1)):
            raise LookupError(f"Device Bridge '{device.bridge_id}' is unavailable")

        base_url = str(bridge["base_url"]).rstrip("/")
        headers = self._build_bridge_headers(str(bridge["bridge_token"] or ""))
        outbound_payload = {
            "bridge_id": device.bridge_id,
            "device_id": device.device_id,
            "external_id": device.external_id,
            "action": clean_action,
            "value": value,
        }
        try:
            async with httpx.AsyncClient(
                transport=transport,
                timeout=BRIDGE_TIMEOUT_SECONDS,
                trust_env=should_trust_proxy_env(base_url),
            ) as client:
                resp = await client.post(
                    f"{base_url}/execute",
                    headers=headers,
                    json=outbound_payload,
                )
                resp.raise_for_status()
                body = resp.json() if resp.content else {}
        except (httpx.HTTPError, ValueError) as exc:
            raise RuntimeError(
                f"Device Bridge '{device.bridge_id}' failed to execute '{clean_action}': {exc}"
            ) from exc

        reported = (
            body.get("device")
            if isinstance(body, dict) and isinstance(body.get("device"), dict)
            else (body if isinstance(body, dict) else {})
        )
        new_state = reported.get("state")
        if new_state is None:
            if clean_action == "turn_on":
                new_state = "on"
            elif clean_action == "turn_off":
                new_state = "off"
            elif clean_action == "set_value":
                new_state = str(value)
            else:
                new_state = device.state
        clean_state = str(new_state).strip() or device.state
        raw_attrs = reported.get("attributes")
        clean_attrs = dict(raw_attrs) if isinstance(raw_attrs, dict) else dict(device.attributes)
        now = _utc_now_iso()

        def _persist_state() -> None:
            with connect_db(self.db_path) as conn:
                conn.execute(
                    """
                    UPDATE connected_devices
                    SET state = ?, attributes_json = ?, updated_at = ?
                    WHERE device_id = ?
                    """,
                    (
                        clean_state,
                        json.dumps(clean_attrs, ensure_ascii=False),
                        now,
                        device.device_id,
                    ),
                )
                conn.commit()

        await run_db(_persist_state)
        return await self.get_authorized_device_for_user(user, device.device_id)

    @staticmethod
    def _parse_bridge_schedule_dto(raw: Any, *, device_id: str) -> DeviceScheduleDTO:
        if not isinstance(raw, dict):
            raise RuntimeError("Device Bridge returned an invalid Device Schedule payload")
        data = dict(raw)
        data["device_id"] = device_id
        data["weekdays"] = validate_schedule_weekdays(data.get("weekdays"))
        try:
            return DeviceScheduleDTO.model_validate(data)
        except Exception as exc:
            raise RuntimeError(f"Invalid Device Schedule returned by bridge: {exc}") from exc

    @staticmethod
    def _extract_error_detail(resp: httpx.Response) -> str:
        try:
            body = resp.json()
            if isinstance(body, dict) and body.get("detail"):
                return str(body["detail"])
        except ValueError:
            pass
        return f"HTTP {resp.status_code}"

    @classmethod
    def _raise_for_bridge_schedule_status(
        cls,
        bridge_id: str,
        operation: str,
        resp: httpx.Response,
    ) -> None:
        if 200 <= resp.status_code < 300:
            return
        detail = cls._extract_error_detail(resp)
        if resp.status_code == 501:
            raise NotImplementedError(detail)
        if resp.status_code == 404:
            raise LookupError(detail)
        if resp.status_code == 403:
            raise PermissionError(detail)
        if resp.status_code in (400, 422):
            raise ValueError(detail)
        raise RuntimeError(f"Device Bridge '{bridge_id}' failed to {operation}: {detail}")

    async def _require_enabled_bridge(self, bridge_id: str) -> tuple[str, dict[str, str]]:
        bridge = await self._get_bridge_record(bridge_id)
        if bridge is None or not bool(bridge.get("is_enabled", 1)):
            raise LookupError(f"Device Bridge '{bridge_id}' is unavailable")
        base_url = str(bridge["base_url"]).rstrip("/")
        headers = self._build_bridge_headers(str(bridge["bridge_token"] or ""))
        return base_url, headers

    async def list_device_schedules(
        self,
        device: ConnectedDeviceDTO,
        *,
        transport: Any | None = None,
    ) -> tuple[bool, list[DeviceScheduleDTO]]:
        if not device.supports_schedules:
            return False, []
        if device.control_type == "sensor":
            return True, []

        base_url, headers = await self._require_enabled_bridge(device.bridge_id)
        ext_seg = quote(device.external_id, safe=".:_-")
        try:
            async with httpx.AsyncClient(
                transport=transport,
                timeout=BRIDGE_TIMEOUT_SECONDS,
                trust_env=should_trust_proxy_env(base_url),
            ) as client:
                resp = await client.get(
                    f"{base_url}/devices/{ext_seg}/schedules",
                    headers=headers,
                )
        except httpx.HTTPError as exc:
            raise RuntimeError(
                f"Device Bridge '{device.bridge_id}' failed to list schedules: {exc}"
            ) from exc

        if resp.status_code == 501:
            return False, []
        self._raise_for_bridge_schedule_status(device.bridge_id, "list schedules", resp)
        try:
            body = resp.json() if resp.content else {}
        except ValueError as exc:
            raise RuntimeError(
                f"Device Bridge '{device.bridge_id}' returned malformed schedule JSON"
            ) from exc

        raw_items = (
            body.get("schedules", [])
            if isinstance(body, dict)
            else (body if isinstance(body, list) else [])
        )
        if not isinstance(raw_items, list):
            raise RuntimeError("Device Bridge /schedules endpoint must return a list")
        return True, [
            self._parse_bridge_schedule_dto(item, device_id=device.device_id)
            for item in raw_items
        ]

    async def create_device_schedule(
        self,
        device: ConnectedDeviceDTO,
        *,
        payload: dict[str, Any],
        transport: Any | None = None,
    ) -> DeviceScheduleDTO:
        if not device.supports_schedules:
            raise NotImplementedError(
                f"Cầu nối '{device.bridge_id}' hiện chưa hỗ trợ thiết lập lịch hẹn thiết bị."
            )
        base_url, headers = await self._require_enabled_bridge(device.bridge_id)
        ext_seg = quote(device.external_id, safe=".:_-")
        try:
            async with httpx.AsyncClient(
                transport=transport,
                timeout=BRIDGE_TIMEOUT_SECONDS,
                trust_env=should_trust_proxy_env(base_url),
            ) as client:
                resp = await client.post(
                    f"{base_url}/devices/{ext_seg}/schedules",
                    headers=headers,
                    json=payload,
                )
        except httpx.HTTPError as exc:
            raise RuntimeError(
                f"Device Bridge '{device.bridge_id}' failed to create schedule: {exc}"
            ) from exc

        self._raise_for_bridge_schedule_status(device.bridge_id, "create schedule", resp)
        try:
            body = resp.json() if resp.content else {}
        except ValueError as exc:
            raise RuntimeError(
                f"Device Bridge '{device.bridge_id}' returned malformed schedule JSON"
            ) from exc
        raw_sched = body.get("schedule") if isinstance(body, dict) and "schedule" in body else body
        return self._parse_bridge_schedule_dto(raw_sched, device_id=device.device_id)

    async def update_device_schedule(
        self,
        device: ConnectedDeviceDTO,
        *,
        schedule_id: str,
        payload: dict[str, Any],
        transport: Any | None = None,
    ) -> DeviceScheduleDTO:
        clean_sid = validate_schedule_id(schedule_id)
        if not device.supports_schedules:
            raise NotImplementedError(
                f"Cầu nối '{device.bridge_id}' hiện chưa hỗ trợ thiết lập lịch hẹn thiết bị."
            )
        base_url, headers = await self._require_enabled_bridge(device.bridge_id)
        ext_seg = quote(device.external_id, safe=".:_-")
        sid_seg = quote(clean_sid, safe=".:_-")
        try:
            async with httpx.AsyncClient(
                transport=transport,
                timeout=BRIDGE_TIMEOUT_SECONDS,
                trust_env=should_trust_proxy_env(base_url),
            ) as client:
                resp = await client.patch(
                    f"{base_url}/devices/{ext_seg}/schedules/{sid_seg}",
                    headers=headers,
                    json=payload,
                )
        except httpx.HTTPError as exc:
            raise RuntimeError(
                f"Device Bridge '{device.bridge_id}' failed to update schedule: {exc}"
            ) from exc

        self._raise_for_bridge_schedule_status(device.bridge_id, "update schedule", resp)
        try:
            body = resp.json() if resp.content else {}
        except ValueError as exc:
            raise RuntimeError(
                f"Device Bridge '{device.bridge_id}' returned malformed schedule JSON"
            ) from exc
        raw_sched = body.get("schedule") if isinstance(body, dict) and "schedule" in body else body
        return self._parse_bridge_schedule_dto(raw_sched, device_id=device.device_id)

    async def delete_device_schedule(
        self,
        device: ConnectedDeviceDTO,
        *,
        schedule_id: str,
        transport: Any | None = None,
    ) -> dict[str, Any]:
        clean_sid = validate_schedule_id(schedule_id)
        if not device.supports_schedules:
            raise NotImplementedError(
                f"Cầu nối '{device.bridge_id}' hiện chưa hỗ trợ thiết lập lịch hẹn thiết bị."
            )
        base_url, headers = await self._require_enabled_bridge(device.bridge_id)
        ext_seg = quote(device.external_id, safe=".:_-")
        sid_seg = quote(clean_sid, safe=".:_-")
        try:
            async with httpx.AsyncClient(
                transport=transport,
                timeout=BRIDGE_TIMEOUT_SECONDS,
                trust_env=should_trust_proxy_env(base_url),
            ) as client:
                resp = await client.delete(
                    f"{base_url}/devices/{ext_seg}/schedules/{sid_seg}",
                    headers=headers,
                )
        except httpx.HTTPError as exc:
            raise RuntimeError(
                f"Device Bridge '{device.bridge_id}' failed to delete schedule: {exc}"
            ) from exc

        self._raise_for_bridge_schedule_status(device.bridge_id, "delete schedule", resp)
        return {
            "status": "ok",
            "deleted": True,
            "device_id": device.device_id,
            "schedule_id": clean_sid,
        }

    async def verify_webhook_secret(
        self,
        bridge_id: str,
        provided_secret: str | None,
    ) -> bool:
        try:
            clean_bid = validate_bridge_id(bridge_id)
        except ValueError:
            return False
        if not provided_secret or not provided_secret.strip():
            return False
        bridge = await self._get_bridge_record(clean_bid)
        if bridge is None or not bool(bridge.get("is_enabled", 1)):
            return False
        stored_hash = str(bridge.get("webhook_secret_hash") or "")
        if not stored_hash:
            return False
        candidate_hash = hash_bridge_secret(provided_secret.strip())
        return hmac.compare_digest(candidate_hash, stored_hash)

    async def record_webhook_alert(
        self,
        *,
        bridge_id: str,
        device_id: str,
        severity: str,
        title: str,
        message: str,
        state: str | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        clean_bid = validate_bridge_id(bridge_id)
        raw_did = device_id.strip()
        prefix = f"{clean_bid}:"
        canonical_did = raw_did if raw_did.startswith(prefix) else f"{clean_bid}:{raw_did}"
        alert_id = f"alrt_{uuid4().hex[:10]}"
        now = _utc_now_iso()

        def _record() -> dict[str, Any]:
            self._ensure_schema()
            with connect_db(self.db_path) as conn:
                dev_row = conn.execute(
                    "SELECT * FROM connected_devices WHERE device_id = ? AND bridge_id = ?",
                    (canonical_did, clean_bid),
                ).fetchone()
                if dev_row is not None and (state is not None or attributes is not None):
                    next_state = (
                        state.strip()
                        if state is not None and state.strip()
                        else str(dev_row["state"])
                    )
                    if attributes is not None:
                        next_attrs_json = json.dumps(attributes, ensure_ascii=False)
                    else:
                        next_attrs_json = str(dev_row["attributes_json"] or "{}")
                    conn.execute(
                        """
                        UPDATE connected_devices
                        SET state = ?, attributes_json = ?, updated_at = ?
                        WHERE device_id = ?
                        """,
                        (next_state, next_attrs_json, now, canonical_did),
                    )
                    dev_row = conn.execute(
                        "SELECT * FROM connected_devices WHERE device_id = ?",
                        (canonical_did,),
                    ).fetchone()

                target_row: dict[str, Any] = (
                    dict(dev_row)
                    if dev_row is not None
                    else {
                        "bridge_id": clean_bid,
                        "device_id": canonical_did,
                        "area": "",
                    }
                )
                disabled_uids = {
                    str(r["user_id"])
                    for r in conn.execute(
                        "SELECT user_id FROM users WHERE is_active = 0"
                    ).fetchall()
                }
                pol_uids = [
                    str(r["user_id"])
                    for r in conn.execute(
                        "SELECT user_id FROM bridge_access_policies"
                    ).fetchall()
                ]
                recipients: set[str] = {OWNER_USER_ID}
                for uid in pol_uids:
                    if uid in disabled_uids or uid == OWNER_USER_ID:
                        continue
                    pol = self._load_policy_sync(conn, uid)
                    if self._row_matches_policy(target_row, pol):
                        recipients.add(uid)

                ordered_recipients = [
                    OWNER_USER_ID,
                    *sorted(u for u in recipients if u != OWNER_USER_ID),
                ]
                conn.execute(
                    """
                    INSERT INTO bridge_alert_events (
                        alert_id, bridge_id, device_id, severity,
                        title, message, recipient_users_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        alert_id,
                        clean_bid,
                        canonical_did,
                        severity,
                        title.strip(),
                        message.strip(),
                        json.dumps(ordered_recipients, ensure_ascii=False),
                        now,
                    ),
                )
                conn.commit()
                return {
                    "type": "bridge.alert.v1",
                    "alert_id": alert_id,
                    "bridge_id": clean_bid,
                    "device_id": canonical_did,
                    "severity": severity,
                    "title": title.strip(),
                    "message": message.strip(),
                    "timestamp": now,
                    "recipient_user_ids": ordered_recipients,
                }

        return await run_db(_record)

    async def list_alerts_for_user(
        self,
        user: Principal,
        *,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        capped = max(1, min(limit, 200))

        def _list() -> list[dict[str, Any]]:
            if not self.db_path.is_file():
                return []
            self._ensure_schema()
            with connect_db(self.db_path) as conn:
                rows = conn.execute(
                    "SELECT * FROM bridge_alert_events ORDER BY created_at DESC LIMIT ?",
                    (capped,),
                ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                rec_raw = json.loads(str(r["recipient_users_json"] or '["owner"]'))
                recipients = [str(x) for x in rec_raw] if isinstance(rec_raw, list) else [OWNER_USER_ID]
                if not user.is_owner and user.user_id not in recipients:
                    continue
                item: dict[str, Any] = {
                    "type": "bridge.alert.v1",
                    "alert_id": str(r["alert_id"]),
                    "bridge_id": str(r["bridge_id"]),
                    "device_id": str(r["device_id"]),
                    "severity": str(r["severity"]),
                    "title": str(r["title"]),
                    "message": str(r["message"]),
                    "timestamp": str(r["created_at"]),
                }
                if user.is_owner:
                    item["recipient_user_ids"] = recipients
                out.append(item)
            return out

        return await run_db(_list)

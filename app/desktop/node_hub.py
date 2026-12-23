from __future__ import annotations

import asyncio
import base64
import binascii
import os
import re
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from fastapi import WebSocket

from app.core.config import Settings, validate_user_id
from app.desktop.guards import (
    CURATED_ACTION_TOOLS,
    CURATED_DESKTOP_TOOLS,
    CURATED_OBSERVATION_TOOLS,
    DesktopError,
    DesktopPolicyError,
    DesktopTimeoutError,
    DesktopUnavailableError,
    enforce_app_policy_pre,
    enforce_snapshot_policy_post,
    evaluate_driver_health,
    sanitize_desktop_output,
    sanitize_desktop_text,
    validate_curated_tool,
)
from app.desktop.node_store import (
    _UNSET,
    DesktopNodeRecord,
    DesktopNodeStore,
    validate_desktop_node_id,
)
from app.desktop.store import DesktopConfigStore, _utc_now_iso
from app.security.receipts import ReceiptLedger, receipt_hash

if TYPE_CHECKING:
    from app.security.risk_gate import ApprovalStore

_KILL_SOCKET_TIMEOUT_SECONDS = 2.0
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_MAX_SCREENSHOT_BYTES = 5 * 1024 * 1024
_MAX_SCREENSHOT_B64_CHARS = 7_000_000
_MAX_STORED_SCREENSHOTS = 20
DESKTOP_SCREENSHOT_ID_RE = re.compile(r"^dshot_[a-f0-9]{12}$")


def _extract_screenshot_dimensions(metadata: Any) -> tuple[int | None, int | None]:
    if not isinstance(metadata, Mapping):
        return None, None
    w = _coerce_int_or_none(metadata.get("width"))
    h = _coerce_int_or_none(metadata.get("height"))
    if w is not None and h is not None:
        return w, h
    nested = metadata.get("data")
    if isinstance(nested, Mapping):
        return _extract_screenshot_dimensions(nested)
    return w, h


def persist_desktop_screenshot(
    raw_payload: Any,
    screenshots_dir: Path,
    *,
    max_files: int = _MAX_STORED_SCREENSHOTS,
) -> dict[str, Any]:
    """Validate PNG bytes from a desktop_screenshot payload, store atomically, prune old captures, and strip base64."""
    if not isinstance(raw_payload, Mapping):
        raise DesktopError("Desktop screenshot returned an invalid payload.")
    raw_b64 = raw_payload.get("image_base64")
    if not isinstance(raw_b64, str) or not raw_b64.strip():
        raise DesktopError("Desktop screenshot response did not include image data.")
    clean_b64 = raw_b64.strip()
    if len(clean_b64) > _MAX_SCREENSHOT_B64_CHARS:
        raise DesktopError("Desktop screenshot image exceeded maximum allowed size (5 MiB).")
    try:
        img_bytes = base64.b64decode(clean_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise DesktopError("Desktop screenshot contained invalid base64 image data.") from exc
    if not img_bytes or len(img_bytes) > _MAX_SCREENSHOT_BYTES:
        raise DesktopError("Desktop screenshot PNG exceeded maximum allowed size (5 MiB).")
    if not img_bytes.startswith(_PNG_MAGIC):
        raise DesktopError("Desktop screenshot payload is not a valid PNG image.")

    screenshots_dir.mkdir(parents=True, exist_ok=True)
    shot_id = f"dshot_{uuid4().hex[:12]}"
    target_path = screenshots_dir / f"{shot_id}.png"
    tmp_path = screenshots_dir / f".{shot_id}.tmp"
    try:
        tmp_path.write_bytes(img_bytes)
        with suppress(OSError):
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, target_path)
        with suppress(OSError):
            os.chmod(target_path, 0o600)
    finally:
        if tmp_path.exists():
            with suppress(OSError):
                tmp_path.unlink()

    # Prune oldest screenshots beyond max_files so disk usage stays bounded.
    if max_files > 0:
        existing = sorted(
            (p for p in screenshots_dir.glob("dshot_*.png") if p.is_file()),
            key=lambda p: p.stat().st_mtime_ns,
            reverse=True,
        )
        for stale in existing[max_files:]:
            with suppress(OSError):
                stale.unlink()

    width, height = _extract_screenshot_dimensions(raw_payload.get("metadata"))
    return {
        "screenshot_id": shot_id,
        "screenshot_url": f"/api/v1/owner/desktop/screenshots/{shot_id}.png",
        "format": "png",
        "width": width,
        "height": height,
        "bytes": len(img_bytes),
    }


def _coerce_int_or_none(value: Any) -> int | None:
    return value if (not isinstance(value, bool) and isinstance(value, int)) else None


@dataclass(slots=True)
class DesktopNodeConnection:
    node_id: str
    name: str
    hostname: str
    platform: str
    websocket: WebSocket
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    call_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    generation: int = 0
    last_active_app: str = ""
    snapshot_apps: dict[str, str] = field(default_factory=dict)
    binary_available: bool = False
    driver_healthy: bool | None = None
    driver_error: str | None = None
    last_probed_at: str | None = None
    process_running: bool = False
    process_pid: int | None = None


# shortcut: single-process in-memory WebSocket relay hub, upgrade to shared pub/sub broker if running multi-worker Assistant Core
class DesktopNodeHub:
    """In-memory bidirectional WebSocket relay hub for paired Owner Desktop Nodes."""

    def __init__(
        self,
        config_store: DesktopConfigStore,
        node_store: DesktopNodeStore,
        *,
        settings: Settings | None = None,
        receipt_ledger: ReceiptLedger | None = None,
        approval_store: ApprovalStore | None = None,
        call_timeout_seconds: float | None = None,
        max_output_chars: int | None = None,
    ) -> None:
        self.config_store = config_store
        self.node_store = node_store
        self.settings = settings or config_store.settings
        self.receipt_ledger = receipt_ledger
        self.approval_store = approval_store
        self.call_timeout_seconds = (
            float(call_timeout_seconds)
            if call_timeout_seconds is not None
            else (
                float(self.settings.agent_desktop_call_timeout_seconds)
                if self.settings is not None
                else 15.0
            )
        )
        self.max_output_chars = (
            int(max_output_chars)
            if max_output_chars is not None
            else (
                int(self.settings.agent_desktop_max_output_chars)
                if self.settings is not None
                else 6000
            )
        )
        self._connections: dict[str, DesktopNodeConnection] = {}
        self._pending_requests: dict[str, tuple[str, asyncio.Future[dict[str, Any]]]] = {}
        self._global_generation = 0

    @property
    def is_running(self) -> bool:
        return bool(self._connections)

    @property
    def desktop_screenshots_dir(self) -> Path:
        base_dir = Path(self.settings.data_dir) if self.settings is not None else Path("data")
        return base_dir / "desktop_screenshots"

    def online_node_ids(self) -> set[str]:
        return set(self._connections.keys())

    def get_connection(self, node_id: str) -> DesktopNodeConnection | None:
        return self._connections.get(str(node_id or "").strip())

    async def is_enabled(self) -> bool:
        return (await self.config_store.get_config()).enabled

    async def register_connection(
        self,
        node: DesktopNodeRecord,
        websocket: WebSocket,
    ) -> DesktopNodeConnection | None:
        existing = self._connections.pop(node.node_id, None)
        if existing is not None and existing.websocket is not websocket:
            existing.generation += 1
            self._fail_pending_for_node(
                node.node_id,
                DesktopUnavailableError(
                    f"Desktop Node '{node.node_id}' connection was replaced by a newer session."
                ),
            )
            with suppress(Exception):
                await asyncio.wait_for(
                    existing.websocket.close(code=1000, reason="Replaced by newer session"),
                    timeout=_KILL_SOCKET_TIMEOUT_SECONDS,
                )

        conn = DesktopNodeConnection(
            node_id=node.node_id,
            name=node.name,
            hostname=node.hostname,
            platform=node.platform,
            websocket=websocket,
            binary_available=node.binary_available,
            driver_healthy=node.driver_healthy,
            driver_error=node.driver_error,
        )
        self._connections[node.node_id] = conn

        # Close TOCTOU window: re-verify the node is still active after inserting into _connections.
        current = await self.node_store.get_node(node.node_id)
        if current is None or current.status != "active":
            self.unregister_connection(node.node_id, websocket)
            with suppress(Exception):
                await asyncio.wait_for(
                    websocket.close(code=1008, reason="Desktop Node revoked"),
                    timeout=_KILL_SOCKET_TIMEOUT_SECONDS,
                )
            return None
        return conn

    def unregister_connection(
        self,
        node_id: str,
        websocket: WebSocket | None = None,
    ) -> None:
        current = self._connections.get(node_id)
        if current is None:
            return
        if websocket is not None and current.websocket is not websocket:
            return
        self._connections.pop(node_id, None)
        current.generation += 1
        current.last_active_app = ""
        current.snapshot_apps.clear()
        self._fail_pending_for_node(
            node_id,
            DesktopUnavailableError(
                f"Desktop Node '{node_id}' disconnected before returning result."
            ),
        )

    def update_connection_metadata(
        self,
        node_id: str,
        *,
        name: str | None = None,
        hostname: str | None = None,
        platform: str | None = None,
        binary_available: Any = _UNSET,
        driver_healthy: Any = _UNSET,
        driver_error: Any = _UNSET,
        process_running: Any = _UNSET,
        process_pid: Any = _UNSET,
    ) -> None:
        conn = self._connections.get(node_id)
        if conn is None:
            return
        if name:
            conn.name = name
        if hostname:
            conn.hostname = hostname
        if platform:
            conn.platform = platform
        if binary_available is not _UNSET and binary_available is not None:
            conn.binary_available = bool(binary_available)
        if driver_healthy is not _UNSET:
            conn.driver_healthy = None if driver_healthy is None else bool(driver_healthy)
        if driver_error is not _UNSET:
            conn.driver_error = (
                sanitize_desktop_text(str(driver_error))[:500]
                if driver_error and str(driver_error).strip()
                else None
            )
        if process_running is not _UNSET and process_running is not None:
            conn.process_running = bool(process_running)
        if process_pid is not _UNSET or process_running is False:
            clean_pid = _coerce_int_or_none(process_pid) if process_pid is not _UNSET else None
            conn.process_pid = clean_pid if conn.process_running else None

    async def send_frame(self, conn: DesktopNodeConnection, frame: dict[str, Any]) -> None:
        async with conn.send_lock:
            await conn.websocket.send_json(frame)

    def resolve_response(self, node_id: str, frame: Mapping[str, Any]) -> bool:
        req_id = str(frame.get("request_id") or "").strip()
        if not req_id:
            return False
        entry = self._pending_requests.get(req_id)
        if entry is None:
            return False
        expected_node_id, fut = entry
        if expected_node_id != node_id:
            return False
        if not fut.done():
            fut.set_result(dict(frame))
        return True

    def _fail_pending_for_node(self, node_id: str, exc: Exception) -> None:
        to_fail = [
            (req_id, fut)
            for req_id, (nid, fut) in list(self._pending_requests.items())
            if nid == node_id
        ]
        for req_id, fut in to_fail:
            self._pending_requests.pop(req_id, None)
            if not fut.done():
                fut.set_exception(exc)

    def abort_inflight_calls(self, *, reason: str = "Desktop automation disabled.") -> None:
        self._global_generation += 1
        safe_reason = sanitize_desktop_text(reason) or "Desktop automation disabled."
        for conn in list(self._connections.values()):
            conn.generation += 1
            conn.last_active_app = ""
            conn.snapshot_apps.clear()
            self._fail_pending_for_node(conn.node_id, DesktopPolicyError(safe_reason))

    def _resolve_online_connection(self, node_id: str | None) -> DesktopNodeConnection:
        clean_id = (node_id or "").strip()
        if clean_id:
            try:
                clean_id = validate_desktop_node_id(clean_id)
            except ValueError as exc:
                raise DesktopPolicyError(str(exc)) from exc
            conn = self._connections.get(clean_id)
            if conn is None:
                raise DesktopUnavailableError(
                    f"Desktop Node '{clean_id}' is not currently online."
                )
            return conn

        online = list(self._connections.values())
        if not online:
            raise DesktopUnavailableError(
                "No paired Desktop Node is currently online. Connect a Desktop Node PC first."
            )
        if len(online) == 1:
            return online[0]

        online_list = ", ".join(sorted(c.node_id for c in online))
        raise DesktopPolicyError(
            f"Multiple Desktop Nodes are online ({online_list}). "
            "Specify 'node_id' explicitly to select the target PC."
        )

    async def _send_and_await(
        self,
        conn: DesktopNodeConnection,
        payload: dict[str, Any],
        *,
        timeout_message: str,
    ) -> dict[str, Any]:
        req_id = f"dreq_{uuid4().hex[:12]}"
        payload = {**payload, "request_id": req_id}
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending_requests[req_id] = (conn.node_id, fut)
        try:
            try:
                await self.send_frame(conn, payload)
            except Exception as exc:  # noqa: BLE001
                self.unregister_connection(conn.node_id, conn.websocket)
                raise DesktopUnavailableError(
                    f"Desktop Node '{conn.node_id}' connection failed during send."
                ) from exc
            return await asyncio.wait_for(fut, timeout=self.call_timeout_seconds)
        except asyncio.TimeoutError as exc:
            raise DesktopTimeoutError(timeout_message) from exc
        finally:
            self._pending_requests.pop(req_id, None)

    async def call_tool(
        self,
        tool_name: str,
        arguments: Mapping[str, Any] | None = None,
        *,
        node_id: str | None = None,
    ) -> dict[str, Any]:
        clean_tool = validate_curated_tool(tool_name)
        args_dict = dict(arguments) if isinstance(arguments, Mapping) else {}
        arg_node_id = args_dict.pop("node_id", None)
        effective_node_id = node_id if (node_id and node_id.strip()) else (
            str(arg_node_id).strip() if isinstance(arg_node_id, str) and arg_node_id.strip() else None
        )

        config = await self.config_store.get_config()
        if not config.enabled:
            raise DesktopPolicyError(
                "Desktop automation is disabled. Owner must explicitly enable it first."
            )

        conn = self._resolve_online_connection(effective_node_id)

        async with conn.call_lock:
            config = await self.config_store.get_config()
            if not config.enabled:
                raise DesktopPolicyError(
                    "Desktop automation is disabled. Owner must explicitly enable it first."
                )
            if self._connections.get(conn.node_id) is not conn:
                raise DesktopUnavailableError(
                    f"Desktop Node '{conn.node_id}' is no longer online."
                )

            target_app = enforce_app_policy_pre(
                clean_tool,
                args_dict,
                config.allowed_apps,
                snapshot_apps=conn.snapshot_apps,
                last_active_app=conn.last_active_app,
            )
            call_global_gen = self._global_generation
            call_node_gen = conn.generation

            response = await self._send_and_await(
                conn,
                {
                    "type": "desktop_tool_call",
                    "tool_name": clean_tool,
                    "arguments": args_dict,
                    "allowed_apps": list(config.allowed_apps),
                },
                timeout_message=(
                    f"Desktop tool '{clean_tool}' on node '{conn.node_id}' "
                    f"timed out after {self.call_timeout_seconds:.1f}s."
                ),
            )

            if (
                self._global_generation != call_global_gen
                or conn.generation != call_node_gen
                or self._connections.get(conn.node_id) is not conn
            ):
                raise DesktopPolicyError(
                    "Desktop automation was interrupted by kill-switch or disconnect during execution."
                )

            if not bool(response.get("ok", False)):
                err_code = str(response.get("error_code") or "").strip().lower()
                err_msg = (
                    sanitize_desktop_text(str(response.get("error") or "").strip())
                    or f"Desktop tool '{clean_tool}' failed on node '{conn.node_id}'."
                )
                if err_code == "policy":
                    raise DesktopPolicyError(err_msg)
                if err_code == "timeout":
                    raise DesktopTimeoutError(err_msg)
                if err_code == "unavailable":
                    raise DesktopUnavailableError(err_msg)
                raise DesktopError(err_msg)

            raw_payload = response.get("result")
            if clean_tool == "desktop_screenshot":
                raw_payload = persist_desktop_screenshot(
                    raw_payload,
                    self.desktop_screenshots_dir,
                )

            new_active, post_err = enforce_snapshot_policy_post(
                clean_tool,
                raw_payload,
                config.allowed_apps,
                target_app=target_app,
                snapshot_apps=conn.snapshot_apps,
                last_active_app=conn.last_active_app,
            )
            conn.last_active_app = new_active
            if post_err is not None:
                raise post_err

        sanitized = sanitize_desktop_output(raw_payload, max_output_chars=self.max_output_chars)
        was_truncated = (
            bool(sanitized.get("truncated"))
            if isinstance(sanitized, Mapping)
            else (isinstance(sanitized, str) and sanitized.endswith("[truncated: true]"))
        )
        return {
            "tool": clean_tool,
            "node_id": conn.node_id,
            "ok": True,
            "result": sanitized,
            "truncated": was_truncated,
        }

    async def probe_node(self, node_id: str | None = None) -> dict[str, Any]:
        """Non-mutating remote binary & OS accessibility driver health probe (works even while disabled)."""
        config = await self.config_store.get_config()
        probed_at = _utc_now_iso()
        try:
            conn = self._resolve_online_connection(node_id)
        except DesktopError as exc:
            safe_err = sanitize_desktop_text(str(exc))
            return {
                "ok": False,
                "enabled": config.enabled,
                "online": False,
                "node_id": (node_id or "").strip() or None,
                "node_name": None,
                "hostname": None,
                "platform": None,
                "binary_configured": "agent-desktop",
                "binary_resolved": None,
                "binary_available": False,
                "driver_healthy": False,
                "status": None,
                "error": safe_err,
                "last_probed_at": probed_at,
                "allowed_apps": list(config.allowed_apps),
                "process_running": False,
                "process_pid": None,
                "online_nodes": len(self._connections),
            }

        async with conn.call_lock:
            config = await self.config_store.get_config()
            if self._connections.get(conn.node_id) is not conn:
                return {
                    "ok": False,
                    "enabled": config.enabled,
                    "online": False,
                    "node_id": conn.node_id,
                    "node_name": conn.name,
                    "hostname": conn.hostname,
                    "platform": conn.platform,
                    "binary_configured": "agent-desktop",
                    "binary_resolved": None,
                    "binary_available": False,
                    "driver_healthy": False,
                    "status": None,
                    "error": f"Desktop Node '{conn.node_id}' is no longer online.",
                    "last_probed_at": probed_at,
                    "allowed_apps": list(config.allowed_apps),
                    "process_running": False,
                    "process_pid": None,
                    "online_nodes": len(self._connections),
                }
            try:
                frame = await self._send_and_await(
                    conn,
                    {"type": "probe_status"},
                    timeout_message=(
                        f"Desktop Node '{conn.node_id}' probe timed out after {self.call_timeout_seconds:.1f}s."
                    ),
                )
            except DesktopError as exc:
                safe_err = sanitize_desktop_text(str(exc))
                still_online = self._connections.get(conn.node_id) is conn
                if still_online:
                    conn.driver_healthy = False
                    conn.driver_error = safe_err
                    conn.last_probed_at = probed_at
                    await self.node_store.update_node_health(
                        conn.node_id,
                        driver_healthy=False,
                        driver_error=safe_err,
                        last_seen_at=probed_at,
                    )
                return {
                    "ok": False,
                    "enabled": config.enabled,
                    "online": still_online,
                    "node_id": conn.node_id,
                    "node_name": conn.name,
                    "hostname": conn.hostname,
                    "platform": conn.platform,
                    "binary_configured": "agent-desktop",
                    "binary_resolved": None,
                    "binary_available": conn.binary_available if still_online else False,
                    "driver_healthy": False,
                    "status": None,
                    "error": safe_err,
                    "last_probed_at": probed_at,
                    "allowed_apps": list(config.allowed_apps),
                    "process_running": conn.process_running if still_online else False,
                    "process_pid": conn.process_pid if still_online else None,
                    "online_nodes": len(self._connections),
                }

            if self._connections.get(conn.node_id) is not conn:
                return {
                    "ok": False,
                    "enabled": config.enabled,
                    "online": False,
                    "node_id": conn.node_id,
                    "node_name": conn.name,
                    "hostname": conn.hostname,
                    "platform": conn.platform,
                    "binary_configured": "agent-desktop",
                    "binary_resolved": None,
                    "binary_available": False,
                    "driver_healthy": False,
                    "status": None,
                    "error": f"Desktop Node '{conn.node_id}' went offline during probe.",
                    "last_probed_at": probed_at,
                    "allowed_apps": list(config.allowed_apps),
                    "process_running": False,
                    "process_pid": None,
                    "online_nodes": len(self._connections),
                }

            binary_available = bool(frame.get("binary_available", False))
            raw_status = frame.get("status")
            raw_driver_healthy = frame.get("driver_healthy")
            raw_error = frame.get("error")

            if not binary_available:
                driver_ok = False
                driver_err = (
                    sanitize_desktop_text(str(raw_error).strip())
                    if raw_error and str(raw_error).strip()
                    else "agent-desktop binary is unavailable on this Desktop Node."
                )
            elif raw_driver_healthy is not None:
                driver_ok = bool(raw_driver_healthy)
                driver_err = (
                    sanitize_desktop_text(str(raw_error).strip())
                    if raw_error and str(raw_error).strip()
                    else (None if driver_ok else "OS accessibility driver reported unhealthy.")
                )
            elif raw_status is not None:
                driver_ok, driver_err = evaluate_driver_health(raw_status)
                if raw_error and str(raw_error).strip():
                    driver_ok = False
                    driver_err = sanitize_desktop_text(str(raw_error).strip())
            else:
                driver_ok = bool(frame.get("ok", False))
                driver_err = (
                    sanitize_desktop_text(str(raw_error).strip())
                    if raw_error and str(raw_error).strip()
                    else (None if driver_ok else "Desktop Node probe did not report healthy status.")
                )

            sanitized_status = (
                sanitize_desktop_output(raw_status, max_output_chars=self.max_output_chars)
                if raw_status is not None
                else None
            )
            frame_host = str(frame.get("hostname") or "").strip()
            frame_plat = str(frame.get("platform") or "").strip()
            proc_running = bool(frame.get("process_running", False))
            proc_pid = _coerce_int_or_none(frame.get("process_pid")) if proc_running else None
            raw_bin_cfg = str(frame.get("binary_configured") or "").strip()
            safe_bin_cfg = sanitize_desktop_text(raw_bin_cfg)[:512] if raw_bin_cfg else "agent-desktop"
            raw_bin_res = frame.get("binary_resolved")
            safe_bin_res = (
                sanitize_desktop_text(str(raw_bin_res).strip())[:512]
                if raw_bin_res is not None and str(raw_bin_res).strip()
                else None
            )

            conn.binary_available = binary_available
            conn.driver_healthy = driver_ok
            conn.driver_error = driver_err
            conn.last_probed_at = probed_at
            conn.process_running = proc_running
            conn.process_pid = proc_pid
            if frame_host:
                conn.hostname = frame_host
            if frame_plat:
                conn.platform = frame_plat

            await self.node_store.update_node_health(
                conn.node_id,
                binary_available=binary_available,
                driver_healthy=driver_ok,
                driver_error=driver_err,
                hostname=frame_host or None,
                platform=frame_plat or None,
                last_seen_at=probed_at,
            )

            return {
                "ok": bool(binary_available and driver_ok),
                "enabled": config.enabled,
                "online": True,
                "node_id": conn.node_id,
                "node_name": conn.name,
                "hostname": conn.hostname,
                "platform": conn.platform,
                "binary_configured": safe_bin_cfg,
                "binary_resolved": safe_bin_res,
                "binary_available": binary_available,
                "driver_healthy": driver_ok,
                "status": sanitized_status,
                "error": driver_err,
                "last_probed_at": probed_at,
                "allowed_apps": list(config.allowed_apps),
                "process_running": conn.process_running,
                "process_pid": conn.process_pid,
                "online_nodes": len(self._connections),
            }

    async def _send_kill_and_close(
        self,
        conn: DesktopNodeConnection,
        *,
        reason: str,
        scope: str,
        revoked: bool = False,
        close_reason: str = "Desktop kill switch",
    ) -> None:
        conn.generation += 1
        conn.last_active_app = ""
        conn.snapshot_apps.clear()
        conn.process_running = False
        conn.process_pid = None
        self._fail_pending_for_node(
            conn.node_id,
            DesktopPolicyError(
                f"Desktop Node '{conn.node_id}' halted ({reason})."
            ),
        )
        frame: dict[str, Any] = {
            "type": "kill_switch",
            "reason": reason,
            "scope": scope,
            "node_id": conn.node_id,
        }
        if revoked:
            frame["revoked"] = True
        with suppress(Exception):
            await asyncio.wait_for(
                self.send_frame(conn, frame),
                timeout=_KILL_SOCKET_TIMEOUT_SECONDS,
            )
        with suppress(Exception):
            await asyncio.wait_for(
                conn.websocket.close(code=1008, reason=close_reason),
                timeout=_KILL_SOCKET_TIMEOUT_SECONDS,
            )

    async def kill_switch(
        self,
        actor_user_id: str,
        *,
        node_id: str | None = None,
        reason: str = "owner_kill_switch",
    ) -> dict[str, Any]:
        """Instant global or per-PC Kill Switch: cancel approvals, send remote kill frame, close WS, and sign Receipt."""
        clean_actor = validate_user_id(actor_user_id)
        clean_reason = (
            sanitize_desktop_text(str(reason or "owner_kill_switch"))[:200]
            or "owner_kill_switch"
        )
        target_node_id = (node_id or "").strip() or None

        if target_node_id is None:
            self._global_generation += 1
            updated_cfg = await self.config_store.record_kill_switch(updated_by=clean_actor)
            targets = list(self._connections.values())
            self._connections.clear()
            disconnected_ids = [conn.node_id for conn in targets]

            # Cancel pending desktop approvals BEFORE socket teardown so stalled sockets cannot delay cancellation.
            cancelled_approvals = 0
            if self.approval_store is not None:
                cancelled_approvals = await self.approval_store.cancel_pending_for_tools(
                    CURATED_DESKTOP_TOOLS,
                    reason=f"Desktop automation disabled by kill switch ({clean_reason})",
                )

            if targets:
                await asyncio.gather(
                    *(
                        self._send_kill_and_close(
                            conn,
                            reason=clean_reason,
                            scope="global",
                            close_reason="Desktop global kill switch",
                        )
                        for conn in targets
                    ),
                    return_exceptions=True,
                )

            recorded_hash: str | None = None
            if self.receipt_ledger is not None:
                rec = await self.receipt_ledger.append_receipt(
                    receipt_type="owner.admin.v1",
                    user_id=clean_actor,
                    session_id="desktop_kill_switch",
                    tool_name="desktop_kill_switch",
                    risk_tier="high",
                    outcome="executed",
                    args_obj={"scope": "global", "reason": clean_reason},
                    result_obj={
                        "enabled": False,
                        "scope": "global",
                        "disconnected_nodes": disconnected_ids,
                        "cancelled_approvals": cancelled_approvals,
                        "last_kill_switch_at": updated_cfg.last_kill_switch_at,
                    },
                    metadata={
                        "action": "desktop_kill_switch",
                        "scope": "global",
                        "disconnected_count": len(disconnected_ids),
                        "cancelled_approvals": cancelled_approvals,
                        "reason": clean_reason,
                    },
                )
                recorded_hash = receipt_hash(rec)

            return {
                "enabled": False,
                "scope": "global",
                "node_id": None,
                "disconnected_nodes": disconnected_ids,
                "was_running": bool(disconnected_ids),
                "terminated_pid": None,
                "cancelled_approvals": cancelled_approvals,
                "last_kill_switch_at": updated_cfg.last_kill_switch_at,
                "receipt_hash": recorded_hash,
                "config": updated_cfg.to_dict(),
            }

        clean_node_id = validate_desktop_node_id(target_node_id)
        conn = self._connections.pop(clean_node_id, None)
        if conn is None:
            existing_rec = await self.node_store.get_node(clean_node_id)
            if existing_rec is None:
                raise LookupError(f"Desktop Node '{clean_node_id}' not found")

        cancelled_approvals = 0
        if self.approval_store is not None:
            cancelled_approvals = await self.approval_store.cancel_pending_for_tools(
                CURATED_DESKTOP_TOOLS,
                reason=f"Desktop Node '{clean_node_id}' halted by kill switch ({clean_reason})",
            )

        disconnected_ids = []
        if conn is not None:
            disconnected_ids.append(conn.node_id)
            await self._send_kill_and_close(
                conn,
                reason=clean_reason,
                scope="node",
                close_reason="Desktop node kill switch",
            )

        cfg = await self.config_store.get_config()
        recorded_hash = None
        if self.receipt_ledger is not None:
            rec = await self.receipt_ledger.append_receipt(
                receipt_type="owner.admin.v1",
                user_id=clean_actor,
                session_id="desktop_kill_switch",
                tool_name="desktop_kill_switch",
                risk_tier="high",
                outcome="executed",
                device_id=clean_node_id,
                args_obj={"scope": "node", "node_id": clean_node_id, "reason": clean_reason},
                result_obj={
                    "enabled": cfg.enabled,
                    "scope": "node",
                    "node_id": clean_node_id,
                    "disconnected_nodes": disconnected_ids,
                    "cancelled_approvals": cancelled_approvals,
                },
                metadata={
                    "action": "desktop_kill_switch",
                    "scope": "node",
                    "node_id": clean_node_id,
                    "was_connected": bool(disconnected_ids),
                    "cancelled_approvals": cancelled_approvals,
                    "reason": clean_reason,
                },
            )
            recorded_hash = receipt_hash(rec)

        return {
            "enabled": cfg.enabled,
            "scope": "node",
            "node_id": clean_node_id,
            "disconnected_nodes": disconnected_ids,
            "was_running": bool(disconnected_ids),
            "terminated_pid": None,
            "cancelled_approvals": cancelled_approvals,
            "last_kill_switch_at": cfg.last_kill_switch_at,
            "receipt_hash": recorded_hash,
            "config": cfg.to_dict(),
        }

    async def revoke_and_disconnect(
        self,
        node_id: str,
        actor_user_id: str,
        *,
        reason: str = "owner_revoked",
    ) -> dict[str, Any]:
        """Permanently revoke a paired Desktop Node, cancel approvals, send remote kill frame, disconnect, and sign Receipt."""
        clean_actor = validate_user_id(actor_user_id)
        clean_reason = (
            sanitize_desktop_text(str(reason or "owner_revoked"))[:200]
            or "owner_revoked"
        )
        revoked_record = await self.node_store.revoke_node(node_id)

        conn = self._connections.pop(revoked_record.node_id, None)
        was_connected = conn is not None

        cancelled_approvals = 0
        if self.approval_store is not None:
            cancelled_approvals = await self.approval_store.cancel_pending_for_tools(
                CURATED_DESKTOP_TOOLS,
                reason=f"Desktop Node '{revoked_record.node_id}' revoked ({clean_reason})",
            )

        if conn is not None:
            await self._send_kill_and_close(
                conn,
                reason=clean_reason,
                scope="node",
                revoked=True,
                close_reason="Desktop Node revoked",
            )

        recorded_hash: str | None = None
        if self.receipt_ledger is not None:
            rec = await self.receipt_ledger.append_receipt(
                receipt_type="owner.admin.v1",
                user_id=clean_actor,
                session_id="owner-console",
                tool_name="revoke_desktop_node",
                risk_tier="high",
                outcome="executed",
                device_id=revoked_record.node_id,
                args_obj={"node_id": revoked_record.node_id, "reason": clean_reason},
                result_obj={
                    "revoked": True,
                    "node_id": revoked_record.node_id,
                    "was_connected": was_connected,
                    "cancelled_approvals": cancelled_approvals,
                },
                metadata={
                    "action": "revoke_desktop_node",
                    "node_id": revoked_record.node_id,
                    "was_connected": was_connected,
                    "cancelled_approvals": cancelled_approvals,
                },
            )
            recorded_hash = receipt_hash(rec)

        return {
            "revoked": True,
            "node_id": revoked_record.node_id,
            "was_connected": was_connected,
            "cancelled_approvals": cancelled_approvals,
            "receipt_hash": recorded_hash,
            "node": revoked_record.to_dict(online=False),
        }

    def serialize_node(self, record: DesktopNodeRecord) -> dict[str, Any]:
        """Serialize a DesktopNodeRecord overlaid with live in-memory WebSocket connection state."""
        conn = self._connections.get(record.node_id)
        online = bool(conn is not None and record.status == "active")
        binary_available = (
            bool(conn.binary_available or record.binary_available)
            if online and conn is not None
            else bool(record.binary_available)
        )
        driver_healthy = (
            conn.driver_healthy
            if (online and conn is not None and conn.driver_healthy is not None)
            else record.driver_healthy
        )
        raw_err = (
            conn.driver_error
            if (online and conn is not None and conn.driver_error)
            else record.driver_error
        )
        safe_err = sanitize_desktop_text(str(raw_err)) if raw_err else None
        return {
            "node_id": record.node_id,
            "owner_user_id": record.owner_user_id,
            "name": (conn.name if online and conn is not None and conn.name else record.name),
            "hostname": (
                conn.hostname
                if online and conn is not None and conn.hostname
                else record.hostname
            ),
            "platform": (
                conn.platform
                if online and conn is not None and conn.platform
                else record.platform
            ),
            "status": record.status,
            "online": online,
            "binary_available": binary_available,
            "driver_healthy": driver_healthy,
            "driver_error": safe_err,
            "last_seen_at": record.last_seen_at,
            "created_at": record.created_at,
            "revoked_at": record.revoked_at,
        }

    async def list_nodes_summary(self) -> dict[str, Any]:
        records = await self.node_store.list_nodes()
        serialized = [self.serialize_node(rec) for rec in records]
        paired_count = sum(1 for rec in records if rec.status == "active")
        online_count = sum(1 for item in serialized if item["online"])
        return {
            "nodes": serialized,
            "online_count": online_count,
            "paired_count": paired_count,
        }

    async def get_runtime_status(self) -> dict[str, Any]:
        config = await self.config_store.get_config()
        nodes = await self.node_store.list_nodes()
        serialized_nodes = [self.serialize_node(n) for n in nodes]
        online_ids = self.online_node_ids()
        active_nodes = [n for n in nodes if n.status == "active"]
        online_nodes = [n for n in active_nodes if n.node_id in online_ids]

        binary_available = any(
            (self._connections[n.node_id].binary_available or n.binary_available)
            for n in online_nodes
        )
        driver_healthy: bool | None = None
        driver_error: str | None = None
        last_probed_at: str | None = None
        process_running = False
        process_pid: int | None = None

        if online_nodes:
            healthy_vals: list[bool] = []
            for n in online_nodes:
                c = self._connections.get(n.node_id)
                dh = c.driver_healthy if (c is not None and c.driver_healthy is not None) else n.driver_healthy
                if dh is not None:
                    healthy_vals.append(dh)
                err = (c.driver_error if c is not None and c.driver_error else n.driver_error)
                if err and not driver_error:
                    driver_error = err
                if c is not None and c.last_probed_at and not last_probed_at:
                    last_probed_at = c.last_probed_at
                if c is not None and c.process_running:
                    process_running = True
                    if process_pid is None:
                        process_pid = c.process_pid
            if any(healthy_vals):
                driver_healthy = True
            elif healthy_vals:
                driver_healthy = False
            binary_error = (
                None
                if binary_available
                else "Desktop Node đang trực tuyến nhưng chưa tìm thấy binary agent-desktop."
            )
        else:
            binary_error = "Chưa có Desktop Node nào đang trực tuyến."

        return {
            "enabled": config.enabled,
            "binary_path": config.binary_path,
            "binary_configured": self.config_store.effective_binary(config),
            "binary_resolved": None,
            "binary_available": binary_available,
            "binary_error": binary_error,
            "driver_healthy": driver_healthy,
            "driver_error": driver_error,
            "last_probed_at": last_probed_at,
            "session_name": self.config_store.effective_session(config),
            "process_running": process_running or bool(online_nodes),
            "process_pid": process_pid,
            "allowed_apps": list(config.allowed_apps),
            "full_control_mode": len(config.allowed_apps) == 0,
            "curated_observation_tools": list(CURATED_OBSERVATION_TOOLS),
            "curated_action_tools": list(CURATED_ACTION_TOOLS),
            "last_kill_switch_at": config.last_kill_switch_at,
            "updated_by": config.updated_by,
            "updated_at": config.updated_at,
            "online_node_count": len(online_nodes),
            "paired_node_count": len(active_nodes),
            "online_node_ids": sorted(online_ids),
            "nodes": serialized_nodes,
        }

    async def aclose(self) -> None:
        self._global_generation += 1
        targets = list(self._connections.values())
        self._connections.clear()
        for conn in targets:
            conn.generation += 1
            self._fail_pending_for_node(
                conn.node_id,
                DesktopUnavailableError("Assistant Core shutting down."),
            )
        if targets:
            await asyncio.gather(
                *(
                    asyncio.wait_for(
                        conn.websocket.close(code=1001, reason="Assistant Core shutting down"),
                        timeout=_KILL_SOCKET_TIMEOUT_SECONDS,
                    )
                    for conn in targets
                ),
                return_exceptions=True,
            )

from __future__ import annotations

import asyncio
from collections.abc import Collection, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from fastapi import WebSocket

COMPANION_ACTION_TIMEOUT_SECONDS = 15.0
COMPANION_RECONNECT_WAIT_SECONDS = 3.0


@dataclass(slots=True)
class CompanionConnection:
    user_id: str
    device_id: str
    platform: str
    capabilities: list[str]
    websocket: WebSocket
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


# shortcut: single-process in-memory WebSocket hub, upgrade to shared pub/sub broker if running multi-worker Assistant Core
class CompanionRealtimeHub:
    """In-memory bidirectional WebSocket hub strictly isolated by (user_id, device_id)."""

    def __init__(
        self,
        action_timeout: float = COMPANION_ACTION_TIMEOUT_SECONDS,
        reconnect_wait: float = COMPANION_RECONNECT_WAIT_SECONDS,
    ) -> None:
        self.action_timeout = action_timeout
        self.reconnect_wait = max(0.0, float(reconnect_wait))
        self._connections: dict[str, CompanionConnection] = {}
        self._pending_requests: dict[str, tuple[str, str, asyncio.Future[dict[str, Any]]]] = {}
        self._reconnect_waiters: dict[str, list[asyncio.Event]] = {}

    def online_device_ids(self) -> set[str]:
        return set(self._connections.keys())

    def get_user_connections(self, user_id: str) -> list[CompanionConnection]:
        return [c for c in self._connections.values() if c.user_id == user_id]

    def get_user_connection(
        self,
        user_id: str,
        device_id: str | None = None,
    ) -> CompanionConnection | None:
        if device_id and device_id.strip():
            conn = self._connections.get(device_id.strip())
            if conn is not None and conn.user_id == user_id:
                return conn
            return None
        matches = self.get_user_connections(user_id)
        return matches[-1] if matches else None

    async def register_connection(
        self,
        *,
        user_id: str,
        device_id: str,
        platform: str,
        capabilities: Sequence[str],
        websocket: WebSocket,
    ) -> CompanionConnection:
        existing = self._connections.pop(device_id, None)
        if existing is not None and existing.websocket is not websocket:
            with suppress(Exception):
                await existing.websocket.close(code=1000, reason="Replaced by newer session")
        conn = CompanionConnection(
            user_id=user_id,
            device_id=device_id,
            platform=platform,
            capabilities=list(capabilities),
            websocket=websocket,
        )
        self._connections[device_id] = conn
        self._notify_reconnect_waiters(device_id)
        return conn

    def _notify_reconnect_waiters(self, device_id: str) -> None:
        for event in list(self._reconnect_waiters.get(device_id, ())):
            event.set()

    async def _wait_for_connection(
        self,
        user_id: str,
        device_id: str,
        wait_seconds: float,
    ) -> CompanionConnection | None:
        conn = self.get_user_connection(user_id, device_id)
        if conn is not None or wait_seconds <= 0:
            return conn
        event = asyncio.Event()
        waiters = self._reconnect_waiters.setdefault(device_id, [])
        waiters.append(event)
        try:
            conn = self.get_user_connection(user_id, device_id)
            if conn is not None:
                return conn
            await asyncio.wait_for(event.wait(), timeout=wait_seconds)
        except asyncio.TimeoutError:
            return self.get_user_connection(user_id, device_id)
        finally:
            if event in waiters:
                waiters.remove(event)
            if not waiters:
                self._reconnect_waiters.pop(device_id, None)
        return self.get_user_connection(user_id, device_id)

    def unregister_connection(self, device_id: str, websocket: WebSocket | None = None) -> None:
        current = self._connections.get(device_id)
        if current is None:
            return
        if websocket is not None and current.websocket is not websocket:
            return
        self._connections.pop(device_id, None)
        self._fail_pending_for_device(
            device_id,
            RuntimeError(f"Companion Device '{device_id}' disconnected before returning result"),
        )

    def update_online_capabilities(
        self,
        user_id: str,
        device_id: str,
        capabilities: Sequence[str],
    ) -> None:
        conn = self._connections.get(device_id)
        if conn is not None and conn.user_id == user_id:
            conn.capabilities = list(capabilities)

    async def send_frame(self, conn: CompanionConnection, frame: dict[str, Any]) -> None:
        async with conn.send_lock:
            await conn.websocket.send_json(frame)

    def resolve_action_result(
        self,
        *,
        user_id: str,
        device_id: str,
        frame: dict[str, Any],
    ) -> bool:
        req_id = str(frame.get("request_id") or "").strip()
        if not req_id:
            return False
        entry = self._pending_requests.get(req_id)
        if entry is None:
            return False
        exp_uid, exp_did, fut = entry
        if exp_uid != user_id or exp_did != device_id:
            return False
        if not fut.done():
            fut.set_result(frame)
        return True

    async def invoke_device_action(
        self,
        *,
        user_id: str,
        device_id: str,
        action: str,
        arguments: dict[str, Any],
        timeout: float | None = None,
        reconnect_wait: float | None = None,
    ) -> Any:
        wait_budget = self.reconnect_wait if reconnect_wait is None else max(0.0, float(reconnect_wait))
        conn = await self._wait_for_connection(user_id, device_id, wait_budget)
        if conn is None:
            raise RuntimeError(
                f"Companion Device '{device_id}' của người dùng '{user_id}' hiện không trực tuyến."
            )
        if action not in conn.capabilities:
            raise PermissionError(
                f"Companion Device '{device_id}' chưa bật quyền năng lực '{action}'."
            )

        req_id = f"act_{uuid4().hex[:12]}"
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending_requests[req_id] = (user_id, device_id, fut)
        try:
            await self.send_frame(
                conn,
                {
                    "type": "action.invoke",
                    "request_id": req_id,
                    "action": action,
                    "arguments": arguments,
                },
            )
            frame = await asyncio.wait_for(fut, timeout=timeout or self.action_timeout)
        except asyncio.TimeoutError as exc:
            raise RuntimeError(
                f"Quá thời gian chờ phản hồi '{action}' từ Companion Device '{device_id}'."
            ) from exc
        finally:
            self._pending_requests.pop(req_id, None)

        if not bool(frame.get("ok", False)):
            err_msg = str(frame.get("error") or f"Companion Device rejected '{action}'").strip()
            raise RuntimeError(err_msg)
        return frame.get("result")

    def _fail_pending_for_device(self, device_id: str, exc: Exception) -> None:
        to_fail = [
            (req_id, fut)
            for req_id, (_uid, did, fut) in list(self._pending_requests.items())
            if did == device_id
        ]
        for req_id, fut in to_fail:
            self._pending_requests.pop(req_id, None)
            if not fut.done():
                fut.set_exception(exc)

    async def revoke_device(self, device_id: str) -> None:
        conn = self._connections.pop(device_id, None)
        self._notify_reconnect_waiters(device_id)
        self._fail_pending_for_device(
            device_id,
            PermissionError(f"Companion Device '{device_id}' đã bị Owner thu hồi."),
        )
        if conn is not None:
            with suppress(Exception):
                await self.send_frame(conn, {"type": "device.revoked"})
            with suppress(Exception):
                await conn.websocket.close(code=1008, reason="Companion Device revoked")

    async def disconnect_user_devices(self, user_id: str, *, revoked: bool = False) -> None:
        targets = [c.device_id for c in self._connections.values() if c.user_id == user_id]
        for did in targets:
            if revoked:
                await self.revoke_device(did)
            else:
                conn = self._connections.pop(did, None)
                self._fail_pending_for_device(
                    did,
                    PermissionError(f"Tài khoản '{user_id}' không còn hoạt động."),
                )
                if conn is not None:
                    with suppress(Exception):
                        await conn.websocket.close(code=1008, reason="User inactive")

    async def push_bridge_alert(
        self,
        alert_frame: dict[str, Any],
        recipient_user_ids: Collection[str] | None = None,
    ) -> None:
        allowed_users = set(
            recipient_user_ids
            if recipient_user_ids is not None
            else (alert_frame.get("recipient_user_ids") or [])
        )
        if not allowed_users:
            return
        outbound = {
            "type": "bridge.alert.v1",
            "bridge_id": str(alert_frame.get("bridge_id") or ""),
            "device_id": str(alert_frame.get("device_id") or ""),
            "severity": str(alert_frame.get("severity") or "info"),
            "title": str(alert_frame.get("title") or ""),
            "message": str(alert_frame.get("message") or ""),
            "timestamp": str(alert_frame.get("timestamp") or ""),
        }
        if alert_frame.get("alert_id"):
            outbound["alert_id"] = str(alert_frame["alert_id"])
        targets = [c for c in list(self._connections.values()) if c.user_id in allowed_users]
        for conn in targets:
            with suppress(Exception):
                await self.send_frame(conn, outbound)

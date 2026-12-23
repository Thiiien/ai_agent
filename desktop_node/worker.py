from __future__ import annotations

import asyncio
import json
import logging
import platform
import socket
import sys
from collections.abc import Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse

import httpx
import websockets
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException

from app.desktop.guards import (
    DesktopError,
    DesktopPolicyError,
    DesktopTimeoutError,
    DesktopUnavailableError,
    sanitize_desktop_text,
    validate_curated_tool,
)
from app.desktop.mcp_client import AgentDesktopMCPClient
from app.desktop.store import (
    DesktopConfig,
    normalize_allowed_apps,
    validate_binary_path,
    validate_session_name,
)
from desktop_node.credentials import (
    DesktopNodeCredentials,
    clear_credentials,
    default_credentials_path,
    save_credentials,
)
from desktop_node.installer import _should_trust_proxy_env

logger = logging.getLogger("desktop_node.worker")

_FATAL_WS_CLOSE_CODES = frozenset({1008, 4401, 4403})
_FATAL_HTTP_STATUS_CODES = frozenset({401, 403})


class PairingError(RuntimeError):
    """Raised when pairing a Desktop Node with Assistant Core fails."""


def detect_hostname() -> str:
    raw = socket.gethostname() or "desktop-node"
    return " ".join(raw.split()).strip()[:120] or "desktop-node"


def detect_platform() -> str:
    raw = (platform.system() or sys.platform or "unknown").strip().lower()
    return raw[:64] or "unknown"


def build_ws_url(server_url: str, ws_path: str = "/api/v1/desktop-node/ws") -> str:
    """Convert an http(s):// Assistant Core URL to the corresponding ws(s):// relay URL."""
    raw = str(server_url or "").strip()
    parsed = urlparse(raw)
    scheme = parsed.scheme.lower()
    if scheme == "http":
        ws_scheme = "ws"
    elif scheme == "https":
        ws_scheme = "wss"
    else:
        raise ValueError(f"server_url must start with http:// or https:// (got '{raw}')")
    if not parsed.netloc:
        raise ValueError(f"server_url is missing host (got '{raw}')")

    base_path = parsed.path.rstrip("/")
    rel_path = "/" + ws_path.lstrip("/")
    full_path = f"{base_path}{rel_path}" if base_path else rel_path
    return urlunparse((ws_scheme, parsed.netloc, full_path, "", "", ""))


def pair_with_server(
    server_url: str,
    pair_code: str,
    *,
    name: str = "",
    hostname: str | None = None,
    platform_name: str | None = None,
    cred_path: Path | str | None = None,
    timeout_seconds: float = 15.0,
    transport: httpx.BaseTransport | None = None,
) -> DesktopNodeCredentials:
    """Exchange Owner's one-time pairing code for a per-PC credential and persist it encrypted."""
    base = str(server_url or "").strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        raise PairingError(f"server_url must start with http:// or https:// (got '{server_url}')")
    clean_code = str(pair_code or "").strip()
    if not clean_code:
        raise PairingError("pair_code must not be empty")

    resolved_host = (hostname or detect_hostname()).strip()[:120]
    resolved_platform = (platform_name or detect_platform()).strip()[:64]
    resolved_name = (str(name or "").strip() or resolved_host)[:120]

    pair_url = f"{base}/api/v1/desktop-node/pair"
    trust_env = False if transport is not None else _should_trust_proxy_env(pair_url)

    try:
        with httpx.Client(
            timeout=httpx.Timeout(timeout_seconds),
            trust_env=trust_env,
            transport=transport,
        ) as client:
            resp = client.post(
                pair_url,
                json={
                    "code": clean_code,
                    "name": resolved_name,
                    "hostname": resolved_host,
                    "platform": resolved_platform,
                },
            )
    except httpx.HTTPError as exc:
        raise PairingError(f"Failed to contact Assistant Core at {pair_url}: {exc}") from exc

    if resp.status_code != 200:
        detail = ""
        try:
            body = resp.json()
            if isinstance(body, dict) and body.get("detail"):
                detail = str(body["detail"])
        except ValueError:
            detail = resp.text.strip()[:200]
        raise PairingError(
            f"Pairing rejected by Assistant Core (HTTP {resp.status_code})"
            + (f": {detail}" if detail else ".")
        )

    try:
        data = resp.json()
    except ValueError as exc:
        raise PairingError("Assistant Core returned invalid JSON during pairing.") from exc
    if not isinstance(data, dict):
        raise PairingError("Assistant Core returned unexpected pairing response payload.")

    node_id = str(data.get("node_id") or "").strip()
    node_token = str(data.get("node_token") or "").strip()
    returned_name = str(data.get("name") or resolved_name).strip()
    if not node_id or not node_token:
        raise PairingError("Pairing response missing node_id or node_token.")

    creds = DesktopNodeCredentials(
        server_url=base,
        node_id=node_id,
        node_token=node_token,
        name=returned_name,
    )
    target_path = Path(cred_path) if cred_path is not None else default_credentials_path()
    save_credentials(target_path, creds)
    return creds


class _LocalWorkerConfigStore:
    """In-memory local config adapter for AgentDesktopMCPClient inside DesktopNodeWorker.

    Assistant Core's DesktopNodeHub owns the global enable/disable policy gate; on the PC
    side, the worker runs with enabled=True and syncs allowed_apps from each tool call frame
    so AgentDesktopMCPClient still enforces curated tools, optional allowlist (empty = full PC
    control under Owner HIGH approval), @snap binding, env secret filtering, and output
    sanitization locally as defense-in-depth.
    """

    settings = None

    def __init__(self, *, binary_path: str = "", session_name: str = "") -> None:
        self._binary_path = validate_binary_path(binary_path) if binary_path else ""
        self._session_name = validate_session_name(session_name) if session_name else ""
        self._allowed_apps: tuple[str, ...] = ()

    def set_allowed_apps(self, allowed_apps: Sequence[str]) -> None:
        self._allowed_apps = tuple(normalize_allowed_apps(allowed_apps))

    async def get_config(self) -> DesktopConfig:
        return DesktopConfig(
            enabled=True,
            allowed_apps=self._allowed_apps,
            binary_path=self._binary_path,
            session_name=self._session_name,
        )

    def effective_binary(self, config: DesktopConfig) -> str:
        return config.binary_path or "agent-desktop"

    def effective_session(self, config: DesktopConfig) -> str:
        return config.session_name


class DesktopNodeWorker:
    """Standalone outbound WebSocket worker executing curated local agent-desktop MCP commands."""

    def __init__(
        self,
        credentials: DesktopNodeCredentials,
        *,
        cred_path: Path | str | None = None,
        binary_path: str = "",
        session_name: str = "",
        hostname: str | None = None,
        platform_name: str | None = None,
        heartbeat_seconds: float = 15.0,
        call_timeout_seconds: float = 15.0,
        max_output_chars: int = 6000,
        reconnect_initial_seconds: float = 1.0,
        reconnect_max_seconds: float = 30.0,
        desktop_command_override: Sequence[str] | None = None,
    ) -> None:
        self.credentials = credentials
        self.cred_path: Path | None = Path(cred_path).expanduser() if cred_path is not None else None
        self.hostname = (hostname or detect_hostname()).strip()[:120]
        self.platform_name = (platform_name or detect_platform()).strip()[:64]
        self.heartbeat_seconds = max(0.5, float(heartbeat_seconds))
        self.reconnect_initial_seconds = max(0.05, float(reconnect_initial_seconds))
        self.reconnect_max_seconds = max(self.reconnect_initial_seconds, float(reconnect_max_seconds))

        # Programmatic command override (used in tests) requires empty binary_path so override wins.
        effective_binary_arg = "" if desktop_command_override else binary_path
        self._config_store = _LocalWorkerConfigStore(
            binary_path=effective_binary_arg,
            session_name=session_name,
        )
        self.mcp_client = AgentDesktopMCPClient(
            self._config_store,  # type: ignore[arg-type]
            call_timeout_seconds=call_timeout_seconds,
            max_output_chars=max_output_chars,
            desktop_command_override=desktop_command_override,
        )
        self._exec_lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self._active_tasks: set[asyncio.Task[Any]] = set()
        self._revoked = False
        self._stopped_by_server = False
        self.stop_reason: str = ""
        self.connect_attempts: int = 0

    @property
    def revoked(self) -> bool:
        return self._revoked

    @property
    def stopped_by_server(self) -> bool:
        return self._stopped_by_server

    def request_stop(self) -> None:
        self._stop_event.set()

    async def aclose(self) -> None:
        self.request_stop()
        await self._cancel_active_tasks()
        await self.mcp_client.aclose()

    async def _cancel_active_tasks(self) -> None:
        tasks = [t for t in list(self._active_tasks) if not t.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._active_tasks.clear()

    def _on_task_done(self, task: asyncio.Task[Any]) -> None:
        self._active_tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.exception("DesktopNodeWorker background task failed", exc_info=exc)

    def _spawn_task(self, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        self._active_tasks.add(task)
        task.add_done_callback(self._on_task_done)
        return task

    async def _send_json(
        self,
        ws: Any,
        send_lock: asyncio.Lock,
        frame: Mapping[str, Any],
    ) -> None:
        payload = json.dumps(dict(frame), ensure_ascii=False, separators=(",", ":"))
        async with send_lock:
            await ws.send(payload)

    async def _handle_tool_call(
        self,
        ws: Any,
        send_lock: asyncio.Lock,
        frame: Mapping[str, Any],
    ) -> None:
        req_id = str(frame.get("request_id") or "").strip()
        tool_name = str(frame.get("tool_name") or "").strip()
        raw_args = frame.get("arguments")
        raw_allowed = frame.get("allowed_apps")

        try:
            clean_tool = validate_curated_tool(tool_name)
            if raw_args is None:
                args_dict: dict[str, Any] = {}
            elif isinstance(raw_args, Mapping):
                args_dict = dict(raw_args)
            else:
                raise DesktopPolicyError("Tool arguments must be a JSON object.")

            if isinstance(raw_allowed, list) and all(isinstance(x, str) for x in raw_allowed):
                allowed_apps = normalize_allowed_apps(raw_allowed)
            else:
                raise DesktopPolicyError(
                    "allowed_apps must be explicitly provided as a list of application names."
                )

            async with self._exec_lock:
                self._config_store.set_allowed_apps(allowed_apps)
                response = await self.mcp_client.call_tool(clean_tool, args_dict)

            reply: dict[str, Any] = {
                "type": "tool_result",
                "request_id": req_id,
                "ok": True,
                "result": response.get("result"),
                "error": None,
            }
        except asyncio.CancelledError:
            raise
        except DesktopPolicyError as exc:
            reply = {
                "type": "tool_result",
                "request_id": req_id,
                "ok": False,
                "result": None,
                "error": sanitize_desktop_text(str(exc))[:500] or "Desktop policy violation.",
                "error_code": "policy",
            }
        except DesktopTimeoutError as exc:
            reply = {
                "type": "tool_result",
                "request_id": req_id,
                "ok": False,
                "result": None,
                "error": sanitize_desktop_text(str(exc))[:500] or "Desktop tool timed out.",
                "error_code": "timeout",
            }
        except DesktopUnavailableError as exc:
            reply = {
                "type": "tool_result",
                "request_id": req_id,
                "ok": False,
                "result": None,
                "error": sanitize_desktop_text(str(exc))[:500] or "Desktop driver unavailable.",
                "error_code": "unavailable",
            }
        except DesktopError as exc:
            reply = {
                "type": "tool_result",
                "request_id": req_id,
                "ok": False,
                "result": None,
                "error": sanitize_desktop_text(str(exc))[:500] or "Desktop tool failed.",
                "error_code": "error",
            }
        except ValueError as exc:
            reply = {
                "type": "tool_result",
                "request_id": req_id,
                "ok": False,
                "result": None,
                "error": sanitize_desktop_text(str(exc))[:500] or "Invalid desktop tool request.",
                "error_code": "policy",
            }
        except Exception:  # noqa: BLE001
            logger.exception("Unexpected error handling desktop_tool_call '%s'", tool_name)
            reply = {
                "type": "tool_result",
                "request_id": req_id,
                "ok": False,
                "result": None,
                "error": "Desktop tool execution failed.",
                "error_code": "error",
            }

        with suppress(Exception):
            await self._send_json(ws, send_lock, reply)

    async def _handle_probe_status(
        self,
        ws: Any,
        send_lock: asyncio.Lock,
        frame: Mapping[str, Any],
    ) -> None:
        req_id = str(frame.get("request_id") or "").strip()
        try:
            async with self._exec_lock:
                probe = await self.mcp_client.probe_status()
            reply: dict[str, Any] = {
                "type": "probe_result",
                "request_id": req_id,
                "ok": bool(probe["binary_available"] and probe["driver_healthy"]),
                "binary_configured": probe["binary_configured"],
                "binary_resolved": probe["binary_resolved"],
                "binary_available": bool(probe["binary_available"]),
                "driver_healthy": bool(probe["driver_healthy"]),
                "driver_error": probe["error"],
                "error": probe["error"],
                "status": probe["status"],
                "detail": probe["status"],
                "hostname": self.hostname,
                "platform": self.platform_name,
                "process_running": bool(probe["process_running"]),
                "process_pid": probe["process_pid"],
            }
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("Unexpected error during probe_status")
            reply = {
                "type": "probe_result",
                "request_id": req_id,
                "ok": False,
                "binary_available": False,
                "driver_healthy": False,
                "driver_error": "Local desktop health probe failed.",
                "error": "Local desktop health probe failed.",
                "status": None,
                "detail": None,
                "hostname": self.hostname,
                "platform": self.platform_name,
                "process_running": False,
                "process_pid": None,
            }

        with suppress(Exception):
            await self._send_json(ws, send_lock, reply)

    async def _handle_kill_switch(
        self,
        ws: Any,
        send_lock: asyncio.Lock,
        frame: Mapping[str, Any],
    ) -> None:
        reason = sanitize_desktop_text(str(frame.get("reason") or "kill_switch"))[:200] or "kill_switch"
        revoked = bool(frame.get("revoked") is True)
        logger.warning("Received remote kill_switch (revoked=%s, reason=%s)", revoked, reason)

        # Terminate local MCP subprocess tree immediately without waiting on any in-flight tool lock.
        was_running, terminated_pid = await self.mcp_client.force_stop(clear_probe=True)
        await self._cancel_active_tasks()

        with suppress(Exception):
            await self._send_json(
                ws,
                send_lock,
                {
                    "type": "kill_ack",
                    "reason": reason,
                    "was_running": was_running,
                    "terminated_pid": terminated_pid,
                },
            )

        if revoked:
            self._revoked = True
            if self.cred_path is not None:
                clear_credentials(self.cred_path)
        self._stopped_by_server = True
        self.stop_reason = f"revoked:{reason}" if revoked else f"kill_switch:{reason}"
        self._stop_event.set()

    async def _heartbeat_loop(self, ws: Any, send_lock: asyncio.Lock) -> None:
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.heartbeat_seconds)
                return
            except asyncio.TimeoutError:
                pass
            runtime = await self.mcp_client.get_runtime_status()
            frame = {
                "type": "heartbeat",
                "binary_available": bool(runtime["binary_available"]),
                "driver_healthy": runtime["driver_healthy"],
                "driver_error": runtime["driver_error"],
                "process_running": bool(runtime["process_running"]),
                "process_pid": runtime["process_pid"],
            }
            await self._send_json(ws, send_lock, frame)

    async def _send_initial_hello(self, ws: Any, send_lock: asyncio.Lock) -> None:
        async with self._exec_lock:
            # Close the local MCP subprocess right after initial probe so an idle PC stays idle until enabled.
            probe = await self.mcp_client.probe_status(keep_alive=False)
        if self._stop_event.is_set():
            return
        hello_frame = {
            "type": "hello",
            "name": self.credentials.name or self.hostname,
            "hostname": self.hostname,
            "platform": self.platform_name,
            "binary_available": bool(probe["binary_available"]),
            "driver_healthy": bool(probe["driver_healthy"]),
            "driver_error": probe["error"],
            "process_running": bool(probe["process_running"]),
            "process_pid": probe["process_pid"],
        }
        with suppress(ConnectionClosed):
            await self._send_json(ws, send_lock, hello_frame)

    async def _run_session(self, ws: Any) -> None:
        send_lock = asyncio.Lock()
        # Run initial probe + hello in a tracked task so recv() handles kill_switch immediately.
        self._spawn_task(self._send_initial_hello(ws, send_lock))

        hb_task = asyncio.create_task(self._heartbeat_loop(ws, send_lock))
        stop_wait = asyncio.create_task(self._stop_event.wait())
        try:
            while not self._stop_event.is_set():
                recv_task = asyncio.create_task(ws.recv())
                done, _ = await asyncio.wait(
                    {recv_task, stop_wait},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if stop_wait in done:
                    recv_task.cancel()
                    with suppress(asyncio.CancelledError, Exception):
                        await recv_task
                    break

                raw_msg = recv_task.result()
                if isinstance(raw_msg, bytes):
                    raw_msg = raw_msg.decode("utf-8", errors="replace")
                try:
                    frame = json.loads(raw_msg)
                except json.JSONDecodeError:
                    continue
                if not isinstance(frame, dict):
                    continue

                msg_type = str(frame.get("type") or "").strip()
                if msg_type == "desktop_tool_call":
                    self._spawn_task(self._handle_tool_call(ws, send_lock, frame))
                elif msg_type == "probe_status":
                    self._spawn_task(self._handle_probe_status(ws, send_lock, frame))
                elif msg_type == "kill_switch":
                    await self._handle_kill_switch(ws, send_lock, frame)
                    break
                elif msg_type in ("hello_ack", "heartbeat_ack", "pong"):
                    logger.debug("Received %s from Assistant Core", msg_type)
        finally:
            hb_task.cancel()
            stop_wait.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await hb_task
            with suppress(asyncio.CancelledError, Exception):
                await stop_wait
            await self._cancel_active_tasks()

    async def run(self) -> None:
        ws_url = build_ws_url(self.credentials.server_url)
        headers = {"Authorization": f"Bearer {self.credentials.node_token}"}
        proxy_arg: Any = True if _should_trust_proxy_env(self.credentials.server_url) else None
        backoff = self.reconnect_initial_seconds

        try:
            while not self._stop_event.is_set():
                self.connect_attempts += 1
                try:
                    async with websockets.connect(
                        ws_url,
                        additional_headers=headers,
                        proxy=proxy_arg,
                        open_timeout=10,
                        ping_interval=20,
                        ping_timeout=20,
                        max_size=8_388_608,
                    ) as ws:
                        backoff = self.reconnect_initial_seconds
                        logger.info(
                            "Connected Desktop Node '%s' to %s",
                            self.credentials.node_id,
                            ws_url,
                        )
                        await self._run_session(ws)
                except InvalidStatus as exc:
                    status_code = exc.response.status_code
                    if status_code in _FATAL_HTTP_STATUS_CODES:
                        logger.error(
                            "Assistant Core rejected Desktop Node auth (HTTP %d); stopping.",
                            status_code,
                        )
                        self._stopped_by_server = True
                        self.stop_reason = f"auth_rejected_http_{status_code}"
                        self._stop_event.set()
                        break
                    logger.warning(
                        "WebSocket handshake failed (HTTP %d); reconnecting in %.1fs",
                        status_code,
                        backoff,
                    )
                except ConnectionClosed as exc:
                    close_code = exc.rcvd.code if exc.rcvd is not None else None
                    close_reason = (exc.rcvd.reason or "").lower() if exc.rcvd is not None else ""
                    if close_code in _FATAL_WS_CLOSE_CODES:
                        logger.warning(
                            "Assistant Core closed Desktop Node with code %s; stopping without reconnect.",
                            close_code,
                        )
                        if "revoked" in close_reason:
                            self._revoked = True
                            if self.cred_path is not None:
                                clear_credentials(self.cred_path)
                        self._stopped_by_server = True
                        self.stop_reason = f"ws_close_{close_code}"
                        self._stop_event.set()
                        break
                    if not self._stop_event.is_set():
                        logger.warning(
                            "Desktop Node WebSocket closed (code=%s); reconnecting in %.1fs",
                            close_code,
                            backoff,
                        )
                except (OSError, WebSocketException, asyncio.TimeoutError) as exc:
                    if not self._stop_event.is_set():
                        logger.warning(
                            "Desktop Node connection error (%s); reconnecting in %.1fs",
                            exc,
                            backoff,
                        )

                if self._stop_event.is_set():
                    break
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                    break
                except asyncio.TimeoutError:
                    backoff = min(backoff * 2.0, self.reconnect_max_seconds)
        finally:
            await self.mcp_client.aclose()

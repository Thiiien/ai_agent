from __future__ import annotations

import asyncio
import json
import os
import re
from collections import deque
from collections.abc import Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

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
    extract_element_ref,
    extract_target_app,
    find_editable_text_ref,
    parse_json_container,
    sanitize_desktop_output,
    sanitize_desktop_text,
    sanitize_outbound_desktop_text,
    validate_curated_tool,
)
from app.desktop.store import (
    DesktopConfig,
    DesktopConfigStore,
    _check_cmd_shim_safe,
    _utc_now_iso,
    discover_binary,
    validate_binary_path,
)
from app.security.receipts import ReceiptLedger, receipt_hash

if TYPE_CHECKING:
    from app.security.risk_gate import ApprovalStore

MCP_PROTOCOL_VERSION = "2024-11-05"
MCP_CLIENT_INFO = {"name": "aegis-assistant-core", "version": "1.0"}
_STDIO_STREAM_LIMIT_BYTES = 16 * 1024 * 1024
_MAX_SCREENSHOT_B64_CHARS = 7_000_000
_B64_CHARS_RE = re.compile(r"^[A-Za-z0-9+/=\r\n]+$")
_STDERR_TAIL_LINES = 40
_STDERR_LINE_MAX_CHARS = 240
_CMD_SHIM_SUFFIXES = frozenset({".cmd", ".bat"})
_DEFAULT_LAUNCH_TEXT_RETRY_DELAYS: tuple[float, ...] = (0.35, 0.6, 0.9, 1.2)
_STALE_REF_ERROR_MARKERS: tuple[str, ...] = (
    "stale_ref",
    "ref_not_found",
    "element_not_found",
    "invalid_ref",
    "unknown ref",
    "ref not found",
    "element not found",
    "missing field `ref_id`",
    "missing field 'ref_id'",
    "missing required property 'ref_id'",
    "missing required",
)
_SENSITIVE_ENV_RE = re.compile(
    r"(?:_(?:KEY|TOKEN|SECRET|PASSWORD|PASS|CREDENTIAL)|^DATABASE_URL$|^AEGIS.*TOKEN|^GOOGLE_OAUTH_|^(?:APIKEY|TOKEN|SECRET|PASSWORD)$)",
    re.IGNORECASE,
)


def _build_child_env(effective_session: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not _SENSITIVE_ENV_RE.search(k)}
    if effective_session:
        env["AGENT_DESKTOP_SESSION"] = effective_session
    return env


def _build_exec_argv(resolved_binary: str, mcp_args: Sequence[str]) -> list[str]:
    if os.name == "nt" and Path(resolved_binary).suffix.lower() in _CMD_SHIM_SUFFIXES:
        shim_err = _check_cmd_shim_safe(resolved_binary, mcp_args)
        if shim_err:
            raise DesktopPolicyError(shim_err)
        comspec = os.environ.get("COMSPEC", "cmd.exe").strip() or "cmd.exe"
        return [comspec, "/d", "/c", resolved_binary, *mcp_args]
    return [resolved_binary, *mcp_args]


_evaluate_driver_health = evaluate_driver_health


async def _terminate_subprocess(
    proc: asyncio.subprocess.Process | None,
    *,
    wait_seconds: float = 2.0,
) -> tuple[bool, int | None]:
    if proc is None:
        return False, None
    pid = proc.pid
    if proc.returncode is not None:
        return False, pid

    if proc.stdin is not None:
        with suppress(Exception):
            proc.stdin.close()

    if os.name == "nt" and pid is not None:
        # Terminate the full process tree on Windows (.cmd shims, launcher stubs, child drivers).
        with suppress(Exception):
            killer = await asyncio.create_subprocess_exec(
                "taskkill",
                "/F",
                "/T",
                "/PID",
                str(pid),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                await asyncio.wait_for(killer.wait(), timeout=wait_seconds)
            except asyncio.TimeoutError:
                with suppress(ProcessLookupError, OSError):
                    killer.kill()
                with suppress(asyncio.TimeoutError, Exception):
                    await asyncio.wait_for(killer.wait(), timeout=1.0)
        with suppress(asyncio.TimeoutError):
            await asyncio.wait_for(proc.wait(), timeout=wait_seconds)
    else:
        with suppress(ProcessLookupError, OSError):
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=wait_seconds)
        except asyncio.TimeoutError:
            with suppress(ProcessLookupError, OSError):
                proc.kill()
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(proc.wait(), timeout=wait_seconds)

    if proc.returncode is None:
        with suppress(ProcessLookupError, OSError):
            proc.kill()
        with suppress(asyncio.TimeoutError):
            await asyncio.wait_for(proc.wait(), timeout=wait_seconds)
    return True, pid


_KEY_ALIASES: dict[str, str] = {
    "enter": "return",
    "esc": "escape",
    "del": "delete",
    "cmd": "cmd",
    "control": "ctrl",
}


def normalize_mcp_arguments(tool_name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Translate Aegis desktop tool arguments to strict agent-desktop v1.4+ MCP schemas."""
    args = dict(arguments)
    ref_val = extract_element_ref(args)

    if tool_name == "desktop_status":
        return {}
    if tool_name in {"desktop_list_apps", "desktop_list_windows"}:
        out: dict[str, Any] = {}
        app_name = str(args.get("app") or "").strip()
        if app_name:
            out["app"] = app_name
        if "timeout_ms" in args and args["timeout_ms"] is not None:
            out["timeout_ms"] = int(args["timeout_ms"])
        return out
    if tool_name == "desktop_screenshot":
        out = {}
        win_id = str(args.get("window_id") or "").strip()
        app_name = str(args.get("app") or "").strip()
        # Never forward output_path so the PC worker never writes arbitrary host paths.
        if win_id:
            out["window_id"] = win_id
        elif app_name:
            out["app"] = app_name
        elif "screen" in args and args["screen"] is not None:
            out["screen"] = int(args["screen"])
        else:
            out["screen"] = 0
        return out
    if tool_name == "desktop_snapshot":
        allowed = {
            "app",
            "window_id",
            "max_depth",
            "interactive_only",
            "compact",
            "skeleton",
            "root",
            "surface",
            "include_bounds",
            "force_electron_a11y",
            "timeout_ms",
        }
        out = {k: v for k, v in args.items() if k in allowed and v is not None and v != ""}
        # agent-desktop v1.4 rejects combining --window-id with --app; allowlist already checked app.
        if out.get("window_id"):
            out.pop("app", None)
        out.setdefault("interactive_only", True)
        return out
    if tool_name == "desktop_launch":
        allowed = {"app", "activate", "args", "cwd", "env", "no_attach", "timeout", "cdp"}
        out = {k: v for k, v in args.items() if k in allowed and v is not None and v != ""}
        out.setdefault("activate", True)
        out.setdefault("timeout", 8000)
        return out
    if tool_name == "desktop_focus_window":
        allowed = {"app", "title", "window_id"}
        return {k: v for k, v in args.items() if k in allowed and v is not None and v != ""}
    if tool_name == "desktop_click":
        out = {"ref_id": ref_val} if ref_val else {}
        if "timeout_ms" in args and args["timeout_ms"] is not None:
            out["timeout_ms"] = int(args["timeout_ms"])
        return out
    if tool_name == "desktop_type":
        out = {}
        if ref_val:
            out["ref_id"] = ref_val
        if "text" in args and args["text"] is not None:
            out["text"] = sanitize_outbound_desktop_text(str(args["text"]))
        if "interval_ms" in args and args["interval_ms"] is not None:
            out["interval_ms"] = int(args["interval_ms"])
        if "timeout_ms" in args and args["timeout_ms"] is not None:
            out["timeout_ms"] = int(args["timeout_ms"])
        return out
    if tool_name == "desktop_set_value":
        out = {}
        if ref_val:
            out["ref_id"] = ref_val
        if "value" in args and args["value"] is not None:
            out["value"] = sanitize_outbound_desktop_text(str(args["value"]))
        if "timeout_ms" in args and args["timeout_ms"] is not None:
            out["timeout_ms"] = int(args["timeout_ms"])
        return out
    if tool_name == "desktop_scroll":
        out = {}
        if ref_val:
            out["ref_id"] = ref_val
        if args.get("direction"):
            out["direction"] = str(args["direction"]).strip().lower()
        if "amount" in args and args["amount"] is not None:
            out["amount"] = int(args["amount"])
        if "timeout_ms" in args and args["timeout_ms"] is not None:
            out["timeout_ms"] = int(args["timeout_ms"])
        return out
    if tool_name == "desktop_press":
        out = {}
        combo = str(args.get("combo") or "").strip()
        if not combo:
            raw_key = str(args.get("key") or "").strip()
            norm_key = _KEY_ALIASES.get(raw_key.lower(), raw_key.lower()) if raw_key else ""
            raw_mods = args.get("modifiers")
            mods: list[str] = []
            if isinstance(raw_mods, Sequence) and not isinstance(raw_mods, (str, bytes)):
                for m in raw_mods:
                    cm = str(m or "").strip().lower()
                    if cm:
                        mods.append(_KEY_ALIASES.get(cm, cm))
            combo = "+".join([*mods, norm_key]) if norm_key else "+".join(mods)
        if combo:
            out["combo"] = combo
        app_name = str(args.get("app") or "").strip()
        if app_name:
            out["app"] = app_name
        win_id = str(args.get("window_id") or "").strip()
        if win_id:
            out["window_id"] = win_id
        if args.get("force") is True:
            out["force"] = True
        return out
    return args


def _pick_ambiguous_window_id(mcp_result: Any) -> str:
    """Extract focused or first visible window_id from an agent-desktop AMBIGUOUS_TARGET payload."""
    if not isinstance(mcp_result, Mapping):
        return ""
    container = mcp_result.get("structuredContent")
    if not isinstance(container, Mapping):
        for part in mcp_result.get("content") or ():
            if isinstance(part, Mapping) and isinstance(part.get("text"), str):
                parsed = parse_json_container(part["text"])
                if isinstance(parsed, Mapping):
                    container = parsed
                    break
    if not isinstance(container, Mapping):
        return ""
    err = container.get("error")
    details = err.get("details") if isinstance(err, Mapping) else None
    candidates = details.get("candidates") if isinstance(details, Mapping) else None
    if not isinstance(candidates, list) or not candidates:
        return ""
    for cand in candidates:
        if isinstance(cand, Mapping) and cand.get("is_focused") and cand.get("id"):
            return str(cand["id"]).strip()
    for cand in candidates:
        if isinstance(cand, Mapping) and cand.get("visible", True) and cand.get("id"):
            return str(cand["id"]).strip()
    first = candidates[0]
    return str(first.get("id") or "").strip() if isinstance(first, Mapping) else ""


def _has_non_ascii(text: str) -> bool:
    return any(ord(ch) > 127 for ch in text)


def _is_stale_or_missing_ref_error(exc: Exception) -> bool:
    if isinstance(exc, (DesktopPolicyError, DesktopTimeoutError, DesktopUnavailableError)):
        return False
    msg = str(exc).casefold()
    return any(marker in msg for marker in _STALE_REF_ERROR_MARKERS)


class AgentDesktopMCPClient:
    """Stdlib JSON-RPC 2.0 stdio MCP client for optional, Owner-gated agent-desktop automation."""

    def __init__(
        self,
        store: DesktopConfigStore,
        *,
        settings: Settings | None = None,
        receipt_ledger: ReceiptLedger | None = None,
        approval_store: ApprovalStore | None = None,
        call_timeout_seconds: float | None = None,
        max_output_chars: int | None = None,
        mcp_args: Sequence[str] = ("--headed", "mcp"),
        desktop_command_override: Sequence[str] | None = None,
        launch_text_retry_delays: Sequence[float] = _DEFAULT_LAUNCH_TEXT_RETRY_DELAYS,
    ) -> None:
        self.store = store
        self.settings = settings or store.settings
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
        self._mcp_args: tuple[str, ...] = tuple(str(a) for a in mcp_args)
        override_parts = (
            tuple(str(p) for p in desktop_command_override if str(p).strip())
            if desktop_command_override
            else ()
        )
        # Programmatic/test injection only; never exposed via HTTP API.
        self._command_override: tuple[str, ...] | None = override_parts or None
        delays = tuple(max(0.0, float(d)) for d in launch_text_retry_delays)
        self._launch_text_retry_delays: tuple[float, ...] = delays or _DEFAULT_LAUNCH_TEXT_RETRY_DELAYS
        self._lock = asyncio.Lock()
        self._abort_event = asyncio.Event()
        self._proc: asyncio.subprocess.Process | None = None
        self._running_signature: tuple[str, tuple[str, ...], str] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._stderr_tail: deque[str] = deque(maxlen=_STDERR_TAIL_LINES)
        self._request_id = 0
        self._generation = 0
        self._last_active_app: str = ""
        self._snapshot_apps: dict[str, str] = {}
        self._driver_healthy: bool | None = None
        self._driver_error: str | None = None
        self._last_probed_at: str | None = None

    def clear_probe_cache(self) -> None:
        self._driver_healthy = None
        self._driver_error = None
        self._last_probed_at = None

    def _resolve_command(self, config: DesktopConfig) -> tuple[str, tuple[str, ...]]:
        if config.binary_path:
            return validate_binary_path(config.binary_path), self._mcp_args
        if self._command_override:
            return self._command_override[0], self._command_override[1:]
        return self.store.effective_binary(config), self._mcp_args

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    @property
    def process_pid(self) -> int | None:
        return self._proc.pid if self.is_running and self._proc is not None else None

    async def is_enabled(self) -> bool:
        return (await self.store.get_config()).enabled

    def _next_id(self) -> int:
        self._request_id += 1
        return self._request_id

    def _format_stderr_tail(self) -> str:
        if not self._stderr_tail:
            return ""
        joined = " | ".join(self._stderr_tail)
        return sanitize_desktop_text(joined)[:500]

    async def _drain_stderr(self, stream: asyncio.StreamReader, tail: deque[str]) -> None:
        buf = ""
        max_buf = _STDERR_LINE_MAX_CHARS * 4
        try:
            while True:
                chunk = await stream.read(4096)
                if not chunk:
                    break
                buf += chunk.decode("utf-8", errors="replace")
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    text = line.strip()
                    if text:
                        tail.append(sanitize_desktop_text(text)[:_STDERR_LINE_MAX_CHARS])
                if len(buf) > max_buf:
                    text = buf[:_STDERR_LINE_MAX_CHARS].strip()
                    if text:
                        tail.append(sanitize_desktop_text(text)[:_STDERR_LINE_MAX_CHARS])
                    buf = ""
            final_text = buf.strip()
            if final_text:
                tail.append(sanitize_desktop_text(final_text)[:_STDERR_LINE_MAX_CHARS])
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            return

    async def _reset_process_unlocked(self, target_proc: asyncio.subprocess.Process | None = None) -> None:
        proc = target_proc if target_proc is not None else self._proc
        stderr_task = self._stderr_task if proc is self._proc else None

        if proc is self._proc:
            self._proc = None
            self._running_signature = None
            self._stderr_task = None

        await _terminate_subprocess(proc)
        if stderr_task is not None and not stderr_task.done():
            stderr_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await stderr_task

    async def _send_json_line(
        self,
        proc: asyncio.subprocess.Process,
        payload: Mapping[str, Any],
    ) -> None:
        if proc.stdin is None or proc.returncode is not None:
            raise DesktopUnavailableError("agent-desktop MCP subprocess stdin is closed.")
        encoded = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode(
            "utf-8"
        )
        try:
            proc.stdin.write(encoded)
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError, OSError) as exc:
            raise DesktopUnavailableError(
                f"Failed to write to agent-desktop MCP subprocess: {type(exc).__name__}"
            ) from exc

    async def _read_response_for_id(
        self,
        proc: asyncio.subprocess.Process,
        expected_id: int,
    ) -> dict[str, Any]:
        if proc.stdout is None:
            raise DesktopUnavailableError("agent-desktop MCP subprocess stdout is unavailable.")
        while True:
            try:
                raw_line = await proc.stdout.readline()
            except ValueError as exc:
                raise DesktopUnavailableError(
                    "agent-desktop MCP response exceeded stdio buffer limit."
                ) from exc
            if not raw_line:
                tail = self._format_stderr_tail()
                detail = f" ({tail})" if tail else ""
                raise DesktopUnavailableError(
                    f"agent-desktop MCP subprocess exited unexpectedly{detail}."
                )
            text = raw_line.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            try:
                msg = json.loads(text)
            except json.JSONDecodeError:
                # Ignore stray non-JSON stdout banner lines rather than failing prematurely.
                continue
            if not isinstance(msg, dict):
                continue
            if "id" not in msg:
                # Server-initiated JSON-RPC notification; continue awaiting matching response.
                continue
            if type(msg.get("id")) is int and msg.get("id") == expected_id:
                return msg

    def _assert_not_aborted(self, call_gen: int) -> None:
        if self._generation != call_gen:
            raise DesktopPolicyError(
                "Desktop automation was disabled by kill-switch during execution."
            )

    def _remaining_timeout(self, deadline: float | None, tool_name: str) -> float:
        if deadline is None:
            return self.call_timeout_seconds
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise DesktopTimeoutError(
                f"Desktop tool '{tool_name}' timed out after {self.call_timeout_seconds:.1f}s."
            )
        return remaining

    async def _ensure_started_unlocked(self, config: DesktopConfig) -> asyncio.subprocess.Process:
        try:
            effective_binary, effective_args = self._resolve_command(config)
        except ValueError as exc:
            raise DesktopPolicyError(str(exc)) from exc
        effective_session = self.store.effective_session(config)
        resolved_path, available, err_msg = discover_binary(effective_binary)
        if not available or not resolved_path:
            raise DesktopUnavailableError(
                err_msg or f"agent-desktop binary '{effective_binary}' is unavailable."
            )

        signature = (resolved_path, effective_args, effective_session)
        if self.is_running and self._proc is not None and self._running_signature == signature:
            return self._proc

        if self._proc is not None:
            await self._reset_process_unlocked()

        start_gen = self._generation
        argv = _build_exec_argv(resolved_binary=resolved_path, mcp_args=effective_args)
        env = _build_child_env(effective_session)

        self._stderr_tail = deque(maxlen=_STDERR_TAIL_LINES)
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=_STDIO_STREAM_LIMIT_BYTES,
                env=env,
            )
        except OSError as exc:
            raise DesktopUnavailableError(
                f"Failed to start agent-desktop MCP subprocess: {exc}"
            ) from exc

        if self._generation != start_gen:
            await _terminate_subprocess(proc)
            raise DesktopPolicyError("Desktop automation was disabled by kill-switch during startup.")

        stderr_task: asyncio.Task[None] | None = None
        if proc.stderr is not None:
            stderr_task = asyncio.create_task(self._drain_stderr(proc.stderr, self._stderr_tail))

        self._proc = proc
        self._running_signature = signature
        self._stderr_task = stderr_task

        try:
            init_id = self._next_id()
            await asyncio.wait_for(
                self._handshake_unlocked(proc, init_id),
                timeout=self.call_timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            await self._reset_process_unlocked(proc)
            raise DesktopTimeoutError(
                f"agent-desktop MCP initialize handshake timed out after {self.call_timeout_seconds:.1f}s."
            ) from exc
        except Exception:
            await self._reset_process_unlocked(proc)
            raise

        if self._generation != start_gen:
            await self._reset_process_unlocked(proc)
            raise DesktopPolicyError("Desktop automation was disabled by kill-switch during startup.")

        return proc

    async def _handshake_unlocked(
        self,
        proc: asyncio.subprocess.Process,
        init_id: int,
    ) -> None:
        await self._send_json_line(
            proc,
            {
                "jsonrpc": "2.0",
                "id": init_id,
                "method": "initialize",
                "params": {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": dict(MCP_CLIENT_INFO),
                },
            },
        )
        response = await self._read_response_for_id(proc, init_id)
        if "error" in response:
            err_obj = response.get("error")
            msg = (
                sanitize_desktop_text(str(err_obj.get("message") or err_obj))
                if isinstance(err_obj, Mapping)
                else sanitize_desktop_text(str(err_obj))
            )
            raise DesktopUnavailableError(f"agent-desktop MCP initialize failed: {msg}")
        await self._send_json_line(
            proc,
            {
                "jsonrpc": "2.0",
                "method": "notifications/initialized",
                "params": {},
            },
        )

    def _enforce_app_policy_pre(
        self,
        tool_name: str,
        arguments: Mapping[str, Any],
        allowed_apps: Sequence[str],
    ) -> str:
        return enforce_app_policy_pre(
            tool_name,
            arguments,
            allowed_apps,
            snapshot_apps=self._snapshot_apps,
            last_active_app=self._last_active_app,
        )

    def _extract_mcp_result(self, raw_result: Any) -> Any:
        if not isinstance(raw_result, Mapping):
            return raw_result
        if raw_result.get("isError"):
            content = raw_result.get("content")
            parts: list[str] = []
            if isinstance(content, list):
                for item in content:
                    if isinstance(item, Mapping) and item.get("text"):
                        parts.append(str(item["text"]))
            err_text = sanitize_desktop_text(" ".join(parts).strip()) or "Desktop tool returned an error."
            raise DesktopError(err_text)

        content = raw_result.get("content")
        if isinstance(content, list):
            image_blocks = [
                item
                for item in content
                if isinstance(item, Mapping)
                and item.get("type") == "image"
                and isinstance(item.get("data"), str)
                and item["data"].strip()
            ]
            if image_blocks:
                first_img = image_blocks[0]
                meta: Any = raw_result.get("structuredContent")
                if meta is None:
                    text_blocks = [
                        str(item.get("text") or "")
                        for item in content
                        if isinstance(item, Mapping) and item.get("type") == "text"
                    ]
                    if text_blocks:
                        parsed = parse_json_container(text_blocks[0])
                        meta = parsed if parsed is not None else "\n".join(text_blocks)
                return {
                    "image_base64": str(first_img["data"]).strip(),
                    "mime_type": str(first_img.get("mimeType") or "image/png").strip() or "image/png",
                    "metadata": meta,
                }

        if "structuredContent" in raw_result and raw_result["structuredContent"] is not None:
            return raw_result["structuredContent"]

        if isinstance(content, list):
            text_blocks = [
                str(item.get("text") or "")
                for item in content
                if isinstance(item, Mapping) and item.get("type") == "text"
            ]
            if len(text_blocks) == 1 and len(content) == 1:
                parsed = parse_json_container(text_blocks[0])
                return parsed if parsed is not None else text_blocks[0]
            if text_blocks and len(text_blocks) == len(content):
                return "\n".join(text_blocks)
        return dict(raw_result)

    async def _invoke_tool_unlocked(
        self,
        config: DesktopConfig,
        tool_name: str,
        arguments: Mapping[str, Any],
        *,
        deadline: float | None = None,
    ) -> Any:
        proc = await self._ensure_started_unlocked(config)
        req_id = self._next_id()

        use_strict_schema = (
            self._command_override is None
            and bool(self._mcp_args)
            and self._mcp_args[-1] == "mcp"
        )
        wire_args = normalize_mcp_arguments(tool_name, arguments) if use_strict_schema else dict(arguments)

        async def _send_and_read() -> dict[str, Any]:
            await self._send_json_line(
                proc,
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "method": "tools/call",
                    "params": {
                        "name": tool_name,
                        "arguments": wire_args,
                    },
                },
            )
            return await self._read_response_for_id(proc, req_id)

        step_timeout = self._remaining_timeout(deadline, tool_name)
        try:
            response = await asyncio.wait_for(_send_and_read(), timeout=step_timeout)
        except asyncio.TimeoutError as exc:
            await self._reset_process_unlocked(proc)
            raise DesktopTimeoutError(
                f"Desktop tool '{tool_name}' timed out after {self.call_timeout_seconds:.1f}s."
            ) from exc
        except DesktopUnavailableError:
            await self._reset_process_unlocked(proc)
            raise

        if "error" in response:
            err_obj = response.get("error")
            if isinstance(err_obj, Mapping):
                msg = sanitize_desktop_text(str(err_obj.get("message") or "Unknown MCP error"))
            else:
                msg = sanitize_desktop_text(str(err_obj))
            raise DesktopError(f"Desktop tool '{tool_name}' failed: {msg}")

        try:
            return self._extract_mcp_result(response.get("result"))
        except DesktopError as exc:
            # When an allowlisted app (e.g. Notepad) has multiple open windows, agent-desktop
            # returns AMBIGUOUS_TARGET with candidate window IDs. Retry once on the focused/first window.
            if (
                use_strict_schema
                and tool_name == "desktop_snapshot"
                and not wire_args.get("window_id")
                and "AMBIGUOUS_TARGET" in str(exc)
            ):
                candidate_id = _pick_ambiguous_window_id(response.get("result"))
                if candidate_id:
                    retry_args = dict(wire_args)
                    retry_args.pop("app", None)
                    retry_args["window_id"] = candidate_id
                    retry_id = self._next_id()

                    async def _retry_send_and_read() -> dict[str, Any]:
                        await self._send_json_line(
                            proc,
                            {
                                "jsonrpc": "2.0",
                                "id": retry_id,
                                "method": "tools/call",
                                "params": {"name": tool_name, "arguments": retry_args},
                            },
                        )
                        return await self._read_response_for_id(proc, retry_id)

                    retry_timeout = self._remaining_timeout(deadline, tool_name)
                    try:
                        retry_resp = await asyncio.wait_for(
                            _retry_send_and_read(),
                            timeout=retry_timeout,
                        )
                    except asyncio.TimeoutError as retry_exc:
                        await self._reset_process_unlocked(proc)
                        raise DesktopTimeoutError(
                            f"Desktop tool '{tool_name}' timed out after {self.call_timeout_seconds:.1f}s."
                        ) from retry_exc
                    except DesktopUnavailableError:
                        await self._reset_process_unlocked(proc)
                        raise
                    if "error" not in retry_resp:
                        return self._extract_mcp_result(retry_resp.get("result"))
            raise

    async def _resolve_editable_ref_unlocked(
        self,
        config: DesktopConfig,
        *,
        target_app: str,
        allowed_apps: Sequence[str],
        call_gen: int,
        deadline: float | None = None,
    ) -> str:
        self._assert_not_aborted(call_gen)
        snap_args: dict[str, Any] = {"interactive_only": True, "max_depth": 8}
        if target_app:
            snap_args["app"] = target_app
        snap_payload = await self._invoke_tool_unlocked(
            config, "desktop_snapshot", snap_args, deadline=deadline
        )
        self._assert_not_aborted(call_gen)
        new_active, post_err = enforce_snapshot_policy_post(
            "desktop_snapshot",
            snap_payload,
            allowed_apps,
            target_app=target_app,
            snapshot_apps=self._snapshot_apps,
            last_active_app=self._last_active_app,
        )
        self._last_active_app = new_active
        if post_err is not None:
            raise post_err
        return find_editable_text_ref(snap_payload)

    async def _type_or_set_value_unlocked(
        self,
        config: DesktopConfig,
        *,
        ref_val: str,
        text: str,
        base_args: Mapping[str, Any],
        deadline: float,
    ) -> tuple[Any, str]:
        """Prefer UIA desktop_set_value for non-ASCII (e.g. Vietnamese) text because SendInput drops diacritics."""
        if _has_non_ascii(text):
            set_val_args: dict[str, Any] = {
                k: v
                for k, v in base_args.items()
                if k not in ("text", "interval_ms", "clear_first", "submit")
            }
            set_val_args["ref"] = ref_val
            set_val_args["ref_id"] = ref_val
            set_val_args["value"] = text
            try:
                payload = await self._invoke_tool_unlocked(
                    config, "desktop_set_value", set_val_args, deadline=deadline
                )
                return payload, "desktop_set_value"
            except (DesktopPolicyError, DesktopTimeoutError, DesktopUnavailableError):
                raise
            except DesktopError as exc:
                if _is_stale_or_missing_ref_error(exc):
                    raise
                # Fall back to desktop_type when the target control does not support UIA ValuePattern.
        type_args = {**base_args, "ref": ref_val, "ref_id": ref_val, "text": text}
        payload = await self._invoke_tool_unlocked(
            config, "desktop_type", type_args, deadline=deadline
        )
        return payload, "desktop_type"

    async def _invoke_text_entry_unlocked(
        self,
        config: DesktopConfig,
        clean_tool: str,
        args_dict: dict[str, Any],
        *,
        target_app: str,
        call_gen: int,
        deadline: float,
    ) -> Any:
        async def _dispatch(resolved: str, current_args: Mapping[str, Any]) -> Any:
            if clean_tool == "desktop_type":
                payload, _ = await self._type_or_set_value_unlocked(
                    config,
                    ref_val=resolved,
                    text=str(current_args.get("text") or ""),
                    base_args=current_args,
                    deadline=deadline,
                )
                return payload
            invoke_args = {**current_args, "ref": resolved, "ref_id": resolved}
            return await self._invoke_tool_unlocked(
                config, clean_tool, invoke_args, deadline=deadline
            )

        ref_val = extract_element_ref(args_dict)
        if not ref_val:
            resolved_ref = await self._resolve_editable_ref_unlocked(
                config,
                target_app=target_app,
                allowed_apps=config.allowed_apps,
                call_gen=call_gen,
                deadline=deadline,
            )
            if not resolved_ref:
                app_hint = f" '{target_app}'" if target_app else ""
                raise DesktopError(
                    f"Could not find an editable text field in target application{app_hint}."
                )
            return await _dispatch(resolved_ref, args_dict)
        try:
            return await _dispatch(ref_val, args_dict)
        except DesktopError as exc:
            if not _is_stale_or_missing_ref_error(exc):
                raise
            resolved_ref = await self._resolve_editable_ref_unlocked(
                config,
                target_app=target_app,
                allowed_apps=config.allowed_apps,
                call_gen=call_gen,
                deadline=deadline,
            )
            if not resolved_ref:
                app_hint = f" '{target_app}'" if target_app else ""
                raise DesktopError(
                    f"Reference '{ref_val}' was stale or not found and no editable text field "
                    f"could be located in target application{app_hint}."
                ) from exc
            return await _dispatch(resolved_ref, args_dict)

    async def _launch_with_text_unlocked(
        self,
        config: DesktopConfig,
        args_dict: dict[str, Any],
        *,
        target_app: str,
        call_gen: int,
        abort_event: asyncio.Event,
        deadline: float,
    ) -> Any:
        launch_text = sanitize_outbound_desktop_text(str(args_dict.get("text") or ""))
        launch_args = {k: v for k, v in args_dict.items() if k != "text"}
        raw_payload = await self._invoke_tool_unlocked(
            config, "desktop_launch", launch_args, deadline=deadline
        )
        self._assert_not_aborted(call_gen)
        if not launch_text:
            return raw_payload

        effective_target = target_app or extract_target_app(launch_args)
        resolved_ref = ""
        last_snap_error = ""
        for delay in self._launch_text_retry_delays:
            self._assert_not_aborted(call_gen)
            if delay > 0:
                remaining = self._remaining_timeout(deadline, "desktop_launch")
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(abort_event.wait(), timeout=min(delay, remaining))
            self._assert_not_aborted(call_gen)
            try:
                resolved_ref = await self._resolve_editable_ref_unlocked(
                    config,
                    target_app=effective_target,
                    allowed_apps=config.allowed_apps,
                    call_gen=call_gen,
                    deadline=deadline,
                )
            except (DesktopPolicyError, DesktopTimeoutError, DesktopUnavailableError):
                raise
            except DesktopError as exc:
                last_snap_error = sanitize_desktop_text(str(exc))
                resolved_ref = ""
            if resolved_ref:
                break

        launch_summary: dict[str, Any] = (
            dict(raw_payload)
            if isinstance(raw_payload, Mapping)
            else {"launch_result": raw_payload}
        )
        if resolved_ref:
            base_entry_args: dict[str, Any] = {}
            if effective_target:
                base_entry_args["app"] = effective_target
            try:
                type_payload, entry_tool = await self._type_or_set_value_unlocked(
                    config,
                    ref_val=resolved_ref,
                    text=launch_text,
                    base_args=base_entry_args,
                    deadline=deadline,
                )
                self._assert_not_aborted(call_gen)
                launch_summary["text_typed"] = True
                launch_summary["target_ref"] = resolved_ref
                launch_summary["text_entry_tool"] = entry_tool
                launch_summary["type_result"] = type_payload
            except DesktopPolicyError:
                raise
            except DesktopError as exc:
                launch_summary["text_typed"] = False
                launch_summary["target_ref"] = resolved_ref
                launch_summary["text_entry_error"] = sanitize_desktop_text(str(exc))
        else:
            app_hint = f" '{effective_target}'" if effective_target else ""
            detail = f" ({last_snap_error})" if last_snap_error else ""
            launch_summary["text_typed"] = False
            launch_summary["target_ref"] = None
            launch_summary["text_entry_error"] = (
                f"Application{app_hint} launched, but no editable text field was found "
                f"after {len(self._launch_text_retry_delays)} snapshot attempts{detail}."
            )
        return launch_summary

    async def call_tool(
        self,
        tool_name: str,
        arguments: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        clean_tool = validate_curated_tool(tool_name)
        args_dict = dict(arguments) if isinstance(arguments, Mapping) else {}
        if clean_tool in ("desktop_launch", "desktop_type") and args_dict.get("text") is not None:
            args_dict["text"] = sanitize_outbound_desktop_text(str(args_dict["text"]))
        elif clean_tool == "desktop_set_value" and args_dict.get("value") is not None:
            args_dict["value"] = sanitize_outbound_desktop_text(str(args_dict["value"]))

        config = await self.store.get_config()
        if not config.enabled:
            raise DesktopPolicyError(
                "Desktop automation is disabled. Owner must explicitly enable it first."
            )

        async with self._lock:
            # Re-read inside the single-flight lock so a concurrent kill-switch takes effect immediately.
            config = await self.store.get_config()
            if not config.enabled:
                raise DesktopPolicyError(
                    "Desktop automation is disabled. Owner must explicitly enable it first."
                )

            target_app = self._enforce_app_policy_pre(clean_tool, args_dict, config.allowed_apps)
            call_gen = self._generation
            abort_event = asyncio.Event()
            self._abort_event = abort_event
            await self._ensure_started_unlocked(config)
            self._assert_not_aborted(call_gen)
            deadline = asyncio.get_running_loop().time() + self.call_timeout_seconds

            if clean_tool in ("desktop_type", "desktop_set_value"):
                raw_payload = await self._invoke_text_entry_unlocked(
                    config,
                    clean_tool,
                    args_dict,
                    target_app=target_app,
                    call_gen=call_gen,
                    deadline=deadline,
                )
            elif clean_tool == "desktop_launch":
                raw_payload = await self._launch_with_text_unlocked(
                    config,
                    args_dict,
                    target_app=target_app,
                    call_gen=call_gen,
                    abort_event=abort_event,
                    deadline=deadline,
                )
            else:
                raw_payload = await self._invoke_tool_unlocked(
                    config, clean_tool, args_dict, deadline=deadline
                )

            self._assert_not_aborted(call_gen)

            new_active, post_err = enforce_snapshot_policy_post(
                clean_tool,
                raw_payload,
                config.allowed_apps,
                target_app=target_app,
                snapshot_apps=self._snapshot_apps,
                last_active_app=self._last_active_app,
            )
            self._last_active_app = new_active
            if post_err is not None:
                raise post_err

        if (
            clean_tool == "desktop_screenshot"
            and isinstance(raw_payload, Mapping)
            and isinstance(raw_payload.get("image_base64"), str)
        ):
            raw_b64 = raw_payload["image_base64"].strip()
            if not raw_b64 or len(raw_b64) > _MAX_SCREENSHOT_B64_CHARS or not _B64_CHARS_RE.fullmatch(raw_b64):
                raise DesktopError("Screenshot payload exceeded size limit or contained invalid base64 data.")
            safe_meta = sanitize_desktop_output(
                raw_payload.get("metadata"), max_output_chars=self.max_output_chars
            )
            safe_mime = sanitize_desktop_text(str(raw_payload.get("mime_type") or "image/png"))[:64] or "image/png"
            return {
                "tool": clean_tool,
                "ok": True,
                "result": {
                    "image_base64": raw_b64,
                    "mime_type": safe_mime,
                    "metadata": safe_meta,
                },
                "truncated": False,
            }

        sanitized = sanitize_desktop_output(raw_payload, max_output_chars=self.max_output_chars)
        was_truncated = (
            bool(sanitized.get("truncated"))
            if isinstance(sanitized, Mapping)
            else (isinstance(sanitized, str) and sanitized.endswith("[truncated: true]"))
        )
        return {
            "tool": clean_tool,
            "ok": True,
            "result": sanitized,
            "truncated": was_truncated,
        }

    async def probe_status(self, *, keep_alive: bool | None = None) -> dict[str, Any]:
        """Non-mutating binary and OS accessibility driver health probe (works even while disabled)."""
        config = await self.store.get_config()
        effective_session = self.store.effective_session(config)
        probed_at = _utc_now_iso()
        try:
            effective_binary, _ = self._resolve_command(config)
            resolved_path, available, err_msg = discover_binary(effective_binary)
        except ValueError as exc:
            effective_binary = config.binary_path or "agent-desktop"
            resolved_path, available, err_msg = None, False, str(exc)

        base: dict[str, Any] = {
            "enabled": config.enabled,
            "binary_configured": effective_binary,
            "binary_resolved": resolved_path,
            "binary_available": available,
            "session_name": effective_session,
            "driver_healthy": False,
            "status": None,
            "error": err_msg,
            "last_probed_at": probed_at,
            "allowed_apps": list(config.allowed_apps),
            "process_running": self.is_running,
            "process_pid": self.process_pid,
        }
        if not available:
            self._driver_healthy = False
            self._driver_error = sanitize_desktop_text(err_msg) if err_msg else None
            self._last_probed_at = probed_at
            return base

        async with self._lock:
            config = await self.store.get_config()
            effective_keep_alive = config.enabled if keep_alive is None else bool(keep_alive)
            try:
                raw_status = await self._invoke_tool_unlocked(config, "desktop_status", {})
                sanitized_status = sanitize_desktop_output(
                    raw_status, max_output_chars=self.max_output_chars
                )
                driver_ok, driver_err = _evaluate_driver_health(raw_status)
                base["driver_healthy"] = driver_ok
                base["status"] = sanitized_status
                base["error"] = driver_err
                self._driver_healthy = driver_ok
                self._driver_error = driver_err
                self._last_probed_at = probed_at
            except DesktopError as exc:
                err_clean = sanitize_desktop_text(str(exc))
                base["driver_healthy"] = False
                base["error"] = err_clean
                self._driver_healthy = False
                self._driver_error = err_clean
                self._last_probed_at = probed_at
            finally:
                if not effective_keep_alive:
                    await self._reset_process_unlocked()

        base["process_running"] = self.is_running
        base["process_pid"] = self.process_pid
        return base

    async def force_stop(self, *, clear_probe: bool = False) -> tuple[bool, int | None]:
        self._generation += 1
        self._abort_event.set()
        proc = self._proc
        stderr_task = self._stderr_task
        self._proc = None
        self._running_signature = None
        self._stderr_task = None
        self._last_active_app = ""
        self._snapshot_apps.clear()
        if clear_probe:
            self.clear_probe_cache()

        was_running, terminated_pid = await _terminate_subprocess(proc)
        if stderr_task is not None and not stderr_task.done():
            stderr_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await stderr_task
        return was_running, terminated_pid

    async def kill_switch(
        self,
        actor_user_id: str,
        *,
        reason: str = "owner_kill_switch",
    ) -> dict[str, Any]:
        """Immediately disable desktop automation, terminate the MCP subprocess, cancel pending approvals, and record a Receipt."""
        clean_actor = validate_user_id(actor_user_id)
        clean_reason = sanitize_desktop_text(str(reason or "owner_kill_switch"))[:200] or "owner_kill_switch"

        updated_cfg = await self.store.record_kill_switch(updated_by=clean_actor)

        # Terminate immediately without waiting on self._lock so hung calls abort at once.
        was_running, terminated_pid = await self.force_stop(clear_probe=True)

        cancelled_approvals = 0
        if self.approval_store is not None:
            cancelled_approvals = await self.approval_store.cancel_pending_for_tools(
                CURATED_DESKTOP_TOOLS,
                reason=f"Desktop automation disabled by kill switch ({clean_reason})",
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
                args_obj={"reason": clean_reason},
                result_obj={
                    "enabled": False,
                    "was_running": was_running,
                    "terminated_pid": terminated_pid,
                    "cancelled_approvals": cancelled_approvals,
                    "last_kill_switch_at": updated_cfg.last_kill_switch_at,
                },
                metadata={
                    "action": "desktop_kill_switch",
                    "was_running": was_running,
                    "cancelled_approvals": cancelled_approvals,
                    "reason": clean_reason,
                },
            )
            recorded_hash = receipt_hash(rec)

        return {
            "enabled": False,
            "was_running": was_running,
            "terminated_pid": terminated_pid,
            "cancelled_approvals": cancelled_approvals,
            "last_kill_switch_at": updated_cfg.last_kill_switch_at,
            "receipt_hash": recorded_hash,
            "config": updated_cfg.to_dict(),
        }

    async def get_runtime_status(self) -> dict[str, Any]:
        config = await self.store.get_config()
        effective_session = self.store.effective_session(config)
        try:
            effective_binary, _ = self._resolve_command(config)
            resolved_path, available, err_msg = discover_binary(effective_binary)
        except ValueError as exc:
            effective_binary = config.binary_path or "agent-desktop"
            resolved_path, available, err_msg = None, False, str(exc)
        return {
            "enabled": config.enabled,
            "binary_path": config.binary_path,
            "binary_configured": effective_binary,
            "binary_resolved": resolved_path,
            "binary_available": available,
            "binary_error": err_msg,
            "driver_healthy": self._driver_healthy,
            "driver_error": self._driver_error,
            "last_probed_at": self._last_probed_at,
            "session_name": effective_session,
            "process_running": self.is_running,
            "process_pid": self.process_pid,
            "allowed_apps": list(config.allowed_apps),
            "full_control_mode": len(config.allowed_apps) == 0,
            "curated_observation_tools": list(CURATED_OBSERVATION_TOOLS),
            "curated_action_tools": list(CURATED_ACTION_TOOLS),
            "last_kill_switch_at": config.last_kill_switch_at,
            "updated_by": config.updated_by,
            "updated_at": config.updated_at,
        }

    async def aclose(self) -> None:
        await self.force_stop()

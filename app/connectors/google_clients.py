from __future__ import annotations

import html
import re
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta, timezone
from email.utils import parseaddr
from typing import Any
from urllib.parse import quote

import httpx

from app.connectors.google_oauth import (
    ConnectorAuthError,
    ConnectorError,
    ConnectorReconnectRequiredError,
    GoogleOAuthManager,
)
from app.connectors.store import GOOGLE_PROVIDER
from app.core.config import validate_user_id
from app.devices.tools import redact_notification_otp
from app.scheduler.cron import DEFAULT_TIMEZONE, validate_timezone
from app.scheduler.digest import sanitize_untrusted_text
from app.security.secret_guard import redact_inline_secrets

GOOGLE_CALENDAR_API_BASE = "https://www.googleapis.com/calendar/v3"
GOOGLE_TASKS_API_BASE = "https://tasks.googleapis.com/tasks/v1"
GOOGLE_GMAIL_API_BASE = "https://gmail.googleapis.com/gmail/v1"

DEFAULT_GMAIL_UNREAD_QUERY = "is:unread (is:important OR category:primary)"

_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_GMAIL_EXTRA_INJECTION_RE = re.compile(
    r"\b(?:create_google_calendar_event|create_google_task|create_device_calendar_event"
    r"|run_morning_digest_now|web_search|fetch_webpage)\b.*",
    re.IGNORECASE,
)


def _clamp_int(value: int, *, low: int, high: int) -> int:
    try:
        num = int(value)
    except (TypeError, ValueError):
        return low
    return max(low, min(num, high))


def _parse_google_api_error(response: httpx.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        data = None
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            msg = str(err.get("message") or "").strip()
            status_txt = str(err.get("status") or "").strip()
            if status_txt and msg:
                return redact_inline_secrets(f"{status_txt}: {msg}")
            if msg:
                return redact_inline_secrets(msg)
        elif isinstance(err, str) and err.strip():
            desc = str(data.get("error_description") or "").strip()
            return redact_inline_secrets(f"{err}: {desc}" if desc else err)
    return f"HTTP {response.status_code}"


def _raise_for_google_response(response: httpx.Response, *, service_label: str) -> dict[str, Any]:
    if response.status_code == 403:
        detail = _parse_google_api_error(response)
        raise ConnectorAuthError(f"{service_label} permission denied (HTTP 403): {detail}")
    if response.status_code < 200 or response.status_code >= 300:
        detail = _parse_google_api_error(response)
        raise ConnectorError(f"{service_label} API error (HTTP {response.status_code}): {detail}")
    try:
        data = response.json()
    except ValueError as exc:
        raise ConnectorError(f"{service_label} API returned invalid JSON") from exc
    if not isinstance(data, dict):
        raise ConnectorError(f"{service_label} API returned unexpected payload type")
    return data


def _parse_iso_datetime(
    raw: str | datetime,
    *,
    field_name: str,
    default_tz_name: str | None = None,
) -> datetime:
    if isinstance(raw, datetime):
        dt = raw
    else:
        text = str(raw or "").strip()
        if not text:
            raise ValueError(f"'{field_name}' must not be empty")
        if _DATE_ONLY_RE.fullmatch(text):
            parsed_date = date.fromisoformat(text)
            tz = validate_timezone(default_tz_name) if default_tz_name else timezone.utc
            return datetime(parsed_date.year, parsed_date.month, parsed_date.day, tzinfo=tz)
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError as exc:
            raise ValueError(
                f"Invalid ISO-8601 datetime for '{field_name}': {raw!r}"
            ) from exc
    if dt.tzinfo is None:
        tz = validate_timezone(default_tz_name) if default_tz_name else validate_timezone(DEFAULT_TIMEZONE)
        dt = dt.replace(tzinfo=tz)
    return dt


def _format_rfc3339_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_optional_rfc3339(raw: str | datetime | None, *, field_name: str) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, str) and not raw.strip():
        return None
    dt = _parse_iso_datetime(raw, field_name=field_name, default_tz_name="UTC")
    return _format_rfc3339_utc(dt)


def sanitize_gmail_text(raw: str, *, max_chars: int = 180) -> str:
    """Sanitize untrusted Gmail text: strip HTML/prompt injection, redact OTPs and inline secrets."""
    unescaped = html.unescape(str(raw or ""))
    # Strip extra tool-directive injections before running shared digest untrusted sanitizer.
    cleaned = _GMAIL_EXTRA_INJECTION_RE.sub(" ", unescaped)
    cleaned = sanitize_untrusted_text(cleaned, max_chars=max(max_chars * 2, 400))
    cleaned = redact_notification_otp(cleaned)
    cleaned = redact_inline_secrets(cleaned)
    cleaned = " ".join(cleaned.split()).strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[: max_chars - 1].rstrip(" ,;:-") + "…"
    return cleaned


def _sanitize_gmail_sender(raw_from: str) -> str:
    raw = html.unescape(str(raw_from or "")).strip()
    if not raw:
        return ""
    display_name, addr = parseaddr(raw)
    clean_name = sanitize_gmail_text(display_name, max_chars=80) if display_name else ""
    clean_addr = sanitize_gmail_text(addr, max_chars=100) if addr else ""
    if clean_name and clean_addr and clean_name.casefold() != clean_addr.casefold():
        return f"{clean_name} ({clean_addr})"
    if clean_name:
        return clean_name
    if clean_addr:
        return clean_addr
    return sanitize_gmail_text(raw, max_chars=100)


class GoogleCalendarClient:
    """Per-User Google Calendar v3 client (read + create event) over GoogleOAuthManager."""

    def __init__(self, oauth_manager: GoogleOAuthManager) -> None:
        self.oauth_manager = oauth_manager

    async def list_events(
        self,
        user_id: str,
        *,
        time_min: str | datetime | None = None,
        time_max: str | datetime | None = None,
        max_results: int = 10,
        calendar_id: str = "primary",
        session_id: str = "connector",
    ) -> list[dict[str, Any]]:
        clean_user = validate_user_id(user_id)
        clean_cal = str(calendar_id or "primary").strip() or "primary"
        capped = _clamp_int(max_results, low=1, high=50)
        params: dict[str, str] = {
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": str(capped),
        }
        parsed_min = _parse_optional_rfc3339(time_min, field_name="time_min")
        parsed_max = _parse_optional_rfc3339(time_max, field_name="time_max")
        if parsed_min:
            params["timeMin"] = parsed_min
        if parsed_max:
            params["timeMax"] = parsed_max

        url = f"{GOOGLE_CALENDAR_API_BASE}/calendars/{quote(clean_cal, safe='')}/events"
        try:
            response = await self.oauth_manager.authorized_request(
                clean_user,
                "GET",
                url,
                params=params,
                session_id=session_id,
            )
        except httpx.HTTPError as exc:
            raise ConnectorError(f"Google Calendar network error: {type(exc).__name__}") from exc

        data = _raise_for_google_response(response, service_label="Google Calendar")
        raw_items = data.get("items")
        if not isinstance(raw_items, list):
            return []

        events: list[dict[str, Any]] = []
        for item in raw_items:
            if not isinstance(item, dict) or item.get("status") == "cancelled":
                continue
            start_obj = item.get("start") if isinstance(item.get("start"), Mapping) else {}
            end_obj = item.get("end") if isinstance(item.get("end"), Mapping) else {}
            all_day = bool(start_obj.get("date") and not start_obj.get("dateTime"))
            events.append(
                {
                    "id": str(item.get("id") or "").strip(),
                    "summary": str(item.get("summary") or "(Không tiêu đề)").strip(),
                    "start": str(start_obj.get("dateTime") or start_obj.get("date") or "").strip(),
                    "end": str(end_obj.get("dateTime") or end_obj.get("date") or "").strip(),
                    "location": str(item.get("location") or "").strip(),
                    "html_link": str(item.get("htmlLink") or "").strip(),
                    "all_day": all_day,
                }
            )
        return events

    async def create_event(
        self,
        user_id: str,
        *,
        summary: str,
        start_iso: str,
        end_iso: str | None = None,
        description: str = "",
        location: str = "",
        timezone: str | None = None,
        calendar_id: str = "primary",
        session_id: str = "connector",
    ) -> dict[str, Any]:
        clean_user = validate_user_id(user_id)
        clean_summary = " ".join(str(summary or "").split()).strip()
        if not clean_summary:
            raise ValueError("Calendar event 'summary' must not be empty")
        clean_cal = str(calendar_id or "primary").strip() or "primary"
        tz_name = str(timezone or "").strip() or None
        if tz_name:
            validate_timezone(tz_name)

        start_dt = _parse_iso_datetime(
            start_iso,
            field_name="start_iso",
            default_tz_name=tz_name or DEFAULT_TIMEZONE,
        )
        if end_iso is not None and str(end_iso).strip():
            end_dt = _parse_iso_datetime(
                end_iso,
                field_name="end_iso",
                default_tz_name=tz_name or DEFAULT_TIMEZONE,
            )
            if end_dt <= start_dt:
                raise ValueError("Calendar event 'end_iso' must be later than 'start_iso'")
        else:
            end_dt = start_dt + timedelta(hours=1)

        start_payload: dict[str, str] = {"dateTime": start_dt.isoformat()}
        end_payload: dict[str, str] = {"dateTime": end_dt.isoformat()}
        if tz_name:
            start_payload["timeZone"] = tz_name
            end_payload["timeZone"] = tz_name

        body: dict[str, Any] = {
            "summary": clean_summary,
            "start": start_payload,
            "end": end_payload,
        }
        clean_desc = str(description or "").strip()
        clean_loc = str(location or "").strip()
        if clean_desc:
            body["description"] = clean_desc
        if clean_loc:
            body["location"] = clean_loc

        url = f"{GOOGLE_CALENDAR_API_BASE}/calendars/{quote(clean_cal, safe='')}/events"
        try:
            response = await self.oauth_manager.authorized_request(
                clean_user,
                "POST",
                url,
                json_body=body,
                session_id=session_id,
            )
        except httpx.HTTPError as exc:
            raise ConnectorError(f"Google Calendar network error: {type(exc).__name__}") from exc

        created = _raise_for_google_response(response, service_label="Google Calendar")
        start_obj = created.get("start") if isinstance(created.get("start"), Mapping) else {}
        end_obj = created.get("end") if isinstance(created.get("end"), Mapping) else {}
        return {
            "id": str(created.get("id") or "").strip(),
            "summary": str(created.get("summary") or clean_summary).strip(),
            "start": str(
                start_obj.get("dateTime") or start_obj.get("date") or start_dt.isoformat()
            ).strip(),
            "end": str(
                end_obj.get("dateTime") or end_obj.get("date") or end_dt.isoformat()
            ).strip(),
            "html_link": str(created.get("htmlLink") or "").strip(),
        }


class GoogleTasksClient:
    """Per-User Google Tasks v1 client (read + create task) over GoogleOAuthManager."""

    def __init__(self, oauth_manager: GoogleOAuthManager) -> None:
        self.oauth_manager = oauth_manager

    async def list_tasks(
        self,
        user_id: str,
        *,
        max_results: int = 15,
        include_completed: bool = False,
        tasklist_id: str = "@default",
        session_id: str = "connector",
    ) -> list[dict[str, Any]]:
        clean_user = validate_user_id(user_id)
        clean_list = str(tasklist_id or "@default").strip() or "@default"
        capped = _clamp_int(max_results, low=1, high=100)
        params = {
            "maxResults": str(capped),
            "showCompleted": "true" if include_completed else "false",
            "showHidden": "false",
        }
        url = f"{GOOGLE_TASKS_API_BASE}/lists/{quote(clean_list, safe='@')}/tasks"
        try:
            response = await self.oauth_manager.authorized_request(
                clean_user,
                "GET",
                url,
                params=params,
                session_id=session_id,
            )
        except httpx.HTTPError as exc:
            raise ConnectorError(f"Google Tasks network error: {type(exc).__name__}") from exc

        data = _raise_for_google_response(response, service_label="Google Tasks")
        raw_items = data.get("items")
        if not isinstance(raw_items, list):
            return []

        tasks: list[dict[str, Any]] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            if item.get("deleted") or item.get("hidden"):
                continue
            status_val = str(item.get("status") or "needsAction").strip()
            if not include_completed and status_val == "completed":
                continue
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            tasks.append(
                {
                    "id": str(item.get("id") or "").strip(),
                    "title": title,
                    "due": str(item.get("due") or "").strip(),
                    "notes": str(item.get("notes") or "").strip(),
                    "status": status_val,
                }
            )
        return tasks

    async def create_task(
        self,
        user_id: str,
        *,
        title: str,
        due_iso: str | None = None,
        notes: str = "",
        tasklist_id: str = "@default",
        session_id: str = "connector",
    ) -> dict[str, Any]:
        clean_user = validate_user_id(user_id)
        clean_title = " ".join(str(title or "").split()).strip()
        if not clean_title:
            raise ValueError("Google Task 'title' must not be empty")
        clean_list = str(tasklist_id or "@default").strip() or "@default"

        body: dict[str, Any] = {"title": clean_title}
        parsed_due = _parse_optional_rfc3339(due_iso, field_name="due_iso")
        if parsed_due:
            body["due"] = parsed_due
        clean_notes = str(notes or "").strip()
        if clean_notes:
            body["notes"] = clean_notes

        url = f"{GOOGLE_TASKS_API_BASE}/lists/{quote(clean_list, safe='@')}/tasks"
        try:
            response = await self.oauth_manager.authorized_request(
                clean_user,
                "POST",
                url,
                json_body=body,
                session_id=session_id,
            )
        except httpx.HTTPError as exc:
            raise ConnectorError(f"Google Tasks network error: {type(exc).__name__}") from exc

        created = _raise_for_google_response(response, service_label="Google Tasks")
        return {
            "id": str(created.get("id") or "").strip(),
            "title": str(created.get("title") or clean_title).strip(),
            "due": str(created.get("due") or parsed_due or "").strip(),
            "status": str(created.get("status") or "needsAction").strip(),
        }


class GmailReadOnlyClient:
    """Strictly read-only Gmail unread/important metadata summary client under Taint Lock."""

    def __init__(self, oauth_manager: GoogleOAuthManager) -> None:
        self.oauth_manager = oauth_manager

    async def list_unread_summaries(
        self,
        user_id: str,
        *,
        max_results: int = 5,
        query: str = DEFAULT_GMAIL_UNREAD_QUERY,
        session_id: str = "connector",
    ) -> list[dict[str, Any]]:
        clean_user = validate_user_id(user_id)
        capped = _clamp_int(max_results, low=1, high=20)
        clean_query = " ".join(str(query or "").split()).strip() or DEFAULT_GMAIL_UNREAD_QUERY

        list_url = f"{GOOGLE_GMAIL_API_BASE}/users/me/messages"
        try:
            list_resp = await self.oauth_manager.authorized_request(
                clean_user,
                "GET",
                list_url,
                params={"q": clean_query, "maxResults": str(capped)},
                session_id=session_id,
            )
        except httpx.HTTPError as exc:
            raise ConnectorError(f"Gmail network error: {type(exc).__name__}") from exc

        list_data = _raise_for_google_response(list_resp, service_label="Gmail")
        raw_stubs = list_data.get("messages")
        if not isinstance(raw_stubs, list) or not raw_stubs:
            return []

        metadata_params: Sequence[tuple[str, str]] = (
            ("format", "metadata"),
            ("metadataHeaders", "Subject"),
            ("metadataHeaders", "From"),
            ("metadataHeaders", "Date"),
        )
        summaries: list[dict[str, Any]] = []
        for stub in raw_stubs[:capped]:
            if not isinstance(stub, Mapping):
                continue
            msg_id = str(stub.get("id") or "").strip()
            if not msg_id:
                continue
            detail_url = f"{GOOGLE_GMAIL_API_BASE}/users/me/messages/{quote(msg_id, safe='')}"
            try:
                detail_resp = await self.oauth_manager.authorized_request(
                    clean_user,
                    "GET",
                    detail_url,
                    params=metadata_params,
                    session_id=session_id,
                )
            except httpx.HTTPError as exc:
                raise ConnectorError(f"Gmail network error: {type(exc).__name__}") from exc

            detail_data = _raise_for_google_response(detail_resp, service_label="Gmail")
            payload = detail_data.get("payload") if isinstance(detail_data.get("payload"), Mapping) else {}
            raw_headers = payload.get("headers") if isinstance(payload.get("headers"), list) else []
            header_map: dict[str, str] = {}
            for hdr in raw_headers:
                if isinstance(hdr, Mapping):
                    name = str(hdr.get("name") or "").strip().lower()
                    if name in {"subject", "from", "date"} and name not in header_map:
                        header_map[name] = str(hdr.get("value") or "")

            clean_subject = sanitize_gmail_text(
                header_map.get("subject", ""),
                max_chars=140,
            ) or "(Không tiêu đề)"
            clean_sender = _sanitize_gmail_sender(header_map.get("from", ""))
            clean_date = sanitize_gmail_text(header_map.get("date", ""), max_chars=64)
            clean_snippet = sanitize_gmail_text(
                str(detail_data.get("snippet") or ""),
                max_chars=220,
            )
            summaries.append(
                {
                    "id": msg_id,
                    "thread_id": str(detail_data.get("threadId") or stub.get("threadId") or "").strip(),
                    "subject": clean_subject,
                    "sender": clean_sender,
                    "date": clean_date,
                    "snippet": clean_snippet,
                }
            )
        return summaries


class GoogleConnectorsService:
    """Unified per-User facade over Google Calendar, Google Tasks, and read-only Gmail clients."""

    def __init__(self, oauth_manager: GoogleOAuthManager) -> None:
        self.oauth_manager = oauth_manager
        self.store = oauth_manager.store
        self.calendar = GoogleCalendarClient(oauth_manager)
        self.tasks = GoogleTasksClient(oauth_manager)
        self.gmail = GmailReadOnlyClient(oauth_manager)

    async def get_status(self, user_id: str) -> dict[str, Any]:
        return await self.store.get_status(user_id, GOOGLE_PROVIDER)

    async def is_connected(self, user_id: str) -> bool:
        status = await self.get_status(user_id)
        return bool(status.get("connected", False))

    async def list_calendar_events(
        self,
        user_id: str,
        *,
        time_min: str | datetime | None = None,
        time_max: str | datetime | None = None,
        max_results: int = 10,
        calendar_id: str = "primary",
        session_id: str = "connector",
    ) -> list[dict[str, Any]]:
        return await self.calendar.list_events(
            user_id,
            time_min=time_min,
            time_max=time_max,
            max_results=max_results,
            calendar_id=calendar_id,
            session_id=session_id,
        )

    async def create_calendar_event(
        self,
        user_id: str,
        *,
        summary: str,
        start_iso: str,
        end_iso: str | None = None,
        description: str = "",
        location: str = "",
        timezone: str | None = None,
        calendar_id: str = "primary",
        session_id: str = "connector",
    ) -> dict[str, Any]:
        return await self.calendar.create_event(
            user_id,
            summary=summary,
            start_iso=start_iso,
            end_iso=end_iso,
            description=description,
            location=location,
            timezone=timezone,
            calendar_id=calendar_id,
            session_id=session_id,
        )

    async def list_tasks(
        self,
        user_id: str,
        *,
        max_results: int = 15,
        include_completed: bool = False,
        tasklist_id: str = "@default",
        session_id: str = "connector",
    ) -> list[dict[str, Any]]:
        return await self.tasks.list_tasks(
            user_id,
            max_results=max_results,
            include_completed=include_completed,
            tasklist_id=tasklist_id,
            session_id=session_id,
        )

    async def create_task(
        self,
        user_id: str,
        *,
        title: str,
        due_iso: str | None = None,
        notes: str = "",
        tasklist_id: str = "@default",
        session_id: str = "connector",
    ) -> dict[str, Any]:
        return await self.tasks.create_task(
            user_id,
            title=title,
            due_iso=due_iso,
            notes=notes,
            tasklist_id=tasklist_id,
            session_id=session_id,
        )

    async def list_unread_gmail_summaries(
        self,
        user_id: str,
        *,
        max_results: int = 5,
        query: str = DEFAULT_GMAIL_UNREAD_QUERY,
        session_id: str = "connector",
    ) -> list[dict[str, Any]]:
        return await self.gmail.list_unread_summaries(
            user_id,
            max_results=max_results,
            query=query,
            session_id=session_id,
        )

    async def test_connectivity(
        self,
        user_id: str,
        *,
        session_id: str = "connector_test",
    ) -> dict[str, Any]:
        """Run lightweight read-only connectivity checks for Calendar, Tasks, and Gmail."""
        clean_user = validate_user_id(user_id)
        now_iso = _format_rfc3339_utc(datetime.now(timezone.utc))
        checks = {
            "calendar": lambda: self.calendar.list_events(
                clean_user,
                time_min=now_iso,
                max_results=1,
                session_id=session_id,
            ),
            "tasks": lambda: self.tasks.list_tasks(
                clean_user,
                max_results=1,
                include_completed=False,
                session_id=session_id,
            ),
            "gmail": lambda: self.gmail.list_unread_summaries(
                clean_user,
                max_results=1,
                session_id=session_id,
            ),
        }
        services: dict[str, dict[str, Any]] = {}
        needs_reconnect = False
        for key, fn in checks.items():
            try:
                items = await fn()
                services[key] = {"ok": True, "sample_count": len(items), "error": ""}
            except ConnectorReconnectRequiredError as exc:
                needs_reconnect = True
                services[key] = {
                    "ok": False,
                    "needs_reconnect": True,
                    "error": redact_inline_secrets(str(exc)),
                }
            except ConnectorError as exc:
                services[key] = {
                    "ok": False,
                    "needs_reconnect": False,
                    "error": redact_inline_secrets(str(exc)),
                }
        latest_status = await self.get_status(clean_user)
        return {
            "provider": GOOGLE_PROVIDER,
            "user_id": clean_user,
            "ok": all(entry["ok"] for entry in services.values()),
            "needs_reconnect": needs_reconnect or latest_status.get("status") == "needs_reconnect",
            "status": latest_status.get("status", "disconnected"),
            "services": services,
        }

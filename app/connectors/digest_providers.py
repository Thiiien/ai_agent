from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from app.connectors.google_clients import GoogleConnectorsService
from app.connectors.google_oauth import ConnectorError, ConnectorReconnectRequiredError
from app.scheduler.digest import DigestContext, DigestSection, MorningDigestComposer

logger = logging.getLogger(__name__)


def _format_event_item(event: dict[str, Any], local_now: datetime) -> str:
    summary = " ".join(str(event.get("summary") or "").split()).strip()
    if not summary:
        return ""
    location = " ".join(str(event.get("location") or "").split()).strip()
    loc_suffix = f" ({location})" if location else ""
    if event.get("all_day"):
        return f"Cả ngày: {summary}{loc_suffix}"
    raw_start = str(event.get("start") or "").strip()
    time_label = ""
    if raw_start:
        iso_text = raw_start[:-1] + "+00:00" if raw_start.endswith("Z") else raw_start
        try:
            dt = datetime.fromisoformat(iso_text)
            if dt.tzinfo is not None and local_now.tzinfo is not None:
                dt = dt.astimezone(local_now.tzinfo)
            time_label = dt.strftime("%H:%M")
        except ValueError:
            time_label = raw_start[:16]
    if time_label:
        return f"{time_label} {summary}{loc_suffix}"
    return f"{summary}{loc_suffix}"


def _format_task_item(task: dict[str, Any], today_str: str) -> str:
    title = " ".join(str(task.get("title") or "").split()).strip()
    if not title:
        return ""
    raw_due = str(task.get("due") or "").strip()
    due_date = raw_due[:10] if len(raw_due) >= 10 else ""
    if not due_date:
        return title
    if due_date < today_str:
        return f"{title} (quá hạn {due_date})"
    if due_date == today_str:
        return f"{title} (hạn hôm nay)"
    return f"{title} (hạn {due_date})"


def _format_gmail_item(msg: dict[str, Any]) -> str:
    sender = str(msg.get("sender") or "").strip()
    subject = str(msg.get("subject") or "").strip()
    snippet = str(msg.get("snippet") or "").strip()
    head = f"{sender}: {subject}" if sender and subject else (subject or sender)
    if not head:
        return snippet
    if snippet and snippet.casefold() != subject.casefold():
        return f"{head} — {snippet[:100].rstrip()}"
    return head


class GoogleCalendarDigestProvider:
    """Morning Digest section provider for today's personal Google Calendar schedule."""

    def __init__(self, service: GoogleConnectorsService, *, max_events: int = 8) -> None:
        self.service = service
        self.max_events = max(1, min(int(max_events), 20))

    async def __call__(self, ctx: DigestContext) -> DigestSection | None:
        uid = ctx.principal.user_id
        if not await self.service.is_connected(uid):
            return None
        start_of_day = ctx.local_now.replace(hour=0, minute=0, second=0, microsecond=0)
        end_of_day = start_of_day + timedelta(days=1)
        try:
            events = await self.service.calendar.list_events(
                uid,
                time_min=start_of_day,
                time_max=end_of_day,
                max_results=self.max_events,
                session_id=f"digest:{ctx.routine.id}",
            )
        except (ConnectorReconnectRequiredError, ConnectorError) as exc:
            logger.warning("Google Calendar digest skipped for user '%s': %s", uid, exc)
            return None

        items = [line for ev in events if (line := _format_event_item(ev, ctx.local_now))]
        if not items:
            return None
        return DigestSection(
            key="google_calendar",
            title="Lịch Google hôm nay",
            items=tuple(items),
            is_personal=True,
            is_untrusted=False,
        )


class GoogleTasksDigestProvider:
    """Morning Digest section provider for personal pending Google Tasks."""

    def __init__(self, service: GoogleConnectorsService, *, max_tasks: int = 8) -> None:
        self.service = service
        self.max_tasks = max(1, min(int(max_tasks), 20))

    async def __call__(self, ctx: DigestContext) -> DigestSection | None:
        uid = ctx.principal.user_id
        if not await self.service.is_connected(uid):
            return None
        try:
            tasks = await self.service.tasks.list_tasks(
                uid,
                max_results=self.max_tasks,
                include_completed=False,
                session_id=f"digest:{ctx.routine.id}",
            )
        except (ConnectorReconnectRequiredError, ConnectorError) as exc:
            logger.warning("Google Tasks digest skipped for user '%s': %s", uid, exc)
            return None

        today_str = ctx.local_now.strftime("%Y-%m-%d")
        items = [line for t in tasks if (line := _format_task_item(t, today_str))]
        if not items:
            return None
        return DigestSection(
            key="google_tasks",
            title="Đầu việc Google Tasks",
            items=tuple(items),
            is_personal=True,
            is_untrusted=False,
        )


class GmailDigestProvider:
    """Morning Digest section provider for sanitized unread Gmail summaries under Taint Lock."""

    def __init__(self, service: GoogleConnectorsService, *, max_messages: int = 5) -> None:
        self.service = service
        self.max_messages = max(1, min(int(max_messages), 10))

    async def __call__(self, ctx: DigestContext) -> DigestSection | None:
        uid = ctx.principal.user_id
        if not await self.service.is_connected(uid):
            return None
        try:
            messages = await self.service.gmail.list_unread_summaries(
                uid,
                max_results=self.max_messages,
                session_id=f"digest:{ctx.routine.id}",
            )
        except (ConnectorReconnectRequiredError, ConnectorError) as exc:
            logger.warning("Gmail digest skipped for user '%s': %s", uid, exc)
            return None

        items = [line for m in messages if (line := _format_gmail_item(m))]
        if not items:
            return None
        return DigestSection(
            key="gmail_unread",
            title="Email Gmail chưa đọc",
            items=tuple(items),
            is_personal=True,
            is_untrusted=True,
        )


_GOOGLE_PROVIDER_TYPES = (
    GoogleCalendarDigestProvider,
    GoogleTasksDigestProvider,
    GmailDigestProvider,
)


def register_google_digest_providers(
    composer: MorningDigestComposer,
    google_service: GoogleConnectorsService,
) -> tuple[GoogleCalendarDigestProvider, GoogleTasksDigestProvider, GmailDigestProvider]:
    """Idempotently register Google Calendar, Tasks, and Gmail providers onto MorningDigestComposer."""
    existing_by_type = {
        type(provider): provider
        for provider in composer._extra_providers
        if isinstance(provider, _GOOGLE_PROVIDER_TYPES)
    }
    providers: list[Any] = []
    for cls in _GOOGLE_PROVIDER_TYPES:
        existing = existing_by_type.get(cls)
        if existing is not None:
            existing.service = google_service
            providers.append(existing)
        else:
            instance = cls(google_service)
            composer.register_provider(instance)
            providers.append(instance)
    return (providers[0], providers[1], providers[2])

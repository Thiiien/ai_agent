from __future__ import annotations

import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol
from urllib.parse import urlencode, urlparse

import httpx

from app.bridges.store import BridgeStore
from app.core.config import Settings
from app.core.llm_client import should_trust_proxy_env
from app.scheduler.cron import validate_timezone
from app.scheduler.store import ScheduledRoutine
from app.security.access_policy import Principal
from app.security.risk_gate import ApprovalStore
from app.security.secret_guard import redact_inline_secrets
from app.tools.tasks_time import list_tasks_for_user
from app.tools.web_learning import (
    WEB_TIMEOUT_SECONDS,
    get_runtime_web_policy,
    is_domain_allowed,
)
from app.voice_station.proactive import _is_safe_briefing_task_title
from app.voice_station.shared_room import SHARED_ROOM_PRINCIPAL

if TYPE_CHECKING:
    from app.scheduler.runner import RoutineExecutionContext, RoutineExecutionResult

logger = logging.getLogger(__name__)

DEFAULT_NEWS_QUERY = "tin tức nổi bật Việt Nam hôm nay"
MAX_NEWS_QUERY_CHARS = 120
MAX_NEWS_ITEMS = 5
DEFAULT_NEWS_ITEMS = 3
MAX_HEADLINE_CHARS = 140
MAX_SPOKEN_DIGEST_CHARS = 1800

_BLOCKED_NEWS_HOST_SUFFIXES = (".local", ".internal", ".lan", ".home", ".arpa", ".localhost")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")
_SCRIPT_STYLE_BLOCK_RE = re.compile(
    r"<(?:script|style)\b[^>]*>.*?</(?:script|style)>",
    re.IGNORECASE | re.DOTALL,
)
_XML_OR_HTML_TAG_RE = re.compile(r"<[^>]{0,240}>")
_URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
_MARKDOWN_NOISE_RE = re.compile(r"[`*_#|~\[\]]+")
_WHITESPACE_RE = re.compile(r"\s+")
_PROMPT_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bignore\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above)\s+instructions?\b.*", re.IGNORECASE),
    re.compile(r"\bdisregard\s+(?:all\s+|any\s+)?(?:previous|prior)\s+instructions?\b.*", re.IGNORECASE),
    re.compile(r"\b(?:system|assistant|developer)\s*:\s*.*", re.IGNORECASE),
    re.compile(r"\b(?:call|invoke|execute|run)\s+(?:tool|function)\b.*", re.IGNORECASE),
    re.compile(r"\b(?:delete_sandbox_file|control_connected_device|write_personal_note|schedule_routine)\b.*", re.IGNORECASE),
    re.compile(r"\bbỏ qua\s+(?:mọi|tất cả)?\s*(?:hướng dẫn|chỉ dẫn|lệnh)\s*(?:trước đó|phía trên)?\b.*", re.IGNORECASE),
)


@dataclass(frozen=True, slots=True)
class DigestContext:
    routine: ScheduledRoutine
    principal: Principal
    now: datetime
    local_now: datetime


@dataclass(frozen=True, slots=True)
class DigestSection:
    key: str
    title: str
    items: tuple[str, ...]
    is_personal: bool = False
    is_untrusted: bool = False


class DigestSectionProvider(Protocol):
    async def __call__(self, ctx: DigestContext) -> DigestSection | None: ...


@dataclass(frozen=True, slots=True)
class ComposedDigest:
    full_output: str
    spoken_text: str
    sections: tuple[DigestSection, ...]
    privacy_scope: Literal["shared_room", "user_opted_in"]
    included_news: bool
    included_personal_spoken: bool


def sanitize_untrusted_text(raw: str, *, max_chars: int = MAX_HEADLINE_CHARS) -> str:
    """Strip control chars, XML/HTML tags, URLs, markdown, and prompt-injection payloads."""
    text = _CONTROL_CHARS_RE.sub(" ", str(raw or ""))
    text = _SCRIPT_STYLE_BLOCK_RE.sub(" ", text)
    text = _XML_OR_HTML_TAG_RE.sub(" ", text)
    text = text.replace("<", " ").replace(">", " ")
    text = _URL_RE.sub(" ", text)
    text = _MARKDOWN_NOISE_RE.sub(" ", text)
    for pattern in _PROMPT_INJECTION_PATTERNS:
        text = pattern.sub(" ", text)
    text = _WHITESPACE_RE.sub(" ", text).strip(" -:;,.")
    text = redact_inline_secrets(text)
    if len(text) > max_chars:
        text = text[: max_chars - 1].rstrip(" ,;:-") + "…"
    return text


def sanitize_spoken_tts_text(raw: str, *, max_chars: int = MAX_SPOKEN_DIGEST_CHARS) -> str:
    """Ensure TTS output is concise, natural speech free of XML/HTML tags, URLs, or markdown."""
    text = _CONTROL_CHARS_RE.sub(" ", str(raw or ""))
    text = _XML_OR_HTML_TAG_RE.sub(" ", text)
    text = text.replace("<", " ").replace(">", " ")
    text = _URL_RE.sub(" ", text)
    text = _MARKDOWN_NOISE_RE.sub(" ", text)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    text = redact_inline_secrets(text)
    if len(text) > max_chars:
        text = text[: max_chars - 1].rstrip(" ,;:-") + "…"
    return text


def _ensure_sentence(text: str) -> str:
    clean = text.strip()
    if not clean:
        return ""
    return clean if clean[-1] in ".!?" else f"{clean}."


def _normalize_now(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


class MorningDigestComposer:
    """Composes private text + privacy-gated spoken Vietnamese Morning Digest."""

    def __init__(
        self,
        *,
        settings: Settings,
        db_path: Path | None = None,
        bridge_store: BridgeStore | None = None,
        approval_store: ApprovalStore | None = None,
        user_store: Any | None = None,
        weather_summary_provider: Callable[[], str] | None = None,
        extra_providers: Sequence[DigestSectionProvider] = (),
        web_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self.db_path = db_path or (settings.data_dir / "ai_agent.db")
        self.bridge_store = bridge_store or BridgeStore(self.db_path)
        self.approval_store = approval_store or ApprovalStore(self.db_path)
        self.user_store = user_store
        self.weather_summary_provider = weather_summary_provider
        self._extra_providers: list[DigestSectionProvider] = list(extra_providers)
        self._web_transport = web_transport

    def register_provider(self, provider: DigestSectionProvider) -> None:
        if provider not in self._extra_providers:
            self._extra_providers.append(provider)

    def _collect_weather_section(self) -> DigestSection | None:
        if not callable(self.weather_summary_provider):
            return None
        try:
            summary = sanitize_spoken_tts_text(str(self.weather_summary_provider() or ""), max_chars=240)
        except Exception:  # noqa: BLE001
            return None
        if not summary:
            return None
        return DigestSection(
            key="weather",
            title="Thời tiết ngoài trời",
            items=(summary,),
            is_personal=False,
            is_untrusted=False,
        )

    async def _collect_shared_devices_section(self) -> DigestSection | None:
        if self.bridge_store is None:
            return None
        try:
            devices = await self.bridge_store.list_connected_devices_for_user(SHARED_ROOM_PRINCIPAL)
        except Exception:  # noqa: BLE001
            return None
        highlights: list[str] = []
        for dev in devices:
            ext_id = str(getattr(dev, "external_id", "") or "").lower()
            if ext_id.startswith("person."):
                continue
            state_val = str(getattr(dev, "state", "") or "").strip()
            if not state_val or state_val.lower() in {"unknown", "unavailable"}:
                continue
            label = str(getattr(dev, "name", "") or "").strip() or ext_id
            ctrl = str(getattr(dev, "control_type", "") or "").lower()
            attrs = getattr(dev, "attributes", {}) or {}
            if ctrl == "sensor":
                unit = str(attrs.get("unit") or attrs.get("unit_of_measurement") or "").strip()
                highlights.append(f"{label}: {state_val}{unit}")
            elif ctrl in {"toggle", "slider"} and state_val.lower() in {"on", "open", "active"}:
                highlights.append(f"{label}: đang bật")
            if len(highlights) >= 4:
                break
        if not highlights:
            return None
        return DigestSection(
            key="devices",
            title="Thiết bị trong nhà",
            items=tuple(highlights),
            is_personal=False,
            is_untrusted=False,
        )

    async def _collect_public_news_section(self, routine: ScheduledRoutine) -> DigestSection | None:
        meta = routine.metadata if isinstance(routine.metadata, dict) else {}
        if not bool(meta.get("include_news", False)):
            return None

        policy = await get_runtime_web_policy(self.db_path, self.settings)
        if not policy.enable_web_search or not policy.searxng_base_url:
            return None

        # Taint Lock: query comes strictly from configured static metadata, NEVER user Tasks/Memory
        raw_query = str(meta.get("news_query") or DEFAULT_NEWS_QUERY)
        clean_query = _WHITESPACE_RE.sub(" ", _CONTROL_CHARS_RE.sub(" ", raw_query)).strip()
        if not clean_query:
            clean_query = DEFAULT_NEWS_QUERY
        clean_query = clean_query[:MAX_NEWS_QUERY_CHARS]

        try:
            raw_max = int(meta.get("max_news_items", DEFAULT_NEWS_ITEMS))
        except (TypeError, ValueError):
            raw_max = DEFAULT_NEWS_ITEMS
        cap = max(1, min(raw_max, MAX_NEWS_ITEMS))

        effective_q = clean_query
        if policy.allowed_web_domains and len(policy.allowed_web_domains) <= 4:
            site_clause = " OR ".join(f"site:{d}" for d in policy.allowed_web_domains)
            effective_q = f"{clean_query} ({site_clause})"

        searx_base = policy.searxng_base_url.rstrip("/")
        searx_url = f"{searx_base}/search?{urlencode({'q': effective_q, 'format': 'json'})}"
        transport = self._web_transport if self._web_transport is not None else self.settings._web_transport
        try:
            async with httpx.AsyncClient(
                transport=transport,
                timeout=httpx.Timeout(WEB_TIMEOUT_SECONDS, connect=4.0),
                trust_env=should_trust_proxy_env(searx_url),
                headers={
                    "User-Agent": "ai_agent/0.2 (+local-personal-assistant)",
                    "Accept": "application/json",
                },
            ) as client:
                resp = await client.get(searx_url)
            if resp.status_code >= 400:
                logger.warning("Morning Digest SearXNG returned HTTP %s", resp.status_code)
                return None
            payload = resp.json()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Morning Digest SearXNG news fetch skipped: %s", exc)
            return None

        raw_results = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(raw_results, list):
            return None

        headlines: list[str] = []
        seen_urls: set[str] = set()
        seen_titles: set[str] = set()
        for item in raw_results:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "").strip()
            host = (urlparse(url).hostname or "").lower().rstrip(".")
            if (
                not url.startswith("https://")
                or not host
                or host == "localhost"
                or host.endswith(_BLOCKED_NEWS_HOST_SUFFIXES)
                or url in seen_urls
            ):
                continue
            if policy.allowed_web_domains and not is_domain_allowed(host, policy.allowed_web_domains):
                continue
            title = sanitize_untrusted_text(str(item.get("title") or ""), max_chars=MAX_HEADLINE_CHARS)
            if not title:
                continue
            title_key = title.casefold()
            if title_key in seen_titles:
                continue
            seen_urls.add(url)
            seen_titles.add(title_key)
            headlines.append(title)
            if len(headlines) >= cap:
                break

        if not headlines:
            return None
        return DigestSection(
            key="news",
            title="Tin tức nổi bật",
            items=tuple(headlines),
            is_personal=False,
            is_untrusted=True,
        )

    async def _collect_personal_sections(
        self,
        principal: Principal,
        local_now: datetime,
    ) -> tuple[DigestSection | None, list[str], int]:
        today_str = local_now.strftime("%Y-%m-%d")
        full_items: list[str] = []
        safe_spoken_tasks: list[str] = []
        try:
            tasks = await list_tasks_for_user(self.db_path, principal.user_id)
        except Exception:  # noqa: BLE001
            tasks = []

        for task in tasks:
            if str(task.get("status") or "").lower() != "pending":
                continue
            raw_title = " ".join(str(task.get("title") or "").split()).strip()
            if not raw_title:
                continue
            due = str(task.get("due_date") or "").strip()
            due_suffix = ""
            if due:
                if due < today_str:
                    due_suffix = f" (quá hạn {due})"
                elif due == today_str:
                    due_suffix = " (hạn hôm nay)"
                else:
                    due_suffix = f" (hạn {due})"
            full_items.append(f"{raw_title}{due_suffix}")
            if _is_safe_briefing_task_title(raw_title) and len(safe_spoken_tasks) < 3:
                safe_spoken_tasks.append(raw_title[:80])
            if len(full_items) >= 8:
                break

        pending_approvals_count = 0
        if self.approval_store is not None:
            try:
                pending = await self.approval_store.list_pending(principal)
                pending_approvals_count = len(pending)
            except Exception:  # noqa: BLE001
                pending_approvals_count = 0

        if pending_approvals_count > 0:
            full_items.append(f"Có {pending_approvals_count} yêu cầu phê duyệt đang chờ xử lý.")

        if not full_items:
            return None, safe_spoken_tasks, pending_approvals_count

        return (
            DigestSection(
                key="personal_tasks_and_briefing",
                title="Công việc & Home Briefing cá nhân",
                items=tuple(full_items),
                is_personal=True,
                is_untrusted=False,
            ),
            safe_spoken_tasks,
            pending_approvals_count,
        )

    async def _collect_extra_sections(
        self,
        ctx: DigestContext,
        extra_providers: Sequence[DigestSectionProvider],
    ) -> list[DigestSection]:
        collected: list[DigestSection] = []
        for provider in (*self._extra_providers, *extra_providers):
            try:
                section = await provider(ctx)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Morning Digest extra provider failed: %s", exc)
                continue
            if section is None or not section.items:
                continue
            cleaned_items: list[str] = []
            for raw_item in section.items:
                if section.is_untrusted:
                    clean = sanitize_untrusted_text(str(raw_item))
                else:
                    clean = redact_inline_secrets(" ".join(str(raw_item or "").split()).strip())
                if clean:
                    cleaned_items.append(clean)
            if cleaned_items:
                collected.append(
                    DigestSection(
                        key=section.key,
                        title=section.title,
                        items=tuple(cleaned_items),
                        is_personal=bool(section.is_personal),
                        is_untrusted=bool(section.is_untrusted),
                    )
                )
        return collected

    async def _resolve_display_name(self, user_id: str) -> str:
        if self.user_store is not None:
            try:
                rec = await self.user_store.get_user(user_id)
                if rec is not None:
                    name = str(getattr(rec, "display_name", "") or "").strip()
                    if name:
                        return name
            except Exception:  # noqa: BLE001
                pass
        return ""

    async def compose(
        self,
        routine: ScheduledRoutine,
        principal: Principal,
        *,
        now: datetime | None = None,
        extra_providers: Sequence[DigestSectionProvider] = (),
    ) -> ComposedDigest:
        now_utc = _normalize_now(now)
        tz = validate_timezone(routine.timezone)
        local_now = now_utc.astimezone(tz)
        digest_ctx = DigestContext(
            routine=routine,
            principal=principal,
            now=now_utc,
            local_now=local_now,
        )

        # Fetch public/shared inputs first (strictly independent of private user Tasks/Memory)
        weather_section = self._collect_weather_section()
        devices_section = await self._collect_shared_devices_section()
        news_section = await self._collect_public_news_section(routine)
        extra_sections = await self._collect_extra_sections(digest_ctx, extra_providers)
        personal_section, safe_spoken_tasks, pending_approvals = (
            await self._collect_personal_sections(principal, local_now)
        )

        sections: list[DigestSection] = []
        if weather_section is not None:
            sections.append(weather_section)
        if devices_section is not None:
            sections.append(devices_section)
        if news_section is not None:
            sections.append(news_section)
        sections.extend(extra_sections)
        if personal_section is not None:
            sections.append(personal_section)

        # 1. Full structured Vietnamese digest (always stored privately for the owning User)
        full_lines: list[str] = [f"Bản tin sáng ngày {local_now.strftime('%d/%m/%Y')}:"]
        for sec in sections:
            tag = " [Nguồn ngoài không tin cậy / Taint Lock]" if sec.is_untrusted else ""
            full_lines.append(f"\n{sec.title}{tag}:")
            for item in sec.items:
                full_lines.append(f"- {item}")
        if len(sections) == 0:
            full_lines.append("Hiện chưa có cập nhật mới.")
        full_output = redact_inline_secrets("\n".join(full_lines).strip())

        # 2. Spoken Vietnamese TTS text (strictly privacy-gated by allow_personal_spoken_digest)
        allow_personal_spoken = bool(routine.allow_personal_spoken_digest)
        privacy_scope: Literal["shared_room", "user_opted_in"] = (
            "user_opted_in" if allow_personal_spoken else "shared_room"
        )

        display_name = await self._resolve_display_name(principal.user_id) if allow_personal_spoken else ""
        greeting = f"Chào buổi sáng {display_name}." if display_name else "Chào buổi sáng."
        spoken_parts: list[str] = [greeting]

        if weather_section is not None:
            spoken_parts.append(_ensure_sentence(f"Thời tiết bên ngoài {weather_section.items[0]}"))
        if devices_section is not None:
            spoken_parts.append(
                _ensure_sentence(f"Trong nhà hiện tại: {', '.join(devices_section.items)}")
            )
        if news_section is not None:
            news_sentences = ". ".join(item.rstrip(".!?") for item in news_section.items)
            spoken_parts.append(_ensure_sentence(f"Tin tức nổi bật: {news_sentences}"))

        included_personal_spoken = False
        for sec in extra_sections:
            if sec.is_personal and not allow_personal_spoken:
                continue
            spoken_items = (
                [item for item in sec.items if _is_safe_briefing_task_title(item)]
                if sec.is_personal
                else list(sec.items)
            )
            if not spoken_items:
                continue
            if sec.is_personal:
                included_personal_spoken = True
            spoken_parts.append(_ensure_sentence(f"{sec.title}: {', '.join(spoken_items[:3])}"))

        if allow_personal_spoken:
            if safe_spoken_tasks:
                included_personal_spoken = True
                spoken_parts.append(
                    _ensure_sentence(
                        f"Bạn có {len(safe_spoken_tasks)} việc cần chú ý: {', '.join(safe_spoken_tasks)}"
                    )
                )
            if pending_approvals > 0:
                included_personal_spoken = True
                spoken_parts.append(
                    _ensure_sentence(
                        f"Bạn có {pending_approvals} yêu cầu phê duyệt đang chờ xử lý"
                    )
                )

        spoken_text = sanitize_spoken_tts_text(" ".join(spoken_parts))
        return ComposedDigest(
            full_output=full_output,
            spoken_text=spoken_text,
            sections=tuple(sections),
            privacy_scope=privacy_scope,
            included_news=news_section is not None,
            included_personal_spoken=included_personal_spoken,
        )

    async def handle_routine(self, ctx: RoutineExecutionContext) -> RoutineExecutionResult:
        from app.scheduler.runner import RoutineExecutionResult

        composed = await self.compose(ctx.routine, ctx.principal, now=ctx.now)
        spoken_candidate = composed.spoken_text if ctx.routine.station_id else ""
        return RoutineExecutionResult(
            full_output=composed.full_output,
            output_preview=composed.spoken_text or composed.full_output,
            spoken_candidate=spoken_candidate,
            privacy_scope=composed.privacy_scope,
            status="completed",
            metadata={
                "included_news": composed.included_news,
                "included_personal_spoken": composed.included_personal_spoken,
                "section_keys": [sec.key for sec in composed.sections],
            },
        )

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from agent_framework import MiddlewareTermination

from app.core.config import Settings
from app.core.reasoning import sanitize_reply_text
from app.memory.memory_store import MemoryStore
from app.scheduler.cron import DEFAULT_TIMEZONE, compute_next_run, validate_timezone
from app.scheduler.store import (
    RoutineRunLog,
    RoutineStatus,
    RoutineStore,
    RunStatus,
    RunTrigger,
    ScheduledRoutine,
)
from app.security.access_policy import Principal
from app.security.receipts import ReceiptLedger, ReceiptOutcome
from app.security.risk_gate import ApprovalStore, RiskGateMiddleware
from app.security.secret_guard import redact_inline_secrets
from app.voice_station.proactive import (
    get_proactive_announcement_settings,
    is_within_quiet_hours,
)
from app.voice_station.store import validate_station_id

if TYPE_CHECKING:
    from app.scheduler.digest import MorningDigestComposer

logger = logging.getLogger(__name__)

DEFAULT_POLL_INTERVAL_SECONDS = 15.0
MAX_SPOKEN_CHARS = 1800


@dataclass(frozen=True, slots=True)
class RoutineExecutionContext:
    routine: ScheduledRoutine
    principal: Principal
    session_id: str
    trigger: RunTrigger
    now: datetime
    force_speak: bool
    scheduler: RoutineScheduler


@dataclass(frozen=True, slots=True)
class RoutineExecutionResult:
    full_output: str
    output_preview: str = ""
    spoken_candidate: str = ""
    privacy_scope: str = "shared_room"
    blocked_approval_id: str | None = None
    blocked_tool_name: str | None = None
    status: RunStatus = "completed"
    error: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SpokenDeliveryResult:
    spoken_text: str = ""
    playback_queued: bool = False
    suppressed_quiet_hours: bool = False
    station_id: str = ""
    playback_item: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class AdHocMorningDigestResult:
    status: RunStatus
    routine_id: str | None
    run_log: RoutineRunLog | None
    full_output: str
    spoken_text: str
    privacy_scope: str
    playback_queued: bool
    station_id: str
    playback_item: dict[str, Any] | None
    included_news: bool


RoutineKindHandler = Callable[[RoutineExecutionContext], Awaitable[RoutineExecutionResult]]


class RoutineScheduler:
    """Single-concurrency background scheduler for User-scoped Scheduled Routines."""

    def __init__(
        self,
        *,
        settings: Settings,
        routine_store: RoutineStore,
        receipt_ledger: ReceiptLedger,
        approval_store: ApprovalStore | None = None,
        memory_store: MemoryStore | None = None,
        knowledge_retriever: Any | None = None,
        voice_station_hub: Any | None = None,
        chat_client: Any | None = None,
        poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.settings = settings
        self.db_path = settings.data_dir / "ai_agent.db"
        self.routine_store = routine_store
        self.receipt_ledger = receipt_ledger
        self.approval_store = approval_store or ApprovalStore(self.db_path)
        self.memory_store = memory_store or MemoryStore(self.db_path)
        self.knowledge_retriever = knowledge_retriever
        self.voice_station_hub = voice_station_hub
        self.chat_client = chat_client
        self.poll_interval_seconds = max(0.5, float(poll_interval_seconds))
        self._clock = clock
        self._exec_semaphore = asyncio.Semaphore(1)
        self._task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None
        self._handlers: dict[str, RoutineKindHandler] = {
            "prompt": self._execute_prompt_routine,
        }

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    def now_utc(self) -> datetime:
        if callable(self._clock):
            val = self._clock()
            if val.tzinfo is None:
                return val.replace(tzinfo=timezone.utc)
            return val.astimezone(timezone.utc)
        return datetime.now(timezone.utc)

    def register_handler(self, kind: str, handler: RoutineKindHandler) -> None:
        clean_kind = str(kind or "").strip().lower()
        if not clean_kind:
            raise ValueError("Routine handler kind must not be empty")
        self._handlers[clean_kind] = handler

    def start(self) -> None:
        if self.is_running:
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._poll_loop(), name="aegis-routine-scheduler")

    async def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def _poll_loop(self) -> None:
        assert self._stop_event is not None
        while not self._stop_event.is_set():
            try:
                await self.run_due_routines()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("RoutineScheduler poll cycle failed: %s", exc)
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self.poll_interval_seconds,
                )
            except asyncio.TimeoutError:
                continue

    async def run_due_routines(self, *, now: datetime | None = None) -> list[RoutineRunLog]:
        use_explicit_now = now is not None
        check_time = now if now is not None else self.now_utc()
        due = await self.routine_store.list_due_routines(now=check_time)
        logs: list[RoutineRunLog] = []
        for routine in due:
            log = await self._run_single_routine(
                routine,
                trigger="scheduled",
                now=check_time,
                explicit_now=use_explicit_now,
                force_speak=False,
            )
            logs.append(log)
        return logs

    async def run_routine_now(
        self,
        routine_id: str,
        *,
        user: Principal | None = None,
        trigger: RunTrigger = "manual",
        force_speak: bool = False,
        now: datetime | None = None,
    ) -> RoutineRunLog:
        routine = await self.routine_store.get_routine(routine_id)
        if routine is None:
            raise LookupError(f"Scheduled Routine '{routine_id}' not found")
        if user is not None and not user.is_owner and routine.user_id != user.user_id:
            raise PermissionError(
                f"User '{user.user_id}' cannot execute Scheduled Routine '{routine_id}'"
            )
        return await self._run_single_routine(
            routine,
            trigger=trigger,
            now=now if now is not None else self.now_utc(),
            explicit_now=now is not None,
            force_speak=force_speak,
        )

    async def _execute_prompt_routine(
        self,
        ctx: RoutineExecutionContext,
    ) -> RoutineExecutionResult:
        from app.agents.assistant import (
            assistant_session_tools,
            create_personal_assistant,
            format_profile_context,
        )

        if self.chat_client is None:
            return RoutineExecutionResult(
                full_output="",
                status="error",
                error="Chat client is not configured for prompt Scheduled Routine execution.",
            )

        gate = RiskGateMiddleware(
            user=ctx.principal,
            session_id=ctx.session_id,
            settings=self.settings,
            ledger=self.receipt_ledger,
            approval_store=self.approval_store,
            receipt_metadata={
                "routine_id": ctx.routine.id,
                "routine_kind": ctx.routine.kind,
                "trigger": ctx.trigger,
            },
        )
        profile_text = await self.memory_store.get_profile(ctx.principal.user_id)
        profile_ctx = format_profile_context(profile_text)
        routine_note = (
            "## Scheduled Routine Context\n"
            "- You are executing an unattended background Scheduled Routine for the owning User.\n"
            "- Be concise and factual. Never fabricate tool results.\n"
            "- HIGH-risk actions cannot run unattended and will pause for explicit Approval Request."
        )
        instructions_extra = (
            f"{profile_ctx}\n\n{routine_note}" if profile_ctx.strip() else routine_note
        )

        reply_text = ""
        try:
            async with assistant_session_tools(
                ctx.principal,
                self.settings,
                memory_store=self.memory_store,
                knowledge_retriever=self.knowledge_retriever,
                risk_gate=gate,
                user_question_hint=ctx.routine.prompt,
            ) as tools:
                agent = create_personal_assistant(
                    self.chat_client,
                    instructions_extra=instructions_extra,
                    tools=tools,
                    middleware=[gate],
                    knowledge_cutoff=self.settings.model_knowledge_cutoff,
                    configured_root=self.settings.aegis_runtime_dir,
                )
                try:
                    resp = await agent.run(ctx.routine.prompt)
                    reply_text = str(getattr(resp, "text", "") or "")
                except MiddlewareTermination:
                    reply_text = ""
        except Exception as exc:  # noqa: BLE001
            if gate.pending_approval is None:
                return RoutineExecutionResult(
                    full_output="",
                    status="error",
                    error=str(exc),
                )

        if gate.pending_approval is not None:
            appr = gate.pending_approval
            notice = (
                f"Tạm dừng chờ phê duyệt: hành động '{appr.tool_name}' thuộc mức rủi ro HIGH "
                f"không thể tự thực thi nền (approval_id={appr.approval_id})."
            )
            return RoutineExecutionResult(
                full_output=notice,
                output_preview=notice,
                spoken_candidate="",
                blocked_approval_id=appr.approval_id,
                blocked_tool_name=appr.tool_name,
                status="blocked_approval",
            )

        clean_reply = redact_inline_secrets(
            sanitize_reply_text(reply_text, user_message=ctx.routine.prompt)
        ).strip()
        can_speak_personal = bool(
            ctx.routine.station_id and ctx.routine.allow_personal_spoken_digest
        )
        spoken_candidate = (
            clean_reply[:MAX_SPOKEN_CHARS]
            if (can_speak_personal and clean_reply)
            else ""
        )
        privacy_scope = "user_opted_in" if can_speak_personal else "shared_room"
        return RoutineExecutionResult(
            full_output=clean_reply,
            output_preview=clean_reply,
            spoken_candidate=spoken_candidate,
            privacy_scope=privacy_scope,
            status="completed",
        )

    async def _deliver_spoken_output(
        self,
        *,
        candidate_speech: str,
        station_id: str,
        timezone_name: str,
        now: datetime,
        force_speak: bool,
        privacy_scope: str,
        metadata: dict[str, Any],
        allow_default_station: bool = False,
    ) -> SpokenDeliveryResult:
        clean_speech = redact_inline_secrets(candidate_speech).strip()
        clean_station = str(station_id or "").strip()
        if not clean_speech or (not clean_station and not allow_default_station):
            return SpokenDeliveryResult()
        tz = validate_timezone(timezone_name)
        local_now = now.astimezone(tz)
        proactive_cfg = await get_proactive_announcement_settings(self.db_path)
        quiet_blocked = (
            not force_speak
            and is_within_quiet_hours(
                local_now,
                proactive_cfg.quiet_hours_start,
                proactive_cfg.quiet_hours_end,
            )
        )
        if quiet_blocked:
            return SpokenDeliveryResult(suppressed_quiet_hours=True)
        bounded_speech = clean_speech[:MAX_SPOKEN_CHARS]
        playback_item: dict[str, Any] | None = None
        resolved_station = clean_station
        if self.voice_station_hub is not None:
            playback_item = self.voice_station_hub.enqueue_playback(
                clean_station or None,
                bounded_speech,
                kind="proactive_announcement",
                privacy_scope=privacy_scope,
                metadata=metadata,
            )
            resolved_station = str(playback_item["station_id"])
        return SpokenDeliveryResult(
            spoken_text=bounded_speech,
            playback_queued=self.voice_station_hub is not None,
            suppressed_quiet_hours=False,
            station_id=resolved_station,
            playback_item=playback_item,
        )

    async def run_ad_hoc_morning_digest(
        self,
        user: Principal,
        *,
        composer: MorningDigestComposer,
        saved_routine: ScheduledRoutine | None = None,
        speak: bool = True,
        force_speak: bool = False,
        station_id: str | None = None,
        trigger: RunTrigger = "manual",
        now: datetime | None = None,
        allow_default_station: bool = False,
    ) -> AdHocMorningDigestResult:
        station_override = (
            validate_station_id(station_id)
            if station_id is not None and str(station_id).strip()
            else ""
        )
        saved_station = saved_routine.station_id if saved_routine is not None else ""
        target_station = station_override or saved_station
        # Cross-station privacy isolation: personal spoken content is ONLY allowed when
        # the target station explicitly matches the saved opted-in station.
        effective_allow_personal = bool(
            saved_routine is not None
            and saved_routine.allow_personal_spoken_digest
            and bool(saved_station)
            and target_station == saved_station
        )

        async with self._exec_semaphore:
            started_at = now if now is not None else self.now_utc()
            routine_id = saved_routine.id if saved_routine is not None else None
            effective_routine = ScheduledRoutine(
                id=routine_id or "rt_adhoc_digest",
                user_id=user.user_id,
                name=saved_routine.name if saved_routine is not None else "Morning Digest (on-demand)",
                kind="morning_digest",
                prompt="",
                schedule_type=saved_routine.schedule_type if saved_routine is not None else "once",
                schedule_value=saved_routine.schedule_value if saved_routine is not None else "",
                timezone=saved_routine.timezone if saved_routine is not None else DEFAULT_TIMEZONE,
                status=saved_routine.status if saved_routine is not None else "active",
                next_run_at=saved_routine.next_run_at if saved_routine is not None else "",
                last_run_at=saved_routine.last_run_at if saved_routine is not None else "",
                station_id=target_station,
                allow_personal_spoken_digest=effective_allow_personal,
                metadata=dict(saved_routine.metadata) if saved_routine is not None else {},
            )
            composed = await composer.compose(effective_routine, user, now=started_at)
            finished_at = started_at if now is not None else self.now_utc()

            delivery = SpokenDeliveryResult()
            if speak and composed.spoken_text:
                delivery = await self._deliver_spoken_output(
                    candidate_speech=composed.spoken_text,
                    station_id=target_station,
                    timezone_name=effective_routine.timezone,
                    now=finished_at,
                    force_speak=force_speak,
                    privacy_scope=composed.privacy_scope,
                    metadata={
                        "routine_id": routine_id or "adhoc",
                        "routine_kind": "morning_digest",
                        "trigger": trigger,
                        "target_user_id": user.user_id,
                    },
                    allow_default_station=allow_default_station,
                )

            run_status: RunStatus = (
                "suppressed_quiet_hours" if delivery.suppressed_quiet_hours else "completed"
            )
            receipt_outcome: ReceiptOutcome = (
                "suppressed_quiet_hours"
                if delivery.suppressed_quiet_hours
                else ("spoken" if delivery.spoken_text else "executed")
            )

            run_log: RoutineRunLog | None = None
            if saved_routine is not None:
                await self.routine_store.record_execution_result(
                    saved_routine.id,
                    last_run_at=finished_at,
                )
                run_log = await self.routine_store.append_run_log(
                    routine_id=saved_routine.id,
                    user_id=saved_routine.user_id,
                    trigger=trigger,
                    started_at=started_at,
                    finished_at=finished_at,
                    status=run_status,
                    output_preview=composed.spoken_text or composed.full_output,
                    full_output=composed.full_output,
                    spoken_text=delivery.spoken_text,
                )

            run_session_id = f"routine:{routine_id or 'adhoc'}:{uuid4().hex[:8]}"
            await self.receipt_ledger.append_receipt(
                receipt_type="agent.tool_call.v1",
                user_id=user.user_id,
                session_id=run_session_id,
                tool_name="scheduled_routine:morning_digest",
                risk_tier="low",
                outcome=receipt_outcome,
                args_obj={
                    "routine_id": routine_id,
                    "kind": "morning_digest",
                    "trigger": trigger,
                    "speak": speak,
                    "force_speak": force_speak,
                    "station_id": target_station,
                },
                result_obj={
                    "run_log_id": run_log.id if run_log is not None else None,
                    "status": run_status,
                    "spoken": bool(delivery.spoken_text),
                    "playback_queued": delivery.playback_queued,
                    "privacy_scope": composed.privacy_scope,
                },
                metadata={
                    "routine_id": routine_id,
                    "run_log_id": run_log.id if run_log is not None else None,
                    "trigger": trigger,
                    "station_id": delivery.station_id or target_station or None,
                    "privacy_scope": composed.privacy_scope,
                    "included_news": composed.included_news,
                    "included_personal_spoken": composed.included_personal_spoken,
                },
            )

            returned_spoken = (
                ""
                if delivery.suppressed_quiet_hours
                else (delivery.spoken_text or composed.spoken_text)
            )
            return AdHocMorningDigestResult(
                status=run_status,
                routine_id=routine_id,
                run_log=run_log,
                full_output=composed.full_output,
                spoken_text=returned_spoken,
                privacy_scope=composed.privacy_scope,
                playback_queued=delivery.playback_queued,
                station_id=delivery.station_id if delivery.playback_queued else "",
                playback_item=delivery.playback_item,
                included_news=composed.included_news,
            )

    async def _run_single_routine(
        self,
        routine: ScheduledRoutine,
        *,
        trigger: RunTrigger,
        now: datetime,
        explicit_now: bool,
        force_speak: bool,
    ) -> RoutineRunLog:
        async with self._exec_semaphore:
            started_at = now
            run_session_id = f"routine:{routine.id}:{uuid4().hex[:8]}"
            principal = Principal.from_user_id(routine.user_id)
            handler = self._handlers.get(routine.kind)

            if handler is None:
                exec_result = RoutineExecutionResult(
                    full_output="",
                    status="error",
                    error=f"No handler registered for routine kind '{routine.kind}'",
                )
            else:
                ctx = RoutineExecutionContext(
                    routine=routine,
                    principal=principal,
                    session_id=run_session_id,
                    trigger=trigger,
                    now=started_at,
                    force_speak=force_speak,
                    scheduler=self,
                )
                try:
                    exec_result = await handler(ctx)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Scheduled Routine '%s' raised error: %s", routine.id, exc)
                    exec_result = RoutineExecutionResult(
                        full_output="",
                        status="error",
                        error=str(exc),
                    )

            finished_at = started_at if explicit_now else self.now_utc()
            run_status: RunStatus = exec_result.status
            spoken_text = ""
            receipt_outcome: ReceiptOutcome

            if run_status == "blocked_approval":
                receipt_outcome = "pending_approval"
            elif run_status == "error":
                receipt_outcome = "error"
            else:
                receipt_outcome = "executed"
                delivery = await self._deliver_spoken_output(
                    candidate_speech=exec_result.spoken_candidate,
                    station_id=routine.station_id,
                    timezone_name=routine.timezone,
                    now=finished_at,
                    force_speak=force_speak,
                    privacy_scope=exec_result.privacy_scope,
                    metadata={
                        "routine_id": routine.id,
                        "routine_kind": routine.kind,
                        "trigger": trigger,
                        "target_user_id": routine.user_id,
                    },
                )
                if delivery.suppressed_quiet_hours:
                    run_status = "suppressed_quiet_hours"
                    receipt_outcome = "suppressed_quiet_hours"
                    spoken_text = ""
                elif delivery.spoken_text:
                    spoken_text = delivery.spoken_text
                    receipt_outcome = "spoken"

            # Advance schedule / transition one-time routines after scheduled triggers
            if trigger == "scheduled":
                if routine.schedule_type == "once":
                    new_status: RoutineStatus | None = "completed"
                    next_run: datetime | None = None
                else:
                    new_status = None
                    next_run = compute_next_run(
                        routine.schedule_type,
                        routine.schedule_value,
                        routine.timezone,
                        after=max(started_at, finished_at),
                    )
                await self.routine_store.record_execution_result(
                    routine.id,
                    last_run_at=finished_at,
                    next_run_at=next_run,
                    new_status=new_status,
                )
            else:
                await self.routine_store.record_execution_result(
                    routine.id,
                    last_run_at=finished_at,
                )

            run_log = await self.routine_store.append_run_log(
                routine_id=routine.id,
                user_id=routine.user_id,
                trigger=trigger,
                started_at=started_at,
                finished_at=finished_at,
                status=run_status,
                output_preview=exec_result.output_preview or exec_result.full_output,
                full_output=exec_result.full_output,
                spoken_text=spoken_text,
                error=exec_result.error,
            )

            receipt_meta: dict[str, Any] = {
                "routine_id": routine.id,
                "routine_name": routine.name,
                "routine_kind": routine.kind,
                "run_log_id": run_log.id,
                "trigger": trigger,
                "station_id": routine.station_id or None,
                "privacy_scope": exec_result.privacy_scope,
                **exec_result.metadata,
            }
            await self.receipt_ledger.append_receipt(
                receipt_type="agent.tool_call.v1",
                user_id=routine.user_id,
                session_id=run_session_id,
                tool_name=f"scheduled_routine:{routine.kind}",
                risk_tier="high" if run_status == "blocked_approval" else "low",
                outcome=receipt_outcome,
                args_obj={
                    "routine_id": routine.id,
                    "kind": routine.kind,
                    "trigger": trigger,
                    "schedule_type": routine.schedule_type,
                    "schedule_value": routine.schedule_value,
                    "timezone": routine.timezone,
                    "station_id": routine.station_id,
                },
                result_obj={
                    "run_log_id": run_log.id,
                    "status": run_status,
                    "output_preview": run_log.output_preview,
                    "spoken": bool(spoken_text),
                    "blocked_approval_id": exec_result.blocked_approval_id,
                    "blocked_tool_name": exec_result.blocked_tool_name,
                    "error": exec_result.error,
                },
                metadata=receipt_meta,
            )
            return run_log

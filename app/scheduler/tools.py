from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Annotated, Any, Literal

from agent_framework import tool
from pydantic import Field

from app.core.config import Settings
from app.scheduler.cron import DEFAULT_TIMEZONE, validate_timezone
from app.scheduler.digest import MorningDigestComposer
from app.scheduler.store import RoutineStore, ScheduledRoutine
from app.security.access_policy import Principal
from app.tools.notes_files import truncate_tool_output
from app.voice_station.proactive import (
    get_proactive_announcement_settings,
    is_within_quiet_hours,
)
from app.voice_station.shared_room import SHARED_ROOM_USER_ID
from app.voice_station.store import validate_station_id

if TYPE_CHECKING:
    from app.scheduler.runner import RoutineScheduler

SCHEDULER_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "schedule_routine",
        "list_scheduled_routines",
        "pause_scheduled_routine",
        "resume_scheduled_routine",
        "cancel_scheduled_routine",
        "run_morning_digest_now",
    }
)


def _stamp_risk_tier(fn_tool: Any, risk_tier: Literal["low", "medium", "high"]) -> Any:
    extra = getattr(fn_tool, "additional_properties", None)
    if isinstance(extra, dict):
        extra["risk_tier"] = risk_tier
    else:
        try:
            fn_tool.additional_properties = {"risk_tier": risk_tier}
        except Exception:  # noqa: BLE001
            pass
    return fn_tool


def build_scheduler_tools(
    user: Principal,
    settings: Settings,
    *,
    routine_store: RoutineStore | None = None,
    routine_scheduler: RoutineScheduler | None = None,
    morning_digest_composer: MorningDigestComposer | None = None,
) -> list[Any]:
    if user.user_id == SHARED_ROOM_USER_ID:
        raise PermissionError("Scheduled Routine tools are not available in Shared Room mode.")

    bound_uid = user.user_id
    db_path = settings.data_dir / "ai_agent.db"
    store = routine_store or RoutineStore(db_path)

    async def _require_owned_routine(routine_id: str) -> ScheduledRoutine | None:
        clean_id = str(routine_id or "").strip()
        if not clean_id:
            raise ValueError("Tham số 'routine_id' không được để trống.")
        existing = await store.get_routine(clean_id)
        if existing is None:
            return None
        if existing.user_id != bound_uid:
            raise PermissionError(
                f"User '{bound_uid}' cannot access Scheduled Routine '{clean_id}' owned by another User."
            )
        return existing

    @tool(
        description=(
            "Tạo mới một Scheduled Routine tự động theo lịch ('cron', 'interval', hoặc 'once') "
            "cho người dùng hiện tại, hỗ trợ loại 'prompt' hoặc 'morning_digest'."
        )
    )
    async def schedule_routine(
        name: Annotated[
            str,
            Field(description="Tên ngắn gọn của Scheduled Routine (ví dụ: 'Bản tin buổi sáng')"),
        ],
        schedule_type: Annotated[
            Literal["cron", "interval", "once"],
            Field(description="Kiểu lịch: 'cron' (5 trường), 'interval' (số giây >= 60), hoặc 'once' (ISO-8601)"),
        ],
        schedule_value: Annotated[
            str,
            Field(description="Giá trị lịch (ví dụ '0 7 * * *', '3600', hoặc '2026-12-22T07:30:00+07:00')"),
        ],
        kind: Annotated[
            Literal["prompt", "morning_digest"],
            Field(description="Loại routine: 'prompt' hoặc 'morning_digest'"),
        ] = "prompt",
        prompt: Annotated[
            str,
            Field(description="Nội dung chỉ dẫn cần thực thi (bắt buộc khi kind='prompt')"),
        ] = "",
        timezone: Annotated[
            str,
            Field(description="Múi giờ IANA (mặc định 'Asia/Ho_Chi_Minh')"),
        ] = DEFAULT_TIMEZONE,
        station_id: Annotated[
            str,
            Field(description="Mã Voice Station đích để phát loa (tùy chọn, để trống nếu không phát âm thanh)"),
        ] = "",
        allow_personal_spoken_digest: Annotated[
            bool,
            Field(
                description=(
                    "Cho phép đọc Task và Home Briefing cá nhân qua Voice Station "
                    "(mặc định False để bảo vệ quyền riêng tư ở không gian chung)"
                )
            ),
        ] = False,
        include_news: Annotated[
            bool,
            Field(description="Kèm tin tức công khai qua SearXNG trong Morning Digest (tùy chọn)"),
        ] = False,
        news_query: Annotated[
            str,
            Field(description="Từ khóa tin tức công khai cố định khi include_news=True (tùy chọn)"),
        ] = "",
    ) -> str:
        metadata: dict[str, Any] = {}
        if include_news:
            metadata["include_news"] = True
            if news_query.strip():
                metadata["news_query"] = news_query.strip()[:120]
        created = await store.create_routine(
            user_id=bound_uid,
            name=name,
            kind=kind,
            prompt=prompt,
            schedule_type=schedule_type,
            schedule_value=schedule_value,
            timezone_name=timezone,
            station_id=station_id,
            allow_personal_spoken_digest=bool(allow_personal_spoken_digest),
            metadata=metadata,
        )
        station_note = f", Voice Station: {created.station_id}" if created.station_id else ""
        privacy_note = (
            " (đã bật đọc thông tin cá nhân qua loa)"
            if created.allow_personal_spoken_digest
            else " (chỉ đọc thông tin chung qua loa)"
        )
        return (
            f"Đã tạo Scheduled Routine '{created.name}' (id={created.id}, kind={created.kind}, "
            f"lịch={created.schedule_type}:{created.schedule_value} [{created.timezone}], "
            f"lần chạy kế tiếp UTC={created.next_run_at}{station_note}){privacy_note}."
        )

    @tool(description="Liệt kê các Scheduled Routine thuộc về người dùng hiện tại.")
    async def list_scheduled_routines(
        status: Annotated[
            str,
            Field(description="Lọc theo trạng thái ('active', 'paused', 'completed') — để trống để xem tất cả"),
        ] = "",
        kind: Annotated[
            str,
            Field(description="Lọc theo loại ('prompt', 'morning_digest') — để trống để xem tất cả"),
        ] = "",
    ) -> str:
        routines = await store.list_routines(
            user=user,
            user_id=bound_uid,
            status=status.strip() or None,
            kind=kind.strip() or None,
        )
        if not routines:
            return "Hiện chưa có Scheduled Routine nào."
        lines = [
            f"- {r.id} | {r.name} | kind={r.kind} | status={r.status} "
            f"| {r.schedule_type}:{r.schedule_value} ({r.timezone}) "
            f"| next={r.next_run_at or 'none'}"
            + (f" | station={r.station_id}" if r.station_id else "")
            + (
                " | personal_spoken=on"
                if r.allow_personal_spoken_digest
                else " | personal_spoken=off"
            )
            for r in routines
        ]
        return truncate_tool_output("\n".join(lines), limit=settings.max_tool_output_chars)

    @tool(description="Tạm dừng một Scheduled Routine thuộc về người dùng hiện tại.")
    async def pause_scheduled_routine(
        routine_id: Annotated[
            str,
            Field(description="Mã routine_id cần tạm dừng"),
        ],
    ) -> str:
        existing = await _require_owned_routine(routine_id)
        if existing is None:
            return f"Không tìm thấy Scheduled Routine '{routine_id}'."
        updated = await store.set_status(existing.id, "paused", user=user)
        return f"Đã tạm dừng Scheduled Routine '{updated.name}' (id={updated.id})."

    @tool(description="Kích hoạt lại một Scheduled Routine đang tạm dừng của người dùng hiện tại.")
    async def resume_scheduled_routine(
        routine_id: Annotated[
            str,
            Field(description="Mã routine_id cần tiếp tục chạy"),
        ],
    ) -> str:
        existing = await _require_owned_routine(routine_id)
        if existing is None:
            return f"Không tìm thấy Scheduled Routine '{routine_id}'."
        updated = await store.set_status(existing.id, "active", user=user)
        return (
            f"Đã kích hoạt lại Scheduled Routine '{updated.name}' (id={updated.id}, "
            f"lần chạy kế tiếp UTC={updated.next_run_at})."
        )

    @tool(description="Hủy và xóa vĩnh viễn một Scheduled Routine thuộc về người dùng hiện tại.")
    async def cancel_scheduled_routine(
        routine_id: Annotated[
            str,
            Field(description="Mã routine_id cần hủy/xóa"),
        ],
    ) -> str:
        existing = await _require_owned_routine(routine_id)
        if existing is None:
            return f"Không tìm thấy Scheduled Routine '{routine_id}'."
        await store.delete_routine(existing.id, user=user)
        return f"Đã hủy Scheduled Routine '{existing.name}' (id={existing.id})."

    @tool(
        description=(
            "Chạy ngay Morning Digest cho người dùng hiện tại (theo routine_id có sẵn hoặc tạo bản tổng hợp tức thời), "
            "tùy chọn phát qua Voice Station."
        )
    )
    async def run_morning_digest_now(
        routine_id: Annotated[
            str,
            Field(description="Mã routine_id loại morning_digest có sẵn (tùy chọn)"),
        ] = "",
        station_id: Annotated[
            str,
            Field(description="Mã Voice Station để phát bản tin tức thời khi chưa có routine lưu sẵn (tùy chọn)"),
        ] = "",
        force_speak: Annotated[
            bool,
            Field(description="Bỏ qua khung giờ yên tĩnh (Quiet Hours) cho lượt chạy thủ công này (mặc định True)"),
        ] = True,
    ) -> str:
        clean_rid = str(routine_id or "").strip()
        target_routine: ScheduledRoutine | None = None
        if clean_rid:
            target_routine = await _require_owned_routine(clean_rid)
            if target_routine is None:
                return f"Không tìm thấy Scheduled Routine '{clean_rid}'."
            if target_routine.kind != "morning_digest":
                raise ValueError(
                    f"Scheduled Routine '{clean_rid}' có loại '{target_routine.kind}', không phải 'morning_digest'."
                )
        else:
            existing_digests = await store.list_routines(
                user=user,
                user_id=bound_uid,
                kind="morning_digest",
            )
            if existing_digests:
                active_first = [r for r in existing_digests if r.status == "active"]
                target_routine = active_first[0] if active_first else existing_digests[0]

        if target_routine is not None and routine_scheduler is not None:
            log = await routine_scheduler.run_routine_now(
                target_routine.id,
                user=user,
                trigger="manual",
                force_speak=bool(force_speak),
            )
            note = ""
            if log.status == "suppressed_quiet_hours":
                note = "\n\n(Âm thanh trên Voice Station bị tạm hoãn do đang trong khung giờ yên tĩnh.)"
            elif log.spoken_text and target_routine.station_id:
                note = f"\n\n(Đã gửi bản đọc tới Voice Station '{target_routine.station_id}'.)"
            return truncate_tool_output(
                f"{log.full_output}{note}".strip(),
                limit=settings.max_tool_output_chars,
            )

        # Ad-hoc on-demand Morning Digest when no saved morning_digest routine exists yet
        clean_station = validate_station_id(station_id) if str(station_id or "").strip() else ""
        composer = morning_digest_composer or MorningDigestComposer(settings=settings, db_path=db_path)
        now_utc = (
            routine_scheduler.now_utc()
            if routine_scheduler is not None
            else datetime.now(timezone.utc)
        )
        ephemeral = ScheduledRoutine(
            id="rt_adhoc_digest",
            user_id=bound_uid,
            name="Morning Digest (on-demand)",
            kind="morning_digest",
            prompt="",
            schedule_type="once",
            schedule_value="",
            timezone=DEFAULT_TIMEZONE,
            status="active",
            next_run_at="",
            last_run_at="",
            station_id=clean_station,
            allow_personal_spoken_digest=False,
            metadata={},
        )
        composed = await composer.compose(ephemeral, user, now=now_utc)
        note = ""
        if clean_station and routine_scheduler is not None and routine_scheduler.voice_station_hub is not None:
            proactive_cfg = await get_proactive_announcement_settings(db_path)
            local_now = now_utc.astimezone(validate_timezone(DEFAULT_TIMEZONE))
            quiet_blocked = not force_speak and is_within_quiet_hours(
                local_now,
                proactive_cfg.quiet_hours_start,
                proactive_cfg.quiet_hours_end,
            )
            if quiet_blocked:
                note = "\n\n(Âm thanh trên Voice Station bị tạm hoãn do đang trong khung giờ yên tĩnh.)"
            else:
                routine_scheduler.voice_station_hub.enqueue_playback(
                    clean_station,
                    composed.spoken_text,
                    kind="proactive_announcement",
                    privacy_scope=composed.privacy_scope,
                    metadata={
                        "routine_id": "adhoc",
                        "routine_kind": "morning_digest",
                        "trigger": "manual",
                        "target_user_id": bound_uid,
                    },
                )
                note = f"\n\n(Đã gửi bản đọc tới Voice Station '{clean_station}'.)"
        return truncate_tool_output(
            f"{composed.full_output}{note}".strip(),
            limit=settings.max_tool_output_chars,
        )

    return [
        _stamp_risk_tier(schedule_routine, "medium"),
        _stamp_risk_tier(list_scheduled_routines, "low"),
        _stamp_risk_tier(pause_scheduled_routine, "medium"),
        _stamp_risk_tier(resume_scheduled_routine, "medium"),
        _stamp_risk_tier(cancel_scheduled_routine, "medium"),
        _stamp_risk_tier(run_morning_digest_now, "medium"),
    ]

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ScheduleType = Literal["cron", "interval", "once"]
VALID_SCHEDULE_TYPES: frozenset[str] = frozenset({"cron", "interval", "once"})

DEFAULT_TIMEZONE = "Asia/Ho_Chi_Minh"
MIN_INTERVAL_SECONDS = 60
MAX_INTERVAL_SECONDS = 365 * 24 * 3600

# Maximum possible calendar day per month (1..12), accounting for leap years in Feb.
_MAX_DAY_BY_MONTH: tuple[int, ...] = (0, 31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)
_MAX_CRON_SEARCH_YEARS = 8


def format_utc_iso(dt: datetime) -> str:
    """Format a datetime as second-precision UTC ISO-8601 ('YYYY-MM-DDTHH:MM:SSZ')."""
    if dt.tzinfo is None:
        utc_dt = dt.replace(tzinfo=timezone.utc)
    else:
        utc_dt = dt.astimezone(timezone.utc)
    return utc_dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_utc_iso(raw: str) -> datetime:
    text = str(raw or "").strip()
    if not text:
        raise ValueError("Timestamp must not be empty")
    normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError(f"Invalid ISO-8601 timestamp '{raw}'") from exc
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def validate_timezone(tz_name: str) -> ZoneInfo:
    clean = str(tz_name or "").strip()
    if not clean or len(clean) > 64:
        raise ValueError(f"Invalid timezone '{tz_name}'")
    try:
        return ZoneInfo(clean)
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise ValueError(f"Unknown IANA timezone '{tz_name}'") from exc


def _parse_int_strict(token: str, field_name: str) -> int:
    if not token or not token.isdigit():
        raise ValueError(f"Invalid {field_name} value '{token}'")
    return int(token)


def _parse_cron_field(
    raw_field: str,
    *,
    min_val: int,
    max_val: int,
    field_name: str,
    normalize_seven_to_zero: bool = False,
) -> tuple[frozenset[int], bool]:
    text = raw_field.strip()
    if not text:
        raise ValueError(f"Empty cron {field_name} field")

    is_wildcard = text == "*"
    values: set[int] = set()
    for part in text.split(","):
        if not part:
            raise ValueError(f"Empty list item in cron {field_name} field '{raw_field}'")
        step = 1
        base = part
        if "/" in part:
            pieces = part.split("/")
            if len(pieces) != 2:
                raise ValueError(f"Invalid step syntax '{part}' in cron {field_name}")
            base, step_raw = pieces
            step = _parse_int_strict(step_raw, f"{field_name} step")
            if step <= 0:
                raise ValueError(f"Cron {field_name} step must be >= 1, got '{step_raw}'")

        if base == "*":
            start, end = min_val, max_val
        elif "-" in base:
            bounds = base.split("-")
            if len(bounds) != 2:
                raise ValueError(f"Invalid range '{base}' in cron {field_name}")
            start = _parse_int_strict(bounds[0], field_name)
            end = _parse_int_strict(bounds[1], field_name)
            if start < min_val or end > max_val or start > end:
                raise ValueError(
                    f"Cron {field_name} range '{base}' out of bounds ({min_val}..{max_val})"
                )
        else:
            start = _parse_int_strict(base, field_name)
            if start < min_val or start > max_val:
                raise ValueError(
                    f"Cron {field_name} value '{start}' out of bounds ({min_val}..{max_val})"
                )
            if "/" in part:
                end = max_val
            else:
                end = start

        for num in range(start, end + 1, step):
            values.add(0 if (normalize_seven_to_zero and num == 7) else num)

    if not values:
        raise ValueError(f"Cron {field_name} field '{raw_field}' matched no values")
    return frozenset(values), is_wildcard


@dataclass(frozen=True, slots=True)
class CronSchedule:
    expression: str
    minutes: frozenset[int]
    hours: frozenset[int]
    doms: frozenset[int]
    months: frozenset[int]
    dows: frozenset[int]
    dom_wildcard: bool
    dow_wildcard: bool

    def matches_day(self, year: int, month: int, day: int) -> bool:
        cron_dow = (datetime(year, month, day).weekday() + 1) % 7
        dom_ok = day in self.doms
        dow_ok = cron_dow in self.dows
        if self.dom_wildcard and self.dow_wildcard:
            return True
        if self.dom_wildcard:
            return dow_ok
        if self.dow_wildcard:
            return dom_ok
        return dom_ok or dow_ok


def parse_cron_expression(expr: str) -> CronSchedule:
    parts = str(expr or "").strip().split()
    if len(parts) != 5:
        raise ValueError(
            f"Invalid cron expression '{expr}': expected exactly 5 fields (minute hour dom month dow)"
        )
    minutes, _ = _parse_cron_field(parts[0], min_val=0, max_val=59, field_name="minute")
    hours, _ = _parse_cron_field(parts[1], min_val=0, max_val=23, field_name="hour")
    doms, dom_wildcard = _parse_cron_field(parts[2], min_val=1, max_val=31, field_name="dom")
    months, _ = _parse_cron_field(parts[3], min_val=1, max_val=12, field_name="month")
    dows, dow_wildcard = _parse_cron_field(
        parts[4],
        min_val=0,
        max_val=7,
        field_name="dow",
        normalize_seven_to_zero=True,
    )

    if not dom_wildcard and dow_wildcard:
        if not any(day <= _MAX_DAY_BY_MONTH[m] for m in months for day in doms):
            raise ValueError(
                f"Invalid cron expression '{expr}': no matching calendar date exists"
            )

    return CronSchedule(
        expression=" ".join(parts),
        minutes=minutes,
        hours=hours,
        doms=doms,
        months=months,
        dows=dows,
        dom_wildcard=dom_wildcard,
        dow_wildcard=dow_wildcard,
    )


def _parse_interval_seconds(raw_value: str) -> int:
    text = str(raw_value or "").strip()
    if not text or not text.isdigit():
        raise ValueError(
            f"Invalid interval '{raw_value}': expected integer seconds between "
            f"{MIN_INTERVAL_SECONDS} and {MAX_INTERVAL_SECONDS}"
        )
    seconds = int(text)
    if seconds < MIN_INTERVAL_SECONDS or seconds > MAX_INTERVAL_SECONDS:
        raise ValueError(
            f"Interval '{seconds}' out of bounds: must be between "
            f"{MIN_INTERVAL_SECONDS} and {MAX_INTERVAL_SECONDS} seconds"
        )
    return seconds


def _parse_once_timestamp(raw_value: str, tz: ZoneInfo) -> datetime:
    text = str(raw_value or "").strip()
    if not text or "T" not in text and " " not in text:
        raise ValueError(f"Invalid 'once' schedule timestamp '{raw_value}': expected ISO-8601 datetime")
    normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError(f"Invalid 'once' schedule timestamp '{raw_value}'") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(timezone.utc).replace(microsecond=0)


def validate_schedule(
    schedule_type: str,
    schedule_value: str,
    timezone_name: str = DEFAULT_TIMEZONE,
) -> tuple[ScheduleType, str, str]:
    clean_type = str(schedule_type or "").strip().lower()
    if clean_type not in VALID_SCHEDULE_TYPES:
        allowed = ", ".join(sorted(VALID_SCHEDULE_TYPES))
        raise ValueError(f"Invalid schedule_type '{schedule_type}': expected one of {allowed}")

    clean_tz_name = str(timezone_name or DEFAULT_TIMEZONE).strip() or DEFAULT_TIMEZONE
    tz = validate_timezone(clean_tz_name)

    if clean_type == "cron":
        parsed = parse_cron_expression(schedule_value)
        return "cron", parsed.expression, clean_tz_name
    if clean_type == "interval":
        secs = _parse_interval_seconds(schedule_value)
        return "interval", str(secs), clean_tz_name
    dt_utc = _parse_once_timestamp(schedule_value, tz)
    return "once", format_utc_iso(dt_utc), clean_tz_name


def compute_next_run(
    schedule_type: str,
    schedule_value: str,
    timezone_name: str = DEFAULT_TIMEZONE,
    *,
    after: datetime | None = None,
) -> datetime:
    """Compute the next UTC execution timestamp for a cron, interval, or once schedule."""
    clean_type, normalized_value, clean_tz_name = validate_schedule(
        schedule_type,
        schedule_value,
        timezone_name,
    )
    tz = validate_timezone(clean_tz_name)

    base_utc = (
        datetime.now(timezone.utc)
        if after is None
        else (after.replace(tzinfo=timezone.utc) if after.tzinfo is None else after.astimezone(timezone.utc))
    )

    if clean_type == "once":
        return parse_utc_iso(normalized_value)

    if clean_type == "interval":
        seconds = int(normalized_value)
        return (base_utc + timedelta(seconds=seconds)).replace(microsecond=0)

    schedule = parse_cron_expression(normalized_value)
    local_start = base_utc.astimezone(tz).replace(second=0, microsecond=0) + timedelta(minutes=1)
    max_year = local_start.year + _MAX_CRON_SEARCH_YEARS

    sorted_months = sorted(schedule.months)
    sorted_hours = sorted(schedule.hours)
    sorted_minutes = sorted(schedule.minutes)

    year = local_start.year
    month = local_start.month
    day = local_start.day
    hour = local_start.hour
    minute = local_start.minute

    while year <= max_year:
        if month not in schedule.months:
            next_months = [m for m in sorted_months if m > month]
            if next_months:
                month = next_months[0]
            else:
                year += 1
                month = sorted_months[0]
            day, hour, minute = 1, sorted_hours[0], sorted_minutes[0]
            continue

        days_in_month = calendar.monthrange(year, month)[1]
        if day > days_in_month:
            month += 1
            if month > 12:
                year += 1
                month = 1
            day, hour, minute = 1, sorted_hours[0], sorted_minutes[0]
            continue

        if not schedule.matches_day(year, month, day):
            day += 1
            hour, minute = sorted_hours[0], sorted_minutes[0]
            continue

        if hour not in schedule.hours:
            next_hours = [h for h in sorted_hours if h > hour]
            if next_hours:
                hour = next_hours[0]
                minute = sorted_minutes[0]
            else:
                day += 1
                hour, minute = sorted_hours[0], sorted_minutes[0]
            continue

        if minute not in schedule.minutes:
            next_minutes = [m for m in sorted_minutes if m > minute]
            if next_minutes:
                minute = next_minutes[0]
            else:
                hour += 1
                if hour > 23:
                    day += 1
                    hour = sorted_hours[0]
                minute = sorted_minutes[0]
            continue

        candidate_local = datetime(year, month, day, hour, minute, 0, tzinfo=tz)
        candidate_utc = candidate_local.astimezone(timezone.utc)
        # Skip nonexistent wall times during DST spring-forward gaps or <= base_utc
        roundtrip = candidate_utc.astimezone(tz)
        if (
            candidate_utc > base_utc
            and roundtrip.year == year
            and roundtrip.month == month
            and roundtrip.day == day
            and roundtrip.hour == hour
            and roundtrip.minute == minute
        ):
            return candidate_utc.replace(microsecond=0)

        minute += 1
        if minute > 59:
            minute = 0
            hour += 1
            if hour > 23:
                hour = 0
                day += 1

    raise ValueError(f"Cron expression '{schedule_value}' never matches within {_MAX_CRON_SEARCH_YEARS} years")

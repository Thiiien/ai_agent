from __future__ import annotations

import math
import re
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from app.api.deps import get_current_user
from app.api.schemas import WeatherIconKey, WeatherSnapshotResponse
from app.security.access_policy import Principal

router = APIRouter(prefix="/api/v1", tags=["weather"])

OPEN_METEO_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
IP_GEOLOCATION_URL = "https://ipwho.is/"
IP_GEO_CACHE_TTL_SECONDS = 6 * 60 * 60
DEFAULT_FALLBACK_WEATHER_LOCATION: tuple[float, float, str] = (21.03, 105.85, "Hà Nội")
WEATHER_CACHE_TTL_SECONDS = 15 * 60
WEATHER_STALE_MAX_AGE_SECONDS = 60 * 60
WEATHER_CACHE_MAX_ENTRIES = 256
_MAX_LOCATION_CHARS = 120
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")
_WHITESPACE_RE = re.compile(r"\s+")


@dataclass(slots=True)
class _WeatherCacheEntry:
    snapshot: WeatherSnapshotResponse
    fetched_at: float


def _sanitize_location(raw: str | None) -> str:
    if not raw:
        return ""
    cleaned = _CONTROL_CHARS_RE.sub(" ", raw)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    return cleaned[:_MAX_LOCATION_CHARS]


def map_wmo_weather_code(weather_code: int, *, is_day: bool) -> tuple[str, WeatherIconKey]:
    if weather_code == 0:
        return ("Trời quang", "sunny" if is_day else "clear_night")
    if weather_code == 1:
        return ("Ít mây", "sunny" if is_day else "clear_night")
    if weather_code == 2:
        return ("Có mây", "partly_cloudy" if is_day else "partly_cloudy_night")
    if weather_code == 3:
        return ("Nhiều mây", "cloudy")
    if weather_code in (45, 48):
        return ("Sương mù", "fog")
    if weather_code in (51, 53, 55):
        return ("Mưa phùn", "drizzle")
    if weather_code in (56, 57):
        return ("Mưa phùn lạnh", "drizzle")
    if weather_code == 61:
        return ("Mưa nhẹ", "rain")
    if weather_code == 63:
        return ("Mưa vừa", "rain")
    if weather_code == 65:
        return ("Mưa to", "rain")
    if weather_code in (66, 67):
        return ("Mưa lạnh", "rain")
    if weather_code in (71, 73, 75, 77):
        return ("Có tuyết", "snow")
    if weather_code in (80, 81, 82):
        return ("Mưa rào", "rain")
    if weather_code in (85, 86):
        return ("Mưa tuyết", "snow")
    if weather_code == 95:
        return ("Dông bão", "thunderstorm")
    if weather_code in (96, 99):
        return ("Dông kèm mưa đá", "thunderstorm")
    return ("Không xác định", "cloudy")


def _require_finite_float(payload: dict[str, Any], key: str) -> float:
    raw = payload.get(key)
    if raw is None or isinstance(raw, bool):
        raise ValueError(f"Missing or invalid numeric field '{key}'")
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError(f"Non-finite numeric field '{key}'")
    return value


def _get_cache(request: Request) -> OrderedDict[tuple[float, float], _WeatherCacheEntry]:
    cache = getattr(request.app.state, "weather_cache", None)
    if not isinstance(cache, OrderedDict):
        cache = OrderedDict()
        request.app.state.weather_cache = cache
    return cache


def _get_clock(request: Request) -> Callable[[], float]:
    clock = getattr(request.app.state, "weather_clock", None)
    return clock if callable(clock) else time.time


def _format_utc_iso(epoch_seconds: float) -> str:
    return datetime.fromtimestamp(epoch_seconds, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _cached_snapshot_response(
    cache: OrderedDict[tuple[float, float], _WeatherCacheEntry],
    cache_key: tuple[float, float],
    cached_entry: _WeatherCacheEntry,
    clean_location: str,
) -> WeatherSnapshotResponse:
    if cache_key in cache:
        cache.move_to_end(cache_key)
    return cached_entry.snapshot.model_copy(
        update={
            "location_name": clean_location or cached_entry.snapshot.location_name,
            "cached": True,
        }
    )


async def _fetch_open_meteo_snapshot(
    *,
    rounded_lat: float,
    rounded_lon: float,
    location_name: str,
    now_epoch: float,
    transport: httpx.AsyncBaseTransport | None,
) -> WeatherSnapshotResponse:
    params = {
        "latitude": f"{rounded_lat:.2f}",
        "longitude": f"{rounded_lon:.2f}",
        "current": (
            "temperature_2m,relative_humidity_2m,apparent_temperature,"
            "is_day,weather_code,surface_pressure,wind_speed_10m"
        ),
        "wind_speed_unit": "kmh",
        "timezone": "UTC",
    }
    timeout = httpx.Timeout(6.0, connect=3.0)
    async with httpx.AsyncClient(
        timeout=timeout,
        transport=transport,
        follow_redirects=False,
        trust_env=transport is None,
    ) as client:
        response = await client.get(OPEN_METEO_FORECAST_URL, params=params)
        response.raise_for_status()
        data = response.json()

    if not isinstance(data, dict) or not isinstance(data.get("current"), dict):
        raise ValueError("Invalid Open-Meteo response structure")
    current = data["current"]

    temperature_c = round(_require_finite_float(current, "temperature_2m"), 1)
    apparent_temperature_c = round(_require_finite_float(current, "apparent_temperature"), 1)
    humidity_percent = max(0, min(100, int(round(_require_finite_float(current, "relative_humidity_2m")))))
    wind_speed_kmh = round(max(0.0, _require_finite_float(current, "wind_speed_10m")), 1)
    pressure_hpa = round(_require_finite_float(current, "surface_pressure"), 1)
    weather_code = int(_require_finite_float(current, "weather_code"))
    raw_is_day = current.get("is_day")
    if isinstance(raw_is_day, bool):
        is_day = raw_is_day
    elif isinstance(raw_is_day, (int, float)) and math.isfinite(raw_is_day):
        is_day = int(raw_is_day) != 0
    else:
        raise ValueError("Missing or invalid 'is_day' field")

    condition_label, icon_key = map_wmo_weather_code(weather_code, is_day=is_day)
    return WeatherSnapshotResponse(
        temperature_c=temperature_c,
        apparent_temperature_c=apparent_temperature_c,
        humidity_percent=humidity_percent,
        wind_speed_kmh=wind_speed_kmh,
        pressure_hpa=pressure_hpa,
        weather_code=weather_code,
        is_day=is_day,
        condition_label=condition_label,
        icon_key=icon_key,
        location_name=location_name,
        latitude=rounded_lat,
        longitude=rounded_lon,
        updated_at=_format_utc_iso(now_epoch),
        cached=False,
    )


def format_weather_snapshot_summary(snap: WeatherSnapshotResponse) -> str:
    loc = f" tại {snap.location_name}" if snap.location_name else ""
    return (
        f"{snap.temperature_c}°C{loc}, {snap.condition_label}, "
        f"độ ẩm {snap.humidity_percent}%"
    )


async def _resolve_ip_geolocation(
    state: Any,
    *,
    now_epoch: float,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[float, float, str] | None:
    """Best-effort public IP geolocation cached on app.state; returns None on failure."""
    cached = getattr(state, "ip_geo_location", None)
    if (
        isinstance(cached, tuple)
        and len(cached) == 4
        and (now_epoch - float(cached[0])) < IP_GEO_CACHE_TTL_SECONDS
    ):
        return (float(cached[1]), float(cached[2]), str(cached[3]))

    try:
        async with httpx.AsyncClient(
            transport=transport,
            timeout=httpx.Timeout(3.0, connect=2.0),
            follow_redirects=False,
            headers={"Accept": "application/json", "User-Agent": "ai_agent/0.2 (+local-home-node)"},
        ) as client:
            resp = await client.get(IP_GEOLOCATION_URL)
        if resp.status_code >= 400:
            return None
        data = resp.json()
    except (httpx.HTTPError, ValueError, TypeError):
        return None

    if not isinstance(data, dict) or data.get("success") is False:
        return None
    try:
        lat = float(data.get("latitude"))
        lon = float(data.get("longitude"))
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(lat) and math.isfinite(lon) and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    city = _sanitize_location(str(data.get("city") or data.get("region") or ""))
    resolved = (round(lat, 2) + 0.0, round(lon, 2) + 0.0, city)
    state.ip_geo_location = (now_epoch, resolved[0], resolved[1], resolved[2])
    return resolved


async def refresh_latest_weather_summary(state: Any) -> str:
    """Return fresh outdoor weather summary: device cache -> default coords -> IP geolocation -> Hà Nội."""
    cache = getattr(state, "weather_cache", None)
    clock = getattr(state, "weather_clock", None)
    now_epoch = float(clock()) if callable(clock) else time.time()
    transport = getattr(state, "weather_transport", None)

    target_lat: float | None = None
    target_lon: float | None = None
    target_loc = ""
    fallback_summary = ""

    if isinstance(cache, OrderedDict) and cache:
        last_key, entry = next(reversed(cache.items()))
        snap = getattr(entry, "snapshot", None)
        if snap is not None:
            fallback_summary = format_weather_snapshot_summary(snap)
            fetched_at = float(getattr(entry, "fetched_at", 0.0) or 0.0)
            age_seconds = max(0.0, now_epoch - fetched_at)
            if age_seconds < WEATHER_CACHE_TTL_SECONDS:
                return fallback_summary
            if not isinstance(entry, _WeatherCacheEntry) and transport is None:
                return fallback_summary
            target_lat, target_lon = float(last_key[0]), float(last_key[1])
            target_loc = str(getattr(snap, "location_name", "") or "")
    else:
        coords = getattr(state, "weather_default_location", None)
        if isinstance(coords, (tuple, list)) and len(coords) >= 2:
            target_lat = round(float(coords[0]), 2) + 0.0
            target_lon = round(float(coords[1]), 2) + 0.0
            target_loc = _sanitize_location(str(coords[2])) if len(coords) >= 3 else ""
        elif bool(getattr(state, "enable_live_weather_fallback", False)):
            geo = await _resolve_ip_geolocation(state, now_epoch=now_epoch, transport=transport)
            chosen = geo if geo is not None else DEFAULT_FALLBACK_WEATHER_LOCATION
            target_lat, target_lon, target_loc = chosen[0], chosen[1], chosen[2]

    if target_lat is None or target_lon is None:
        return fallback_summary

    try:
        fresh = await _fetch_open_meteo_snapshot(
            rounded_lat=target_lat,
            rounded_lon=target_lon,
            location_name=target_loc,
            now_epoch=now_epoch,
            transport=transport,
        )
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return fallback_summary

    if not isinstance(cache, OrderedDict):
        cache = OrderedDict()
        state.weather_cache = cache
    cache_key = (target_lat, target_lon)
    cache[cache_key] = _WeatherCacheEntry(snapshot=fresh, fetched_at=now_epoch)
    cache.move_to_end(cache_key)
    while len(cache) > WEATHER_CACHE_MAX_ENTRIES:
        cache.popitem(last=False)
    return format_weather_snapshot_summary(fresh)


@router.get("/weather", response_model=WeatherSnapshotResponse)
async def get_local_weather(
    request: Request,
    lat: Annotated[float, Query(ge=-90.0, le=90.0, allow_inf_nan=False)],
    lon: Annotated[float, Query(ge=-180.0, le=180.0, allow_inf_nan=False)],
    location: Annotated[str | None, Query(max_length=256)] = None,
    _user: Principal = Depends(get_current_user),
) -> WeatherSnapshotResponse:
    # Normalize -0.0 to 0.0 so near-zero coordinates share the same ~1 km cache bucket.
    rounded_lat = round(lat, 2) + 0.0
    rounded_lon = round(lon, 2) + 0.0
    cache_key = (rounded_lat, rounded_lon)
    clean_location = _sanitize_location(location)

    cache = _get_cache(request)
    now_epoch = float(_get_clock(request)())
    cached_entry = cache.get(cache_key)

    if cached_entry is not None:
        age_seconds = max(0.0, now_epoch - cached_entry.fetched_at)
        if age_seconds < WEATHER_CACHE_TTL_SECONDS:
            return _cached_snapshot_response(cache, cache_key, cached_entry, clean_location)

    transport = getattr(request.app.state, "weather_transport", None)
    try:
        fresh = await _fetch_open_meteo_snapshot(
            rounded_lat=rounded_lat,
            rounded_lon=rounded_lon,
            location_name=clean_location,
            now_epoch=now_epoch,
            transport=transport,
        )
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        stale_entry = cache.get(cache_key)
        if stale_entry is not None:
            age_seconds = max(0.0, now_epoch - stale_entry.fetched_at)
            if age_seconds <= WEATHER_STALE_MAX_AGE_SECONDS:
                return _cached_snapshot_response(cache, cache_key, stale_entry, clean_location)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Dịch vụ thời tiết tạm thời không khả dụng. Vui lòng thử lại sau.",
        ) from exc

    cache[cache_key] = _WeatherCacheEntry(snapshot=fresh, fetched_at=now_epoch)
    cache.move_to_end(cache_key)
    while len(cache) > WEATHER_CACHE_MAX_ENTRIES:
        cache.popitem(last=False)
    request.app.state.weather_default_location = (rounded_lat, rounded_lon, fresh.location_name)
    return fresh

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from app.api.routes_weather import WEATHER_CACHE_MAX_ENTRIES
from app.core.config import Settings
from app.main import create_app
from tests.test_api_mvp import _MemoryAwareFakeChatClient


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        API_TOKENS="tok_owner:owner,tok_alice:alice",
    )


def _open_meteo_payload(
    *,
    temperature_2m: float = 28.4,
    apparent_temperature: float = 31.2,
    relative_humidity_2m: int = 74,
    wind_speed_10m: float = 12.6,
    surface_pressure: float = 1009.5,
    weather_code: int = 2,
    is_day: int = 1,
) -> dict[str, Any]:
    return {
        "latitude": 21.03,
        "longitude": 105.85,
        "current": {
            "time": "2026-12-17T03:00",
            "temperature_2m": temperature_2m,
            "apparent_temperature": apparent_temperature,
            "relative_humidity_2m": relative_humidity_2m,
            "wind_speed_10m": wind_speed_10m,
            "surface_pressure": surface_pressure,
            "weather_code": weather_code,
            "is_day": is_day,
        },
    }


def test_weather_auth_and_coordinate_validation(tmp_path: Path) -> None:
    upstream_calls = 0

    def _never_called(request: httpx.Request) -> httpx.Response:
        nonlocal upstream_calls
        upstream_calls += 1
        return httpx.Response(200, json=_open_meteo_payload())

    app = create_app(
        settings=_make_settings(tmp_path),
        chat_client=_MemoryAwareFakeChatClient(),
        weather_transport=httpx.MockTransport(_never_called),
    )
    alice_headers = {"Authorization": "Bearer tok_alice"}

    with TestClient(app) as client:
        # Unauthenticated -> 401
        r_unauth = client.get("/api/v1/weather", params={"lat": 21.0285, "lon": 105.8542})
        assert r_unauth.status_code == 401

        # Invalid bearer token -> 401
        r_bad_tok = client.get(
            "/api/v1/weather",
            params={"lat": 21.0285, "lon": 105.8542},
            headers={"Authorization": "Bearer wrong_token"},
        )
        assert r_bad_tok.status_code == 401

        # Invalid coordinates -> 422
        invalid_params = [
            {"lat": "90.1", "lon": "105.8"},
            {"lat": "-90.1", "lon": "105.8"},
            {"lat": "21.0", "lon": "180.1"},
            {"lat": "21.0", "lon": "-180.1"},
            {"lat": "nan", "lon": "105.8"},
            {"lat": "inf", "lon": "105.8"},
            {"lat": "-inf", "lon": "105.8"},
            {"lat": "21.0", "lon": "nan"},
            {"lat": "21.0", "lon": "inf"},
            {"lat": "21.0"},
            {"lon": "105.8"},
        ]
        for params in invalid_params:
            resp = client.get("/api/v1/weather", params=params, headers=alice_headers)
            assert resp.status_code == 422, f"Expected 422 for params={params}, got {resp.status_code}"

    assert upstream_calls == 0


def test_weather_returns_normalized_snapshot_and_sanitizes_location(tmp_path: Path) -> None:
    captured_urls: list[httpx.URL] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured_urls.append(request.url)
        return httpx.Response(200, json=_open_meteo_payload())

    fixed_now = 1797476400.0  # 2026-12-17T03:00:00Z
    app = create_app(
        settings=_make_settings(tmp_path),
        chat_client=_MemoryAwareFakeChatClient(),
        weather_transport=httpx.MockTransport(_handler),
        weather_clock=lambda: fixed_now,
    )
    alice_headers = {"Authorization": "Bearer tok_alice"}

    with TestClient(app) as client:
        resp = client.get(
            "/api/v1/weather",
            params={"lat": 21.0285, "lon": 105.8542, "location": "  Hà\x00  Nội\n\t  "},
            headers=alice_headers,
        )
        assert resp.status_code == 200
        assert resp.json() == {
            "temperature_c": 28.4,
            "apparent_temperature_c": 31.2,
            "humidity_percent": 74,
            "wind_speed_kmh": 12.6,
            "pressure_hpa": 1009.5,
            "weather_code": 2,
            "is_day": True,
            "condition_label": "Có mây",
            "icon_key": "partly_cloudy",
            "location_name": "Hà Nội",
            "latitude": 21.03,
            "longitude": 105.85,
            "updated_at": "2026-12-17T03:00:00Z",
            "cached": False,
        }
        assert len(captured_urls) == 1
        assert captured_urls[0].host == "api.open-meteo.com"
        assert captured_urls[0].params["latitude"] == "21.03"
        assert captured_urls[0].params["longitude"] == "105.85"

        # Omitted location falls back cleanly to ""
        resp_empty_loc = client.get(
            "/api/v1/weather",
            params={"lat": 10.7769, "lon": 106.7009},
            headers=alice_headers,
        )
        assert resp_empty_loc.status_code == 200
        assert resp_empty_loc.json()["location_name"] == ""
        assert resp_empty_loc.json()["cached"] is False

        # Read-only display weather never creates or mutates Session state
        r_sessions = client.get("/api/v1/sessions", headers=alice_headers)
        assert r_sessions.status_code == 200
        assert r_sessions.json() == []


def test_weather_wmo_code_vietnamese_labels_and_icon_keys(tmp_path: Path) -> None:
    cases = [
        (0, 1, "Trời quang", "sunny"),
        (0, 0, "Trời quang", "clear_night"),
        (1, 1, "Ít mây", "sunny"),
        (1, 0, "Ít mây", "clear_night"),
        (2, 1, "Có mây", "partly_cloudy"),
        (2, 0, "Có mây", "partly_cloudy_night"),
        (3, 1, "Nhiều mây", "cloudy"),
        (45, 1, "Sương mù", "fog"),
        (48, 0, "Sương mù", "fog"),
        (51, 1, "Mưa phùn", "drizzle"),
        (56, 0, "Mưa phùn lạnh", "drizzle"),
        (61, 1, "Mưa nhẹ", "rain"),
        (63, 1, "Mưa vừa", "rain"),
        (65, 0, "Mưa to", "rain"),
        (80, 1, "Mưa rào", "rain"),
        (71, 1, "Có tuyết", "snow"),
        (85, 0, "Mưa tuyết", "snow"),
        (95, 1, "Dông bão", "thunderstorm"),
        (96, 0, "Dông kèm mưa đá", "thunderstorm"),
        (999, 1, "Không xác định", "cloudy"),
    ]
    current_case: dict[str, int] = {"weather_code": 0, "is_day": 1}

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=_open_meteo_payload(
                weather_code=current_case["weather_code"],
                is_day=current_case["is_day"],
            ),
        )

    app = create_app(
        settings=_make_settings(tmp_path),
        chat_client=_MemoryAwareFakeChatClient(),
        weather_transport=httpx.MockTransport(_handler),
        weather_clock=lambda: 1797476400.0,
    )
    alice_headers = {"Authorization": "Bearer tok_alice"}

    with TestClient(app) as client:
        for idx, (code, is_day, expected_label, expected_icon) in enumerate(cases):
            current_case["weather_code"] = code
            current_case["is_day"] = is_day
            resp = client.get(
                "/api/v1/weather",
                params={"lat": 10.0 + idx * 0.5, "lon": 105.0},
                headers=alice_headers,
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["weather_code"] == code
            assert body["is_day"] is bool(is_day)
            assert body["condition_label"] == expected_label
            assert body["icon_key"] == expected_icon


def test_weather_15_minute_cache_hit_location_override_expiry_and_lru_bound(
    tmp_path: Path,
) -> None:
    now = [1797476400.0]
    upstream_calls = 0
    temp_value = [27.0]

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal upstream_calls
        upstream_calls += 1
        return httpx.Response(200, json=_open_meteo_payload(temperature_2m=temp_value[0]))

    app = create_app(
        settings=_make_settings(tmp_path),
        chat_client=_MemoryAwareFakeChatClient(),
        weather_transport=httpx.MockTransport(_handler),
        weather_clock=lambda: now[0],
    )
    alice_headers = {"Authorization": "Bearer tok_alice"}

    with TestClient(app) as client:
        # 1. Cold miss
        r1 = client.get(
            "/api/v1/weather",
            params={"lat": 21.0285, "lon": 105.8542, "location": "Ba Đình"},
            headers=alice_headers,
        )
        assert r1.status_code == 200
        assert r1.json()["cached"] is False
        assert r1.json()["temperature_c"] == 27.0
        assert r1.json()["location_name"] == "Ba Đình"
        assert upstream_calls == 1

        # 2. Cache hit within 15 min for coordinates in the same ~1km bucket (21.03, 105.85)
        now[0] += 899.0
        temp_value[0] = 30.0
        r2 = client.get(
            "/api/v1/weather",
            params={"lat": 21.031, "lon": 105.849, "location": "Hoàn Kiếm"},
            headers=alice_headers,
        )
        assert r2.status_code == 200
        assert r2.json()["cached"] is True
        assert r2.json()["temperature_c"] == 27.0
        assert r2.json()["location_name"] == "Hoàn Kiếm"
        assert upstream_calls == 1

        # 2b. Empty/omitted location on cache hit preserves previously cached location_name
        r2_empty = client.get(
            "/api/v1/weather",
            params={"lat": 21.031, "lon": 105.849, "location": "   "},
            headers=alice_headers,
        )
        assert r2_empty.status_code == 200
        assert r2_empty.json()["cached"] is True
        assert r2_empty.json()["location_name"] == "Ba Đình"
        assert upstream_calls == 1

        # 3. Expired after 15 min -> re-fetches upstream
        now[0] += 1.0  # total elapsed = 900.0s
        r3 = client.get(
            "/api/v1/weather",
            params={"lat": 21.0285, "lon": 105.8542, "location": "Hà Nội"},
            headers=alice_headers,
        )
        assert r3.status_code == 200
        assert r3.json()["cached"] is False
        assert r3.json()["temperature_c"] == 30.0
        assert r3.json()["location_name"] == "Hà Nội"
        assert r3.json()["updated_at"] == "2026-12-17T03:15:00Z"
        assert upstream_calls == 2

        # 4. Bounded cache size (256 entries) evicts least-recently-used key
        for i in range(WEATHER_CACHE_MAX_ENTRIES):
            lat_i = round(-60.0 + (i // 20) * 1.0, 2)
            lon_i = round(-120.0 + (i % 20) * 1.0, 2)
            resp = client.get(
                "/api/v1/weather",
                params={"lat": lat_i, "lon": lon_i},
                headers=alice_headers,
            )
            assert resp.status_code == 200

        assert len(app.state.weather_cache) == WEATHER_CACHE_MAX_ENTRIES
        calls_before_evicted = upstream_calls
        r_evicted = client.get(
            "/api/v1/weather",
            params={"lat": 21.0285, "lon": 105.8542},
            headers=alice_headers,
        )
        assert r_evicted.status_code == 200
        assert r_evicted.json()["cached"] is False
        assert upstream_calls == calls_before_evicted + 1


def test_weather_upstream_outage_returns_503_and_serves_recent_stale_cache(
    tmp_path: Path,
) -> None:
    now = [1797476400.0]
    mode = ["timeout"]

    def _handler(request: httpx.Request) -> httpx.Response:
        if mode[0] == "ok":
            return httpx.Response(200, json=_open_meteo_payload(temperature_2m=25.5))
        if mode[0] == "timeout":
            raise httpx.ReadTimeout("upstream timed out", request=request)
        if mode[0] == "http_502":
            return httpx.Response(502, text="Bad Gateway")
        return httpx.Response(200, json={"unexpected": True})

    app = create_app(
        settings=_make_settings(tmp_path),
        chat_client=_MemoryAwareFakeChatClient(),
        weather_transport=httpx.MockTransport(_handler),
        weather_clock=lambda: now[0],
    )
    alice_headers = {"Authorization": "Bearer tok_alice"}

    with TestClient(app) as client:
        # 1. Cold outage -> clean HTTP 503 with Vietnamese message
        for fail_mode in ("timeout", "http_502", "malformed"):
            mode[0] = fail_mode
            resp = client.get(
                "/api/v1/weather",
                params={"lat": 21.03, "lon": 105.85},
                headers=alice_headers,
            )
            assert resp.status_code == 503
            assert "thời tiết" in resp.json()["detail"].lower()

        # 2. Populate cache
        mode[0] = "ok"
        r_ok = client.get(
            "/api/v1/weather",
            params={"lat": 21.03, "lon": 105.85, "location": "Hà Nội"},
            headers=alice_headers,
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["cached"] is False

        # 3. Cache expired (>15m) but within 60m stale window during upstream outage -> stale fallback
        now[0] += 1200.0  # 20 minutes later
        mode[0] = "timeout"
        r_stale = client.get(
            "/api/v1/weather",
            params={"lat": 21.03, "lon": 105.85, "location": "Cầu Giấy"},
            headers=alice_headers,
        )
        assert r_stale.status_code == 200
        assert r_stale.json()["cached"] is True
        assert r_stale.json()["temperature_c"] == 25.5
        assert r_stale.json()["location_name"] == "Cầu Giấy"

        # 4. Beyond 60m stale window during outage -> clean HTTP 503
        now[0] += 2500.0  # total 3700s > 3600s
        r_too_stale = client.get(
            "/api/v1/weather",
            params={"lat": 21.03, "lon": 105.85},
            headers=alice_headers,
        )
        assert r_too_stale.status_code == 503
        assert "thời tiết" in r_too_stale.json()["detail"].lower()

        # Sessions remain completely untouched
        assert client.get("/api/v1/sessions", headers=alice_headers).json() == []


def test_weather_stale_cache_evicted_during_upstream_failure_returns_503(
    tmp_path: Path,
) -> None:
    now = [1797476400.0]
    mode = ["ok"]
    app_ref: list[Any] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        if mode[0] == "ok":
            return httpx.Response(200, json=_open_meteo_payload(temperature_2m=26.0))
        # Simulate concurrent cache eviction while upstream call is in flight
        app_ref[0].state.weather_cache.clear()
        raise httpx.ReadTimeout("upstream timed out", request=request)

    app = create_app(
        settings=_make_settings(tmp_path),
        chat_client=_MemoryAwareFakeChatClient(),
        weather_transport=httpx.MockTransport(_handler),
        weather_clock=lambda: now[0],
    )
    app_ref.append(app)
    alice_headers = {"Authorization": "Bearer tok_alice"}

    with TestClient(app) as client:
        r_ok = client.get(
            "/api/v1/weather",
            params={"lat": 21.03, "lon": 105.85, "location": "Hà Nội"},
            headers=alice_headers,
        )
        assert r_ok.status_code == 200

        # Expire TTL (>15m) but stay within 60m stale window; evict cache mid-request on failure
        now[0] += 1200.0
        mode[0] = "fail"
        r_evicted_fail = client.get(
            "/api/v1/weather",
            params={"lat": 21.03, "lon": 105.85},
            headers=alice_headers,
        )
        assert r_evicted_fail.status_code == 503
        assert "thời tiết" in r_evicted_fail.json()["detail"].lower()

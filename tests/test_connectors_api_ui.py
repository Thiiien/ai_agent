from __future__ import annotations

import base64
import json
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import chromadb
import httpx
from agent_framework.openai import OpenAIChatCompletionClient
from fastapi.testclient import TestClient
from openai import AsyncOpenAI

from app.connectors.google_oauth import (
    GOOGLE_CALENDAR_SCOPE,
    GOOGLE_GMAIL_READONLY_SCOPE,
    GOOGLE_TASKS_SCOPE,
    derive_pkce_challenge,
)
from app.core.config import Settings
from app.main import create_app


async def _const_embed(texts: list[str]) -> list[list[float]]:
    return [[0.1, 0.2, 0.3] for _ in texts]


def _build_stub_chat_client() -> OpenAIChatCompletionClient:
    def _handler(request: httpx.Request) -> httpx.Response:
        _ = request
        return httpx.Response(
            200,
            json={
                "id": "c-conn-api",
                "object": "chat.completion",
                "created": 1700000900,
                "model": "ai-agent-llm",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "OK"},
                    }
                ],
            },
        )

    oa = AsyncOpenAI(
        base_url="http://localhost:11434/v1",
        api_key="local",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(_handler)),
    )
    return OpenAIChatCompletionClient(model="ai-agent-llm", async_client=oa)


def _fake_id_token(email: str) -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"none"}').decode("ascii").rstrip("=")
    payload = base64.urlsafe_b64encode(
        json.dumps({"email": email}).encode("utf-8")
    ).decode("ascii").rstrip("=")
    return f"{header}.{payload}.sig"


def _create_test_app(
    tmp_path: Path,
    *,
    google_transport: httpx.AsyncBaseTransport | None = None,
    extra_settings: dict[str, Any] | None = None,
) -> Any:
    data_dir = tmp_path / "data"
    sandbox_dir = data_dir / "workspace_sandbox"
    uploads_dir = data_dir / "knowledge_uploads"
    settings_kwargs: dict[str, Any] = {
        "_env_file": None,
        "data_dir": data_dir,
        "sandbox_dir": sandbox_dir,
        "ALLOWED_INGEST_DIRS": str(uploads_dir),
        "backend_port": 8001,
    }
    if extra_settings:
        settings_kwargs.update(extra_settings)
    settings = Settings(**settings_kwargs)
    return create_app(
        settings=settings,
        chat_client=_build_stub_chat_client(),
        chroma_client=chromadb.EphemeralClient(),
        embed_fn=_const_embed,
        google_transport=google_transport,
        enable_scheduler=False,
    )


def _bootstrap_owner_and_alice(client: TestClient) -> tuple[dict[str, str], dict[str, str]]:
    owner_token = client.post("/api/v1/owner/auth/setup", json={}).json()["token"]
    owner_headers = {"Authorization": f"Bearer {owner_token}"}
    alice_res = client.post(
        "/api/v1/owner/users",
        headers=owner_headers,
        json={"user_id": "alice", "display_name": "Alice"},
    )
    assert alice_res.status_code == 201
    alice_headers = {"Authorization": f"Bearer {alice_res.json()['token']}"}
    return owner_headers, alice_headers


def test_connectors_endpoints_enforce_owner_only_auth(tmp_path: Path) -> None:
    app = _create_test_app(tmp_path)

    with TestClient(app) as client:
        owner_headers, alice_headers = _bootstrap_owner_and_alice(client)

        endpoints = [
            ("GET", "/api/v1/owner/connectors/google/status", None),
            (
                "PUT",
                "/api/v1/owner/connectors/google/config",
                {"client_id": "cid-1234567890.apps.googleusercontent.com", "client_secret": "GOCSPX-secret-val"},
            ),
            ("POST", "/api/v1/owner/connectors/google/oauth/start", {}),
            ("POST", "/api/v1/owner/connectors/google/test", None),
            ("DELETE", "/api/v1/owner/connectors/google", None),
        ]

        for method, path, payload in endpoints:
            unauth = client.request(method, path, json=payload)
            assert unauth.status_code == 401, f"Expected 401 unauthenticated for {method} {path}"

            non_owner = client.request(method, path, headers=alice_headers, json=payload)
            assert non_owner.status_code == 403, f"Expected 403 for non-Owner on {method} {path}"

        # Owner gets clean initial disconnected status
        status_res = client.get("/api/v1/owner/connectors/google/status", headers=owner_headers)
        assert status_res.status_code == 200
        body = status_res.json()
        assert body["connected"] is False
        assert body["status"] == "disconnected"
        assert body["client_configured"] is False
        assert body["effective_redirect_uri"] == "http://127.0.0.1:8001/api/v1/owner/connectors/google/oauth/callback"
        assert [b["key"] for b in body["scope_badges"]] == ["calendar", "tasks", "gmail"]
        assert all(b["granted"] is False for b in body["scope_badges"])


def test_connectors_redirect_uri_and_config_validation(tmp_path: Path) -> None:
    app = _create_test_app(tmp_path)

    with TestClient(app) as client:
        owner_headers, _ = _bootstrap_owner_and_alice(client)

        # Whitespace-only credentials rejected
        bad_blank = client.put(
            "/api/v1/owner/connectors/google/config",
            headers=owner_headers,
            json={"client_id": "   ", "client_secret": "GOCSPX-valid-secret"},
        )
        assert bad_blank.status_code == 400

        # Non-loopback redirect URI rejected to prevent open-redirect hijacking
        for bad_uri in (
            "https://evil.example.com/steal",
            "http://192.168.1.99:8001/callback",
            "javascript:alert(1)",
            "http://user:pass@127.0.0.1:8001/callback",
            "http://127.0.0.1:8001/callback#frag",
        ):
            bad_cfg = client.put(
                "/api/v1/owner/connectors/google/config",
                headers=owner_headers,
                json={
                    "client_id": "1234567890-abc.apps.googleusercontent.com",
                    "client_secret": "GOCSPX-top-secret-1234",
                    "redirect_uri": bad_uri,
                },
            )
            assert bad_cfg.status_code == 400, f"Expected 400 for bad redirect_uri={bad_uri!r}"

        # OAuth start before configuring client returns 400
        unconfigured_start = client.post(
            "/api/v1/owner/connectors/google/oauth/start",
            headers=owner_headers,
            json={},
        )
        assert unconfigured_start.status_code == 400

        # Save valid config with loopback URI, then try non-loopback override on /oauth/start
        ok_cfg = client.put(
            "/api/v1/owner/connectors/google/config",
            headers=owner_headers,
            json={
                "client_id": "1234567890-abc.apps.googleusercontent.com",
                "client_secret": "GOCSPX-top-secret-1234",
                "redirect_uri": "http://127.0.0.1:8001/api/v1/owner/connectors/google/oauth/callback",
            },
        )
        assert ok_cfg.status_code == 200
        bad_start = client.post(
            "/api/v1/owner/connectors/google/oauth/start",
            headers=owner_headers,
            json={"redirect_uri": "https://attacker.example/cb"},
        )
        assert bad_start.status_code == 400

    # Explicitly configured GOOGLE_OAUTH_REDIRECT_URI is accepted verbatim
    custom_uri = "https://home.example.org/api/v1/owner/connectors/google/oauth/callback"
    app_custom = _create_test_app(
        tmp_path / "custom_env",
        extra_settings={"GOOGLE_OAUTH_REDIRECT_URI": custom_uri},
    )
    with TestClient(app_custom) as client:
        owner_headers, _ = _bootstrap_owner_and_alice(client)
        ok_custom = client.put(
            "/api/v1/owner/connectors/google/config",
            headers=owner_headers,
            json={
                "client_id": "1234567890-env.apps.googleusercontent.com",
                "client_secret": "GOCSPX-env-secret-9999",
                "redirect_uri": custom_uri,
            },
        )
        assert ok_custom.status_code == 200
        assert ok_custom.json()["redirect_uri"] == custom_uri


def test_connectors_full_oauth_lifecycle_zero_leak_and_receipts(tmp_path: Path) -> None:
    raw_client_id = "9876543210-aegis.apps.googleusercontent.com"
    raw_client_secret = "GOCSPX-ULTRA-SECRET-CLIENT-KEY-42"
    raw_access_token = "ya29.a0AfH6SM_ACCESS_SECRET_TOKEN_999"
    raw_refresh_token = "1//0gREFRESH_SECRET_TOKEN_777"
    captured_token_form: dict[str, str] = {}
    fail_gmail = {"enabled": False}

    def _google_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith("https://oauth2.googleapis.com/token"):
            parsed_form = {k: v[0] for k, v in parse_qs(request.content.decode("utf-8")).items()}
            captured_token_form.update(parsed_form)
            return httpx.Response(
                200,
                json={
                    "access_token": raw_access_token,
                    "refresh_token": raw_refresh_token,
                    "expires_in": 3600,
                    "token_type": "Bearer",
                    "scope": (
                        f"{GOOGLE_CALENDAR_SCOPE} {GOOGLE_TASKS_SCOPE} "
                        f"{GOOGLE_GMAIL_READONLY_SCOPE}"
                    ),
                    "id_token": _fake_id_token("owner@example.com"),
                },
            )
        if url.startswith("https://www.googleapis.com/calendar/v3/"):
            assert request.headers.get("Authorization") == f"Bearer {raw_access_token}"
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "evt-1",
                            "summary": "Họp buổi sáng",
                            "start": {"dateTime": "2026-12-22T09:00:00+07:00"},
                            "end": {"dateTime": "2026-12-22T10:00:00+07:00"},
                        }
                    ]
                },
            )
        if url.startswith("https://tasks.googleapis.com/tasks/v1/"):
            assert request.headers.get("Authorization") == f"Bearer {raw_access_token}"
            return httpx.Response(
                200,
                json={
                    "items": [
                        {"id": "tsk-1", "title": "Kiểm tra hệ thống", "status": "needsAction"}
                    ]
                },
            )
        if url.startswith("https://gmail.googleapis.com/gmail/v1/"):
            assert request.headers.get("Authorization") == f"Bearer {raw_access_token}"
            if fail_gmail["enabled"]:
                return httpx.Response(
                    403,
                    json={"error": {"message": f"Insufficient scope for {raw_access_token}"}},
                )
            if "/users/me/messages/msg-1" in url:
                return httpx.Response(
                    200,
                    json={
                        "id": "msg-1",
                        "threadId": "th-1",
                        "snippet": "Xác nhận lịch họp tuần này",
                        "payload": {
                            "headers": [
                                {"name": "Subject", "value": "Lịch họp"},
                                {"name": "From", "value": "Boss <boss@example.com>"},
                                {"name": "Date", "value": "Mon, 21 Dec 2026 08:00:00 +0700"},
                            ]
                        },
                    },
                )
            return httpx.Response(200, json={"messages": [{"id": "msg-1", "threadId": "th-1"}]})
        return httpx.Response(404, json={"error": "not_found"})

    app = _create_test_app(
        tmp_path,
        google_transport=httpx.MockTransport(_google_handler),
    )

    def _assert_no_secrets(payload_text: str) -> None:
        for secret in (raw_client_secret, raw_access_token, raw_refresh_token):
            assert secret not in payload_text, "Secret leaked in response or audit payload!"
        assert "encrypted_tokens" not in payload_text
        assert "encrypted_config" not in payload_text

    with TestClient(app) as client:
        owner_headers, _ = _bootstrap_owner_and_alice(client)

        # 1. Save encrypted OAuth client config
        cfg_res = client.put(
            "/api/v1/owner/connectors/google/config",
            headers=owner_headers,
            json={
                "client_id": raw_client_id,
                "client_secret": raw_client_secret,
                "redirect_uri": "http://127.0.0.1:8001/api/v1/owner/connectors/google/oauth/callback",
            },
        )
        assert cfg_res.status_code == 200
        _assert_no_secrets(cfg_res.text)
        cfg_body = cfg_res.json()
        assert cfg_body["client_configured"] is True
        assert cfg_body["client_id_hint"].startswith("987654")
        assert raw_client_id not in cfg_body["client_id_hint"]

        # Verify SQLite stores ciphertext, never plaintext client_secret
        db_path = tmp_path / "data" / "ai_agent.db"
        with sqlite3.connect(db_path) as conn:
            raw_enc = conn.execute(
                "SELECT encrypted_config FROM oauth_client_configs WHERE provider = 'google'"
            ).fetchone()[0]
        assert raw_client_secret not in str(raw_enc)

        # 2. Start OAuth flow (PKCE + CSRF state)
        start_res = client.post(
            "/api/v1/owner/connectors/google/oauth/start",
            headers=owner_headers,
            json={},
        )
        assert start_res.status_code == 200
        _assert_no_secrets(start_res.text)
        start_body = start_res.json()
        assert "code_verifier" not in start_body
        assert start_body["state_expires_in_seconds"] > 0
        auth_url = start_body["auth_url"]
        assert auth_url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
        q = parse_qs(urlparse(auth_url).query)
        state_token = q["state"][0]
        challenge = q["code_challenge"][0]
        assert q["code_challenge_method"] == ["S256"]
        assert q["access_type"] == ["offline"]
        assert "gmail.send" not in q["scope"][0]
        assert "gmail.modify" not in q["scope"][0]
        assert GOOGLE_GMAIL_READONLY_SCOPE in q["scope"][0]
        assert "openid" in q["scope"][0].split()

        # 3. XSS-safe & anti-spoofing error callback handling:
        #    (a) Unrecognized/missing state omits untrusted error_description completely
        spoof_err = client.get(
            "/api/v1/owner/connectors/google/oauth/callback",
            params={
                "error": "access_denied",
                "error_description": "<script>alert('xss')</script> Visit evil.example",
            },
        )
        assert spoof_err.status_code == 400
        assert "<script>alert('xss')</script>" not in spoof_err.text
        assert "evil.example" not in spoof_err.text
        assert "default-src 'none'" in spoof_err.headers.get("Content-Security-Policy", "")
        assert spoof_err.headers.get("Cache-Control") == "no-store"

        #    (b) Valid pending state HTML-escapes error_description and consumes state
        err_start_res = client.post(
            "/api/v1/owner/connectors/google/oauth/start",
            headers=owner_headers,
            json={},
        )
        assert err_start_res.status_code == 200
        err_state = parse_qs(urlparse(err_start_res.json()["auth_url"]).query)["state"][0]
        xss_err = client.get(
            "/api/v1/owner/connectors/google/oauth/callback",
            params={
                "state": err_state,
                "error": "access_denied",
                "error_description": "<script>alert('xss')</script>",
            },
        )
        assert xss_err.status_code == 400
        assert "<script>alert('xss')</script>" not in xss_err.text
        assert "&lt;script&gt;alert(&#x27;xss&#x27;)&lt;/script&gt;" in xss_err.text
        # Replaying the already-consumed err_state omits error_description
        xss_replay = client.get(
            "/api/v1/owner/connectors/google/oauth/callback",
            params={
                "state": err_state,
                "error": "access_denied",
                "error_description": "Should not appear after state consumed",
            },
        )
        assert xss_replay.status_code == 400
        assert "Should not appear after state consumed" not in xss_replay.text

        # Invalid/unknown state rejected cleanly
        bad_state = client.get(
            "/api/v1/owner/connectors/google/oauth/callback",
            params={"code": "fake-code", "state": "unknown-state-token"},
        )
        assert bad_state.status_code == 400
        assert "/ui/#connectors" in bad_state.text

        # 4. Valid loopback callback completes PKCE exchange
        cb_res = client.get(
            "/api/v1/owner/connectors/google/oauth/callback",
            params={"code": "google-auth-code-123", "state": state_token},
        )
        assert cb_res.status_code == 200
        _assert_no_secrets(cb_res.text)
        assert "owner@example.com" in cb_res.text
        assert "/ui/#connectors" in cb_res.text
        assert "default-src 'none'" in cb_res.headers.get("Content-Security-Policy", "")
        assert derive_pkce_challenge(captured_token_form["code_verifier"]) == challenge
        assert captured_token_form["client_secret"] == raw_client_secret

        # Replaying the same single-use state fails cleanly
        replay_res = client.get(
            "/api/v1/owner/connectors/google/oauth/callback",
            params={"code": "google-auth-code-123", "state": state_token},
        )
        assert replay_res.status_code == 400

        # 5. Status shows connected, account email, granted scope badges, zero secrets
        st_res = client.get("/api/v1/owner/connectors/google/status", headers=owner_headers)
        assert st_res.status_code == 200
        _assert_no_secrets(st_res.text)
        st_body = st_res.json()
        assert st_body["connected"] is True
        assert st_body["status"] == "connected"
        assert st_body["account_email"] == "owner@example.com"
        assert all(b["granted"] is True for b in st_body["scope_badges"])
        assert st_body["token_expires_at"]

        # 6. Connectivity test succeeds across Calendar, Tasks, Gmail
        test_res = client.post("/api/v1/owner/connectors/google/test", headers=owner_headers)
        assert test_res.status_code == 200
        _assert_no_secrets(test_res.text)
        test_body = test_res.json()
        assert test_body["ok"] is True
        assert test_body["calendar"]["ok"] is True
        assert test_body["calendar"]["sample_count"] == 1
        assert test_body["tasks"]["ok"] is True
        assert test_body["tasks"]["sample_count"] == 1
        assert test_body["gmail"]["ok"] is True
        assert test_body["gmail"]["sample_count"] == 1

        # Partial failure sanitizes errors and never leaks tokens
        fail_gmail["enabled"] = True
        partial_res = client.post("/api/v1/owner/connectors/google/test", headers=owner_headers)
        assert partial_res.status_code == 200
        _assert_no_secrets(partial_res.text)
        partial_body = partial_res.json()
        assert partial_body["ok"] is False
        assert partial_body["calendar"]["ok"] is True
        assert partial_body["tasks"]["ok"] is True
        assert partial_body["gmail"]["ok"] is False
        assert "403" in partial_body["gmail"]["error"]

        # 7. Disconnect wipes encrypted credentials
        disc_res = client.delete("/api/v1/owner/connectors/google", headers=owner_headers)
        assert disc_res.status_code == 200
        _assert_no_secrets(disc_res.text)
        disc_body = disc_res.json()
        assert disc_body["connected"] is False
        assert disc_body["status"] == "disconnected"
        assert disc_body["scopes"] == []

        # Subsequent connectivity test reports disconnected / needs_reconnect
        after_disc_test = client.post("/api/v1/owner/connectors/google/test", headers=owner_headers)
        assert after_disc_test.status_code == 200
        assert after_disc_test.json()["ok"] is False
        assert after_disc_test.json()["needs_reconnect"] is True

        # 8. Verify immutable Ed25519 owner.admin.v1 Receipts with ZERO secret leakage
        rec_res = client.get("/api/v1/owner/receipts", headers=owner_headers)
        assert rec_res.status_code == 200
        _assert_no_secrets(rec_res.text)
        rec_body = rec_res.json()
        assert rec_body["verification"]["valid"] is True
        owner_admin_tools = {
            r["tool_name"]
            for r in rec_body["receipts"]
            if r.get("type") == "owner.admin.v1"
        }
        assert "save_google_oauth_config" in owner_admin_tools
        assert "google_oauth_connect" in owner_admin_tools
        assert "google_oauth_disconnect" in owner_admin_tools

        raw_ledger_text = (tmp_path / "data" / "audit_receipts.jsonl").read_text(encoding="utf-8")
        _assert_no_secrets(raw_ledger_text)


def test_owner_console_connectors_ui_contract_docs_and_js_syntax(tmp_path: Path) -> None:
    app = _create_test_app(tmp_path)
    repo_root = Path(__file__).resolve().parent.parent

    with TestClient(app) as client:
        html_res = client.get("/ui/")
        js_res = client.get("/ui/app.js")
        css_res = client.get("/ui/styles.css")
        assert html_res.status_code == 200
        assert js_res.status_code == 200
        assert css_res.status_code == 200

        html_text = html_res.text
        js_text = js_res.text
        css_text = css_res.text

        # 1. Dedicated External Connector tab & required DOM controls
        assert 'data-tab="connectors"' in html_text
        assert 'id="tab-connectors"' in html_text
        for required_id in (
            "conn-refresh-btn",
            "conn-google-status-badge",
            "conn-google-account-email",
            "conn-google-scope-badges",
            "conn-google-meta",
            "conn-google-last-error",
            "conn-google-connect-btn",
            "conn-google-test-btn",
            "conn-google-disconnect-btn",
            "conn-google-test-result",
            "conn-google-config-form",
            "conn-google-client-id",
            "conn-google-client-secret",
            "conn-google-redirect-uri",
            "conn-google-save-config-btn",
            "conn-google-callback-preview",
            "conn-google-copy-redirect-btn",
        ):
            assert f'id="{required_id}"' in html_text, f"Missing UI element id={required_id}"

        # Password input type for Client Secret
        assert re.search(
            r'id="conn-google-client-secret"[^>]*type="password"',
            html_text,
            re.DOTALL,
        )

        # Required Vietnamese labels & scope badges
        for label in (
            "Google Calendar (2 chiều)",
            "Google Tasks (2 chiều)",
            "Gmail (Chỉ đọc — Taint Lock)",
            "Lưu cấu hình OAuth",
            "Kết nối Google (OAuth)",
            "Kiểm tra kết nối",
            "Ngắt kết nối",
        ):
            assert label in html_text, f"Missing label in UI: {label}"

        # 2. JS wires all connector REST endpoints & hash tab routing safely
        for expected_js in (
            'if (tabName === "connectors") await loadConnectorsTab();',
            "bindConnectorEvents();",
            "/api/v1/owner/connectors/google/status",
            "/api/v1/owner/connectors/google/config",
            "/api/v1/owner/connectors/google/oauth/start",
            "/api/v1/owner/connectors/google/test",
            "/api/v1/owner/connectors/google",
            'startsWith("https://accounts.google.com/")',
            "window.location.hash",
        ):
            assert expected_js in js_text, f"Missing JS wiring: {expected_js}"

        # Ensure CSS has connector layout helpers
        assert ".scope-badge-row" in css_text
        assert ".connector-service-grid" in css_text

        # 3. Glossary compliance on the connectors section
        m = re.search(
            r'<section id="tab-connectors".*?</section>',
            html_text,
            flags=re.DOTALL,
        )
        assert m is not None
        conn_section_lower = m.group(0).lower()
        for avoided in (
            "admin ui",
            "admin panel",
            "backoffice",
            "dashboard",
            "third-party plugin",
            "raw api key",
            "shared cloud account",
        ):
            assert avoided not in conn_section_lower, f"Avoided glossary term found: {avoided}"

    # 4. Setup documentation exists and is linked from HOME_NODE_GUIDE.md
    guide_path = repo_root / "docs" / "GOOGLE_CONNECTOR_GUIDE.md"
    home_guide_path = repo_root / "docs" / "HOME_NODE_GUIDE.md"
    assert guide_path.is_file()
    guide_text = guide_path.read_text(encoding="utf-8")
    for required_doc_term in (
        "Google Calendar API",
        "Google Tasks API",
        "Gmail API",
        "gmail.readonly",
        "Testing",
        "http://127.0.0.1:8001/api/v1/owner/connectors/google/oauth/callback",
        "SecretBox",
        "Owner Console",
        "Taint Lock",
    ):
        assert required_doc_term in guide_text, f"Missing setup guide detail: {required_doc_term}"
    assert "GOOGLE_CONNECTOR_GUIDE.md" in home_guide_path.read_text(encoding="utf-8")

    # 5. Validate JS syntax with `node --check ui/app.js`
    node_bin = shutil.which("node")
    assert node_bin is not None, "node executable is required to validate ui/app.js syntax"
    proc = subprocess.run(
        [node_bin, "--check", str(repo_root / "ui" / "app.js")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"node --check ui/app.js failed: {proc.stderr}"

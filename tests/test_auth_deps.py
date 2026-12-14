from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.api.deps import get_current_user, require_owner
from app.core.config import Settings
from app.security.access_policy import Principal


def _build_probe_app(settings: Settings) -> FastAPI:
    app = FastAPI()
    app.state.settings = settings

    @app.get("/whoami")
    def whoami(user: Principal = Depends(get_current_user)) -> dict:
        return {"user_id": user.user_id, "is_owner": user.is_owner}

    @app.post("/admin-only")
    def admin_only(user: Principal = Depends(require_owner)) -> dict:
        return {"ok": True, "user_id": user.user_id}

    return app


def test_default_localhost_mode_resolves_to_owner(tmp_path) -> None:
    client = TestClient(
        _build_probe_app(Settings(_env_file=None, DATA_DIR=str(tmp_path), API_TOKENS=""))
    )
    resp = client.get("/whoami")
    assert resp.status_code == 200
    assert resp.json() == {"user_id": "owner", "is_owner": True}
    assert client.post("/admin-only").status_code == 200


def test_token_mode_resolves_users_and_enforces_owner_only(tmp_path) -> None:
    settings = Settings(
        _env_file=None,
        DATA_DIR=str(tmp_path),
        API_TOKENS="tok_owner:owner,tok_alice:alice",
    )
    client = TestClient(_build_probe_app(settings))

    assert client.get("/whoami").status_code == 401
    assert client.get("/whoami", headers={"Authorization": "Bearer wrong"}).status_code == 401

    alice_resp = client.get("/whoami", headers={"Authorization": "Bearer tok_alice"})
    assert alice_resp.status_code == 200
    assert alice_resp.json() == {"user_id": "alice", "is_owner": False}

    alice_admin = client.post("/admin-only", headers={"Authorization": "Bearer tok_alice"})
    assert alice_admin.status_code == 403

    owner_admin = client.post("/admin-only", headers={"Authorization": "Bearer tok_owner"})
    assert owner_admin.status_code == 200
    assert owner_admin.json() == {"ok": True, "user_id": "owner"}


def test_reverse_proxy_iis_x_forwarded_for_blocks_unauthenticated_loopback_bypass(
    tmp_path,
) -> None:
    """Requests forwarded by IIS ARR / Nginx from remote LAN IPs must never be treated as local loopback."""
    from app.main import create_app

    settings = Settings(
        _env_file=None,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
    )
    app = create_app(settings=settings)
    with TestClient(app) as client:
        # Remote client forwarded through IIS ARR (with port suffix '192.168.1.50:54321') is blocked before Owner setup
        remote_setup = client.post(
            "/api/v1/owner/auth/setup",
            headers={"X-Forwarded-For": "192.168.1.50:54321"},
            json={"token": "attacker_token_12345"},
        )
        assert remote_setup.status_code == 403

        remote_chat = client.get(
            "/api/v1/sessions",
            headers={"X-Forwarded-For": "192.168.1.50:54321"},
        )
        assert remote_chat.status_code == 401

        # Genuine local loopback (including IIS forwarding 127.0.0.1:50000 or [::1]:50000 on the server itself) succeeds
        local_setup = client.post(
            "/api/v1/owner/auth/setup",
            headers={"X-Forwarded-For": "127.0.0.1:50000, [::1]:50001"},
            json={"token": "legit_owner_token_2026"},
        )
        assert local_setup.status_code == 200


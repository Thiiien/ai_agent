from __future__ import annotations

import html
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import (
    get_connector_store,
    get_google_connectors_service,
    get_google_oauth_manager,
    get_receipt_ledger,
    get_settings,
    require_owner,
)
from app.connectors.google_clients import GoogleConnectorsService
from app.connectors.google_oauth import (
    GOOGLE_CALENDAR_SCOPE,
    GOOGLE_GMAIL_READONLY_SCOPE,
    GOOGLE_TASKS_SCOPE,
    ConnectorAuthError,
    ConnectorConfigError,
    ConnectorError,
    ConnectorOAuthStateError,
    GoogleOAuthManager,
)
from app.connectors.store import GOOGLE_PROVIDER, ExternalConnectorStore
from app.core.config import Settings, is_loopback_host
from app.security.access_policy import Principal
from app.security.receipts import ReceiptLedger
from app.security.secret_guard import redact_inline_secrets

router = APIRouter(prefix="/api/v1/owner/connectors", tags=["external-connectors"])

CALLBACK_PATH = "/api/v1/owner/connectors/google/oauth/callback"
_CALLBACK_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'"
)


class OwnerGoogleConfigRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_id: str = Field(min_length=1, max_length=256)
    client_secret: str = Field(min_length=1, max_length=256)
    redirect_uri: str = Field(default="", max_length=512)


class OwnerGoogleOAuthStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    redirect_uri: str | None = Field(default=None, max_length=512)
    include_email_scope: bool = True


def _default_callback_uri(request: Request, settings: Settings) -> str:
    configured = settings.google_oauth_redirect_uri.strip()
    if configured:
        return configured
    req_host = (request.url.hostname or "").strip()
    if req_host and is_loopback_host(req_host) and req_host != "testclient":
        return f"{request.url.scheme}://{request.url.netloc}{CALLBACK_PATH}"
    return f"http://127.0.0.1:{settings.backend_port}{CALLBACK_PATH}"


def _validate_redirect_uri(raw_uri: str, *, settings: Settings) -> str:
    uri = str(raw_uri or "").strip()
    if not uri:
        return ""
    parsed = urlparse(uri)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("redirect_uri must be a valid http:// or https:// URL")
    if parsed.username is not None or parsed.password is not None or parsed.fragment:
        raise ValueError("redirect_uri must not contain credentials or URL fragments")

    configured = settings.google_oauth_redirect_uri.strip()
    if configured and uri == configured:
        return uri

    if is_loopback_host(parsed.hostname) and parsed.hostname.lower() != "testclient":
        return uri

    raise ValueError(
        "redirect_uri must target a loopback address (127.0.0.1, localhost, or [::1]) "
        "unless explicitly configured via GOOGLE_OAUTH_REDIRECT_URI"
    )


def _build_scope_badges(scopes: list[str]) -> list[dict[str, Any]]:
    granted_set = set(scopes)
    return [
        {
            "key": "calendar",
            "label": "Google Calendar (2 chiều)",
            "access": "read_write",
            "scope": GOOGLE_CALENDAR_SCOPE,
            "granted": GOOGLE_CALENDAR_SCOPE in granted_set,
        },
        {
            "key": "tasks",
            "label": "Google Tasks (2 chiều)",
            "access": "read_write",
            "scope": GOOGLE_TASKS_SCOPE,
            "granted": GOOGLE_TASKS_SCOPE in granted_set,
        },
        {
            "key": "gmail",
            "label": "Gmail (Chỉ đọc — Taint Lock)",
            "access": "read_only",
            "scope": GOOGLE_GMAIL_READONLY_SCOPE,
            "granted": GOOGLE_GMAIL_READONLY_SCOPE in granted_set,
        },
    ]


def _format_google_status(
    raw_status: dict[str, Any],
    *,
    default_redirect_uri: str,
) -> dict[str, Any]:
    scopes = [str(s) for s in raw_status.get("scopes", []) if str(s).strip()]
    saved_redirect = str(raw_status.get("redirect_uri") or "").strip()
    return {
        "provider": str(raw_status.get("provider") or GOOGLE_PROVIDER),
        "user_id": str(raw_status.get("user_id") or ""),
        "connected": bool(raw_status.get("connected", False)),
        "status": str(raw_status.get("status") or "disconnected"),
        "account_email": str(raw_status.get("account_email") or ""),
        "scopes": scopes,
        "scope_badges": _build_scope_badges(scopes),
        "token_expires_at": str(raw_status.get("token_expires_at") or ""),
        "connected_at": str(raw_status.get("connected_at") or ""),
        "updated_at": str(raw_status.get("updated_at") or ""),
        "last_error": str(raw_status.get("last_error") or ""),
        "client_configured": bool(raw_status.get("client_configured", False)),
        "client_id_hint": str(raw_status.get("client_id_hint") or ""),
        "client_source": str(raw_status.get("client_source") or ""),
        "redirect_uri": saved_redirect,
        "effective_redirect_uri": saved_redirect or default_redirect_uri,
    }


def _render_callback_html(
    *,
    ok: bool,
    title: str,
    message: str,
    detail: str = "",
    status_code: int = 200,
) -> HTMLResponse:
    safe_title = html.escape(title, quote=True)
    safe_message = html.escape(redact_inline_secrets(message), quote=True)
    safe_detail = html.escape(redact_inline_secrets(detail), quote=True)
    badge_bg = "#065f46" if ok else "#7f1d1d"
    badge_fg = "#d1fae5" if ok else "#fee2e2"
    badge_label = "Đã kết nối" if ok else "Lỗi xác thực"
    meta_refresh = (
        '<meta http-equiv="refresh" content="3;url=/ui/#connectors" />' if ok else ""
    )
    detail_block = f'<p class="detail">{safe_detail}</p>' if safe_detail else ""

    body = f"""<!doctype html>
<html lang="vi">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  {meta_refresh}
  <title>{safe_title} — Aegis Owner Console</title>
  <style>
    body {{
      margin: 0; font-family: system-ui, -apple-system, sans-serif;
      background: #0b1120; color: #e2e8f0; min-height: 100vh;
      display: grid; place-items: center; padding: 20px;
    }}
    .card {{
      max-width: 520px; width: 100%; background: #131c31;
      border: 1px solid #233252; border-radius: 12px; padding: 24px;
    }}
    .badge {{
      display: inline-block; padding: 3px 10px; border-radius: 999px;
      font-size: 12px; font-weight: 600; background: {badge_bg}; color: {badge_fg};
    }}
    h1 {{ margin: 12px 0 8px; font-size: 20px; }}
    p {{ margin: 8px 0; line-height: 1.5; color: #cbd5e1; }}
    .detail {{ font-size: 13px; color: #94a3b8; word-break: break-word; }}
    .btn {{
      display: inline-block; margin-top: 16px; padding: 9px 16px;
      background: #3b82f6; color: #fff; text-decoration: none;
      border-radius: 8px; font-weight: 600;
    }}
  </style>
</head>
<body>
  <main class="card">
    <span class="badge">{badge_label}</span>
    <h1>{safe_title}</h1>
    <p>{safe_message}</p>
    {detail_block}
    <a class="btn" href="/ui/#connectors">Quay lại Owner Console</a>
  </main>
</body>
</html>"""
    return HTMLResponse(
        content=body,
        status_code=status_code,
        headers={
            "Content-Security-Policy": _CALLBACK_CSP,
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
        },
    )


@router.get("/google/status")
async def get_google_connector_status(
    request: Request,
    owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
    connector_store: ExternalConnectorStore = Depends(get_connector_store),
) -> dict[str, Any]:
    raw_status = await connector_store.get_status(owner.user_id, GOOGLE_PROVIDER)
    return _format_google_status(
        raw_status,
        default_redirect_uri=_default_callback_uri(request, settings),
    )


@router.put("/google/config")
async def save_google_connector_config(
    req: OwnerGoogleConfigRequest,
    request: Request,
    owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
    connector_store: ExternalConnectorStore = Depends(get_connector_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    clean_id = req.client_id.strip()
    clean_secret = req.client_secret.strip()
    if not clean_id or not clean_secret:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="OAuth client_id and client_secret must not be empty",
        )
    try:
        validated_redirect = _validate_redirect_uri(req.redirect_uri, settings=settings)
        saved = await connector_store.save_oauth_client_config(
            GOOGLE_PROVIDER,
            client_id=clean_id,
            client_secret=clean_secret,
            redirect_uri=validated_redirect,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="save_google_oauth_config",
        risk_tier="medium",
        outcome="executed",
        args_obj={
            "provider": GOOGLE_PROVIDER,
            "client_id_hint": saved["client_id_hint"],
            "has_client_secret": True,
            "redirect_uri": saved["redirect_uri"],
        },
        result_obj={
            "client_configured": True,
            "client_id_hint": saved["client_id_hint"],
            "client_source": saved["client_source"],
            "redirect_uri": saved["redirect_uri"],
        },
    )
    raw_status = await connector_store.get_status(owner.user_id, GOOGLE_PROVIDER)
    return _format_google_status(
        raw_status,
        default_redirect_uri=_default_callback_uri(request, settings),
    )


@router.post("/google/oauth/start")
async def start_google_oauth(
    request: Request,
    req: OwnerGoogleOAuthStartRequest | None = None,
    owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
    connector_store: ExternalConnectorStore = Depends(get_connector_store),
    oauth_manager: GoogleOAuthManager = Depends(get_google_oauth_manager),
) -> dict[str, Any]:
    body = req or OwnerGoogleOAuthStartRequest()
    try:
        if body.redirect_uri is not None and body.redirect_uri.strip():
            resolved_redirect = _validate_redirect_uri(body.redirect_uri, settings=settings)
        else:
            client_cfg = await connector_store.get_oauth_client_config(GOOGLE_PROVIDER)
            saved_redirect = (client_cfg.redirect_uri if client_cfg else "").strip()
            resolved_redirect = (
                _validate_redirect_uri(saved_redirect, settings=settings)
                if saved_redirect
                else _default_callback_uri(request, settings)
            )
        started = await oauth_manager.start_authorization(
            owner.user_id,
            redirect_uri=resolved_redirect,
            include_email_scope=body.include_email_scope,
        )
    except (ConnectorConfigError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return {
        "provider": GOOGLE_PROVIDER,
        "auth_url": started["authorization_url"],
        "redirect_uri": started["redirect_uri"],
        "scopes": started["scopes"],
        "state_expires_in_seconds": int(round(oauth_manager.state_ttl_seconds)),
        "expires_at": started["expires_at"],
    }


@router.get("/google/oauth/callback", response_class=HTMLResponse)
async def google_oauth_callback(
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    error_description: str | None = Query(default=None),
    oauth_manager: GoogleOAuthManager = Depends(get_google_oauth_manager),
) -> HTMLResponse:
    if error:
        if state and state.strip():
            oauth_manager._pending_states.pop(state.strip(), None)
        desc = f"{error}: {error_description}" if error_description else error
        return _render_callback_html(
            ok=False,
            title="Kết nối Google đã bị hủy hoặc từ chối",
            message="Google OAuth trả về lỗi trước khi hoàn tất ủy quyền.",
            detail=desc,
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    try:
        status_meta = await oauth_manager.exchange_callback(
            code=code or "",
            state=state or "",
            session_id="owner-console",
        )
    except (
        ConnectorOAuthStateError,
        ConnectorConfigError,
        ConnectorAuthError,
        ConnectorError,
    ) as exc:
        return _render_callback_html(
            ok=False,
            title="Không thể hoàn tất kết nối Google",
            message="Quá trình xác thực Google OAuth thất bại hoặc phiên ủy quyền đã hết hạn.",
            detail=str(exc),
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    email = str(status_meta.get("account_email") or "").strip()
    account_note = f"Tài khoản: {email}." if email else "Đã lưu thông tin ủy quyền mã hóa an toàn."
    return _render_callback_html(
        ok=True,
        title="Đã kết nối External Connector (Google)",
        message="Google Calendar (2 chiều), Google Tasks (2 chiều) và Gmail (chỉ đọc — Taint Lock) đã sẵn sàng.",
        detail=f"{account_note} Trang sẽ tự quay lại Owner Console sau vài giây.",
        status_code=status.HTTP_200_OK,
    )


@router.post("/google/test")
async def test_google_connector(
    owner: Principal = Depends(require_owner),
    google_connectors: GoogleConnectorsService = Depends(get_google_connectors_service),
) -> dict[str, Any]:
    result = await google_connectors.test_connectivity(
        owner.user_id,
        session_id="owner-console",
    )
    services = result.get("services", {})
    return {
        "provider": GOOGLE_PROVIDER,
        "user_id": result["user_id"],
        "ok": bool(result.get("ok", False)),
        "status": str(result.get("status") or "disconnected"),
        "needs_reconnect": bool(result.get("needs_reconnect", False)),
        "calendar": services.get("calendar", {"ok": False, "error": "Not checked"}),
        "tasks": services.get("tasks", {"ok": False, "error": "Not checked"}),
        "gmail": services.get("gmail", {"ok": False, "error": "Not checked"}),
        "services": services,
    }


@router.delete("/google")
async def disconnect_google_connector(
    request: Request,
    revoke_remote: bool = Query(default=False),
    owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
    oauth_manager: GoogleOAuthManager = Depends(get_google_oauth_manager),
) -> dict[str, Any]:
    status_meta = await oauth_manager.disconnect(
        owner.user_id,
        revoke_remote=revoke_remote,
        session_id="owner-console",
    )
    return _format_google_status(
        status_meta,
        default_redirect_uri=_default_callback_uri(request, settings),
    )

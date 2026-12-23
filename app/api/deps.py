from __future__ import annotations

import hmac
from functools import lru_cache
from typing import Annotated, Any

from fastapi import Depends, Header, HTTPException, Request, status
from starlette.requests import HTTPConnection

from app.bridges.store import BridgeStore
from app.connectors.digest_providers import register_google_digest_providers
from app.connectors.google_clients import GoogleConnectorsService
from app.connectors.google_oauth import GoogleOAuthManager
from app.connectors.store import ExternalConnectorStore
from app.connectors.vault import CredentialVault
from app.core.config import Settings, is_loopback_host, validate_user_id
from app.core.llm_client import build_local_chat_client
from app.desktop.node_hub import DesktopNodeHub
from app.desktop.node_store import DesktopNodeStore
from app.desktop.store import DesktopConfigStore
from app.devices.hub import CompanionRealtimeHub
from app.devices.store import CompanionDeviceStore
from app.experience.optimizer import HarnessOptimizer
from app.experience.optimizer_store import HarnessOptimizerStore
from app.experience.store import ExperienceStore
from app.memory.memory_store import MemoryStore
from app.memory.session_store import SessionStore
from app.rag.ingestor import KnowledgeIngestor
from app.rag.retriever import KnowledgeRetriever
from app.scheduler.digest import MorningDigestComposer
from app.scheduler.runner import RoutineScheduler
from app.scheduler.store import RoutineStore
from app.security.access_policy import OWNER_USER_ID, Principal
from app.security.receipts import ReceiptLedger
from app.security.risk_gate import ApprovalStore
from app.security.user_store import UserStore
from app.voice_station.proactive import (
    ProactiveAnnouncementEngine,
    latest_weather_summary_from_state,
)
from app.voice_station.store import VoiceStationHub

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})


@lru_cache(maxsize=1)
def _default_settings() -> Settings:
    return Settings()


def get_settings(request: Request) -> Settings:
    app_settings = getattr(request.app.state, "settings", None)
    if isinstance(app_settings, Settings):
        return app_settings
    return _default_settings()


def _normalize_host_token(raw: str) -> str:
    token = raw.strip().lower()
    if token.startswith("[") and "]" in token:
        return token[1 : token.index("]")]
    if token.count(":") == 1:
        host_part, port_part = token.rsplit(":", 1)
        if port_part.isdigit():
            return host_part
    return token


def is_loopback_request(conn: HTTPConnection) -> bool:
    client = conn.client
    host = _normalize_host_token(client.host if client else "")
    if host not in _LOOPBACK_HOSTS:
        return False
    for hdr_name in ("x-forwarded-for", "x-real-ip"):
        raw_hdr = conn.headers.get(hdr_name, "").strip()
        if raw_hdr:
            hops = [_normalize_host_token(p) for p in raw_hdr.split(",") if p.strip()]
            if any(h not in _LOOPBACK_HOSTS for h in hops):
                return False
    fwd = conn.headers.get("forwarded", "").strip().lower()
    if fwd and "for=" in fwd:
        for seg in fwd.split(";"):
            for item in seg.split(","):
                part = item.strip()
                if part.startswith("for="):
                    val = _normalize_host_token(part[4:].strip('"'))
                    if val not in _LOOPBACK_HOSTS:
                        return False
    return True


def _extract_bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, token = authorization.strip().partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


def get_user_store(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> UserStore:
    store = getattr(request.app.state, "user_store", None)
    if isinstance(store, UserStore):
        return store
    store = UserStore(settings.data_dir / "ai_agent.db")
    request.app.state.user_store = store
    return store


def get_receipt_ledger(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> ReceiptLedger:
    ledger = getattr(request.app.state, "receipt_ledger", None)
    if isinstance(ledger, ReceiptLedger):
        return ledger
    ledger = ReceiptLedger(
        settings.data_dir / "audit_receipts.jsonl",
        settings.data_dir / "keys",
    )
    request.app.state.receipt_ledger = ledger
    return ledger


async def authenticate_connection_token(
    conn: HTTPConnection,
    provided_token: str | None,
    *,
    settings: Settings,
    user_store: UserStore,
) -> Principal:
    token_map = settings.api_tokens
    has_owner = await user_store.has_owner_credential(token_map)
    loopback_req = is_loopback_request(conn)

    if not has_owner:
        if not is_loopback_host(settings.backend_host):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Non-loopback LAN binding requires a configured Owner access key.",
            )
        if not loopback_req:
            if provided_token is not None:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Non-loopback access is blocked until an Owner access key is configured.",
                )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing Bearer token",
                headers={"WWW-Authenticate": "Bearer"},
            )

    has_tokens = has_owner or await user_store.has_any_configured_tokens(token_map)
    if not has_tokens and loopback_req:
        return Principal.from_user_id(OWNER_USER_ID)

    actor_candidate = (
        await user_store.authenticate_token(provided_token, token_map)
        if provided_token is not None
        else None
    )
    if actor_candidate is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing Bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return actor_candidate


async def get_current_user(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    x_act_as_user: Annotated[str | None, Header(alias="X-Act-As-User")] = None,
    settings: Settings = Depends(get_settings),
    user_store: UserStore = Depends(get_user_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> Principal:
    actor = await authenticate_connection_token(
        request,
        _extract_bearer_token(authorization),
        settings=settings,
        user_store=user_store,
    )

    if x_act_as_user is not None and x_act_as_user.strip():
        try:
            target_uid = validate_user_id(x_act_as_user.strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc

        if not actor.is_owner:
            await ledger.append_receipt(
                receipt_type="owner.admin.v1",
                user_id=actor.user_id,
                session_id="http",
                tool_name="impersonate_user",
                risk_tier="high",
                outcome="denied",
                args_obj={"target_user_id": target_uid},
                result_obj="Non-owner attempted X-Act-As-User impersonation",
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only Owner may use X-Act-As-User",
            )

        if target_uid != OWNER_USER_ID:
            return Principal.from_user_id(target_uid, impersonated_by=actor.user_id)

    return actor


def require_owner(user: Principal = Depends(get_current_user)) -> Principal:
    if not user.is_owner:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Owner privilege required",
        )
    return user


def get_session_store(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> SessionStore:
    store = getattr(request.app.state, "session_store", None)
    if isinstance(store, SessionStore):
        return store
    store = SessionStore(settings.data_dir / "ai_agent.db")
    request.app.state.session_store = store
    return store


def get_memory_store(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> MemoryStore:
    store = getattr(request.app.state, "memory_store", None)
    if isinstance(store, MemoryStore):
        return store
    store = MemoryStore(settings.data_dir / "ai_agent.db")
    request.app.state.memory_store = store
    return store


def get_knowledge_ingestor(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> KnowledgeIngestor:
    ingestor = getattr(request.app.state, "knowledge_ingestor", None)
    if isinstance(ingestor, KnowledgeIngestor):
        return ingestor
    ingestor = KnowledgeIngestor(settings)
    request.app.state.knowledge_ingestor = ingestor
    return ingestor


def get_knowledge_retriever(
    request: Request,
    ingestor: KnowledgeIngestor = Depends(get_knowledge_ingestor),
) -> KnowledgeRetriever:
    active_chat_client = getattr(request.app.state, "chat_client", None)
    retriever = getattr(request.app.state, "knowledge_retriever", None)
    if isinstance(retriever, KnowledgeRetriever):
        retriever.chat_client = active_chat_client
        return retriever
    retriever = KnowledgeRetriever(ingestor, chat_client=active_chat_client)
    request.app.state.knowledge_retriever = retriever
    return retriever


def get_approval_store(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> ApprovalStore:
    store = getattr(request.app.state, "approval_store", None)
    if isinstance(store, ApprovalStore):
        return store
    store = ApprovalStore(settings.data_dir / "ai_agent.db")
    request.app.state.approval_store = store
    return store


def get_experience_store(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> ExperienceStore:
    store = getattr(request.app.state, "experience_store", None)
    if isinstance(store, ExperienceStore):
        return store
    store = ExperienceStore(settings.data_dir / "ai_agent.db")
    request.app.state.experience_store = store
    return store


def get_harness_optimizer_store(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> HarnessOptimizerStore:
    store = getattr(request.app.state, "harness_optimizer_store", None)
    if isinstance(store, HarnessOptimizerStore):
        return store
    store = HarnessOptimizerStore(settings.data_dir / "ai_agent.db")
    request.app.state.harness_optimizer_store = store
    return store


def get_harness_optimizer(
    request: Request,
    settings: Settings = Depends(get_settings),
    store: HarnessOptimizerStore = Depends(get_harness_optimizer_store),
    experience_store: ExperienceStore = Depends(get_experience_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> HarnessOptimizer:
    optimizer = getattr(request.app.state, "harness_optimizer", None)
    if isinstance(optimizer, HarnessOptimizer):
        return optimizer
    optimizer = HarnessOptimizer(
        settings=settings,
        store=store,
        experience_store=experience_store,
        receipt_ledger=ledger,
        chat_client_provider=lambda: getattr(request.app.state, "chat_client", None),
    )
    request.app.state.harness_optimizer = optimizer
    return optimizer


def get_bridge_store(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> BridgeStore:
    store = getattr(request.app.state, "bridge_store", None)
    if isinstance(store, BridgeStore):
        return store
    store = BridgeStore(settings.data_dir / "ai_agent.db")
    request.app.state.bridge_store = store
    return store


def get_companion_store(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> CompanionDeviceStore:
    store = getattr(request.app.state, "companion_store", None)
    if isinstance(store, CompanionDeviceStore):
        return store
    store = CompanionDeviceStore(settings.data_dir / "ai_agent.db")
    request.app.state.companion_store = store
    return store


def get_companion_hub(request: Request) -> CompanionRealtimeHub:
    hub = getattr(request.app.state, "companion_hub", None)
    if isinstance(hub, CompanionRealtimeHub):
        return hub
    hub = CompanionRealtimeHub()
    request.app.state.companion_hub = hub
    return hub


def get_voice_station_hub(request: Request) -> VoiceStationHub:
    hub = getattr(request.app.state, "voice_station_hub", None)
    if isinstance(hub, VoiceStationHub):
        return hub
    clock = getattr(request.app.state, "voice_station_clock", None)
    hub = VoiceStationHub(clock=clock)
    request.app.state.voice_station_hub = hub
    return hub


async def require_voice_station_or_owner(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    x_voice_station_token: Annotated[
        str | None, Header(alias="X-Voice-Station-Token")
    ] = None,
    settings: Settings = Depends(get_settings),
    user_store: UserStore = Depends(get_user_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> Principal:
    """Authenticate either a configured Voice Station token or an Owner Bearer token."""
    configured_station_token = settings.voice_station_token.strip()
    bearer_token = _extract_bearer_token(authorization)
    station_candidate = (x_voice_station_token or "").strip() or (bearer_token or "")
    if (
        configured_station_token
        and station_candidate
        and hmac.compare_digest(station_candidate, configured_station_token)
    ):
        return Principal(user_id="voice_station", is_owner=False, impersonated_by=None)

    actor = await authenticate_connection_token(
        request,
        bearer_token,
        settings=settings,
        user_store=user_store,
    )
    if not actor.is_owner:
        await ledger.append_receipt(
            receipt_type="owner.admin.v1",
            user_id=actor.user_id,
            session_id="http",
            tool_name="voice_station_access",
            risk_tier="high",
            outcome="denied",
            args_obj={"method": request.method, "path": str(request.url.path)},
            result_obj="Voice Station or Owner privilege required",
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Voice Station or Owner privilege required",
        )
    return actor


async def resolve_verified_companion_device_id(
    raw_device_id: str | None,
    *,
    user: Principal,
    session_id: str,
    tool_name: str,
    companion_store: CompanionDeviceStore,
    ledger: ReceiptLedger,
    receipt_type: str = "agent.tool_call.v1",
    online_device_ids: set[str] | None = None,
    args_obj: dict[str, Any] | None = None,
) -> str | None:
    clean_raw = (raw_device_id or "").strip()
    if not clean_raw:
        return None
    audit_args = dict(args_obj) if args_obj is not None else {"device_id": clean_raw}
    if user.impersonated_by is not None:
        await ledger.append_receipt(
            receipt_type=receipt_type,
            user_id=user.user_id,
            session_id=session_id,
            tool_name=tool_name,
            risk_tier="high",
            outcome="denied",
            args_obj=audit_args,
            result_obj="X-Act-As-User impersonation cannot target a Companion Device",
            impersonated_by=user.impersonated_by,
            device_id=clean_raw,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="X-Act-As-User impersonation cannot access Companion Device actions",
        )
    try:
        dev = await companion_store.get_device(
            clean_raw,
            online_device_ids=online_device_ids,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if dev is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Companion Device '{clean_raw}' not found",
        )
    if dev.user_id != user.user_id or dev.revoked:
        reason = (
            f"Companion Device '{clean_raw}' has been revoked"
            if dev.revoked
            else f"Companion Device '{clean_raw}' belongs to another User"
        )
        await ledger.append_receipt(
            receipt_type=receipt_type,
            user_id=user.user_id,
            session_id=session_id,
            tool_name=tool_name,
            risk_tier="high",
            outcome="denied",
            args_obj=audit_args,
            result_obj=reason,
            impersonated_by=user.impersonated_by,
            device_id=clean_raw,
        )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=reason)
    return dev.device_id


def get_chat_client(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> Any:
    client = getattr(request.app.state, "chat_client", None)
    if client is not None:
        return client
    client = build_local_chat_client(settings)
    request.app.state.chat_client = client
    return client


def get_proactive_engine(
    request: Request,
    settings: Settings = Depends(get_settings),
    hub: VoiceStationHub = Depends(get_voice_station_hub),
    bridge_store: BridgeStore = Depends(get_bridge_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
    user_store: UserStore = Depends(get_user_store),
) -> ProactiveAnnouncementEngine:
    engine = getattr(request.app.state, "proactive_engine", None)
    if isinstance(engine, ProactiveAnnouncementEngine):
        return engine
    engine = ProactiveAnnouncementEngine(
        db_path=settings.data_dir / "ai_agent.db",
        hub=hub,
        bridge_store=bridge_store,
        receipt_ledger=ledger,
        user_store=user_store,
        weather_summary_provider=lambda: latest_weather_summary_from_state(request.app.state),
    )
    request.app.state.proactive_engine = engine
    return engine


def get_routine_store(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> RoutineStore:
    store = getattr(request.app.state, "routine_store", None)
    if isinstance(store, RoutineStore):
        return store
    store = RoutineStore(settings.data_dir / "ai_agent.db")
    request.app.state.routine_store = store
    return store


def get_connector_vault(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> CredentialVault:
    vault = getattr(request.app.state, "connector_vault", None)
    if isinstance(vault, CredentialVault):
        return vault
    vault = CredentialVault(settings.resolved_connector_vault_key_path)
    request.app.state.connector_vault = vault
    return vault


def get_connector_store(
    request: Request,
    settings: Settings = Depends(get_settings),
    vault: CredentialVault = Depends(get_connector_vault),
) -> ExternalConnectorStore:
    store = getattr(request.app.state, "connector_store", None)
    if isinstance(store, ExternalConnectorStore):
        return store
    store = ExternalConnectorStore(settings.data_dir / "ai_agent.db", vault, settings=settings)
    request.app.state.connector_store = store
    return store


def get_google_oauth_manager(
    request: Request,
    store: ExternalConnectorStore = Depends(get_connector_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> GoogleOAuthManager:
    manager = getattr(request.app.state, "google_oauth", None)
    if isinstance(manager, GoogleOAuthManager):
        manager.receipt_ledger = ledger
        return manager
    manager = GoogleOAuthManager(store, ledger)
    request.app.state.google_oauth = manager
    return manager


def get_google_connectors_service(
    request: Request,
    oauth_manager: GoogleOAuthManager = Depends(get_google_oauth_manager),
) -> GoogleConnectorsService:
    service = getattr(request.app.state, "google_connectors", None)
    if isinstance(service, GoogleConnectorsService):
        return service
    service = GoogleConnectorsService(oauth_manager)
    request.app.state.google_connectors = service
    return service


def get_morning_digest_composer(
    request: Request,
    settings: Settings = Depends(get_settings),
    bridge_store: BridgeStore = Depends(get_bridge_store),
    approval_store: ApprovalStore = Depends(get_approval_store),
    user_store: UserStore = Depends(get_user_store),
    google_connectors: GoogleConnectorsService = Depends(get_google_connectors_service),
) -> MorningDigestComposer:
    from app.api.routes_weather import refresh_latest_weather_summary

    composer = getattr(request.app.state, "morning_digest_composer", None)
    if isinstance(composer, MorningDigestComposer):
        register_google_digest_providers(composer, google_connectors)
        return composer
    composer = MorningDigestComposer(
        settings=settings,
        db_path=settings.data_dir / "ai_agent.db",
        bridge_store=bridge_store,
        approval_store=approval_store,
        user_store=user_store,
        weather_summary_provider=lambda: latest_weather_summary_from_state(request.app.state),
        weather_fetcher=lambda: refresh_latest_weather_summary(request.app.state),
    )
    register_google_digest_providers(composer, google_connectors)
    request.app.state.morning_digest_composer = composer
    return composer


def get_routine_scheduler(
    request: Request,
    settings: Settings = Depends(get_settings),
    routine_store: RoutineStore = Depends(get_routine_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
    approval_store: ApprovalStore = Depends(get_approval_store),
    memory_store: MemoryStore = Depends(get_memory_store),
    hub: VoiceStationHub = Depends(get_voice_station_hub),
    composer: MorningDigestComposer = Depends(get_morning_digest_composer),
    harness_optimizer: HarnessOptimizer = Depends(get_harness_optimizer),
) -> RoutineScheduler:
    scheduler = getattr(request.app.state, "routine_scheduler", None)
    if isinstance(scheduler, RoutineScheduler):
        return scheduler
    scheduler = RoutineScheduler(
        settings=settings,
        routine_store=routine_store,
        receipt_ledger=ledger,
        approval_store=approval_store,
        memory_store=memory_store,
        knowledge_retriever=getattr(request.app.state, "knowledge_retriever", None),
        voice_station_hub=hub,
        chat_client=getattr(request.app.state, "chat_client", None),
    )
    scheduler.register_handler("morning_digest", composer.handle_routine)
    scheduler.register_handler("harness_optimizer", harness_optimizer.handle_scheduled_routine)
    request.app.state.routine_scheduler = scheduler
    return scheduler


def get_desktop_store(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> DesktopConfigStore:
    store = getattr(request.app.state, "desktop_store", None)
    if isinstance(store, DesktopConfigStore):
        return store
    store = DesktopConfigStore(settings.data_dir / "ai_agent.db", settings=settings)
    request.app.state.desktop_store = store
    return store


def get_desktop_node_store(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> DesktopNodeStore:
    store = getattr(request.app.state, "desktop_node_store", None)
    if isinstance(store, DesktopNodeStore):
        return store
    store = DesktopNodeStore(settings.data_dir / "ai_agent.db")
    request.app.state.desktop_node_store = store
    return store


def get_desktop_node_hub(
    request: Request,
    settings: Settings = Depends(get_settings),
    store: DesktopConfigStore = Depends(get_desktop_store),
    node_store: DesktopNodeStore = Depends(get_desktop_node_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
    approval_store: ApprovalStore = Depends(get_approval_store),
) -> DesktopNodeHub:
    hub = getattr(request.app.state, "desktop_node_hub", None)
    if isinstance(hub, DesktopNodeHub):
        hub.config_store = store
        hub.node_store = node_store
        hub.receipt_ledger = ledger
        hub.approval_store = approval_store
        return hub
    hub = DesktopNodeHub(
        store,
        node_store,
        settings=settings,
        receipt_ledger=ledger,
        approval_store=approval_store,
    )
    request.app.state.desktop_node_hub = hub
    return hub

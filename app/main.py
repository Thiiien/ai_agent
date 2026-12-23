from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from typing import Any

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes_bridges import router as bridges_router
from app.api.routes_chat import router as chat_router
from app.api.routes_connectors import router as connectors_router
from app.api.routes_desktop import router as desktop_router
from app.api.routes_devices import router as devices_router
from app.api.routes_experience import router as experience_router
from app.api.routes_harness import router as harness_router
from app.api.routes_health import router as health_router
from app.api.routes_knowledge import router as knowledge_router
from app.api.routes_memory import router as memory_router
from app.api.routes_owner import router as owner_router
from app.api.routes_scheduler import router as scheduler_router
from app.api.routes_security import router as security_router
from app.api.routes_sessions import router as sessions_router
from app.api.routes_voice_station import router as voice_station_router
from app.api.routes_weather import (
    refresh_latest_weather_summary,
    router as weather_router,
)
from app.bridges.store import BridgeStore
from app.connectors.digest_providers import register_google_digest_providers
from app.connectors.google_clients import GoogleConnectorsService
from app.connectors.google_oauth import GoogleOAuthManager
from app.connectors.store import ExternalConnectorStore
from app.connectors.vault import CredentialVault
from app.core.config import Settings, is_loopback_host, resolve_runtime_dir
from app.desktop.node_hub import DesktopNodeHub
from app.desktop.node_store import DesktopNodeStore
from app.desktop.relay_routes import router as desktop_relay_router
from app.desktop.store import DesktopConfigStore
from app.devices.hub import CompanionRealtimeHub
from app.devices.store import CompanionDeviceStore
from app.experience.optimizer import HarnessOptimizer
from app.experience.optimizer_store import HarnessOptimizerStore
from app.experience.store import ExperienceStore
from app.core.llm_client import (
    build_local_chat_client,
    close_chat_client,
    close_shared_http_client,
    get_persisted_chat_model_config_sync,
    warmup_ollama_models,
)
from app.memory.db import init_db, run_db
from app.memory.memory_store import MemoryStore
from app.memory.session_store import SessionStore
from app.rag.ingestor import EmbedFn, KnowledgeIngestor
from app.rag.retriever import KnowledgeRetriever, clear_grounded_answer_cache
from app.scheduler.digest import MorningDigestComposer
from app.scheduler.runner import DEFAULT_POLL_INTERVAL_SECONDS, RoutineScheduler
from app.scheduler.store import RoutineStore
from app.security.receipts import ReceiptLedger
from app.security.risk_gate import ApprovalStore
from app.security.user_store import UserStore
from app.voice_station.proactive import (
    ProactiveAnnouncementEngine,
    latest_weather_summary_from_state,
)
from app.voice_station.store import VoiceStationHub

logger = logging.getLogger(__name__)


def ensure_lan_bind_allowed(
    settings: Settings,
    user_store: UserStore | None = None,
) -> None:
    if is_loopback_host(settings.backend_host):
        return
    store = user_store or UserStore(settings.data_dir / "ai_agent.db")
    if not store.has_owner_credential_sync(settings.api_tokens):
        raise PermissionError(
            f"Refusing non-loopback BACKEND_HOST='{settings.backend_host}' without a configured Owner access key. "
            "Initialize an Owner key on 127.0.0.1 (/ui/) or run 'python -m app.security.reset_owner_key' first."
        )


def create_app(
    settings: Settings | None = None,
    chat_client: Any | None = None,
    *,
    chroma_client: Any | None = None,
    embed_fn: EmbedFn | None = None,
    web_transport: Any | None = None,
    dns_resolver: Any | None = None,
    bridge_transport: Any | None = None,
    weather_transport: Any | None = None,
    weather_clock: Callable[[], float] | None = None,
    google_transport: Any | None = None,
    google_clock: Callable[[], float] | None = None,
    voice_station_clock: Callable[[], float] | None = None,
    proactive_clock: Callable[[], Any] | None = None,
    scheduler_clock: Callable[[], Any] | None = None,
    scheduler_poll_interval: float = DEFAULT_POLL_INTERVAL_SECONDS,
    enable_scheduler: bool = True,
    desktop_node_clock: Callable[[], Any] | None = None,
) -> FastAPI:
    resolved_settings = settings or Settings()
    if web_transport is not None:
        resolved_settings._web_transport = web_transport
    if dns_resolver is not None:
        resolved_settings._dns_resolver = dns_resolver
    if bridge_transport is not None:
        resolved_settings._bridge_transport = bridge_transport

    db_file = resolved_settings.data_dir / "ai_agent.db"
    boot_config_loaded = db_file.is_file()
    if boot_config_loaded:
        persisted_boot_model, persisted_boot_cutoff = get_persisted_chat_model_config_sync(db_file)
        if persisted_boot_model:
            resolved_settings.local_llm_model_id = persisted_boot_model
        if persisted_boot_cutoff:
            resolved_settings.model_knowledge_cutoff = persisted_boot_cutoff

    # Initialize directories, SQLite WAL tables, ChromaDB index, and LLM adapter on startup.
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        resolved_settings.ensure_data_dirs()
        db_path = resolved_settings.data_dir / "ai_agent.db"
        if not boot_config_loaded and db_path.is_file():
            persisted_model, persisted_cutoff = await run_db(
                get_persisted_chat_model_config_sync, db_path
            )
            if persisted_model:
                resolved_settings.local_llm_model_id = persisted_model
            if persisted_cutoff:
                resolved_settings.model_knowledge_cutoff = persisted_cutoff
        await run_db(init_db, db_path)
        app.state.user_store = UserStore(db_path)
        await run_db(ensure_lan_bind_allowed, resolved_settings, app.state.user_store)
        app.state.session_store = SessionStore(db_path)
        app.state.memory_store = MemoryStore(db_path)
        app.state.approval_store = ApprovalStore(db_path)
        app.state.experience_store = ExperienceStore(db_path)
        app.state.harness_optimizer_store = HarnessOptimizerStore(db_path)
        app.state.companion_store = CompanionDeviceStore(db_path)
        companion_hub = getattr(app.state, "companion_hub", None)
        if not isinstance(companion_hub, CompanionRealtimeHub):
            companion_hub = CompanionRealtimeHub()
            app.state.companion_hub = companion_hub
        existing_listeners = list(getattr(app.state, "bridge_alert_listeners", []))
        if companion_hub.push_bridge_alert not in existing_listeners:
            existing_listeners.append(companion_hub.push_bridge_alert)
        app.state.bridge_store = BridgeStore(db_path)
        app.state.receipt_ledger = ReceiptLedger(
            resolved_settings.data_dir / "audit_receipts.jsonl",
            resolved_settings.data_dir / "keys",
        )
        connector_vault = getattr(app.state, "connector_vault", None)
        if not isinstance(connector_vault, CredentialVault):
            connector_vault = CredentialVault(resolved_settings.resolved_connector_vault_key_path)
            app.state.connector_vault = connector_vault
        connector_store = getattr(app.state, "connector_store", None)
        if not isinstance(connector_store, ExternalConnectorStore):
            connector_store = ExternalConnectorStore(
                db_path,
                connector_vault,
                settings=resolved_settings,
            )
            app.state.connector_store = connector_store
        google_oauth = getattr(app.state, "google_oauth", None)
        if not isinstance(google_oauth, GoogleOAuthManager):
            google_oauth = GoogleOAuthManager(
                connector_store,
                app.state.receipt_ledger,
                transport=google_transport,
                clock=google_clock,
            )
            app.state.google_oauth = google_oauth
        else:
            google_oauth.store = connector_store
            google_oauth.receipt_ledger = app.state.receipt_ledger
        google_connectors = getattr(app.state, "google_connectors", None)
        if not isinstance(google_connectors, GoogleConnectorsService):
            google_connectors = GoogleConnectorsService(google_oauth)
            app.state.google_connectors = google_connectors
        desktop_store = getattr(app.state, "desktop_store", None)
        if not isinstance(desktop_store, DesktopConfigStore):
            desktop_store = DesktopConfigStore(db_path, settings=resolved_settings)
            app.state.desktop_store = desktop_store
        desktop_node_store = getattr(app.state, "desktop_node_store", None)
        if not isinstance(desktop_node_store, DesktopNodeStore):
            desktop_node_store = DesktopNodeStore(db_path, clock=desktop_node_clock)
            app.state.desktop_node_store = desktop_node_store
        desktop_node_hub = getattr(app.state, "desktop_node_hub", None)
        if not isinstance(desktop_node_hub, DesktopNodeHub):
            desktop_node_hub = DesktopNodeHub(
                desktop_store,
                desktop_node_store,
                settings=resolved_settings,
                receipt_ledger=app.state.receipt_ledger,
                approval_store=app.state.approval_store,
            )
            app.state.desktop_node_hub = desktop_node_hub
        else:
            desktop_node_hub.config_store = desktop_store
            desktop_node_hub.node_store = desktop_node_store
            desktop_node_hub.receipt_ledger = app.state.receipt_ledger
            desktop_node_hub.approval_store = app.state.approval_store
        proactive_engine = getattr(app.state, "proactive_engine", None)
        if not isinstance(proactive_engine, ProactiveAnnouncementEngine):
            proactive_engine = ProactiveAnnouncementEngine(
                db_path=db_path,
                hub=app.state.voice_station_hub,
                bridge_store=app.state.bridge_store,
                receipt_ledger=app.state.receipt_ledger,
                user_store=app.state.user_store,
                weather_summary_provider=lambda: latest_weather_summary_from_state(app.state),
                clock=proactive_clock if proactive_clock is not None else voice_station_clock,
            )
            app.state.proactive_engine = proactive_engine
        else:
            proactive_engine.bridge_store = app.state.bridge_store
            proactive_engine.receipt_ledger = app.state.receipt_ledger
            proactive_engine.user_store = app.state.user_store
            proactive_engine.hub = app.state.voice_station_hub
        if proactive_engine.handle_bridge_alert not in existing_listeners:
            existing_listeners.append(proactive_engine.handle_bridge_alert)
        app.state.bridge_alert_listeners = existing_listeners
        if getattr(app.state, "knowledge_ingestor", None) is None:
            ingestor = await run_db(
                lambda: KnowledgeIngestor(
                    resolved_settings,
                    chroma_client=chroma_client,
                    embed_fn=embed_fn,
                )
            )
            app.state.knowledge_ingestor = ingestor
            app.state.knowledge_retriever = KnowledgeRetriever(ingestor)

        active_ingestor: KnowledgeIngestor = app.state.knowledge_ingestor

        async def _background_vector_sync() -> None:
            try:
                summary = await active_ingestor.sync_missing_vectors()
                if (
                    summary.get("synced_chunks", 0)
                    or summary.get("deleted_orphans", 0)
                    or summary.get("updated_metadatas", 0)
                ):
                    clear_grounded_answer_cache()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("Background vector sync deferred on startup: %s", exc)

        vector_sync_task: asyncio.Task[None] = asyncio.create_task(_background_vector_sync())
        app.state.vector_sync_task = vector_sync_task

        owns_client = bool(getattr(app.state, "owns_chat_client", True))
        warmup_task: asyncio.Task[None] | None = None
        if getattr(app.state, "chat_client", None) is None:
            app.state.chat_client = build_local_chat_client(resolved_settings)
            app.state.owns_chat_client = True
            warmup_task = asyncio.create_task(warmup_ollama_models(resolved_settings))
            app.state.warmup_task = warmup_task

        app.state.routine_store = RoutineStore(db_path)
        morning_digest_composer = getattr(app.state, "morning_digest_composer", None)
        if not isinstance(morning_digest_composer, MorningDigestComposer):
            morning_digest_composer = MorningDigestComposer(
                settings=resolved_settings,
                db_path=db_path,
                bridge_store=app.state.bridge_store,
                approval_store=app.state.approval_store,
                user_store=app.state.user_store,
                weather_summary_provider=lambda: latest_weather_summary_from_state(app.state),
                weather_fetcher=lambda: refresh_latest_weather_summary(app.state),
                chat_client_provider=lambda: getattr(app.state, "chat_client", None),
            )
            app.state.morning_digest_composer = morning_digest_composer
        else:
            morning_digest_composer.bridge_store = app.state.bridge_store
            morning_digest_composer.approval_store = app.state.approval_store
            morning_digest_composer.user_store = app.state.user_store
            morning_digest_composer._chat_client_provider = lambda: getattr(app.state, "chat_client", None)
        register_google_digest_providers(morning_digest_composer, app.state.google_connectors)

        routine_scheduler = getattr(app.state, "routine_scheduler", None)
        if not isinstance(routine_scheduler, RoutineScheduler):
            routine_scheduler = RoutineScheduler(
                settings=resolved_settings,
                routine_store=app.state.routine_store,
                receipt_ledger=app.state.receipt_ledger,
                approval_store=app.state.approval_store,
                memory_store=app.state.memory_store,
                knowledge_retriever=getattr(app.state, "knowledge_retriever", None),
                voice_station_hub=app.state.voice_station_hub,
                chat_client=app.state.chat_client,
                poll_interval_seconds=scheduler_poll_interval,
                clock=scheduler_clock,
            )
            app.state.routine_scheduler = routine_scheduler
        else:
            routine_scheduler.routine_store = app.state.routine_store
            routine_scheduler.receipt_ledger = app.state.receipt_ledger
            routine_scheduler.approval_store = app.state.approval_store
            routine_scheduler.memory_store = app.state.memory_store
            routine_scheduler.knowledge_retriever = getattr(app.state, "knowledge_retriever", None)
            routine_scheduler.voice_station_hub = app.state.voice_station_hub
            routine_scheduler.chat_client = app.state.chat_client
        harness_optimizer = getattr(app.state, "harness_optimizer", None)
        if not isinstance(harness_optimizer, HarnessOptimizer):
            harness_optimizer = HarnessOptimizer(
                settings=resolved_settings,
                store=app.state.harness_optimizer_store,
                experience_store=app.state.experience_store,
                receipt_ledger=app.state.receipt_ledger,
                chat_client_provider=lambda: getattr(app.state, "chat_client", None),
            )
            app.state.harness_optimizer = harness_optimizer
        else:
            harness_optimizer.store = app.state.harness_optimizer_store
            harness_optimizer.experience_store = app.state.experience_store
            harness_optimizer.receipt_ledger = app.state.receipt_ledger
            harness_optimizer._chat_client_provider = lambda: getattr(app.state, "chat_client", None)
        routine_scheduler.register_handler("morning_digest", morning_digest_composer.handle_routine)
        routine_scheduler.register_handler(
            "harness_optimizer",
            harness_optimizer.handle_scheduled_routine,
        )
        if enable_scheduler:
            routine_scheduler.start()
        try:
            yield
        finally:
            await routine_scheduler.stop()
            await desktop_node_hub.aclose()
            if not vector_sync_task.done():
                vector_sync_task.cancel()
            with suppress(asyncio.CancelledError):
                await vector_sync_task
            active_warmup = getattr(app.state, "warmup_task", warmup_task)
            if active_warmup is not None and not active_warmup.done():
                active_warmup.cancel()
                with suppress(asyncio.CancelledError):
                    await active_warmup
            if owns_client:
                await close_chat_client(getattr(app.state, "chat_client", None))
                await close_shared_http_client()

    application = FastAPI(
        title="ai_agent Personal AI Assistant & Owner Console",
        version="0.2.0",
        lifespan=lifespan,
    )
    application.state.settings = resolved_settings
    application.state.chat_client = chat_client
    application.state.weather_transport = weather_transport
    application.state.weather_clock = weather_clock
    application.state.enable_live_weather_fallback = weather_transport is not None or chat_client is None
    application.state.voice_station_clock = voice_station_clock
    application.state.voice_station_hub = VoiceStationHub(clock=voice_station_clock)
    application.state.owns_chat_client = chat_client is None
    application.state.tool_calling_supported = True
    application.state.tool_messages_supported = True
    application.state.user_store = UserStore(db_file)
    application.state.session_store = SessionStore(db_file)
    application.state.memory_store = MemoryStore(db_file)
    application.state.approval_store = ApprovalStore(db_file)
    application.state.experience_store = ExperienceStore(db_file)
    application.state.harness_optimizer_store = HarnessOptimizerStore(db_file)
    application.state.companion_store = CompanionDeviceStore(db_file)
    initial_companion_hub = CompanionRealtimeHub()
    application.state.companion_hub = initial_companion_hub
    application.state.bridge_store = BridgeStore(db_file)
    application.state.receipt_ledger = ReceiptLedger(
        resolved_settings.data_dir / "audit_receipts.jsonl",
        resolved_settings.data_dir / "keys",
    )
    initial_connector_vault = CredentialVault(resolved_settings.resolved_connector_vault_key_path)
    initial_connector_store = ExternalConnectorStore(
        db_file,
        initial_connector_vault,
        settings=resolved_settings,
    )
    initial_google_oauth = GoogleOAuthManager(
        initial_connector_store,
        application.state.receipt_ledger,
        transport=google_transport,
        clock=google_clock,
    )
    initial_google_connectors = GoogleConnectorsService(initial_google_oauth)
    application.state.connector_vault = initial_connector_vault
    application.state.connector_store = initial_connector_store
    application.state.google_oauth = initial_google_oauth
    application.state.google_connectors = initial_google_connectors
    initial_desktop_store = DesktopConfigStore(db_file, settings=resolved_settings)
    initial_desktop_node_store = DesktopNodeStore(db_file, clock=desktop_node_clock)
    initial_desktop_node_hub = DesktopNodeHub(
        initial_desktop_store,
        initial_desktop_node_store,
        settings=resolved_settings,
        receipt_ledger=application.state.receipt_ledger,
        approval_store=application.state.approval_store,
    )
    application.state.desktop_store = initial_desktop_store
    application.state.desktop_node_store = initial_desktop_node_store
    application.state.desktop_node_hub = initial_desktop_node_hub
    initial_proactive_engine = ProactiveAnnouncementEngine(
        db_path=db_file,
        hub=application.state.voice_station_hub,
        bridge_store=application.state.bridge_store,
        receipt_ledger=application.state.receipt_ledger,
        user_store=application.state.user_store,
        weather_summary_provider=lambda: latest_weather_summary_from_state(application.state),
        clock=proactive_clock if proactive_clock is not None else voice_station_clock,
    )
    application.state.proactive_engine = initial_proactive_engine
    application.state.bridge_alert_listeners = [
        initial_companion_hub.push_bridge_alert,
        initial_proactive_engine.handle_bridge_alert,
    ]
    application.state.routine_store = RoutineStore(db_file)
    initial_digest_composer = MorningDigestComposer(
        settings=resolved_settings,
        db_path=db_file,
        bridge_store=application.state.bridge_store,
        approval_store=application.state.approval_store,
        user_store=application.state.user_store,
        weather_summary_provider=lambda: latest_weather_summary_from_state(application.state),
        weather_fetcher=lambda: refresh_latest_weather_summary(application.state),
        chat_client_provider=lambda: getattr(application.state, "chat_client", None),
    )
    register_google_digest_providers(initial_digest_composer, initial_google_connectors)
    application.state.morning_digest_composer = initial_digest_composer
    initial_routine_scheduler = RoutineScheduler(
        settings=resolved_settings,
        routine_store=application.state.routine_store,
        receipt_ledger=application.state.receipt_ledger,
        approval_store=application.state.approval_store,
        memory_store=application.state.memory_store,
        voice_station_hub=application.state.voice_station_hub,
        chat_client=chat_client,
        poll_interval_seconds=scheduler_poll_interval,
        clock=scheduler_clock,
    )
    initial_harness_optimizer = HarnessOptimizer(
        settings=resolved_settings,
        store=application.state.harness_optimizer_store,
        experience_store=application.state.experience_store,
        receipt_ledger=application.state.receipt_ledger,
        chat_client_provider=lambda: getattr(application.state, "chat_client", None),
    )
    application.state.harness_optimizer = initial_harness_optimizer
    initial_routine_scheduler.register_handler("morning_digest", initial_digest_composer.handle_routine)
    initial_routine_scheduler.register_handler(
        "harness_optimizer",
        initial_harness_optimizer.handle_scheduled_routine,
    )
    application.state.routine_scheduler = initial_routine_scheduler
    if chroma_client is not None or embed_fn is not None:
        ingestor = KnowledgeIngestor(
            resolved_settings,
            chroma_client=chroma_client,
            embed_fn=embed_fn,
        )
        application.state.knowledge_ingestor = ingestor
        application.state.knowledge_retriever = KnowledgeRetriever(ingestor)

    application.include_router(health_router)
    application.include_router(chat_router)
    application.include_router(sessions_router)
    application.include_router(memory_router)
    application.include_router(knowledge_router)
    application.include_router(security_router)
    application.include_router(owner_router)
    application.include_router(scheduler_router)
    application.include_router(connectors_router)
    application.include_router(desktop_router)
    application.include_router(desktop_relay_router)
    application.include_router(experience_router)
    application.include_router(harness_router)
    application.include_router(bridges_router)
    application.include_router(devices_router)
    application.include_router(weather_router)
    application.include_router(voice_station_router)

    ui_dir = resolve_runtime_dir("ui", configured_root=resolved_settings.aegis_runtime_dir)
    if ui_dir.is_dir():
        @application.get("/", include_in_schema=False)
        async def root_redirect() -> RedirectResponse:
            return RedirectResponse(url="/ui/")

        application.mount(
            "/ui",
            StaticFiles(directory=str(ui_dir), html=True),
            name="owner_console",
        )

    return application


app = create_app()


def build_uvicorn_run_kwargs(
    settings: Settings | None = None,
    *,
    reload: bool = False,
) -> dict[str, Any]:
    cfg = settings or Settings()
    ensure_lan_bind_allowed(cfg)
    kwargs: dict[str, Any] = {
        "app": "app.main:app",
        "host": cfg.backend_host,
        "port": cfg.backend_port,
        "reload": reload,
    }
    if reload:
        kwargs["reload_includes"] = ["*.py", ".env"]
    return kwargs


def run_server(*, reload: bool = False) -> None:
    import uvicorn

    kwargs = build_uvicorn_run_kwargs(reload=reload)
    app_target = kwargs.pop("app")
    uvicorn.run(app_target, **kwargs)


if __name__ == "__main__":
    import sys

    run_server(reload="--reload" in sys.argv[1:])

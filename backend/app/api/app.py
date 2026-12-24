from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace

from backend.app.agents.registry import AgentRegistry
from backend.app.cache.manager import CacheManager
from backend.app.cognition.memory_extraction import MemoryCandidateExtractor
from backend.app.conversation.engine import TurnEngine
from backend.app.conversation.session_manager import SessionManager
from backend.app.core.capabilities import FullCapabilityReport, HardwareProfile
from backend.app.core.paths import CONFIG_DIR, DATA_DIR
from backend.app.core.settings import SETTING_ENV_CLASSIFICATION, Settings, load_settings
from backend.app.extensions.store import ExtensionOverlayStore
from backend.app.hardware.preflight import PreflightResult
from backend.app.memory.curation_reconciliation import (
    ReviewOnlyCurationPolicy,
    collect_application_owned_values,
)
from backend.app.memory.episodic import EpisodicMemory
from backend.app.memory.semantic import SemanticMemory
from backend.app.personality.loader import (
    list_personality_profiles_with_errors,
    load_default_personality,
)
from backend.app.personality.schema import PersonalityProfile
from backend.app.routing.runtime_selector import SelectionTrace
from backend.app.runtimes.llm.base import LLMBase
from backend.app.runtimes.stt.barge_in import BargeInDetector
from backend.app.runtimes.stt.base import STTBase
from backend.app.runtimes.stt.stt_runtime import select_stt_runtime
from backend.app.runtimes.tts.base import TTSBase
from backend.app.runtimes.tts.tts_runtime import select_tts_runtime
from backend.app.runtimes.vad import EnergyVADRuntime
from backend.app.runtimes.wake.wake_runtime import select_wake_runtime
from backend.app.services.audio_stream import ResidentAudioStream
from backend.app.services.capability_service import (
    CapabilityService,
    CapabilityServiceError,
    build_agent_handlers,
    build_capability_handlers,
    build_extension_handlers,
    observe_capabilities,
)
from backend.app.services.daemon_registry import DaemonRegistry
from backend.app.services.extension_runtime_service import ExtensionRuntimeService
from backend.app.services.extension_service import ExtensionService, observe_extensions
from backend.app.services.llm_execution_coordinator import LLMExecutionCoordinator
from backend.app.services.llm_provider_profiles import LLMProviderProfileStore
from backend.app.services.llm_provider_service import prepare_llm_providers
from backend.app.services.local_llm_sidecar import LocalLLMSidecarService
from backend.app.services.memory_curation_processor import ReviewOnlyMemoryCurationProcessor
from backend.app.services.memory_curation_service import MemoryCurationService
from backend.app.services.memory_service import MemoryService
from backend.app.services.model_downloads import ModelDownloads
from backend.app.services.operator_config_service import ENV_FILE, OperatorConfigService
from backend.app.services.resident_voice_invocation import (
    ResidentVoiceInvocationService,
    default_utterance_segmenter,
    resident_interruption_chunks,
)
from backend.app.services.search_service import SearchService
from backend.app.services.session_service import SessionService
from backend.app.services.startup_context import ReadinessMap, load_startup_context
from backend.app.services.utterance_segmenter import (
    WAKE_COMMAND_SILENCE_END_S,
    WAKE_COMMAND_TRAILING_PAD_S,
    UtteranceSegmenter,
)
from backend.app.services.wake_monitor import WakeMonitorService
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse


@dataclass(slots=True)
class ApiState:
    report: FullCapabilityReport
    profile: HardwareProfile
    extras: list[str]
    preflight: PreflightResult
    readiness: ReadinessMap
    personality: PersonalityProfile
    stt: STTBase
    tts: TTSBase
    llm: LLMBase
    session_manager: SessionManager
    engine: TurnEngine
    session_service: SessionService
    wake_monitor: WakeMonitorService
    cache_manager: CacheManager
    resident_audio_stream: ResidentAudioStream | None = None
    utterance_segmenter: UtteranceSegmenter | None = None
    resident_voice: ResidentVoiceInvocationService | None = None
    llm_trace: SelectionTrace | None = None
    local_llm_sidecar: LocalLLMSidecarService | None = None
    episodic_memory: EpisodicMemory | None = None
    semantic_memory: SemanticMemory | None = None
    llm_coordinator: LLMExecutionCoordinator | None = None
    memory_curation_service: MemoryCurationService | None = None
    memory_service: MemoryService | None = None
    capability_service: CapabilityService | None = None
    extension_service: ExtensionService | None = None
    extension_runtime: ExtensionRuntimeService | None = None
    agent_registry: AgentRegistry | None = None
    model_downloads: ModelDownloads = field(default_factory=ModelDownloads)


def build_engine(state: ApiState, session_manager: SessionManager | None = None) -> TurnEngine:
    manager = session_manager or state.session_manager
    settings = load_settings()
    return TurnEngine(
        stt=state.stt,
        tts=state.tts,
        llm=state.llm,
        personality=state.personality,
        session_manager=manager,
        cache_manager=state.cache_manager,
        episodic=state.episodic_memory,
        semantic=state.semantic_memory,
        barge_in_detector=BargeInDetector(vad=EnergyVADRuntime(), min_speech_s=0.2, min_speech_chunks=2),
        interruption_audio_chunks=resident_interruption_chunks(state.resident_audio_stream),
        llm_coordinator=state.llm_coordinator,
        search_service=SearchService.configured(settings),
        search_secret_values=_search_secrets(settings),
        capability_service=getattr(state, "capability_service", None),
        extension_runtime=getattr(state, "extension_runtime", None),
        agent_registry=getattr(state, "agent_registry", None),
    )


def _search_secrets(settings: Settings) -> tuple[str, ...]:
    return tuple(str(getattr(settings, key.lower(), "")) for key, classification in SETTING_ENV_CLASSIFICATION.items() if classification == "secret")


def bind_session(state: ApiState, session_manager: SessionManager) -> TurnEngine:
    state.session_manager = session_manager
    state.engine = build_engine(state, session_manager)
    return state.engine


def update_resident_interruption_source(state: ApiState) -> None:
    state.engine.interruption_audio_chunks = resident_interruption_chunks(state.resident_audio_stream)


def build_startup_state() -> ApiState:
    startup = load_startup_context()
    report = startup.report
    profile = startup.profile
    extras = startup.extras
    preflight = startup.preflight
    readiness = startup.readiness
    personality = load_default_personality()
    stt = select_stt_runtime(preflight, profile)
    stt.warmup()
    tts = select_tts_runtime(preflight, profile)
    tts.warmup()
    settings = load_settings()
    llm_startup = prepare_llm_providers(
        profile,
        preflight,
        flags=report.flags,
        settings=settings,
    )
    llm = llm_startup.runtime
    llm_trace = llm_startup.trace
    session_manager = SessionManager()
    cache_manager = CacheManager()
    episodic_memory = EpisodicMemory()
    semantic_memory = SemanticMemory()
    llm_coordinator = LLMExecutionCoordinator()
    resident_audio_stream = ResidentAudioStream()
    utterance_segmenter = default_utterance_segmenter()
    wake_utterance_segmenter = replace(
        utterance_segmenter,
        silence_end_s=WAKE_COMMAND_SILENCE_END_S,
        trailing_pad_s=WAKE_COMMAND_TRAILING_PAD_S,
    )
    memory_service: MemoryService | None = None
    operator_config = OperatorConfigService()
    model_downloads = ModelDownloads()
    agent_registry = AgentRegistry(CONFIG_DIR, DATA_DIR, overlay=ExtensionOverlayStore())
    capability_service = CapabilityService(
        observe=lambda: observe_capabilities(
            settings_provider=load_settings,
            memory_service_provider=lambda: memory_service,
            provider_store_factory=LLMProviderProfileStore,
            operator_config_keys=operator_config.keys,
            env_file=ENV_FILE,
            extension_catalog_present=True,
            agent_registry_provider=lambda: agent_registry,
        ),
        handlers=build_capability_handlers(
            memory_service_provider=lambda: memory_service,
            operator_config=operator_config,
            provider_store_factory=LLMProviderProfileStore,
            env_file=ENV_FILE,
            model_downloads=model_downloads,
            loaded_model_provider=lambda: loaded_model_id(state),
        ),
        evidence_dir=DATA_DIR / "actions",
    )
    extension_runtime = ExtensionRuntimeService(capability_service)
    extension_service = ExtensionService(
        observe=lambda: observe_extensions(
            settings_provider=load_settings,
            personality_provider=list_personality_profiles_with_errors,
            provider_store_factory=LLMProviderProfileStore,
            capability_service_provider=lambda: capability_service,
            runtime_provider=lambda: extension_runtime,
            operator_config_keys=operator_config.keys,
            agent_registry_provider=lambda: agent_registry,
        ),
        session_closer=extension_runtime.close_session,
    )
    engine = TurnEngine(
        stt=stt,
        tts=tts,
        llm=llm,
        personality=personality,
        session_manager=session_manager,
        cache_manager=cache_manager,
        episodic=episodic_memory,
        semantic=semantic_memory,
        barge_in_detector=BargeInDetector(vad=EnergyVADRuntime(), min_speech_s=0.2, min_speech_chunks=2),
        interruption_audio_chunks=resident_interruption_chunks(resident_audio_stream),
        llm_coordinator=llm_coordinator,
        search_service=SearchService.configured(settings),
        search_secret_values=_search_secrets(settings),
        capability_service=capability_service,
        extension_runtime=extension_runtime,
        agent_registry=agent_registry,
    )
    session_service: SessionService
    memory_curation_service = MemoryCurationService(
        semantic_memory=semantic_memory,
        sessions_root=session_manager.sessions_base_dir,
        turns_root=session_manager.turns_base_dir,
        coordinator=llm_coordinator,
        session_is_active=lambda: session_service.is_session_active(),
        processor=ReviewOnlyMemoryCurationProcessor(
            MemoryCandidateExtractor(llm),
            ReviewOnlyCurationPolicy(
                semantic_memory,
                application_owned_values_provider=lambda: (
                    collect_application_owned_values(
                        settings,
                        session_service.active_personality(),
                        profile,
                    )
                ),
            ),
        ),
        runtime_status=lambda: {
            "ready": bool(llm.is_available()),
            "runtime_name": type(llm).__name__,
            "model_id": llm_trace.model_id,
            "serve_profile_id": getattr(llm_trace, "serve_profile_id", None),
            "accelerator": getattr(llm_trace, "accelerator", None),
        },
    )
    memory_service = MemoryService(
        semantic_memory=semantic_memory,
        curation_service=memory_curation_service,
    )
    session_service = SessionService(
        session_manager=session_manager,
        engine=engine,
        engine_factory=lambda manager: bind_session(state, manager),
        semantic_memory=semantic_memory,
        memory_curation_service=memory_curation_service,
        llm_coordinator=llm_coordinator,
    )
    capability_service.bind_handler_provider(
        lambda: {
            # The session service swaps the engine per session, so an agent must run on the
            # current one for the same reason resident voice does.
            **build_agent_handlers(
                agent_registry_provider=lambda: agent_registry,
                engine_provider=lambda: session_service.engine(),
                extension_handler=capability_service.handler,
            ),
            **build_extension_handlers(
                extension_service_provider=lambda: extension_service,
                extension_runtime_provider=lambda: extension_runtime,
            ),
        }
    )
    resident_voice = ResidentVoiceInvocationService(
        session_service=session_service,
        engine_provider=lambda: session_service.engine(),
        resident_stream=resident_audio_stream,
        utterance_segmenter=utterance_segmenter,
        llm_coordinator=llm_coordinator,
    )
    wake_monitor = WakeMonitorService(
        session_service=session_service,
        runtime_factory=lambda: select_wake_runtime(preflight, profile),
        invocation_callback=resident_voice.enqueue,
        resident_stream=resident_audio_stream,
        utterance_segmenter=wake_utterance_segmenter,
    )
    resident_voice.set_invocation_hooks(
        before_invocation=wake_monitor.pause_for_voice_invocation,
        after_invocation=wake_monitor.resume_after_voice_invocation,
    )
    wake_monitor.warmup()
    memory_curation_service.recover_and_reconcile()
    memory_curation_service.start()

    state = ApiState(
        model_downloads=model_downloads,
        report=report,
        profile=profile,
        extras=extras,
        preflight=preflight,
        readiness=readiness,
        personality=personality,
        stt=stt,
        tts=tts,
        llm=llm,
        session_manager=session_manager,
        engine=engine,
        session_service=session_service,
        wake_monitor=wake_monitor,
        cache_manager=cache_manager,
        resident_audio_stream=resident_audio_stream,
        utterance_segmenter=utterance_segmenter,
        resident_voice=resident_voice,
        llm_trace=llm_trace,
        local_llm_sidecar=llm_startup.sidecar,
        episodic_memory=episodic_memory,
        semantic_memory=semantic_memory,
        llm_coordinator=llm_coordinator,
        memory_curation_service=memory_curation_service,
        memory_service=memory_service,
        capability_service=capability_service,
        extension_service=extension_service,
        extension_runtime=extension_runtime,
        agent_registry=agent_registry,
    )
    return state


def install_state(app: FastAPI, state: ApiState) -> None:
    app.state.jarvis_state = state
    runtime = getattr(state, "extension_runtime", None)
    if runtime is not None:
        def execute_extension(work, arguments, operation):
            state.session_service.assert_active_session()
            return state.session_service.engine().run_extension(work, arguments, operation)
        runtime.session_executor = execute_extension


def loaded_model_id(state: ApiState) -> str | None:
    status = state.local_llm_sidecar.status() if state.local_llm_sidecar else None
    return status.model_id if status and status.running else None


def stop_managed_local_llm(state: ApiState | None) -> None:
    if state is None or state.local_llm_sidecar is None:
        return
    state.local_llm_sidecar.stop()
    state.local_llm_sidecar = None


def stop_resident_audio_stream(state: ApiState | None) -> None:
    if state is None or state.resident_audio_stream is None:
        return
    state.resident_audio_stream.stop()


def stop_memory_curation(state: ApiState | None) -> None:
    if state is None or state.memory_curation_service is None:
        return
    state.memory_curation_service.stop(timeout=1.0)


def memory_curation_owns_llm(state: ApiState | None) -> bool:
    coordinator = getattr(state, "llm_coordinator", None)
    if coordinator is None:
        return False
    return bool(coordinator.snapshot()["background_active"])


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        yield
    finally:
        state = getattr(app.state, "jarvis_state", None)
        extension_runtime = getattr(state, "extension_runtime", None)
        if extension_runtime is not None:
            extension_runtime.close()
        session_service = getattr(state, "session_service", None)
        if session_service is not None and session_service.is_session_active():
            session_service.end_session(session_service.session_manager.session_id)
        model_downloads = getattr(state, "model_downloads", None)
        if model_downloads is not None:
            model_downloads.cancel()
        stop_memory_curation(state)
        stop_resident_audio_stream(state)
        if not memory_curation_owns_llm(state):
            stop_managed_local_llm(state)


def install_capability_error_handler(app: FastAPI) -> None:
    # A direct operator request that its capability refuses (schema, policy) keeps the
    # capability service's status and readable message rather than surfacing as a 500.
    @app.exception_handler(CapabilityServiceError)
    async def capability_error(_request: Request, exc: CapabilityServiceError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail()})


def create_app(startup_state: ApiState | None = None) -> FastAPI:
    from backend.app.api.routes import (
        acp_server,
        actions,
        agents,
        config,
        daemon,
        diagnostics,
        extensions,
        health,
        llm_config,
        memory,
        memory_curation,
        personality,
        readiness,
        session,
        status,
        task,
    )

    app = FastAPI(title="JARVISv7 Backend API", version="0.0.1", lifespan=lifespan)
    install_state(app, startup_state or build_startup_state())
    app.state.daemon_registry = DaemonRegistry()
    install_capability_error_handler(app)

    app.include_router(health.router)
    app.include_router(actions.router)
    app.include_router(acp_server.router)
    app.include_router(extensions.router)
    app.include_router(daemon.router)
    app.include_router(readiness.router)
    app.include_router(personality.router)
    app.include_router(session.router)
    app.include_router(task.router)
    app.include_router(diagnostics.router)
    app.include_router(status.router)
    app.include_router(config.router)
    app.include_router(llm_config.router)
    app.include_router(memory.router)
    app.include_router(memory_curation.router)
    app.include_router(agents.router)
    return app

"""Voice Gateway application for durable asynchronous device voice turns."""
from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse, Response
from prometheus_client import generate_latest
from starlette.datastructures import Headers

from backend.src.voice_gateway.agents.base import AgentClient
from backend.src.voice_gateway.agents.config import LLMConfig, LLMConfigError
from backend.src.voice_gateway.agents.openai_client import OpenAICompatibleAgentClient
from backend.src.voice_gateway.agents.prompts import system_prompt
from backend.src.voice_gateway.agents.sessions import AgentSessionStore
from backend.src.voice_gateway.jobs.api import install_voice_job_routes
from backend.src.voice_gateway import accounts
from backend.src.voice_gateway.jobs.auth import parse_device_tokens
from backend.src.voice_gateway.jobs.store import VoiceJobStore
from backend.src.voice_gateway.jobs.worker import VoiceJobWorker
from backend.src.voice_gateway.diagnostics.api import install_diagnostic_routes
from backend.src.voice_gateway.diagnostics.store import DiagnosticsStore
from backend.src.voice_gateway.firmware_updates.api import install_firmware_routes
from backend.src.voice_gateway.health import check_live, check_ready
from backend.src.voice_gateway.config import SecurityConfig, STTConfig, STTConfigError
from backend.src.voice_gateway.logging_config import configure_logging
from backend.src.voice_gateway.text_turns import TextTurnProcessor
from backend.src.voice_gateway.middleware import (
    AuthMiddleware,
    RateLimiter,
    RateLimitMiddleware,
)
from backend.src.voice_gateway.hermes.base import HermesClient
from backend.src.voice_gateway.hermes.stage import HermesStage
from backend.src.voice_gateway.metrics import init_metrics
from backend.src.voice_gateway.pipeline import VoicePipeline
from backend.src.voice_gateway.mobile.api import install_mobile_routes
from backend.src.voice_gateway.mobile.store import MobileStore
from backend.src.voice_gateway.mobile.worker import MobileWorker
from backend.src.voice_gateway.knowledge.store import KnowledgeStore
from backend.src.voice_gateway.knowledge.git_sync import GitSync
from backend.src.voice_gateway.usage.pricing import PricingError, load_rates
from backend.src.voice_gateway.usage.recorder import UsageRecorder
from backend.src.voice_gateway.usage.store import UsageStore
from backend.src.voice_gateway.usage.collector import UsageCollector
from backend.src.voice_gateway.stt.base import STTProvider
from backend.src.voice_gateway.stt.client import OpenAICompatibleSTT
from backend.src.voice_gateway.tts.base import TTSProvider
from backend.src.voice_gateway.cues.cache import CueCache, install_cue_routes
from backend.src.voice_gateway.cues.generation import MP3CueGenerations
from backend.src.voice_gateway.cues.generation_routes import install_mp3_cue_routes
from backend.src.voice_gateway.tts.config import TTSConfig
from backend.src.voice_gateway.tts.marin_profile import profile as marin_profile
from backend.src.voice_gateway.tts.openai_compatible import OpenAICompatibleTTS

logger = logging.getLogger(__name__)
from backend.src.voice_gateway.alice.api import install_alice_routes
from backend.src.voice_gateway.alice.auth import AliceAuthenticator
from backend.src.voice_gateway.alice.config import AliceConfig, AliceConfigError
from backend.src.voice_gateway.alice.store import AliceStore
from backend.src.voice_gateway.alice.worker import AliceWorker

class RequestMetricsMiddleware:
    """Record the four request-level metrics for every request (ТЗ §34).

    Written as a pure ASGI middleware (not ``@app.middleware("http")`` /
    ``BaseHTTPMiddleware``) because ``BaseHTTPMiddleware`` buffers the
    request body through an internal stream, which breaks a client
    disconnect propagating to an endpoint that reads ``request.stream()``
    directly (a known Starlette limitation) — exactly what the voice-turn
    endpoint does. This class wraps ``scope``/``receive``/``send``
    unmodified instead, so streaming and disconnects behave the same as
    with no middleware installed at all.

    The route label is the matched path *template*
    (``scope["route"].path``, a fixed finite set) — never the raw URL
    path, which would be unbounded cardinality (see metrics.py's
    label-discipline note). Unmatched paths (404s, no route resolved) use
    the literal "unmatched" label instead. The ``/metrics`` scrape
    endpoint itself passes through this same middleware like any other
    request — it is not special-cased.
    """

    def __init__(self, app, metrics) -> None:
        self.app = app
        self.metrics = metrics

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        self.metrics.active_requests.inc()
        start = time.perf_counter()
        status = "500"

        async def send_wrapper(message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = str(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            matched_route = scope.get("route")
            route = matched_route.path if matched_route is not None else "unmatched"
            client_id = Headers(scope=scope).get("X-Device-Id", "unknown")
            elapsed = time.perf_counter() - start
            self.metrics.active_requests.dec()
            self.metrics.request_latency.labels(endpoint=route, status=status).observe(elapsed)
            self.metrics.request_count.labels(
                client_id=client_id, route=route, status=status
            ).inc()
            self.metrics.request_count_by_route.labels(route=route).inc()

def _default_stt_provider(usage_recorder: UsageRecorder | None = None) -> STTProvider | None:
    """Build the production STTProvider from environment config (ТЗ §20).

    Returns ``None`` when STT is not configured (``LLM_BASE_URL`` unset) so
    the caller can fall back to this milestone's ingest-only contract — the
    same behavior as before STT was wired in. Only ever consulted when the
    caller did not explicitly inject a provider (tests always pass one
    explicitly, so this path only matters for the production singleton).
    """
    try:
        config = STTConfig.from_env()
    except STTConfigError:
        return None
    return OpenAICompatibleSTT(config, usage_recorder=usage_recorder)


def _default_agent_client(root: Path, usage_recorder: UsageRecorder | None = None) -> AgentClient | None:
    try:
        config = LLMConfig.from_env()
    except LLMConfigError:
        return None
    sessions = AgentSessionStore(root / "llm-sessions.sqlite3",
                                 history_turns=config.history_turns,
                                 history_max_chars=config.history_max_chars)
    return OpenAICompatibleAgentClient(
        config, system_prompt(), sessions=sessions, usage_recorder=usage_recorder
    )


def _unified_speech() -> bool:
    return os.environ.get("ZATEYA_UNIFIED_SPEECH") == "true"


def _default_tts_provider(usage_recorder: UsageRecorder | None = None) -> TTSProvider | None:
    try:
        config = marin_profile("pcm") if _unified_speech() else TTSConfig.from_env(os.environ)
    except ValueError:
        return None
    return OpenAICompatibleTTS(config, usage_recorder=usage_recorder)


def create_app(
    archive_root: str | os.PathLike | None = None,
    stt: STTProvider | None = None,
    hermes: HermesClient | None = None,
    tts: TTSProvider | None = None,
    agent: AgentClient | None = None,
    security: SecurityConfig | None = None,
) -> FastAPI:
    """Build the gateway app.

    ``archive_root`` defaults to ``$ARCHIVE_ROOT`` or ``./archive`` (tests
    pass a tmp dir). ``stt`` / ``hermes`` are optional provider
    dependencies injected by the caller (tests pass fakes explicitly). If
    a provider is not injected, the app builds it from environment config;
    unconfigured stages remain disabled. When STT is unavailable the app
    still boots and a plain audio
    turn still succeeds with 200 + X-Turn-Id — this milestone's ingest-only
    contract ("backend может ответить простым 200 OK без аудио-тела [без
    STT/Hermes/TTS]") is preserved.
    """
    # Structured JSON logging (ТЗ §33): idempotent, safe to call every time
    # create_app() runs (e.g. once per test in this session).
    configure_logging()

    root = Path(os.environ.get("ARCHIVE_ROOT", "archive")) if archive_root is None \
        else Path(archive_root)

    # One metric namespace per app instance (ТЗ §34) so tests can use
    # isolated registries and concurrent apps never share counters.
    metrics = init_metrics()

    usage_store = UsageStore(root / "usage.sqlite3")
    # Preserve readiness semantics: a missing archive root must remain
    # visible as not-ready rather than being created as a side effect.
    if root.exists():
        usage_store.initialize()
    try:
        usage_rates = load_rates(Path(os.environ.get(
            "USAGE_PRICING_PATH", "/data/archive/pricing.yaml"
        )))
    except PricingError:
        logger.warning("usage pricing configuration is invalid; costs are unknown")
        usage_rates = {"version": 1, "rates": []}
    usage_recorder = UsageRecorder(
        usage_store, write_errors=metrics.usage_write_errors, rates=usage_rates
    )

    # Explicit provider injection wins; production providers come from config.
    stt_provider = stt if stt is not None else _default_stt_provider(usage_recorder)

    if agent is not None:
        agent_client = agent
        hermes_client = None
        provider = "injected"
    elif hermes is not None:
        agent_client = None
        hermes_client = hermes
        provider = "injected"
    else:
        agent_client = _default_agent_client(root, usage_recorder)
        hermes_client = None
        provider = "openai_compatible"
    tts_provider = tts if tts is not None else _default_tts_provider(usage_recorder)
    hermes_stage = HermesStage(hermes_client) if hermes_client is not None else None

    job_database = os.environ.get("VOICE_JOB_DATABASE", str(root / "voice-jobs.sqlite"))
    job_store = VoiceJobStore(job_database, root)
    vault_path = os.environ.get("OBSIDIAN_VAULT_PATH")
    knowledge = KnowledgeStore(Path(vault_path), root / "knowledge-state") if vault_path and os.environ.get("VOICE_KNOWLEDGE_ENABLED", "false").lower() == "true" else None
    git_sync = GitSync(Path(vault_path), metrics=metrics) if knowledge is not None else None
    if knowledge is not None and agent_client is None and hermes_client is None:
        raise ValueError("Knowledge capture requires an LLM client")
    shared_text_processor = TextTurnProcessor(
        agent_client, hermes_stage, knowledge=knowledge, git_sync=git_sync,
        usage_recorder=usage_recorder, metrics=metrics,
    )
    mp3_generations = None
    if tts is None:
        mp3_config = marin_profile("mp3") if _unified_speech() else TTSConfig.mp3_from_env(os.environ)
        if mp3_config is not None:
            mp3_provider = OpenAICompatibleTTS(mp3_config, usage_recorder=usage_recorder)
            # Old firmware can present a previous cue generation until the new
            # bank finishes downloading. Never send new replies to its old vendor.
            def provider_for(config):
                if _unified_speech():
                    return mp3_provider
                return OpenAICompatibleTTS(config, usage_recorder=usage_recorder)

            mp3_generations = MP3CueGenerations(root / 'mp3-cue-generations', mp3_provider, mp3_config,
                provider_factory=provider_for)
    mp3_resolver = mp3_generations.resolve_mp3_profile if mp3_generations else None
    pipeline = VoicePipeline(stt_provider, agent_client, hermes_stage, tts_provider,
                             knowledge=knowledge, git_sync=git_sync,
                             text_processor=shared_text_processor,
                             usage_recorder=usage_recorder, resolve_mp3_profile=mp3_resolver)
    job_worker = VoiceJobWorker(job_store, pipeline.run)
    alice_processor = shared_text_processor
    try:
        alice_config = AliceConfig.from_env()
    except AliceConfigError:
        alice_config = AliceConfig(enabled=False, skill_id="", allowed_yandex_id="",
                                   context_device_id="", database=Path("alice.sqlite3"),
                                   archive_root=Path("archive"))
    alice_store: AliceStore | None = None
    alice_worker: AliceWorker | None = None
    alice_auth: AliceAuthenticator | None = None
    if alice_config.enabled:
        alice_store = AliceStore(alice_config.database)
        alice_worker = AliceWorker(alice_store, alice_processor, usage_recorder)
        alice_auth = AliceAuthenticator(allowed_yandex_id=alice_config.allowed_yandex_id,
                                        context_id=alice_config.context_device_id)
    if root.exists():
        metrics.registry.register(UsageCollector(
            usage_store, alice_store.job_counts if alice_store is not None else None
        ))
    app = FastAPI(title="Zateya Voice Gateway", version="0.2.0")
    if accounts.db.enabled():
        accounts.bootstrap()
        device_tokens = accounts.authorize
        accounts.install_login(app)
    else:
        try:
            device_tokens = parse_device_tokens(os.environ.get("VOICE_DEVICE_TOKENS"))
        except ValueError:
            device_tokens = {}
    app.add_middleware(RequestMetricsMiddleware, metrics=metrics)
    app.state.stt_provider = stt_provider
    app.state.hermes_client = hermes_client
    app.state.agent_client = agent_client
    app.state.agent_provider = provider
    app.state.tts_provider = tts_provider
    cue_cache = None
    if tts is None and tts_provider is not None:
        try:
            cue_config = marin_profile("pcm") if _unified_speech() else TTSConfig.from_env(os.environ)
        except ValueError:
            pass
        else:
            cue_cache = CueCache(root / "device-cues", tts_provider, cue_config)
    app.state.cue_cache = cue_cache
    app.state.cue_task = None
    app.state.mp3_generations = mp3_generations
    app.state.mp3_cue_task = None
    install_mp3_cue_routes(app, mp3_generations, device_tokens)
    install_cue_routes(app, cue_cache, device_tokens)
    app.state.voice_job_store = job_store
    diagnostics_store = DiagnosticsStore(root / "diagnostics.sqlite")
    app.state.diagnostics_store = diagnostics_store
    app.state.usage_store = usage_store
    app.state.usage_recorder = usage_recorder
    app.state.voice_job_worker = job_worker
    app.state.knowledge_git_sync = git_sync
    app.state.knowledge_git_task = None
    app.state.review_task = None
    app.state.alice_store = alice_store
    app.state.alice_worker = alice_worker
    if alice_config.enabled and alice_store is not None and alice_worker is not None and alice_auth is not None:
        install_alice_routes(app, alice_config, alice_store, alice_worker, alice_auth)

    async def reset_device(device_id: str):
        if agent_client is None or not hasattr(agent_client, "reset"):
            raise HTTPException(status_code=503, detail={"error": "agent_reset_unavailable"})
        await agent_client.reset(device_id)
        if shared_text_processor.dialogue is not None:
            shared_text_processor.dialogue.reset(device_id)

    install_voice_job_routes(
        app, job_store, job_worker, device_tokens, reset_device=reset_device,
        resolve_mp3_profile=mp3_resolver, knowledge=knowledge,
        git_status=(lambda: {
            "status": git_sync.last_result.get("status", "idle"),
            "commit": git_sync.last_result.get("commit"),
            "updates": git_sync.last_result.get("updates", 0),
        }) if git_sync is not None else None,
    )
    from .live_knowledge import install_commands
    mobile_store = MobileStore(job_database, root, shared_text_processor.dialogue, initialize=False)
    mobile_worker = MobileWorker(mobile_store, shared_text_processor, stt_provider, tts_provider)
    install_mobile_routes(app, mobile_store, mobile_worker, device_tokens)
    install_commands(app, shared_text_processor, device_tokens, root)
    install_diagnostic_routes(app, diagnostics_store, device_tokens)
    install_firmware_routes(
        app, Path(os.environ.get("FIRMWARE_RELEASE_ROOT", "/data/firmware")),
        device_tokens,
    )

    @app.on_event("startup")
    async def start_voice_jobs() -> None:
        if mp3_generations is not None:
            app.state.mp3_cue_task = asyncio.create_task(mp3_generations.run(), name="mp3-device-cues")
        if cue_cache is not None:
            app.state.cue_task = asyncio.create_task(cue_cache.run(), name="device-cue")
        await job_worker.start()
        mobile_store.initialize()
        await mobile_worker.start()
        if alice_worker is not None:
            await alice_worker.start()
        if git_sync is not None:
            from .knowledge.review_exchange import Exchange
            from .knowledge.review_page import run_publisher
            if Exchange.available():
                app.state.review_task = asyncio.create_task(run_publisher(knowledge), name="review-page")
            app.state.knowledge_git_task = asyncio.create_task(git_sync.run(), name="knowledge-git-sync")

    @app.on_event("shutdown")
    async def close_agent_client() -> None:
        if app.state.mp3_cue_task is not None:
            app.state.mp3_cue_task.cancel()
            await asyncio.gather(app.state.mp3_cue_task, return_exceptions=True)
        if app.state.cue_task is not None:
            app.state.cue_task.cancel()
            await asyncio.gather(app.state.cue_task, return_exceptions=True)
        if app.state.review_task is not None:
            app.state.review_task.cancel()
            await asyncio.gather(app.state.review_task, return_exceptions=True)
        if app.state.knowledge_git_task is not None:
            app.state.knowledge_git_task.cancel()
            await asyncio.gather(app.state.knowledge_git_task, return_exceptions=True)
        if alice_worker is not None:
            await alice_worker.close()
        if alice_auth is not None:
            await alice_auth.aclose()
        await mobile_worker.close()
        await job_worker.close()
        await pipeline.close()
        if mp3_generations is not None:
            for provider in mp3_generations._providers.values():
                provider.close()
        if agent_client is not None:
            close = getattr(agent_client, "close", None)
            if close is not None:
                await close()

    @app.get("/health")
    async def health() -> dict:
        """Liveness/readiness probe (ТЗ §15.1)."""
        return {
            "status": "ok",
            "service": "voice-gateway",
            "version": app.version,
        }

    @app.get("/health/live")
    async def health_live() -> dict:
        """Liveness probe (ТЗ §35): process alive, nothing else."""
        return check_live()

    @app.get("/health/ready")
    async def health_ready() -> JSONResponse:
        """Readiness probe (ТЗ §35): config loaded + archive writable.

        Readiness must not depend on the momentary availability of
        Hermes/STT/TTS (ТЗ §35) — no network calls here, ever, so a
        hung provider cannot create a restart loop. The notes vault is
        probed and reported but never blocking (writable/optional, ТЗ
        §25).
        """
        report = check_ready(
            archive_root=root,
            note_root=os.environ.get("OBSIDIAN_VAULT_PATH"),
            env=os.environ,
        )
        try:
            LLMConfig.from_env()
            llm_config_valid = True
        except LLMConfigError:
            llm_config_valid = agent is not None or hermes is not None
        if not llm_config_valid:
            payload = report.as_dict()
            payload["status"] = "not_ready"
            payload["checks"]["config"] = "error:LLM_BASE_URL or LLM_MODEL is invalid"
            return JSONResponse(status_code=503, content=payload)
        return JSONResponse(
            status_code=200 if report.ready else 503,
            content=report.as_dict(),
        )

    @app.get("/metrics")
    async def metrics_endpoint() -> Response:
        """Prometheus scrape endpoint (ТЗ §34)."""
        payload = await asyncio.to_thread(generate_latest, metrics.registry)
        return Response(content=payload, media_type="text/plain; version=0.0.4")

    security = security if security is not None else SecurityConfig.from_env()
    rate_limiter = RateLimiter(security.rate_limit, security.rate_period)
    app.state.rate_limiter = rate_limiter
    app.add_middleware(
        RateLimitMiddleware, config=security, limiter=rate_limiter
    )
    app.add_middleware(AuthMiddleware, config=security)

    return app


app = create_app()

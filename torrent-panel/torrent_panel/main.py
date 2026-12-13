"""Torrent Panel – FastAPI application entry point."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import asyncio
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from common import build_csp, RateLimiter
from common.monitoring import init_sentry
from common.csrf import csrf_cookie_matches, csrf_token_is_valid
from common.performance import JobManager, safe_error

from .config import (
    ACTIVITY_PUBLIC_PREFIX,
    AUTO_RELINK_ENABLED,
    AUTO_RELINK_INTERVAL_SECONDS,
    AUTOMATION_RULES_STATE_PATH,
    CONSOLE_PREFIXES,
    FLOWS_HOST_INTERFACE,
    FLOWS_SAMPLE_LIMIT,
    FLOWS_WINDOW_SECONDS,
    HEALTH_PUBLIC_PREFIX,
    JOB_MAX_PENDING,
    JOB_MAX_WORKERS,
    JOB_RETENTION,
    JOB_STATE_PATH,
    MAX_RATE_KEYS,
    MEDIA_PUBLIC_PREFIX,
    NOTIFICATION_STATE_PATH,
    LIBRARY_ORGANIZER_RUNS_PATH,
    LIBRARY_INVENTORY_CACHE_TTL_SECONDS,
    ORGANIZER_RESUME_POLL_SECONDS,
    ORGANIZER_RESUME_STATE_PATH,
    PROCESSING_PUBLIC_PREFIX,
    PROWLARR_PANEL_PUBLIC_PREFIX,
    PUBLIC_PREFIX,
    RATE_LIMIT_CALLS,
    RATE_LIMIT_SECONDS,
    RATIO_ALERT_THRESHOLD,
    RATIO_MONITOR_STATE_PATH,
    STATIC_DIR,
    STATS_HISTORY_DAYS,
    STATS_PUBLIC_PREFIX,
    STATS_STATE_PATH,
    STATS_PERSIST_DEBOUNCE_SECONDS,
    STATS_SAMPLE_INTERVAL_SECONDS,
    STORAGE_PUBLIC_PREFIX,
    TRACKER_STATS_STATE_PATH,
    TRACKER_STATS_PERSIST_DEBOUNCE_SECONDS,
)
from .qbittorrent import QbitConfig, QBittorrentClient, QbitError
from .routes.automations import router as automations_router
from .routes.csrf_guard import (
    cleanup_csrf_tokens,
    client_key,
    require_action_guard,
)
from .routes.dashboard import router as dashboard_router
from .routes.events import router as events_router
from .routes.jobs import router as jobs_router
from .routes.media_automation import router as media_automation_router
from .routes.notifications import router as notifications_router
from .routes.torrents import (
    invalidate_tracker_index,
    qbit_error_response,
    router as torrents_router,
    validate_hash,
    validate_magnet,
)
from .services.automations import AutomationRuleStore
from .services.auto_relink import AutoRelinkManager
from .services.flows import (
    FlowHistory,
    HostNetworkSampler,
    LiveFlowMonitor,
    RequestFlowMonitor,
)
from .services.media_automation import (
    build_media_automation_config,
    MediaAutomationConfig,
    MediaAutomationError,
    MediaAutomationManager,
)
from .services.notifications import NotificationCenter
from .services.organization_runs import OrganizationRunStore
from .services.organizer import LibraryInventoryCache, VerifiedResumeManager
from .services.metadata import MediaMetadataResolver
from .services.ratio_monitor import RatioMonitor
from .services.stats import StatsStore, sample_transfer_stats
from .services.tracker_stats import TrackerStatsStore
from .services.monitoring import close_http_clients, initialize_http_clients
from .services.live import VALID_TOPICS, build_live_hub
from logging import basicConfig, getLogger


basicConfig(level=os.getenv("TORRENT_PANEL_LOG_LEVEL", "INFO"))
logger = getLogger("torrent_panel")


def build_client() -> QBittorrentClient:
    return QBittorrentClient(
        QbitConfig(
            url=os.getenv("QBITTORRENT_URL", "http://127.0.0.1:16141"),
            username=os.getenv("QBITTORRENT_USERNAME", ""),
            password=os.getenv("QBITTORRENT_PASSWORD", ""),
            timeout_seconds=float(os.getenv("QBITTORRENT_TIMEOUT_SECONDS", "8")),
        )
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    await initialize_http_clients()
    await app.state.section_hub.start()
    await app.state.media_automation.start()
    await app.state.auto_relink.start()
    stats_task = asyncio.create_task(sample_transfer_stats(app, STATS_SAMPLE_INTERVAL_SECONDS), name="transfer-statistics")
    yield
    stats_task.cancel()
    with suppress(asyncio.CancelledError):
        await stats_task
    await app.state.section_hub.stop()
    await app.state.auto_relink.stop()
    await app.state.media_automation.stop()
    await app.state.job_manager.close()
    getattr(app.state.stats, "flush", lambda: None)()
    getattr(app.state.tracker_stats, "flush", lambda: None)()
    await close_http_clients()
    await app.state.qbit.close()
    await app.state.section_hub.close()


init_sentry(os.getenv("SENTRY_DSN", ""), os.getenv("SENTRY_ENVIRONMENT", "production"))

app = FastAPI(title="Torrent Panel", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


def _asset_version() -> str:
    manifest_path = STATIC_DIR / "dist" / "asset-version.json"
    expected_order = (
        "app.min.css",
        "console.min.css",
        "app.min.js",
        "console.min.js",
    )
    expected_files = set(expected_order)
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict):
            return "invalid"
        version = str(manifest.get("version") or "")
        files = manifest.get("files")
        if (
            len(version) != 12
            or any(character not in "0123456789abcdef" for character in version)
            or not isinstance(files, dict)
            or set(files) != expected_files
        ):
            return "invalid"
        combined = hashlib.sha256()
        for relative in expected_order:
            expected = files[relative]
            if (
                not isinstance(expected, str)
                or len(expected) != 64
                or any(character not in "0123456789abcdef" for character in expected)
            ):
                return "invalid"
            actual = hashlib.sha256(
                (STATIC_DIR / "dist" / relative).read_bytes()
            ).hexdigest()
            if actual != expected:
                return "invalid"
            combined.update(expected.encode("ascii"))
        if combined.hexdigest()[:12] != version:
            return "invalid"
        return version
    except (OSError, TypeError, ValueError):
        return "invalid"


ASSET_VERSION = _asset_version()

_COMMON_CSS_DIR = Path(sys.modules["common"].__file__).resolve().parent / "css"
app.mount("/common/css", StaticFiles(directory=str(_COMMON_CSS_DIR)), name="common-css")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
if PUBLIC_PREFIX:
    app.mount(f"{PUBLIC_PREFIX}/static", StaticFiles(directory=STATIC_DIR), name="prefixed-static")
for prefix in CONSOLE_PREFIXES:
    if prefix:
        app.mount(f"{prefix}/static", StaticFiles(directory=STATIC_DIR), name=f"{prefix.strip('/').replace('-', '_')}_static")

app.state.qbit = build_client()
app.state.flow_monitor = RequestFlowMonitor(
    window_seconds=FLOWS_WINDOW_SECONDS,
    prefixes=(*CONSOLE_PREFIXES, PUBLIC_PREFIX),
)
app.state.live_flows = LiveFlowMonitor(window_seconds=FLOWS_WINDOW_SECONDS)
app.state.flow_history = FlowHistory(limit=FLOWS_SAMPLE_LIMIT)
app.state.host_network = HostNetworkSampler(interface=FLOWS_HOST_INTERFACE)


def _job_error(exc: BaseException) -> dict[str, str]:
    if isinstance(exc, QbitError):
        return safe_error(
            code=exc.code,
            message=exc.public_message,
            recovery=exc.recovery,
        )
    return safe_error()


app.state.job_manager = JobManager(
    max_workers=JOB_MAX_WORKERS,
    max_pending=JOB_MAX_PENDING,
    retention=JOB_RETENTION,
    state_path=JOB_STATE_PATH,
    error_factory=_job_error,
)
app.state.section_hub = build_live_hub(app, app.state.job_manager)
# Shared organizer dependencies, created before the media automation so its
# automatic organization runs under the same lock/cache/resolver as manual.
app.state.organize_lock = asyncio.Lock()
app.state.library_inventory = LibraryInventoryCache(LIBRARY_INVENTORY_CACHE_TTL_SECONDS)
app.state.metadata_resolver = MediaMetadataResolver()
app.state.media_automation = MediaAutomationManager(
    app.state.qbit,
    build_media_automation_config(),
    organize_lock=app.state.organize_lock,
    metadata_resolver=app.state.metadata_resolver,
    inventory_cache=app.state.library_inventory,
)
app.state.notifications = NotificationCenter(NOTIFICATION_STATE_PATH)
app.state.auto_relink = AutoRelinkManager(
    app.state.qbit,
    app.state.notifications,
    enabled=AUTO_RELINK_ENABLED,
    interval_seconds=AUTO_RELINK_INTERVAL_SECONDS,
)
app.state.verified_resume = VerifiedResumeManager(
    app.state.qbit,
    ORGANIZER_RESUME_STATE_PATH,
    poll_seconds=ORGANIZER_RESUME_POLL_SECONDS,
)
app.state.organization_runs = OrganizationRunStore(LIBRARY_ORGANIZER_RUNS_PATH)
app.state.automation_rules = AutomationRuleStore(AUTOMATION_RULES_STATE_PATH)
app.state.tracker_stats = TrackerStatsStore(
    TRACKER_STATS_STATE_PATH, persist_debounce_seconds=TRACKER_STATS_PERSIST_DEBOUNCE_SECONDS
)
app.state.stats = StatsStore(
    STATS_STATE_PATH, history_days=STATS_HISTORY_DAYS, persist_debounce_seconds=STATS_PERSIST_DEBOUNCE_SECONDS
)
app.state.ratio_monitor = RatioMonitor(RATIO_MONITOR_STATE_PATH, threshold=RATIO_ALERT_THRESHOLD)
app.state.csrf_tokens = {}
app.state.action_limiter = RateLimiter(
    max_calls=RATE_LIMIT_CALLS,
    period_seconds=RATE_LIMIT_SECONDS,
    max_keys=MAX_RATE_KEYS,
)
app.state.service_checks = {}


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    if request.method != "GET":
        # Mutations must be visible to the next user refresh, regardless of
        # which route performed them.
        from .services.monitoring import invalidate_monitoring_caches
        invalidate_monitoring_caches(request.app)
        invalidate_tracker_index()
        for topic in VALID_TOPICS:
            request.app.state.section_hub.invalidate(topic)
    response.headers["Content-Security-Policy"] = build_csp()
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "accelerometer=(), autoplay=(), camera=(), geolocation=(), gyroscope=(), magnetometer=(), microphone=(), payment=(), usb=()"
    response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains; preload"
    is_versioned_asset = (
        "/static/dist/" in request.url.path
        and request.query_params.get("v") == ASSET_VERSION
        and ASSET_VERSION != "invalid"
    )
    if is_versioned_asset:
        response.headers["Cache-Control"] = "private, max-age=31536000, immutable"
    elif "/static/dist/" in request.url.path:
        response.headers["Cache-Control"] = "private, no-cache"
    elif (
        "/api/" in request.url.path
        or request.url.path == "/"
        or request.url.path.endswith("/")
        or request.url.path.endswith("/config.js")
    ):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.middleware("http")
async def collect_flow_metrics(request: Request, call_next):
    """Record bounded HTTP aggregates without ever affecting the response."""
    started = time.perf_counter()
    response = await call_next(request)
    try:
        route = request.scope.get("route")
        route_path = str(getattr(route, "path", "") or "")
        content_length = response.headers.get("content-length")
        try:
            bytes_out = int(content_length) if content_length else 0
        except (TypeError, ValueError):
            bytes_out = 0
        request.app.state.flow_monitor.record(
            route_path=route_path,
            request_path=request.url.path,
            method=request.method,
            status=response.status_code,
            duration_ms=(time.perf_counter() - started) * 1000,
            bytes_out=bytes_out,
        )
    except Exception:
        # Telemetry is best-effort and must never break a request.
        pass
    return response


def error_detail(code: str, message: str, recovery: str) -> dict[str, str]:
    from common import error_detail as _ed
    return _ed(code, message, recovery)


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/config.js")
async def config_js() -> PlainTextResponse:
    return PlainTextResponse(
        "\n".join(
            [
                "window.__TORRENT_PANEL_CONFIG__ = {",
                f'  publicPrefix: "{PUBLIC_PREFIX or ""}",',
                f'  torrentPanelPrefix: "{PUBLIC_PREFIX or ""}",',
                f'  prowlarrPanelPrefix: "{PROWLARR_PANEL_PUBLIC_PREFIX or ""}",',
                f'  cloudPanelPrefix: "{os.getenv("CLOUD_PANEL_PUBLIC_PREFIX", "/cloud-panel").rstrip("/")}",',
                f'  activityPrefix: "{ACTIVITY_PUBLIC_PREFIX or ""}",',
                f'  storagePrefix: "{STORAGE_PUBLIC_PREFIX or ""}",',
                f'  mediaPrefix: "{MEDIA_PUBLIC_PREFIX or ""}",',
                f'  healthPrefix: "{HEALTH_PUBLIC_PREFIX or ""}",',
                f'  statsPrefix: "{STATS_PUBLIC_PREFIX or ""}",',
                f'  processingPrefix: "{PROCESSING_PUBLIC_PREFIX or ""}",',
                "};",
            ]
        ),
        media_type="application/javascript",
    )


def _console_config_js(section: str, prefix: str) -> PlainTextResponse:
    return PlainTextResponse(
        "\n".join(
            [
                "window.__DASHBOARD_CONSOLE_CONFIG__ = {",
                f'  section: "{section}",',
                f'  publicPrefix: "{prefix}",',
                f'  apiPrefix: "{prefix}/api",',
                f'  torrentPanelPrefix: "{PUBLIC_PREFIX or ""}",',
                f'  prowlarrPanelPrefix: "{PROWLARR_PANEL_PUBLIC_PREFIX or ""}",',
                f'  cloudPanelPrefix: "{os.getenv("CLOUD_PANEL_PUBLIC_PREFIX", "/cloud-panel").rstrip("/")}",',
                f'  activityPrefix: "{ACTIVITY_PUBLIC_PREFIX or ""}",',
                f'  storagePrefix: "{STORAGE_PUBLIC_PREFIX or ""}",',
                f'  mediaPrefix: "{MEDIA_PUBLIC_PREFIX or ""}",',
                f'  healthPrefix: "{HEALTH_PUBLIC_PREFIX or ""}",',
                f'  statsPrefix: "{STATS_PUBLIC_PREFIX or ""}",',
                f'  processingPrefix: "{PROCESSING_PUBLIC_PREFIX or ""}",',
                "};",
            ]
        ),
        media_type="application/javascript",
    )


if PUBLIC_PREFIX:

    @app.get(PUBLIC_PREFIX)
    async def prefixed_index_redirect() -> RedirectResponse:
        return RedirectResponse(url=f"{PUBLIC_PREFIX}/", status_code=308)

    @app.get(f"{PUBLIC_PREFIX}/")
    async def prefixed_index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get(f"{PUBLIC_PREFIX}/config.js")
    async def prefixed_config_js() -> PlainTextResponse:
        return await config_js()


def register_console_page(prefix: str, section: str, filename: str) -> None:
    if not prefix:
        return

    @app.get(prefix)
    async def _console_redirect(_prefix: str = prefix) -> RedirectResponse:
        return RedirectResponse(url=f"{_prefix}/", status_code=308)

    @app.get(f"{prefix}/")
    async def _console_index(_filename: str = filename) -> FileResponse:
        return FileResponse(STATIC_DIR / _filename)

    @app.get(f"{prefix}/config.js")
    async def _console_config(_section: str = section, _prefix: str = prefix) -> PlainTextResponse:
        return _console_config_js(_section, _prefix)


register_console_page(ACTIVITY_PUBLIC_PREFIX, "activity", "activity.html")
register_console_page(STORAGE_PUBLIC_PREFIX, "storage", "storage.html")
register_console_page(MEDIA_PUBLIC_PREFIX, "media", "media.html")
register_console_page(HEALTH_PUBLIC_PREFIX, "health", "health.html")
register_console_page(STATS_PUBLIC_PREFIX, "stats", "stats.html")
register_console_page(PROCESSING_PUBLIC_PREFIX, "processing", "processing.html")


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


if PUBLIC_PREFIX:

    @app.get(f"{PUBLIC_PREFIX}/healthz")
    async def prefixed_healthz() -> dict[str, str]:
        return await healthz()


@app.get("/readyz")
async def readyz() -> dict[str, str]:
    try:
        await app.state.qbit.ready()
    except QbitError as exc:
        raise qbit_error_response(exc) from exc
    return {"status": "ready"}


if PUBLIC_PREFIX:

    @app.get(f"{PUBLIC_PREFIX}/readyz")
    async def prefixed_readyz() -> dict[str, str]:
        return await readyz()


# Include all routers under /api and prefixed variants
app.include_router(torrents_router, prefix="/api")
app.include_router(dashboard_router, prefix="/api")
app.include_router(events_router, prefix="/api")
app.include_router(jobs_router, prefix="/api")
app.include_router(media_automation_router, prefix="/api")
app.include_router(notifications_router, prefix="/api")
app.include_router(automations_router, prefix="/api")

if PUBLIC_PREFIX:
    app.include_router(torrents_router, prefix=f"{PUBLIC_PREFIX}/api")
    app.include_router(dashboard_router, prefix=f"{PUBLIC_PREFIX}/api")
    app.include_router(events_router, prefix=f"{PUBLIC_PREFIX}/api")
    app.include_router(jobs_router, prefix=f"{PUBLIC_PREFIX}/api")
    app.include_router(media_automation_router, prefix=f"{PUBLIC_PREFIX}/api")
    app.include_router(notifications_router, prefix=f"{PUBLIC_PREFIX}/api")
    app.include_router(automations_router, prefix=f"{PUBLIC_PREFIX}/api")

for prefix in CONSOLE_PREFIXES:
    if prefix:
        app.include_router(dashboard_router, prefix=f"{prefix}/api")
        app.include_router(events_router, prefix=f"{prefix}/api")
        app.include_router(jobs_router, prefix=f"{prefix}/api")
        app.include_router(notifications_router, prefix=f"{prefix}/api")
        app.include_router(media_automation_router, prefix=f"{prefix}/api")

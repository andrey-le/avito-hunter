#!/usr/bin/env python3
"""Local FastAPI UI for Avito Hunter.

The web server never runs Playwright itself.  Manual runs are queued through
the existing scheduler process, which keeps a single sequential collector.
"""

from __future__ import annotations

import inspect
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time as _time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, field_validator
from starlette.background import BackgroundTask

import avito_db
import ai_analysis
import ai_analysis_service
import ai_provider
import app_paths
import auth
import backup_service
import maintenance
import proxy_manager
import scheduler as scheduler_module
import scheduler_manager as scheduler_manager_module
import secret_store
import telegram_notifier

ROOT = Path(__file__).resolve().parent
TEMPLATES_DIR = ROOT / "templates"
STATIC_DIR = ROOT / "static"
DEFAULT_DB_PATH = ROOT / "avito_hunter.db"
SCHEDULER_LOG = ROOT / "scheduler.log"
STOP_FILE = ROOT / "scheduler.stop"

HOST = "127.0.0.1"
PORT = 8000
_START_LOCK = threading.Lock()
AI_LOGGER = logging.getLogger("avito_ai")


def _static_version() -> str:
    """Return a cache-busting version for the static assets.

    Both the script and the stylesheet are hashed by mtime: changing only the
    CSS must invalidate the browser cache too.
    """
    latest = 0
    for relative in ("js/app.js", "css/style.css"):
        try:
            latest = max(latest, int((STATIC_DIR / relative).stat().st_mtime))
        except OSError:
            continue
    return str(latest)


class SearchCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    url: str = Field(min_length=1, max_length=2000)
    interval_minutes: int = Field(default=60, ge=1, le=10080)
    enabled: bool = True
    ai_profile_id: int | None = None
    telegram_enabled: bool = True
    ai_filter_enabled: bool = False
    ai_min_score: int | None = Field(default=None, ge=0, le=100)
    ai_allowed_verdicts: list[str] = Field(default_factory=list)
    ai_unanalyzed_policy: str = "send"
    telegram_profile_ids: list[int] = Field(default_factory=list)
    telegram_bindings: list[TelegramBindingUpdate] = Field(
        default_factory=list
    )

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        value = value.strip()
        if not value.startswith(("http://", "https://")):
            raise ValueError("URL must start with http:// or https://")
        return value

    @field_validator("ai_unanalyzed_policy")
    @classmethod
    def validate_policy(cls, value: str) -> str:
        if value not in ("send", "skip"):
            raise ValueError("ai_unanalyzed_policy must be send or skip")
        return value

    @field_validator("ai_allowed_verdicts")
    @classmethod
    def validate_verdicts(cls, value: list[str]) -> list[str]:
        for verdict in value:
            if verdict not in ai_analysis.VERDICTS:
                raise ValueError(f"Unsupported AI verdict: {verdict}")
        return value


class SearchUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    url: str | None = Field(default=None, min_length=1, max_length=2000)
    interval_minutes: int | None = Field(default=None, ge=1, le=10080)
    enabled: bool | None = None
    ai_profile_id: int | None = None
    clear_ai_profile: bool = False
    telegram_enabled: bool | None = None
    ai_filter_enabled: bool | None = None
    ai_min_score: int | None = Field(default=None, ge=0, le=100)
    ai_allowed_verdicts: list[str] | None = None
    ai_unanalyzed_policy: str | None = None
    telegram_profile_ids: list[int] | None = None
    telegram_bindings: list[TelegramBindingUpdate] | None = None

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value.startswith(("http://", "https://")):
            raise ValueError("URL must start with http:// or https://")
        return value

    @field_validator("ai_unanalyzed_policy")
    @classmethod
    def validate_policy(cls, value: str | None) -> str | None:
        if value is not None and value not in ("send", "skip"):
            raise ValueError("ai_unanalyzed_policy must be send or skip")
        return value

    @field_validator("ai_allowed_verdicts")
    @classmethod
    def validate_verdicts(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        for verdict in value:
            if verdict not in ai_analysis.VERDICTS:
                raise ValueError(f"Unsupported AI verdict: {verdict}")
        return value


class TelegramSettingsUpdate(BaseModel):
    bot_name: str = Field(default="", max_length=200)
    chat_id: str = Field(default="", max_length=100)
    bot_token: str | None = Field(default=None, max_length=500)
    clear_token: bool = False
    enabled: bool = False
    notify_new: bool = False
    notify_price_drop: bool = False
    notify_reserved: bool = False
    notify_errors: bool = False
    notify_429: bool = False
    exclude_reserved: bool = False
    exclude_delivery: bool = False
    # Telegram transport (stage TG-1).  ``None`` keeps the stored value.
    proxy_mode: str | None = None
    proxy_selection: str | None = None
    proxy_selected: str | None = Field(default=None, max_length=2048)
    proxy_require_check: bool | None = None


class TelegramProfileCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    chat_id: str = Field(default="", max_length=100)
    bot_token: str | None = Field(default=None, max_length=500)
    enabled: bool = True


class TelegramProfileUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    chat_id: str | None = Field(default=None, max_length=100)
    bot_token: str | None = Field(default=None, max_length=500)
    enabled: bool | None = None


class TelegramBindingUpdate(BaseModel):
    profile_id: int
    notify_new_listings: bool = True
    notify_ai_analyzed: bool = False
    notify_ai_passed: bool = False
    min_ai_score: int | None = Field(default=None, ge=0, le=100)
    notify_price_drop: bool = True
    notify_reserved: bool = True
    notify_errors: bool = True
    notify_429: bool = True


class TimezoneUpdate(BaseModel):
    timezone: str = Field(min_length=1, max_length=100)


class AISettingsUpdate(BaseModel):
    provider_name: str = Field(default="AI Provider", max_length=200)
    base_url: str = Field(default="", max_length=2000)
    model: str = Field(default="", max_length=200)
    temperature: float = Field(default=0.1, ge=0, le=2)
    max_tokens: int = Field(default=4096, ge=1, le=200000)
    timeout_seconds: int = Field(default=120, ge=1, le=600)
    api_key: str | None = Field(default=None, max_length=2000)
    clear_api_key: bool = False

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if value and not value.startswith(("http://", "https://")):
            raise ValueError("Base URL must start with http:// or https://")
        return value


class AIAutoSettingsUpdate(BaseModel):
    enabled: bool = False
    max_per_cycle: int | None = Field(default=None, ge=1, le=50)
    timeout_seconds: int | None = Field(default=None, ge=10, le=600)


class StorageSettingsUpdate(BaseModel):
    log_max_bytes: int | None = Field(
        default=None, ge=1024 * 1024, le=1024 ** 3
    )
    log_backup_count: int | None = Field(default=None, ge=1, le=50)
    results_retention_days: int | None = Field(default=None, ge=0, le=3650)
    results_max_bytes: int | None = Field(default=None, ge=0, le=1024 ** 4)
    backups_retention_days: int | None = Field(default=None, ge=0, le=3650)
    backups_keep_last: int | None = Field(default=None, ge=1, le=100)


class BrowserSettingsUpdate(BaseModel):
    ua_override: bool | None = None
    user_agent: str | None = Field(default=None, max_length=1024)
    visible: bool | None = None
    manual_timeout_seconds: int | None = Field(default=None, ge=30, le=3600)
    captcha_pause_minutes: int | None = Field(default=None, ge=0, le=1440)
    super_debug_enabled: bool | None = None


class BackupExportRequest(BaseModel):
    password: str = Field(default="", max_length=1024)


class ProxySettingsUpdate(BaseModel):
    list_text: str | None = Field(default=None, max_length=20000)
    mode: str | None = None
    selected: str | None = Field(default=None, max_length=2048)
    check_timeout_seconds: int | None = Field(default=None, ge=3, le=60)


class ProxyParseRequest(BaseModel):
    list_text: str = Field(default="", max_length=20000)


class ProxyCheckRequest(BaseModel):
    list_text: str = Field(default="", max_length=20000)
    timeout: int | None = Field(default=None, ge=3, le=60)
    index: int | None = Field(default=None, ge=0)


class ScheduleJitterUpdate(BaseModel):
    jitter_seconds: int = Field(ge=0, le=3600)


class AuthSetupRequest(BaseModel):
    password: str = Field(min_length=1, max_length=1024)
    confirm: str = Field(default="", max_length=1024)


class AuthLoginRequest(BaseModel):
    password: str = Field(min_length=1, max_length=1024)


class AuthChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=1024)
    new_password: str = Field(min_length=1, max_length=1024)


class BrowserManualAction(BaseModel):
    action: str = Field(pattern="^(continue|cancel)$")


class AIProfileCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    prompt: str = Field(min_length=1, max_length=20000)
    enabled: bool = True


class AIProfileUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    prompt: str | None = Field(default=None, min_length=1, max_length=20000)
    enabled: bool | None = None


class AIProfileTestRequest(BaseModel):
    avito_id: str = Field(min_length=1, max_length=200)


class AIAnalysisRequest(BaseModel):
    profile_id: int | None = None


class CleanupRequest(BaseModel):
    confirm: bool = False


def scheduler_is_running(db_path: Path) -> bool:
    return scheduler_module.is_locked(db_path.with_suffix(".lock"))


def read_log_tail(
    path: Path, max_lines: int = 200, max_bytes: int = 256 * 1024
) -> list[str]:
    """Return the last *max_lines* lines without reading the whole file."""
    try:
        if not path.exists():
            return []
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            if size == 0:
                return []
            block = min(size, max_bytes)
            handle.seek(size - block)
            data = handle.read()
    except OSError:
        return []
    text = data.decode("utf-8", errors="replace")
    lines = text.splitlines()
    if block < size and lines:
        # The first line may be cut in the middle; drop it.
        lines = lines[1:]
    return lines[-max(1, int(max_lines)):]


_LOG_STAMP_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})([+-]\d{4})?(?=\s)"
)


def localize_log_lines(lines: list[str], tz: Any) -> list[str]:
    """Convert host-local log timestamps to the display timezone.

    The logging formatter writes ``%(asctime)s`` in the host timezone.  The
    Web UI shows the log to the user, so the timestamp prefix is converted to
    ``display_timezone``; the rest of the line is untouched.  New lines carry
    an explicit ``+HHMM`` offset; older lines without it are treated as host
    local time.
    """
    result: list[str] = []
    for line in lines:
        match = _LOG_STAMP_RE.match(line)
        if match is None:
            result.append(line)
            continue
        stamp = match.group(1)
        offset = match.group(2)
        try:
            if offset:
                parsed = datetime.strptime(
                    stamp + offset, "%Y-%m-%d %H:%M:%S%z"
                )
                localized = parsed.astimezone(tz)
            else:
                parsed = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
                epoch = _time.mktime(parsed.timetuple())
                localized = datetime.fromtimestamp(epoch, tz)
        except (ValueError, OverflowError, OSError):
            result.append(line)
            continue
        result.append(
            localized.strftime("%Y-%m-%d %H:%M:%S%z") + line[match.end():]
        )
    return result


def start_scheduler_process(db_path: Path, once: bool = False) -> subprocess.Popen:
    command = [sys.executable, str(ROOT / "scheduler.py")]
    if once:
        command.append("--once")
    command.extend(["--db", str(db_path)])
    creationflags = (
        subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    )
    return subprocess.Popen(
        command,
        cwd=str(ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
    )


def stop_scheduler_process(
    db_path: Path, stop_file: Path | None = None
) -> bool:
    if not scheduler_is_running(db_path):
        return False
    target = Path(stop_file) if stop_file is not None else STOP_FILE
    target.write_text("stop", encoding="utf-8")
    return True


def _fastapi_telemetry_kwargs() -> dict[str, Any]:
    """Disable FastAPI's built-in OpenTelemetry logging when it exists.

    FastAPI 0.165+ records validation failures and unhandled exceptions through
    ``opentelemetry._logs.get_logger``.  That call is incompatible with
    ``opentelemetry-api`` 1.46, where the version and provider arguments became
    keyword-only, so every HTTP request fails with ``TypeError``.  Avito Hunter
    uses its own ``logging`` setup and never consumes FastAPI's telemetry logs,
    so only the logs integration is disabled; tracing and metrics keep their
    defaults.  Older FastAPI versions have no such integration and no
    ``telemetry`` argument, so the keyword is omitted there.
    """
    if "telemetry" not in inspect.signature(FastAPI.__init__).parameters:
        return {}
    return {"telemetry": {"logs": False}}


def create_app(
    db_path: str | Path | None = None,
    start_scheduler: bool = False,
    scheduler_manager: scheduler_manager_module.SchedulerManager | None = None,
    logger: logging.Logger | None = None,
    delay_seconds: int = scheduler_module.DEFAULT_DELAY_SECONDS,
    poll_seconds: int = scheduler_module.DEFAULT_POLL_SECONDS,
    timeout_seconds: int = scheduler_module.DEFAULT_TIMEOUT_SECONDS,
    stop_file: str | Path | None = None,
    log_path: str | Path | None = None,
    headless: bool = True,
    paths: app_paths.PathConfig | None = None,
    *,
    auth_required: bool = True,
) -> FastAPI:
    resolved_db = Path(
        db_path
        or (paths.db_path if paths is not None else DEFAULT_DB_PATH)
    ).resolve()
    if paths is not None:
        scheduler_log_path = paths.scheduler_log_path
        collector_log_path = paths.collector_log_path
        results_dir = paths.results_dir
        diagnostics_dir = paths.diagnostics_dir
        backup_dir = paths.backup_dir
        effective_stop_file = paths.stop_file
    else:
        scheduler_log_path = (
            Path(log_path).resolve() if log_path is not None else SCHEDULER_LOG
        )
        collector_log_path = scheduler_module.COLLECTOR_LOG_PATH
        results_dir = resolved_db.parent / "results"
        diagnostics_dir = results_dir / "diagnostics"
        backup_dir = resolved_db.parent / "backups"
        effective_stop_file = (
            Path(stop_file).resolve() if stop_file is not None else STOP_FILE
        )
    manager = scheduler_manager
    if manager is None and start_scheduler:
        manager = scheduler_manager_module.SchedulerManager(
            db_path=resolved_db,
            delay_seconds=delay_seconds,
            poll_seconds=poll_seconds,
            timeout_seconds=timeout_seconds,
            logger=logger,
            stop_file=effective_stop_file,
            log_path=log_path or scheduler_log_path,
            collector_log_path=collector_log_path,
            results_dir=results_dir,
            diagnostics_dir=diagnostics_dir,
            lock_path=(
                paths.lock_file
                if paths is not None
                else resolved_db.with_suffix(".lock")
            ),
            headless=headless,
        )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        conn = avito_db.connect(resolved_db)
        try:
            avito_db.init_db(conn)
            browser = avito_db.get_browser_settings(conn)
            avito_db.recover_stale_scans(
                conn,
                older_than_minutes=avito_db.stale_scan_minutes(
                    timeout_seconds, browser["manual_timeout_seconds"]
                ),
            )
            storage = avito_db.get_storage_settings(conn)
        finally:
            conn.close()
        if logger is not None:
            scheduler_module.apply_log_settings(
                logger,
                storage["log_max_bytes"],
                storage["log_backup_count"],
            )
            logger.info(
                "storage limits: results %s days / %s bytes; "
                "backups %s days / keep %s; logs %s bytes x %s",
                storage["results_retention_days"],
                storage["results_max_bytes"],
                storage["backups_retention_days"],
                storage["backups_keep_last"],
                storage["log_max_bytes"],
                storage["log_backup_count"],
            )
        maintenance.run_storage_maintenance(
            resolved_db,
            results_dir=results_dir,
            backups_dir=backup_dir,
            settings=storage,
            active_scan=False,
            logger=logger,
        )
        app.state.db_initialized = True
        if manager is not None:
            manager.start()
        try:
            yield
        finally:
            if manager is not None:
                manager.stop()

    app = FastAPI(
        title="Avito Hunter",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
        **_fastapi_telemetry_kwargs(),
    )
    app.state.db_path = resolved_db
    app.state.scheduler_manager = manager
    app.state.db_initialized = False
    app.state.db_init_lock = threading.Lock()
    app.state.restoring = False
    app.state.backup_lock = threading.Lock()
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    if auth_required:
        app.add_middleware(auth.AuthMiddleware, db_path=resolved_db)

    def open_db():
        conn = avito_db.connect(resolved_db)
        try:
            if not app.state.db_initialized:
                with app.state.db_init_lock:
                    if not app.state.db_initialized:
                        avito_db.init_db(conn)
                        app.state.db_initialized = True
            return conn
        except Exception:
            conn.close()
            raise

    def get_conn():
        conn = open_db()
        try:
            yield conn
        finally:
            conn.close()

    def resolve_bot_identity(token: str) -> dict[str, Any]:
        """Resolve a bot token through getMe without holding a DB connection."""
        conn = open_db()
        try:
            transport = telegram_notifier.build_transport(conn, token=token)
        finally:
            conn.close()
        try:
            return telegram_notifier.check_connection(
                token, transport=transport
            )
        finally:
            transport.close()

    def profile_conflict(
        conn,
        bot_id: int | None,
        chat_id: str,
        exclude_profile_id: int | None = None,
    ):
        return avito_db.find_telegram_profile_conflict(
            conn, bot_id, chat_id, exclude_profile_id
        )

    def identity_error(result: dict[str, Any]) -> str:
        detail = (
            result.get("error")
            or result.get("error_type")
            or "неизвестная ошибка"
        )
        return f"Не удалось определить бота по токену: {detail}"

    def localize(value: Any, conn) -> Any:
        """Convert UTC/ISO timestamps to the configured display timezone.

        The conversion happens once, on the server.  The browser only formats
        the already-localized string and must not convert it again.
        """
        return avito_db.localize_payload(
            value, avito_db.get_display_timezone(conn)
        )

    def scheduler_status_payload(conn) -> dict[str, Any]:
        """Shared scheduler status used by /api/scheduler/status and /api/stats."""
        running = scheduler_running()
        state = avito_db.get_scheduler_state(conn)
        started_at = state.get("started_at")
        stopped_at = state.get("stopped_at")
        if running:
            state_status = "running"
        elif started_at and stopped_at and stopped_at >= started_at:
            state_status = "stopped"
        else:
            state_status = "unknown"
        now = avito_db.utcnow()
        next_search = conn.execute(
            "SELECT * FROM search_queries WHERE enabled = 1 "
            "ORDER BY COALESCE(next_run_at, created_at) ASC, id ASC LIMIT 1"
        ).fetchone()
        overdue_count = int(
            conn.execute(
                "SELECT COUNT(*) FROM search_queries WHERE enabled = 1 "
                "AND (next_run_at IS NULL OR next_run_at <= ?)",
                (now,),
            ).fetchone()[0]
        )
        current_search = None
        current_id = state.get("current_search_id")
        if manager is not None and manager.current_search_id is not None:
            current_id = str(manager.current_search_id)
        if running and current_id:
            current_search = avito_db.get_search(conn, int(current_id))
        last_errors = []
        for row in conn.execute(
            "SELECT id, started_at, finished_at, status, errors, search_id "
            "FROM scan_history WHERE errors IS NOT NULL "
            "AND errors NOT IN ('[]', '') ORDER BY id DESC LIMIT 20"
        ).fetchall():
            item = dict(row)
            try:
                entries = json.loads(item.get("errors") or "[]")
            except (TypeError, ValueError):
                entries = [str(item.get("errors") or "")]
            if not isinstance(entries, list):
                entries = [str(entries)]
            real = [
                str(entry)
                for entry in entries
                if not str(entry).startswith("warning:")
                and str(entry) != "networkidle timeout"
            ]
            if not real:
                continue
            item["errors"] = json.dumps(real, ensure_ascii=False)
            last_errors.append(item)
            if len(last_errors) >= 5:
                break
        queue = [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM search_queries WHERE enabled = 1 "
                "AND (next_run_at IS NULL OR next_run_at <= ?) "
                "ORDER BY COALESCE(next_run_at, created_at) ASC, id ASC",
                (now,),
            ).fetchall()
        ]
        return {
            "running": running,
            "collecting": manager.is_collecting if manager is not None else False,
            "state_status": state_status,
            "stop_requested": effective_stop_file.exists(),
            "state": state,
            "next_search": dict(next_search) if next_search else None,
            "overdue_count": overdue_count,
            "current_search": dict(current_search) if current_search else None,
            "last_errors": last_errors,
            "queue": queue,
            "manual": avito_db.get_browser_manual_state(conn),
        }

    def secret_error(exc: Exception) -> HTTPException:
        """Map an unreadable stored secret to a clear 409 response."""
        return HTTPException(
            status_code=409,
            detail=(
                "Сохранённый секрет имеет неподдерживаемый формат или "
                "повреждён. Введите значение заново в настройках."
            ),
        )

    def ai_config(conn) -> ai_provider.AIConfig:
        settings = avito_db.get_ai_settings(conn)
        try:
            api_key = avito_db.get_ai_api_key(conn)
        except secret_store.SecretStoreError as exc:
            raise secret_error(exc) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=500,
                detail="Не удалось прочитать сохранённый API Key",
            ) from exc
        return ai_provider.AIConfig.from_settings(settings, api_key)

    def scheduler_running() -> bool:
        if manager is not None:
            return manager.is_running
        return scheduler_is_running(resolved_db)

    def start_scheduler(once: bool = False):
        if manager is not None:
            if not manager.is_running:
                manager.start()
            if once:
                manager.wake()
            return None
        return start_scheduler_process(resolved_db, once=once)

    def stop_scheduler() -> bool:
        if manager is not None:
            if not manager.is_running:
                return False
            manager.request_stop()
            return True
        return stop_scheduler_process(resolved_db, effective_stop_file)

    def render(request: Request, active_page: str) -> HTMLResponse:
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={
                "active_page": active_page,
                "static_version": _static_version(),
            },
        )

    def render_auth_page(request: Request, name: str) -> HTMLResponse:
        """Render a login/setup page and issue a double-submit CSRF cookie."""
        response = templates.TemplateResponse(
            request=request,
            name=name,
            context={"static_version": _static_version()},
        )
        response.set_cookie(
            auth.CSRF_COOKIE,
            auth.new_csrf_token(),
            httponly=False,
            samesite="lax",
            secure=auth.is_secure_request(request),
            path="/",
        )
        return response

    def require_csrf(request: Request) -> None:
        """Double-submit check for routes that run before a session exists."""
        if not auth.csrf_ok(
            request.headers.get(auth.CSRF_HEADER),
            request.cookies.get(auth.CSRF_COOKIE),
        ):
            raise HTTPException(status_code=403, detail="csrf_failed")

    @app.get("/setup", response_class=HTMLResponse)
    def page_setup(request: Request):
        conn = open_db()
        try:
            if auth.password_is_set(conn):
                return RedirectResponse("/login", status_code=302)
        finally:
            conn.close()
        return render_auth_page(request, "setup.html")

    @app.get("/login", response_class=HTMLResponse)
    def page_login(request: Request):
        conn = open_db()
        try:
            if not auth.password_is_set(conn):
                return RedirectResponse("/setup", status_code=302)
            if auth.resolve_session(
                conn, request.cookies.get(auth.SESSION_COOKIE)
            ) is not None:
                return RedirectResponse("/", status_code=302)
        finally:
            conn.close()
        return render_auth_page(request, "login.html")

    @app.get("/api/auth/status")
    def api_auth_status(request: Request, conn=Depends(get_conn)):
        session = auth.resolve_session(
            conn, request.cookies.get(auth.SESSION_COOKIE)
        )
        return {
            "password_set": auth.password_is_set(conn),
            "authenticated": session is not None,
            "csrf_token": session["csrf_token"] if session else None,
        }

    @app.post("/api/auth/setup")
    def api_auth_setup(
        payload: AuthSetupRequest, request: Request, conn=Depends(get_conn)
    ):
        if auth.password_is_set(conn):
            raise HTTPException(status_code=409, detail="Пароль уже установлен")
        require_csrf(request)
        if payload.password != payload.confirm:
            raise HTTPException(status_code=422, detail="Пароли не совпадают")
        try:
            auth.set_password(conn, payload.password)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        token, csrf, _expires = auth.create_session(
            conn, auth.client_ip(request), request.headers.get("user-agent")
        )
        response = JSONResponse({"ok": True})
        auth.set_session_cookies(response, request, token, csrf)
        return response

    @app.post("/api/auth/login")
    def api_auth_login(
        payload: AuthLoginRequest, request: Request, conn=Depends(get_conn)
    ):
        require_csrf(request)
        ip = auth.client_ip(request)
        allowed, retry_after = auth.rate_limit_status(conn, ip)
        if not allowed:
            raise HTTPException(
                status_code=429,
                detail="Слишком много попыток входа. Попробуйте позже.",
                headers={"Retry-After": str(retry_after)},
            )
        phc = secret_store.get_auth_hash(conn)
        if phc is None:
            raise HTTPException(status_code=409, detail="Пароль не установлен")
        if not auth.verify_password(phc, payload.password):
            auth.record_attempt(conn, ip, False)
            raise HTTPException(status_code=401, detail="Неверный пароль")
        auth.record_attempt(conn, ip, True)
        token, csrf, _expires = auth.create_session(
            conn, ip, request.headers.get("user-agent")
        )
        response = JSONResponse({"ok": True})
        auth.set_session_cookies(response, request, token, csrf)
        return response

    @app.post("/api/auth/logout")
    def api_auth_logout(request: Request, conn=Depends(get_conn)):
        auth.revoke_session(conn, request.cookies.get(auth.SESSION_COOKIE))
        response = JSONResponse({"ok": True})
        auth.clear_session_cookies(response)
        return response

    @app.post("/api/auth/logout-all")
    def api_auth_logout_all(request: Request, conn=Depends(get_conn)):
        revoked = auth.revoke_all_sessions(conn)
        response = JSONResponse({"ok": True, "revoked": revoked})
        auth.clear_session_cookies(response)
        return response

    @app.post("/api/auth/change-password")
    def api_auth_change_password(
        payload: AuthChangePasswordRequest,
        request: Request,
        conn=Depends(get_conn),
    ):
        try:
            auth.change_password(
                conn, payload.current_password, payload.new_password
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        # change_password revoked every session; issue a fresh one for this client.
        token, csrf, _expires = auth.create_session(
            conn, auth.client_ip(request), request.headers.get("user-agent")
        )
        response = JSONResponse({"ok": True})
        auth.set_session_cookies(response, request, token, csrf)
        return response

    @app.get("/health")
    def health():
        """Liveness probe for Docker and external monitoring.

        It only confirms that FastAPI is serving requests: it does not touch
        Avito, Telegram, the AI provider or the scheduler.
        """
        return {"status": "ok"}

    @app.get("/", response_class=HTMLResponse)
    def page_dashboard(request: Request):
        return render(request, "dashboard")

    @app.get("/searches", response_class=HTMLResponse)
    def page_searches(request: Request):
        return render(request, "searches")

    @app.get("/listings", response_class=HTMLResponse)
    def page_listings(request: Request):
        return render(request, "listings")

    @app.get("/listings/{avito_id}", response_class=HTMLResponse)
    def page_listing_detail(request: Request, avito_id: str):
        return templates.TemplateResponse(
            request=request,
            name="listing_detail.html",
            context={
                "avito_id": avito_id,
                "active_page": "listing_detail",
                "static_version": _static_version(),
            },
        )

    @app.get("/scheduler", response_class=HTMLResponse)
    def page_scheduler(request: Request):
        return render(request, "scheduler")

    @app.get("/history", response_class=HTMLResponse)
    def page_history(request: Request):
        return render(request, "history")

    @app.get("/settings", response_class=HTMLResponse)
    def page_settings(request: Request):
        return render(request, "settings")

    @app.get("/ai-profiles", response_class=HTMLResponse)
    def page_ai_profiles(request: Request):
        return render(request, "ai_profiles")

    @app.get("/api/stats")
    def api_stats(conn=Depends(get_conn)):
        ai_stats = avito_db.get_ai_analysis_stats(conn)
        ai_settings = avito_db.get_ai_settings(conn)
        telegram_settings = avito_db.get_telegram_settings(conn)
        telegram_queue = telegram_notifier.get_outbox_stats(conn)
        return localize(
            {
                "stats": avito_db.get_dashboard_stats(conn),
                "events": avito_db.get_recent_events(conn),
                "system": {
                    "scheduler": scheduler_status_payload(conn),
                },
                "chart": avito_db.get_dashboard_chart(conn, 30),
                "ai": {
                    "configured": bool(
                        ai_settings["base_url"]
                        and ai_settings["model"]
                        and ai_settings["api_key_configured"]
                    ),
                    "provider_name": ai_settings["provider_name"],
                    "model": ai_settings["model"],
                    "auto_enabled": ai_stats["auto"]["enabled"],
                    "total_analyzed": ai_stats["total_analyzed"],
                    "unanalyzed": ai_stats["unanalyzed"],
                    "pending": ai_stats["auto"]["pending"],
                    "analyzed_today": ai_stats["analyzed_today"],
                    "average_score": ai_stats["average_score"],
                    "last_error": ai_stats["auto"]["last_error"],
                    "last_run_at": ai_stats["auto"]["last_run_at"],
                },
                "telegram": {
                    "configured": bool(
                        telegram_settings["token_configured"]
                        and telegram_settings["chat_id"]
                    ),
                    "enabled": telegram_settings["enabled"],
                    "pending": telegram_queue["pending"],
                    "held": telegram_queue["held"],
                    "sending": telegram_queue["sending"],
                    "sent": telegram_queue["sent"],
                    "failed": telegram_queue["failed"],
                    "suppressed": telegram_queue["suppressed"],
                    "last_error": telegram_queue["last_error"],
                },
            },
            conn,
        )

    def _search_payload(conn, row):
        item = avito_db.search_to_dict(row)
        bindings = avito_db.get_search_telegram_bindings(
            conn, int(row["id"])
        )
        # Never expose the raw Chat ID here: the profiles API masks it, and
        # the search form only needs the profile identity and its filters.
        item["telegram_bindings"] = [
            {
                "id": int(binding["id"]),
                "profile_id": int(binding["id"]),
                "name": binding["name"],
                "enabled": bool(binding["enabled"]),
                "notify_new_listings": bool(
                    binding["notify_new_listings"]
                ),
                "notify_ai_analyzed": bool(
                    binding["notify_ai_analyzed"]
                ),
                "notify_ai_passed": bool(binding["notify_ai_passed"]),
                "min_ai_score": binding["min_ai_score"],
                "notify_price_drop": bool(binding["notify_price_drop"]),
                "notify_reserved": bool(binding["notify_reserved"]),
                "notify_errors": bool(binding["notify_errors"]),
                "notify_429": bool(binding["notify_429"]),
            }
            for binding in bindings
        ]
        item["telegram_profile_ids"] = [
            int(binding["id"]) for binding in bindings
        ]
        return item

    @app.get("/api/searches")
    def api_searches(conn=Depends(get_conn)):
        return localize(
            [
                _search_payload(conn, row)
                for row in avito_db.list_searches(conn)
            ],
            conn,
        )

    @app.get("/api/searches/{search_id}")
    def api_get_search(search_id: int, conn=Depends(get_conn)):
        row = avito_db.get_search(conn, search_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Поиск не найден")
        return localize(_search_payload(conn, row), conn)

    @app.post("/api/searches", status_code=201)
    def api_create_search(payload: SearchCreate, conn=Depends(get_conn)):
        try:
            search_id = avito_db.create_search(
                conn,
                name=payload.name,
                url=payload.url,
                interval_minutes=payload.interval_minutes,
                enabled=payload.enabled,
                ai_profile_id=payload.ai_profile_id,
                telegram_enabled=payload.telegram_enabled,
                ai_filter_enabled=payload.ai_filter_enabled,
                ai_min_score=payload.ai_min_score,
                ai_allowed_verdicts=payload.ai_allowed_verdicts,
                ai_unanalyzed_policy=payload.ai_unanalyzed_policy,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if payload.telegram_bindings:
            avito_db.set_search_telegram_bindings(
                conn,
                search_id,
                [
                    binding.model_dump()
                    for binding in payload.telegram_bindings
                ],
            )
        else:
            avito_db.set_search_telegram_profiles(
                conn, search_id, payload.telegram_profile_ids
            )
        return localize(
            _search_payload(conn, avito_db.get_search(conn, search_id)),
            conn,
        )

    @app.put("/api/searches/{search_id}")
    def api_update_search(
        search_id: int, payload: SearchUpdate, conn=Depends(get_conn)
    ):
        row = avito_db.update_search(
            conn,
            search_id,
            name=payload.name,
            url=payload.url,
            interval_minutes=payload.interval_minutes,
            enabled=payload.enabled,
        )
        if row is None:
            raise HTTPException(status_code=404, detail="Поиск не найден")
        if payload.clear_ai_profile:
            row = avito_db.set_search_ai_profile(conn, search_id, None)
        elif payload.ai_profile_id is not None:
            try:
                row = avito_db.set_search_ai_profile(
                    conn, search_id, payload.ai_profile_id
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

        telegram_fields = {
            "telegram_enabled",
            "ai_filter_enabled",
            "ai_min_score",
            "ai_allowed_verdicts",
            "ai_unanalyzed_policy",
        }
        if telegram_fields & payload.model_fields_set:
            current = avito_db.search_to_dict(
                avito_db.get_search(conn, search_id)
            )
            try:
                row = avito_db.set_search_telegram_settings(
                    conn,
                    search_id,
                    telegram_enabled=(
                        payload.telegram_enabled
                        if "telegram_enabled" in payload.model_fields_set
                        else current["telegram_enabled"]
                    ),
                    ai_filter_enabled=(
                        payload.ai_filter_enabled
                        if "ai_filter_enabled" in payload.model_fields_set
                        else current["ai_filter_enabled"]
                    ),
                    ai_min_score=(
                        payload.ai_min_score
                        if "ai_min_score" in payload.model_fields_set
                        else current["ai_min_score"]
                    ),
                    ai_allowed_verdicts=(
                        payload.ai_allowed_verdicts
                        if "ai_allowed_verdicts" in payload.model_fields_set
                        else current["ai_allowed_verdicts"]
                    ),
                    ai_unanalyzed_policy=(
                        payload.ai_unanalyzed_policy
                        if "ai_unanalyzed_policy" in payload.model_fields_set
                        else current["ai_unanalyzed_policy"]
                    ),
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        if "telegram_bindings" in payload.model_fields_set:
            avito_db.set_search_telegram_bindings(
                conn,
                search_id,
                [
                    binding.model_dump()
                    for binding in payload.telegram_bindings or []
                ],
            )
        elif "telegram_profile_ids" in payload.model_fields_set:
            avito_db.set_search_telegram_profiles(
                conn, search_id, payload.telegram_profile_ids or []
            )
        return localize(_search_payload(conn, row), conn)

    @app.post("/api/searches/{search_id}/enable")
    def api_enable_search(search_id: int, conn=Depends(get_conn)):
        if not avito_db.set_search_enabled(conn, search_id, True):
            raise HTTPException(status_code=404, detail="Поиск не найден")
        avito_db.schedule_search_now(conn, search_id)
        return localize(
            _search_payload(conn, avito_db.get_search(conn, search_id)),
            conn,
        )

    @app.post("/api/searches/{search_id}/disable")
    def api_disable_search(search_id: int, conn=Depends(get_conn)):
        if not avito_db.set_search_enabled(conn, search_id, False):
            raise HTTPException(status_code=404, detail="Поиск не найден")
        return localize(
            _search_payload(conn, avito_db.get_search(conn, search_id)),
            conn,
        )

    @app.delete("/api/searches/{search_id}")
    def api_delete_search(search_id: int, conn=Depends(get_conn)):
        try:
            deleted = avito_db.delete_search(conn, search_id)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if not deleted:
            raise HTTPException(status_code=404, detail="Поиск не найден")
        return {"deleted": True}

    @app.get("/api/listings")
    def api_listings(
        search_id: int | None = None,
        price_min: int | None = Query(default=None, ge=0),
        price_max: int | None = Query(default=None, ge=0),
        location: str | None = None,
        reserved: str | None = None,
        shipping: str | None = None,
        ready: str | None = None,
        new_only: bool = False,
        price_changed: bool = False,
        ai_verdict: str | None = None,
        ai_score_min: int | None = Query(default=None, ge=0, le=100),
        ai_score_max: int | None = Query(default=None, ge=0, le=100),
        ai_analyzed: bool | None = None,
        sort: str = "first_seen_desc",
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=25, ge=1, le=100),
        conn=Depends(get_conn),
    ):
        for name, value in (
            ("reserved", reserved),
            ("shipping", shipping),
            ("ready", ready),
        ):
            if value not in (None, "true", "false", "unknown"):
                raise HTTPException(
                    status_code=422,
                    detail=f"{name} must be true, false or unknown",
                )
        if ai_verdict is not None and ai_verdict not in ai_analysis.VERDICTS:
            raise HTTPException(
                status_code=422,
                detail="ai_verdict must be a supported verdict",
            )
        if (
            ai_score_min is not None
            and ai_score_max is not None
            and ai_score_min > ai_score_max
        ):
            raise HTTPException(
                status_code=422,
                detail="ai_score_min must be <= ai_score_max",
            )
        if sort not in (
            "first_seen_desc",
            "published_desc",
            "price_asc",
            "price_desc",
            "price_changed_desc",
        ):
            raise HTTPException(status_code=422, detail="Unsupported sort")
        return localize(
            avito_db.list_listings(
                conn,
                search_id=search_id,
                price_min=price_min,
                price_max=price_max,
                location=location,
                reserved=reserved,
                shipping=shipping,
                ready=ready,
                new_only=new_only,
                price_changed=price_changed,
                ai_verdict=ai_verdict,
                ai_score_min=ai_score_min,
                ai_score_max=ai_score_max,
                ai_analyzed=ai_analyzed,
                sort=sort,
                page=page,
                page_size=page_size,
            ),
            conn,
        )

    @app.get("/api/listings/{avito_id}")
    def api_listing_detail(avito_id: str, conn=Depends(get_conn)):
        detail = avito_db.get_listing_detail(conn, avito_id)
        if detail is None:
            raise HTTPException(status_code=404, detail="Объявление не найдено")
        return localize(detail, conn)

    @app.get("/api/listings/{avito_id}/ai-analysis")
    def api_get_listing_ai_analysis(avito_id: str, conn=Depends(get_conn)):
        if avito_db.get_listing(conn, avito_id) is None:
            raise HTTPException(status_code=404, detail="Объявление не найдено")
        return {
            "analysis": avito_db.get_ai_analysis(conn, avito_id),
            "attempts": localize(
                avito_db.get_ai_analysis_attempts(
                    conn, listing_id=avito_id, limit=10
                ),
                conn,
            ),
        }

    @app.post("/api/listings/{avito_id}/ai-analysis")
    def api_run_listing_ai_analysis(
        avito_id: str, payload: AIAnalysisRequest | None = None
    ):
        profile_id = payload.profile_id if payload is not None else None
        result = ai_analysis_service.analyze_listing_and_save(
            resolved_db, avito_id, profile_id=profile_id
        )
        if not result.get("ok"):
            code = result.get("error_code")
            if code == "listing_not_found":
                raise HTTPException(
                    status_code=404, detail=result.get("error")
                )
            if code == "analysis_in_progress":
                raise HTTPException(
                    status_code=409, detail=result.get("error")
                )
        return result

    @app.get("/api/ai/stats")
    def api_ai_stats(conn=Depends(get_conn)):
        return avito_db.get_ai_analysis_stats(conn)

    @app.get("/api/ai/attempts")
    def api_ai_attempts(
        listing_id: str | None = None,
        status: str | None = None,
        since: str | None = None,
        limit: int = Query(default=50, ge=1, le=500),
        conn=Depends(get_conn),
    ):
        return localize(
            {
                "items": avito_db.get_ai_analysis_attempts(
                    conn,
                    listing_id=listing_id,
                    status=status,
                    since=since,
                    limit=limit,
                )
            },
            conn,
        )

    @app.get("/api/listings/{avito_id}/price-history")
    def api_price_history(avito_id: str, conn=Depends(get_conn)):
        if avito_db.get_listing(conn, avito_id) is None:
            raise HTTPException(status_code=404, detail="Объявление не найдено")
        return localize(
            [dict(row) for row in avito_db.get_price_history(conn, avito_id)],
            conn,
        )

    @app.get("/api/listings/{avito_id}/status-history")
    def api_status_history(avito_id: str, conn=Depends(get_conn)):
        if avito_db.get_listing(conn, avito_id) is None:
            raise HTTPException(status_code=404, detail="Объявление не найдено")
        return localize(
            [dict(row) for row in avito_db.get_status_history(conn, avito_id)],
            conn,
        )

    @app.get("/api/scans")
    def api_scans(
        search_id: int | None = None,
        status: str | None = None,
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=25, ge=1, le=100),
        conn=Depends(get_conn),
    ):
        return localize(
            avito_db.list_scans(
                conn,
                search_id=search_id,
                status=status,
                page=page,
                page_size=page_size,
            ),
            conn,
        )

    @app.get("/api/scheduler/status")
    def api_scheduler_status(conn=Depends(get_conn)):
        return localize(scheduler_status_payload(conn), conn)

    @app.post("/api/scheduler/start", status_code=202)
    def api_scheduler_start(conn=Depends(get_conn)):
        if app.state.restoring:
            raise HTTPException(
                status_code=409, detail="Идёт восстановление из архива"
            )
        with _START_LOCK:
            if scheduler_running():
                raise HTTPException(
                    status_code=409, detail="Планировщик уже запущен"
                )
            effective_stop_file.unlink(missing_ok=True)
            avito_db.set_scheduler_state(conn, "current_search_id", "")
            try:
                start_scheduler(once=False)
            except scheduler_manager_module.SchedulerAlreadyRunning as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"status": "started"}

    @app.post("/api/scheduler/stop", status_code=202)
    def api_scheduler_stop():
        if not scheduler_running():
            raise HTTPException(status_code=409, detail="Планировщик не запущен")
        if effective_stop_file.exists():
            return {"status": "stop_already_requested"}
        if not stop_scheduler():
            raise HTTPException(status_code=409, detail="Планировщик не запущен")
        return {"status": "stop_requested"}

    @app.post("/api/searches/{search_id}/run", status_code=202)
    def api_run_search(search_id: int, conn=Depends(get_conn)):
        if app.state.restoring:
            raise HTTPException(
                status_code=409, detail="Идёт восстановление из архива"
            )
        web_logger = logging.getLogger("avito_scheduler")
        web_extra = {
            "component": "web",
            "search_id": search_id,
            "source": "manual",
        }
        search = avito_db.get_search(conn, search_id)
        if search is None:
            web_logger.warning(
                "manual run skipped search_id=%s: not found",
                search_id,
                extra=web_extra,
            )
            raise HTTPException(status_code=404, detail="Поиск не найден")
        if not search["enabled"]:
            web_logger.info(
                "manual run skipped search_id=%s: disabled",
                search_id,
                extra=web_extra,
            )
            raise HTTPException(status_code=409, detail="Поиск отключён")

        running = scheduler_running()
        state = avito_db.get_scheduler_state(conn)
        current_id = state.get("current_search_id")
        if manager is not None and manager.current_search_id is not None:
            current_id = str(manager.current_search_id)
        if running and current_id and str(current_id) == str(search_id):
            web_logger.warning(
                "manual run skipped search_id=%s: already running",
                search_id,
                extra=web_extra,
            )
            raise HTTPException(
                status_code=409, detail="Поиск уже выполняется"
            )

        now = avito_db.utcnow()
        already_queued = bool(
            search["next_run_at"] and search["next_run_at"] <= now
        )
        if already_queued:
            avito_db.set_scheduler_state(
                conn, "manual_search_id", str(search_id)
            )
            web_logger.info(
                "manual run already queued search_id=%s next_run_at=%s",
                search_id,
                search["next_run_at"],
                extra=web_extra,
            )
            if running:
                if manager is not None:
                    manager.wake()
                return {"status": "already_queued"}
            with _START_LOCK:
                if scheduler_running():
                    if manager is not None:
                        manager.wake()
                    return {"status": "already_queued"}
                try:
                    start_scheduler(once=True)
                except scheduler_manager_module.SchedulerAlreadyRunning as exc:
                    raise HTTPException(status_code=409, detail=str(exc)) from exc
            return {"status": "started"}

        avito_db.set_scheduler_state(conn, "manual_search_id", str(search_id))
        avito_db.schedule_search_now(conn, search_id)
        web_logger.info(
            "manual run queued search_id=%s", search_id, extra=web_extra
        )
        if running:
            if manager is not None:
                manager.wake()
            return {"status": "queued"}
        with _START_LOCK:
            if scheduler_running():
                if manager is not None:
                    manager.wake()
                return {"status": "queued"}
            try:
                start_scheduler(once=True)
            except scheduler_manager_module.SchedulerAlreadyRunning as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"status": "started"}

    @app.get("/api/scheduler/queue")
    def api_scheduler_queue(conn=Depends(get_conn)):
        now = avito_db.utcnow()
        queue = [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM search_queries WHERE enabled = 1 "
                "AND (next_run_at IS NULL OR next_run_at <= ?) "
                "ORDER BY COALESCE(next_run_at, created_at) ASC, id ASC",
                (now,),
            ).fetchall()
        ]
        state = avito_db.get_scheduler_state(conn)
        return localize({"queue": queue, "state": state}, conn)

    @app.get("/api/scheduler/log")
    def api_scheduler_log(
        lines: int = Query(default=200, ge=1, le=2000),
        conn=Depends(get_conn),
    ):
        tz = avito_db.get_display_timezone(conn)
        return {
            "lines": localize_log_lines(
                read_log_tail(scheduler_log_path, lines), tz
            )
        }

    @app.get("/api/stealth/latest")
    def api_stealth_latest():
        """Return the newest Super-Debug Stealth sections, if any."""
        try:
            candidates = sorted(
                diagnostics_dir.glob("super_debug_*.json"),
                key=lambda item: item.stat().st_mtime,
                reverse=True,
            )
        except OSError:
            candidates = []
        if not candidates:
            return {"available": False}
        target = candidates[0]
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return {"available": False, "error": str(exc)}
        stealth = payload.get("stealth") or {}
        verification = payload.get("stealth_verification") or {}
        try:
            mtime = datetime.fromtimestamp(
                target.stat().st_mtime
            ).astimezone().isoformat(timespec="seconds")
        except OSError:
            mtime = None
        return {
            "available": bool(stealth),
            "run_id": payload.get("run_id"),
            "file": target.name,
            "mtime": mtime,
            "stealth": stealth,
            "stealth_verification": verification,
            "environment": payload.get("environment") or {},
        }

    @app.get("/api/settings/telegram")
    def api_get_telegram(conn=Depends(get_conn)):
        return localize(avito_db.get_telegram_settings(conn), conn)

    @app.put("/api/settings/telegram")
    def api_set_telegram(
        payload: TelegramSettingsUpdate, conn=Depends(get_conn)
    ):
        try:
            saved = avito_db.set_telegram_settings(
                conn,
                bot_name=payload.bot_name,
                chat_id=payload.chat_id,
                bot_token=payload.bot_token,
                clear_token=payload.clear_token,
                enabled=payload.enabled,
                notify_new=payload.notify_new,
                notify_price_drop=payload.notify_price_drop,
                notify_reserved=payload.notify_reserved,
                notify_errors=payload.notify_errors,
                notify_429=payload.notify_429,
                exclude_reserved=payload.exclude_reserved,
                exclude_delivery=payload.exclude_delivery,
                proxy_mode=payload.proxy_mode,
                proxy_selection=payload.proxy_selection,
                proxy_selected=payload.proxy_selected,
                proxy_require_check=payload.proxy_require_check,
            )
        except secret_store.SecretStoreError as exc:
            raise secret_error(exc) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return localize(saved, conn)

    @app.delete("/api/settings/telegram")
    def api_clear_telegram(conn=Depends(get_conn)):
        avito_db.clear_telegram_settings(conn)
        return localize(avito_db.get_telegram_settings(conn), conn)

    @app.get("/api/settings/timezone")
    def api_get_timezone(conn=Depends(get_conn)):
        return {
            "timezone": avito_db.get_display_timezone_name(conn),
            "default": avito_db.DEFAULT_TIMEZONE,
            "options": avito_db.get_timezone_options(),
        }

    @app.put("/api/settings/timezone")
    def api_set_timezone(payload: TimezoneUpdate, conn=Depends(get_conn)):
        try:
            value = avito_db.set_display_timezone(conn, payload.timezone)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {
            "timezone": value,
            "default": avito_db.DEFAULT_TIMEZONE,
            "options": avito_db.get_timezone_options(),
        }

    @app.get("/api/settings/ai")
    def api_get_ai(conn=Depends(get_conn)):
        return avito_db.get_ai_settings(conn)

    @app.put("/api/settings/ai")
    def api_set_ai(payload: AISettingsUpdate, conn=Depends(get_conn)):
        try:
            return avito_db.set_ai_settings(
                conn,
                provider_name=payload.provider_name,
                base_url=payload.base_url,
                model=payload.model,
                temperature=payload.temperature,
                max_tokens=payload.max_tokens,
                timeout_seconds=payload.timeout_seconds,
                api_key=payload.api_key,
                clear_api_key=payload.clear_api_key,
            )
        except secret_store.SecretStoreError as exc:
            raise secret_error(exc) from exc
        except (RuntimeError, OSError) as exc:
            raise HTTPException(
                status_code=500,
                detail="Не удалось сохранить API Key AI-провайдера",
            ) from exc

    @app.delete("/api/settings/ai/key")
    def api_clear_ai_key(conn=Depends(get_conn)):
        avito_db.clear_ai_api_key(conn)
        return avito_db.get_ai_settings(conn)

    def ai_auto_payload(conn) -> dict[str, Any]:
        settings = avito_db.get_ai_auto_settings(conn)
        settings["pending"] = (
            avito_db.count_ai_auto_pending(conn, settings["enabled_at"])
            if settings["enabled_at"]
            else 0
        )
        return localize(settings, conn)

    @app.get("/api/settings/ai/auto")
    def api_get_ai_auto(conn=Depends(get_conn)):
        return ai_auto_payload(conn)

    @app.put("/api/settings/ai/auto")
    def api_set_ai_auto(
        payload: AIAutoSettingsUpdate, conn=Depends(get_conn)
    ):
        try:
            avito_db.set_ai_auto_settings(
                conn,
                enabled=payload.enabled,
                max_per_cycle=payload.max_per_cycle,
                timeout_seconds=payload.timeout_seconds,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return ai_auto_payload(conn)

    @app.post("/api/settings/ai/check")
    def api_check_ai(conn=Depends(get_conn)):
        config = ai_config(conn)
        return ai_provider.check_connection(config)

    @app.get("/api/settings/ai/models")
    def api_ai_models(conn=Depends(get_conn)):
        config = ai_config(conn)
        return ai_provider.models_result(config)

    @app.get("/api/ai/profiles")
    def api_ai_profiles(conn=Depends(get_conn)):
        return localize(
            [dict(row) for row in avito_db.list_ai_profiles(conn)], conn
        )

    @app.post("/api/ai/profiles", status_code=201)
    def api_create_ai_profile(
        payload: AIProfileCreate, conn=Depends(get_conn)
    ):
        try:
            profile_id = avito_db.create_ai_profile(
                conn,
                name=payload.name,
                description=payload.description,
                prompt=payload.prompt,
                enabled=payload.enabled,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return localize(
            dict(avito_db.get_ai_profile(conn, profile_id)), conn
        )

    @app.get("/api/ai/profiles/{profile_id}")
    def api_get_ai_profile(profile_id: int, conn=Depends(get_conn)):
        row = avito_db.get_ai_profile(conn, profile_id)
        if row is None:
            raise HTTPException(status_code=404, detail="AI-профиль не найден")
        return localize(dict(row), conn)

    @app.put("/api/ai/profiles/{profile_id}")
    def api_update_ai_profile(
        profile_id: int,
        payload: AIProfileUpdate,
        conn=Depends(get_conn),
    ):
        try:
            row = avito_db.update_ai_profile(
                conn,
                profile_id,
                name=payload.name,
                description=payload.description,
                prompt=payload.prompt,
                enabled=payload.enabled,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if row is None:
            raise HTTPException(status_code=404, detail="AI-профиль не найден")
        return localize(dict(row), conn)

    @app.delete("/api/ai/profiles/{profile_id}")
    def api_delete_ai_profile(
        profile_id: int,
        detach_searches: bool = False,
        conn=Depends(get_conn),
    ):
        try:
            deleted = avito_db.delete_ai_profile(
                conn, profile_id, detach_searches=detach_searches
            )
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if not deleted:
            raise HTTPException(status_code=404, detail="AI-профиль не найден")
        return {"deleted": True}

    @app.post("/api/ai/profiles/{profile_id}/enable")
    def api_enable_ai_profile(profile_id: int, conn=Depends(get_conn)):
        if not avito_db.set_ai_profile_enabled(conn, profile_id, True):
            raise HTTPException(status_code=404, detail="AI-профиль не найден")
        return localize(
            dict(avito_db.get_ai_profile(conn, profile_id)), conn
        )

    @app.post("/api/ai/profiles/{profile_id}/disable")
    def api_disable_ai_profile(profile_id: int, conn=Depends(get_conn)):
        if not avito_db.set_ai_profile_enabled(conn, profile_id, False):
            raise HTTPException(status_code=404, detail="AI-профиль не найден")
        return localize(
            dict(avito_db.get_ai_profile(conn, profile_id)), conn
        )

    @app.get("/api/ai/profiles/{profile_id}/usage")
    def api_ai_profile_usage(profile_id: int, conn=Depends(get_conn)):
        if avito_db.get_ai_profile(conn, profile_id) is None:
            raise HTTPException(status_code=404, detail="AI-профиль не найден")
        return {
            "profile_id": profile_id,
            "searches": [
                dict(row)
                for row in avito_db.get_ai_profile_usage(conn, profile_id)
            ],
        }

    @app.post("/api/ai/profiles/{profile_id}/test")
    def api_test_ai_profile(
        profile_id: int, payload: AIProfileTestRequest
    ):
        # Read everything in a short-lived connection and close it before the
        # network call, so a slow AI request cannot hold a SQLite lock.
        read_conn = avito_db.connect(resolved_db)
        try:
            profile = avito_db.get_ai_profile(read_conn, profile_id)
            if profile is None:
                raise HTTPException(
                    status_code=404, detail="AI-профиль не найден"
                )
            listing = avito_db.get_listing(read_conn, payload.avito_id)
            if listing is None:
                raise HTTPException(
                    status_code=404, detail="Объявление не найдено"
                )
            settings = avito_db.get_ai_settings(read_conn)
            try:
                api_key = avito_db.get_ai_api_key(read_conn)
            except Exception as exc:
                raise HTTPException(
                    status_code=500,
                    detail="Не удалось прочитать сохранённый API Key",
                ) from exc
        finally:
            read_conn.close()

        if not profile["enabled"]:
            return {
                "ok": False,
                "error_code": "profile_disabled",
                "error": "AI-профиль отключён",
            }
        if not settings["base_url"] or not settings["model"]:
            return {
                "ok": False,
                "error_code": "ai_not_configured",
                "error": (
                    "AI-провайдер не настроен: укажите Base URL и Model "
                    "в разделе «AI-провайдер»"
                ),
            }

        config = ai_provider.AIConfig.from_settings(settings, api_key)
        listing_payload = ai_analysis.build_listing_payload(listing)
        try:
            analysis = ai_analysis.analyze_listing(
                config, profile, listing_payload
            )
        except ai_provider.AIProviderError as exc:
            safe_message = ai_provider.sanitize_text(exc.message, api_key)
            AI_LOGGER.warning(
                "AI profile test failed stage=provider code=%s status=%s error=%s",
                exc.code,
                exc.status_code,
                safe_message,
            )
            return {
                "ok": False,
                "error_code": exc.code,
                "error": safe_message,
                "status_code": exc.status_code,
            }
        except ai_analysis.AnalysisValidationError as exc:
            AI_LOGGER.warning(
                "AI profile test failed stage=validation error=%s", str(exc)
            )
            return {
                "ok": False,
                "error_code": "invalid_analysis",
                "error": str(exc),
            }
        except Exception as exc:
            AI_LOGGER.exception(
                "AI profile test failed stage=unknown error_type=%s",
                type(exc).__name__,
            )
            return {
                "ok": False,
                "error_code": "unknown_error",
                "error": "Неизвестная ошибка AI-провайдера",
            }

        return {
            "ok": True,
            "profile": {
                "id": profile["id"],
                "name": profile["name"],
                "version": profile["version"],
            },
            "listing": {
                "avito_id": listing["avito_id"],
                "title": listing["title"],
            },
            "result": analysis["result"],
            "raw_content": analysis["raw_content"],
            "model": analysis["model"],
            "usage": analysis["usage"],
        }

    @app.get("/api/telegram/status")
    def api_telegram_status(conn=Depends(get_conn)):
        return {
            "settings": avito_db.get_telegram_settings(conn),
            "queue": telegram_notifier.get_outbox_stats(conn),
            "profiles": telegram_notifier.get_profiles_overview(conn),
        }

    @app.get("/api/telegram/history")
    def api_telegram_history(
        status: str | None = None,
        profile_id: int | None = None,
        search_id: int | None = None,
        event_type: str | None = None,
        since: str | None = None,
        until: str | None = None,
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=25, ge=1, le=100),
        conn=Depends(get_conn),
    ):
        if status not in (
            None,
            "pending",
            "held",
            "sending",
            "sent",
            "failed",
            "filtered",
        ):
            raise HTTPException(status_code=422, detail="Unsupported status")
        if event_type not in (
            None,
            "new_listing",
            "price_drop",
            "reservation",
            "search_error",
            "http_429",
            "ai_score",
        ):
            raise HTTPException(status_code=422, detail="Unsupported event type")
        return localize(
            telegram_notifier.list_outbox(
                conn,
                status=status,
                page=page,
                page_size=page_size,
                profile_id=profile_id,
                search_id=search_id,
                event_type=event_type,
                since=since,
                until=until,
            ),
            conn,
        )

    @app.get("/api/telegram/outbox/{outbox_id}/history")
    def api_telegram_outbox_history(
        outbox_id: int, conn=Depends(get_conn)
    ):
        row = conn.execute(
            "SELECT 1 FROM telegram_outbox WHERE id = ?", (int(outbox_id),)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Уведомление не найдено")
        return localize(
            telegram_notifier.list_outbox_attempts(conn, outbox_id), conn
        )

    @app.post("/api/telegram/check")
    def api_telegram_check(conn=Depends(get_conn)):
        try:
            token = avito_db.get_telegram_token(conn)
        except secret_store.SecretStoreError as exc:
            raise secret_error(exc) from exc
        if not token:
            raise HTTPException(status_code=400, detail="Bot Token не настроен")
        settings = avito_db.get_telegram_settings(conn)
        transport = telegram_notifier.build_transport(conn, token=token)
        try:
            result = telegram_notifier.check_connection(
                token, transport=transport
            )
        finally:
            transport.close()
        avito_db.set_telegram_check_result(
            conn,
            ok=bool(result.get("ok")),
            error=result.get("error"),
            error_type=result.get("error_type"),
            route=result.get("route"),
            elapsed_ms=int(result.get("elapsed_ms") or 0),
        )
        updated = avito_db.get_telegram_settings(conn)
        result["mode"] = settings["proxy_mode"]
        result["selection"] = settings["proxy_selection"]
        result["last_check_at"] = localize(updated["last_check_at"], conn)
        return result

    @app.post("/api/telegram/test")
    def api_telegram_test(conn=Depends(get_conn)):
        settings = avito_db.get_telegram_settings(conn)
        try:
            token = avito_db.get_telegram_token(conn)
        except secret_store.SecretStoreError as exc:
            raise secret_error(exc) from exc
        if not token:
            raise HTTPException(status_code=400, detail="Bot Token не настроен")
        if not settings["chat_id"]:
            raise HTTPException(status_code=400, detail="Chat ID не настроен")
        transport = telegram_notifier.build_transport(conn, token=token)
        try:
            result = telegram_notifier.send_test_message(
                token, settings["chat_id"], transport=transport
            )
        finally:
            transport.close()
        result["mode"] = settings["proxy_mode"]
        result["selection"] = settings["proxy_selection"]
        return result

    @app.post("/api/telegram/outbox/{outbox_id}/retry")
    def api_telegram_retry(outbox_id: int, conn=Depends(get_conn)):
        result = telegram_notifier.retry_outbox_detailed(conn, outbox_id)
        if not result["ok"]:
            status_code = (
                404 if result["reason"] == "not_found" else 409
            )
            raise HTTPException(
                status_code=status_code, detail=result["message"]
            )
        return result

    # -- Telegram profiles (TG-MULTI-1) --------------------------------
    def _mask_chat_id(value: Any) -> str:
        text = str(value or "")
        if not text:
            return "—"
        if len(text) <= 4:
            return "•" * len(text)
        return "•" * (len(text) - 4) + text[-4:]

    def _profile_payload(
        conn,
        profile: dict[str, Any],
        since: str | None = None,
        until: str | None = None,
    ) -> dict[str, Any]:
        item = dict(profile)
        chat_id = item.pop("chat_id", "")
        try:
            token = avito_db.get_telegram_profile_token(
                conn, int(profile["id"])
            )
        except secret_store.SecretStoreError:
            token = None
        item["token_configured"] = bool(token)
        item["token_masked"] = "••••••••" if token else "Не настроено"
        item["chat_id_masked"] = _mask_chat_id(chat_id)
        stats = telegram_notifier.get_profile_stats(
            conn, int(profile["id"]), since, until
        )
        if stats is not None:
            item["stats"] = stats
            item["state"] = stats["state"]
            item["counts"] = stats["counts"]
            item["suppressed"] = stats["suppressed"]
            item["last_sent_at"] = stats["last_sent_at"]
            item["last_error"] = stats["last_error"]
            item["last_error_at"] = stats["last_error_at"]
            item["last_error_type"] = stats["last_error_type"]
            item["last_http_status"] = stats["last_http_status"]
            item["last_route"] = stats["last_route"]
            item["error_hint"] = stats["error_hint"]
        else:
            item["last_sent_at"] = None
        item["last_check"] = avito_db.get_telegram_profile_check(
            conn, int(profile["id"])
        )
        return item

    @app.get("/api/telegram/profiles")
    def api_telegram_profiles(
        since: str | None = None,
        until: str | None = None,
        conn=Depends(get_conn),
    ):
        return localize(
            [
                _profile_payload(conn, profile, since, until)
                for profile in avito_db.list_telegram_profiles(conn)
            ],
            conn,
        )

    @app.get("/api/telegram/profiles/{profile_id}/stats")
    def api_telegram_profile_stats(
        profile_id: int,
        since: str | None = None,
        until: str | None = None,
        conn=Depends(get_conn),
    ):
        stats = telegram_notifier.get_profile_stats(
            conn, profile_id, since, until
        )
        if stats is None:
            raise HTTPException(status_code=404, detail="Профиль не найден")
        return localize(stats, conn)

    @app.get("/api/telegram/profiles/available")
    def api_telegram_profiles_available(conn=Depends(get_conn)):
        return [
            {
                "id": profile["id"],
                "name": profile["name"],
                "chat_id_masked": _mask_chat_id(profile["chat_id"]),
                "bot_id": profile.get("bot_id"),
                "bot_username": profile.get("bot_username"),
                "bot_name": profile.get("bot_name"),
            }
            for profile in avito_db.list_telegram_profiles(conn)
            if profile["enabled"]
        ]

    @app.post("/api/telegram/profiles", status_code=201)
    def api_create_telegram_profile(payload: TelegramProfileCreate):
        identity = None
        if payload.bot_token:
            identity = resolve_bot_identity(payload.bot_token)
            if not identity.get("ok"):
                raise HTTPException(
                    status_code=422, detail=identity_error(identity)
                )
        conn = open_db()
        try:
            if identity:
                conflict = profile_conflict(
                    conn, identity.get("bot_id"), payload.chat_id
                )
                if conflict:
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            "Этот бот уже используется для Chat ID "
                            f"{payload.chat_id.strip()} в профиле "
                            f"«{conflict['name']}»"
                        ),
                    )
            try:
                profile = avito_db.create_telegram_profile(
                    conn,
                    payload.name,
                    payload.chat_id,
                    payload.bot_token,
                    payload.enabled,
                    bot_id=identity.get("bot_id") if identity else None,
                    bot_username=identity.get("username") if identity else None,
                    bot_name=identity.get("bot_name") if identity else None,
                )
            except (ValueError, secret_store.SecretStoreError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            return _profile_payload(conn, profile)
        finally:
            conn.close()

    @app.put("/api/telegram/profiles/{profile_id}")
    def api_update_telegram_profile(
        profile_id: int,
        payload: TelegramProfileUpdate,
    ):
        conn = open_db()
        try:
            existing = avito_db.get_telegram_profile(conn, profile_id)
        finally:
            conn.close()
        if existing is None:
            raise HTTPException(status_code=404, detail="Профиль не найден")
        identity = None
        if payload.bot_token:
            identity = resolve_bot_identity(payload.bot_token)
            if not identity.get("ok"):
                raise HTTPException(
                    status_code=422, detail=identity_error(identity)
                )
        conn = open_db()
        try:
            target_chat_id = (
                payload.chat_id
                if payload.chat_id is not None
                else existing["chat_id"]
            )
            target_bot_id = (
                identity.get("bot_id")
                if identity
                else existing.get("bot_id")
            )
            conflict = profile_conflict(
                conn,
                target_bot_id,
                target_chat_id,
                exclude_profile_id=profile_id,
            )
            if conflict:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "Этот бот уже используется для Chat ID "
                        f"{target_chat_id.strip()} в профиле "
                        f"«{conflict['name']}»"
                    ),
                )
            try:
                profile = avito_db.update_telegram_profile(
                    conn,
                    profile_id,
                    name=payload.name,
                    chat_id=payload.chat_id,
                    token=payload.bot_token,
                    enabled=payload.enabled,
                    bot_id=identity.get("bot_id") if identity else None,
                    bot_username=identity.get("username") if identity else None,
                    bot_name=identity.get("bot_name") if identity else None,
                )
            except (ValueError, secret_store.SecretStoreError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            if profile is None:
                raise HTTPException(
                    status_code=404, detail="Профиль не найден"
                )
            return _profile_payload(conn, profile)
        finally:
            conn.close()

    @app.delete("/api/telegram/profiles/{profile_id}")
    def api_delete_telegram_profile(
        profile_id: int, conn=Depends(get_conn)
    ):
        if not avito_db.delete_telegram_profile(conn, profile_id):
            raise HTTPException(status_code=404, detail="Профиль не найден")
        return {"deleted": True}

    @app.post("/api/telegram/profiles/{profile_id}/check")
    def api_check_telegram_profile(profile_id: int):
        conn = open_db()
        try:
            profile = avito_db.get_telegram_profile(conn, profile_id)
            if profile is None:
                raise HTTPException(
                    status_code=404, detail="Профиль не найден"
                )
            try:
                token = avito_db.get_telegram_profile_token(
                    conn, profile_id
                )
            except secret_store.SecretStoreError as exc:
                raise secret_error(exc) from exc
        finally:
            conn.close()
        if not token:
            raise HTTPException(status_code=400, detail="Bot Token не настроен")
        result = resolve_bot_identity(token)
        conn = open_db()
        try:
            avito_db.set_telegram_profile_check_result(
                conn,
                profile_id,
                ok=bool(result.get("ok")),
                error=result.get("error"),
                error_type=result.get("error_type"),
                route=result.get("route"),
                elapsed_ms=int(result.get("elapsed_ms") or 0),
            )
            if result.get("ok") and result.get("bot_id") is not None:
                avito_db.set_telegram_profile_bot_identity(
                    conn,
                    profile_id,
                    result.get("bot_id"),
                    result.get("username"),
                    result.get("bot_name"),
                )
                conflict = profile_conflict(
                    conn,
                    result.get("bot_id"),
                    profile["chat_id"],
                    exclude_profile_id=profile_id,
                )
                if conflict:
                    result["conflict"] = {
                        "profile_id": conflict["id"],
                        "name": conflict["name"],
                    }
            result["profile_id"] = profile_id
            return result
        finally:
            conn.close()

    @app.post("/api/telegram/profiles/{profile_id}/test")
    def api_test_telegram_profile(
        profile_id: int, conn=Depends(get_conn)
    ):
        profile = avito_db.get_telegram_profile(conn, profile_id)
        if profile is None:
            raise HTTPException(status_code=404, detail="Профиль не найден")
        try:
            token = avito_db.get_telegram_profile_token(conn, profile_id)
        except secret_store.SecretStoreError as exc:
            raise secret_error(exc) from exc
        if not token:
            raise HTTPException(status_code=400, detail="Bot Token не настроен")
        if not profile["chat_id"]:
            raise HTTPException(status_code=400, detail="Chat ID не настроен")
        transport = telegram_notifier.build_transport(conn, token=token)
        try:
            result = telegram_notifier.send_test_message(
                token, profile["chat_id"], transport=transport
            )
        finally:
            transport.close()
        result["profile_id"] = profile_id
        return result

    @app.get("/api/settings/storage")
    def api_get_storage(conn=Depends(get_conn)):
        return avito_db.get_storage_settings(conn)

    @app.put("/api/settings/storage")
    def api_set_storage(
        payload: StorageSettingsUpdate, conn=Depends(get_conn)
    ):
        try:
            settings = avito_db.set_storage_settings(
                conn,
                log_max_bytes=payload.log_max_bytes,
                log_backup_count=payload.log_backup_count,
                results_retention_days=payload.results_retention_days,
                results_max_bytes=payload.results_max_bytes,
                backups_retention_days=payload.backups_retention_days,
                backups_keep_last=payload.backups_keep_last,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if logger is not None:
            scheduler_module.apply_log_settings(
                logger,
                settings["log_max_bytes"],
                settings["log_backup_count"],
            )
        return settings

    @app.get("/api/settings/browser")
    def api_get_browser(conn=Depends(get_conn)):
        return avito_db.get_browser_settings(conn)

    @app.put("/api/settings/browser")
    def api_set_browser(
        payload: BrowserSettingsUpdate, conn=Depends(get_conn)
    ):
        try:
            return avito_db.set_browser_settings(
                conn,
                ua_override=payload.ua_override,
                user_agent=payload.user_agent,
                visible=payload.visible,
                manual_timeout_seconds=payload.manual_timeout_seconds,
                captcha_pause_minutes=payload.captcha_pause_minutes,
                super_debug_enabled=payload.super_debug_enabled,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/api/settings/schedule")
    def api_get_schedule(conn=Depends(get_conn)):
        return {
            "jitter_seconds": avito_db.get_schedule_jitter_seconds(conn)
        }

    @app.put("/api/settings/schedule")
    def api_set_schedule(
        payload: ScheduleJitterUpdate, conn=Depends(get_conn)
    ):
        try:
            value = avito_db.set_schedule_jitter_seconds(
                conn, payload.jitter_seconds
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"jitter_seconds": value}

    def _proxy_entries_payload(entries):
        return [
            {
                "index": index,
                "raw": entry.raw,
                "display": entry.display,
                "scheme": entry.scheme,
                "host": entry.host,
                "port": entry.port,
                "username": entry.username,
                "valid": entry.valid,
                "error": entry.error,
                "duplicate": entry.duplicate,
            }
            for index, entry in enumerate(entries)
        ]

    def _selected_proxy_index(entries, selected):
        for index, entry in enumerate(entries):
            if entry.valid and entry.raw == selected:
                return index
        return -1

    @app.get("/api/settings/proxy")
    def api_get_proxy(conn=Depends(get_conn)):
        settings = avito_db.get_proxy_settings(conn)
        entries = proxy_manager.parse_proxy_list(settings["list_text"])
        events = proxy_manager.list_proxy_events(conn, limit=20)
        return localize(
            {
                **settings,
                "entries": _proxy_entries_payload(entries),
                "selected_index": _selected_proxy_index(
                    entries, settings["selected"]
                ),
                "last_used": events[0]["proxy"] if events else None,
                "events": events,
            },
            conn,
        )

    @app.put("/api/settings/proxy")
    def api_set_proxy(
        payload: ProxySettingsUpdate, conn=Depends(get_conn)
    ):
        current = avito_db.get_proxy_settings(conn)
        list_text = (
            payload.list_text
            if payload.list_text is not None
            else current["list_text"]
        )
        mode = payload.mode if payload.mode is not None else current["mode"]
        selected = (
            payload.selected
            if payload.selected is not None
            else current["selected"]
        )
        entries = proxy_manager.parse_proxy_list(list_text)
        if mode not in proxy_manager.PROXY_MODES:
            raise HTTPException(
                status_code=422, detail="Неизвестный режим подключения"
            )
        if mode == "manual":
            if not selected:
                raise HTTPException(
                    status_code=422,
                    detail="Выберите прокси для ручного режима",
                )
            if _selected_proxy_index(entries, selected) < 0:
                raise HTTPException(
                    status_code=422,
                    detail="Выбранный прокси отсутствует в списке",
                )
        try:
            return avito_db.set_proxy_settings(
                conn,
                list_text=list_text,
                mode=mode,
                selected=selected,
                check_timeout_seconds=payload.check_timeout_seconds,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/settings/proxy/parse")
    def api_parse_proxy(payload: ProxyParseRequest):
        entries = proxy_manager.parse_proxy_list(payload.list_text)
        return {"entries": _proxy_entries_payload(entries)}

    @app.post("/api/settings/proxy/check")
    def api_check_proxy(
        payload: ProxyCheckRequest, conn=Depends(get_conn)
    ):
        settings = avito_db.get_proxy_settings(conn)
        text = payload.list_text or settings["list_text"]
        timeout = payload.timeout or settings["check_timeout_seconds"]
        entries = proxy_manager.parse_proxy_list(text)
        if len(entries) > 50:
            raise HTTPException(
                status_code=422,
                detail="Слишком много прокси для проверки (максимум 50)",
            )
        results = proxy_manager.check_proxy_list(entries, timeout)
        avito_db.set_proxy_check_results(
            conn,
            [
                {
                    "raw": entries[item["index"]].raw,
                    "ok": item.get("ok"),
                    "status": item.get("status"),
                }
                for item in results
                if 0 <= int(item.get("index", -1)) < len(entries)
            ],
        )
        return {"results": results}

    @app.post("/api/settings/proxy/check-one")
    def api_check_one_proxy(
        payload: ProxyCheckRequest, conn=Depends(get_conn)
    ):
        settings = avito_db.get_proxy_settings(conn)
        text = payload.list_text or settings["list_text"]
        timeout = payload.timeout or settings["check_timeout_seconds"]
        entries = proxy_manager.parse_proxy_list(text)
        if payload.index is None or not (
            0 <= payload.index < len(entries)
        ):
            raise HTTPException(
                status_code=422, detail="Прокси не выбран"
            )
        result = proxy_manager.check_proxy(
            entries[payload.index], timeout
        )
        result["index"] = payload.index
        result["display"] = entries[payload.index].display
        avito_db.set_proxy_check_results(
            conn,
            [
                {
                    "raw": entries[payload.index].raw,
                    "ok": result.get("ok"),
                    "status": result.get("status"),
                }
            ],
        )
        return result

    @app.get("/api/settings/proxy/events")
    def api_proxy_events(
        limit: int = Query(default=50, ge=1, le=200),
        conn=Depends(get_conn),
    ):
        return localize(
            {
                "items": proxy_manager.list_proxy_events(
                    conn, limit=limit
                )
            },
            conn,
        )

    @app.get("/api/browser/manual")
    def api_get_browser_manual(conn=Depends(get_conn)):
        return avito_db.get_browser_manual_state(conn)

    @app.post("/api/browser/manual")
    def api_set_browser_manual(
        payload: BrowserManualAction, conn=Depends(get_conn)
    ):
        state = avito_db.get_browser_manual_state(conn)
        if state["state"] != "waiting":
            raise HTTPException(
                status_code=409,
                detail="Ручное вмешательство сейчас не ожидается",
            )
        action_file = resolved_db.with_suffix(".manual")
        try:
            action_file.write_text(payload.action, encoding="utf-8")
        except OSError as exc:
            raise HTTPException(
                status_code=500,
                detail=f"Не удалось передать действие сборщику: {exc}",
            ) from exc
        return {"status": "sent", "action": payload.action}

    @app.get("/api/browser/diagnostics")
    def api_browser_diagnostics():
        page_json = results_dir / "page_1.json"
        if not page_json.exists():
            return {"available": False}
        try:
            data = json.loads(page_json.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"available": False}
        return {
            "available": True,
            "user_agent": data.get("user_agent"),
            "browser_mode": data.get("browser_mode"),
            "blocked": data.get("blocked"),
            "block_reason": data.get("block_reason"),
            "block_kind": data.get("block_kind"),
            "fetched_at": data.get("fetched_at"),
        }

    def _save_upload(file: UploadFile) -> Path:
        """Copy an uploaded archive to a controlled temporary file."""
        fd, name = tempfile.mkstemp(prefix="ah-upload-", suffix=".zip")
        os.close(fd)
        path = Path(name)
        size = 0
        try:
            with path.open("wb") as destination:
                while True:
                    chunk = file.file.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > backup_service.MAX_ARCHIVE_BYTES:
                        raise HTTPException(
                            status_code=413,
                            detail="Архив слишком большой",
                        )
                    destination.write(chunk)
        except Exception:
            path.unlink(missing_ok=True)
            raise
        return path

    @app.post("/api/backup/export")
    def api_backup_export(payload: BackupExportRequest):
        if app.state.restoring:
            raise HTTPException(
                status_code=409, detail="Идёт восстановление из архива"
            )
        password = (payload.password or "").strip()
        if password and len(password) < 8:
            raise HTTPException(
                status_code=422,
                detail="Пароль архива должен быть не короче 8 символов",
            )
        try:
            zip_path = backup_service.export_backup(
                resolved_db, backup_dir, password or None
            )
        except backup_service.BackupError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return FileResponse(
            zip_path,
            media_type="application/zip",
            filename=zip_path.name,
            background=BackgroundTask(
                shutil.rmtree, zip_path.parent, True
            ),
        )

    @app.post("/api/backup/inspect")
    def api_backup_inspect(
        file: UploadFile = File(...), password: str = Form("")
    ):
        temp = _save_upload(file)
        try:
            return backup_service.inspect_backup(
                temp, (password or "").strip() or None
            )
        except backup_service.BackupError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            temp.unlink(missing_ok=True)

    @app.post("/api/backup/import")
    def api_backup_import(
        file: UploadFile = File(...),
        password: str = Form(""),
        confirm: str = Form(""),
    ):
        if confirm != "yes":
            raise HTTPException(
                status_code=400,
                detail="Подтвердите полное восстановление",
            )
        if app.state.restoring or not app.state.backup_lock.acquire(
            blocking=False
        ):
            raise HTTPException(
                status_code=409,
                detail="Восстановление уже выполняется",
            )
        app.state.restoring = True
        temp: Path | None = None
        try:
            temp = _save_upload(file)
            preview = backup_service.import_backup(
                temp,
                (password or "").strip() or None,
                resolved_db,
                backup_dir,
                manager=manager,
            )
            app.state.db_initialized = True
            return {"ok": True, "preview": preview}
        except backup_service.BackupError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
            app.state.restoring = False
            app.state.backup_lock.release()

    @app.get("/api/backup/events")
    def api_backup_events(conn=Depends(get_conn)):
        return {"items": avito_db.list_backup_events(conn, limit=20)}

    @app.get("/api/maintenance/status")
    def api_maintenance_status(conn=Depends(get_conn)):
        return maintenance.get_status(
            conn,
            resolved_db,
            backups_dir=backup_dir,
            lock_path=(
                paths.lock_file
                if paths is not None
                else resolved_db.with_suffix(".lock")
            ),
            scheduler_status=manager,
            results_dir=results_dir,
            log_path=scheduler_log_path,
            collector_log_path=collector_log_path,
        )

    @app.post("/api/maintenance/prune")
    def api_maintenance_prune(conn=Depends(get_conn)):
        settings = avito_db.get_storage_settings(conn)
        active = bool(manager.is_collecting) if manager is not None else False
        return maintenance.run_storage_maintenance(
            resolved_db,
            results_dir=results_dir,
            backups_dir=backup_dir,
            settings=settings,
            active_scan=active,
            logger=logger,
        )

    @app.post("/api/maintenance/cleanup")
    def api_maintenance_cleanup(payload: CleanupRequest):
        if not payload.confirm:
            raise HTTPException(
                status_code=400,
                detail="Требуется явное подтверждение очистки",
            )
        try:
            result = maintenance.cleanup_database(
                resolved_db,
                backups_dir=backup_dir,
                guard=manager.run_guard if manager is not None else None,
                scheduler_status=manager,
                logger=logger,
            )
        except maintenance.MaintenanceError as exc:
            status_code = (
                409
                if exc.code in ("scheduler_running", "active_scan")
                else 500
            )
            raise HTTPException(
                status_code=status_code, detail=str(exc)
            ) from exc

        # The cleanup resets scheduler_state.  In integrated mode the
        # scheduler thread is still alive, so restore its service marker.
        if manager is not None and manager.is_running:
            state_conn = avito_db.connect(resolved_db)
            try:
                avito_db.set_scheduler_state(
                    state_conn, "started_at", avito_db.utcnow()
                )
                avito_db.set_scheduler_state(
                    state_conn, "current_search_id", ""
                )
            finally:
                state_conn.close()
        return result

    return app


app = create_app()


if __name__ == "__main__":
    try:
        uvicorn.run(
            "web_app:app",
            host=HOST,
            port=PORT,
            reload=False,
            log_level="info",
        )
    except OSError as exc:
        print(
            f"Не удалось запустить веб-интерфейс на {HOST}:{PORT}: {exc}",
            file=sys.stderr,
        )
        raise SystemExit(1)
    except SystemExit as exc:
        if exc.code not in (0, None):
            print(
                f"Не удалось запустить веб-интерфейс на {HOST}:{PORT}. "
                "Возможно, порт занят.",
                file=sys.stderr,
            )
        raise

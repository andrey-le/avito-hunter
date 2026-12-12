#!/usr/bin/env python3
"""Service layer for manual AI analysis and persistence.

The service keeps SQLite connections short-lived: it reads the listing,
profile and provider settings, closes the connection, performs the network
call, then opens a new connection for the UPSERT.  A slow AI request therefore
never holds a SQLite lock.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import ai_analysis
import ai_provider
import avito_db

AI_ANALYSIS_LOGGER = logging.getLogger("avito_ai")

_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _listing_lock(avito_id: str) -> threading.Lock:
    with _LOCKS_GUARD:
        lock = _LOCKS.get(avito_id)
        if lock is None:
            lock = threading.Lock()
            _LOCKS[avito_id] = lock
        return lock


def _profile_summary(profile: Any) -> dict[str, Any]:
    return {
        "id": profile["id"],
        "name": profile["name"],
        "enabled": bool(profile["enabled"]),
        "version": int(profile["version"]),
    }


def resolve_profile(
    conn,
    avito_id: str,
    requested_profile_id: int | None = None,
) -> dict[str, Any]:
    """Resolve the profile for a listing.

    An explicit profile always wins.  Otherwise the profiles linked through
    the searches that found the listing are used.  Multiple different profiles
    are ambiguous and require an explicit choice.
    """
    if requested_profile_id is not None:
        profile = avito_db.get_ai_profile(conn, requested_profile_id)
        if profile is None:
            return {
                "ok": False,
                "error_code": "profile_not_found",
                "error": "AI-профиль не найден",
            }
        if not profile["enabled"]:
            return {
                "ok": False,
                "error_code": "profile_disabled",
                "error": "AI-профиль отключён",
            }
        return {"ok": True, "profile": dict(profile)}

    rows = conn.execute(
        """
        SELECT DISTINCT p.*
        FROM listing_searches ls
        JOIN search_queries sq ON sq.id = ls.search_id
        JOIN ai_profiles p ON p.id = sq.ai_profile_id
        WHERE ls.avito_id = ? AND sq.ai_profile_id IS NOT NULL
        ORDER BY p.id
        """,
        (avito_id,),
    ).fetchall()
    if not rows:
        return {
            "ok": False,
            "error_code": "profile_required",
            "error": (
                "У объявления нет AI-профиля. Выберите профиль вручную."
            ),
        }
    if len(rows) > 1:
        return {
            "ok": False,
            "error_code": "ambiguous_profile",
            "error": (
                "Объявление найдено несколькими поисками с разными "
                "AI-профилями. Выберите профиль явно."
            ),
            "profiles": [_profile_summary(row) for row in rows],
        }
    profile = rows[0]
    if not profile["enabled"]:
        return {
            "ok": False,
            "error_code": "profile_disabled",
            "error": "AI-профиль отключён",
        }
    return {"ok": True, "profile": dict(profile)}


def resolve_auto_profile(conn, avito_id: str) -> dict[str, Any] | None:
    """Pick the profile for an automatic analysis.

    The rule is deterministic and intentionally different from the manual
    ``resolve_profile``: the profile of the first suitable search query by ID
    wins, so several searches that found the same listing never produce
    several analyses.  Disabled profiles are never selected.
    """
    row = conn.execute(
        """
        SELECT p.*
        FROM listing_searches ls
        JOIN search_queries sq ON sq.id = ls.search_id
        JOIN ai_profiles p ON p.id = sq.ai_profile_id
        WHERE ls.avito_id = ? AND p.enabled = 1
        ORDER BY sq.id ASC, p.id ASC
        LIMIT 1
        """,
        (avito_id,),
    ).fetchone()
    return dict(row) if row is not None else None


def _record_attempt(
    db_path: str | Path,
    avito_id: str,
    profile: dict[str, Any] | None,
    profile_version: int | None,
    model: str | None,
    status: str,
    error_code: str | None = None,
    finish_reason: str | None = None,
    usage: Any = None,
    duration_ms: int | None = None,
) -> int | None:
    """Persist one provider call; never fail the analysis because of it."""
    tokens = ai_provider.usage_tokens(usage)
    conn = avito_db.connect(db_path)
    try:
        return avito_db.record_ai_analysis_attempt(
            conn,
            avito_id,
            profile["id"] if profile else None,
            profile_version,
            model,
            status,
            error_code=error_code,
            finish_reason=finish_reason,
            duration_ms=duration_ms,
            usage_json=usage,
            **tokens,
        )
    except Exception:
        AI_ANALYSIS_LOGGER.exception(
            "failed to record AI attempt listing=%s", avito_id
        )
        return None
    finally:
        conn.close()


def analyze_listing_and_save(
    db_path: str | Path,
    avito_id: str,
    profile_id: int | None = None,
    http_client: Any | None = None,
    timeout_seconds: float | None = None,
) -> dict[str, Any]:
    """Run one manual analysis and persist the validated result.

    On any error the previous successful ``ai_analyses`` row is left untouched.
    ``timeout_seconds`` overrides the provider timeout for this single call; it
    is used by the automatic analysis to honour its own limit.
    """
    lock = _listing_lock(avito_id)
    if not lock.acquire(blocking=False):
        return {
            "ok": False,
            "error_code": "analysis_in_progress",
            "error": "Анализ этого объявления уже выполняется",
        }
    try:
        conn = avito_db.connect(db_path)
        try:
            listing = avito_db.get_listing(conn, avito_id)
            if listing is None:
                return {
                    "ok": False,
                    "error_code": "listing_not_found",
                    "error": "Объявление не найдено",
                }
            settings = avito_db.get_ai_settings(conn)
            try:
                api_key = avito_db.get_ai_api_key(conn)
            except Exception:
                return {
                    "ok": False,
                    "error_code": "api_key_error",
                    "error": "Не удалось прочитать сохранённый API Key",
                }
            resolved = resolve_profile(conn, avito_id, profile_id)
        finally:
            conn.close()

        if not resolved["ok"]:
            return resolved
        if not settings["base_url"] or not settings["model"]:
            return {
                "ok": False,
                "error_code": "ai_not_configured",
                "error": (
                    "AI-провайдер не настроен: укажите Base URL и Model "
                    "в разделе «AI-провайдер»"
                ),
            }

        profile = resolved["profile"]
        profile_version = int(profile["version"])
        config = ai_provider.AIConfig.from_settings(settings, api_key)
        if timeout_seconds is not None:
            config = replace(config, timeout_seconds=float(timeout_seconds))
        listing_payload = ai_analysis.build_listing_payload(listing)

        started = time.monotonic()
        try:
            analysis = ai_analysis.analyze_listing(
                config, profile, listing_payload, http_client=http_client
            )
        except ai_provider.AIProviderError as exc:
            safe_message = ai_provider.sanitize_text(exc.message, api_key)
            _record_attempt(
                db_path,
                avito_id,
                profile,
                profile_version,
                settings["model"],
                "error",
                error_code=exc.code,
                duration_ms=int((time.monotonic() - started) * 1000),
            )
            AI_ANALYSIS_LOGGER.warning(
                "AI analysis failed stage=provider listing=%s code=%s "
                "status=%s error=%s",
                avito_id,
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
            usage = getattr(exc, "usage", None)
            finish_reason = getattr(exc, "finish_reason", None)
            _record_attempt(
                db_path,
                avito_id,
                profile,
                profile_version,
                getattr(exc, "model", None) or settings["model"],
                "error",
                error_code="invalid_analysis",
                finish_reason=finish_reason,
                usage=usage,
                duration_ms=getattr(exc, "duration_ms", None),
            )
            AI_ANALYSIS_LOGGER.warning(
                "AI analysis failed stage=validation listing=%s error=%s",
                avito_id,
                str(exc),
            )
            return {
                "ok": False,
                "error_code": "invalid_analysis",
                "error": str(exc),
                "usage": usage or {},
                "finish_reason": finish_reason,
            }
        except Exception as exc:
            _record_attempt(
                db_path,
                avito_id,
                profile,
                profile_version,
                settings["model"],
                "error",
                error_code="unknown_error",
                duration_ms=int((time.monotonic() - started) * 1000),
            )
            AI_ANALYSIS_LOGGER.exception(
                "AI analysis failed stage=unknown listing=%s error_type=%s",
                avito_id,
                type(exc).__name__,
            )
            return {
                "ok": False,
                "error_code": "unknown_error",
                "error": "Неизвестная ошибка AI-провайдера",
            }

        attempt_id = _record_attempt(
            db_path,
            avito_id,
            profile,
            profile_version,
            analysis.get("model") or settings["model"],
            "ok",
            finish_reason=analysis.get("finish_reason"),
            usage=analysis.get("usage"),
            duration_ms=analysis.get("duration_ms"),
        )

        # Re-check the profile after the network call.  A changed or disabled
        # profile must not be saved under an outdated configuration.
        conn = avito_db.connect(db_path)
        try:
            current = avito_db.get_ai_profile(conn, profile["id"])
            if current is None:
                return {
                    "ok": False,
                    "error_code": "profile_changed",
                    "error": (
                        "AI-профиль был удалён во время анализа. "
                        "Результат не сохранён."
                    ),
                }
            if not current["enabled"]:
                return {
                    "ok": False,
                    "error_code": "profile_disabled",
                    "error": (
                        "AI-профиль был отключён во время анализа. "
                        "Результат не сохранён."
                    ),
                }
            if int(current["version"]) != profile_version:
                return {
                    "ok": False,
                    "error_code": "profile_changed",
                    "error": (
                        "AI-профиль был изменён во время анализа. "
                        "Результат не сохранён."
                    ),
                }
            saved = avito_db.upsert_ai_analysis(
                conn,
                avito_id,
                profile["id"],
                profile_version,
                analysis.get("model") or settings["model"],
                analysis["result"]["schema_version"],
                analysis["result"],
                attempt_id=attempt_id,
            )
        finally:
            conn.close()

        return {
            "ok": True,
            "analysis": saved,
            "profile": _profile_summary(profile),
            "listing": {
                "avito_id": listing["avito_id"],
                "title": listing["title"],
            },
            "usage": analysis.get("usage") or {},
            "finish_reason": analysis.get("finish_reason"),
            "duration_ms": analysis.get("duration_ms"),
        }
    finally:
        lock.release()

#!/usr/bin/env python3
"""Telegram notifications for Avito Hunter.

Events are written to a SQLite transactional outbox inside the same
transaction as the listing import.  HTTP requests are made only by the
scheduler-side ``process_outbox`` function, never inside the import
transaction and never from FastAPI.
"""

from __future__ import annotations

import html
import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

import app_time
import avito_db
import proxy_manager
import secret_store
import telegram_transport

MAX_ATTEMPTS = 5
TELEGRAM_API = "https://api.telegram.org"
# A new-listing event is held until the automatic AI analysis appears, but no
# longer than this.  After the deadline it is sent as a fallback so a broken or
# disabled AI provider never loses notifications.
AI_HOLD_SECONDS = 300
# Telegram rejects messages longer than this.  The AI score line is appended to
# an already formatted message, so the final text is kept within the limit.
MAX_MESSAGE_LENGTH = 4096
# The project stores AI scores on a 0–100 scale (see ai_analysis.py).
AI_SCORE_MAX = 100
# A fallback message is sent without the AI score when the analysis is late.
# When the analysis finally appears, the score is delivered as a follow-up
# event so the user never loses it.
AI_SCORE_EVENT = "ai_score"
LATE_AI_SCORE_DAYS = 7


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _absolute_url(url: str | None) -> str:
    if not url:
        return ""
    if url.startswith("/"):
        return "https://www.avito.ru" + url
    return url


def _price_text(payload: dict[str, Any]) -> str:
    return str(payload.get("price_text") or payload.get("price") or "—")


def _escape(value: Any) -> str:
    return html.escape(str(value if value is not None else "—"))


_HTML_TAG_RE = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9]*)([^>]*)>")


def _limit_message(text: str, limit: int = MAX_MESSAGE_LENGTH) -> str:
    """Keep an HTML message within Telegram's length limit.

    The cut never splits an HTML tag or entity, and tags left open by the cut
    are closed so Telegram can still parse the message.
    """
    if len(text) <= limit:
        return text
    suffix = "…"

    def trim(budget: int) -> str:
        cut = text[: max(0, budget)]
        if cut.rfind("<") > cut.rfind(">"):
            cut = cut[: cut.rfind("<")]
        if cut.rfind("&") > cut.rfind(";"):
            cut = cut[: cut.rfind("&")]
        return cut

    def open_tags(value: str) -> list[str]:
        tags: list[str] = []
        for match in _HTML_TAG_RE.finditer(value):
            closing = match.group(1)
            tag = match.group(2).lower()
            rest = match.group(3)
            if closing:
                if tags and tags[-1] == tag:
                    tags.pop()
            elif not rest.rstrip().endswith("/"):
                tags.append(tag)
        return tags

    budget = limit - len(suffix)
    cut = trim(budget)
    closing = "".join(f"</{tag}>" for tag in reversed(open_tags(cut)))
    while cut and len(cut) + len(suffix) + len(closing) > limit:
        budget -= len(cut) + len(suffix) + len(closing) - limit
        cut = trim(budget)
        closing = "".join(f"</{tag}>" for tag in reversed(open_tags(cut)))
    return cut + suffix + closing


def _ai_score_line(payload: dict[str, Any]) -> str:
    """Return the AI score line for a new-listing message, if available."""
    score = payload.get("ai_score")
    if score is None or isinstance(score, bool):
        return ""
    try:
        score_int = int(score)
    except (TypeError, ValueError):
        return ""
    if not 0 <= score_int <= AI_SCORE_MAX:
        return ""
    return f"🤖 AI: {_escape(score_int)}/{AI_SCORE_MAX}"


def format_message(event_type: str, payload: dict[str, Any]) -> str:
    title = _escape(payload.get("title"))
    price = _escape(_price_text(payload))
    location = _escape(payload.get("location"))
    search_value = payload.get("search_names") or payload.get("search_name")
    if isinstance(search_value, list):
        search_value = ", ".join(str(item) for item in search_value)
    search_name = _escape(search_value)
    url = _escape(_absolute_url(payload.get("url")))
    link = f'<a href="{url}">Ссылка</a>' if url else ""

    if event_type == "new_listing":
        ai_line = _ai_score_line(payload)
        ai_suffix = f"{ai_line}\n" if ai_line else ""
        message = (
            "🆕 <b>Новое объявление</b>\n\n"
            f"<b>Название:</b> {title}\n"
            f"<b>Цена:</b> {price}\n"
            f"<b>Местоположение:</b> {location}\n"
            f"<b>Найдено в поиске:</b> {search_name}\n"
            f"{ai_suffix}\n{link}"
        )
    elif event_type == AI_SCORE_EVENT:
        score = _escape(payload.get("ai_score"))
        verdict = _escape(payload.get("verdict"))
        summary = str(payload.get("summary") or "").strip()
        lines = [
            "🤖 <b>AI-оценка</b>",
            "",
            f"<b>Название:</b> {title}",
            f"<b>AI:</b> {score}/{AI_SCORE_MAX} · {verdict}",
        ]
        if summary:
            lines.append(f"<b>Кратко:</b> {_escape(summary)}")
        lines.extend(["", link])
        message = "\n".join(lines)
    elif event_type == "price_drop":
        old_price = _escape(payload.get("old_price"))
        new_price = _escape(payload.get("new_price"))
        change = _escape(payload.get("change"))
        message = (
            "📉 <b>Снижение цены</b>\n\n"
            f"<b>Название:</b> {title}\n"
            f"<b>Было:</b> {old_price}\n"
            f"<b>Стало:</b> {new_price}\n"
            f"<b>Изменение:</b> −{change}\n\n{link}"
        )
    elif event_type == "reservation":
        message = (
            "🔒 <b>Объявление зарезервировано</b>\n\n"
            f"<b>Название:</b> {title}\n"
            f"<b>Цена:</b> {price}\n\n{link}"
        )
    elif event_type == "search_error":
        message = (
            "⚠️ <b>Ошибка поиска</b>\n\n"
            f"<b>Поиск:</b> {search_name}\n"
            f"<b>Время:</b> {_escape(payload.get('time'))}\n"
            f"<b>Ошибка:</b> {_escape(payload.get('error'))}"
        )
    elif event_type == "http_429":
        message = (
            "🚫 <b>HTTP 429</b>\n\n"
            f"<b>Поиск:</b> {search_name}\n"
            f"<b>Время:</b> {_escape(payload.get('time'))}\n"
            f"<b>Ошибка:</b> {_escape(payload.get('error'))}"
        )
    else:
        message = _escape(payload.get("text") or "Avito Hunter")
    return _limit_message(message)


def enqueue_event(
    conn: sqlite3.Connection,
    event_type: str,
    event_key: str,
    payload: dict[str, Any],
    created_at: str | None = None,
    status: str = "pending",
    next_attempt_at: str | None = None,
    profile_ids: list[int] | None = None,
) -> bool:
    """Insert one outbox row per Telegram profile.

    ``profile_ids=None`` keeps the legacy single-row behaviour (used by
    callers that do not know about profiles); an explicit empty list means
    "no recipients" and inserts nothing.
    """
    now = created_at or utcnow()
    payload = dict(payload)
    payload.setdefault("text", format_message(event_type, payload))
    if profile_ids is None:
        targets: list[int | None] = [None]
    else:
        targets = list(profile_ids)
        if not targets:
            return False
    inserted = False
    for profile_id in targets:
        if profile_id is None:
            # Legacy rows have no profile; keep the old one-row-per-event
            # behaviour for callers that do not know about profiles.
            exists = conn.execute(
                "SELECT 1 FROM telegram_outbox "
                "WHERE event_key = ? AND profile_id IS NULL",
                (event_key,),
            ).fetchone()
            if exists is not None:
                continue
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO telegram_outbox(
                event_type, event_key, payload_json, status, attempts,
                created_at, next_attempt_at, profile_id
            ) VALUES(?, ?, ?, ?, 0, ?, ?, ?)
            """,
            (
                event_type,
                event_key,
                json.dumps(payload, ensure_ascii=False),
                status,
                now,
                next_attempt_at or now,
                profile_id,
            ),
        )
        inserted = inserted or cursor.rowcount > 0
    return inserted


def _event_rows(
    conn: sqlite3.Connection, base_key: str
) -> list[sqlite3.Row]:
    """Return all outbox rows of one logical event (all profiles)."""
    return conn.execute(
        "SELECT * FROM telegram_outbox WHERE event_key = ? ORDER BY id",
        (base_key,),
    ).fetchall()


def _search_name(conn: sqlite3.Connection, search_id: int | None) -> str:
    if search_id is None:
        return "—"
    row = conn.execute(
        "SELECT name FROM search_queries WHERE id = ?", (search_id,)
    ).fetchone()
    return row["name"] if row else "—"


def _search_profile_ids(
    conn: sqlite3.Connection, search_id: int | None
) -> list[int]:
    """Return the Telegram profiles of a search.

    Explicit bindings win.  For backward compatibility a search with the
    legacy ``telegram_enabled`` flag and no bindings uses the first (main)
    profile, so old API clients keep their previous behaviour.
    """
    if search_id is None:
        return []
    bound = avito_db.get_search_telegram_profile_ids(conn, search_id)
    if bound:
        # Explicit bindings win, even when every bound profile is disabled:
        # a disabled profile must not silently fall back to another one.
        active = avito_db.get_active_search_telegram_profiles(
            conn, search_id
        )
        return [int(profile["id"]) for profile in active]
    row = conn.execute(
        "SELECT telegram_enabled FROM search_queries WHERE id = ?",
        (int(search_id),),
    ).fetchone()
    if row is None or int(row["telegram_enabled"] or 0) != 1:
        return []
    profiles = [
        profile
        for profile in avito_db.list_telegram_profiles(conn)
        if profile["enabled"]
    ]
    return [int(profiles[0]["id"])] if profiles else []


def _stored_ai_score(conn: sqlite3.Connection, avito_id: str) -> int | None:
    """Return the stored AI score for a listing, or None when absent/invalid."""
    if not avito_id:
        return None
    row = conn.execute(
        "SELECT score FROM ai_analyses WHERE listing_id = ?", (avito_id,)
    ).fetchone()
    if row is None:
        return None
    try:
        score = int(row["score"])
    except (TypeError, ValueError):
        return None
    if not 0 <= score <= AI_SCORE_MAX:
        return None
    return score


def _parse_allowed_verdicts(raw: Any) -> list[str]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [str(value) for value in data]


def evaluate_new_listing_filters(
    conn: sqlite3.Connection,
    avito_id: str,
    settings: dict[str, Any],
    new_reserved: Any,
    new_shipping: Any,
) -> dict[str, Any]:
    """Evaluate global and per-search filters for a new-listing event.

    Global filters have priority.  If no search is linked (for example a CLI
    import without ``--search-id``), the event is allowed as before.
    """
    reasons: list[str] = []
    if settings["exclude_reserved"] and new_reserved is True:
        reasons.append("global_reserved")
    if settings["exclude_delivery"] and new_shipping is False:
        reasons.append("global_delivery")
    if reasons:
        return {
            "allowed": False,
            "reason": ",".join(reasons),
            "search_names": [],
        }

    rows = conn.execute(
        """
        SELECT sq.id, sq.name, sq.telegram_enabled, sq.ai_filter_enabled,
               sq.ai_min_score, sq.ai_allowed_verdicts,
               sq.ai_unanalyzed_policy
        FROM listing_searches ls
        JOIN search_queries sq ON sq.id = ls.search_id
        WHERE ls.avito_id = ?
        ORDER BY sq.id
        """,
        (avito_id,),
    ).fetchall()
    if not rows:
        return {"allowed": True, "reason": None, "search_names": []}

    analysis = conn.execute(
        "SELECT score, verdict FROM ai_analyses WHERE listing_id = ?",
        (avito_id,),
    ).fetchone()
    allowed_names: list[str] = []
    for row in rows:
        if not row["telegram_enabled"]:
            reasons.append("search_disabled")
            continue
        if not row["ai_filter_enabled"]:
            allowed_names.append(row["name"])
            continue
        if analysis is None:
            if (row["ai_unanalyzed_policy"] or "send") == "skip":
                reasons.append("ai_unanalyzed_skip")
                continue
            allowed_names.append(row["name"])
            continue
        if (
            row["ai_min_score"] is not None
            and analysis["score"] < row["ai_min_score"]
        ):
            reasons.append("ai_score_low")
            continue
        allowed_verdicts = _parse_allowed_verdicts(
            row["ai_allowed_verdicts"]
        )
        if allowed_verdicts and analysis["verdict"] not in allowed_verdicts:
            reasons.append("ai_verdict_not_allowed")
            continue
        allowed_names.append(row["name"])

    if allowed_names:
        return {
            "allowed": True,
            "reason": None,
            "search_names": allowed_names,
        }
    unique_reasons = list(dict.fromkeys(reasons))
    return {
        "allowed": False,
        "reason": ",".join(unique_reasons) or "no_allowed_search",
        "search_names": [],
    }


def should_hold_for_ai(conn: sqlite3.Connection, avito_id: str) -> bool:
    """Return True when a new-listing event must wait for the AI analysis.

    The event is held only when the automatic analysis is enabled and the
    provider is configured, the listing has no analysis yet, and at least one
    linked search uses the AI filter with the "send unanalyzed" policy.  In
    every other case the existing immediate behaviour is kept.
    """
    if not avito_db.get_ai_auto_settings(conn)["enabled"]:
        return False
    ai = avito_db.get_ai_settings(conn)
    if not ai["base_url"] or not ai["model"]:
        return False
    if (
        conn.execute(
            "SELECT 1 FROM ai_analyses WHERE listing_id = ?", (avito_id,)
        ).fetchone()
        is not None
    ):
        return False
    return (
        conn.execute(
            "SELECT 1 FROM listing_searches ls "
            "JOIN search_queries sq ON sq.id = ls.search_id "
            "WHERE ls.avito_id = ? AND sq.ai_filter_enabled = 1 "
            "AND sq.ai_unanalyzed_policy = 'send' LIMIT 1",
            (avito_id,),
        ).fetchone()
        is not None
    )


def _should_hold_for_search(
    conn: sqlite3.Connection, search_id: int | None, avito_id: str
) -> bool:
    """Return True when this search's AI filter wants to wait for analysis."""
    if search_id is None:
        return False
    if not avito_db.get_ai_auto_settings(conn)["enabled"]:
        return False
    ai = avito_db.get_ai_settings(conn)
    if not ai["base_url"] or not ai["model"]:
        return False
    if (
        conn.execute(
            "SELECT 1 FROM ai_analyses WHERE listing_id = ?", (avito_id,)
        ).fetchone()
        is not None
    ):
        return False
    row = conn.execute(
        "SELECT ai_filter_enabled, ai_unanalyzed_policy "
        "FROM search_queries WHERE id = ?",
        (int(search_id),),
    ).fetchone()
    return bool(
        row
        and row["ai_filter_enabled"]
        and (row["ai_unanalyzed_policy"] or "send") == "send"
    )


def evaluate_ai_filter(
    conn: sqlite3.Connection, avito_id: str
) -> dict[str, Any]:
    """Evaluate only the per-search AI filter against the stored analysis."""
    analysis = conn.execute(
        "SELECT score, verdict FROM ai_analyses WHERE listing_id = ?",
        (avito_id,),
    ).fetchone()
    if analysis is None:
        return {"allowed": True, "reason": "no_analysis", "search_names": []}
    rows = conn.execute(
        """
        SELECT sq.name, sq.ai_filter_enabled, sq.ai_min_score,
               sq.ai_allowed_verdicts
        FROM listing_searches ls
        JOIN search_queries sq ON sq.id = ls.search_id
        WHERE ls.avito_id = ?
        ORDER BY sq.id
        """,
        (avito_id,),
    ).fetchall()
    allowed_names: list[str] = []
    reasons: list[str] = []
    for row in rows:
        if not row["ai_filter_enabled"]:
            allowed_names.append(row["name"])
            continue
        if (
            row["ai_min_score"] is not None
            and analysis["score"] < row["ai_min_score"]
        ):
            reasons.append("ai_score_low")
            continue
        allowed_verdicts = _parse_allowed_verdicts(row["ai_allowed_verdicts"])
        if allowed_verdicts and analysis["verdict"] not in allowed_verdicts:
            reasons.append("ai_verdict_not_allowed")
            continue
        allowed_names.append(row["name"])
    if allowed_names:
        return {"allowed": True, "reason": None, "search_names": allowed_names}
    return {
        "allowed": False,
        "reason": ",".join(dict.fromkeys(reasons)) or "no_allowed_search",
        "search_names": [],
    }


def _search_ai_filter_config(
    conn: sqlite3.Connection, search_id: int | None
) -> dict[str, Any]:
    """Return whether the search has an active, non-empty AI filter."""
    if search_id is None:
        return {"applicable": False, "reason": "no_search"}
    row = conn.execute(
        "SELECT ai_filter_enabled, ai_min_score, ai_allowed_verdicts "
        "FROM search_queries WHERE id = ?",
        (int(search_id),),
    ).fetchone()
    if row is None:
        return {"applicable": False, "reason": "no_search"}
    if not row["ai_filter_enabled"]:
        return {"applicable": False, "reason": "ai_filter_disabled"}
    if row["ai_min_score"] is None and not _parse_allowed_verdicts(
        row["ai_allowed_verdicts"]
    ):
        return {"applicable": False, "reason": "ai_filter_no_criteria"}
    return {"applicable": True, "reason": None}


def evaluate_search_ai_filter(
    conn: sqlite3.Connection, search_id: int | None, avito_id: str
) -> dict[str, Any]:
    """Evaluate the AI filter of one search against the stored analysis.

    ``applicable`` is False when the search has no active AI filter or no
    criteria.  In that state the filter does not restrict notifications, and
    ``notify_ai_passed`` must not treat an arbitrary analysis as passed.
    """
    config = _search_ai_filter_config(conn, search_id)
    if not config["applicable"]:
        return {
            "applicable": False,
            "allowed": False,
            "reason": config["reason"],
        }
    analysis = conn.execute(
        "SELECT score, verdict FROM ai_analyses WHERE listing_id = ?",
        (avito_id,),
    ).fetchone()
    if analysis is None:
        return {
            "applicable": True,
            "allowed": False,
            "reason": "no_analysis",
        }
    row = conn.execute(
        "SELECT ai_min_score, ai_allowed_verdicts "
        "FROM search_queries WHERE id = ?",
        (int(search_id),),
    ).fetchone()
    if row is None:
        return {
            "applicable": False,
            "allowed": False,
            "reason": "no_search",
        }
    min_score = row["ai_min_score"]
    allowed_verdicts = _parse_allowed_verdicts(row["ai_allowed_verdicts"])
    if min_score is not None and analysis["score"] < min_score:
        return {
            "applicable": True,
            "allowed": False,
            "reason": "ai_score_low",
        }
    if allowed_verdicts and analysis["verdict"] not in allowed_verdicts:
        return {
            "applicable": True,
            "allowed": False,
            "reason": "ai_verdict_not_allowed",
        }
    return {"applicable": True, "allowed": True, "reason": None}


def _load_payload(row: Any) -> dict[str, Any]:
    try:
        payload = json.loads(row["payload_json"] or "{}")
    except (TypeError, ValueError):
        payload = {}
    return payload if isinstance(payload, dict) else {}


def _payload_avito_id(row: Any) -> str:
    return str(_load_payload(row).get("avito_id") or "")


def _apply_ai_score(
    conn: sqlite3.Connection,
    payload: dict[str, Any],
    avito_id: str,
) -> bool:
    """Set or clear ``ai_score`` in a new-listing payload.

    Returns True when the payload changed.  A fallback event (released after
    the AI hold timeout without an analysis) never gets an AI score, and an
    already frozen score is never replaced.
    """
    if payload.get("ai_fallback"):
        if "ai_score" in payload:
            payload.pop("ai_score", None)
            return True
        return False
    if payload.get("ai_score") is not None:
        return False
    score = _stored_ai_score(conn, avito_id)
    if score is None:
        return False
    payload["ai_score"] = score
    return True


def _hold_deadline(created_at: str) -> str:
    try:
        base = datetime.fromisoformat(created_at)
    except ValueError:
        base = datetime.now(timezone.utc)
    return (base + timedelta(seconds=AI_HOLD_SECONDS)).isoformat(
        timespec="seconds"
    )


def _mark_filtered(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    reason: str,
    now: str,
) -> None:
    """Terminally filter one outbox row and record the reason."""
    with conn:
        conn.execute(
            "UPDATE telegram_outbox SET status = 'failed', last_error = ? "
            "WHERE id = ?",
            (f"ai_filtered:{reason}", row["id"]),
        )
        avito_db.record_suppressed_event(
            conn,
            row["event_key"],
            row["event_type"],
            _payload_avito_id(row),
            reason,
            now,
            int(row["profile_id"] or 0),
        )


def _mark_failed(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    reason: str,
    now: str,
) -> None:
    """Terminally fail one outbox row because its binding is gone."""
    with conn:
        conn.execute(
            "UPDATE telegram_outbox SET status = 'failed', last_error = ? "
            "WHERE id = ?",
            (reason, row["id"]),
        )
        avito_db.record_suppressed_event(
            conn,
            row["event_key"],
            row["event_type"],
            _payload_avito_id(row),
            reason,
            now,
            int(row["profile_id"] or 0),
        )


def _resolve_search_id_for_row(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    payload: dict[str, Any],
) -> int | None:
    """Resolve the search that produced an outbox row.

    New rows carry ``search_id`` in the payload.  Older rows are resolved via
    ``listing_searches``; when a listing belongs to several searches, the
    stored search name and the profile binding disambiguate.
    """
    stored = payload.get("search_id")
    if stored is not None:
        try:
            return int(stored)
        except (TypeError, ValueError):
            pass
    avito_id = str(payload.get("avito_id") or "")
    if not avito_id:
        return None
    rows = conn.execute(
        "SELECT sq.id, sq.name FROM listing_searches ls "
        "JOIN search_queries sq ON sq.id = ls.search_id "
        "WHERE ls.avito_id = ? ORDER BY sq.id",
        (avito_id,),
    ).fetchall()
    if not rows:
        return None
    if len(rows) == 1:
        return int(rows[0]["id"])
    search_name = payload.get("search_name")
    if search_name:
        for item in rows:
            if item["name"] == search_name:
                return int(item["id"])
    profile_id = row["profile_id"]
    if profile_id is not None:
        for item in rows:
            binding = conn.execute(
                "SELECT 1 FROM search_telegram_profiles "
                "WHERE search_id = ? AND profile_id = ?",
                (int(item["id"]), int(profile_id)),
            ).fetchone()
            if binding is not None:
                return int(item["id"])
    return int(rows[0]["id"])


def _current_binding_for_profile(
    conn: sqlite3.Connection,
    search_id: int | None,
    profile_id: int | None,
    explicit_hint: bool | None = None,
) -> dict[str, Any] | None:
    """Return the current binding of one profile, or None when it is gone.

    Explicit bindings win.  The legacy fallback is used only when the search
    has no explicit bindings and the row was not created from one.
    """
    if search_id is None or profile_id is None:
        return None
    bindings = avito_db.get_search_telegram_bindings(conn, int(search_id))
    if bindings:
        for binding in bindings:
            if int(binding["id"]) == int(profile_id):
                return binding if binding["enabled"] else None
        return None
    if explicit_hint:
        return None
    row = conn.execute(
        "SELECT telegram_enabled FROM search_queries WHERE id = ?",
        (int(search_id),),
    ).fetchone()
    if row is None or int(row["telegram_enabled"] or 0) != 1:
        return None
    profiles = [
        profile
        for profile in avito_db.list_telegram_profiles(conn)
        if profile["enabled"]
    ]
    if not profiles or int(profiles[0]["id"]) != int(profile_id):
        return None
    binding = dict(profiles[0])
    binding.update(avito_db.BINDING_FILTER_DEFAULTS)
    return binding


def release_held_events(
    conn: sqlite3.Connection, now: str | None = None
) -> dict[str, int]:
    """Release or suppress events held until the AI analysis appears.

    * analysis exists and passes the filter -> ``pending`` (send now);
    * analysis exists and fails the filter -> ``failed`` + suppressed event;
    * no analysis and the hold deadline passed -> ``pending`` (fallback send).
    """
    now = now or utcnow()
    rows = conn.execute(
        "SELECT * FROM telegram_outbox WHERE status = 'held' ORDER BY id"
    ).fetchall()
    released = 0
    suppressed = 0
    for row in rows:
        avito_id = _payload_avito_id(row)
        payload = _load_payload(row)
        profile_id = row["profile_id"]
        if profile_id is None:
            # Legacy row without a profile: keep the old payload-based path.
            binding = dict(avito_db.BINDING_FILTER_DEFAULTS)
            binding.update(payload.get("binding") or {})
            search_id = None
        else:
            search_id = _resolve_search_id_for_row(conn, row, payload)
            binding = _current_binding_for_profile(
                conn,
                search_id,
                profile_id,
                payload.get("binding_explicit"),
            )
            if binding is None:
                _mark_failed(conn, row, "binding_removed", now)
                suppressed += 1
                continue
        if not int(binding.get("notify_new_listings", 1)):
            _mark_failed(conn, row, "notify_disabled", now)
            suppressed += 1
            continue

        # ``notify_ai_passed`` is meaningless without an active, non-empty
        # search AI filter.  Keep the event held until the deadline so the
        # user can still enable the criteria, then filter it.
        if int(binding.get("notify_ai_passed", 0)) and search_id is not None:
            config = _search_ai_filter_config(conn, search_id)
            if not config["applicable"]:
                if row["next_attempt_at"] and row["next_attempt_at"] <= now:
                    _mark_filtered(conn, row, "ai_passed_unavailable", now)
                    suppressed += 1
                continue

        analysis = _ai_state(conn, avito_id)
        requires_ai = (
            bool(int(binding.get("notify_ai_analyzed", 0)))
            or bool(int(binding.get("notify_ai_passed", 0)))
            or binding.get("min_ai_score") is not None
        )
        if analysis is not None:
            if search_id is not None:
                global_filter = evaluate_search_ai_filter(
                    conn, search_id, avito_id
                )
            else:
                decision = evaluate_ai_filter(conn, avito_id)
                global_filter = {
                    "applicable": True,
                    "allowed": decision["allowed"],
                    "reason": decision["reason"],
                }
            if global_filter["applicable"] and not global_filter["allowed"]:
                _mark_filtered(conn, row, global_filter["reason"], now)
                suppressed += 1
                continue
            min_score = binding.get("min_ai_score")
            if min_score is not None:
                score = _stored_ai_score(conn, avito_id)
                if score is None or int(score) < int(min_score):
                    _mark_filtered(conn, row, "ai_score", now)
                    suppressed += 1
                    continue
            # Freeze the score of the analysis that released the event.
            payload.pop("ai_fallback", None)
            payload.pop("ai_required", None)
            payload.pop("binding", None)
            payload.pop("hold_reason", None)
            score = _stored_ai_score(conn, avito_id)
            if score is not None:
                payload["ai_score"] = score
            else:
                payload.pop("ai_score", None)
            payload["text"] = format_message(row["event_type"], payload)
            with conn:
                conn.execute(
                    "UPDATE telegram_outbox SET status = 'pending', "
                    "next_attempt_at = ?, last_error = NULL, "
                    "payload_json = ? WHERE id = ?",
                    (
                        now,
                        json.dumps(payload, ensure_ascii=False),
                        row["id"],
                    ),
                )
            released += 1
        elif requires_ai:
            if row["next_attempt_at"] and row["next_attempt_at"] <= now:
                # The profile still requires an AI analysis; without one the
                # event is filtered instead of being sent as a fallback.
                _mark_filtered(conn, row, "ai_unavailable", now)
                suppressed += 1
        else:
            hold_reason = payload.get("hold_reason") or (
                "ai" if payload.get("ai_required") else "global"
            )
            if hold_reason == "global" and not (
                row["next_attempt_at"] and row["next_attempt_at"] <= now
            ):
                # The search-level AI hold is still waiting for its deadline.
                continue
            # The profile no longer requires AI (or the global hold expired):
            # release the held event as a fallback.
            payload["ai_fallback"] = True
            payload.pop("ai_score", None)
            payload.pop("binding", None)
            payload.pop("ai_required", None)
            payload.pop("hold_reason", None)
            payload["text"] = format_message(row["event_type"], payload)
            with conn:
                conn.execute(
                    "UPDATE telegram_outbox SET status = 'pending', "
                    "next_attempt_at = ?, last_error = 'ai_hold_timeout', "
                    "payload_json = ? WHERE id = ?",
                    (
                        now,
                        json.dumps(payload, ensure_ascii=False),
                        row["id"],
                    ),
                )
            released += 1
    return {
        "released": released,
        "suppressed": suppressed,
        "held": len(rows) - released - suppressed,
    }


def enqueue_late_ai_scores(
    conn: sqlite3.Connection, now: str | None = None
) -> int:
    """Queue the AI score for listings whose fallback message went out early.

    A ``new_listing`` event released by the AI hold timeout is sent without a
    score.  When the analysis appears later, the score is delivered as a
    separate ``ai_score`` event so the user still receives it.  The unique
    ``ai_score:<avito_id>`` event key makes the function idempotent.

    The follow-up is an AI notification, not a new-listing notification: it is
    not gated by ``telegram_notify_new`` or ``notify_new_listings``.  If the
    original fallback was already sent, the AI result is still delivered when
    the profile's AI filters allow it.
    """
    now = now or utcnow()
    cutoff = (
        datetime.now(timezone.utc) - timedelta(days=LATE_AI_SCORE_DAYS)
    ).isoformat(timespec="seconds")
    rows = conn.execute(
        "SELECT * FROM telegram_outbox "
        "WHERE event_type = 'new_listing' AND status = 'sent' "
        "AND sent_at IS NOT NULL AND sent_at >= ?",
        (cutoff,),
    ).fetchall()
    enqueued = 0
    for row in rows:
        payload = _load_payload(row)
        if (
            not payload.get("ai_fallback")
            or payload.get("ai_score") is not None
        ):
            continue
        avito_id = str(payload.get("avito_id") or "")
        if not avito_id:
            continue
        analysis = conn.execute(
            "SELECT verdict, result_json FROM ai_analyses "
            "WHERE listing_id = ?",
            (avito_id,),
        ).fetchone()
        if analysis is None:
            continue
        score = _stored_ai_score(conn, avito_id)
        if score is None:
            continue
        profile_id = row["profile_id"]
        if profile_id is not None:
            search_id = _resolve_search_id_for_row(conn, row, payload)
            if search_id is None:
                continue
            binding = _current_binding_for_profile(
                conn,
                search_id,
                profile_id,
                payload.get("binding_explicit"),
            )
            if binding is None:
                continue
            global_filter = evaluate_search_ai_filter(
                conn, search_id, avito_id
            )
            if global_filter["applicable"] and not global_filter["allowed"]:
                continue
            if int(binding.get("notify_ai_passed", 0)):
                if not global_filter["applicable"]:
                    continue
            min_score = binding.get("min_ai_score")
            if min_score is not None and (
                score is None or int(score) < int(min_score)
            ):
                continue
        event_key = f"{AI_SCORE_EVENT}:{avito_id}"
        if profile_id is None:
            exists = conn.execute(
                "SELECT 1 FROM telegram_outbox "
                "WHERE event_key = ? AND profile_id IS NULL",
                (event_key,),
            ).fetchone()
        else:
            exists = conn.execute(
                "SELECT 1 FROM telegram_outbox "
                "WHERE event_key = ? AND profile_id = ?",
                (event_key, int(profile_id)),
            ).fetchone()
        if exists is not None:
            continue
        summary = ""
        try:
            result = json.loads(analysis["result_json"] or "{}")
        except (TypeError, ValueError):
            result = {}
        if isinstance(result, dict):
            summary = str(result.get("summary") or "").strip()[:400]
        with conn:
            created = enqueue_event(
                conn,
                AI_SCORE_EVENT,
                event_key,
                {
                    "avito_id": avito_id,
                    "title": payload.get("title"),
                    "url": payload.get("url"),
                    "ai_score": score,
                    "verdict": analysis["verdict"],
                    "summary": summary,
                },
                created_at=now,
                profile_ids=(
                    None if profile_id is None else [int(profile_id)]
                ),
            )
        if created:
            enqueued += 1
    return enqueued


def _search_bindings(
    conn: sqlite3.Connection, search_id: int | None
) -> list[dict[str, Any]]:
    """Return active bindings with their per-profile filters."""
    if search_id is None:
        return []
    bindings = avito_db.get_search_telegram_bindings(conn, search_id)
    if bindings:
        # Explicit bindings win, even when every bound profile is disabled:
        # a disabled profile must not silently fall back to another one.
        return [binding for binding in bindings if binding["enabled"]]
    row = conn.execute(
        "SELECT telegram_enabled FROM search_queries WHERE id = ?",
        (int(search_id),),
    ).fetchone()
    if row is None or int(row["telegram_enabled"] or 0) != 1:
        return []
    profiles = [
        profile
        for profile in avito_db.list_telegram_profiles(conn)
        if profile["enabled"]
    ]
    if not profiles:
        return []
    binding = dict(profiles[0])
    binding.update(avito_db.BINDING_FILTER_DEFAULTS)
    return [binding]


def _insert_outbox_row(
    conn: sqlite3.Connection,
    event_type: str,
    event_key: str,
    payload: dict[str, Any],
    profile_id: int,
    status: str = "pending",
    next_attempt_at: str | None = None,
    created_at: str | None = None,
    last_error: str | None = None,
) -> bool:
    now = created_at or utcnow()
    payload = dict(payload)
    payload.setdefault("text", format_message(event_type, payload))
    cursor = conn.execute(
        """
        INSERT OR IGNORE INTO telegram_outbox(
            event_type, event_key, payload_json, status, attempts,
            created_at, next_attempt_at, profile_id, last_error
        ) VALUES(?, ?, ?, ?, 0, ?, ?, ?, ?)
        """,
        (
            event_type,
            event_key,
            json.dumps(payload, ensure_ascii=False),
            status,
            now,
            next_attempt_at or now,
            int(profile_id),
            last_error,
        ),
    )
    return cursor.rowcount > 0


def _ai_state(
    conn: sqlite3.Connection, avito_id: str
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT score, verdict FROM ai_analyses WHERE listing_id = ?",
        (avito_id,),
    ).fetchone()
    if row is None:
        return None
    return {"score": row["score"], "verdict": row["verdict"]}


def _binding_decision(
    binding: dict[str, Any],
    analysis: dict[str, Any] | None,
    global_filter: dict[str, Any],
    global_hold: bool,
) -> str:
    """Decide what to do with a new listing for one binding.

    Returns ``skip``, ``send``, ``hold_global`` (fallback send after the AI
    hold timeout), ``hold_ai`` (filter if the analysis never appears or the
    criteria stay unavailable), ``filtered_global`` or ``filtered_score``.
    """
    if not int(binding.get("notify_new_listings", 1)):
        return "skip"
    min_score = binding.get("min_ai_score")
    requires_ai = (
        bool(int(binding.get("notify_ai_analyzed", 0)))
        or bool(int(binding.get("notify_ai_passed", 0)))
        or min_score is not None
    )
    if not requires_ai:
        return "hold_global" if (global_hold and analysis is None) else "send"
    if analysis is None:
        return "hold_ai"
    if global_filter["applicable"] and not global_filter["allowed"]:
        return "filtered_global"
    if int(binding.get("notify_ai_passed", 0)):
        if not global_filter["applicable"]:
            # Wait for the user to enable the search AI criteria; the event is
            # filtered only when the hold deadline expires.
            return "hold_ai"
    if min_score is not None:
        score = analysis.get("score")
        if score is None or int(score) < int(min_score):
            return "filtered_score"
    return "send"


def _enrich_pending_search_names(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    search_names: list[str],
    avito_id: str,
) -> None:
    """Merge new search names into a pending outbox row."""
    payload = _load_payload(row)
    existing_names = payload.get("search_names")
    if not isinstance(existing_names, list):
        existing_names = (
            [payload["search_name"]] if payload.get("search_name") else []
        )
    merged = list(dict.fromkeys(existing_names + list(search_names)))
    if merged == existing_names:
        return
    payload["search_names"] = merged
    if not payload.get("ai_fallback"):
        score = _stored_ai_score(conn, avito_id)
        if score is not None:
            payload["ai_score"] = score
    payload["text"] = format_message("new_listing", payload)
    conn.execute(
        "UPDATE telegram_outbox SET payload_json = ? WHERE id = ?",
        (json.dumps(payload, ensure_ascii=False), row["id"]),
    )


def enqueue_import_events(
    conn: sqlite3.Connection,
    announcement: dict[str, Any],
    existing: Any,
    old_price: Any,
    new_price: Any,
    old_reserved: Any,
    new_reserved: Any,
    new_shipping: Any,
    search_id: int | None,
    observed_at: str,
    is_new_link: bool = False,
) -> None:
    """Create notification events inside the import transaction."""
    settings = avito_db.get_telegram_settings(conn)
    if not settings["enabled"]:
        return
    bindings = _search_bindings(conn, search_id)
    all_bindings = (
        avito_db.get_search_telegram_bindings(conn, search_id)
        if search_id is not None
        else []
    )
    explicit_bindings = bool(all_bindings)
    avito_id = str(announcement.get("id") or "")
    if not avito_id:
        return
    search_name = _search_name(conn, search_id)
    base = {
        "avito_id": avito_id,
        "title": announcement.get("title"),
        "price": announcement.get("price"),
        "price_text": announcement.get("price_text"),
        "location": avito_db.normalize_location(
            announcement.get("location")
        ),
        "url": announcement.get("link") or announcement.get("url"),
        "search_name": search_name,
    }

    if settings["notify_new"] and (existing is None or is_new_link):
        event_key = f"new_listing:{avito_id}"
        decision = evaluate_new_listing_filters(
            conn, avito_id, settings, new_reserved, new_shipping
        )
        if not decision["allowed"]:
            targets = bindings or all_bindings
            if targets:
                for binding in targets:
                    avito_db.record_suppressed_event(
                        conn,
                        event_key,
                        "new_listing",
                        avito_id,
                        decision["reason"],
                        observed_at,
                        int(binding["id"]),
                    )
            else:
                avito_db.record_suppressed_event(
                    conn,
                    event_key,
                    "new_listing",
                    avito_id,
                    decision["reason"],
                    observed_at,
                    0,
                )
        else:
            payload = dict(base)
            payload["search_id"] = search_id
            payload["search_names"] = decision["search_names"]
            score = _stored_ai_score(conn, avito_id)
            if score is not None:
                payload["ai_score"] = score
            analysis = _ai_state(conn, avito_id)
            global_filter = (
                evaluate_search_ai_filter(conn, search_id, avito_id)
                if analysis is not None
                else {
                    "applicable": False,
                    "allowed": False,
                    "reason": "no_analysis",
                }
            )
            global_hold = _should_hold_for_search(
                conn, search_id, avito_id
            )
            for binding in bindings:
                profile_id = int(binding["id"])
                # A terminal suppression is per profile.  A genuinely new
                # search link may re-evaluate the filters.
                if existing is None and avito_db.is_event_suppressed(
                    conn, event_key, profile_id
                ):
                    continue
                if (
                    existing is None
                    and not explicit_bindings
                    and avito_db.is_event_suppressed(conn, event_key, 0)
                ):
                    continue
                row = conn.execute(
                    "SELECT * FROM telegram_outbox "
                    "WHERE event_key = ? AND profile_id = ?",
                    (event_key, profile_id),
                ).fetchone()
                if row is not None:
                    if row["status"] == "pending":
                        _enrich_pending_search_names(
                            conn, row, decision["search_names"], avito_id
                        )
                    continue
                outcome = _binding_decision(
                    binding, analysis, global_filter, global_hold
                )
                if outcome == "skip":
                    continue
                # This profile is allowed now: clear only its own marker.
                conn.execute(
                    "DELETE FROM telegram_suppressed_events "
                    "WHERE event_key = ? AND profile_id = ?",
                    (event_key, profile_id),
                )
                if not explicit_bindings:
                    conn.execute(
                        "DELETE FROM telegram_suppressed_events "
                        "WHERE event_key = ? AND profile_id = 0",
                        (event_key,),
                    )
                if outcome == "hold_global":
                    hold_payload = dict(payload)
                    hold_payload["binding_explicit"] = explicit_bindings
                    hold_payload["hold_reason"] = "global"
                    _insert_outbox_row(
                        conn,
                        "new_listing",
                        event_key,
                        hold_payload,
                        profile_id,
                        status="held",
                        next_attempt_at=_hold_deadline(observed_at),
                        created_at=observed_at,
                    )
                elif outcome == "hold_ai":
                    hold_payload = dict(payload)
                    hold_payload["ai_required"] = True
                    hold_payload["binding_explicit"] = explicit_bindings
                    hold_payload["hold_reason"] = "ai"
                    _insert_outbox_row(
                        conn,
                        "new_listing",
                        event_key,
                        hold_payload,
                        profile_id,
                        status="held",
                        next_attempt_at=_hold_deadline(observed_at),
                        created_at=observed_at,
                    )
                elif outcome == "filtered_global":
                    reason = global_filter["reason"] or "ai_filter"
                    _insert_outbox_row(
                        conn,
                        "new_listing",
                        event_key,
                        payload,
                        profile_id,
                        status="failed",
                        created_at=observed_at,
                        last_error=f"ai_filtered:{reason}",
                    )
                    avito_db.record_suppressed_event(
                        conn,
                        event_key,
                        "new_listing",
                        avito_id,
                        reason,
                        observed_at,
                        profile_id,
                    )
                elif outcome == "filtered_score":
                    _insert_outbox_row(
                        conn,
                        "new_listing",
                        event_key,
                        payload,
                        profile_id,
                        status="failed",
                        created_at=observed_at,
                        last_error="ai_filtered:ai_score",
                    )
                    avito_db.record_suppressed_event(
                        conn,
                        event_key,
                        "new_listing",
                        avito_id,
                        "ai_score",
                        observed_at,
                        profile_id,
                    )
                else:
                    _insert_outbox_row(
                        conn,
                        "new_listing",
                        event_key,
                        payload,
                        profile_id,
                        status="pending",
                        created_at=observed_at,
                    )

    if (
        existing is not None
        and settings["notify_price_drop"]
        and old_price is not None
        and new_price is not None
    ):
        try:
            old_int = int(old_price)
            new_int = int(new_price)
        except (TypeError, ValueError):
            old_int = new_int = None
        if old_int is not None and new_int is not None and new_int < old_int:
            payload = dict(base)
            payload.update(
                {
                    "old_price": old_int,
                    "new_price": new_int,
                    "change": old_int - new_int,
                }
            )
            event_key = f"price_drop:{avito_id}:{old_int}:{new_int}"
            for binding in bindings:
                if not int(binding.get("notify_price_drop", 1)):
                    continue
                _insert_outbox_row(
                    conn,
                    "price_drop",
                    event_key,
                    payload,
                    int(binding["id"]),
                    created_at=observed_at,
                )

    if (
        settings["notify_reserved"]
        and old_reserved is not True
        and new_reserved is True
    ):
        event_key = f"reservation:{avito_id}:{observed_at}"
        for binding in bindings:
            if not int(binding.get("notify_reserved", 1)):
                continue
            _insert_outbox_row(
                conn,
                "reservation",
                event_key,
                base,
                int(binding["id"]),
                created_at=observed_at,
            )


def enqueue_search_error(
    conn: sqlite3.Connection,
    search: Any,
    error: str,
    scan_id: int | None,
    observed_at: str,
) -> bool:
    settings = avito_db.get_telegram_settings(conn)
    if not settings["enabled"] or not settings["notify_errors"]:
        return False
    search_id = int(search["id"])
    bindings = _search_bindings(conn, search_id)
    if not bindings:
        return False
    payload = {
        "search_name": search["name"],
        "error": error,
        "time": app_time.format_datetime(
            observed_at, avito_db.get_display_timezone(conn)
        ),
    }
    event_key = f"search_error:{search_id}:{scan_id or observed_at}"
    inserted = False
    for binding in bindings:
        if not int(binding.get("notify_errors", 1)):
            continue
        inserted = (
            _insert_outbox_row(
                conn,
                "search_error",
                event_key,
                payload,
                int(binding["id"]),
                created_at=observed_at,
            )
            or inserted
        )
    return inserted


def enqueue_http_429(
    conn: sqlite3.Connection,
    search: Any,
    error: str,
    observed_at: str,
) -> bool:
    settings = avito_db.get_telegram_settings(conn)
    if not settings["enabled"] or not settings["notify_429"]:
        return False
    search_id = int(search["id"])
    bindings = _search_bindings(conn, search_id)
    if not bindings:
        return False
    bucket = observed_at[:13]
    payload = {
        "search_name": search["name"],
        "error": error,
        "time": app_time.format_datetime(
            observed_at, avito_db.get_display_timezone(conn)
        ),
    }
    event_key = f"http_429:{search_id}:{bucket}"
    inserted = False
    for binding in bindings:
        if not int(binding.get("notify_429", 1)):
            continue
        inserted = (
            _insert_outbox_row(
                conn,
                "http_429",
                event_key,
                payload,
                int(binding["id"]),
                created_at=observed_at,
            )
            or inserted
        )
    return inserted


def recover_stuck_sending(
    conn: sqlite3.Connection, older_than_minutes: int = 5
) -> int:
    cutoff = (
        datetime.now(timezone.utc) - timedelta(minutes=older_than_minutes)
    ).isoformat(timespec="seconds")
    with conn:
        cursor = conn.execute(
            """
            UPDATE telegram_outbox
            SET status = 'pending', next_attempt_at = ?,
                last_error = 'recovered from sending'
            WHERE status = 'sending' AND created_at < ?
            """,
            (utcnow(), cutoff),
        )
        return cursor.rowcount


def get_outbox_stats(conn: sqlite3.Connection) -> dict[str, Any]:
    counts = {
        row["status"]: int(row["count"])
        for row in conn.execute(
            "SELECT status, COUNT(*) AS count FROM telegram_outbox GROUP BY status"
        ).fetchall()
    }
    failed_count = int(
        conn.execute(
            "SELECT COUNT(*) FROM telegram_outbox "
            "WHERE status = 'failed' "
            "AND (last_error IS NULL OR NOT ("
            "last_error LIKE 'ai_filtered:%' OR "
            "last_error IN ('binding_removed', 'notify_disabled')))"
        ).fetchone()[0]
    )
    filtered_count = int(
        conn.execute(
            "SELECT COUNT(*) FROM telegram_outbox "
            "WHERE status = 'failed' "
            "AND (last_error LIKE 'ai_filtered:%' OR "
            "last_error IN ('binding_removed', 'notify_disabled'))"
        ).fetchone()[0]
    )
    last_error_row = conn.execute(
        "SELECT last_error FROM telegram_outbox "
        "WHERE last_error IS NOT NULL AND last_error != '' "
        "AND NOT (last_error LIKE 'ai_filtered:%' OR "
        "last_error IN ('binding_removed', 'notify_disabled')) "
        "ORDER BY id DESC LIMIT 1"
    ).fetchone()
    last_filtered_row = conn.execute(
        "SELECT last_error FROM telegram_outbox "
        "WHERE last_error LIKE 'ai_filtered:%' OR "
        "last_error IN ('binding_removed', 'notify_disabled') "
        "ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return {
        "pending": counts.get("pending", 0),
        "held": counts.get("held", 0),
        "sending": counts.get("sending", 0),
        "sent": counts.get("sent", 0),
        "failed": failed_count,
        "filtered": filtered_count,
        "total": sum(counts.values()),
        "suppressed": avito_db.get_suppressed_count(conn),
        "last_error": last_error_row["last_error"] if last_error_row else None,
        "last_filtered": (
            last_filtered_row["last_error"] if last_filtered_row else None
        ),
    }


def _normalize_period(
    since: str | None, until: str | None
) -> tuple[str | None, str | None]:
    if since and len(since) == 10:
        since = since + "T00:00:00"
    if until and len(until) == 10:
        until = until + "T23:59:59"
    return since, until


def _is_filtered_error(value: str | None) -> bool:
    if not value:
        return False
    return value.startswith("ai_filtered:") or value in (
        "binding_removed",
        "notify_disabled",
    )


def _is_permanent_error(
    error_type: str | None,
    http_status: int | None,
    error: str | None,
) -> bool:
    if error_type == telegram_transport.ERROR_TOKEN:
        return True
    if http_status in (400, 401, 403, 404):
        return True
    text = (error or "").lower()
    return any(
        marker in text
        for marker in (
            "chat not found",
            "bot was blocked",
            "user is deactivated",
            "not enough rights",
            "forbidden",
            "unauthorized",
            "chat_id is empty",
        )
    )


def _error_hint(
    error_type: str | None,
    http_status: int | None,
    error: str | None,
) -> str | None:
    text = (error or "").lower()
    if error_type == telegram_transport.ERROR_TOKEN or "unauthorized" in text:
        return "Проверьте Bot Token профиля: Telegram отклонил авторизацию."
    if "chat not found" in text:
        return "Проверьте Chat ID: бот не видит этот чат."
    if "bot was blocked" in text:
        return "Получатель заблокировал бота. Разблокируйте бота в Telegram."
    if "not enough rights" in text or "forbidden" in text:
        return "У бота недостаточно прав в этом чате."
    if http_status == 429 or error_type == telegram_transport.ERROR_RATE_LIMIT:
        return "Telegram ограничил отправку. Повторите позже с учётом retry_after."
    if error_type in (
        telegram_transport.ERROR_PROXY_UNAVAILABLE,
        telegram_transport.ERROR_PROXY_AUTH,
        telegram_transport.ERROR_TLS,
        telegram_transport.ERROR_NETWORK,
        telegram_transport.ERROR_TIMEOUT,
    ):
        return "Проверьте прокси и сетевое соединение."
    if error_type == telegram_transport.ERROR_CONFIG:
        return "Проверьте настройки профиля и маршрут Telegram."
    return None


def get_profile_stats(
    conn: sqlite3.Connection,
    profile_id: int,
    since: str | None = None,
    until: str | None = None,
) -> dict[str, Any] | None:
    """Return delivery counters and a human state for one profile."""
    profile = avito_db.get_telegram_profile(conn, profile_id)
    if profile is None:
        return None
    since, until = _normalize_period(since, until)
    where = ["o.profile_id = ?"]
    params: list[Any] = [int(profile_id)]
    if since:
        where.append("o.created_at >= ?")
        params.append(since)
    if until:
        where.append("o.created_at <= ?")
        params.append(until)
    rows = conn.execute(
        "SELECT o.status, o.last_error FROM telegram_outbox o "
        f"WHERE {' AND '.join(where)}",
        params,
    ).fetchall()
    counts = {
        "pending": 0,
        "held": 0,
        "sending": 0,
        "sent": 0,
        "failed": 0,
        "filtered": 0,
    }
    for row in rows:
        status = str(row["status"])
        if status == "failed":
            if _is_filtered_error(row["last_error"]):
                counts["filtered"] += 1
            else:
                counts["failed"] += 1
        elif status in counts:
            counts[status] += 1
    suppressed_where = ["profile_id = ?"]
    suppressed_params: list[Any] = [int(profile_id)]
    if since:
        suppressed_where.append("created_at >= ?")
        suppressed_params.append(since)
    if until:
        suppressed_where.append("created_at <= ?")
        suppressed_params.append(until)
    suppressed = int(
        conn.execute(
            "SELECT COUNT(*) FROM telegram_suppressed_events "
            f"WHERE {' AND '.join(suppressed_where)}",
            suppressed_params,
        ).fetchone()[0]
    )
    last_sent_row = conn.execute(
        "SELECT MAX(sent_at) AS last_sent_at FROM telegram_outbox "
        "WHERE profile_id = ? AND status = 'sent'",
        (int(profile_id),),
    ).fetchone()
    last_sent_at = last_sent_row["last_sent_at"] if last_sent_row else None
    last_error_row = conn.execute(
        "SELECT h.error, h.error_type, h.http_status, h.route, "
        "h.attempted_at, h.attempt "
        "FROM telegram_delivery_history h "
        "JOIN telegram_outbox o ON o.id = h.outbox_id "
        "WHERE o.profile_id = ? AND h.status = 'failed' "
        "ORDER BY h.id DESC LIMIT 1",
        (int(profile_id),),
    ).fetchone()
    last_error = last_error_row["error"] if last_error_row else None
    last_error_at = last_error_row["attempted_at"] if last_error_row else None
    last_error_type = last_error_row["error_type"] if last_error_row else None
    last_http_status = last_error_row["http_status"] if last_error_row else None
    last_route = last_error_row["route"] if last_error_row else None
    last_attempt = last_error_row["attempt"] if last_error_row else None
    if last_error is None:
        fallback = conn.execute(
            "SELECT last_error FROM telegram_outbox "
            "WHERE profile_id = ? AND status = 'failed' "
            "AND last_error IS NOT NULL AND last_error != '' "
            "AND NOT (last_error LIKE 'ai_filtered:%' OR "
            "last_error IN ('binding_removed', 'notify_disabled')) "
            "ORDER BY id DESC LIMIT 1",
            (int(profile_id),),
        ).fetchone()
        last_error = fallback["last_error"] if fallback else None
    try:
        token = avito_db.get_telegram_profile_token(conn, int(profile_id))
    except secret_store.SecretStoreError:
        token = None
    configured = bool(token and profile["chat_id"])
    if not profile["enabled"]:
        state = "disabled"
    elif not configured:
        state = "unconfigured"
    elif (
        counts["failed"] > 0
        and last_error_at
        and (not last_sent_at or last_error_at > last_sent_at)
    ):
        state = "error"
    elif counts["pending"] + counts["held"] + counts["sending"] > 0:
        state = "pending"
    else:
        state = "ok"
    return {
        "profile_id": int(profile_id),
        "name": profile["name"],
        "enabled": bool(profile["enabled"]),
        "configured": configured,
        "state": state,
        "counts": counts,
        "suppressed": suppressed,
        "last_sent_at": last_sent_at,
        "last_error": last_error,
        "last_error_at": last_error_at,
        "last_error_type": last_error_type,
        "last_http_status": last_http_status,
        "last_route": last_route,
        "last_attempt": last_attempt,
        "error_hint": _error_hint(
            last_error_type, last_http_status, last_error
        ),
    }


def get_profiles_overview(
    conn: sqlite3.Connection,
    since: str | None = None,
    until: str | None = None,
) -> list[dict[str, Any]]:
    result = []
    for profile in avito_db.list_telegram_profiles(conn):
        stats = get_profile_stats(conn, int(profile["id"]), since, until)
        if stats is not None:
            result.append(stats)
    return result


def _outbox_item(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    profile_chat_id = item.pop("profile_chat_id", None)
    try:
        payload = json.loads(item.get("payload_json") or "{}")
    except (TypeError, ValueError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    item["payload"] = payload
    item["search_id"] = payload.get("search_id")
    item["search_name"] = payload.get("search_name")
    last_attempt = None
    if item.get("last_attempt_at"):
        last_attempt = {
            "status": item.get("last_attempt_status"),
            "http_status": item.get("last_http_status"),
            "error_type": item.get("last_error_type"),
            "route": item.get("last_route"),
            "elapsed_ms": item.get("last_elapsed_ms"),
            "attempted_at": item.get("last_attempt_at"),
            "attempt": item.get("last_attempt"),
        }
    item["last_attempt"] = last_attempt
    filtered = _is_filtered_error(item.get("last_error"))
    permanent = _is_permanent_error(
        item.get("last_error_type"),
        item.get("last_http_status"),
        item.get("last_error"),
    )
    item["filtered"] = filtered
    item["permanent_error"] = permanent
    item["error_hint"] = _error_hint(
        item.get("last_error_type"),
        item.get("last_http_status"),
        item.get("last_error"),
    )
    status = item.get("status")
    if status == "sent":
        block = "already_sent"
    elif status in ("pending", "held", "sending"):
        block = "already_queued"
    elif filtered:
        block = "filtered"
    elif permanent:
        block = "permanent"
    elif not item.get("profile_enabled"):
        block = "profile_disabled"
    elif not profile_chat_id:
        block = "profile_unconfigured"
    else:
        block = None
    item["retryable"] = status == "failed" and block is None
    item["retry_block_reason"] = block
    return item


def list_outbox(
    conn: sqlite3.Connection,
    status: str | None = None,
    page: int = 1,
    page_size: int = 25,
    profile_id: int | None = None,
    search_id: int | None = None,
    event_type: str | None = None,
    since: str | None = None,
    until: str | None = None,
) -> dict[str, Any]:
    page = max(1, int(page))
    page_size = max(1, min(int(page_size), 100))
    since, until = _normalize_period(since, until)
    where = ["1 = 1"]
    params: list[Any] = []
    filtered_sql = (
        "(o.last_error LIKE 'ai_filtered:%' OR "
        "o.last_error IN ('binding_removed', 'notify_disabled'))"
    )
    if status == "failed":
        where.append(f"o.status = 'failed' AND NOT {filtered_sql}")
    elif status == "filtered":
        where.append(f"o.status = 'failed' AND {filtered_sql}")
    elif status:
        where.append("o.status = ?")
        params.append(status)
    if profile_id is not None:
        where.append("o.profile_id = ?")
        params.append(int(profile_id))
    if event_type:
        where.append("o.event_type = ?")
        params.append(event_type)
    if since:
        where.append("o.created_at >= ?")
        params.append(since)
    if until:
        where.append("o.created_at <= ?")
        params.append(until)
    where_sql = " AND ".join(where)
    select_sql = f"""
        SELECT o.*, p.name AS profile_name,
               p.enabled AS profile_enabled,
               p.chat_id AS profile_chat_id,
               h.status AS last_attempt_status,
               h.http_status AS last_http_status,
               h.error_type AS last_error_type,
               h.route AS last_route,
               h.elapsed_ms AS last_elapsed_ms,
               h.attempted_at AS last_attempt_at,
               h.attempt AS last_attempt
        FROM telegram_outbox o
        LEFT JOIN telegram_profiles p ON p.id = o.profile_id
        LEFT JOIN telegram_delivery_history h ON h.id = (
            SELECT h2.id FROM telegram_delivery_history h2
            WHERE h2.outbox_id = o.id ORDER BY h2.id DESC LIMIT 1
        )
        WHERE {where_sql}
        ORDER BY o.id DESC
    """
    if search_id is not None:
        all_rows = conn.execute(select_sql, params).fetchall()
        items = []
        for row in all_rows:
            item = _outbox_item(row)
            if str(item.get("search_id")) == str(search_id):
                items.append(item)
        total = len(items)
        start = (page - 1) * page_size
        items = items[start : start + page_size]
    else:
        total = int(
            conn.execute(
                f"SELECT COUNT(*) FROM telegram_outbox o WHERE {where_sql}",
                params,
            ).fetchone()[0]
        )
        rows = conn.execute(
            select_sql + " LIMIT ? OFFSET ?",
            params + [page_size, (page - 1) * page_size],
        ).fetchall()
        items = [_outbox_item(row) for row in rows]
    pages = (total + page_size - 1) // page_size if total else 0
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": pages,
    }


def list_outbox_attempts(
    conn: sqlite3.Connection, outbox_id: int
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM telegram_delivery_history "
        "WHERE outbox_id = ? ORDER BY id",
        (int(outbox_id),),
    ).fetchall()
    return [dict(row) for row in rows]


def retry_outbox_detailed(
    conn: sqlite3.Connection, outbox_id: int
) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT o.*, p.name AS profile_name, p.enabled AS profile_enabled,
               p.chat_id AS profile_chat_id,
               h.http_status AS last_http_status,
               h.error_type AS last_error_type,
               h.response_json AS last_response_json
        FROM telegram_outbox o
        LEFT JOIN telegram_profiles p ON p.id = o.profile_id
        LEFT JOIN telegram_delivery_history h ON h.id = (
            SELECT h2.id FROM telegram_delivery_history h2
            WHERE h2.outbox_id = o.id ORDER BY h2.id DESC LIMIT 1
        )
        WHERE o.id = ?
        """,
        (int(outbox_id),),
    ).fetchone()
    if row is None:
        return {
            "ok": False,
            "reason": "not_found",
            "message": "Уведомление не найдено.",
        }
    status = str(row["status"])
    if status == "sent":
        return {
            "ok": False,
            "reason": "already_sent",
            "message": "Уведомление уже доставлено.",
        }
    if status in ("pending", "held", "sending"):
        return {
            "ok": False,
            "reason": "already_queued",
            "message": "Уведомление уже находится в очереди.",
        }
    if status != "failed":
        return {
            "ok": False,
            "reason": "not_failed",
            "message": "Повтор доступен только для неудачных уведомлений.",
        }
    if _is_filtered_error(row["last_error"]):
        return {
            "ok": False,
            "reason": "filtered",
            "message": "Уведомление подавлено фильтром, а не ошибкой доставки.",
        }
    if row["profile_id"] is None:
        return {
            "ok": False,
            "reason": "no_profile",
            "message": "У уведомления нет Telegram-профиля.",
        }
    if not row["profile_enabled"]:
        return {
            "ok": False,
            "reason": "profile_disabled",
            "message": "Профиль отключён. Включите его перед повтором.",
        }
    if not row["profile_chat_id"]:
        return {
            "ok": False,
            "reason": "profile_unconfigured",
            "message": "У профиля не настроен Chat ID.",
        }
    try:
        token = avito_db.get_telegram_profile_token(
            conn, int(row["profile_id"])
        )
    except secret_store.SecretStoreError:
        token = None
    if not token:
        return {
            "ok": False,
            "reason": "profile_unconfigured",
            "message": "У профиля не настроен Bot Token.",
        }
    if _is_permanent_error(
        row["last_error_type"],
        row["last_http_status"],
        row["last_error"],
    ):
        return {
            "ok": False,
            "reason": "permanent",
            "message": _error_hint(
                row["last_error_type"],
                row["last_http_status"],
                row["last_error"],
            )
            or "Эта ошибка не исправится повторной попыткой.",
        }
    delay = 0
    if row["last_http_status"] == 429 and row["last_response_json"]:
        try:
            data = json.loads(row["last_response_json"])
            delay = int(
                (data.get("parameters") or {}).get("retry_after") or 0
            )
        except (TypeError, ValueError):
            delay = 0
    next_attempt = (
        datetime.now(timezone.utc) + timedelta(seconds=max(0, delay))
    ).isoformat(timespec="seconds")
    with conn:
        cursor = conn.execute(
            """
            UPDATE telegram_outbox
            SET status = 'pending', attempts = 0,
                next_attempt_at = ?, last_error = NULL
            WHERE id = ? AND status = 'failed'
            """,
            (next_attempt, int(outbox_id)),
        )
    if cursor.rowcount == 0:
        return {
            "ok": False,
            "reason": "already_queued",
            "message": "Уведомление уже изменено другой операцией.",
        }
    return {
        "ok": True,
        "reason": "queued",
        "message": "Уведомление возвращено в очередь.",
        "outbox_id": int(outbox_id),
        "profile_id": int(row["profile_id"]),
        "next_attempt_at": next_attempt,
    }


def retry_outbox(conn: sqlite3.Connection, outbox_id: int) -> bool:
    return bool(retry_outbox_detailed(conn, outbox_id)["ok"])


@dataclass
class SendResult:
    ok: bool
    http_status: int | None
    message_id: str | None
    error: str | None
    retry_after: int | None
    permanent: bool
    response_json: str | None
    # Transport details (stage TG-1): which route was used and how long it took.
    route: str | None = None
    error_type: str | None = None
    elapsed_ms: int | None = None


def build_transport(
    conn: sqlite3.Connection,
    token: str | None = None,
    timeout: float = telegram_transport.DEFAULT_TIMEOUT,
    client_factory: Any | None = None,
    logger: Any | None = None,
) -> telegram_transport.TelegramTransport:
    """Build the single Telegram transport from the stored settings.

    Telegram reuses the existing proxy list: the routes are derived from
    ``proxy_list_text``/``proxy_mode``/``proxy_position`` and the Telegram
    transport settings.  No separate proxy storage is involved.
    """
    settings = avito_db.get_telegram_settings(conn)
    proxy_settings = avito_db.get_proxy_settings(conn)
    entries = proxy_manager.parse_proxy_list(proxy_settings["list_text"])
    check_results = avito_db.get_proxy_check_results(conn)
    routes = telegram_transport.build_routes(
        settings, proxy_settings, entries, check_results
    )
    return telegram_transport.TelegramTransport(
        routes,
        timeout=timeout,
        client_factory=client_factory,
        logger=logger,
        token=token,
    )


def _response_json(response: Any) -> tuple[dict[str, Any], str]:
    try:
        data = response.json()
    except Exception:
        data = {}
    try:
        raw = json.dumps(data, ensure_ascii=False)[:2000]
    except Exception:
        raw = None
    return data, raw


def send_message(
    token: str,
    chat_id: str,
    text: str,
    http_client: Any | None = None,
    transport: telegram_transport.TelegramTransport | None = None,
) -> SendResult:
    url = f"{TELEGRAM_API}/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }
    route: str | None = None
    elapsed_ms: int | None = None
    try:
        if transport is not None:
            outcome = transport.request("POST", url, json=payload)
            route = outcome.route.label if outcome.route else None
            elapsed_ms = outcome.elapsed_ms
            if outcome.response is None:
                return SendResult(
                    False,
                    None,
                    None,
                    f"{outcome.error_type}: {outcome.error}",
                    None,
                    False,
                    None,
                    route=route,
                    error_type=outcome.error_type,
                    elapsed_ms=elapsed_ms,
                )
            response = outcome.response
        elif http_client is not None:
            response = http_client.post(url, json=payload, timeout=10)
        else:
            with httpx.Client(timeout=10) as client:
                response = client.post(url, json=payload, timeout=10)
    except httpx.TimeoutException:
        return SendResult(
            False, None, None, "timeout", None, False, None,
            error_type=telegram_transport.ERROR_TIMEOUT,
        )
    except httpx.HTTPError as exc:
        return SendResult(
            False,
            None,
            None,
            f"network: {telegram_transport.sanitize_telegram_text(exc, token)}",
            None,
            False,
            None,
            error_type=telegram_transport.ERROR_NETWORK,
        )
    except Exception as exc:
        return SendResult(
            False,
            None,
            None,
            f"request: {telegram_transport.sanitize_telegram_text(exc, token)}",
            None,
            False,
            None,
            error_type=telegram_transport.ERROR_NETWORK,
        )

    data, raw = _response_json(response)
    status = int(response.status_code)
    if status == 200 and data.get("ok"):
        result = data.get("result") or {}
        return SendResult(
            True,
            status,
            str(result.get("message_id")) if result.get("message_id") else None,
            None,
            None,
            False,
            raw,
            route=route,
            elapsed_ms=elapsed_ms,
        )
    description = data.get("description") or getattr(response, "text", "")[:500]
    if status == 429:
        retry_after = (data.get("parameters") or {}).get("retry_after") or 30
        return SendResult(
            False,
            status,
            None,
            description,
            int(retry_after),
            False,
            raw,
            route=route,
            error_type=telegram_transport.ERROR_RATE_LIMIT,
            elapsed_ms=elapsed_ms,
        )
    permanent = status in (400, 401, 403, 404)
    error_type = (
        telegram_transport.ERROR_TOKEN
        if status in (401, 403, 404)
        else telegram_transport.ERROR_API
    )
    return SendResult(
        False,
        status,
        None,
        description,
        None,
        permanent,
        raw,
        route=route,
        error_type=error_type,
        elapsed_ms=elapsed_ms,
    )


def _insert_delivery_history(
    conn: sqlite3.Connection,
    outbox_id: int,
    status: str,
    result: SendResult,
    profile_id: int | None = None,
    attempt: int | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO telegram_delivery_history(
            outbox_id, profile_id, attempted_at, status, http_status, error,
            response_json, error_type, route, elapsed_ms, attempt
        ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            outbox_id,
            profile_id,
            utcnow(),
            status,
            result.http_status,
            result.error,
            result.response_json,
            result.error_type,
            result.route,
            result.elapsed_ms,
            attempt,
        ),
    )


def process_outbox(
    conn: sqlite3.Connection,
    limit: int = 10,
    http_client: Any | None = None,
    now: str | None = None,
    transport: telegram_transport.TelegramTransport | None = None,
) -> dict[str, Any]:
    settings = avito_db.get_telegram_settings(conn)
    stats: dict[str, Any] = {
        "processed": 0,
        "sent": 0,
        "failed": 0,
        "pending": 0,
        "error": None,
    }
    if not settings["enabled"]:
        stats["pending"] = get_outbox_stats(conn)["pending"]
        return stats
    # Profiles are the recipients; the global settings remain the master
    # switch and the filter source.  One transport per profile is reused for
    # the whole batch (the proxy list is shared by all profiles).
    transports: dict[int, Any] = {}

    def transport_for(profile_id: int, token: str) -> Any:
        if http_client is not None:
            return None
        if transport is not None:
            return transport
        current = transports.get(profile_id)
        if current is None:
            current = build_transport(conn, token=token)
            transports[profile_id] = current
        return current

    recover_stuck_sending(conn)
    now = now or utcnow()
    release_held_events(conn, now)
    enqueue_late_ai_scores(conn, now)
    rows = conn.execute(
        """
        SELECT o.*, p.chat_id AS profile_chat_id, p.enabled AS profile_enabled
        FROM telegram_outbox o
        JOIN telegram_profiles p ON p.id = o.profile_id
        WHERE o.status = 'pending'
          AND p.enabled = 1
          AND (o.next_attempt_at IS NULL OR o.next_attempt_at <= ?)
        ORDER BY o.id
        LIMIT ?
        """,
        (now, max(1, min(int(limit), 50))),
    ).fetchall()

    try:
        for row in rows:
            profile_id = int(row["profile_id"])
            try:
                token = avito_db.get_telegram_profile_token(conn, profile_id)
            except secret_store.SecretStoreError:
                token = None
            chat_id = row["profile_chat_id"] or ""
            attempts = int(row["attempts"]) + 1
            if not token or not chat_id:
                result = SendResult(
                    False,
                    None,
                    None,
                    "profile token or chat_id is not configured",
                    None,
                    True,
                    None,
                    error_type=telegram_transport.ERROR_CONFIG,
                )
                with conn:
                    conn.execute(
                        "UPDATE telegram_outbox SET status = 'failed', "
                        "attempts = ?, last_error = ? WHERE id = ?",
                        (attempts, result.error, row["id"]),
                    )
                    _insert_delivery_history(
                        conn, row["id"], "failed", result, profile_id, attempts
                    )
                stats["failed"] += 1
                continue
            stats["processed"] += 1
            with conn:
                conn.execute(
                    "UPDATE telegram_outbox SET status = 'sending', attempts = ?, "
                    "last_error = NULL WHERE id = ?",
                    (attempts, row["id"]),
                )
            try:
                payload = json.loads(row["payload_json"])
            except (TypeError, ValueError):
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            if row["event_type"] == "new_listing" and _apply_ai_score(
                conn, payload, str(payload.get("avito_id") or "")
            ):
                # The analysis appeared while the event was pending.  Persist
                # the frozen score so retries and repeated processing stay
                # identical.
                payload["text"] = format_message(row["event_type"], payload)
                with conn:
                    conn.execute(
                        "UPDATE telegram_outbox SET payload_json = ? WHERE id = ?",
                        (json.dumps(payload, ensure_ascii=False), row["id"]),
                    )
            text = payload.get("text") or format_message(
                row["event_type"], payload
            )
            result = send_message(
                token,
                chat_id,
                text,
                http_client=http_client,
                transport=transport_for(profile_id, token),
            )

            if result.ok:
                with conn:
                    conn.execute(
                        """
                        UPDATE telegram_outbox
                        SET status = 'sent', sent_at = ?, telegram_message_id = ?,
                            last_error = NULL
                        WHERE id = ?
                        """,
                        (utcnow(), result.message_id, row["id"]),
                    )
                    _insert_delivery_history(
                        conn, row["id"], "sent", result, profile_id, attempts
                    )
                stats["sent"] += 1
                continue

            if result.permanent or attempts >= MAX_ATTEMPTS:
                with conn:
                    conn.execute(
                        "UPDATE telegram_outbox SET status = 'failed', "
                        "last_error = ? WHERE id = ?",
                        (result.error, row["id"]),
                    )
                    _insert_delivery_history(
                        conn, row["id"], "failed", result, profile_id, attempts
                    )
                stats["failed"] += 1
                continue

            delay = result.retry_after or min(300, 10 * (2 ** (attempts - 1)))
            next_attempt = (
                datetime.now(timezone.utc) + timedelta(seconds=delay)
            ).isoformat(timespec="seconds")
            with conn:
                conn.execute(
                    "UPDATE telegram_outbox SET status = 'pending', "
                    "next_attempt_at = ?, last_error = ? WHERE id = ?",
                    (next_attempt, result.error, row["id"]),
                )
                _insert_delivery_history(
                    conn, row["id"], "retry", result, profile_id, attempts
                )
    finally:
        for item in transports.values():
            item.close()

    stats["pending"] = get_outbox_stats(conn)["pending"]
    return stats


def check_connection(
    token: str,
    http_client: Any | None = None,
    transport: telegram_transport.TelegramTransport | None = None,
) -> dict[str, Any]:
    """Check the bot token through the same transport as real sending."""
    url = f"{TELEGRAM_API}/bot{token}/getMe"
    route: str | None = None
    elapsed_ms: int | None = None
    attempts = 0
    switched = False
    try:
        if transport is not None:
            outcome = transport.request("GET", url)
            route = outcome.route.label if outcome.route else None
            elapsed_ms = outcome.elapsed_ms
            attempts = outcome.attempts
            switched = outcome.switched
            if outcome.response is None:
                return {
                    "ok": False,
                    "error_type": outcome.error_type,
                    "error": outcome.error,
                    "bot_id": None,
                    "bot_name": None,
                    "username": None,
                    "route": route,
                    "elapsed_ms": elapsed_ms,
                    "attempts": attempts,
                    "switched": switched,
                }
            response = outcome.response
        elif http_client is not None:
            response = http_client.get(url, timeout=10)
        else:
            with httpx.Client(timeout=10) as client:
                response = client.get(url, timeout=10)
    except httpx.TimeoutException:
        return {
            "ok": False,
            "error_type": telegram_transport.ERROR_TIMEOUT,
            "error": "timeout",
            "bot_id": None,
            "bot_name": None,
            "username": None,
            "route": route,
            "elapsed_ms": elapsed_ms,
            "attempts": attempts,
            "switched": switched,
        }
    except httpx.HTTPError as exc:
        return {
            "ok": False,
            "error_type": telegram_transport.ERROR_NETWORK,
            "error": telegram_transport.sanitize_telegram_text(exc, token),
            "bot_id": None,
            "bot_name": None,
            "username": None,
            "route": route,
            "elapsed_ms": elapsed_ms,
            "attempts": attempts,
            "switched": switched,
        }
    data, _ = _response_json(response)
    if response.status_code == 200 and data.get("ok"):
        result = data.get("result") or {}
        return {
            "ok": True,
            "error_type": None,
            "error": None,
            "bot_id": result.get("id"),
            "bot_name": result.get("first_name"),
            "username": result.get("username"),
            "route": route,
            "elapsed_ms": elapsed_ms,
            "attempts": attempts,
            "switched": switched,
        }
    if response.status_code == 429:
        error_type = telegram_transport.ERROR_RATE_LIMIT
    elif response.status_code in (401, 403, 404):
        error_type = telegram_transport.ERROR_TOKEN
    else:
        error_type = telegram_transport.ERROR_API
    return {
        "ok": False,
        "error_type": error_type,
        "error": data.get("description") or f"HTTP {response.status_code}",
        "bot_id": None,
        "bot_name": None,
        "username": None,
        "route": route,
        "elapsed_ms": elapsed_ms,
        "attempts": attempts,
        "switched": switched,
    }


def send_test_message(
    token: str,
    chat_id: str,
    http_client: Any | None = None,
    transport: telegram_transport.TelegramTransport | None = None,
) -> dict[str, Any]:
    result = send_message(
        token,
        chat_id,
        "Avito Hunter: тестовое сообщение",
        http_client=http_client,
        transport=transport,
    )
    return {
        "ok": result.ok,
        "message_id": result.message_id,
        "error": result.error,
        "error_type": result.error_type,
        "route": result.route,
        "elapsed_ms": result.elapsed_ms,
    }

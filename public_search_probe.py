#!/usr/bin/env python3
"""Probe public Avito search results with a visible Chromium.

The module collects one page of one search, sorted by publication date (the
actual Avito parameter is ``s=104``).  Pagination is intentionally capped at
one page because Avito rate-limits further requests; no CAPTCHA/429 bypass is
attempted.  It does not use stealth plugins, fingerprint spoofing, proxies,
CAPTCHA solving, or authorization bypass.  If a page is blocked, it saves the
evidence and stops.

Besides the listing fields, it derives two DOM flags: whether the card has a
"Забронировано" badge and whether it has the Avito delivery icon.  It also
extracts the displayed publication date and converts relative dates to an
approximate ISO timestamp while preserving the original text.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import time as _time
import traceback
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

import avito_db
import app_time
import browser_diagnostics
import browser_extension_manager
import browser_extensions
import log_context
import proxy_manager
from block_detection import classify_block


PROJECT_ROOT = Path(__file__).resolve().parent

CARD_SELECTOR = '[data-marker="item"]'
TITLE_SELECTOR = '[data-marker="item-title"]'
PRICE_SELECTOR = '[data-marker="item-price"]'
PRICE_META_SELECTOR = '[data-marker="item-price"] meta[itemprop="price"]'
LOCATION_SELECTOR = '[data-marker="item-location"]'
DESCRIPTION_SELECTOR = '[class*="bottomBlock"] p'
DATE_SELECTOR = '[data-marker="item-date"]'
RESERVED_BADGE_SELECTOR = '[class*="galleryBadge"]'
DELIVERY_ICON_SELECTOR = '[data-marker="item-image"] svg[data-icon-name="delivery"]'
PAGINATION_NEXT_SELECTOR = '[data-marker="pagination-button/nextPage"]'
PAGE_TITLE_COUNT_SELECTOR = '[data-marker="page-title/count"]'

SORT_PARAM = "s"
SORT_DATE_VALUE = "104"
MAX_PAGES = 1
DEFAULT_PAGE_DELAY_MS = 5000

PROXY_ERROR_MARKERS = (
    "err_proxy_connection_failed",
    "err_tunnel_connection_failed",
    "err_proxy_auth_unsupported",
    "err_socks_connection_failed",
    "err_socks_connection_host_unreachable",
    "err_connection_reset",
    "err_connection_closed",
    "err_connection_refused",
    "err_name_not_resolved",
    "err_timed_out",
    "proxy",
)


def is_proxy_error(text: str | None) -> bool:
    lowered = (text or "").lower()
    return any(marker in lowered for marker in PROXY_ERROR_MARKERS)

BLOCK_PHRASES = (
    "подтвердите, что вы не робот",
    "доступ ограничен",
    "доступ заблокирован",
    "запросы, поступающие с вашего ip",
    "проверка браузера",
    "captcha",
    "firewall",
)
AUTH_PHRASES = (
    "войдите в аккаунт",
    "авторизуйтесь",
    "требуется авторизация",
    "войдите, чтобы продолжить",
)
# Used only to classify a block for the manual-interaction status.  They do
# not change the collection algorithm and are not a bypass mechanism.
# The classifier lives in ``block_detection`` so the scheduler can use it
# without importing Playwright.

EXTRACT_JS = r"""
() => {
  const clean = (value) => (value || '').replace(/\s+/g, ' ').trim();
  const absolute = (href) => {
    if (!href) return null;
    try { return new URL(href, window.location.origin).href; }
    catch { return href; }
  };

  const cards = Array.from(document.querySelectorAll('[data-marker="item"]'));
  return cards.map((card) => {
    const titleEl = card.querySelector('[data-marker="item-title"]');
    const title = clean(titleEl?.textContent);
    const href = titleEl?.getAttribute('href') || null;
    const link = absolute(href);

    let id = card.getAttribute('data-item-id');
    if (!id) {
      const idMatch = (card.id || '').match(/^i(\d+)$/);
      if (idMatch) id = idMatch[1];
    }
    if (!id && link) {
      const idMatch = link.match(/[_/](\d{6,})(?:[?#]|$)/);
      if (idMatch) id = idMatch[1];
    }

    const priceEl = card.querySelector('[data-marker="item-price"]');
    const priceMeta = priceEl?.querySelector('meta[itemprop="price"]');
    const currencyMeta = priceEl?.querySelector('meta[itemprop="priceCurrency"]');
    const priceTextEl = card.querySelector('[data-marker="item-price-value"]');
    const priceText = clean(priceTextEl?.textContent);
    const priceRaw = priceMeta?.getAttribute('content') || null;
    let price = null;
    if (priceRaw && /^\d+$/.test(priceRaw)) price = Number(priceRaw);
    if (price === null && priceText) {
      const digits = priceText.replace(/\D/g, '');
      if (digits) price = Number(digits);
    }

    const locationEl = card.querySelector('[data-marker="item-location"]');
    let location = null;
    // Prefer the image alt: Avito writes it in the nominative case
    // ("<title>, Москва"), while the visible location and the link title use
    // the prepositional one ("Москве", "<title> в Москве").  The visible
    // location element is only a fallback because its case is not reliable.
    if (title) {
      const img = card.querySelector('img[alt]');
      const alt = clean(img?.getAttribute('alt'));
      const prefix = title + ', ';
      if (alt.startsWith(prefix)) {
        location = alt.slice(prefix.length).trim();
      }
    }
    if (!location) {
      location = clean(locationEl?.textContent);
    }
    if (!location && titleEl && title) {
      const titleAttr = clean(titleEl.getAttribute('title'));
      const prefix = title + ' в ';
      if (titleAttr.startsWith(prefix)) {
        location = titleAttr.slice(prefix.length).trim();
      }
    }

    const bottom = card.querySelector('[class*="bottomBlock"]');
    const descEl = bottom?.querySelector('p') || null;
    const description = clean(descEl?.textContent) || null;

    const dateEl = card.querySelector('[data-marker="item-date"]');
    const publishedAtText = clean(dateEl?.textContent) || null;

    const galleryBadges = Array.from(card.querySelectorAll('[class*="galleryBadge"]'));
    const cardText = clean(card.innerText);
    const badgeText = clean(card.querySelector('[class*="badgeBarStep"]')?.innerText || '');
    const galleryText = galleryBadges.map((badge) => clean(badge.textContent)).join(' ');
    const shippingSourceText = clean([badgeText, galleryText].filter(Boolean).join(' '));

    const reservedBadge = galleryBadges.find((badge) => {
      const text = clean(badge.textContent);
      return text === 'Забронировано' || text === 'Зарезервировано';
    });
    const reservedText = reservedBadge ? clean(reservedBadge.textContent) : null;
    const explicitNotReserved = /не\s+забронирован/i.test(cardText);
    const reserved = reservedBadge ? true : (explicitNotReserved ? false : null);

    const deliveryAvito = Boolean(
      card.querySelector('[data-marker="item-image"] svg[data-icon-name="delivery"]')
    );
    const positiveShipping = /(доставка\s+от|только\s+доставка|только\s+авито\s+доставка|авито\s+доставка|возможна\s+доставка|доставка\s+по|доставка\s+рф|доставка\s+есть)/i;
    const negativeShipping = /(доставки\s+нет|без\s+доставки|не\s+отправляю|только\s+самовывоз)/i;
    const shippingPhrase = /(доставка\s+от\s+\d+\s+дн[а-я]*|только\s+доставка|только\s+авито\s+доставка|авито\s+доставка[^,.;]{0,80}|возможна\s+доставка[^,.;]{0,80}|доставка\s+по\s+[^,.;]{0,80}|доставка\s+есть[^,.;]{0,80})/i;
    let shippingAvailable = null;
    let shippingText = null;
    const negativeShippingMatch = cardText.match(negativeShipping);
    if (negativeShippingMatch) {
      shippingAvailable = false;
      shippingText = clean(negativeShippingMatch[0]);
    } else if (
      deliveryAvito ||
      positiveShipping.test(shippingSourceText) ||
      positiveShipping.test(cardText)
    ) {
      shippingAvailable = true;
      if (
        positiveShipping.test(shippingSourceText) ||
        positiveShipping.test(cardText)
      ) {
        const source = positiveShipping.test(shippingSourceText)
          ? shippingSourceText
          : cardText;
        const phraseMatch = source.match(shippingPhrase);
        shippingText = phraseMatch
          ? clean(phraseMatch[0]).slice(0, 300)
          : null;
      }
    }

    const positiveReady = /(готов\s+к\s+отправке|готов\s+отправить|отправлю\s+сразу|отправка\s+в\s+день|отправлю\s+в\s+день|сразу\s+отправлю)/i;
    const negativeReady = /(не\s+готов\s+к\s+отправке|отправка\s+позже|отправлю\s+позже)/i;
    let readyToShip = null;
    let readyToShipText = null;
    const negativeReadyMatch = cardText.match(negativeReady);
    if (negativeReadyMatch) {
      readyToShip = false;
      readyToShipText = clean(negativeReadyMatch[0]);
    } else {
      const readyMatch = cardText.match(positiveReady);
      if (readyMatch) {
        readyToShip = true;
        readyToShipText = clean(readyMatch[0]);
      }
    }

    return {
      id: id || null,
      title: title || null,
      price,
      price_text: priceText || null,
      currency: currencyMeta?.getAttribute('content') || null,
      location: location || null,
      link,
      description,
      published_at_text: publishedAtText,
      reserved,
      reserved_text: reservedText,
      shipping_available: shippingAvailable,
      ready_to_ship: readyToShip,
      shipping_text: shippingText,
      ready_to_ship_text: readyToShipText,
      delivery_avito: deliveryAvito,
    };
  });
}
"""

RU_MONTHS = {
    "января": 1,
    "февраля": 2,
    "марта": 3,
    "апреля": 4,
    "мая": 5,
    "июня": 6,
    "июля": 7,
    "августа": 8,
    "сентября": 9,
    "октября": 10,
    "ноября": 11,
    "декабря": 12,
    "янв": 1,
    "фев": 2,
    "мар": 3,
    "апр": 4,
    "июн": 6,
    "июл": 7,
    "авг": 8,
    "сен": 9,
    "окт": 10,
    "ноя": 11,
    "дек": 12,
}


def configure_stdout() -> None:
    """Make Cyrillic and the ruble sign printable on Windows consoles."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def _is_writable_dir(path: str | Path) -> bool:
    try:
        probe = Path(path) / f".avito-write-test-{os.getpid()}"
        probe.write_text("x", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def ensure_writable_temp_dir() -> Path | None:
    """Playwright needs a writable temp dir; fall back to ``.tmp``.

    Some Windows configurations deny writes to the user's ``%TEMP%`` for the
    Python process.  Playwright then fails with ``EPERM ... mkdtemp`` before
    Chromium starts.  A project-local ``.tmp`` directory is gitignored and
    writable, so use it for the browser artifacts.
    """
    system_temp = (
        os.environ.get("TEMP")
        or os.environ.get("TMP")
        or tempfile.gettempdir()
    )
    if _is_writable_dir(system_temp):
        return None
    fallback = PROJECT_ROOT / ".tmp"
    fallback.mkdir(parents=True, exist_ok=True)
    os.environ["TEMP"] = str(fallback)
    os.environ["TMP"] = str(fallback)
    os.environ["TMPDIR"] = str(fallback)
    return fallback


def find_browser() -> str | None:
    """Return an explicitly configured browser path.

    On Windows the historical autodiscovery is kept.  On POSIX the bundled
    Playwright Chromium is the supported default: a system Chromium is used
    only when the operator names it explicitly with ``--browser-path`` or
    ``AVITO_BROWSER_PATH``.
    """
    configured = os.environ.get("AVITO_BROWSER_PATH")
    if configured:
        return configured

    if os.name != "nt":
        return None

    candidates = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Chromium" / "Application" / "chrome.exe",
        Path(os.environ.get("PROGRAMFILES", "")) / "Chromium" / "Application" / "chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Chromium" / "Application" / "chrome.exe",
        Path(os.environ.get("PROGRAMFILES", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)

    for name in ("chromium", "chromium-browser", "chrome", "google-chrome"):
        found = shutil.which(name)
        if found:
            return found
    return None


def with_date_sort(url: str) -> str:
    """Set the actual Avito date-sort parameter, preserving other params."""
    parts = urlsplit(url)
    query = parse_qsl(parts.query, keep_blank_values=True)
    updated: list[tuple[str, str]] = []
    found = False
    for key, value in query:
        if key == SORT_PARAM:
            updated.append((key, SORT_DATE_VALUE))
            found = True
        else:
            updated.append((key, value))
    if not found:
        updated.append((SORT_PARAM, SORT_DATE_VALUE))
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(updated, doseq=True), parts.fragment)
    )


def _date_iso(value: date, tzinfo: Any) -> str:
    return datetime.combine(value, time.min, tzinfo=tzinfo).isoformat(timespec="seconds")


def parse_published_at(
    text: str | None, reference: datetime
) -> tuple[str | None, str | None]:
    """Convert Avito's relative/absolute date text to an approximate ISO value.

    Relative hour/minute values are approximate.  Day/week/month/year values
    are normalized to 00:00 local time and marked with their precision.  The
    original text is always preserved separately in ``published_at_text``.
    """
    if not text:
        return None, None

    normalized = re.sub(r"\s+", " ", text.strip().lower().replace("ё", "е"))
    normalized = normalized.rstrip(".")

    if normalized in ("только что", "сейчас"):
        return reference.isoformat(timespec="seconds"), "minute"

    match = re.match(r"(\d+)\s*(минут[аы]?|минуту|мин)\s+назад$", normalized)
    if match:
        value = app_time.shift_instant(
            reference, minutes=-int(match.group(1)), tz=reference.tzinfo
        )
        return value.isoformat(timespec="seconds"), "minute"

    match = re.match(r"(\d+)\s*(час[а]?|часов|ч)\s+назад$", normalized)
    if match:
        value = app_time.shift_instant(
            reference, hours=-int(match.group(1)), tz=reference.tzinfo
        )
        return value.isoformat(timespec="seconds"), "hour"

    match = re.match(r"(\d+)\s*(день|дня|дней|д)\s+назад$", normalized)
    if match:
        value = reference.date() - timedelta(days=int(match.group(1)))
        return _date_iso(value, reference.tzinfo), "day"

    match = re.match(r"(\d+)\s*(недел[юи]?|недель|нед)\s+назад$", normalized)
    if match:
        value = reference.date() - timedelta(days=7 * int(match.group(1)))
        return _date_iso(value, reference.tzinfo), "week"

    match = re.match(r"(\d+)\s*(месяц[а]?|месяцев|мес)\s+назад$", normalized)
    if match:
        value = reference.date() - timedelta(days=30 * int(match.group(1)))
        return _date_iso(value, reference.tzinfo), "month"

    match = re.match(r"(\d+)\s*(год|года|лет|г)\s+назад$", normalized)
    if match:
        value = reference.date() - timedelta(days=365 * int(match.group(1)))
        return _date_iso(value, reference.tzinfo), "year"

    if normalized == "сегодня":
        return _date_iso(reference.date(), reference.tzinfo), "day"
    if normalized == "вчера":
        return _date_iso(reference.date() - timedelta(days=1), reference.tzinfo), "day"
    if normalized == "позавчера":
        return _date_iso(reference.date() - timedelta(days=2), reference.tzinfo), "day"

    match = re.match(
        r"(\d{4})-(\d{2})-(\d{2})[t ](\d{2}):(\d{2})(?::(\d{2}))?"
        r"(?:\.\d+)?(z|[+-]\d{2}:?\d{2})?$",
        normalized,
    )
    if match:
        year, month, day, hour, minute = (
            int(match.group(index)) for index in range(1, 6)
        )
        second = int(match.group(6) or 0)
        offset = match.group(7)
        try:
            value = datetime(year, month, day, hour, minute, second)
        except ValueError:
            return None, None
        if offset:
            if offset == "z":
                value = value.replace(tzinfo=timezone.utc)
            else:
                sign = 1 if offset[0] == "+" else -1
                digits = offset[1:].replace(":", "")
                delta = timedelta(
                    hours=int(digits[:2]), minutes=int(digits[2:])
                )
                value = value.replace(tzinfo=timezone(sign * delta))
            value = value.astimezone(reference.tzinfo)
        else:
            value = value.replace(tzinfo=reference.tzinfo)
        return value.isoformat(timespec="seconds"), "minute"

    match = re.match(r"(\d{4})-(\d{2})-(\d{2})$", normalized)
    if match:
        year, month, day = (int(part) for part in match.groups())
        try:
            value = date(year, month, day)
        except ValueError:
            return None, None
        return _date_iso(value, reference.tzinfo), "day"

    match = re.match(r"(\d{1,2})\s+([а-я]+)(?:\s+(\d{4}))?(?:\s+г)?$", normalized)
    if match:
        day = int(match.group(1))
        month = RU_MONTHS.get(match.group(2))
        if month:
            year = int(match.group(3)) if match.group(3) else reference.year
            try:
                value = date(year, month, day)
            except ValueError:
                return None, None
            if not match.group(3) and value > reference.date():
                try:
                    value = date(year - 1, month, day)
                except ValueError:
                    return None, None
            return _date_iso(value, reference.tzinfo), "day"

    match = re.match(r"(\d{1,2})[./](\d{1,2})[./](\d{2,4})$", normalized)
    if match:
        day, month, year = (int(part) for part in match.groups())
        if year < 100:
            year += 2000
        try:
            value = date(year, month, day)
        except ValueError:
            return None, None
        return _date_iso(value, reference.tzinfo), "day"

    match = re.match(r"(\d{1,2})[./](\d{1,2})$", normalized)
    if match:
        day, month = (int(part) for part in match.groups())
        year = reference.year
        try:
            value = date(year, month, day)
        except ValueError:
            return None, None
        if value > reference.date():
            try:
                value = date(year - 1, month, day)
            except ValueError:
                return None, None
        return _date_iso(value, reference.tzinfo), "day"

    return None, None


def parse_title_count(title: str | None) -> int | None:
    """Extract the listing count from the document title, not from a badge."""
    if not title:
        return None
    match = re.search(r"(\d[\d\s\u00a0]*)\s+объявлен", title, re.IGNORECASE)
    if not match:
        return None
    digits = re.sub(r"\D", "", match.group(1))
    return int(digits) if digits else None


def extract_json_ld_dates(page: Any) -> dict[str, str]:
    """Return item_id -> validFrom from JSON-LD offers, if present."""
    return page.evaluate(
        """() => {
          const out = {};
          for (const script of document.querySelectorAll('script[type="application/ld+json"]')) {
            try {
              const data = JSON.parse(script.textContent || '{}');
              const graph = Array.isArray(data['@graph']) ? data['@graph'] : [data];
              for (const node of graph) {
                const offers = node?.offers;
                const list = Array.isArray(offers?.offers)
                  ? offers.offers
                  : (Array.isArray(offers) ? offers : []);
                for (const offer of list) {
                  const url = offer?.url || '';
                  const match = url.match(/[_/](\\d{6,})(?:[?#]|$)/);
                  if (match && offer.validFrom) out[match[1]] = String(offer.validFrom);
                }
              }
            } catch (error) {
              // Ignore malformed JSON-LD; the visible date remains the primary source.
            }
          }
          return out;
        }"""
    )


def verify_date_order(announcements: list[dict[str, Any]]) -> dict[str, Any]:
    """Check order only on primary (visible) dates and report partial coverage."""
    dated = [item for item in announcements if item.get("published_at")]
    total = len(announcements)
    dated_count = len(dated)
    without_primary = total - dated_count
    pairs = 0
    violations: list[dict[str, Any]] = []

    for index in range(1, len(dated)):
        previous = dated[index - 1]
        current = dated[index]
        try:
            previous_at = datetime.fromisoformat(previous["published_at"])
            current_at = datetime.fromisoformat(current["published_at"])
        except (TypeError, ValueError):
            continue
        pairs += 1
        if previous_at < current_at:
            violations.append(
                {
                    "previous_id": previous.get("id"),
                    "previous_at": previous.get("published_at"),
                    "current_id": current.get("id"),
                    "current_at": current.get("published_at"),
                }
            )

    if dated_count < 2:
        status = "insufficient_data"
    elif violations:
        status = "violations_found"
    elif total and dated_count / total >= 0.5:
        status = "verified"
    else:
        status = "partially_verified"

    date_order_ok = (
        True
        if status == "verified"
        else (False if status == "violations_found" else None)
    )
    low_confidence = sum(
        1
        for item in announcements
        if any(
            candidate.get("confidence") == "low"
            for candidate in item.get("date_candidates", [])
        )
    )
    coverage = round(dated_count / total, 4) if total else 0.0

    if status == "partially_verified":
        note = (
            f"Only {dated_count}/{total} cards have a visible date; "
            "the order check is partial."
        )
    elif status == "insufficient_data":
        note = "Fewer than two visible dates; order cannot be checked."
    elif status == "violations_found":
        note = f"Found {len(violations)} date-order violation(s)."
    else:
        note = f"Date order verified on {dated_count}/{total} cards."

    return {
        "status": status,
        "date_order_ok": date_order_ok,
        "dated_cards": dated_count,
        "without_primary_date": without_primary,
        "comparable_pairs": pairs,
        "violations": violations,
        "coverage": coverage,
        "low_confidence_candidates": low_confidence,
        "note": note,
    }


def extract_geo(page: Any, url: str, api_responses: list[dict[str, Any]]) -> dict[str, Any]:
    """Describe the actually selected Avito region, not the cities in cards."""
    parts = urlsplit(url)
    path_parts = [part for part in parts.path.split("/") if part]
    url_region_slug = path_parts[0] if path_parts else None

    selector_text = None
    try:
        locator = page.locator('[data-marker="search-form/change-location"]')
        if locator.count():
            selector_text = locator.first.inner_text().strip()
    except PlaywrightError:
        selector_text = None

    selected_region = None
    if selector_text:
        selected_region = selector_text.split(",")[0].strip()

    scope = "regional"
    if url_region_slug == "all":
        scope = "federal"
    elif selector_text and any(
        phrase in selector_text.lower()
        for phrase in ("все регионы", "во всех регионах")
    ):
        scope = "federal"

    location_id = None
    location_id_source = None
    for response in api_responses:
        match = re.search(r"[?&]locationId=(\d+)", response.get("url", ""))
        if match:
            location_id = match.group(1)
            location_id_source = "api_response"
            break

    if location_id is None:
        try:
            title_locator = page.locator('[data-marker="item-title"]')
            for index in range(min(title_locator.count(), 20)):
                href = title_locator.nth(index).get_attribute("href") or ""
                match = re.search(r"[?&]slocation=(\d+)", href)
                if match:
                    location_id = match.group(1)
                    location_id_source = "item_link"
                    break
        except PlaywrightError:
            pass

    return {
        "url_region_slug": url_region_slug,
        "selected_region_text": selector_text,
        "selected_region": selected_region,
        "scope": scope,
        "federal_coverage_confirmed": scope == "federal",
        "location_id": location_id,
        "location_id_source": location_id_source,
        "note": (
            "URL path and the location selector define the selected region. "
            "Cards from other cities can appear because they deliver to this "
            "region; that alone does not confirm federal coverage."
        ),
    }


def save_artifacts(
    page: Any, results_dir: Path, page_number: int | None = None
) -> tuple[Path, Path]:
    results_dir.mkdir(parents=True, exist_ok=True)
    if page_number is None:
        html_path = results_dir / "page.html"
        png_path = results_dir / "page.png"
    else:
        html_path = results_dir / f"page_{page_number}.html"
        png_path = results_dir / f"page_{page_number}.png"

    html_path.write_text(page.content(), encoding="utf-8")
    try:
        page.screenshot(path=str(png_path), full_page=True)
    except PlaywrightError:
        page.screenshot(path=str(png_path), full_page=False)

    if page_number == 1:
        shutil.copyfile(html_path, results_dir / "page.html")
        shutil.copyfile(png_path, results_dir / "page.png")
    return html_path, png_path


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def response_record(response: Any) -> dict[str, Any]:
    request = response.request
    redirected = request.redirected_from
    return {
        "status": response.status,
        "url": response.url,
        "resource_type": request.resource_type,
        "redirected_from": redirected.url if redirected else None,
        "received_at": datetime.now(timezone.utc).isoformat(),
    }


def detect_block(page: Any, http_status: int | None) -> str | None:
    """Return a reason when the page is clearly not a public listing.

    HTTP 439 is intentionally not treated as a block here: Avito returns it as
    an intermediate document response and the final document status is checked
    separately (``http_439_interpretation``).  The old detail-page mode that
    classified 439 differently was removed together with the detail fetches.
    """
    if http_status in (401, 403, 429):
        return f"HTTP {http_status} — доступ ограничен"

    url = page.url.lower()
    if any(token in url for token in ("captcha", "blocked", "firewall", "/login")):
        return f"URL указывает на защитную страницу или авторизацию: {page.url}"

    try:
        text = (page.locator("body").inner_text(timeout=5000) or "").lower()
    except PlaywrightError:
        text = ""

    for phrase in BLOCK_PHRASES:
        if phrase in text:
            return f"На странице найдена фраза: «{phrase}»"

    try:
        captcha_nodes = page.evaluate(
            """() => {
              const nodes = Array.from(document.querySelectorAll(
                "iframe[src*='captcha'], [id*='captcha'], [class*='captcha'], [data-marker*='captcha']"
              ));
              return nodes.filter((el) => {
                const rect = el.getBoundingClientRect();
                return el.offsetParent !== null && rect.height > 0;
              }).length;
            }"""
        )
    except PlaywrightError:
        captcha_nodes = 0
    if captcha_nodes:
        return f"На странице найдено видимых элементов CAPTCHA: {captcha_nodes}"

    try:
        cards = page.locator(CARD_SELECTOR).count()
    except PlaywrightError:
        cards = 0
    if cards == 0:
        for phrase in AUTH_PHRASES:
            if phrase in text:
                return f"Похоже, требуется авторизация: «{phrase}»"
    return None


def visible_mode_supported() -> bool:
    """Return True when a visible browser window can be opened.

    On Linux a graphical session is required.  Windows and macOS are assumed
    to have a display; if Playwright still fails, the launch error is reported
    explicitly instead of silently falling back to headless.
    """
    if not sys.platform.startswith("linux"):
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def wait_for_manual_action(action_file: Path, timeout_seconds: int) -> str:
    """Wait for ``continue`` or ``cancel`` from the Web UI.

    The Web UI writes the action to ``<db>.manual``.  The file is removed
    after it is read.  Returns ``continue``, ``cancel`` or ``timeout``.
    """
    deadline = _time.monotonic() + max(1, int(timeout_seconds))
    while _time.monotonic() < deadline:
        try:
            if action_file.exists():
                action = action_file.read_text(encoding="utf-8").strip().lower()
                action_file.unlink(missing_ok=True)
                if action in ("continue", "cancel"):
                    return action
        except OSError:
            pass
        _time.sleep(0.5)
    return "timeout"


def handle_manual_pause(
    page_result: dict[str, Any],
    context: Any,
    db_conn: Any,
    scan_id: int | None,
    action_file: Path,
    state_path: Path,
    timeout_seconds: int,
) -> str:
    """Pause a visible collection for manual interaction.

    The browser window stays open, the storage state is saved and the Web UI
    shows the waiting status.  Returns ``continue``, ``cancel`` or ``timeout``.
    """
    reason = page_result.get("block_kind") or "interactive_check"
    try:
        context.storage_state(path=str(state_path))
    except PlaywrightError:
        pass
    # A stale action from a previous scan must not be applied to this one.
    try:
        action_file.unlink(missing_ok=True)
    except OSError:
        pass
    if db_conn is not None:
        try:
            avito_db.set_browser_manual_state(
                db_conn, "waiting", reason, scan_id
            )
        except Exception:
            pass
    print(
        "ОЖИДАНИЕ РУЧНОГО ВМЕШАТЕЛЬСТВА: "
        f"причина={reason}. Решите проверку в окне браузера и нажмите "
        "«Продолжить» или «Отменить сбор» в Web UI.",
        flush=True,
    )
    action = wait_for_manual_action(action_file, timeout_seconds)
    if db_conn is not None:
        try:
            avito_db.clear_browser_manual_state(db_conn)
        except Exception:
            pass
    print(f"Ручное вмешательство: {action}", flush=True)
    return action


def selector_counts(page: Any) -> dict[str, int]:
    selectors = [
        CARD_SELECTOR,
        TITLE_SELECTOR,
        PRICE_SELECTOR,
        PRICE_META_SELECTOR,
        LOCATION_SELECTOR,
        DESCRIPTION_SELECTOR,
        DATE_SELECTOR,
        RESERVED_BADGE_SELECTOR,
        DELIVERY_ICON_SELECTOR,
        '[data-marker="item"][data-item-id]',
    ]
    return page.evaluate(
        """(selectors) => Object.fromEntries(
            selectors.map((selector) => [selector, document.querySelectorAll(selector).length])
        )""",
        selectors,
    )


def dom_inventory(page: Any) -> dict[str, Any]:
    """Collect facts about the rendered DOM without assuming card selectors."""
    return page.evaluate(
        """
        () => {
          const markerCounts = {};
          for (const el of document.querySelectorAll('[data-marker]')) {
            const key = el.getAttribute('data-marker') || '(empty)';
            markerCounts[key] = (markerCounts[key] || 0) + 1;
          }

          const classCounts = {};
          for (const el of document.querySelectorAll('[class]')) {
            for (const cls of el.classList) {
              if (/item|card|offer|listing|snippet|product/i.test(cls)) {
                classCounts[cls] = (classCounts[cls] || 0) + 1;
              }
            }
          }

          return {
            title: document.title,
            url: location.href,
            readyState: document.readyState,
            bodyTextLength: (document.body?.innerText || '').length,
            markerCounts,
            classCounts,
          };
        }
        """
    )


def is_present(value: Any) -> bool:
    return value is not None and value != ""


def format_tri_state(value: Any) -> str:
    if value is None:
        return "unknown"
    return "true" if bool(value) else "false"


def normalize_tri_state(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in ("true", "1", "yes", "да"):
            return True
        if normalized in ("false", "0", "no", "нет"):
            return False
    return None


def prefer_recent_json_ld_date(
    published_at: str | None,
    precision: str | None,
    candidate_at: str | None,
    candidate_precision: str | None,
) -> tuple[str | None, str | None, str | None]:
    """Prefer a more recent JSON-LD date over an older relative item-date.

    Avito's search card can show the original publication date ("7 дней
    назад") while the listing was bumped today; JSON-LD ``validFrom`` then
    points to the bump date.  Only replace a day/week/month/year item-date
    when the JSON-LD date is at least two days newer.
    """
    if not published_at or not candidate_at:
        return published_at, precision, None
    if precision not in ("day", "week", "month", "year"):
        return published_at, precision, None
    try:
        primary = datetime.fromisoformat(published_at)
        candidate = datetime.fromisoformat(candidate_at)
    except ValueError:
        return published_at, precision, None
    if (candidate.date() - primary.date()).days < 2:
        return published_at, precision, None
    return candidate_at, candidate_precision or "day", "json_ld.validFrom"


def normalize_announcements(
    raw: list[dict[str, Any]],
    reference: datetime,
    json_ld_dates: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Fill ID/price/date fallbacks and keep the JSON schema stable."""
    json_ld_dates = json_ld_dates or {}
    normalized: list[dict[str, Any]] = []
    for item in raw:
        item_id = item.get("id")
        link = item.get("link")
        if not item_id and link:
            match = re.search(r"[_/](\d{6,})(?:[?#]|$)", link)
            if match:
                item_id = match.group(1)

        published_text = item.get("published_at_text")
        published_at, precision = parse_published_at(published_text, reference)
        candidates: list[dict[str, Any]] = []
        if published_at:
            candidates.append(
                {
                    "published_at": published_at,
                    "text": published_text,
                    "precision": precision,
                    "source": "item-date",
                    "confidence": "high",
                }
            )

        candidate_text = json_ld_dates.get(item_id) if item_id else None
        candidate_at = None
        candidate_precision = None
        if candidate_text:
            candidate_at, candidate_precision = parse_published_at(
                candidate_text, reference
            )
            if candidate_at:
                candidates.append(
                    {
                        "published_at": candidate_at,
                        "text": candidate_text,
                        "precision": candidate_precision,
                        "source": "json_ld.validFrom",
                        "confidence": "low",
                    }
                )

        published_source = "item-date" if published_at else None
        published_confidence = "high" if published_at else None
        primary_at, primary_precision, primary_source = (
            prefer_recent_json_ld_date(
                published_at, precision, candidate_at, candidate_precision
            )
        )
        if primary_source:
            published_at = primary_at
            precision = primary_precision
            published_text = None
            published_source = primary_source
            published_confidence = "low"

        record = {
            "id": item_id,
            "title": item.get("title"),
            "price": item.get("price"),
            "price_text": item.get("price_text"),
            "currency": item.get("currency"),
            "location": avito_db.normalize_location(item.get("location")),
            "link": link,
            "description": item.get("description"),
            "published_at": published_at,
            "published_at_text": published_text,
            "published_at_precision": precision,
            "published_at_source": published_source,
            "published_at_confidence": published_confidence,
            "date_candidates": candidates,
            "reserved": normalize_tri_state(item.get("reserved")),
            "reserved_text": item.get("reserved_text"),
            "shipping_available": normalize_tri_state(
                item.get("shipping_available")
            ),
            "ready_to_ship": normalize_tri_state(item.get("ready_to_ship")),
            "shipping_text": item.get("shipping_text"),
            "ready_to_ship_text": item.get("ready_to_ship_text"),
            "delivery_avito": bool(item.get("delivery_avito")),
        }

        if record["price"] is None and record["price_text"]:
            digits = re.sub(r"\D", "", record["price_text"])
            if digits:
                record["price"] = int(digits)

        normalized.append(record)
    return normalized


def first_last_date_text(
    announcements: list[dict[str, Any]],
) -> tuple[str | None, str | None]:
    texts = [
        item["published_at_text"]
        for item in announcements
        if item.get("published_at_text")
    ]
    if not texts:
        return None, None
    return texts[0], texts[-1]


def count_fields(announcements: list[dict[str, Any]]) -> dict[str, int]:
    field_names = ("id", "title", "price", "location", "link", "description")
    return {
        field: sum(1 for item in announcements if is_present(item.get(field)))
        for field in field_names
    }


def count_flags(announcements: list[dict[str, Any]]) -> dict[str, int]:
    return {
        "reserved": sum(1 for item in announcements if item["reserved"] is True),
        "shipping_available": sum(
            1 for item in announcements if item["shipping_available"] is True
        ),
        "ready_to_ship": sum(
            1 for item in announcements if item["ready_to_ship"] is True
        ),
        "unknown_reservation": sum(
            1 for item in announcements if item["reserved"] is None
        ),
        "unknown_shipping": sum(
            1 for item in announcements if item["shipping_available"] is None
        ),
        "unknown_ready_to_ship": sum(
            1 for item in announcements if item["ready_to_ship"] is None
        ),
        "delivery_avito": sum(1 for item in announcements if item["delivery_avito"]),
    }


def count_complete(announcements: list[dict[str, Any]]) -> int:
    fields = ("id", "title", "price", "location", "link", "description")
    return sum(
        1
        for item in announcements
        if all(is_present(item.get(field)) for field in fields)
    )


def count_extracted(announcements: list[dict[str, Any]]) -> int:
    fields = ("id", "title", "price", "link")
    return sum(
        1
        for item in announcements
        if all(is_present(item.get(field)) for field in fields)
    )


def skipped_details(announcements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    details: list[dict[str, Any]] = []
    for index, item in enumerate(announcements, 1):
        missing = [
            field
            for field in ("id", "title", "link")
            if not is_present(item.get(field))
        ]
        if missing:
            details.append(
                {
                    "index": index,
                    "id": item.get("id"),
                    "title": item.get("title"),
                    "missing": missing,
                }
            )
    return details


def resolve_timezone(
    timezone_name: str | None, db_path: str | Path | None = None
) -> ZoneInfo:
    """Resolve the application timezone for a collector process.

    An explicit ``--timezone`` wins.  Otherwise the saved ``display_timezone``
    is read from the database, so a manually started collector behaves like the
    scheduler.  A missing or unreadable database falls back to the default.
    """
    if timezone_name:
        return app_time.load_timezone(timezone_name)
    if db_path is not None:
        try:
            conn = avito_db.connect(db_path)
            try:
                return avito_db.get_display_timezone(conn)
            finally:
                conn.close()
        except Exception:
            pass
    return app_time.load_timezone(None)


def _log_page_diagnosis(
    logger: logging.Logger,
    url: str,
    status: int | None,
    block_reason: str | None,
    cards: int,
) -> None:
    """Log a specific HTTP/block/no-cards diagnosis for one page."""
    if status in (403, 429):
        logger.warning(
            "stage=http status=%s url=%s block=%s",
            status,
            url,
            block_reason or "-",
        )
    elif status and status >= 400:
        logger.warning("stage=http status=%s url=%s", status, url)
    if block_reason:
        logger.warning("stage=blocked url=%s reason=%s", url, block_reason)
    if cards == 0:
        logger.warning(
            "stage=no_cards url=%s status=%s block=%s",
            url,
            status,
            block_reason or "-",
        )


def collect_page(
    page: Any,
    page_number: int,
    url: str,
    results_dir: Path,
    timeout_ms: int,
    wait_ms: int,
    debug_dom: bool = False,
    reference: datetime | None = None,
    logger: logging.Logger | None = None,
    session: Any | None = None,
) -> dict[str, Any]:
    """Collect one page and return its records plus diagnostics."""
    reference = reference or app_time.now(app_time.load_timezone(None))
    logger = logger or logging.getLogger("avito_collector")
    stage_started = _time.monotonic()
    logger.info("stage=collect_page page=%s url=%s", page_number, url)
    document_responses: list[dict[str, Any]] = []
    api_responses: list[dict[str, Any]] = []
    errors: list[str] = []
    # Non-fatal diagnostics (for example an auxiliary XHR 429) are kept apart
    # from fatal errors so a successful collection is not reported as failed.
    warnings: list[str] = []

    def on_response(response: Any) -> None:
        try:
            record = response_record(response)
        except Exception:
            return
        if record["resource_type"] == "document":
            try:
                if response.frame == page.main_frame:
                    document_responses.append(record)
            except Exception:
                document_responses.append(record)
        if any(
            token in record["url"]
            for token in ("/web/1/js/items", "/firewallCaptcha", "/web/2/ft")
        ):
            api_responses.append(record)

    page.on("response", on_response)
    result: dict[str, Any] = {
        "page_number": page_number,
        "url": url,
        "final_url": None,
        "page_title": None,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "http_status": None,
        "initial_http_status": None,
        "document_statuses": [],
        "document_responses": [],
        "api_responses": [],
        "http_439_observed": False,
        "http_439_interpretation": None,
        "blocked": False,
        "block_reason": None,
        "block_kind": None,
        "fatal": False,
        "sort_param": f"{SORT_PARAM}={SORT_DATE_VALUE}",
        "sort_verified": False,
        "sort_text": None,
        "title_count": None,
        "title_count_source": None,
        "title_count_element_count": 0,
        "title_count_element_text": None,
        "title_count_element_value": None,
        "cards_in_dom": 0,
        "visible_cards": 0,
        "hidden_cards": 0,
        "count_mismatch": None,
        "count_mismatch_note": None,
        "records": 0,
        "extracted": 0,
        "complete": 0,
        "skipped": 0,
        "skipped_details": [],
        "with_published_at": 0,
        "with_date_candidate": 0,
        "without_any_date": 0,
        "date_sources": {},
        "date_verification": {},
        "newest_date_text": None,
        "oldest_date_text": None,
        "date_order_ok": None,
        "geo": {},
        "json_ld_dates": {},
        "http_429_observed": False,
        "field_counts": {},
        "flag_counts": {},
        "selector_counts": {},
        "missing_selectors": [],
        "errors": errors,
        "warnings": warnings,
        "next_page_url": None,
        "html_path": None,
        "png_path": None,
        "announcements": [],
    }

    try:
        logger.info("stage=goto url=%s timeout=%sms", url, timeout_ms)
        goto_started = _time.monotonic()
        response = page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
        initial_status = response.status if response else None
        logger.info(
            "stage=response status=%s duration=%.2fs",
            initial_status,
            _time.monotonic() - goto_started,
        )
        if session is not None:
            session.snapshot(page, "after_goto")

        try:
            page.wait_for_load_state("networkidle", timeout=min(timeout_ms, 20000))
        except PlaywrightTimeoutError:
            errors.append("networkidle timeout")
            logger.warning("stage=networkidle timeout url=%s", url)

        try:
            page.wait_for_selector(CARD_SELECTOR, timeout=min(timeout_ms, 20000))
        except PlaywrightTimeoutError:
            errors.append("cards did not appear")
            logger.warning(
                "stage=cards_wait timeout url=%s status=%s",
                url,
                initial_status,
            )

        if session is not None:
            session.poll(page, wait_ms)
            session.snapshot(page, "after_cards_wait")
        else:
            page.wait_for_timeout(wait_ms)

        html_path, png_path = save_artifacts(page, results_dir, page_number)
        result["html_path"] = str(html_path)
        result["png_path"] = str(png_path)

        final_status = (
            document_responses[-1]["status"]
            if document_responses
            else initial_status
        )
        result["initial_http_status"] = (
            document_responses[0]["status"]
            if document_responses
            else initial_status
        )
        result["http_status"] = final_status
        result["document_statuses"] = [
            item["status"] for item in document_responses
        ]
        result["document_responses"] = document_responses
        result["api_responses"] = api_responses
        result["http_439_observed"] = any(
            item["status"] == 439 for item in document_responses
        )

        result["http_429_observed"] = any(
            item["status"] == 429
            for item in document_responses + api_responses
        )
        if any(item["status"] == 429 for item in api_responses):
            # An auxiliary XHR/fetch 429 does not invalidate the page: the
            # document and the cards were already loaded.  Keep it as a
            # diagnostic warning, not as a fatal collection error.
            warnings.append("XHR/fetch returned 429; no retry attempted")

        block_reason = detect_block(page, final_status)
        result["blocked"] = bool(block_reason)
        result["block_reason"] = block_reason
        result["block_kind"] = classify_block(block_reason)

        visibility = page.evaluate(
            """() => {
              const cards = Array.from(document.querySelectorAll('[data-marker="item"]'));
              const visible = cards.filter((card) => {
                const rect = card.getBoundingClientRect();
                return card.offsetParent !== null && rect.height > 0;
              });
              return {
                cards: cards.length,
                visible: visible.length,
                hidden: cards.length - visible.length,
              };
            }"""
        )
        result["cards_in_dom"] = visibility["cards"]
        result["visible_cards"] = visibility["visible"]
        result["hidden_cards"] = visibility["hidden"]
        logger.info(
            "stage=cards_found cards=%s visible=%s hidden=%s status=%s",
            visibility["cards"],
            visibility["visible"],
            visibility["hidden"],
            final_status,
        )
        _log_page_diagnosis(
            logger, url, final_status, block_reason, visibility["cards"]
        )
        if session is not None:
            diagnostic_kind = browser_diagnostics.classify_diagnostic_block(
                final_status, errors, [], visibility["cards"]
            )
            logger.info(
                "super_debug block_kind=%s http_status=%s cards=%s "
                "blocked=%s reason=%s",
                diagnostic_kind,
                final_status,
                visibility["cards"],
                result["blocked"],
                browser_diagnostics.sanitize_text(block_reason or ""),
            )
            session.snapshot(page, "after_block_check")

        page_title = page.title()
        result["page_title"] = page_title
        title_count = parse_title_count(page_title)
        title_count_source = "document_title" if title_count is not None else None

        title_count_element_count = 0
        title_count_element_text = None
        title_count_element_value = None
        try:
            title_count_locator = page.locator(PAGE_TITLE_COUNT_SELECTOR)
            title_count_element_count = title_count_locator.count()
            if title_count_element_count:
                title_count_element_text = title_count_locator.first.inner_text().strip()
                digits = re.sub(r"\D", "", title_count_element_text)
                if digits:
                    title_count_element_value = int(digits)
        except PlaywrightError:
            pass

        if title_count is None and title_count_element_value is not None:
            title_count = title_count_element_value
            title_count_source = "page-title/count"

        result["title_count"] = title_count
        result["title_count_source"] = title_count_source
        result["title_count_element_count"] = title_count_element_count
        result["title_count_element_text"] = title_count_element_text
        result["title_count_element_value"] = title_count_element_value

        if title_count is not None:
            result["count_mismatch"] = title_count - result["cards_in_dom"]
            if result["count_mismatch"] == 0:
                result["count_mismatch_note"] = "document title count matches DOM"
            elif result["hidden_cards"] > 0:
                result["count_mismatch_note"] = (
                    f"{result['hidden_cards']} cards are hidden in DOM"
                )
            else:
                result["count_mismatch_note"] = (
                    "document title count differs from DOM; no hidden cards "
                    "or lazy-load controls found"
                )
            if (
                title_count_element_value is not None
                and title_count_element_value != title_count
            ):
                result["count_mismatch_note"] += (
                    f"; page-title/count element shows {title_count_element_value} "
                    "(inconsistent, not used as primary)"
                )
        else:
            result["count_mismatch_note"] = "title count not found"

        try:
            sort_locator = page.locator('[data-marker="sort/title"]')
            if sort_locator.count():
                result["sort_text"] = sort_locator.first.inner_text().strip()
        except PlaywrightError:
            result["sort_text"] = None

        try:
            body_text = page.locator("body").inner_text(timeout=5000)
        except PlaywrightError:
            body_text = ""
        result["sort_verified"] = (
            f"{SORT_PARAM}={SORT_DATE_VALUE}" in page.url
            and (
                "По дате" in (result["sort_text"] or "")
                or "По дате" in body_text
            )
        )

        if result["http_439_observed"]:
            if final_status == 200 and visibility["cards"] > 0:
                result["http_439_interpretation"] = (
                    "intermediate document response; final document response 200; "
                    "cards present"
                )
            else:
                result["http_439_interpretation"] = (
                    f"439 observed; final status {final_status}; "
                    f"cards={visibility['cards']}"
                )

        if debug_dom:
            print("\n--- DOM inventory ---")
            print(json.dumps(dom_inventory(page), ensure_ascii=False, indent=2)[:12000])

        counts = selector_counts(page)
        raw = page.evaluate(EXTRACT_JS)
        json_ld_dates = extract_json_ld_dates(page)
        announcements = normalize_announcements(raw, reference, json_ld_dates)
        date_verification = verify_date_order(announcements)
        with_date_candidate = sum(
            1 for item in announcements if item.get("date_candidates")
        )
        without_any_date = len(announcements) - with_date_candidate
        date_sources = {
            "item_date": sum(
                1
                for item in announcements
                if item.get("published_at_source") == "item-date"
            ),
            "json_ld_validFrom": sum(
                1
                for item in announcements
                if any(
                    candidate.get("source") == "json_ld.validFrom"
                    for candidate in item.get("date_candidates", [])
                )
            ),
            "none": without_any_date,
        }

        result["records"] = len(announcements)
        result["extracted"] = count_extracted(announcements)
        result["complete"] = count_complete(announcements)
        result["skipped_details"] = skipped_details(announcements)
        result["skipped"] = len(result["skipped_details"])
        result["with_published_at"] = date_verification["dated_cards"]
        result["with_date_candidate"] = with_date_candidate
        result["without_any_date"] = without_any_date
        result["date_sources"] = date_sources
        result["date_verification"] = date_verification
        result["newest_date_text"], result["oldest_date_text"] = (
            first_last_date_text(announcements)
        )
        result["date_order_ok"] = date_verification["date_order_ok"]
        result["field_counts"] = count_fields(announcements)
        result["flag_counts"] = count_flags(announcements)
        result["selector_counts"] = counts
        result["missing_selectors"] = [
            selector for selector, count in counts.items() if count == 0
        ]
        result["json_ld_dates"] = json_ld_dates
        result["geo"] = extract_geo(page, page.url, api_responses)
        result["announcements"] = announcements
        logger.info(
            "stage=extract records=%s extracted=%s complete=%s skipped=%s",
            result["records"],
            result["extracted"],
            result["complete"],
            result["skipped"],
        )
        if session is not None:
            session.snapshot(page, "after_extraction")

        next_locator = page.locator(PAGINATION_NEXT_SELECTOR)
        if next_locator.count():
            next_href = next_locator.first.get_attribute("href")
            if next_href:
                result["next_page_url"] = urljoin(page.url, next_href)

        result["final_url"] = page.url
        result["page_title"] = page.title()
        if session is not None:
            session.merge_page_result(result)
        return result

    except PlaywrightTimeoutError as exc:
        errors.append(f"timeout: {exc}")
        logger.error(
            "stage=collect_page timeout url=%s duration=%.2fs error=%s\n%s",
            url,
            _time.monotonic() - stage_started,
            exc,
            traceback.format_exc(),
        )
        return result
    except PlaywrightError as exc:
        errors.append(f"playwright: {exc}")
        result["fatal"] = True
        logger.error(
            "stage=collect_page playwright url=%s duration=%.2fs "
            "type=%s error=%s\n%s",
            url,
            _time.monotonic() - stage_started,
            type(exc).__name__,
            exc,
            traceback.format_exc(),
        )
        return result
    finally:
        try:
            page.remove_listener("response", on_response)
        except Exception:
            pass


def print_announcements(
    announcements: list[dict[str, Any]], limit: int = 10
) -> None:
    for index, item in enumerate(announcements[:limit], 1):
        price = item.get("price_text")
        if not price and item.get("price") is not None:
            price = f'{item["price"]} {item.get("currency") or ""}'.strip()
        print(
            f'[{index}] {item.get("id")} | {item.get("title")} | '
            f'{price or "цена не указана"} | {item.get("location") or "локация не указана"}'
        )
        print(f'    {item.get("link")}')
        print(
            f'    дата: {item.get("published_at_text") or "не найдена"} | '
            f'published_at: {item.get("published_at") or "null"} | '
            f'источник: {item.get("published_at_source") or "null"} | '
            f'точность: {item.get("published_at_precision") or "null"}'
        )
        low_candidates = [
            candidate
            for candidate in item.get("date_candidates", [])
            if candidate.get("confidence") == "low"
        ]
        for candidate in low_candidates:
            print(
                f'    кандидат: {candidate.get("published_at")} | '
                f'{candidate.get("source")} | confidence={candidate.get("confidence")}'
            )
        print(
            f'    резерв: {format_tri_state(item.get("reserved"))} | '
            f'доставка: {format_tri_state(item.get("shipping_available"))} | '
            f'готов к отправке: {format_tri_state(item.get("ready_to_ship"))}'
        )
        if item.get("shipping_text"):
            print(f'    доставка (текст): {item["shipping_text"][:200]}')
        if item.get("description"):
            print(f'    {item["description"][:180]}')
    if len(announcements) > limit:
        print(f"... показаны первые {limit} из {len(announcements)} объявлений.")


def print_page_report(page_result: dict[str, Any]) -> None:
    statuses = page_result.get("document_statuses") or []
    status_text = "→".join(str(status) for status in statuses) or "n/a"
    print(
        f"Страница {page_result['page_number']}: "
        f"DOM={page_result['cards_in_dom']} | "
        f"извлечено={page_result['extracted']} | "
        f"полных={page_result['complete']} | "
        f"пропущено={page_result['skipped']} | "
        f"дублей={page_result.get('duplicates', 0)} | "
        f"с датой={page_result['with_published_at']} | "
        f"HTTP={page_result['http_status']} ({status_text})"
    )
    print(f"  URL: {page_result['final_url'] or page_result['url']}")
    print(
        f"  title_count={page_result['title_count']} "
        f"({page_result['title_count_source']}) | "
        f"element={page_result['title_count_element_value']} "
        f"(count={page_result['title_count_element_count']}) | "
        f"DOM={page_result['cards_in_dom']} | "
        f"visible={page_result['visible_cards']} | "
        f"hidden={page_result['hidden_cards']} | "
        f"mismatch={page_result['count_mismatch']}"
    )
    verification = page_result.get("date_verification", {})
    print(
        f"  даты: primary={page_result['with_published_at']} | "
        f"candidates={page_result['with_date_candidate']} | "
        f"without={page_result['without_any_date']} | "
        f"status={verification.get('status')} | "
        f"pairs={verification.get('comparable_pairs')} | "
        f"violations={len(verification.get('violations', []))}"
    )
    print(
        f"  диапазон: {page_result['newest_date_text'] or 'n/a'} → "
        f"{page_result['oldest_date_text'] or 'n/a'}"
    )
    flags = page_result.get("flag_counts", {})
    print(
        f"  признаки: reserved={flags.get('reserved', 0)} | "
        f"shipping={flags.get('shipping_available', 0)} | "
        f"ready={flags.get('ready_to_ship', 0)} | "
        f"unknown_reservation={flags.get('unknown_reservation', 0)}"
    )
    geo = page_result.get("geo", {})
    print(
        f"  география: scope={geo.get('scope')} | "
        f"region={geo.get('selected_region_text')} | "
        f"location_id={geo.get('location_id')} "
        f"({geo.get('location_id_source')}) | "
        f"federal={geo.get('federal_coverage_confirmed')}"
    )
    if page_result.get("http_429_observed"):
        print("  HTTP 429: обнаружен; повторные запросы не выполнялись")
    if page_result.get("fatal"):
        print("  FATAL: страница/браузер закрылись во время сбора")
    if page_result.get("errors"):
        print("  ошибки: " + "; ".join(page_result["errors"]))
    if page_result.get("warnings"):
        print("  предупреждения: " + "; ".join(page_result["warnings"]))
    if page_result.get("missing_selectors"):
        print("  не найдены селекторы: " + ", ".join(page_result["missing_selectors"]))


def print_db_listing(row: Any, prefix: str = "  ") -> None:
    print(
        f"{prefix}{row['avito_id']} | {row['title']} | {row['price']} | "
        f"{row['location']} | reserved={format_tri_state(row['is_reserved'])} | "
        f"shipping={format_tri_state(row['shipping_available'])} | "
        f"ready={format_tri_state(row['ready_to_ship'])}"
    )
    print(f"    {row['url']}")


def print_new_listing(item: dict[str, Any]) -> None:
    price = item.get("price_text") or item.get("price")
    print(
        f"  {item.get('id')} | {item.get('title')} | {price} | "
        f"{item.get('location')} | "
        f"reserved={format_tri_state(item.get('reserved'))} | "
        f"shipping={format_tri_state(item.get('shipping_available'))} | "
        f"{item.get('link')}"
    )


def parse_browser_args(value: str | None) -> list[str]:
    """Split ``AVITO_BROWSER_ARGS`` into a list of Chromium arguments.

    Arguments are comma-separated so that values containing spaces (for
    example ``--user-agent=...``) stay intact.  Empty items are ignored.
    """
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def browser_launch_kwargs(
    headless: bool,
    browser_path: str | None = None,
    extra_args: list[str] | None = None,
) -> dict[str, Any]:
    """Build Playwright launch options for normal and diagnostic modes.

    Normal monitoring runs headless.  ``--show-browser`` is the explicit
    diagnostic opt-in and is the only way to make the window visible.

    Extra Chromium arguments come from ``AVITO_BROWSER_ARGS`` (comma
    separated) or from the ``extra_args`` parameter.  On Linux
    ``--disable-dev-shm-usage`` is added by default because containers often
    have a tiny ``/dev/shm``.  ``--no-sandbox`` is never added automatically.
    """
    if extra_args is None:
        extra_args = parse_browser_args(os.environ.get("AVITO_BROWSER_ARGS"))
    args: list[str] = list(extra_args)
    if sys.platform.startswith("linux"):
        args.append("--disable-dev-shm-usage")
    if not headless:
        args.append("--start-maximized")
    # Keep the first occurrence of every argument, preserve order.
    seen: set[str] = set()
    unique: list[str] = []
    for arg in args:
        if arg not in seen:
            seen.add(arg)
            unique.append(arg)
    kwargs: dict[str, Any] = {"headless": bool(headless)}
    if unique:
        kwargs["args"] = unique
    if browser_path:
        kwargs["executable_path"] = browser_path
    return kwargs


def browser_context_kwargs(
    user_agent: str | None = None,
    proxy_entry: Any | None = None,
) -> dict[str, Any]:
    """Build Playwright context options for UA and proxy (NET-1)."""
    kwargs: dict[str, Any] = {"viewport": {"width": 1440, "height": 900}}
    if user_agent:
        kwargs["user_agent"] = user_agent
    if proxy_entry is not None:
        kwargs["proxy"] = proxy_entry.playwright()
    return kwargs


def copy_diagnostics(
    page_result: dict[str, Any], diagnostics_dir: Path | None
) -> None:
    """Copy HTML/PNG artifacts of a failed or blocked page to a separate dir."""
    if diagnostics_dir is None:
        return
    sources = [
        page_result.get("html_path"),
        page_result.get("png_path"),
    ]
    if not any(sources):
        return
    diagnostics_dir.mkdir(parents=True, exist_ok=True)
    for source in sources:
        if not source:
            continue
        path = Path(source)
        if path.exists():
            shutil.copyfile(path, diagnostics_dir / path.name)


def configure_collector_logging(
    context: log_context.RunContext,
) -> logging.LoggerAdapter:
    """Configure the collector logger with the shared diagnostic format."""
    logger = logging.getLogger("avito_collector")
    logger.setLevel(log_context.resolve_level())
    logger.handlers.clear()
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(log_context.DiagnosticFormatter())
    handler.addFilter(log_context.ComponentFilter("collector"))
    logger.addHandler(handler)
    logger.propagate = False
    return log_context.context_logger(logger, context)


def main() -> int:
    configure_stdout()
    ensure_writable_temp_dir()

    parser = argparse.ArgumentParser(
        description="Собрать до трёх страниц публичной выдачи Avito с сортировкой по дате."
    )
    parser.add_argument(
        "url",
        nargs="?",
        help="URL публичной поисковой выдачи Avito (если не используется --search-id)",
    )
    parser.add_argument(
        "--search-id",
        type=int,
        help="ID сохранённого поискового запроса из search_queries",
    )
    parser.add_argument(
        "--results-dir",
        default=str(PROJECT_ROOT / "results"),
        help="Каталог результатов",
    )
    parser.add_argument(
        "--diagnostics-dir",
        default=str(PROJECT_ROOT / "results" / "diagnostics"),
        help="Каталог диагностических HTML/PNG при ошибках и блокировках",
    )
    parser.add_argument(
        "--db-path",
        default=str(PROJECT_ROOT / "avito_hunter.db"),
        help="Путь к SQLite-базе Avito Hunter",
    )
    parser.add_argument(
        "--timezone",
        default="",
        help=(
            "IANA-часовой пояс приложения для относительных дат "
            "(по умолчанию — display_timezone из базы)"
        ),
    )
    parser.add_argument(
        "--run-id",
        default="",
        help="Идентификатор запуска, общий с планировщиком (PL-1)",
    )
    parser.add_argument(
        "--source",
        default="scheduler",
        help="Источник запуска: scheduler или manual",
    )
    parser.add_argument("--timeout-ms", type=int, default=45000, help="Таймаут навигации")
    parser.add_argument("--wait-ms", type=int, default=5000, help="Дополнительное ожидание")
    parser.add_argument(
        "--page-delay-ms",
        type=int,
        default=DEFAULT_PAGE_DELAY_MS,
        help="Пауза между страницами, мс",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=MAX_PAGES,
        help=f"Сколько страниц собирать (в текущем режиме — только {MAX_PAGES})",
    )
    parser.add_argument("--browser-path", help="Путь к chrome.exe/chromium")
    parser.add_argument(
        "--show-browser",
        action="store_true",
        help="Диагностический режим: показать окно Chromium (по умолчанию headless)",
    )
    parser.add_argument(
        "--super-debug",
        action="store_true",
        help=(
            "Super-Debug: подробная диагностика ресурсов, JavaScript, "
            "сетевых запросов и событий страницы (DBG-1)"
        ),
    )
    parser.add_argument(
        "--user-agent",
        default="",
        help="Переопределить User-Agent браузера (пусто — стандартный)",
    )
    parser.add_argument(
        "--manual-timeout-seconds",
        type=int,
        default=600,
        help="Сколько ждать ручного вмешательства в видимом режиме",
    )
    parser.add_argument(
        "--manual-action-file",
        default="",
        help="Файл сигнала «Продолжить»/«Отменить» (по умолчанию <db>.manual)",
    )
    parser.add_argument("--debug-dom", action="store_true", help="Печать инвентаря DOM")
    parser.add_argument(
        "--print-limit",
        type=int,
        default=10,
        help="Сколько объявлений печатать в консоль",
    )
    parser.add_argument(
        "--proxy-index",
        type=int,
        help="Индекс прокси в списке proxy_list_text (NET-1)",
    )
    args = parser.parse_args()

    run_id = args.run_id or log_context.new_run_id()
    source = args.source or "scheduler"
    run_logger = configure_collector_logging(
        log_context.RunContext(run_id, args.search_id, source, "collector")
    )
    run_logger.info(
        "collector started search_id=%s source=%s db=%s",
        args.search_id,
        source,
        args.db_path,
    )

    tz = resolve_timezone(args.timezone or None, Path(args.db_path).resolve())

    if bool(args.url) == bool(args.search_id):
        parser.error("Укажите либо URL, либо --search-id (ровно одно).")

    max_pages = min(max(args.max_pages, 1), MAX_PAGES)
    if args.max_pages > MAX_PAGES:
        print(
            f"Ограничиваю сбор {MAX_PAGES} страницей: Avito ограничивает "
            "дальнейшие запросы, обход не применяется."
        )

    results_dir = Path(args.results_dir).resolve()
    diagnostics_dir = Path(args.diagnostics_dir).resolve()
    browser_path = args.browser_path or find_browser()
    headless = not args.show_browser
    run_logger.info(
        "stage=params search_id=%s url=%s max_pages=%s headless=%s "
        "timeout_ms=%s wait_ms=%s proxy_index=%s",
        args.search_id,
        args.url,
        max_pages,
        headless,
        args.timeout_ms,
        args.wait_ms,
        args.proxy_index,
    )

    if not headless and not visible_mode_supported():
        print(
            "Ошибка: видимый режим требует графический дисплей "
            "(DISPLAY или WAYLAND_DISPLAY). Запустите с графической "
            "сессией или отключите видимый режим.",
            file=sys.stderr,
        )
        return 7

    db_path = Path(args.db_path).resolve()
    manual_action_file = (
        Path(args.manual_action_file).resolve()
        if args.manual_action_file
        else db_path.with_suffix(".manual")
    )
    manual_state_path = results_dir / "manual_state.json"
    db_conn = None
    proxy_entry = None
    scan_id = None
    search_id = args.search_id
    search_name = None
    scan_started_at = None
    scan_finished_at = None
    super_debug_session = None
    scan_state: dict[str, Any] = {
        "finished": False,
        "status": "failed",
        "cards_found": 0,
        "new_listings": 0,
        "updated_listings": 0,
        "price_changes": 0,
        "status_changes": 0,
        "duplicates": 0,
        "errors": [],
        "search_id": search_id,
        "search_name": None,
        "started_at": None,
        "finished_at": None,
    }
    try:
        db_conn = avito_db.connect(db_path)
        avito_db.init_db(db_conn)
        browser_settings = avito_db.get_browser_settings(db_conn)
        super_debug_enabled = bool(
            args.super_debug or browser_settings["super_debug_enabled"]
        )
        proxy_settings = avito_db.get_proxy_settings(db_conn)
        proxy_entries = proxy_manager.parse_proxy_list(
            proxy_settings["list_text"]
        )
        if args.proxy_index is not None:
            if 0 <= args.proxy_index < len(proxy_entries):
                proxy_entry = proxy_entries[args.proxy_index]
                if not proxy_entry.valid:
                    print(
                        f"Ошибка прокси: {proxy_entry.error}",
                        file=sys.stderr,
                    )
                    db_conn.close()
                    return 8
            else:
                print(
                    "Ошибка прокси: индекс вне списка",
                    file=sys.stderr,
                )
                db_conn.close()
                return 8
        if search_id is not None:
            search = avito_db.get_search(db_conn, search_id)
            if search is None:
                print(f"Поиск {search_id} не найден", file=sys.stderr)
                db_conn.close()
                return 4
            if not search["enabled"]:
                print(f"Поиск {search_id} отключён", file=sys.stderr)
                db_conn.close()
                return 4
            args.url = search["url"]
            search_name = search["name"]
            scan_state["search_name"] = search_name
        start_url = with_date_sort(args.url)
        scan_started_at = avito_db.utcnow()
        scan_state["started_at"] = scan_started_at
        scan_id = avito_db.start_scan(
            db_conn, started_at=scan_started_at, search_id=search_id
        )
        run_logger.info("stage=scan_history_created id=%s", scan_id)
        print(f"База данных: {db_path}")
        if search_id is not None:
            print(f"Поиск: {search_id} «{search_name}»")
    except Exception as exc:
        run_logger.error(
            "stage=scan_history_create failed db=%s: %s\n%s",
            db_path,
            exc,
            traceback.format_exc(),
        )
        print(f"ОШИБКА БАЗЫ ДАННЫХ: {exc}", file=sys.stderr)
        if db_conn is not None:
            db_conn.close()
        return 4

    print(f"Исходный URL: {args.url}")
    print(f"URL с сортировкой по дате: {start_url}")
    print(f"Параметр сортировки: {SORT_PARAM}={SORT_DATE_VALUE}")
    print(f"Браузер: {browser_path or 'встроенный Chromium Playwright'}")
    print(f"Режим браузера: {'headless' if headless else 'видимый (диагностика)'}")
    print(f"Результаты: {results_dir}")
    print(f"Страниц: до {max_pages}")

    if super_debug_enabled:
        # Super-Debug implies DEBUG for the collector logger so resource and
        # console records are visible; the rest of the app keeps its level.
        logging.getLogger("avito_collector").setLevel(logging.DEBUG)
        super_debug_session = browser_diagnostics.SuperDebugSession(
            run_logger,
            run_id,
            search_id,
            search_name,
            source,
            enabled=True,
        )
        run_logger.info(
            "super_debug enabled search_id=%s source=%s", search_id, source
        )

    try:
        run_logger.info("stage=playwright_prepare")
        with sync_playwright() as pw:
            launch_kwargs = browser_launch_kwargs(headless, browser_path)

            browser = None
            context = None
            page = None
            try:
                try:
                    browser = pw.chromium.launch(**launch_kwargs)
                except PlaywrightError as exc:
                    run_logger.error(
                        "stage=browser_launch failed type=%s error=%s\n%s",
                        type(exc).__name__,
                        exc,
                        traceback.format_exc(),
                    )
                    if not headless:
                        print(
                            "Ошибка: не удалось открыть видимое окно браузера. "
                            "Проверьте графический дисплей. "
                            f"{exc}",
                            file=sys.stderr,
                        )
                        return 7
                    raise
                run_logger.info("stage=browser_launched")
                context_kwargs = browser_context_kwargs(
                    args.user_agent, proxy_entry
                )
                context = browser.new_context(**context_kwargs)
                page = context.new_page()
                page.set_default_timeout(args.timeout_ms)
                run_logger.info("stage=page_created")
                extension_diagnostics = browser_extensions.empty_diagnostics()
                try:
                    installed_extensions = []
                    extension_manager = None
                    try:
                        extension_manager = (
                            browser_extension_manager.ExtensionManager(db_path)
                        )
                        installed_extensions = (
                            extension_manager.load_enabled_extensions()
                        )
                    except Exception as exc:
                        run_logger.warning(
                            "browser extension manager load failed: %s", exc
                        )
                    extension_registry = (
                        browser_extensions.build_registry_from_env(
                            extensions=installed_extensions,
                            enabled_ids=[
                                extension.extension_id
                                for extension in installed_extensions
                            ],
                        )
                    )
                    extension_diagnostics = extension_registry.initialize(
                        browser_extensions.ExtensionRuntime(
                            browser, context, page, run_logger
                        )
                    )
                    load_errors = (
                        list(extension_manager.last_load_errors)
                        if extension_manager is not None
                        else []
                    )
                    if load_errors:
                        extension_diagnostics["load_errors"] = load_errors
                        if extension_diagnostics.get("status") in (
                            "ok",
                            "empty",
                            "disabled",
                        ):
                            extension_diagnostics["status"] = "partial"
                    run_logger.info(
                        "browser_extensions status=%s enabled=%s errors=%s "
                        "load_errors=%s",
                        extension_diagnostics.get("status"),
                        ",".join(extension_diagnostics.get("enabled") or [])
                        or "-",
                        len(extension_diagnostics.get("errors") or []),
                        len(load_errors),
                    )
                except Exception as exc:
                    extension_diagnostics = (
                        browser_extensions.error_diagnostics(exc)
                    )
                    run_logger.warning(
                        "browser extensions initialization failed: %s", exc
                    )
                try:
                    actual_user_agent = page.evaluate(
                        "() => navigator.userAgent"
                    )
                except PlaywrightError:
                    actual_user_agent = args.user_agent or ""
                print(f"User-Agent: {actual_user_agent}", flush=True)
                if super_debug_session is not None:
                    super_debug_session.set_browser_extensions(
                        extension_diagnostics
                    )
                    super_debug_session.log_environment(
                        pw,
                        browser,
                        context_kwargs,
                        headless,
                        actual_user_agent,
                        proxy_index=args.proxy_index,
                        launch_args=launch_kwargs.get("args"),
                    )
                    super_debug_session.attach(context, page)

                visited_urls: set[str] = set()
                seen_ids: set[str] = set()
                all_announcements: list[dict[str, Any]] = []
                page_stats: list[dict[str, Any]] = []
                duplicate_ids_all: list[str] = []
                stop_reason = "max_pages_reached"
                next_url: str | None = start_url

                for page_number in range(1, max_pages + 1):
                    if not next_url:
                        stop_reason = "no_next_page"
                        break
                    if next_url in visited_urls:
                        stop_reason = "pagination_loop"
                        break
                    visited_urls.add(next_url)

                    print(f"\n=== Страница {page_number} ===")
                    print(f"URL: {next_url}")
                    page_result = collect_page(
                        page=page,
                        page_number=page_number,
                        url=next_url,
                        results_dir=results_dir,
                        timeout_ms=args.timeout_ms,
                        wait_ms=args.wait_ms,
                        debug_dom=args.debug_dom,
                        reference=app_time.now(tz),
                        session=super_debug_session,
                    )
                    page_result["user_agent"] = actual_user_agent
                    page_result["browser_mode"] = (
                        "visible" if not headless else "headless"
                    )
                    if proxy_entry is not None and is_proxy_error(
                        " ".join(
                            str(error)
                            for error in page_result.get("errors") or []
                        )
                    ):
                        message = proxy_manager.sanitize_proxy_text(
                            " ".join(
                                str(error)
                                for error in page_result.get("errors") or []
                            )
                        )
                        print(
                            f"Ошибка прокси: {message}",
                            file=sys.stderr,
                        )
                        scan_state["errors"].append(f"proxy: {message}")
                        return 8
                    if (
                        page_result.get("blocked")
                        or page_result.get("fatal")
                        or page_result.get("errors")
                        or page_result.get("warnings")
                    ):
                        copy_diagnostics(page_result, diagnostics_dir)

                    if page_result.get("blocked") and not headless:
                        action = handle_manual_pause(
                            page_result,
                            context,
                            db_conn,
                            scan_id,
                            manual_action_file,
                            manual_state_path,
                            args.manual_timeout_seconds,
                        )
                        if action == "continue":
                            page_result = collect_page(
                                page=page,
                                page_number=page_number,
                                url=next_url,
                                results_dir=results_dir,
                                timeout_ms=args.timeout_ms,
                                wait_ms=args.wait_ms,
                                debug_dom=args.debug_dom,
                                reference=app_time.now(tz),
                            )
                            page_result["user_agent"] = actual_user_agent
                            page_result["browser_mode"] = "visible"
                        else:
                            stop_reason = "manual_cancel"
                            break

                    page_seen: set[str] = set()
                    duplicate_ids: list[str] = []
                    unique_records: list[dict[str, Any]] = []
                    for item in page_result["announcements"]:
                        item_id = item.get("id")
                        if item_id and (item_id in seen_ids or item_id in page_seen):
                            duplicate_ids.append(item_id)
                        else:
                            unique_records.append(item)
                            if item_id:
                                page_seen.add(item_id)

                    page_result["duplicates"] = len(duplicate_ids)
                    page_result["duplicate_ids"] = duplicate_ids
                    page_result["unique_announcements"] = len(unique_records)
                    seen_ids.update(page_seen)
                    all_announcements.extend(unique_records)
                    duplicate_ids_all.extend(duplicate_ids)

                    page_json_path = results_dir / f"page_{page_number}.json"
                    write_json(page_json_path, page_result)

                    page_stats.append(
                        {
                            key: value
                            for key, value in page_result.items()
                            if key != "announcements"
                        }
                    )
                    print_page_report(page_result)
                    print(f"  JSON: {page_json_path}")

                    if page_result.get("fatal"):
                        stop_reason = "playwright_error"
                        break
                    if page_result["blocked"]:
                        stop_reason = "blocked"
                        break
                    if page_result["cards_in_dom"] == 0:
                        stop_reason = "no_cards"
                        break
                    if not page_result["next_page_url"]:
                        stop_reason = "no_next_page"
                        break
                    if page_number == max_pages:
                        stop_reason = "max_pages_reached"
                        break

                    next_url = page_result["next_page_url"]
                    try:
                        if page.is_closed() or not browser.is_connected():
                            stop_reason = "browser_closed"
                            break
                        page.wait_for_timeout(args.page_delay_ms)
                    except PlaywrightError as exc:
                        page_result["errors"].append(
                            f"browser closed during page delay: {exc}"
                        )
                        stop_reason = "browser_closed"
                        break

                overall_field_counts = count_fields(all_announcements)
                overall_flag_counts = count_flags(all_announcements)
                overall_complete = count_complete(all_announcements)
                overall_extracted = count_extracted(all_announcements)
                overall_skipped = sum(
                    page_stat["skipped"] for page_stat in page_stats
                )
                overall_cards_in_dom = sum(
                    page_stat["cards_in_dom"] for page_stat in page_stats
                )
                overall_records = sum(
                    page_stat["records"] for page_stat in page_stats
                )
                overall_duplicates = sum(
                    page_stat.get("duplicates", 0) for page_stat in page_stats
                )
                overall_with_published_at = sum(
                    1 for item in all_announcements if item.get("published_at")
                )
                overall_with_date_candidate = sum(
                    1 for item in all_announcements if item.get("date_candidates")
                )
                overall_without_any_date = (
                    len(all_announcements) - overall_with_date_candidate
                )
                overall_date_verification = verify_date_order(all_announcements)
                overall_date_order = overall_date_verification["date_order_ok"]
                overall_date_sources = {
                    "item_date": sum(
                        1
                        for item in all_announcements
                        if item.get("published_at_source") == "item-date"
                    ),
                    "json_ld_validFrom": sum(
                        1
                        for item in all_announcements
                        if any(
                            candidate.get("source") == "json_ld.validFrom"
                            for candidate in item.get("date_candidates", [])
                        )
                    ),
                    "none": overall_without_any_date,
                }
                overall_newest, overall_oldest = first_last_date_text(
                    all_announcements
                )
                overall_geo = page_stats[0].get("geo", {}) if page_stats else {}
                overall_title_count = (
                    page_stats[0].get("title_count") if page_stats else None
                )
                overall_title_count_source = (
                    page_stats[0].get("title_count_source") if page_stats else None
                )
                overall_title_count_element_count = (
                    page_stats[0].get("title_count_element_count", 0)
                    if page_stats
                    else 0
                )
                overall_title_count_element_text = (
                    page_stats[0].get("title_count_element_text")
                    if page_stats
                    else None
                )
                overall_title_count_element_value = (
                    page_stats[0].get("title_count_element_value")
                    if page_stats
                    else None
                )
                overall_count_mismatch = (
                    page_stats[0].get("count_mismatch") if page_stats else None
                )

                fatal_pages = [
                    {
                        "page": page_stat["page_number"],
                        "errors": page_stat["errors"],
                    }
                    for page_stat in page_stats
                    if page_stat.get("fatal")
                ]
                http_439_pages = [
                    {
                        "page": page_stat["page_number"],
                        "initial": page_stat["initial_http_status"],
                        "final": page_stat["http_status"],
                        "document_statuses": page_stat["document_statuses"],
                        "responses": [
                            response
                            for response in page_stat["document_responses"]
                            if response["status"] == 439
                        ],
                        "interpretation": page_stat["http_439_interpretation"],
                    }
                    for page_stat in page_stats
                    if page_stat["http_439_observed"]
                ]
                http_429_responses = [
                    {"page": page_stat["page_number"], **response}
                    for page_stat in page_stats
                    for response in (
                        page_stat["document_responses"] + page_stat["api_responses"]
                    )
                    if response["status"] == 429
                ]
                count_mismatch_pages = [
                    {
                        "page": page_stat["page_number"],
                        "title_count": page_stat["title_count"],
                        "title_count_source": page_stat["title_count_source"],
                        "title_count_element_count": page_stat[
                            "title_count_element_count"
                        ],
                        "title_count_element_text": page_stat[
                            "title_count_element_text"
                        ],
                        "title_count_element_value": page_stat[
                            "title_count_element_value"
                        ],
                        "cards_in_dom": page_stat["cards_in_dom"],
                        "visible": page_stat["visible_cards"],
                        "hidden": page_stat["hidden_cards"],
                        "difference": page_stat["count_mismatch"],
                        "note": page_stat["count_mismatch_note"],
                    }
                    for page_stat in page_stats
                ]

                audit = {
                    "http_439": {
                        "observed": bool(http_439_pages),
                        "pages": http_439_pages,
                        "conclusion": (
                            "439 is an intermediate document response; the final "
                            "document response is 200 and cards are present"
                            if http_439_pages
                            and all(
                                page["final"] == 200 for page in http_439_pages
                            )
                            else "see per-page document_statuses"
                        ),
                    },
                    "http_429": {
                        "observed": bool(http_429_responses),
                        "responses": http_429_responses,
                        "note": (
                            "No automatic retries are performed. A document 429 "
                            "stops collection; an XHR/fetch 429 is recorded while "
                            "already rendered cards are kept."
                        ),
                    },
                    "count_mismatch": {
                        "pages": count_mismatch_pages,
                        "conclusion": (
                            "document title count is used as primary; the "
                            "page-title/count element is inconsistent and is "
                            "reported separately"
                            if any(
                                page["title_count_element_value"] is not None
                                and page["title_count_element_value"]
                                != page["title_count"]
                                for page in count_mismatch_pages
                            )
                            else (
                                "some cards are hidden in the DOM; see per-page "
                                "hidden counts"
                                if any(
                                    page["hidden"] > 0
                                    for page in count_mismatch_pages
                                )
                                else "document title count matches DOM; no hidden "
                                "cards or lazy-load controls were found."
                            )
                        ),
                    },
                    "date_sources": overall_date_sources,
                    "date_verification": overall_date_verification,
                    "geo": overall_geo,
                    "duplicates": {
                        "removed": overall_duplicates,
                        "ids": duplicate_ids_all,
                        "note": (
                            "duplicates arise when the date-sorted feed shifts "
                            "between page requests; they are removed by data-item-id"
                        ),
                    },
                }

                pages_with_cards = sum(
                    1 for page_stat in page_stats if page_stat["cards_in_dom"] > 0
                )
                pagination = {
                    "max_pages": max_pages,
                    "pages_attempted": len(page_stats),
                    "pages_collected": pages_with_cards,
                    "stop_reason": stop_reason,
                    "next_page_found": bool(
                        page_stats and page_stats[-1].get("next_page_url")
                    ),
                }
                sort_info = {
                    "param": f"{SORT_PARAM}={SORT_DATE_VALUE}",
                    "verified": bool(page_stats)
                    and all(
                        page_stat["sort_verified"]
                        for page_stat in page_stats
                        if page_stat["cards_in_dom"] > 0
                    ),
                    "description": "По дате (сначала новые)",
                }

                overall_payload = {
                    "source_url": args.url,
                    "start_url": start_url,
                    "final_url": page_stats[-1]["final_url"] if page_stats else None,
                    "page_title": page_stats[0]["page_title"] if page_stats else None,
                    "title_count": overall_title_count,
                    "title_count_source": overall_title_count_source,
                    "title_count_element_count": overall_title_count_element_count,
                    "title_count_element_text": overall_title_count_element_text,
                    "title_count_element_value": overall_title_count_element_value,
                    "count_mismatch": overall_count_mismatch,
                    "fetched_at": datetime.now(timezone.utc).isoformat(),
                    "http_status": page_stats[0]["http_status"] if page_stats else None,
                    "initial_http_status": (
                        page_stats[0]["initial_http_status"] if page_stats else None
                    ),
                    "document_statuses": (
                        page_stats[0]["document_statuses"] if page_stats else []
                    ),
                    "blocked": any(page_stat["blocked"] for page_stat in page_stats),
                    "block_reason": next(
                        (
                            page_stat["block_reason"]
                            for page_stat in page_stats
                            if page_stat["blocked"]
                        ),
                        None,
                    ),
                    "fatal_errors": fatal_pages,
                    "sort": sort_info,
                    "pagination": pagination,
                    "pages_requested": max_pages,
                    "pages_attempted": len(page_stats),
                    "pages_collected": pages_with_cards,
                    "cards_found": overall_cards_in_dom,
                    "records_total": overall_records,
                    "announcements_extracted": overall_extracted,
                    "announcements_complete": overall_complete,
                    "unique_announcements": len(all_announcements),
                    "duplicates_removed": overall_duplicates,
                    "skipped_cards": overall_skipped,
                    "with_published_at": overall_with_published_at,
                    "with_date_candidate": overall_with_date_candidate,
                    "without_any_date": overall_without_any_date,
                    "date_sources": overall_date_sources,
                    "date_verification": overall_date_verification,
                    "field_counts": overall_field_counts,
                    "flag_counts": overall_flag_counts,
                    "date_order_ok": overall_date_order,
                    "newest_date_text": overall_newest,
                    "oldest_date_text": overall_oldest,
                    "geo": overall_geo,
                    "http_429_observed": bool(http_429_responses),
                    "audit": audit,
                    "page_stats": page_stats,
                    "announcements": all_announcements,
                }

                announcements_path = results_dir / "announcements.json"
                write_json(announcements_path, overall_payload)
                report_payload = {
                    key: value
                    for key, value in overall_payload.items()
                    if key != "announcements"
                }
                report_path = results_dir / "report.json"
                write_json(report_path, report_payload)

                page_errors = [
                    error
                    for page_stat in page_stats
                    for error in page_stat["errors"]
                ]
                # Diagnostics are stored in the existing scan_history.errors
                # column with an explicit prefix so the dashboard and history
                # can tell them apart from fatal errors without a migration.
                page_warnings = [
                    f"warning: {warning}"
                    for page_stat in page_stats
                    for warning in page_stat.get("warnings", [])
                ]
                scan_state["cards_found"] = overall_cards_in_dom
                scan_state["duplicates"] = overall_duplicates
                scan_state["errors"] = [
                    proxy_manager.sanitize_proxy_text(error)
                    for error in list(page_errors) + page_warnings
                ]

                if fatal_pages:
                    scan_state["errors"].extend(
                        f"page {page['page']}: "
                        f"{proxy_manager.sanitize_proxy_text(page['errors'])}"
                        for page in fatal_pages
                    )
                    return 4
                if any(page_stat["blocked"] for page_stat in page_stats):
                    block_reason = next(
                        (
                            page_stat["block_reason"]
                            for page_stat in page_stats
                            if page_stat["blocked"]
                        ),
                        "blocked",
                    )
                    scan_state["errors"].append(block_reason)
                    return 2
                if not all_announcements:
                    scan_state["errors"].append("no announcements")
                    return 5

                try:
                    run_logger.info(
                        "stage=save records=%s", len(all_announcements)
                    )
                    import_stats = avito_db.import_announcements(
                        db_conn,
                        all_announcements,
                        scan_id,
                        search_id=search_id,
                    )
                    run_logger.info(
                        "stage=save_done new=%s updated=%s price_changes=%s "
                        "status_changes=%s",
                        import_stats["new_listings"],
                        import_stats["updated_listings"],
                        import_stats["price_changes"],
                        import_stats["status_changes"],
                    )
                    scan_finished_at = avito_db.utcnow()
                    scan_state["finished_at"] = scan_finished_at
                    scan_state.update(
                        {
                            "new_listings": import_stats["new_listings"],
                            "updated_listings": import_stats["updated_listings"],
                            "price_changes": import_stats["price_changes"],
                            "status_changes": import_stats["status_changes"],
                            "errors": scan_state["errors"]
                            + import_stats["errors"],
                            "status": "success",
                        }
                    )
                    avito_db.finish_scan(
                        db_conn,
                        scan_id,
                        status="success",
                        cards_found=overall_cards_in_dom,
                        new_listings=import_stats["new_listings"],
                        updated_listings=import_stats["updated_listings"],
                        price_changes=import_stats["price_changes"],
                        status_changes=import_stats["status_changes"],
                        duplicates=overall_duplicates,
                        errors=scan_state["errors"],
                        finished_at=scan_finished_at,
                    )
                    if search_id is not None:
                        avito_db.update_search_run(
                            db_conn,
                            search_id,
                            status="success",
                            error=None,
                            started_at=scan_started_at,
                            finished_at=scan_finished_at,
                        )
                    scan_state["finished"] = True
                    run_logger.info(
                        "stage=scan_history_finished id=%s status=success "
                        "cards=%s new=%s",
                        scan_id,
                        overall_cards_in_dom,
                        import_stats["new_listings"],
                    )
                except Exception as exc:
                    scan_state["errors"].append(f"db import: {exc}")
                    run_logger.error(
                        "stage=save failed scan_id=%s: %s\n%s",
                        scan_id,
                        exc,
                        traceback.format_exc(),
                    )
                    print(f"ОШИБКА ИМПОРТА В БД: {exc}", file=sys.stderr)
                    return 4

                db_report = avito_db.get_report(db_conn)
                new_ids = set(import_stats["new_ids"])
                new_records = [
                    item for item in all_announcements if item.get("id") in new_ids
                ]
                reserved_rows = avito_db.get_reserved_listings(db_conn)
                active_rows = avito_db.get_active_listings(db_conn)

                print("\n=== Итоги ===")
                print(
                    f"Страниц с карточками: {pages_with_cards} "
                    f"из {len(page_stats)} попыток (лимит {max_pages})"
                )
                print(f"Причина остановки: {stop_reason}")
                print(f"Карточек в DOM: {overall_cards_in_dom}")
                print(f"Записей до дедупликации: {overall_records}")
                print(f"Уникальных объявлений: {len(all_announcements)}")
                print(f"Дублей удалено: {overall_duplicates}")
                print(f"Пропущено карточек: {overall_skipped}")
                print(
                    f"С датой публикации (primary): {overall_with_published_at}/"
                    f"{len(all_announcements)}"
                )
                print(
                    f"С кандидатом даты: {overall_with_date_candidate}/"
                    f"{len(all_announcements)} | "
                    f"без любой даты: {overall_without_any_date}/"
                    f"{len(all_announcements)}"
                )
                print(
                    f"Полных объявлений: {overall_complete}/"
                    f"{len(all_announcements)}"
                )
                print(
                    f"Сортировка проверена: {sort_info['verified']} "
                    f"({sort_info['param']})"
                )
                print(
                    f"Порядок дат: {overall_date_verification['status']} | "
                    f"pairs={overall_date_verification['comparable_pairs']} | "
                    f"violations={len(overall_date_verification['violations'])} | "
                    f"{overall_newest or 'n/a'} → {overall_oldest or 'n/a'}"
                )
                print(
                    f"title_count: {overall_title_count} "
                    f"({overall_title_count_source}) | "
                    f"element={overall_title_count_element_value} | "
                    f"DOM={overall_cards_in_dom} | "
                    f"mismatch={overall_count_mismatch}"
                )
                print(
                    f"География: scope={overall_geo.get('scope')} | "
                    f"region={overall_geo.get('selected_region_text')} | "
                    f"location_id={overall_geo.get('location_id')} "
                    f"({overall_geo.get('location_id_source')}) | "
                    f"federal={overall_geo.get('federal_coverage_confirmed')}"
                )
                if http_439_pages:
                    print(
                        "HTTP 439: "
                        + "; ".join(
                            f"стр.{page['page']} {page['document_statuses']}"
                            for page in http_439_pages
                        )
                    )
                if http_429_responses:
                    print(
                        "HTTP 429: "
                        + "; ".join(
                            f"стр.{response['page']} {response['resource_type']} "
                            f"{response['status']} {response['url'][:120]}"
                            for response in http_429_responses
                        )
                    )
                if count_mismatch_pages:
                    print(
                        "title_count/DOM: "
                        + "; ".join(
                            f"стр.{page['page']} title={page['title_count']} "
                            f"element={page['title_count_element_value']} "
                            f"DOM={page['cards_in_dom']} "
                            f"diff={page['difference']}"
                            for page in count_mismatch_pages
                        )
                    )
                if duplicate_ids_all:
                    print("Дубли: " + ", ".join(duplicate_ids_all))
                if fatal_pages:
                    print(
                        "Фатальные ошибки: "
                        + "; ".join(
                            f"стр.{page['page']}: {page['errors']}"
                            for page in fatal_pages
                        )
                    )
                print(f"JSON: {announcements_path}")
                print(f"Отчёт: {report_path}")

                print("\n=== База данных ===")
                print(f"Scan ID: {scan_id}")
                print(f"Всего объявлений в базе: {db_report['total_listings']}")
                print(f"Получено карточек: {overall_cards_in_dom}")
                print(f"Новых объявлений: {import_stats['new_listings']}")
                print(f"Обновлено/проверено: {import_stats['updated_listings']}")
                print(f"Изменений цены: {import_stats['price_changes']}")
                print(f"Изменений статусов: {import_stats['status_changes']}")
                print(f"Зарезервированных: {db_report['reserved']}")
                print(
                    "Актуальных (не подтверждённых как зарезервированные): "
                    f"{db_report['active_unreserved']}"
                )
                print(f"Явно незарезервированных: {db_report['explicitly_unreserved']}")
                print(f"С неизвестным резервированием: {db_report['unknown_reservation']}")
                print(f"С доступной доставкой: {db_report['shipping_available']}")
                print(f"Готовых к отправке: {db_report['ready_to_ship']}")
                print(f"Дубликатов: {overall_duplicates}")
                print(f"Ошибок: {len(scan_state['errors'])}")

                print("\n--- Новые объявления ---")
                if new_records:
                    for item in new_records:
                        print_new_listing(item)
                else:
                    print("  нет")

                print("\n--- Зарезервированные объявления ---")
                if reserved_rows:
                    for row in reserved_rows:
                        print_db_listing(row)
                else:
                    print("  нет")

                print("\n--- Актуальные предложения (первые 10) ---")
                if active_rows:
                    for row in active_rows[:10]:
                        print_db_listing(row)
                    if len(active_rows) > 10:
                        print(f"  ... показаны первые 10 из {len(active_rows)}")
                else:
                    print("  нет")

                if search_id is not None:
                    print("\n=== Отчёт по поиску ===")
                    print(f"ID поиска: {search_id}")
                    print(f"Название: {search_name}")
                    print(f"Карточек получено: {overall_cards_in_dom}")
                    print(f"Новых объявлений в базе: {import_stats['new_listings']}")
                    print(
                        "Уже существовавших объявлений: "
                        f"{import_stats['updated_listings']}"
                    )
                    print(f"Новых связей: {import_stats['new_links']}")
                    print(f"Обновлённых связей: {import_stats['updated_links']}")
                    print(f"Изменений цены: {import_stats['price_changes']}")
                    print(f"Изменений статусов: {import_stats['status_changes']}")
                    print(
                        "Зарезервированных в выдаче: "
                        f"{sum(1 for item in all_announcements if item['reserved'] is True)}"
                    )
                    print(f"Ошибок: {len(scan_state['errors'])}")
                    print(f"Начало: {scan_started_at}")
                    print(f"Завершение: {scan_finished_at}")

                    new_link_ids = set(import_stats.get("new_link_ids", []))
                    existing_new_links = [
                        item
                        for item in all_announcements
                        if item.get("id") in new_link_ids
                        and item.get("id") not in new_ids
                    ]
                    print(
                        "\n--- Существующие объявления, впервые связанные "
                        "с этим поиском ---"
                    )
                    if existing_new_links:
                        for item in existing_new_links[:10]:
                            other_searches = [
                                link["search_name"]
                                for link in avito_db.get_listing_searches(
                                    db_conn, item["id"]
                                )
                                if link["search_id"] != search_id
                            ]
                            print(
                                f"  {item.get('id')} | {item.get('title')} | "
                                f"{item.get('price_text') or item.get('price')} | "
                                f"{item.get('location')} | уже найден: "
                                f"{', '.join(other_searches) or 'нет'}"
                            )
                        if len(existing_new_links) > 10:
                            print(
                                f"  ... показаны первые 10 из "
                                f"{len(existing_new_links)}"
                            )
                    else:
                        print("  нет")

                print("\n=== Примеры объявлений ===")
                print_announcements(all_announcements, limit=args.print_limit)

                if fatal_pages:
                    return 4
                if any(page_stat["blocked"] for page_stat in page_stats):
                    return 2
                if not all_announcements:
                    return 5
                return 0

            except PlaywrightTimeoutError as exc:
                print(f"ТАЙМАУТ: {exc}", file=sys.stderr)
                return 3
            except PlaywrightError as exc:
                if proxy_entry is not None and is_proxy_error(str(exc)):
                    print(
                        "Ошибка прокси: "
                        f"{proxy_manager.sanitize_proxy_text(exc)}",
                        file=sys.stderr,
                    )
                    return 8
                print(f"ОШИБКА PLAYWRIGHT: {exc}", file=sys.stderr)
                return 4
            finally:
                if context is not None:
                    try:
                        context.close()
                    except PlaywrightError:
                        pass
                if browser is not None:
                    try:
                        browser.close()
                    except PlaywrightError:
                        pass
    except KeyboardInterrupt:
        scan_state["errors"].append("interrupted by user")
        print("Прервано пользователем.", file=sys.stderr)
        return 130
    except PlaywrightError as exc:
        if proxy_entry is not None and is_proxy_error(str(exc)):
            message = proxy_manager.sanitize_proxy_text(exc)
            scan_state["errors"].append(f"proxy: {message}")
            print(f"Ошибка прокси: {message}", file=sys.stderr)
            return 8
        scan_state["errors"].append(f"playwright: {exc}")
        print(f"НЕ УДАЛОСЬ ЗАПУСТИТЬ PLAYWRIGHT: {exc}", file=sys.stderr)
        return 4
    finally:
        if db_conn is not None and scan_id is not None and not scan_state["finished"]:
            finished_at = scan_state["finished_at"] or avito_db.utcnow()
            scan_state["finished_at"] = finished_at
            try:
                avito_db.finish_scan(
                    db_conn,
                    scan_id,
                    status=scan_state["status"],
                    cards_found=scan_state["cards_found"],
                    new_listings=scan_state["new_listings"],
                    updated_listings=scan_state["updated_listings"],
                    price_changes=scan_state["price_changes"],
                    status_changes=scan_state["status_changes"],
                    duplicates=scan_state["duplicates"],
                    errors=scan_state["errors"],
                    finished_at=finished_at,
                )
            except Exception as exc:
                print(f"ОШИБКА ЗАПИСИ SCAN_HISTORY: {exc}", file=sys.stderr)
            if search_id is not None:
                try:
                    avito_db.update_search_run(
                        db_conn,
                        search_id,
                        status="failed",
                        error="; ".join(
                            str(error) for error in scan_state["errors"]
                        )
                        or None,
                        started_at=scan_state["started_at"],
                        finished_at=finished_at,
                    )
                except Exception as exc:
                    print(f"ОШИБКА ЗАПИСИ SEARCH_RUN: {exc}", file=sys.stderr)
        if db_conn is not None:
            db_conn.close()
        if super_debug_session is not None:
            try:
                payload = super_debug_session.diagnostics_payload()
                diagnostics_dir.mkdir(parents=True, exist_ok=True)
                target = diagnostics_dir / f"super_debug_{run_id}.json"
                target.write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                run_logger.info(
                    "super_debug diagnostics_file=%s", target
                )
            except Exception as exc:
                run_logger.warning(
                    "super_debug diagnostics write failed: %s", exc
                )
        run_logger.info(
            "collector finished status=%s errors=%s",
            scan_state.get("status"),
            "; ".join(str(error) for error in scan_state.get("errors") or [])
            or "-",
        )


if __name__ == "__main__":
    raise SystemExit(main())

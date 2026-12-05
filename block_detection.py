#!/usr/bin/env python3
"""Classification of Avito block reasons (shared by collector and scheduler).

The module is intentionally tiny and dependency-free: the scheduler must not
import Playwright, but it still needs to tell a CAPTCHA block from an IP block
to apply the configured pause.  Classification is diagnostics only — nothing
here tries to bypass a block, change the IP or solve a CAPTCHA.
"""

from __future__ import annotations

# Used only to classify a block for the manual-interaction status and for the
# CAPTCHA pause.  They do not change the collection algorithm.
IP_BLOCK_PHRASES = (
    "запросы, поступающие с вашего ip",
    "доступ ограничен",
    "доступ заблокирован",
    "ваш ip",
)
CAPTCHA_PHRASES = (
    "подтвердите, что вы не робот",
    "captcha",
    "проверка браузера",
    "firewall",
)


def classify_block(reason: str | None) -> str:
    """Classify a block reason: ``ip_block``, ``captcha`` or ``interactive_check``.

    ``ip_block`` is reported separately from ``captcha`` and a generic
    ``interactive_check``.  An empty reason yields an empty string.
    """
    if not reason:
        return ""
    lowered = reason.lower()
    if "http 403" in lowered or "http 429" in lowered:
        return "ip_block"
    if any(phrase in lowered for phrase in IP_BLOCK_PHRASES):
        return "ip_block"
    if any(phrase in lowered for phrase in CAPTCHA_PHRASES):
        return "captcha"
    return "interactive_check"

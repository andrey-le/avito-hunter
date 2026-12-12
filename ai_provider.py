#!/usr/bin/env python3
"""Universal OpenAI-compatible AI provider adapter.

The module is intentionally independent from the Avito collector, scheduler,
Telegram notifier and Web UI.  It only knows how to talk to an OpenAI
Compatible ``/chat/completions`` and ``/models`` endpoint and how to normalize
the response for the rest of Avito Hunter.

No provider-specific SDK is used.  The same code works with DeepSeek, OpenAI,
llama.cpp, Ollama, LM Studio, vLLM and other compatible servers.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, replace
from typing import Any

import httpx

DEFAULT_TEMPERATURE = 0.1
DEFAULT_MAX_TOKENS = 4096
DEFAULT_TIMEOUT_SECONDS = 120.0


@dataclass(frozen=True)
class AIConfig:
    """Normalized AI provider configuration."""

    provider_name: str = "AI Provider"
    base_url: str = ""
    model: str = ""
    temperature: float = DEFAULT_TEMPERATURE
    max_tokens: int = DEFAULT_MAX_TOKENS
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    api_key: str | None = None

    @classmethod
    def from_settings(
        cls, settings: dict[str, Any], api_key: str | None = None
    ) -> "AIConfig":
        return cls(
            provider_name=str(settings.get("provider_name") or "AI Provider"),
            base_url=str(settings.get("base_url") or ""),
            model=str(settings.get("model") or ""),
            temperature=float(
                settings.get("temperature", DEFAULT_TEMPERATURE)
            ),
            max_tokens=int(settings.get("max_tokens", DEFAULT_MAX_TOKENS)),
            timeout_seconds=float(
                settings.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
            ),
            api_key=api_key,
        )

    @property
    def normalized_base_url(self) -> str:
        return normalize_base_url(self.base_url)


class AIProviderError(Exception):
    """A safe, user-facing AI provider error.

    ``code`` is one of: config_error, connection_error, timeout, auth_error,
    model_not_found, unsupported_models, invalid_response, provider_error,
    unknown_error.
    """

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int | None = None,
        details: str | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": False,
            "error_code": self.code,
            "error": self.message,
            "status_code": self.status_code,
        }


def normalize_base_url(url: str) -> str:
    value = (url or "").strip().rstrip("/")
    if not value:
        raise AIProviderError("config_error", "Укажите Base URL AI-провайдера")
    if not value.startswith(("http://", "https://")):
        raise AIProviderError(
            "config_error",
            "Base URL должен начинаться с http:// или https://",
        )
    return value


def _validate_config(config: AIConfig) -> str:
    base_url = normalize_base_url(config.base_url)
    if not (config.model or "").strip():
        raise AIProviderError("config_error", "Укажите название модели")
    return base_url


def _headers(config: AIConfig) -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if config.api_key:
        headers["Authorization"] = f"Bearer {config.api_key}"
    return headers


def _sanitize(text: Any, api_key: str | None) -> str:
    value = str(text or "")
    if api_key:
        value = value.replace(api_key, "***")
        value = value.replace(f"Bearer {api_key}", "Bearer ***")
    return value[:1000]


def sanitize_text(text: Any, api_key: str | None) -> str:
    """Public helper for safe logging/returning of provider messages."""
    return _sanitize(text, api_key)


def _response_error_message(response: Any, api_key: str | None) -> str:
    try:
        data = response.json()
    except Exception:
        data = None
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict):
            message = error.get("message") or error.get("detail")
            if message:
                return _sanitize(message, api_key)
        if isinstance(error, str) and error:
            return _sanitize(error, api_key)
        detail = data.get("detail")
        if isinstance(detail, str) and detail:
            return _sanitize(detail, api_key)
        message = data.get("message")
        if isinstance(message, str) and message:
            return _sanitize(message, api_key)
    text = getattr(response, "text", "") or ""
    return _sanitize(text, api_key) or f"HTTP {response.status_code}"


def _raise_for_status(response: Any, config: AIConfig, context: str) -> None:
    status = int(response.status_code)
    if status < 400:
        return
    message = _response_error_message(response, config.api_key)
    if status in (401, 403):
        raise AIProviderError(
            "auth_error",
            "Авторизация не пройдена. Проверьте API Key.",
            status,
        )
    if status == 404:
        if context == "models":
            raise AIProviderError(
                "unsupported_models",
                "Endpoint /models не поддерживается сервером.",
                status,
            )
        raise AIProviderError(
            "model_not_found",
            "Модель или endpoint /chat/completions не найдены.",
            status,
        )
    if status == 429:
        raise AIProviderError(
            "provider_error",
            "AI-провайдер ограничил частоту запросов (HTTP 429).",
            status,
        )
    if status >= 500:
        raise AIProviderError(
            "provider_error",
            f"Ошибка AI-провайдера (HTTP {status}): {message}",
            status,
        )
    if status == 400 and "model" in message.lower():
        raise AIProviderError(
            "model_not_found",
            f"Модель недоступна: {message}",
            status,
        )
    raise AIProviderError(
        "provider_error",
        f"AI-провайдер вернул HTTP {status}: {message}",
        status,
    )


def _request(
    config: AIConfig,
    method: str,
    path: str,
    http_client: Any | None = None,
    **kwargs: Any,
) -> Any:
    base_url = _validate_config(config)
    url = f"{base_url}{path}"
    client = http_client
    owned = False
    if client is None:
        client = httpx.Client(timeout=config.timeout_seconds)
        owned = True
    try:
        try:
            if method.upper() == "GET":
                response = client.get(
                    url,
                    headers=_headers(config),
                    timeout=config.timeout_seconds,
                    **kwargs,
                )
            else:
                response = client.post(
                    url,
                    headers=_headers(config),
                    timeout=config.timeout_seconds,
                    **kwargs,
                )
        except httpx.TimeoutException as exc:
            raise AIProviderError(
                "timeout",
                "Превышено время ожидания ответа AI-провайдера.",
            ) from exc
        except httpx.HTTPError as exc:
            raise AIProviderError(
                "connection_error",
                f"Сервер AI-провайдера недоступен: {_sanitize(exc, config.api_key)}",
            ) from exc
        except Exception as exc:
            raise AIProviderError(
                "unknown_error",
                f"Не удалось выполнить запрос к AI-провайдеру: {_sanitize(exc, config.api_key)}",
            ) from exc
        return response
    finally:
        if owned:
            client.close()


def _parse_json(response: Any, config: AIConfig) -> dict[str, Any]:
    try:
        data = response.json()
    except Exception as exc:
        raise AIProviderError(
            "invalid_response",
            "AI-провайдер вернул некорректный JSON.",
            int(getattr(response, "status_code", 0) or 0) or None,
        ) from exc
    if not isinstance(data, dict):
        raise AIProviderError(
            "invalid_response",
            "AI-провайдер вернул JSON неожидаемой структуры.",
            int(getattr(response, "status_code", 0) or 0) or None,
        )
    return data


def _normalize_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    return ""


def normalize_chat_response(
    data: dict[str, Any], config: AIConfig
) -> dict[str, Any]:
    """Validate and normalize a Chat Completions response."""
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise AIProviderError(
            "invalid_response",
            "В ответе AI-провайдера отсутствует непустой массив choices.",
        )
    first = choices[0]
    if not isinstance(first, dict):
        raise AIProviderError(
            "invalid_response",
            "Элемент choices имеет неожидаемую структуру.",
        )
    message = first.get("message")
    if not isinstance(message, dict):
        raise AIProviderError(
            "invalid_response",
            "В ответе AI-провайдера отсутствует message.",
        )
    content = _normalize_content(message.get("content"))
    if not content.strip():
        raise AIProviderError(
            "invalid_response",
            "AI-провайдер вернул пустой ответ модели.",
        )
    usage = data.get("usage")
    if not isinstance(usage, dict):
        usage = {}
    return {
        "content": content,
        "model": str(data.get("model") or config.model),
        "finish_reason": first.get("finish_reason"),
        "usage": usage,
        "request_id": data.get("id"),
    }


def _int_or_none(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def usage_tokens(usage: Any) -> dict[str, int | None]:
    """Extract token counters from an OpenAI-compatible ``usage`` object."""
    if not isinstance(usage, dict):
        return {
            "prompt_tokens": None,
            "completion_tokens": None,
            "total_tokens": None,
            "reasoning_tokens": None,
            "cached_tokens": None,
        }
    completion_details = usage.get("completion_tokens_details")
    prompt_details = usage.get("prompt_tokens_details")
    if not isinstance(completion_details, dict):
        completion_details = {}
    if not isinstance(prompt_details, dict):
        prompt_details = {}
    return {
        "prompt_tokens": _int_or_none(usage.get("prompt_tokens")),
        "completion_tokens": _int_or_none(usage.get("completion_tokens")),
        "total_tokens": _int_or_none(usage.get("total_tokens")),
        "reasoning_tokens": _int_or_none(
            completion_details.get("reasoning_tokens")
        ),
        "cached_tokens": _int_or_none(prompt_details.get("cached_tokens")),
    }


def chat_completion(
    config: AIConfig,
    messages: list[dict[str, Any]],
    http_client: Any | None = None,
) -> dict[str, Any]:
    """Send one Chat Completions request and return a normalized result."""
    if not messages:
        raise AIProviderError("config_error", "Список messages не может быть пустым")
    payload = {
        "model": config.model,
        "messages": messages,
        "temperature": config.temperature,
        "max_tokens": config.max_tokens,
    }
    started = time.monotonic()
    response = _request(
        config,
        "POST",
        "/chat/completions",
        http_client=http_client,
        json=payload,
    )
    _raise_for_status(response, config, "chat")
    data = _parse_json(response, config)
    result = normalize_chat_response(data, config)
    result["duration_ms"] = int((time.monotonic() - started) * 1000)
    return result


def _extract_models(data: dict[str, Any]) -> list[str]:
    raw = data.get("data")
    if raw is None:
        raw = data.get("models")
    if not isinstance(raw, list):
        raise AIProviderError(
            "invalid_response",
            "В ответе /models отсутствует массив data.",
        )
    models: list[str] = []
    for item in raw:
        if isinstance(item, str):
            model_id = item
        elif isinstance(item, dict):
            model_id = item.get("id") or item.get("name")
        else:
            model_id = None
        if isinstance(model_id, str) and model_id.strip():
            models.append(model_id.strip())
    return models


def list_models(
    config: AIConfig, http_client: Any | None = None
) -> list[str]:
    """Return model IDs from ``/models`` or raise AIProviderError."""
    response = _request(
        config, "GET", "/models", http_client=http_client
    )
    _raise_for_status(response, config, "models")
    data = _parse_json(response, config)
    return _extract_models(data)


def check_connection(
    config: AIConfig, http_client: Any | None = None
) -> dict[str, Any]:
    """Check the provider, falling back to a minimal chat request.

    ``/models`` is tried first.  If the server does not support it, a minimal
    ``/chat/completions`` request is sent to the configured model.  No retries
    with modified parameters are performed.
    """
    try:
        models = list_models(config, http_client=http_client)
        return {
            "ok": True,
            "method": "models",
            "models": models,
            "model": config.model,
            "error_code": None,
            "error": None,
            "status_code": None,
        }
    except AIProviderError as exc:
        if exc.code != "unsupported_models":
            return exc.to_dict()
        fallback = replace(config, temperature=0.0, max_tokens=1)
        try:
            result = chat_completion(
                fallback,
                [{"role": "user", "content": "ping"}],
                http_client=http_client,
            )
            return {
                "ok": True,
                "method": "chat",
                "models": [],
                "model": result.get("model") or config.model,
                "error_code": None,
                "error": None,
                "status_code": None,
            }
        except AIProviderError as chat_exc:
            return chat_exc.to_dict()


def models_result(
    config: AIConfig, http_client: Any | None = None
) -> dict[str, Any]:
    """Return a UI-friendly model list result."""
    try:
        models = list_models(config, http_client=http_client)
        return {
            "ok": True,
            "models": models,
            "error_code": None,
            "error": None,
            "status_code": None,
        }
    except AIProviderError as exc:
        return {
            "ok": False,
            "models": [],
            "error_code": exc.code,
            "error": exc.message,
            "status_code": exc.status_code,
        }

#!/usr/bin/env python3
"""Tests A-T for the universal OpenAI-compatible AI adapter.

All HTTP is mocked; no real AI provider is contacted.
"""

from __future__ import annotations

import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import ai_provider  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, details: str = "") -> None:
    RESULTS.append((name, bool(condition), details))
    print(("PASS" if condition else "FAIL"), name, details)


class FakeResponse:
    def __init__(self, status_code=200, data=None, text=""):
        self.status_code = status_code
        self._data = data if data is not None else {}
        self.text = text

    def json(self):
        if isinstance(self._data, Exception):
            raise self._data
        return self._data


class FakeClient:
    def __init__(self, responses=None, exc=None):
        self.responses = list(responses or [])
        self.exc = exc
        self.calls: list[dict] = []

    def get(self, url, headers=None, timeout=None, **kwargs):
        self.calls.append(
            {"method": "GET", "url": url, "headers": headers, "timeout": timeout}
        )
        if self.exc:
            raise self.exc
        return self.responses.pop(0)

    def post(self, url, headers=None, timeout=None, json=None, **kwargs):
        self.calls.append(
            {
                "method": "POST",
                "url": url,
                "headers": headers,
                "timeout": timeout,
                "json": json,
            }
        )
        if self.exc:
            raise self.exc
        return self.responses.pop(0)


def config(**overrides) -> ai_provider.AIConfig:
    values = {
        "provider_name": "Test",
        "base_url": "http://127.0.0.1:8080/v1/",
        "model": "test-model",
        "temperature": 0.1,
        "max_tokens": 4096,
        "timeout_seconds": 120,
        "api_key": "secret-key",
    }
    values.update(overrides)
    return ai_provider.AIConfig(**values)


def main() -> int:
    # A — base URL normalization.
    check(
        "A: trailing slash removed",
        ai_provider.normalize_base_url("http://127.0.0.1:8080/v1/")
        == "http://127.0.0.1:8080/v1",
    )
    for bad in ("", "127.0.0.1:8080/v1", "ftp://example.com/v1"):
        try:
            ai_provider.normalize_base_url(bad)
            check(f"A: rejects {bad!r}", False)
        except ai_provider.AIProviderError as exc:
            check(f"A: rejects {bad!r}", exc.code == "config_error", exc.code)

    # B — defaults from settings.
    defaults = ai_provider.AIConfig.from_settings({})
    check("B: default temperature", defaults.temperature == 0.1)
    check("B: default max tokens", defaults.max_tokens == 4096)
    check("B: default timeout", defaults.timeout_seconds == 120)
    check("B: default no key", defaults.api_key is None)

    # C — successful chat completion.
    fake = FakeClient(
        [
            FakeResponse(
                200,
                {
                    "model": "test-model",
                    "choices": [
                        {
                            "message": {"content": "hello"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"total_tokens": 3},
                },
            )
        ]
    )
    result = ai_provider.chat_completion(
        config(), [{"role": "user", "content": "hi"}], http_client=fake
    )
    check("C: content", result["content"] == "hello", str(result))
    check("C: model", result["model"] == "test-model")
    check("C: finish reason", result["finish_reason"] == "stop")
    check("C: usage", result["usage"]["total_tokens"] == 3)
    call = fake.calls[0]
    check(
        "C: chat URL",
        call["url"] == "http://127.0.0.1:8080/v1/chat/completions",
        call["url"],
    )
    check(
        "C: bearer header",
        call["headers"]["Authorization"] == "Bearer secret-key",
        str(call["headers"]),
    )
    check("C: model payload", call["json"]["model"] == "test-model")
    check("C: temperature payload", call["json"]["temperature"] == 0.1)
    check("C: max tokens payload", call["json"]["max_tokens"] == 4096)
    check("C: one request only", len(fake.calls) == 1)

    # D — local server without API key.
    fake = FakeClient(
        [
            FakeResponse(
                200,
                {"choices": [{"message": {"content": "ok"}}]},
            )
        ]
    )
    ai_provider.chat_completion(
        config(api_key=None),
        [{"role": "user", "content": "hi"}],
        http_client=fake,
    )
    check(
        "D: no Authorization without key",
        "Authorization" not in fake.calls[0]["headers"],
        str(fake.calls[0]["headers"]),
    )

    # E — model list.
    fake = FakeClient(
        [
            FakeResponse(
                200,
                {"data": [{"id": "model-a"}, {"id": "model-b"}]},
            )
        ]
    )
    models = ai_provider.list_models(config(), http_client=fake)
    check("E: models parsed", models == ["model-a", "model-b"], str(models))
    check(
        "E: models URL",
        fake.calls[0]["url"] == "http://127.0.0.1:8080/v1/models",
        fake.calls[0]["url"],
    )
    fake = FakeClient([FakeResponse(200, {"data": ["m1", "m2"]})])
    check(
        "E: string model list",
        ai_provider.list_models(config(), http_client=fake) == ["m1", "m2"],
    )

    # F — /models unsupported.
    fake = FakeClient([FakeResponse(404, {"error": "not found"})])
    try:
        ai_provider.list_models(config(), http_client=fake)
        check("F: unsupported models", False)
    except ai_provider.AIProviderError as exc:
        check("F: unsupported models", exc.code == "unsupported_models", exc.code)

    # G — check via /models.
    fake = FakeClient([FakeResponse(200, {"data": [{"id": "test-model"}]})])
    result = ai_provider.check_connection(config(), http_client=fake)
    check("G: check ok", result["ok"] is True, str(result))
    check("G: check method models", result["method"] == "models", str(result))
    check("G: check models", result["models"] == ["test-model"])

    # H — fallback to a minimal chat request.
    fake = FakeClient(
        [
            FakeResponse(404, {"error": "not found"}),
            FakeResponse(
                200,
                {"choices": [{"message": {"content": "pong"}}]},
            ),
        ]
    )
    result = ai_provider.check_connection(config(), http_client=fake)
    check("H: fallback ok", result["ok"] is True, str(result))
    check("H: fallback method chat", result["method"] == "chat", str(result))
    check("H: two requests", len(fake.calls) == 2, str(len(fake.calls)))
    check(
        "H: fallback max_tokens=1",
        fake.calls[1]["json"]["max_tokens"] == 1,
        str(fake.calls[1]["json"]),
    )
    check(
        "H: fallback temperature=0",
        fake.calls[1]["json"]["temperature"] == 0.0,
        str(fake.calls[1]["json"]),
    )

    # I — auth error.
    fake = FakeClient([FakeResponse(401, {"error": {"message": "bad key"}})])
    try:
        ai_provider.chat_completion(
            config(), [{"role": "user", "content": "hi"}], http_client=fake
        )
        check("I: auth error", False)
    except ai_provider.AIProviderError as exc:
        check("I: auth error", exc.code == "auth_error", exc.code)

    # J — server unavailable.
    fake = FakeClient(exc=httpx.ConnectError("connection refused"))
    try:
        ai_provider.chat_completion(
            config(), [{"role": "user", "content": "hi"}], http_client=fake
        )
        check("J: connection error", False)
    except ai_provider.AIProviderError as exc:
        check("J: connection error", exc.code == "connection_error", exc.code)

    # K — timeout.
    fake = FakeClient(exc=httpx.TimeoutException("timeout"))
    try:
        ai_provider.chat_completion(
            config(), [{"role": "user", "content": "hi"}], http_client=fake
        )
        check("K: timeout", False)
    except ai_provider.AIProviderError as exc:
        check("K: timeout", exc.code == "timeout", exc.code)

    # L — invalid JSON.
    fake = FakeClient([FakeResponse(200, ValueError("bad json"), text="not json")])
    try:
        ai_provider.chat_completion(
            config(), [{"role": "user", "content": "hi"}], http_client=fake
        )
        check("L: invalid JSON", False)
    except ai_provider.AIProviderError as exc:
        check("L: invalid JSON", exc.code == "invalid_response", exc.code)

    # M — incompatible response structure.
    fake = FakeClient([FakeResponse(200, {"choices": []})])
    try:
        ai_provider.chat_completion(
            config(), [{"role": "user", "content": "hi"}], http_client=fake
        )
        check("M: empty choices", False)
    except ai_provider.AIProviderError as exc:
        check("M: empty choices", exc.code == "invalid_response", exc.code)

    # N — model not found.
    fake = FakeClient([FakeResponse(404, {"error": {"message": "model not found"}})])
    try:
        ai_provider.chat_completion(
            config(), [{"role": "user", "content": "hi"}], http_client=fake
        )
        check("N: model not found", False)
    except ai_provider.AIProviderError as exc:
        check("N: model not found", exc.code == "model_not_found", exc.code)

    # O — API key is not leaked in provider errors.
    fake = FakeClient(
        [
            FakeResponse(
                400,
                {"error": {"message": "bad request for secret-key"}},
            )
        ]
    )
    try:
        ai_provider.chat_completion(
            config(), [{"role": "user", "content": "hi"}], http_client=fake
        )
        check("O: sanitized error", False)
    except ai_provider.AIProviderError as exc:
        check(
            "O: sanitized error",
            "secret-key" not in exc.message and "***" in exc.message,
            exc.message,
        )

    # P — no hidden retries.
    fake = FakeClient([FakeResponse(500, {"error": "server error"})])
    try:
        ai_provider.chat_completion(
            config(), [{"role": "user", "content": "hi"}], http_client=fake
        )
    except ai_provider.AIProviderError:
        pass
    check("P: no retry", len(fake.calls) == 1, str(len(fake.calls)))

    # Q — models_result for unsupported endpoint.
    fake = FakeClient([FakeResponse(404, {"error": "not found"})])
    result = ai_provider.models_result(config(), http_client=fake)
    check("Q: models_result not ok", result["ok"] is False, str(result))
    check(
        "Q: models_result code",
        result["error_code"] == "unsupported_models",
        str(result),
    )

    # R — config errors.
    try:
        ai_provider.chat_completion(
            config(base_url=""), [{"role": "user", "content": "hi"}]
        )
        check("R: missing base URL", False)
    except ai_provider.AIProviderError as exc:
        check("R: missing base URL", exc.code == "config_error", exc.code)
    try:
        ai_provider.chat_completion(
            config(model=""), [{"role": "user", "content": "hi"}]
        )
        check("R: missing model", False)
    except ai_provider.AIProviderError as exc:
        check("R: missing model", exc.code == "config_error", exc.code)

    # S — content parts are normalized.
    fake = FakeClient(
        [
            FakeResponse(
                200,
                {
                    "choices": [
                        {
                            "message": {
                                "content": [
                                    {"type": "text", "text": "part1"},
                                    {"type": "text", "text": "part2"},
                                ]
                            }
                        }
                    ]
                },
            )
        ]
    )
    result = ai_provider.chat_completion(
        config(), [{"role": "user", "content": "hi"}], http_client=fake
    )
    check("S: content parts", result["content"] == "part1part2", str(result))

    # T — empty messages rejected.
    try:
        ai_provider.chat_completion(config(), [])
        check("T: empty messages", False)
    except ai_provider.AIProviderError as exc:
        check("T: empty messages", exc.code == "config_error", exc.code)

    failed = [item for item in RESULTS if not item[1]]
    print(f"\nИТОГО: {len(RESULTS) - len(failed)}/{len(RESULTS)} passed")
    if failed:
        print("FAILED:")
        for name, _, details in failed:
            print(" -", name, details)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

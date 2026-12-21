import json

import httpx
import pytest

from dubforge_pipeline.providers.claude_translate import ClaudeTranslationProvider


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _text_response(text: str, status_code: int = 200) -> httpx.Response:
    return httpx.Response(status_code, json={"content": [{"type": "text", "text": text}]})


def test_translate_returns_the_models_text() -> None:
    seen_bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_bodies.append(json.loads(request.content))
        assert request.headers["x-api-key"] == "key"
        return _text_response("नमस्ते")

    provider = ClaudeTranslationProvider(api_key="key", client=_client(handler))
    result = provider.translate("hello", "en", "hi")

    assert result == "नमस्ते"
    assert seen_bodies[0]["messages"][0]["content"] == "hello"


def test_translate_passes_context_without_asking_it_to_be_translated() -> None:
    seen_bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_bodies.append(json.loads(request.content))
        return _text_response("ठीक है")

    provider = ClaudeTranslationProvider(api_key="key", client=_client(handler))
    provider.translate("Okay.", "en", "hi", context=["Let's get started.", "My name is Sam."])

    user_content = seen_bodies[0]["messages"][0]["content"]
    assert "Let's get started." in user_content
    assert "Okay." in user_content
    assert "do not translate" in user_content.lower()


def test_translate_skips_the_call_for_blank_text() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("should not call the API for blank text")

    provider = ClaudeTranslationProvider(api_key="key", client=_client(handler))
    assert provider.translate("   ", "en", "hi") == ""


def test_translate_candidates_parses_a_json_array_best_first() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _text_response(json.dumps(["पूरा वाक्य", "छोटा वाक्य"]))

    provider = ClaudeTranslationProvider(api_key="key", client=_client(handler))
    candidates = provider.translate_candidates("Let's get started.", "en", "hi", count=2)

    assert candidates == ["पूरा वाक्य", "छोटा वाक्य"]


def test_translate_candidates_handles_a_markdown_fenced_json_array() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _text_response('```json\n["a", "b"]\n```')

    provider = ClaudeTranslationProvider(api_key="key", client=_client(handler))
    assert provider.translate_candidates("hi", "en", "hi", count=2) == ["a", "b"]


def test_translate_candidates_falls_back_to_a_single_translation_on_bad_json() -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return _text_response("not json at all")
        return _text_response("एकल अनुवाद")

    provider = ClaudeTranslationProvider(api_key="key", client=_client(handler))
    candidates = provider.translate_candidates("hi", "en", "hi", count=3)

    assert candidates == ["एकल अनुवाद"]
    assert len(calls) == 2


def test_translate_candidates_with_count_one_makes_a_single_plain_call() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _text_response("hi")

    provider = ClaudeTranslationProvider(api_key="key", client=_client(handler))
    assert provider.translate_candidates("hi", "en", "hi", count=1) == ["hi"]


def test_retries_on_a_retryable_status_then_succeeds() -> None:
    attempts = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        if len(attempts) < 3:
            return httpx.Response(429, json={"error": "rate limited"})
        return _text_response("ok")

    provider = ClaudeTranslationProvider(api_key="key", client=_client(handler), retry_backoff_s=0)
    assert provider.translate("hi", "en", "hi") == "ok"
    assert len(attempts) == 3


def test_gives_up_after_max_attempts_on_persistent_retryable_errors() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "overloaded"})

    provider = ClaudeTranslationProvider(api_key="key", client=_client(handler), retry_backoff_s=0)
    with pytest.raises(httpx.HTTPStatusError):
        provider.translate("hi", "en", "hi")


def test_does_not_retry_a_non_retryable_status() -> None:
    attempts = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        return httpx.Response(401, json={"error": "bad api key"})

    provider = ClaudeTranslationProvider(api_key="key", client=_client(handler), retry_backoff_s=0)
    with pytest.raises(httpx.HTTPStatusError):
        provider.translate("hi", "en", "hi")
    assert len(attempts) == 1


def test_requires_an_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
        ClaudeTranslationProvider(api_key=None, client=httpx.Client())

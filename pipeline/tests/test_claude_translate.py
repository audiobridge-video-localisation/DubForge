import httpx
import pytest

from dubforge_pipeline.providers.claude_translate import ClaudeTranslationProvider


def _mock_client(handler: httpx.MockTransport) -> httpx.Client:
    return httpx.Client(transport=handler)


def _text_response(text: str) -> httpx.Response:
    return httpx.Response(200, json={"content": [{"type": "text", "text": text}]})


def test_translate_returns_the_models_text() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-api-key"] == "test-key"
        return _text_response("namaste duniya")

    with _mock_client(httpx.MockTransport(handler)) as client:
        provider = ClaudeTranslationProvider(api_key="test-key", client=client)
        assert provider.translate("hello world", "en", "hi") == "namaste duniya"


def test_translate_includes_context_without_translating_it() -> None:
    seen_bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_bodies.append(request.content.decode())
        return _text_response("theek")

    with _mock_client(httpx.MockTransport(handler)) as client:
        provider = ClaudeTranslationProvider(api_key="test-key", client=client)
        provider.translate("ok", "en", "hi", context=["previous line one", "previous line two"])

    assert "previous line one" in seen_bodies[0]
    assert "previous line two" in seen_bodies[0]
    assert "do not translate" in seen_bodies[0].lower()


def test_translate_blank_text_short_circuits_without_a_call() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("should not be called for blank text")

    with _mock_client(httpx.MockTransport(handler)) as client:
        provider = ClaudeTranslationProvider(api_key="test-key", client=client)
        assert provider.translate("   ", "en", "hi") == ""


def test_translate_candidates_parses_a_json_array() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _text_response('["best one", "mid one", "short"]')

    with _mock_client(httpx.MockTransport(handler)) as client:
        provider = ClaudeTranslationProvider(api_key="test-key", client=client)
        result = provider.translate_candidates("hello", "en", "hi", count=3)

    assert result == ["best one", "mid one", "short"]


def test_translate_candidates_handles_markdown_fenced_json() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _text_response('```json\n["a", "b"]\n```')

    with _mock_client(httpx.MockTransport(handler)) as client:
        provider = ClaudeTranslationProvider(api_key="test-key", client=client)
        result = provider.translate_candidates("hello", "en", "hi", count=2)

    assert result == ["a", "b"]


def test_translate_candidates_falls_back_to_single_translation_on_bad_json() -> None:
    responses = iter(["not json", "fallback translation"])

    def handler(request: httpx.Request) -> httpx.Response:
        return _text_response(next(responses))

    with _mock_client(httpx.MockTransport(handler)) as client:
        provider = ClaudeTranslationProvider(api_key="test-key", client=client)
        result = provider.translate_candidates("hello", "en", "hi", count=3)

    assert result == ["fallback translation"]


def test_translate_candidates_with_count_one_short_circuits_to_translate() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _text_response("just one")

    with _mock_client(httpx.MockTransport(handler)) as client:
        provider = ClaudeTranslationProvider(api_key="test-key", client=client)
        assert provider.translate_candidates("hello", "en", "hi", count=1) == ["just one"]


def test_retries_then_succeeds_on_429() -> None:
    attempts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] < 3:
            return httpx.Response(429, json={"error": "rate limited"})
        return _text_response("success after retry")

    with _mock_client(httpx.MockTransport(handler)) as client:
        provider = ClaudeTranslationProvider(api_key="test-key", client=client, retry_backoff_s=0)
        assert provider.translate("hello", "en", "hi") == "success after retry"
    assert attempts["count"] == 3


def test_gives_up_after_max_attempts_on_persistent_5xx() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "down"})

    with _mock_client(httpx.MockTransport(handler)) as client:
        provider = ClaudeTranslationProvider(api_key="test-key", client=client, retry_backoff_s=0)
        with pytest.raises(httpx.HTTPStatusError):
            provider.translate("hello", "en", "hi")


def test_does_not_retry_a_non_retryable_401() -> None:
    attempts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        return httpx.Response(401, json={"error": "bad key"})

    with _mock_client(httpx.MockTransport(handler)) as client:
        provider = ClaudeTranslationProvider(api_key="test-key", client=client, retry_backoff_s=0)
        with pytest.raises(httpx.HTTPStatusError):
            provider.translate("hello", "en", "hi")
    assert attempts["count"] == 1


def test_system_prompt_instructs_transliterating_modern_loanwords() -> None:
    seen_bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_bodies.append(request.content.decode())
        return _text_response("ठीक है")

    with _mock_client(httpx.MockTransport(handler)) as client:
        provider = ClaudeTranslationProvider(api_key="test-key", client=client)
        provider.translate("prompt", "en", "hi")

    # the exact artifact flagged in review: literal/Sanskritized translation of loanwords
    assert "transliterat" in seen_bodies[0].lower()
    assert "प्रॉम्प्ट" in seen_bodies[0]


def test_missing_api_key_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ValueError):
        ClaudeTranslationProvider()

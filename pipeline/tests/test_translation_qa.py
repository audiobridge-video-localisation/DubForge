import json

import httpx
import pytest

from dubforge_contracts.models import Segment, TranslationSource
from dubforge_pipeline.translation_qa import (
    TranslationQAChecker,
    qa_check_enabled,
    run_translation_qa,
)


def _mock_client(handler: httpx.MockTransport) -> httpx.Client:
    return httpx.Client(transport=handler)


def _text_response(text: str) -> httpx.Response:
    return httpx.Response(200, json={"content": [{"type": "text", "text": text}]})


def _segment(index: int, text: str, translated_text: str | None) -> Segment:
    return Segment(
        index=index,
        start_ms=index * 1000,
        end_ms=index * 1000 + 900,
        duration_ms=900,
        speaker_label="A",
        text=text,
        translated_text=translated_text,
        translation_source=TranslationSource.MACHINE,
    )


def test_check_ok_returns_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _text_response('{"ok": true}')

    with _mock_client(httpx.MockTransport(handler)) as client:
        checker = TranslationQAChecker(api_key="test-key", client=client)
        assert checker.check("hello", "namaste", "en", "hi") is None


def test_check_flagged_returns_reason() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _text_response('{"ok": false, "reason": "drops the question mark, changes tone"}')

    with _mock_client(httpx.MockTransport(handler)) as client:
        checker = TranslationQAChecker(api_key="test-key", client=client)
        result = checker.check("Are you coming?", "Aap aa rahe hain.", "en", "hi")
        assert result == "drops the question mark, changes tone"


def test_check_flagged_without_reason_gets_a_default() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _text_response('{"ok": false}')

    with _mock_client(httpx.MockTransport(handler)) as client:
        checker = TranslationQAChecker(api_key="test-key", client=client)
        result = checker.check("hello", "wrong", "en", "hi")
        assert result == "Flagged by automated check (no reason given)"


def test_check_handles_markdown_fenced_json() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _text_response('```json\n{"ok": true}\n```')

    with _mock_client(httpx.MockTransport(handler)) as client:
        checker = TranslationQAChecker(api_key="test-key", client=client)
        assert checker.check("hello", "namaste", "en", "hi") is None


def test_check_blank_text_short_circuits_without_a_call() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("should not be called for blank text")

    with _mock_client(httpx.MockTransport(handler)) as client:
        checker = TranslationQAChecker(api_key="test-key", client=client)
        assert checker.check("", "namaste", "en", "hi") is None
        assert checker.check("hello", "   ", "en", "hi") is None


def test_check_swallows_errors_and_returns_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"})

    with _mock_client(httpx.MockTransport(handler)) as client:
        checker = TranslationQAChecker(api_key="test-key", client=client, retry_backoff_s=0)
        # persistent 5xx -> check() must not raise, this is advisory only
        assert checker.check("hello", "namaste", "en", "hi") is None


def test_check_unparseable_json_returns_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _text_response("not json at all")

    with _mock_client(httpx.MockTransport(handler)) as client:
        checker = TranslationQAChecker(api_key="test-key", client=client)
        assert checker.check("hello", "namaste", "en", "hi") is None


def test_missing_api_key_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("TRANSLATION_QA_BACKEND", raising=False)
    with pytest.raises(ValueError):
        TranslationQAChecker()


def test_invalid_backend_raises() -> None:
    with pytest.raises(ValueError):
        TranslationQAChecker(api_key="test-key", backend="grok")


def test_groq_backend_missing_api_key_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with pytest.raises(ValueError):
        TranslationQAChecker(backend="groq")


def _openai_style_response(text: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})


def test_groq_backend_check_ok_returns_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer test-groq-key"
        return _openai_style_response('{"ok": true}')

    with _mock_client(httpx.MockTransport(handler)) as client:
        checker = TranslationQAChecker(backend="groq", api_key="test-groq-key", client=client)
        assert checker.check("hello", "namaste", "en", "hi") is None


def test_groq_backend_check_flagged_returns_reason() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _openai_style_response('{"ok": false, "reason": "literal, unnatural phrasing"}')

    with _mock_client(httpx.MockTransport(handler)) as client:
        checker = TranslationQAChecker(backend="groq", api_key="test-groq-key", client=client)
        result = checker.check("hello", "wrong", "en", "hi")
        assert result == "literal, unnatural phrasing"


def test_groq_backend_uses_openai_compatible_request_body() -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return _openai_style_response('{"ok": true}')

    with _mock_client(httpx.MockTransport(handler)) as client:
        checker = TranslationQAChecker(
            backend="groq", api_key="test-groq-key", model="llama-3.1-8b-instant", client=client
        )
        checker.check("hello", "namaste", "en", "hi")

    assert captured["body"]["model"] == "llama-3.1-8b-instant"
    assert captured["body"]["messages"][0]["role"] == "system"
    assert captured["body"]["messages"][1]["role"] == "user"


def test_qa_check_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TRANSLATION_QA_CHECK", raising=False)
    assert qa_check_enabled() is False
    monkeypatch.setenv("TRANSLATION_QA_CHECK", "1")
    assert qa_check_enabled() is True
    monkeypatch.setenv("TRANSLATION_QA_CHECK", "false")
    assert qa_check_enabled() is False


def test_run_translation_qa_sets_note_per_segment() -> None:
    calls: list[tuple[str, str]] = []

    class StubChecker:
        def check(self, original: str, translated: str, src_lang: str, tgt_lang: str) -> str | None:
            calls.append((original, translated))
            return "looks off" if "bad" in translated else None

    segments = [
        _segment(0, "hello", "theek"),
        _segment(1, "world", "bad one"),
        _segment(2, "untranslated", None),
    ]

    result = run_translation_qa(segments, StubChecker(), src_lang="en", tgt_lang="hi")  # type: ignore[arg-type]

    assert result[0].translation_quality_note is None
    assert result[1].translation_quality_note == "looks off"
    assert result[2].translation_quality_note is None
    # the untranslated segment should never reach the checker
    assert calls == [("hello", "theek"), ("world", "bad one")]

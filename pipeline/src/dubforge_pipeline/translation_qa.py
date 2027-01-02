"""Advisory check for whether a translation keeps its original's meaning.

Runs after translate_segments, as a separate pass: a translation provider's job is to produce
one translation per line; this module's job is to sanity-check what came out and give a
reviewer a head start on which lines deserve a closer look. It never blocks review or export on
its own - see `translation_quality_note` on the Segment contract, which a human edit clears
(apps/api/src/dubforge_api/routers/segments.py).

Opt-in via TRANSLATION_QA_CHECK=1 - see worker.py's _get_qa_checker. Off by default: every line
here is one more LLM call per job, on top of translation itself.

Backend is picked via TRANSLATION_QA_BACKEND ("anthropic", the default, or "groq"):
  - anthropic: needs ANTHROPIC_API_KEY. Model: ANTHROPIC_TRANSLATION_MODEL (default below).
  - groq: needs GROQ_API_KEY. Model: GROQ_QA_MODEL (default below). Groq's chat-completions API
    is OpenAI-compatible, so it's a cheaper/faster stand-in for local testing or for teams
    without Anthropic access - same prompt, same advisory contract, different wire format.
"""

import json
import logging
import os
import time
from typing import Any

import httpx

from dubforge_contracts.models import Segment

logger = logging.getLogger(__name__)

_ANTHROPIC_API_URL = "https://api.anthropic.com/v1/messages"
_ANTHROPIC_VERSION = "2023-06-01"
_DEFAULT_ANTHROPIC_MODEL = "claude-haiku-5-5"

_GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"
_DEFAULT_GROQ_MODEL = "llama-3.1-8b-instant"

_DEFAULT_MAX_TOKENS = 200
_DEFAULT_TIMEOUT_S = 20.0
_RETRYABLE_STATUS = {408, 429, 500, 502, 503, 529}
_MAX_ATTEMPTS = 2
_RETRY_BACKOFF_S = 1.0
_VALID_BACKENDS = {"anthropic", "groq"}

_LANG_NAMES = {
    "en": "English",
    "hi": "Hindi",
    "bn": "Bengali",
}


def _lang_name(code: str) -> str:
    return _LANG_NAMES.get(code, code)


class TranslationQAChecker:
    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        client: httpx.Client | None = None,
        timeout_s: float = _DEFAULT_TIMEOUT_S,
        retry_backoff_s: float = _RETRY_BACKOFF_S,
        backend: str | None = None,
    ) -> None:
        resolved_backend = (
            (backend or os.environ.get("TRANSLATION_QA_BACKEND", "anthropic")).strip().lower()
        )
        if resolved_backend not in _VALID_BACKENDS:
            raise ValueError(
                f"TRANSLATION_QA_BACKEND must be one of {sorted(_VALID_BACKENDS)}, "
                f"got {resolved_backend!r}"
            )
        self.backend = resolved_backend

        if self.backend == "groq":
            resolved_key = api_key or os.environ.get("GROQ_API_KEY")
            if not resolved_key:
                raise ValueError(
                    "TranslationQAChecker backend=groq needs GROQ_API_KEY (or an explicit api_key)"
                )
            self.model = model or os.environ.get("GROQ_QA_MODEL", _DEFAULT_GROQ_MODEL)
        else:
            resolved_key = api_key or os.environ.get("ANTHROPIC_API_KEY")
            if not resolved_key:
                raise ValueError(
                    "TranslationQAChecker needs ANTHROPIC_API_KEY (or an explicit api_key)"
                )
            self.model = model or os.environ.get(
                "ANTHROPIC_TRANSLATION_MODEL", _DEFAULT_ANTHROPIC_MODEL
            )

        self.api_key: str = resolved_key
        self._owned_client = client is None
        self._client = client or httpx.Client(timeout=timeout_s)
        self.retry_backoff_s = retry_backoff_s

    def __del__(self) -> None:
        if getattr(self, "_owned_client", False):
            self._client.close()

    def check(self, original: str, translated: str, src_lang: str, tgt_lang: str) -> str | None:
        """None means "looks fine" (or the check itself failed) - never raises."""
        if not original.strip() or not translated.strip():
            return None

        system = (
            f"You check a {_lang_name(tgt_lang)} dubbing translation against its "
            f"{_lang_name(src_lang)} original for a video reviewer. Reply with ONLY a JSON "
            'object: {"ok": true} if the translation keeps the original\'s meaning and reads '
            'naturally, or {"ok": false, "reason": "..."} with a reason under 12 words if it '
            "changes the meaning, drops something, or reads as an unnatural, literal "
            "word-for-word rendering. Minor rephrasing for natural dubbing is fine and is not "
            "a reason to flag it - only flag an actual problem."
        )
        user = (
            f"Original ({_lang_name(src_lang)}): {original}\n"
            f"Translation ({_lang_name(tgt_lang)}): {translated}"
        )

        try:
            raw = self._call(system, user)
        except Exception:
            logger.warning(
                "Translation QA check failed, leaving this line unflagged", exc_info=True
            )
            return None
        return _parse_verdict(raw)

    def _request(self, system: str, user: str) -> tuple[str, dict[str, str], dict[str, Any]]:
        """Builds the (url, headers, body) for this backend - everything else is shared."""
        if self.backend == "groq":
            url = _GROQ_API_URL
            headers = {
                "Authorization": f"Bearer {self.api_key}",
                "content-type": "application/json",
            }
            body = {
                "model": self.model,
                "max_tokens": _DEFAULT_MAX_TOKENS,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            }
            return url, headers, body

        url = _ANTHROPIC_API_URL
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": _ANTHROPIC_VERSION,
            "content-type": "application/json",
        }
        body = {
            "model": self.model,
            "max_tokens": _DEFAULT_MAX_TOKENS,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        return url, headers, body

    def _extract_text(self, data: dict[str, Any]) -> str:
        if self.backend == "groq":
            choices = data.get("choices", [])
            if not choices:
                return ""
            return (choices[0].get("message", {}).get("content") or "").strip()

        return "".join(
            block.get("text", "")
            for block in data.get("content", [])
            if block.get("type") == "text"
        ).strip()

    def _call(self, system: str, user: str) -> str:
        url, headers, body = self._request(system, user)

        last_error: Exception | None = None
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            try:
                response = self._client.post(url, headers=headers, json=body)
            except httpx.HTTPError as exc:
                last_error = exc
            else:
                if response.status_code == 200:
                    return self._extract_text(response.json())
                if response.status_code not in _RETRYABLE_STATUS:
                    response.raise_for_status()
                last_error = httpx.HTTPStatusError(
                    f"Translation QA check got HTTP {response.status_code}",
                    request=response.request,
                    response=response,
                )
            if attempt < _MAX_ATTEMPTS:
                time.sleep(self.retry_backoff_s * attempt)
        assert last_error is not None
        raise last_error


def _parse_verdict(raw: str) -> str | None:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:]
        cleaned = cleaned.strip()
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    if parsed.get("ok") is True:
        return None
    if parsed.get("ok") is False:
        reason = parsed.get("reason")
        if isinstance(reason, str) and reason.strip():
            return reason.strip()
        return "Flagged by automated check (no reason given)"
    return None


def qa_check_enabled() -> bool:
    return os.environ.get("TRANSLATION_QA_CHECK", "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def run_translation_qa(
    segments: list[Segment],
    checker: TranslationQAChecker,
    src_lang: str,
    tgt_lang: str,
) -> list[Segment]:
    """Runs `checker` over every segment that has a translation.

    A segment the checker can't reach a verdict on (its own failure, or genuinely fine) is left
    with translation_quality_note=None - advisory, so a failed check never fails the job.
    """
    checked: list[Segment] = []
    for segment in segments:
        note = None
        if segment.translated_text:
            note = checker.check(segment.text, segment.translated_text, src_lang, tgt_lang)
        checked.append(segment.model_copy(update={"translation_quality_note": note}))
    return checked

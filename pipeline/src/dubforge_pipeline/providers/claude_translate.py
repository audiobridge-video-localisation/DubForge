"""Claude-based TranslationProvider.

Unlike the NLLB providers (word/phrase-level machine translation with no sentence context),
this calls the Anthropic Messages API with the surrounding lines as context and asks for
fluent, natural phrasing rather than a literal rendering - the gap users actually noticed in
the dub ("this is a video about how to create prompts" -> word-for-word Hindi that no one
would say out loud).

Uses httpx directly (already a core pipeline dependency) rather than the anthropic SDK, to
keep this consistent with the other HTTP-backed provider (assemblyai.py) and avoid adding a
new dependency for what is a handful of simple POST requests.
"""

import json
import logging
import os
import time

import httpx

from .base import TranslationProvider

logger = logging.getLogger(__name__)

_API_URL = "https://api.anthropic.com/v1/messages"
_ANTHROPIC_VERSION = "2023-06-01"
_DEFAULT_MODEL = "claude-haiku-5-5"
_DEFAULT_MAX_TOKENS = 1024
_DEFAULT_TIMEOUT_S = 30.0
# transient failures (rate limit, overload, server error) worth a retry; anything else
# (bad key, bad request) is not going to succeed on a second try
_RETRYABLE_STATUS = {408, 429, 500, 502, 503, 529}
_MAX_ATTEMPTS = 3
_RETRY_BACKOFF_S = 2.0

_LANG_NAMES = {
    "en": "English",
    "hi": "Hindi",
    "bn": "Bengali",
}


def _lang_name(code: str) -> str:
    return _LANG_NAMES.get(code, code)


class ClaudeTranslationProvider(TranslationProvider):
    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        client: httpx.Client | None = None,
        timeout_s: float = _DEFAULT_TIMEOUT_S,
        retry_backoff_s: float = _RETRY_BACKOFF_S,
    ) -> None:
        resolved_key = api_key or os.environ.get("ANTHROPIC_API_KEY")
        if not resolved_key:
            raise ValueError(
                "ClaudeTranslationProvider needs ANTHROPIC_API_KEY (or an explicit api_key)"
            )
        self.api_key: str = resolved_key
        self.model = model or os.environ.get("ANTHROPIC_TRANSLATION_MODEL", _DEFAULT_MODEL)
        self._owned_client = client is None
        self._client = client or httpx.Client(timeout=timeout_s)
        self.retry_backoff_s = retry_backoff_s

    def __del__(self) -> None:
        if getattr(self, "_owned_client", False):
            self._client.close()

    def _call(self, system: str, user: str) -> str:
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

        last_error: Exception | None = None
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            try:
                response = self._client.post(_API_URL, headers=headers, json=body)
            except httpx.HTTPError as exc:
                last_error = exc
            else:
                if response.status_code == 200:
                    data = response.json()
                    return "".join(
                        block.get("text", "")
                        for block in data.get("content", [])
                        if block.get("type") == "text"
                    ).strip()
                if response.status_code not in _RETRYABLE_STATUS:
                    response.raise_for_status()
                last_error = httpx.HTTPStatusError(
                    f"Claude translate got HTTP {response.status_code}",
                    request=response.request,
                    response=response,
                )
            if attempt < _MAX_ATTEMPTS:
                logger.warning(
                    "Claude translate attempt %d/%d failed, retrying: %s",
                    attempt,
                    _MAX_ATTEMPTS,
                    last_error,
                )
                time.sleep(self.retry_backoff_s * attempt)
        assert last_error is not None
        raise last_error

    def translate(
        self, text: str, src_lang: str, tgt_lang: str, context: list[str] | None = None
    ) -> str:
        if not text.strip():
            return ""

        system = (
            f"You translate video dialogue from {_lang_name(src_lang)} to "
            f"{_lang_name(tgt_lang)} for dubbing. Produce a natural, fluent translation "
            "that a native speaker would actually say out loud - never a literal, "
            "word-for-word rendering. Keep names, numbers and technical terms as spoken. "
            "Reply with ONLY the translation, nothing else: no quotes, no notes, no "
            "original text."
        )
        user = self._user_prompt(text, context)
        return self._call(system, user)

    def translate_candidates(
        self,
        text: str,
        src_lang: str,
        tgt_lang: str,
        count: int = 1,
        context: list[str] | None = None,
    ) -> list[str]:
        if not text.strip():
            return [""]
        if count <= 1:
            return [self.translate(text, src_lang, tgt_lang, context=context)]

        system = (
            f"You translate video dialogue from {_lang_name(src_lang)} to "
            f"{_lang_name(tgt_lang)} for dubbing, where each line has to fit in a fixed "
            "time slot. Produce natural, fluent translations a native speaker would "
            f"actually say out loud - never literal, word-for-word renderings. Give "
            f"exactly {count} alternative translations of the same line, ordered from the "
            "most natural/complete phrasing first to a notably shorter paraphrase last - "
            "each one shorter than the last, while keeping the core meaning. Reply with "
            "ONLY a JSON array of strings, nothing else."
        )
        user = self._user_prompt(text, context)
        raw = self._call(system, user)
        candidates = _parse_json_string_list(raw)
        if candidates:
            return candidates[:count]
        logger.warning("Claude translate_candidates returned unparseable output: %r", raw)
        return [self.translate(text, src_lang, tgt_lang, context=context)]

    @staticmethod
    def _user_prompt(text: str, context: list[str] | None) -> str:
        if not context:
            return text
        lines = "\n".join(context)
        return (
            f"Previous lines, for context only (do not translate these):\n{lines}\n\n"
            f"Line to translate:\n{text}"
        )


def _parse_json_string_list(raw: str) -> list[str] | None:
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
    if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
        return None
    return parsed

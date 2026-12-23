"""Claude-based TranslationProvider.

Replaces the NLLB sentence-by-sentence translation (see nllb.py / nllb_ct2.py) with an LLM
call that: (a) sees a few lines of preceding context so it doesn't mistranslate ambiguous
short lines in isolation, and (b) is instructed to keep modern/technical loanwords
transliterated rather than rendered into formal/classical Hindi - the exact pattern flagged in
review ("prompt" coming out as the Sanskritized "संकेत" instead of the natural "प्रॉम्प्ट").

Uses the Anthropic Messages API directly via httpx (same house style as providers/assemblyai.py
and translation_qa.py) rather than adding the anthropic SDK as a new dependency.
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


_REGISTER_GUIDANCE = (
    "Translate for a natural, spoken dubbing line - not a literal, word-for-word rendering, "
    "and not formal/classical/Sanskritized phrasing. Modern, technical, or commonly "
    "code-mixed terms (brand names, tech terms like 'prompt', 'app', 'server', internet "
    "slang, etc.) should usually be kept as transliterated loanwords in the target script "
    "(e.g. Hindi 'प्रॉम्प्ट', not 'संकेत') rather than translated into a formal native "
    "equivalent, matching how people actually speak."
)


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

    def translate(
        self, text: str, src_lang: str, tgt_lang: str, context: list[str] | None = None
    ) -> str:
        if not text.strip():
            return ""
        system = self._system_prompt(src_lang, tgt_lang)
        user = self._user_prompt(text, context)
        return self._call(system, user).strip()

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
            f"{self._system_prompt(src_lang, tgt_lang)}\n\n"
            f"Give {count} alternative translations as a JSON array of strings, ordered from "
            "most natural/complete first to progressively shorter and more compact - a later "
            "alternative is used when an earlier one is too long to be spoken in the time the "
            "dubbed line has. Reply with ONLY the JSON array, nothing else."
        )
        user = self._user_prompt(text, context)
        raw = self._call(system, user)
        parsed = _parse_json_string_list(raw)
        if parsed:
            return parsed[:count]
        # Fall back to a single plain translation if the model didn't return valid JSON.
        return [self.translate(text, src_lang, tgt_lang, context=context)]

    def _system_prompt(self, src_lang: str, tgt_lang: str) -> str:
        return (
            f"You translate video dubbing scripts from {_lang_name(src_lang)} to "
            f"{_lang_name(tgt_lang)}. {_REGISTER_GUIDANCE} Reply with ONLY the translation, "
            "no explanation, quotes, or extra text."
        )

    def _user_prompt(self, text: str, context: list[str] | None) -> str:
        if context:
            lines = "\n".join(context)
            return (
                f"Previous lines, for context only (do not translate these):\n{lines}\n\n"
                f"Line to translate:\n{text}"
            )
        return text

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
                    )
                if response.status_code not in _RETRYABLE_STATUS:
                    response.raise_for_status()
                last_error = httpx.HTTPStatusError(
                    f"Claude translation request got HTTP {response.status_code}",
                    request=response.request,
                    response=response,
                )
            if attempt < _MAX_ATTEMPTS:
                logger.warning(
                    "Claude translation request failed (attempt %d/%d), retrying: %s",
                    attempt,
                    _MAX_ATTEMPTS,
                    last_error,
                )
                time.sleep(self.retry_backoff_s * attempt)
        assert last_error is not None
        raise last_error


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

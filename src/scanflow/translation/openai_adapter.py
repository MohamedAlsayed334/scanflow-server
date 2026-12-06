from __future__ import annotations

import json
import re
from collections.abc import Sequence

import httpx

from ..config import Config
from .protocol import TranslationError, Translator

_LANGUAGE_NAMES = {
    "en": "English",
    "ar": "Arabic",
    "zh": "Chinese",
    "ja": "Japanese",
    "ko": "Korean",
    "ru": "Russian",
    "fr": "French",
    "de": "German",
    "es": "Spanish",
}

_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL | re.IGNORECASE)


def _parse_json_array(content: str) -> object:
    """Parse a JSON array from LLM output, tolerating markdown code fences."""
    cleaned = content.strip()
    fence_match = _FENCE_RE.match(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    try:
        return json.loads(cleaned)
    except ValueError:
        start = cleaned.find("[")
        end = cleaned.rfind("]")
        if start != -1 and end > start:
            return json.loads(cleaned[start : end + 1])
        raise


class OpenAICompatibleTranslator:
    """Translator using an OpenAI-compatible chat completions endpoint."""

    def __init__(self, config: Config, client: httpx.Client | None = None) -> None:
        if not config.openai_api_key:
            raise TranslationError("OPENAI_API_KEY is not configured")
        self._model = config.openai_model
        self._api_key = config.openai_api_key
        self._client = client or httpx.Client(
            base_url=config.openai_base_url.rstrip("/"),
            headers={
                "Authorization": f"Bearer {config.openai_api_key}",
                "Content-Type": "application/json",
            },
            timeout=config.request_timeout_seconds,
        )
        self._owns_client = client is None

    def translate(
        self,
        texts: Sequence[str],
        *,
        source_lang: str | None,
        target_lang: str,
        extra_context: str | None = None,
    ) -> list[str]:
        if not texts:
            return []

        lines = [
            "You translate comic, manga, and manhua speech-bubble text. Return ONLY a valid "
            "JSON array of strings, with exactly one translation per input string in the same order.",
            "Keep translations natural, idiomatic, and concise enough to fit inside speech bubbles; "
            "preserve tone, sound-effect style, and punctuation without adding notes or explanations.",
        ]
        if source_lang:
            lines.append(f"The source language is {source_lang}.")
            if source_lang in _LANGUAGE_NAMES:
                lines.append(f"Source language name: {_LANGUAGE_NAMES[source_lang]}.")
        lines.append(f"Translate into {target_lang}.")
        if target_lang in _LANGUAGE_NAMES:
            lines.append(f"Target language name: {_LANGUAGE_NAMES[target_lang]}.")
        if extra_context:
            lines.append("Additional context from the caller (do not render it):")
            lines.append(extra_context)

        payload = {
            "model": self._model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": "\n".join(lines)},
                {"role": "user", "content": json.dumps(list(texts), ensure_ascii=False)},
            ],
        }

        try:
            response = self._client.post(
                "/chat/completions",
                json=payload,
                headers={"Authorization": f"Bearer {self._api_key}"},
            )
            response.raise_for_status()
            content = response.json()["choices"][0]["message"]["content"]
            translations = _parse_json_array(content)
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
            raise TranslationError("translation provider returned an invalid response") from exc

        if (
            not isinstance(translations, list)
            or len(translations) != len(texts)
            or not all(isinstance(item, str) for item in translations)
        ):
            raise TranslationError("translation count does not match input count")

        return translations

    def is_configured(self) -> bool:
        return bool(self._api_key)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()


_ = Translator  # documentation aid for static type checkers

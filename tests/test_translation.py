from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from scanflow.config import Config, DEFAULT_TRANSLATOR
from scanflow.translation import (
    OpenAICompatibleTranslator,
    StubTranslator,
    TranslationError,
    Translator,
    load_translator,
)


def make_config(**overrides: object) -> Config:
    values = dict(
        model_dir=Path("./models"),
        qt_qpa_platform="offscreen",
        translator_provider=DEFAULT_TRANSLATOR,
        openai_base_url="https://example.test/v1",
        openai_model="test-model",
        openai_api_key="stub-key",
        request_timeout_seconds=5.0,
        max_upload_bytes=1024,
    )
    values.update(overrides)
    return Config(**values)


def test_openai_adapter_sends_expected_request() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["payload"] = json.loads(request.content)
        seen["auth"] = request.headers.get("Authorization")
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": json.dumps(["hola", "mundo"])}}
                ]
            },
        )

    client = httpx.Client(
        transport=httpx.MockTransport(handler), base_url="https://example.test/v1"
    )
    translator = OpenAICompatibleTranslator(make_config(), client=client)

    result = translator.translate(
        ["hello", "world"],
        source_lang="en",
        target_lang="ar",
        extra_context="fantasy comic",
    )

    assert result == ["hola", "mundo"]
    assert seen["url"] == "https://example.test/v1/chat/completions"
    assert seen["auth"] == "Bearer stub-key"
    payload = seen["payload"]
    assert isinstance(payload, dict)
    system_text = payload["messages"][0]["content"]
    assert "Translate into ar." in system_text
    assert "fantasy comic" in system_text
    assert payload["model"] == "test-model"


def test_openai_adapter_rejects_wrong_translation_count() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps(["only one"])}}]},
        )

    client = httpx.Client(
        transport=httpx.MockTransport(handler), base_url="https://example.test/v1"
    )
    translator = OpenAICompatibleTranslator(make_config(), client=client)

    with pytest.raises(TranslationError):
        translator.translate(["one", "two"], source_lang=None, target_lang="en")


def test_openai_adapter_wraps_http_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="provider unavailable")

    client = httpx.Client(
        transport=httpx.MockTransport(handler), base_url="https://example.test/v1"
    )
    translator = OpenAICompatibleTranslator(make_config(), client=client)

    with pytest.raises(TranslationError) as excinfo:
        translator.translate(["hello"], source_lang="en", target_lang="ar")

    assert "invalid response" in str(excinfo.value)


def test_provider_raised_error_propagates(monkeypatch: pytest.MonkeyPatch) -> None:
    class FailingProvider:
        def __init__(self, config: Config) -> None:
            pass

        def translate(self, texts, **kwargs):
            raise TranslationError("provider failed")

        def is_configured(self) -> bool:
            return True

    monkeypatch.setattr(
        "scanflow.translation.factory._resolve", lambda path: FailingProvider
    )
    translator = load_translator(make_config())

    with pytest.raises(TranslationError, match="provider failed"):
        translator.translate(["hi"], source_lang="en", target_lang="ar")


def test_unloadable_provider_raises_translation_error() -> None:
    config = make_config(translator_provider="no_such_module.Provider")

    with pytest.raises(TranslationError, match="cannot import provider module"):
        load_translator(config)


def test_constructor_error_is_not_swallowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class BrokenProvider:
        def __init__(self, config: Config) -> None:
            raise TypeError("broken inside constructor")

        def translate(self, texts, **kwargs):
            return list(texts)

        def is_configured(self) -> bool:
            return True

    monkeypatch.setattr(
        "scanflow.translation.factory._resolve", lambda path: BrokenProvider
    )

    with pytest.raises(TranslationError, match="cannot create provider") as excinfo:
        load_translator(make_config())

    assert isinstance(excinfo.value.__cause__, TypeError)


def test_default_provider_implements_protocol() -> None:
    translator = load_translator(make_config())
    assert isinstance(translator, Translator)
    translator.close()  # type: ignore[attr-defined]


def test_custom_provider_loaded_by_import_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "TRANSLATOR_PROVIDER", "scanflow.translation.stub.StubTranslator"
    )
    translator = load_translator(Config.from_env())

    assert isinstance(translator, StubTranslator)
    assert translator.translate(
        ["hi"], source_lang="en", target_lang="ar"
    ) == ["[ar] hi"]


def test_openai_adapter_requires_an_api_key() -> None:
    with pytest.raises(TranslationError, match="OPENAI_API_KEY is not configured"):
        OpenAICompatibleTranslator(make_config(openai_api_key=None))


def test_openai_adapter_makes_no_request_for_an_empty_text_list() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("an empty translation must not call the provider")

    client = httpx.Client(
        transport=httpx.MockTransport(handler), base_url="https://example.test/v1"
    )
    translator = OpenAICompatibleTranslator(make_config(), client=client)

    assert translator.translate(
        [], source_lang="en", target_lang="ar", extra_context="ignored"
    ) == []


@pytest.mark.parametrize(
    "content",
    ['["one", 7]', '"not a JSON array"'],
)
def test_openai_adapter_rejects_unusable_translation_content(content: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": content}}]},
        )

    client = httpx.Client(
        transport=httpx.MockTransport(handler), base_url="https://example.test/v1"
    )
    translator = OpenAICompatibleTranslator(make_config(), client=client)

    with pytest.raises(TranslationError):
        translator.translate(["one", "two"], source_lang=None, target_lang="en")


def test_openai_adapter_readiness_does_not_contact_the_provider() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("readiness must not contact the provider")

    client = httpx.Client(
        transport=httpx.MockTransport(handler), base_url="https://example.test/v1"
    )
    translator = OpenAICompatibleTranslator(make_config(), client=client)

    assert translator.is_configured() is True


def test_stub_provider_is_a_configured_deterministic_translator() -> None:
    translator = StubTranslator()

    assert isinstance(translator, Translator)
    assert translator.is_configured() is True
    assert translator.translate(
        ["hello", "world"],
        source_lang="ja",
        target_lang="ar",
        extra_context="never rendered",
    ) == ["[ar] hello", "[ar] world"]


def test_translator_protocol_requires_both_methods() -> None:
    class MissingReadiness:
        def translate(self, texts, *, source_lang, target_lang, extra_context=None):
            return list(texts)

    assert not isinstance(MissingReadiness(), Translator)

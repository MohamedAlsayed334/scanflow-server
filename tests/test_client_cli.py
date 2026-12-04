"""Offline tests for the scanflow-translate client CLI."""

from __future__ import annotations

import io
from pathlib import Path

import httpx
import pytest
from PIL import Image

import scanflow.client_cli as client_cli
from scanflow.client_cli import main, translate_file


def _png_bytes(color: str = "white") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (32, 24), color).save(buf, format="PNG")
    return buf.getvalue()


def _make_input(tmp_path: Path, name: str = "page.png") -> Path:
    path = tmp_path / name
    path.write_bytes(_png_bytes())
    return path


def test_translate_file_uses_default_output_and_sends_token(tmp_path: Path) -> None:
    inp = _make_input(tmp_path, "comic_page.png")
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["content_type"] = request.headers.get("content-type")
        # Ensure multipart contains our fields.
        body = request.content
        seen["has_target"] = b'name="target_lang"' in body
        seen["has_source"] = b'name="source_lang"' in body
        seen["has_extra"] = b'name="extra_context"' in body
        seen["has_file"] = b'name="file"' in body
        return httpx.Response(
            200,
            content=b"\x89PNGtranslated",
            headers={
                "X-Detected-Source-Lang": "ja",
                "X-Text-Block-Count": "3",
            },
        )

    transport = httpx.MockTransport(handler)
    result = translate_file(
        input_path=inp,
        target_lang="en",
        source_lang="ja",
        extra_context="keep names consistent",
        url="http://example.test:9000/",
        token="secret-token",
        transport=transport,
    )

    expected_output = tmp_path / "comic_page_en.png"
    assert result["output"] == expected_output
    assert result["detected_source_lang"] == "ja"
    assert result["text_block_count"] == 3
    assert expected_output.read_bytes() == b"\x89PNGtranslated"
    assert seen["url"] == "http://example.test:9000/translate-image"
    assert seen["auth"] == "Bearer secret-token"
    assert seen["has_target"] is True
    assert seen["has_source"] is True
    assert seen["has_extra"] is True
    assert seen["has_file"] is True


def test_translate_file_respects_custom_output(tmp_path: Path) -> None:
    inp = _make_input(tmp_path)
    out = tmp_path / "nested" / "result.png"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"PNGDATA",
            headers={"X-Detected-Source-Lang": "en", "X-Text-Block-Count": "1"},
        )

    result = translate_file(
        input_path=inp,
        target_lang="ar",
        output_path=out,
        url="http://localhost:8000",
        transport=httpx.MockTransport(handler),
    )

    assert result["output"] == out
    assert out.read_bytes() == b"PNGDATA"


def test_translate_file_omits_auth_header_when_no_token(tmp_path: Path) -> None:
    inp = _make_input(tmp_path)
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(
            200,
            content=b"PNGDATA",
            headers={"X-Detected-Source-Lang": "zh", "X-Text-Block-Count": "0"},
        )

    translate_file(
        input_path=inp,
        target_lang="en",
        url="http://localhost:8000",
        transport=httpx.MockTransport(handler),
    )

    assert seen["auth"] is None


def test_translate_file_http_error_does_not_write_output(tmp_path: Path) -> None:
    inp = _make_input(tmp_path)
    out = tmp_path / "should_not_exist.png"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": "invalid or missing API token"})

    with pytest.raises(RuntimeError) as exc:
        translate_file(
            input_path=inp,
            target_lang="en",
            output_path=out,
            url="http://localhost:8000",
            transport=httpx.MockTransport(handler),
        )

    assert "401" in str(exc.value)
    assert "invalid or missing API token" in str(exc.value)
    assert not out.exists()


def test_translate_file_http_error_falls_back_to_text(tmp_path: Path) -> None:
    inp = _make_input(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="internal boom")

    with pytest.raises(RuntimeError) as exc:
        translate_file(
            input_path=inp,
            target_lang="en",
            url="http://localhost:8000",
            transport=httpx.MockTransport(handler),
        )

    assert "500" in str(exc.value)
    assert "internal boom" in str(exc.value)


def test_translate_file_transport_error_does_not_write_output(tmp_path: Path) -> None:
    inp = _make_input(tmp_path)
    out = tmp_path / "should_not_exist.png"

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    with pytest.raises(RuntimeError) as exc:
        translate_file(
            input_path=inp,
            target_lang="en",
            output_path=out,
            url="http://localhost:8000",
            transport=httpx.MockTransport(handler),
        )

    assert "request failed" in str(exc.value)
    assert not out.exists()


def test_translate_file_missing_input_raises_value_error(tmp_path: Path) -> None:
    missing = tmp_path / "nope.png"
    with pytest.raises(ValueError) as exc:
        translate_file(
            input_path=missing,
            target_lang="en",
            url="http://localhost:8000",
            transport=httpx.MockTransport(lambda r: httpx.Response(200)),
        )
    assert "input file not found" in str(exc.value)


def test_main_success_prints_headers_and_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    inp = _make_input(tmp_path, "page.png")
    out = tmp_path / "out.png"

    def fake_translate_file(**kwargs):
        assert kwargs["input_path"] == inp
        assert kwargs["target_lang"] == "ar"
        assert kwargs["source_lang"] == "en"
        assert kwargs["extra_context"] == "ctx"
        assert kwargs["output_path"] == out
        assert kwargs["url"] == "http://localhost:9999"
        assert kwargs["token"] == "tok"
        assert kwargs["timeout"] == 12.5
        return {"output": out, "detected_source_lang": "en", "text_block_count": 4}

    monkeypatch.setattr(client_cli, "translate_file", fake_translate_file)

    code = main(
        [
            str(inp),
            "-t",
            "ar",
            "-s",
            "en",
            "-c",
            "ctx",
            "-o",
            str(out),
            "--url",
            "http://localhost:9999",
            "--token",
            "tok",
            "--timeout",
            "12.5",
        ]
    )

    assert code == 0
    captured = capsys.readouterr()
    assert "Detected source language: en" in captured.out
    assert "Text blocks: 4" in captured.out
    assert f"Output: {out}" in captured.out


def test_main_uses_env_defaults_and_writes_default_output_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    inp = _make_input(tmp_path, "page.png")
    monkeypatch.setenv("SCANFLOW_URL", "http://env-host:8001")
    monkeypatch.setenv("API_TOKEN", "env-token")
    seen: dict[str, object] = {}

    def fake_translate_file(**kwargs):
        seen.update(kwargs)
        return {
            "output": kwargs["output_path"],
            "detected_source_lang": "ja",
            "text_block_count": 2,
        }

    monkeypatch.setattr(client_cli, "translate_file", fake_translate_file)

    code = main([str(inp), "-t", "en"])

    assert code == 0
    assert seen["url"] == "http://env-host:8001"
    assert seen["token"] == "env-token"
    assert seen["output_path"] == tmp_path / "page_en.png"
    out = capsys.readouterr().out
    assert "Detected source language: ja" in out
    assert "Text blocks: 2" in out


def test_main_token_flag_overrides_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    inp = _make_input(tmp_path, "page.png")
    monkeypatch.setenv("API_TOKEN", "env-token")
    seen: dict[str, object] = {}

    def fake_translate_file(**kwargs):
        seen.update(kwargs)
        return {
            "output": kwargs["output_path"],
            "detected_source_lang": "en",
            "text_block_count": 1,
        }

    monkeypatch.setattr(client_cli, "translate_file", fake_translate_file)

    code = main([str(inp), "-t", "en", "--token", "cli-token"])

    assert code == 0
    assert seen["token"] == "cli-token"


def test_main_loads_env_file_before_resolving_defaults(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    inp = _make_input(tmp_path, "page.png")
    env_file = tmp_path / ".env"
    env_file.write_text(
        "SCANFLOW_URL=http://from-env-file:7000\nAPI_TOKEN=file-token\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("SCANFLOW_URL", raising=False)
    monkeypatch.delenv("API_TOKEN", raising=False)
    seen: dict[str, object] = {}

    def fake_translate_file(**kwargs):
        seen.update(kwargs)
        return {
            "output": kwargs["output_path"],
            "detected_source_lang": "en",
            "text_block_count": 1,
        }

    monkeypatch.setattr(client_cli, "translate_file", fake_translate_file)

    code = main([str(inp), "-t", "ar", "--env-file", str(env_file)])

    assert code == 0
    assert seen["url"] == "http://from-env-file:7000"
    assert seen["token"] == "file-token"


def test_main_missing_input_returns_nonzero_and_prints_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    missing = tmp_path / "missing.png"
    code = main([str(missing), "-t", "en"])
    assert code == 2
    err = capsys.readouterr().err
    assert "input file not found" in err


def test_main_http_error_returns_nonzero_and_no_partial_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    inp = _make_input(tmp_path, "page.png")
    out = tmp_path / "page_en.png"

    def fake_translate_file(**kwargs):
        # simulate translate_file behavior: it raises and does not write
        raise RuntimeError("server error 422: no Text blocks detected on the Page")

    monkeypatch.setattr(client_cli, "translate_file", fake_translate_file)

    code = main([str(inp), "-t", "en", "-o", str(out)])

    assert code == 1
    err = capsys.readouterr().err
    assert "422" in err
    assert "no Text blocks detected" in err
    assert not out.exists()


def test_main_missing_env_file_returns_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    inp = _make_input(tmp_path, "page.png")
    missing_env = tmp_path / "nope.env"
    code = main([str(inp), "-t", "en", "--env-file", str(missing_env)])
    assert code == 2
    err = capsys.readouterr().err
    assert "env file not found" in err

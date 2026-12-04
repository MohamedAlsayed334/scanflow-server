"""Offline tests for .env loading and the friendly scanflow-server CLI."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

import scanflow.main as main_module
from scanflow.config import load_env_file
from scanflow.main import main


def record_uvicorn_run(monkeypatch: pytest.MonkeyPatch) -> list[tuple[tuple, dict]]:
    calls: list[tuple[tuple, dict]] = []

    def fake_run(*args, **kwargs) -> None:
        calls.append((args, kwargs))

    monkeypatch.setattr(main_module.uvicorn, "run", fake_run)
    return calls


def test_load_env_file_parses_quotes_comments_and_export(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# comment\n"
        "\n"
        "PLAIN=value\n"
        'export DOUBLE="quoted value"\n'
        "SINGLE='single value'\n"
        "EMPTY=\n"
        "NO_EQUALS\n",
        encoding="utf-8",
    )
    keys = ("PLAIN", "DOUBLE", "SINGLE", "EMPTY")
    for key in keys:
        monkeypatch.delenv(key, raising=False)

    loaded_path = load_env_file(env_file)

    assert loaded_path == env_file
    assert os.environ["PLAIN"] == "value"
    assert os.environ["DOUBLE"] == "quoted value"
    assert os.environ["SINGLE"] == "single value"
    assert os.environ["EMPTY"] == ""


def test_load_env_file_keeps_explicit_environment_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("SCANFLOW_TEST_VALUE=from-file\n", encoding="utf-8")
    monkeypatch.setenv("SCANFLOW_TEST_VALUE", "explicit")

    load_env_file(env_file)

    assert os.environ["SCANFLOW_TEST_VALUE"] == "explicit"


def test_load_env_file_raises_for_missing_explicit_path(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_env_file(tmp_path / "missing.env")


def test_load_env_file_returns_none_without_a_default_dotenv(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)

    assert load_env_file() is None


def test_load_env_file_finds_a_default_dotenv(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SCANFLOW_TEST_VALUE", raising=False)
    (tmp_path / ".env").write_text("SCANFLOW_TEST_VALUE=from-default-file\n", encoding="utf-8")

    loaded_path = load_env_file()

    assert loaded_path == Path(".env")
    assert os.environ["SCANFLOW_TEST_VALUE"] == "from-default-file"


def test_main_uses_host_and_port_flags(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("HOST", raising=False)
    monkeypatch.delenv("PORT", raising=False)
    calls = record_uvicorn_run(monkeypatch)

    main(["--host", "0.0.0.0", "--port", "9100"])

    assert len(calls) == 1
    _args, kwargs = calls[0]
    assert kwargs["host"] == "0.0.0.0"
    assert kwargs["port"] == 9100
    assert "reload" not in kwargs


def test_main_defaults_to_environment_host_and_port(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOST", "192.0.2.10")
    monkeypatch.setenv("PORT", "9200")
    calls = record_uvicorn_run(monkeypatch)

    main([])

    _args, kwargs = calls[0]
    assert kwargs["host"] == "192.0.2.10"
    assert kwargs["port"] == 9200


def test_main_falls_back_to_loopback_and_8000(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("HOST", raising=False)
    monkeypatch.delenv("PORT", raising=False)
    calls = record_uvicorn_run(monkeypatch)

    main([])

    _args, kwargs = calls[0]
    assert kwargs["host"] == "127.0.0.1"
    assert kwargs["port"] == 8000


def test_main_loads_env_file_before_resolving_defaults(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("HOST", raising=False)
    monkeypatch.delenv("PORT", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    env_file = tmp_path / "custom.env"
    env_file.write_text(
        'export HOST="198.51.100.7"\nPORT=9300\nOPENAI_MODEL=from-env-file\n',
        encoding="utf-8",
    )
    calls = record_uvicorn_run(monkeypatch)

    main(["--env-file", str(env_file)])

    args, kwargs = calls[0]
    assert kwargs["host"] == "198.51.100.7"
    assert kwargs["port"] == 9300
    assert args[0].state.config.openai_model == "from-env-file"


def test_main_stub_flag_selects_the_offline_translator(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TRANSLATOR_PROVIDER", raising=False)
    calls = record_uvicorn_run(monkeypatch)

    main(["--stub", "--port", "9400"])

    args, _kwargs = calls[0]
    assert args[0].state.config.translator_provider == main_module.STUB_TRANSLATOR
    assert os.environ["TRANSLATOR_PROVIDER"] == main_module.STUB_TRANSLATOR


def test_main_reload_uses_the_app_import_string(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("HOST", raising=False)
    monkeypatch.delenv("PORT", raising=False)
    calls = record_uvicorn_run(monkeypatch)

    main(["--reload", "--host", "127.0.0.2", "--port", "9500"])

    args, kwargs = calls[0]
    assert args[0] == "scanflow.app:app"
    assert kwargs["host"] == "127.0.0.2"
    assert kwargs["port"] == 9500
    assert kwargs["reload"] is True


def test_main_check_exits_zero_when_stub_provider_is_ready(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MODEL_DIR", str(tmp_path / "models"))
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    with pytest.raises(SystemExit) as exc:
        main(["--stub", "--check"])

    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "scanflow-server preflight check" in out
    assert "[OK] Python" in out
    assert "[OK] QT_QPA_PLATFORM" in out
    assert "MODEL_DIR" in out
    assert "[OK] Translator" in out
    assert "Result: READY" in out


def test_main_check_exits_one_when_provider_is_unconfigured(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MODEL_DIR", str(tmp_path / "models"))
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("TRANSLATOR_PROVIDER", raising=False)

    with pytest.raises(SystemExit) as exc:
        main(["--check"])

    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "[FAIL] Translator" in out
    assert "Result: NOT READY" in out


def test_main_check_honors_env_file_and_stub_before_checking(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MODEL_DIR", str(tmp_path / "models"))
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("TRANSLATOR_PROVIDER", raising=False)
    env_file = tmp_path / "check.env"
    # env file points at default provider (unconfigured) but --stub should win
    env_file.write_text(
        "TRANSLATOR_PROVIDER=scanflow.translation.openai_adapter.OpenAICompatibleTranslator\n",
        encoding="utf-8",
    )

    with pytest.raises(SystemExit) as exc:
        main(["--env-file", str(env_file), "--stub", "--check"])

    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "[OK] Translator" in out
    assert "StubTranslator" in out

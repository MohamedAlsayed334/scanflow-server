"""Dynamic MODEL_DIR resolution for downloaded model assets."""

from __future__ import annotations

import os

from scanflow.utils.download import (
    ModelDownloader,
    ModelID,
    ModelSpec,
    _resolve_save_dir,
)

# Captured before the autouse conftest fixture replaces the downloader methods.
_ORIGINAL_FILE_PATHS = ModelDownloader.file_paths


def test_model_downloader_resolves_model_dir_at_call_time(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(ModelDownloader, "get", lambda *args, **kwargs: None)
    monkeypatch.setattr(ModelDownloader, "file_paths", _ORIGINAL_FILE_PATHS)

    first_dir = tmp_path / "first"
    second_dir = tmp_path / "second"

    monkeypatch.setenv("MODEL_DIR", str(first_dir))
    first_paths = ModelDownloader.file_paths(ModelID.LAMA_ONNX)
    first_legacy = ModelDownloader.registry[ModelID.LAMA_ONNX].as_legacy_dict()

    monkeypatch.setenv("MODEL_DIR", str(second_dir))
    second_paths = ModelDownloader.file_paths(ModelID.LAMA_ONNX)

    expected_name = "lama-manga-dynamic.onnx"
    assert first_paths == [os.path.join(str(first_dir), "inpainting", expected_name)]
    assert second_paths == [os.path.join(str(second_dir), "inpainting", expected_name)]
    assert first_legacy["save_dir"] == os.path.join(str(first_dir), "inpainting")


def test_resolve_save_dir_keeps_absolute_custom_paths() -> None:
    custom = ModelSpec(
        id=ModelID.LAMA_ONNX,
        url="https://example.test/",
        files=["custom.onnx"],
        sha256=[None],
        save_dir="/opt/custom-models",
    )

    assert _resolve_save_dir(custom) == "/opt/custom-models"

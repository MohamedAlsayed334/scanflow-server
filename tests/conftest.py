"""Keep the automated suite offline by forbidding real model-file access."""

from __future__ import annotations

import pytest

from scanflow.utils.download import ModelDownloader


@pytest.fixture(autouse=True)
def forbid_real_model_files(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail a test that tries to resolve or download ONNX weights.

    Model-bearing stages must be stubbed at their session boundary; the manual
    checklist in ``docs/manual-verification.md`` is the only place real weights
    are used.
    """

    def forbidden(*args: object, **kwargs: object) -> object:
        raise AssertionError(
            "automated tests must stub model sessions; real weights are not allowed"
        )

    for method in (
        "get",
        "ensure",
        "file_paths",
        "primary_path",
        "get_file_path",
        "file_path_map",
        "is_downloaded",
    ):
        monkeypatch.setattr(ModelDownloader, method, forbidden)

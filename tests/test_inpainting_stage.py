from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Callable

import numpy as np
import pytest

from scanflow.pipeline.inpainting_stage import erase_original_text
from scanflow.utils.textblock import TextBlock


class StubOnnxSession:
    """Offline stand-in for the LaMa ONNX session."""

    def __init__(self, error: Exception | None = None) -> None:
        self.providers: list[str] | None = None
        self.mask_inputs: list[np.ndarray] = []
        self.closed = False
        self.error = error

    def get_inputs(self) -> list[SimpleNamespace]:
        return [SimpleNamespace(name="image"), SimpleNamespace(name="mask")]

    def run(self, _output_names: Any, feeds: dict[str, np.ndarray]) -> list[np.ndarray]:
        image = next(value for key, value in feeds.items() if key == "image")
        mask = next(value for key, value in feeds.items() if key == "mask")
        self.mask_inputs.append(mask.copy())
        if self.error is not None:
            raise self.error
        result = image.copy()
        result[0, :, mask[0, 0] > 0] = 128.0 / 255.0
        return [result]

    def close(self) -> None:
        self.closed = True


def stub_session_factory(session: StubOnnxSession) -> Callable[..., StubOnnxSession]:
    def factory(model_path: str, *, providers: list[str]) -> StubOnnxSession:
        assert model_path.endswith("lama-manga-dynamic.onnx")
        session.providers = providers
        return session

    return factory


def make_page() -> np.ndarray:
    page = np.full((96, 128, 3), 255, dtype=np.uint8)
    for x in (20, 32, 66, 100):
        page[20:28, x : x + 6] = 0
    return page


def make_block(**overrides: object) -> TextBlock:
    values = dict(
        text_bbox=np.array([12, 14, 52, 36]),
        text="Hello",
        translation="مرحبا",
    )
    values.update(overrides)
    return TextBlock(**values)


def test_stage_passes_a_mask_covering_the_text_block_to_lama() -> None:
    session = StubOnnxSession()
    page = make_page()

    erase_original_text(
        page,
        [make_block()],
        session_factory=stub_session_factory(session),
    )

    assert session.mask_inputs
    mask = session.mask_inputs[0][0, 0]
    assert mask[24, 23] > 0
    assert mask[5, 5] == 0


def test_stage_excludes_text_blocks_without_text_or_translation() -> None:
    session = StubOnnxSession()
    page = make_page()
    blocks = [
        make_block(text_bbox=np.array([12, 14, 52, 36])),
        make_block(
            text_bbox=np.array([60, 14, 92, 36]),
            text="Ignored",
            translation="   ",
        ),
        make_block(
            text_bbox=np.array([94, 14, 124, 36]),
            text="",
            translation="Ignored",
        ),
    ]

    cleaned = erase_original_text(
        page,
        blocks,
        session_factory=stub_session_factory(session),
    )

    mask = session.mask_inputs[0][0, 0]
    assert mask[24, 23] > 0
    assert mask[24, 69] == 0
    assert mask[24, 103] == 0
    assert cleaned[24, 23, 0] == 128
    assert cleaned[24, 69, 0] == 0


def test_stage_closes_the_lama_session_before_returning() -> None:
    session = StubOnnxSession()

    cleaned = erase_original_text(
        make_page(),
        [make_block()],
        session_factory=stub_session_factory(session),
    )

    assert session.closed is True
    assert cleaned.shape == make_page().shape


def test_stage_runs_lama_on_cpu_only() -> None:
    session = StubOnnxSession()

    erase_original_text(
        make_page(),
        [make_block()],
        session_factory=stub_session_factory(session),
    )

    assert session.providers == ["CPUExecutionProvider"]


def test_stage_releases_lama_even_when_inference_fails() -> None:
    session = StubOnnxSession(error=RuntimeError("stub inference failure"))

    with pytest.raises(RuntimeError, match="stub inference failure"):
        erase_original_text(
            make_page(),
            [make_block()],
            session_factory=stub_session_factory(session),
        )

    assert session.closed is True


def test_stage_does_not_load_lama_without_renderable_text_blocks() -> None:
    def fail_if_called(model_path: str, *, providers: list[str]) -> Any:
        raise AssertionError("LaMa must not load when no Text block is renderable")

    page = make_page()
    blocks = [
        make_block(text="", translation="Translated"),
        make_block(text="Original", translation=""),
    ]

    cleaned = erase_original_text(page, blocks, session_factory=fail_if_called)

    np.testing.assert_array_equal(cleaned, page)


def test_aot_forward_pads_non_modulo_8_after_max_size_resize() -> None:
    from scanflow.inpainting.aot import AOT
    from scanflow.inpainting.schema import Config as InpaintConfig

    seen_shapes: list[tuple[int, ...]] = []

    class ShapeCheckingSession:
        def get_inputs(self) -> list[SimpleNamespace]:
            return [SimpleNamespace(name="image"), SimpleNamespace(name="mask")]

        def run(self, _outputs: Any, feeds: dict[str, np.ndarray]) -> list[np.ndarray]:
            img = feeds["image"]
            seen_shapes.append(tuple(img.shape))
            assert img.shape[2] % 8 == 0
            assert img.shape[3] % 8 == 0
            return [img.copy()]

    aot = AOT("cpu", session=ShapeCheckingSession())
    # 1600x1136 resizes to 1024x727 (727 is not divisible by 8).
    page = np.full((1600, 1136, 3), 240, dtype=np.uint8)
    mask = np.zeros((1600, 1136), dtype=np.uint8)
    mask[200:300, 200:320] = 255

    out = aot.forward(page, mask, InpaintConfig())

    assert seen_shapes == [(1, 3, 1024, 728)]
    assert out.shape == (1600, 1136, 3)


def test_inpainting_handler_preserves_small_stroke_residuals_and_skips_striped_fast_fill() -> None:
    from scanflow.inpainting.handler import InpaintingHandler

    handler = InpaintingHandler(model_name="aot")
    mask = np.zeros((100, 100), dtype=np.uint8)
    # 8x8 = 64 px leftover glyph stroke: must NOT be dropped (was <= 256).
    mask[20:28, 20:28] = 255
    # 2x2 = 4 px tiny dust speck: may be pruned.
    mask[80:82, 80:82] = 255

    pruned, dropped = handler._drop_tiny_residual_components(mask)

    assert np.all(pruned[20:28, 20:28] == 255)
    assert not np.any(pruned[80:82, 80:82])
    assert dropped == 4

    # Striped background should fail uniform fast-fill color estimation.
    crop = np.full((80, 120, 3), 240, dtype=np.uint8)
    for y in range(0, 80, 8):
        crop[y : y + 4, :] = (120, 150, 190)
    masked = np.zeros((80, 120), dtype=bool)
    masked[30:50, 40:80] = True
    bg = ~masked
    color, reason = handler._estimate_fast_fill_color(crop, masked, bg)
    assert color is None
    assert "coverage" in reason or "spread" in reason

"""Main-thread Qt render helper for off-main-thread rendering calls.

PySide6 requires ``QApplication``, ``QGraphicsScene``, and ``QPixmap`` to be
created and painted on the thread that owns the Qt application instance.
When ``render_translation()`` is invoked from a pipeline worker thread,
``compositor.py`` keeps a single persistent subprocess running this module so Qt
always owns the process main thread without paying Python/Qt startup per page.
"""

from __future__ import annotations

import argparse
import json
import os
import struct
import sys
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np

from scanflow.utils.textblock import TextBlock


_LEN_STRUCT = struct.Struct("!I")


def _read_exact(stream, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            raise EOFError("unexpected EOF on render IPC stream")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def read_frame(stream) -> tuple[dict[str, Any], bytes] | None:
    """Read one ``[header_len][json_header][binary_payload]`` frame, or None on clean EOF."""
    header_len_bytes = stream.read(_LEN_STRUCT.size)
    if not header_len_bytes:
        return None
    if len(header_len_bytes) < _LEN_STRUCT.size:
        header_len_bytes += _read_exact(stream, _LEN_STRUCT.size - len(header_len_bytes))
    (header_len,) = _LEN_STRUCT.unpack(header_len_bytes)
    header = json.loads(_read_exact(stream, header_len).decode("utf-8"))
    payload_len = int(header.get("payload_len", 0))
    payload = _read_exact(stream, payload_len) if payload_len > 0 else b""
    return header, payload


def write_frame(stream, header: dict[str, Any], payload: bytes = b"") -> None:
    """Write one ``[header_len][json_header][binary_payload]`` frame."""
    header_with_len = dict(header)
    header_with_len["payload_len"] = len(payload)
    header_bytes = json.dumps(header_with_len, ensure_ascii=False).encode("utf-8")
    stream.write(_LEN_STRUCT.pack(len(header_bytes)))
    stream.write(header_bytes)
    if payload:
        stream.write(payload)
    stream.flush()


def serialize_block(block: TextBlock) -> dict[str, Any]:
    """Serialize the fields of ``TextBlock`` needed by ``render_translation``."""
    bubble = getattr(block, "bubble_xyxy", None)
    font_color = getattr(block, "font_color", None)
    return {
        "xyxy": [float(v) for v in block.xyxy],
        "text": getattr(block, "text", "") or "",
        "translation": getattr(block, "translation", "") or "",
        "text_class": getattr(block, "text_class", "text_free") or "text_free",
        "bubble_xyxy": [float(v) for v in bubble[:4]] if bubble is not None else None,
        "direction": getattr(block, "direction", "horizontal") or "horizontal",
        "source_lang": getattr(block, "source_lang", "") or "",
        "angle": float(getattr(block, "angle", 0.0) or 0.0),
        "font_color": [int(v) for v in font_color[:3]] if font_color else None,
    }


def deserialize_block(data: dict[str, Any]) -> TextBlock:
    """Reconstruct a ``TextBlock`` from its serialized dict."""
    bubble = data.get("bubble_xyxy")
    font_color = data.get("font_color")
    blk = TextBlock(
        text_bbox=np.asarray(data["xyxy"], dtype=np.float32),
        bubble_bbox=np.asarray(bubble, dtype=np.float32) if bubble is not None else None,
        text=data.get("text", ""),
        translation=data.get("translation", ""),
        text_class=data.get("text_class", "text_free"),
        source_lang=data.get("source_lang", ""),
        angle=float(data.get("angle", 0.0) or 0.0),
        font_color=tuple(int(v) for v in font_color[:3]) if font_color else (),
    )
    blk.direction = data.get("direction", "horizontal")
    return blk


def _handle_request(header: dict[str, Any], payload: bytes) -> tuple[dict[str, Any], bytes]:
    from scanflow.rendering.compositor import (
        _custom_fonts_model_dir,
        _forced_layout_target,
        _render_translation_in_process,
    )

    height, width, channels = (int(v) for v in header["shape"])
    page_rgb = np.frombuffer(payload, dtype=np.uint8).reshape((height, width, channels)).copy()
    blocks = [deserialize_block(item) for item in header["blocks"]]
    kwargs = dict(header["kwargs"])

    forced_target = header.get("forced_layout_target")
    token = _forced_layout_target.set(forced_target) if forced_target else None
    custom_dir = header.get("custom_fonts_model_dir")
    custom_token = _custom_fonts_model_dir.set(custom_dir) if custom_dir else None
    try:
        rendered = _render_translation_in_process(page_rgb, blocks, **kwargs)
    finally:
        if custom_token is not None:
            _custom_fonts_model_dir.reset(custom_token)
        if token is not None:
            _forced_layout_target.reset(token)

    return (
        {
            "ok": True,
            "font_family": rendered.font_family,
            "text_blocks": [
                {
                    "text": tb.text,
                    "font_size": float(tb.font_size),
                    "xyxy": list(tb.xyxy),
                    "rotation": float(tb.rotation),
                    "vertical": bool(tb.vertical),
                    "direction": int(tb.direction.value),
                }
                for tb in rendered.text_blocks
            ],
        },
        rendered.png_bytes,
    )


def run_worker_loop() -> int:
    """Serve render requests synchronously on the process main thread until EOF."""
    from scanflow.rendering.compositor import _ensure_qapplication

    _ensure_qapplication()
    stdin_buf = sys.stdin.buffer
    stdout_buf = sys.stdout.buffer

    while True:
        frame = read_frame(stdin_buf)
        if frame is None:
            return 0
        header, payload = frame
        try:
            resp_header, resp_payload = _handle_request(header, payload)
        except Exception as exc:
            resp_header = {
                "ok": False,
                "error_type": type(exc).__name__,
                "error": str(exc),
            }
            resp_payload = b""
        write_frame(stdout_buf, resp_header, resp_payload)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Main-thread Qt rendering helper.")
    parser.add_argument(
        "--worker",
        action="store_true",
        help="Run as a persistent binary-framed render worker on stdin/stdout.",
    )
    args = parser.parse_args(argv)
    if args.worker:
        return run_worker_loop()
    return run_worker_loop()


if __name__ == "__main__":
    raise SystemExit(main())

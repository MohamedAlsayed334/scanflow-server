from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

import httpx

from .config import load_env_file
from .languages import SUPPORTED_SOURCE_LANGS, SUPPORTED_TARGET_LANGS


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scanflow-translate",
        description="Send a Page image to a scanflow-server and save the translated PNG.",
    )
    parser.add_argument(
        "input_path",
        type=Path,
        help="Path to the Page image to translate (PNG, JPEG, or WebP).",
    )
    parser.add_argument(
        "--target-lang",
        "-t",
        required=True,
        choices=sorted(SUPPORTED_TARGET_LANGS),
        help="Target language for the rendered translation.",
    )
    parser.add_argument(
        "--source-lang",
        "-s",
        choices=sorted(SUPPORTED_SOURCE_LANGS),
        default=None,
        help="Source language of the Page. Omit to auto-detect.",
    )
    parser.add_argument(
        "--extra-context",
        "-c",
        default=None,
        help="Optional context hint passed to the translator (not rendered).",
    )
    parser.add_argument(
        "--inpaint-model",
        choices=["aot", "lama"],
        default=None,
        help="Inpainting model ('aot' for low RAM or 'lama'). Uses server default if omitted.",
    )
    parser.add_argument(
        "--font-family",
        default=None,
        help="Optional font family (e.g. 'Noto Naskh Arabic', 'Cairo', 'Noto Sans', or 'auto').",
    )
    parser.add_argument(
        "--output",
        "-o",
        type=Path,
        default=None,
        help=(
            "Where to write the translated PNG. "
            "Default: <input_stem>_<target_lang>.png in the input's directory."
        ),
    )
    parser.add_argument(
        "--url",
        default=None,
        help=(
            "Base URL of the scanflow-server "
            "(default: SCANFLOW_URL env var or http://127.0.0.1:8000)."
        ),
    )
    parser.add_argument(
        "--token",
        default=None,
        help="API token for the server (default: API_TOKEN env var).",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=None,
        help="Optional .env file to load before resolving --url/--token defaults.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=180.0,
        help="HTTP timeout in seconds (default: 180).",
    )
    return parser


def _default_output_path(input_path: Path, target_lang: str) -> Path:
    return input_path.with_name(f"{input_path.stem}_{target_lang}.png")


def _error_detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except (ValueError, json.JSONDecodeError):
        payload = None
    if isinstance(payload, dict) and "detail" in payload:
        detail = payload["detail"]
        if isinstance(detail, str):
            return detail
        return json.dumps(detail, ensure_ascii=False)
    text = response.text.strip()
    return text or f"HTTP {response.status_code}"


def translate_file(
    *,
    input_path: Path,
    target_lang: str,
    source_lang: str | None = None,
    extra_context: str | None = None,
    output_path: Path | None = None,
    url: str = "http://127.0.0.1:8000",
    token: str | None = None,
    timeout: float = 180.0,
    inpaint_model: str | None = None,
    font_family: str | None = None,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, str | int | Path]:
    """Send a Page to the server and write the translated PNG.

    Returns a small metadata dict on success. Raises ValueError for missing
    inputs and RuntimeError for HTTP/transport failures. No partial output file
    is written on failure.
    """
    if not input_path.exists() or not input_path.is_file():
        raise ValueError(f"input file not found: {input_path}")

    resolved_output = output_path or _default_output_path(input_path, target_lang)
    endpoint = url.rstrip("/") + "/translate-image"

    headers: dict[str, str] = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    data: dict[str, str] = {"target_lang": target_lang}
    if source_lang is not None:
        data["source_lang"] = source_lang
    if extra_context is not None:
        data["extra_context"] = extra_context
    if inpaint_model is not None:
        data["inpaint_model"] = inpaint_model
    if font_family is not None:
        data["font_family"] = font_family

    with input_path.open("rb") as fh:
        files = {"file": (input_path.name, fh, "application/octet-stream")}
        try:
            with httpx.Client(timeout=timeout, transport=transport) as client:
                response = client.post(endpoint, headers=headers, data=data, files=files)
        except httpx.HTTPError as exc:
            raise RuntimeError(f"request failed: {exc}") from exc

    if response.status_code >= 400:
        detail = _error_detail(response)
        raise RuntimeError(f"server error {response.status_code}: {detail}")

    resolved_output.parent.mkdir(parents=True, exist_ok=True)
    # Write atomically-ish: write bytes only after a successful response.
    resolved_output.write_bytes(response.content)

    detected = response.headers.get("X-Detected-Source-Lang", "")
    count_raw = response.headers.get("X-Text-Block-Count", "")
    try:
        count: int | str = int(count_raw) if count_raw != "" else ""
    except ValueError:
        count = count_raw

    return {
        "output": resolved_output,
        "detected_source_lang": detected,
        "text_block_count": count,
    }


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    # Load .env before resolving env-derived defaults.
    try:
        load_env_file(args.env_file)
    except FileNotFoundError as exc:
        print(f"error: env file not found: {exc}", file=sys.stderr)
        return 2

    url = args.url or os.environ.get("SCANFLOW_URL") or "http://127.0.0.1:8000"
    token = args.token if args.token is not None else (os.environ.get("API_TOKEN") or None)
    output_path = args.output or _default_output_path(args.input_path, args.target_lang)

    try:
        result = translate_file(
            input_path=args.input_path,
            target_lang=args.target_lang,
            source_lang=args.source_lang,
            extra_context=args.extra_context,
            output_path=output_path,
            url=url,
            token=token,
            timeout=args.timeout,
            inpaint_model=args.inpaint_model,
            font_family=args.font_family,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(f"Detected source language: {result['detected_source_lang']}")
    print(f"Text blocks: {result['text_block_count']}")
    print(f"Output: {result['output']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

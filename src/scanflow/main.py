from __future__ import annotations

import argparse
import os
from collections.abc import Sequence
from pathlib import Path

import uvicorn

from .app import create_app
from .config import Config, load_env_file

STUB_TRANSLATOR = "scanflow.translation.stub.StubTranslator"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scanflow-server",
        description="Run the scanflow-server HTTP API for Page translation.",
    )
    parser.add_argument(
        "--host",
        default=None,
        help="Bind host (default: HOST environment variable or 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Bind port (default: PORT environment variable or 8000).",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=None,
        help="Optional .env file to load before building the app configuration.",
    )
    parser.add_argument(
        "--stub",
        action="store_true",
        help="Use the offline StubTranslator instead of an OpenAI-compatible provider.",
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="Run with uvicorn's auto-reloader (scanflow.app:app import string).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help=(
            "Run pre-flight diagnostics (Python, QT_QPA_PLATFORM, MODEL_DIR, fonts, "
            "translator readiness) and exit 0 if ready or 1 if not ready."
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    args = _build_parser().parse_args(argv)
    load_env_file(args.env_file)

    if args.stub:
        os.environ["TRANSLATOR_PROVIDER"] = STUB_TRANSLATOR

    if args.check:
        from .preflight import format_report, is_ready, run_preflight

        config = Config.from_env()
        results = run_preflight(config)
        print(format_report(results))
        raise SystemExit(0 if is_ready(results) else 1)

    host = args.host or os.environ.get("HOST") or "127.0.0.1"
    port = args.port if args.port is not None else int(os.environ.get("PORT") or "8000")

    if args.reload:
        uvicorn.run("scanflow.app:app", host=host, port=port, reload=True)
    else:
        uvicorn.run(create_app(Config.from_env()), host=host, port=port)


if __name__ == "__main__":
    main()

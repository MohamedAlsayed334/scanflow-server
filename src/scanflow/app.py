from __future__ import annotations

from contextlib import suppress

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from .config import Config
from .translation import load_translator


def _provider_is_configured(config: Config) -> bool:
    """Ask the configured provider whether it can translate.

    A health probe must report unconfigured (503), never a 500 stack trace,
    so any provider load, readiness or cleanup failure counts as not ready.
    """
    translator = None
    try:
        translator = load_translator(config)
        return translator.is_configured()
    except Exception:
        return False
    finally:
        if translator is not None:
            with suppress(Exception):
                close = getattr(translator, "close", None)
                if callable(close):
                    close()


def create_app(config: Config | None = None) -> FastAPI:
    """Build the FastAPI application; the heavy pipeline is added in later tickets."""
    settings = config or Config.from_env()
    app = FastAPI(title="scanflow-server", version="0.1.0")
    app.state.config = settings

    @app.get("/health")
    def health() -> JSONResponse:
        configured = _provider_is_configured(settings)
        body = {
            "status": "ok" if configured else "unavailable",
            "models": "not_loaded",
            "provider": "configured" if configured else "unconfigured",
        }
        return JSONResponse(body, status_code=200 if configured else 503)

    return app


app = create_app()

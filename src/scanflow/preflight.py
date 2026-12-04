from __future__ import annotations

import os
import platform
import shutil
import subprocess
from dataclasses import dataclass
from .config import Config
from .rendering.fonts import FONT_CATALOG
from .translation import load_translator
from .utils.paths import get_model_path, get_models_dir

REQUIRED_FONTS = ("Noto Sans", "Noto Naskh Arabic")


@dataclass(frozen=True)
class CheckResult:
    status: str  # OK, WARN, FAIL
    label: str
    detail: str


def _status_ok(label: str, detail: str) -> CheckResult:
    return CheckResult("OK", label, detail)


def _status_warn(label: str, detail: str) -> CheckResult:
    return CheckResult("WARN", label, detail)


def _status_fail(label: str, detail: str) -> CheckResult:
    return CheckResult("FAIL", label, detail)


def check_python() -> CheckResult:
    version = platform.python_version()
    major, minor = platform.python_version_tuple()[:2]
    if (int(major), int(minor)) >= (3, 12):
        return _status_ok("Python", f"{version} (>= 3.12)")
    return _status_fail("Python", f"{version} (requires >= 3.12)")


def check_qt_platform() -> CheckResult:
    value = os.environ.get("QT_QPA_PLATFORM", "offscreen")
    if value == "offscreen":
        return _status_ok("QT_QPA_PLATFORM", f"{value!r}")
    return _status_warn(
        "QT_QPA_PLATFORM",
        f"{value!r} (recommended: 'offscreen' for headless servers)",
    )


def check_model_dir() -> CheckResult:
    model_dir = get_models_dir()
    resolved = model_dir.expanduser().resolve()
    if model_dir.exists():
        if model_dir.is_dir():
            writable = os.access(model_dir, os.W_OK)
            if writable:
                return _status_ok("MODEL_DIR", f"{resolved} (exists, writable)")
            return _status_fail("MODEL_DIR", f"{resolved} (exists but not writable)")
        return _status_fail("MODEL_DIR", f"{resolved} (exists but is not a directory)")

    parent = model_dir.parent
    # Walk up to find an existing ancestor to assess writability.
    probe = parent
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    if probe.exists() and os.access(probe, os.W_OK):
        return _status_ok(
            "MODEL_DIR",
            f"{resolved} (missing; parent {probe.resolve()} is writable, will be created on first download)",
        )
    return _status_fail(
        "MODEL_DIR",
        f"{resolved} (missing and no writable parent found at {probe})",
    )


def _fc_list_has_font(font_name: str) -> bool | None:
    """Return True/False if fc-list can answer, or None if fc-list is unavailable."""
    fc_list = shutil.which("fc-list")
    if not fc_list:
        return None
    try:
        result = subprocess.run(
            [fc_list, ":", "family"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    # fc-list outputs family names; match case-insensitively as a substring.
    haystack = result.stdout.lower()
    return font_name.lower() in haystack


def _qt_font_families() -> set[str] | None:
    """Return font families from QFontDatabase, or None if unavailable."""
    try:
        from PySide6.QtGui import QFontDatabase
        from PySide6.QtWidgets import QApplication
    except Exception:
        return None

    try:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        # Use QApplication (not QGuiApplication) so any later QGraphicsScene
        # in the same process shares a widget-capable Qt application.
        _app = QApplication.instance() or QApplication([])
        return set(QFontDatabase.families())
    except Exception:
        return None


def check_fonts() -> list[CheckResult]:
    results: list[CheckResult] = []
    fc_list_available = shutil.which("fc-list") is not None
    qt_families: set[str] | None = None

    for font in REQUIRED_FONTS:
        found_fc = _fc_list_has_font(font) if fc_list_available else None
        found_qt = None
        if found_fc is None:
            if qt_families is None:
                qt_families = _qt_font_families()
            if qt_families is not None:
                lower = {f.lower() for f in qt_families}
                found_qt = font.lower() in lower

        spec = FONT_CATALOG.get(font)
        cached_font = bool(spec and get_model_path("fonts", spec.filename).exists())
        if cached_font or found_fc is True or found_qt is True:
            source = (
                "cached in MODEL_DIR/fonts"
                if cached_font
                else ("fc-list" if found_fc is True else "Qt font database")
            )
            results.append(_status_ok(f"Font '{font}'", f"found ({source})"))
        elif found_fc is False or found_qt is False:
            via = " via fc-list" if found_fc is False else ""
            results.append(
                _status_warn(
                    f"Font '{font}'",
                    f"not found{via}; will auto-download into MODEL_DIR/fonts on first render (or install fonts-noto-core)",
                )
            )
        else:
            results.append(
                _status_warn(
                    f"Font '{font}'",
                    "could not verify (fc-list unavailable and Qt font database unavailable)",
                )
            )
    return results


def check_translator(config: Config) -> CheckResult:
    translator = None
    try:
        translator = load_translator(config)
    except Exception as exc:
        return _status_fail(
            "Translator",
            f"could not load provider {config.translator_provider!r}: {exc}",
        )

    try:
        configured = translator.is_configured()
    except Exception as exc:
        return _status_fail(
            "Translator",
            f"provider {config.translator_provider!r} readiness check failed: {exc}",
        )
    finally:
        if translator is not None:
            close = getattr(translator, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass

    if configured:
        return _status_ok("Translator", f"configured ({config.translator_provider})")
    return _status_fail(
        "Translator",
        f"not configured ({config.translator_provider}); check provider settings / API key",
    )


def run_preflight(config: Config) -> list[CheckResult]:
    results: list[CheckResult] = [
        check_python(),
        check_qt_platform(),
        check_model_dir(),
    ]
    results.extend(check_fonts())
    results.append(check_translator(config))
    return results


def format_report(results: list[CheckResult]) -> str:
    lines = ["scanflow-server preflight check", ""]
    width = max((len(r.label) for r in results), default=10)
    for r in results:
        lines.append(f"[{r.status}] {r.label.ljust(width)}  {r.detail}")
    lines.append("")
    has_fail = any(r.status == "FAIL" for r in results)
    has_warn = any(r.status == "WARN" for r in results)
    if has_fail:
        lines.append("Result: NOT READY (one or more checks failed)")
    elif has_warn:
        lines.append("Result: READY (with warnings)")
    else:
        lines.append("Result: READY")
    return "\n".join(lines)


def is_ready(results: list[CheckResult]) -> bool:
    return not any(r.status == "FAIL" for r in results)

"""Start-up steps for the web interface that must happen before/after QApplication."""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

DISABLE_GPU_ENV = "LLM_EXTRACTOR_DISABLE_GPU"
DEVTOOLS_PORT_ENV = "LLM_EXTRACTOR_DEVTOOLS_PORT"
WEB_ACCESSIBILITY_ENV = "LLM_EXTRACTOR_WEB_ACCESSIBILITY"
TRUE_VALUES = {"1", "true", "yes"}


def chromium_flags(
    app_config: dict[str, Any],
    environ: dict[str, str] | None = None,
    platform: str | None = None,
    *,
    software_rendering: bool = False,
) -> list[str]:
    """Extra Chromium switches. GPU is turned off for machines with broken drivers.

    ``software_rendering`` comes from :class:`webshell.health.WebUiHealth`, which turns
    it on by itself after the web interface failed to start on this machine.
    """
    environ = dict(os.environ if environ is None else environ)
    platform = sys.platform if platform is None else platform
    ui_config = app_config.get("ui") if isinstance(app_config.get("ui"), dict) else {}
    flags: list[str] = []
    if (
        software_rendering
        or environ.get(DISABLE_GPU_ENV, "").strip().lower() in TRUE_VALUES
        or ui_config.get("disable_gpu") is True
    ):
        flags.append("--disable-gpu")
    # On macOS, Qt's accessibility bridge crashes (null pointer in the cocoa plugin)
    # on events from the page's accessibility tree. That tree is built as soon as any
    # assistive app (password managers, screen readers, automation tools) looks at
    # the window, so the page's tree stays off there unless explicitly turned on.
    wants_accessibility = (
        environ.get(WEB_ACCESSIBILITY_ENV, "").strip().lower() in TRUE_VALUES
        or ui_config.get("web_accessibility") is True
    )
    if platform == "darwin" and not wants_accessibility:
        flags.append("--disable-renderer-accessibility")
    port = environ.get(DEVTOOLS_PORT_ENV, "").strip()
    if port.isdigit():
        flags.append(f"--remote-debugging-port={port}")
    return flags


def prepare_web_engine(app_config: dict[str, Any], *, software_rendering: bool = False) -> None:
    """Call before creating QApplication."""
    flags = chromium_flags(app_config, software_rendering=software_rendering)
    if flags:
        existing = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
        os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = " ".join(part for part in [existing, *flags] if part)
        logging.info("QtWebEngine flags: %s", os.environ["QTWEBENGINE_CHROMIUM_FLAGS"])
    # Importing QtWebEngineWidgets before QApplication sets up the shared OpenGL context.
    import PySide6.QtWebEngineWidgets  # noqa: F401

    from webshell.scheme import register_scheme

    register_scheme()


def create_web_window(runtime: Any) -> Any:
    from webshell.api import WebApi
    from webshell.window import WebMainWindow

    return WebMainWindow(runtime, WebApi(runtime))

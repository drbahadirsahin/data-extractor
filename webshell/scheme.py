"""Serve the interface files under ``app://ui/`` from the application's own folder.

ES modules do not load from ``file://`` URLs, and a local web server would need a free
port and could be reached by other programs. A custom URL scheme needs neither: Qt hands
each request straight to :class:`StaticFileSchemeHandler`.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

SCHEME = b"app"
HOST = "ui"
START_URL = "app://ui/index.html"

MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/plain; charset=utf-8",
}


def webui_root() -> Path:
    """Folder holding index.html: next to the sources, or inside the frozen bundle."""
    bundle_root = getattr(sys, "_MEIPASS", None)
    if bundle_root:
        return Path(bundle_root) / "webui"
    return Path(__file__).resolve().parents[1] / "webui"


def resolve_request_path(root: Path, url_path: str) -> Path | None:
    """Map a URL path to a file inside ``root``; refuse anything outside it."""
    relative = url_path.lstrip("/") or "index.html"
    root = root.resolve()
    candidate = (root / relative).resolve()
    if candidate != root and root not in candidate.parents:
        return None
    if not candidate.is_file():
        return None
    return candidate


def mime_type_for(path: Path) -> str:
    return MIME_TYPES.get(path.suffix.lower(), "application/octet-stream")


def register_scheme() -> None:
    """Must run before the QApplication is created."""
    from PySide6.QtWebEngineCore import QWebEngineUrlScheme

    scheme = QWebEngineUrlScheme(SCHEME)
    scheme.setSyntax(QWebEngineUrlScheme.Syntax.Host)
    scheme.setFlags(
        QWebEngineUrlScheme.Flag.SecureScheme
        | QWebEngineUrlScheme.Flag.LocalScheme
        | QWebEngineUrlScheme.Flag.LocalAccessAllowed
        | QWebEngineUrlScheme.Flag.CorsEnabled
    )
    QWebEngineUrlScheme.registerScheme(scheme)


def create_scheme_handler(root: Path, parent=None):
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    from PySide6.QtWebEngineCore import QWebEngineUrlRequestJob, QWebEngineUrlSchemeHandler

    class StaticFileSchemeHandler(QWebEngineUrlSchemeHandler):
        def requestStarted(self, job: QWebEngineUrlRequestJob) -> None:  # noqa: N802 - Qt override
            url = job.requestUrl()
            if url.host() != HOST:
                job.fail(QWebEngineUrlRequestJob.Error.UrlNotFound)
                return
            path = resolve_request_path(root, url.path())
            if path is None:
                logging.info("Web UI file not found: %s", url.path())
                job.fail(QWebEngineUrlRequestJob.Error.UrlNotFound)
                return
            buffer = QBuffer(job)
            buffer.setData(QByteArray(path.read_bytes()))
            buffer.open(QIODevice.OpenModeFlag.ReadOnly)
            job.reply(mime_type_for(path).encode("ascii"), buffer)

    return StaticFileSchemeHandler(parent)

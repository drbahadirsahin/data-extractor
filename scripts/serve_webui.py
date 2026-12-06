"""Serve the web UI prototype locally without browser caching.

Usage: python scripts/serve_webui.py [port]
"""

from __future__ import annotations

import functools
import os
import sys
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WEBUI_DIR = Path(__file__).resolve().parents[1] / "webui"


class NoCacheHandler(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".js": "text/javascript", ".mjs": "text/javascript"}

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, format: str, *args) -> None:  # noqa: A002 - signature from base class
        pass


def bind(port: int, handler, tries: int = 20) -> ThreadingHTTPServer:
    """Bind to the requested port, or the next free one if it is taken."""
    for candidate in range(port, port + tries):
        try:
            return ThreadingHTTPServer(("127.0.0.1", candidate), handler)
        except OSError:
            continue
    raise SystemExit(f"No free port between {port} and {port + tries - 1}.")


def main() -> int:
    port = int(sys.argv[1] if len(sys.argv) > 1 else os.environ.get("PORT", "8765"))
    handler = functools.partial(NoCacheHandler, directory=str(WEBUI_DIR))
    server = bind(port, handler)
    actual = server.server_address[1]
    print(f"Serving {WEBUI_DIR}")
    print(f"Open http://localhost:{actual} in your browser (Ctrl+C to stop).", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

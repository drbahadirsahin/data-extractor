"""Keeps the app usable on machines where the web interface does not come up.

Hospital computers often have old graphics drivers, remote desktops or antivirus
software that can stop the web engine. Users cannot fix that themselves, so the app
notices it and falls back on its own:

* :class:`StartupWatchdog` watches one start: the page must load and then talk to
  Python. A page that never loads, a page whose scripts never start, or a web process
  that dies counts as a failure.
* :class:`WebUiHealth` remembers starts between runs. A start is marked before the web
  engine is touched and cleared once the page is up, so a start that took the whole
  app down (a native crash, which no Python handler sees) is still counted next time.
  After one failure the web interface is tried again with GPU rendering off; after a
  second one the classic window opens directly until the app is updated.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

STATE_FILE = "web_ui_state.json"
# Failures before the classic window opens directly (the first retry runs without GPU).
CLASSIC_AFTER_FAILURES = 2
# How long the page may take to load (the web process starts slowly on busy machines),
# and how long its scripts may then take to reach Python.
LOAD_TIMEOUT_MS = 60_000
SCRIPTS_TIMEOUT_MS = 15_000
# Web process crashes tolerated after the page was up; each one reloads the page.
RELOADS_AFTER_CRASH = 2


@dataclass(frozen=True)
class WebStartPlan:
    use_web: bool
    software_rendering: bool
    reason: str = ""


class WebUiHealth:
    """What happened to earlier starts of the web interface, kept in the data folder."""

    def __init__(self, app_home: Path, version: str) -> None:
        self.path = Path(app_home) / STATE_FILE
        self.version = str(version or "")
        self.state = self._load()

    @property
    def failures(self) -> int:
        return int(self.state.get("failures") or 0)

    @property
    def software_rendering(self) -> bool:
        return bool(self.state.get("software_rendering"))

    def plan(self) -> WebStartPlan:
        """Decide how this start opens. Call once, before the web engine is touched."""
        state = self.state
        if state.get("version") != self.version:
            # An update may have fixed the problem: try the web interface again. GPU
            # trouble belongs to the machine, so that setting stays.
            if self.failures:
                logging.info("App updated; trying the web interface again")
            state["version"] = self.version
            state["failures"] = 0
        if state.get("starting"):
            self._count_failure("the previous start did not finish (the app closed or crashed while the page was loading)")
        self._save()
        if self.failures >= CLASSIC_AFTER_FAILURES:
            return WebStartPlan(False, self.software_rendering, str(state.get("last_failure") or ""))
        return WebStartPlan(True, self.software_rendering)

    def starting(self) -> None:
        self.state["starting"] = True
        self._save()

    def ready(self) -> None:
        if self.failures:
            logging.info(
                "Web interface started after %s failed start(s); GPU rendering %s",
                self.failures,
                "off" if self.software_rendering else "on",
            )
        self.state.update(starting=False, failures=0)
        self._save()

    def failed(self, reason: str) -> None:
        self.state["starting"] = False
        self._count_failure(reason)
        self._save()

    def closed(self) -> None:
        """The app quit normally; a page still loading then is not a failure."""
        if self.state.get("starting"):
            self.state["starting"] = False
            self._save()

    def will_retry_web(self) -> bool:
        return self.failures < CLASSIC_AFTER_FAILURES

    def _count_failure(self, reason: str) -> None:
        self.state["starting"] = False
        self.state["failures"] = self.failures + 1
        self.state["last_failure"] = reason
        # Broken graphics drivers are the most common cause, so the next try runs without GPU.
        self.state["software_rendering"] = True
        logging.warning("Web interface failed to start (%s time(s)): %s", self.failures, reason)

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            logging.warning("Ignoring unreadable %s: %s", self.path.name, exc)
            return {}
        return data if isinstance(data, dict) else {}

    def _save(self) -> None:
        # Never let this stop the app: without the file the app simply forgets.
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_suffix(".tmp")
            temp.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(temp, self.path)
        except OSError as exc:
            logging.warning("Could not save %s: %s", self.path.name, exc)


class StartupWatchdog:
    """Decides once whether the page came up; reports a failure at most once.

    ``schedule(ms, fn)`` runs ``fn`` later (``QTimer.singleShot`` in the app). The window
    feeds in what the page does: :meth:`load_finished`, :meth:`page_connected` (the first
    call from the page's scripts) and :meth:`process_terminated`.
    """

    def __init__(
        self,
        schedule: Callable[[int, Callable[[], None]], Any],
        *,
        on_ready: Callable[[], None],
        on_failure: Callable[[str], None],
        on_reload: Callable[[], None],
        load_timeout_ms: int = LOAD_TIMEOUT_MS,
        scripts_timeout_ms: int = SCRIPTS_TIMEOUT_MS,
        reloads_after_crash: int = RELOADS_AFTER_CRASH,
    ) -> None:
        self._schedule = schedule
        self._on_ready = on_ready
        self._on_failure = on_failure
        self._on_reload = on_reload
        self.load_timeout_ms = load_timeout_ms
        self.scripts_timeout_ms = scripts_timeout_ms
        self.reloads_after_crash = reloads_after_crash
        self.state = "idle"  # idle -> loading -> loaded -> ready, or failed; stopped once the window closes
        self.crashes = 0

    def start(self) -> None:
        self.state = "loading"
        self._schedule(
            self.load_timeout_ms,
            lambda: self._expire("loading", f"the page did not load within {self.load_timeout_ms // 1000} s"),
        )

    def load_finished(self, ok: bool) -> None:
        if self.state != "loading":
            return  # reloads after the page was up report here too
        if not ok:
            self._fail("the page could not be loaded")
            return
        self.state = "loaded"
        self._schedule(
            self.scripts_timeout_ms,
            lambda: self._expire(
                "loaded", f"the page loaded but its scripts did not start within {self.scripts_timeout_ms // 1000} s"
            ),
        )

    def page_connected(self) -> None:
        if self.state in {"loading", "loaded"}:
            self.state = "ready"
            self._on_ready()

    def stop(self) -> None:
        """The window is closing: whatever the page does now is not a failure."""
        self.state = "stopped"

    def process_terminated(self, normal: bool, detail: str) -> None:
        if normal or self.state in {"idle", "failed", "stopped"}:
            return
        if self.state != "ready":
            self._fail(f"the web process stopped while the page was starting ({detail})")
            return
        self.crashes += 1
        if self.crashes > self.reloads_after_crash:
            self._fail(f"the web process stopped {self.crashes} times ({detail})")
            return
        logging.warning("Web process stopped (%s); reloading the page", detail)
        self._on_reload()

    def _expire(self, expected_state: str, reason: str) -> None:
        if self.state == expected_state:
            self._fail(reason)

    def _fail(self, reason: str) -> None:
        if self.state in {"failed", "stopped"}:
            return
        self.state = "failed"
        self._on_failure(reason)

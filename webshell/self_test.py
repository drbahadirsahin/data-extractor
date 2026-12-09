"""``--self-test``: open the new interface once, check it came up, write the result and quit.

Release builds run it on every platform right after packaging (see the release workflow),
so a package whose web engine cannot start (a missing helper, broken framework links,
a page that does not load) fails the build instead of reaching users.

It runs on an empty, throwaway data folder: no project, no REDCap, no AI, no update check.
Passing means: the page loaded, its scripts reached Python over the bridge, and the app drew
its first real screen (for an empty folder, first-run setup) in place of the loading text;
and every feature check in ``webshell.package_checks`` (T.C. crypto, HTTPS certificates,
Excel, documents, the record store...) did its work. A screenshot is saved next to the
result for people.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

FLAG = "--self-test"
HOME_ENV = "LLM_EXTRACTOR_HOME"
# The watchdog gives the page 60 s to load and 15 s more to start; this is the last word.
HARD_TIMEOUT_MS = 120_000
# How long the page may take to show its first screen once its scripts are running.
RENDER_TIMEOUT_MS = 20_000
RENDER_POLL_MS = 250
EXIT_PASSED, EXIT_FAILED = 0, 1
# Asked of the page: is the loading text (".boot") gone, did the app report a start error?
PROBE_SCRIPT = """JSON.stringify({
  booted: !document.querySelector("#app .boot"),
  error: (document.querySelector("#app .boot .notice.danger") || {}).innerText || "",
  text: ((document.body && document.body.innerText) || "").trim().length
})"""


def requested(argv: list[str]) -> bool:
    return FLAG in argv


def result_path(argv: list[str]) -> Path:
    """``--self-test <file>`` writes there; without a file, next to the throwaway data folder."""
    index = argv.index(FLAG)
    if index + 1 < len(argv) and not argv[index + 1].startswith("--"):
        return Path(argv[index + 1]).expanduser().resolve()
    return Path(tempfile.gettempdir()) / "llm_extractor_self_test.json"


def use_throwaway_home() -> Path:
    """Point the app at an empty data folder before anything reads or writes one."""
    # Turkish letters in the name, as in many users' folders, which hold the data folder.
    home = Path(tempfile.mkdtemp(prefix="llm_extractor_öz_sınama_"))
    os.environ[HOME_ENV] = str(home)
    return home


def keep_log_and_clean_up(home: Path, output: Path) -> None:
    """Copy the run's log next to the result (CI keeps both), then remove the throwaway folder."""
    logging.shutdown()
    log = home / "llm_extractor.log"
    try:
        if log.exists():
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(log, output.with_suffix(".log"))
    except OSError:
        pass
    shutil.rmtree(home, ignore_errors=True)


class SelfTest:
    """Follows the web window and ends the app with the verdict.

    ``schedule(ms, fn)`` runs ``fn`` later (``QTimer.singleShot``); ``probe_page(callback)`` runs
    :data:`PROBE_SCRIPT` in the page and hands its answer to ``callback``; ``finish(exit_code)``
    closes the app.
    """

    def __init__(
        self,
        output: Path,
        *,
        version: str,
        schedule: Callable[[int, Callable[[], None]], Any],
        probe_page: Callable[[Callable[[Any], None]], None],
        save_screenshot: Callable[[Path], bool],
        finish: Callable[[int], None],
        clock: Callable[[], float] = time.monotonic,
        checks: dict[str, str] | None = None,
    ) -> None:
        self.output = output
        self.checks = checks
        self.version = version
        self._schedule = schedule
        self._probe_page = probe_page
        self._save_screenshot = save_screenshot
        self._finish = finish
        self._clock = clock
        self._started = clock()
        self._render_deadline: float | None = None
        self.done = False

    def start(self) -> None:
        logging.info("Self-test started; result goes to %s", self.output)
        self._schedule(HARD_TIMEOUT_MS, lambda: self.fail("timeout", f"no verdict within {HARD_TIMEOUT_MS // 1000} s"))

    def page_ready(self) -> None:
        if self.done:
            return
        self._render_deadline = self._clock() + RENDER_TIMEOUT_MS / 1000
        self._check_render()

    def page_failed(self, reason: str) -> None:
        self.fail("page", reason)

    def _check_render(self) -> None:
        if self.done:
            return
        self._probe_page(self._probe_answer)

    def _probe_answer(self, answer: Any) -> None:
        if self.done:
            return
        try:
            state = json.loads(answer) if isinstance(answer, str) else {}
        except ValueError:
            state = {}
        if state.get("error"):
            self.fail("render", f"the app could not start: {str(state['error']).strip()[:300]}")
            return
        if state.get("booted") and int(state.get("text") or 0) > 0:
            self.passed(int(state["text"]))
            return
        if self._render_deadline is not None and self._clock() >= self._render_deadline:
            self.fail("render", f"the page reached Python but did not draw its first screen within {RENDER_TIMEOUT_MS // 1000} s")
            return
        self._schedule(RENDER_POLL_MS, self._check_render)

    def passed(self, text_length: int) -> None:
        self._end(EXIT_PASSED, {"ok": True, "stage": "rendered", "page_text_length": text_length})

    def fail(self, stage: str, reason: str) -> None:
        self._end(EXIT_FAILED, {"ok": False, "stage": stage, "reason": reason})

    def _end(self, exit_code: int, verdict: dict[str, Any]) -> None:
        if self.done:
            return
        self.done = True
        failed = failed_checks(self.checks)
        if verdict["ok"] and failed:
            exit_code = EXIT_FAILED
            reason = "; ".join(f"{name}: {outcome}" for name, outcome in failed.items())
            verdict = {**verdict, "ok": False, "stage": "features", "reason": reason[:1500]}
        screenshot = self.output.with_suffix(".png")
        try:
            saved = self._save_screenshot(screenshot)
        except Exception:  # noqa: BLE001 - the picture is a courtesy, not part of the verdict
            logging.exception("Self-test screenshot failed")
            saved = False
        result = {
            **verdict,
            "version": self.version,
            "platform": f"{sys.platform} {platform.machine()}",
            "seconds": round(self._clock() - self._started, 2),
            "screenshot": str(screenshot) if saved else None,
            "checks": self.checks,
        }
        try:
            self.output.parent.mkdir(parents=True, exist_ok=True)
            self.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            logging.exception("Self-test result could not be written")
        logging.log(logging.INFO if result["ok"] else logging.ERROR, "Self-test %s: %s", "passed" if result["ok"] else "failed", result)
        self._finish(exit_code)


def failed_checks(checks: dict[str, str] | None) -> dict[str, str]:
    from webshell.package_checks import PASSED

    return {name: outcome for name, outcome in (checks or {}).items() if outcome != PASSED}


def run_checks(home: Path) -> dict[str, str]:
    """The feature checks, in a scratch folder inside the throwaway data folder."""
    from webshell.package_checks import run_all

    return run_all(home / "özellik sınamaları")


def report_failure(output: Path, version: str, stage: str, reason: str, checks: dict[str, str] | None = None) -> int:
    """For failures before there is a window to follow; returns the exit code."""
    test = SelfTest(
        output,
        version=version,
        schedule=lambda ms, fn: None,
        probe_page=lambda callback: None,
        save_screenshot=lambda path: False,
        finish=lambda exit_code: None,
        checks=checks,
    )
    test.fail(stage, reason)
    return EXIT_FAILED


def attach(app: Any, window: Any, output: Path, version: str, checks: dict[str, str] | None = None) -> SelfTest:
    """Wire a :class:`SelfTest` to the web window (``webshell.window.WebMainWindow``)."""
    from PySide6.QtCore import QTimer

    def finish(exit_code: int) -> None:
        def close() -> None:
            window.close()
            app.exit(exit_code)

        QTimer.singleShot(0, close)

    test = SelfTest(
        output,
        version=version,
        schedule=lambda ms, fn: QTimer.singleShot(ms, fn),
        probe_page=lambda callback: window.page.runJavaScript(PROBE_SCRIPT, 0, callback),
        save_screenshot=lambda path: bool(window.grab().save(str(path))),
        finish=finish,
        checks=checks,
    )
    window.page_ready.connect(test.page_ready)
    window.page_failed.connect(test.page_failed)
    test.start()
    return test

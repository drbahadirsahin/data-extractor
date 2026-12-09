"""Main window: a QWebEngineView showing ``app://ui/index.html`` with the bridge attached."""

from __future__ import annotations

import logging
from typing import Any

from PySide6.QtCore import QFile, QIODevice, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineScript, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QMainWindow

from webshell.bridge import Bridge
from webshell.health import StartupWatchdog
from webshell.scheme import SCHEME, START_URL, create_scheme_handler, webui_root

MIN_WIDTH = 960
MIN_HEIGHT = 640


def load_webchannel_script() -> QWebEngineScript:
    source = QFile(":/qtwebchannel/qwebchannel.js")
    if not source.open(QIODevice.OpenModeFlag.ReadOnly):
        raise RuntimeError("qwebchannel.js is missing from the Qt installation")
    script = QWebEngineScript()
    script.setName("qwebchannel")
    script.setSourceCode(bytes(source.readAll()).decode("utf-8"))
    script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
    script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
    script.setRunsOnSubFrames(False)
    return script


class AppPage(QWebEnginePage):
    """Keeps the window on the app's own pages; other links open in the system browser."""

    def acceptNavigationRequest(self, url: QUrl, nav_type: Any, is_main_frame: bool) -> bool:  # noqa: N802
        if url.scheme() == SCHEME.decode():
            return True
        if url.scheme() in {"http", "https", "mailto"}:
            QDesktopServices.openUrl(url)
        return False

    def javaScriptConsoleMessage(self, level: Any, message: str, line: int, source: str) -> None:  # noqa: N802
        # Only problems are logged, and never the page's data: the interface does not
        # write record values to the console.
        if level == QWebEnginePage.JavaScriptConsoleMessageLevel.ErrorMessageLevel:
            logging.warning("Web UI error at %s:%s: %s", source.rsplit("/", 1)[-1], line, message[:300])


class WebMainWindow(QMainWindow):
    # The page came up (its scripts reached Python), or it did not; see webshell.health.
    page_ready = Signal()
    page_failed = Signal(str)

    def __init__(self, runtime: Any, api: Any) -> None:
        super().__init__()
        self.runtime = runtime
        self.setWindowTitle("LLM Extractor")
        self.setMinimumSize(MIN_WIDTH, MIN_HEIGHT)
        ui = runtime.settings.ui
        self.resize(max(MIN_WIDTH, int(ui.window_width or 1280)), max(MIN_HEIGHT, int(ui.window_height or 800)))

        # An off-the-record profile keeps cookies, cache and storage in memory. Nothing
        # is written outside the app's data folder, which matters for portable use on
        # machines without admin rights; settings live in Python, not in the page.
        self.profile = QWebEngineProfile(self)
        self.profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.MemoryHttpCache)
        self.scheme_handler = create_scheme_handler(webui_root(), self.profile)
        self.profile.installUrlSchemeHandler(SCHEME, self.scheme_handler)
        self.profile.scripts().insert(load_webchannel_script())

        self.page = AppPage(self.profile, self)
        settings = self.page.settings()
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalStorageEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, False)
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, False)

        self.bridge = Bridge(api, self)
        self.channel = QWebChannel(self.page)
        self.channel.registerObject("bridge", self.bridge)
        self.page.setWebChannel(self.channel)

        self.view = QWebEngineView(self)
        self.view.setPage(self.page)
        self.setCentralWidget(self.view)

        self.watchdog = StartupWatchdog(
            lambda ms, fn: QTimer.singleShot(ms, self, fn),
            on_ready=self.page_ready.emit,
            on_failure=self._page_did_not_start,
            on_reload=self.view.reload,
        )
        self.page.loadFinished.connect(self.watchdog.load_finished)
        self.page.renderProcessTerminated.connect(self._render_process_terminated)
        self.bridge.connected.connect(self.watchdog.page_connected)
        self.watchdog.start()
        self.view.load(QUrl(START_URL))

    def _render_process_terminated(self, status: Any, exit_code: int) -> None:
        normal = status == QWebEnginePage.RenderProcessTerminationStatus.NormalTerminationStatus
        name = getattr(status, "name", str(status))
        self.watchdog.process_terminated(normal, f"{name}, exit code {exit_code}")

    def _page_did_not_start(self, reason: str) -> None:
        logging.error("Web interface did not come up: %s", reason)
        self.page_failed.emit(reason)

    def closeEvent(self, event: Any) -> None:  # noqa: N802
        self.watchdog.stop()
        if not self.isMaximized() and not self.isFullScreen():
            ui = self.runtime.settings.ui
            ui.window_width, ui.window_height = self.width(), self.height()
            try:
                self.runtime.settings_store.save(self.runtime.settings)
            except OSError:
                logging.warning("Could not save window size")
        self.bridge.shutdown()
        super().closeEvent(event)
        self.release_web_engine()

    def release_web_engine(self) -> None:
        """Delete the page before its profile, as QtWebEngine requires.

        Both are children of this window and would otherwise be destroyed in creation
        order (profile first), which QtWebEngine warns about and can crash on.
        """
        import shiboken6

        page, profile = getattr(self, "page", None), getattr(self, "profile", None)
        self.page = self.profile = None
        if page is not None and shiboken6.isValid(page):
            shiboken6.delete(page)
        if profile is not None and shiboken6.isValid(profile):
            shiboken6.delete(profile)

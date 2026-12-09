from __future__ import annotations

import sys
import os
import logging

from release_profile import app_version
from runtime_context import bootstrap_runtime
from startup_logging import install_startup_logging, log_exception


def launch_gui(argv: list[str] | None = None) -> int:
    try:
        from PySide6.QtCore import QLibraryInfo, QLocale, QTimer, QTranslator
        from PySide6.QtWidgets import QApplication
    except ImportError as exc:
        raise RuntimeError(
            "PySide6 is not installed. Install PySide6 to run the desktop GUI."
        ) from exc

    argv = argv or sys.argv
    from webshell import self_test

    if self_test.requested(argv):
        return run_self_test(argv)
    log_path = install_startup_logging()
    logging.info("Launching LLM Extractor")
    runtime = bootstrap_runtime()
    ui_mode = resolve_ui_mode(runtime.app_config, argv)
    health = None
    if ui_mode == "web":
        from webshell.health import WebUiHealth

        health = WebUiHealth(runtime.app_home, app_version(runtime.app_config))
        ui_mode, software_rendering = plan_web_start(health, argv)
    if ui_mode == "web":
        health.starting()
        try:
            from webshell.launch import prepare_web_engine

            prepare_web_engine(runtime.app_config, software_rendering=software_rendering)
        except Exception as exc:  # noqa: BLE001 - without the web engine the classic window still works
            log_exception("Web interface could not start; opening the classic window", exc)
            health.failed(f"the web engine could not be prepared ({type(exc).__name__})")
            ui_mode = "clinical"
    app = QApplication(argv)
    logging.info("Qt platform: %s", app.platformName())
    install_qt_translations(app, runtime.settings.ui.language, QLibraryInfo, QLocale, QTranslator)
    app.setApplicationName("LLM Extractor")
    app.setApplicationVersion(app_version(runtime.app_config))

    if ui_mode == "legacy":
        from gui.main_window import MainWindow
        from gui.styles import APP_STYLE

        app.setStyleSheet(APP_STYLE)
        window = MainWindow(runtime)
    else:
        window = open_web_window(app, runtime, health) if ui_mode == "web" else None
        if window is None:
            window = create_classic_window(app, runtime)
    set_main_window(app, window)
    show_main_window(window)
    activate_window(window)
    app.processEvents()
    QTimer.singleShot(250, lambda: activate_window(main_window(app)))
    QTimer.singleShot(750, lambda: activate_window(main_window(app)))
    QTimer.singleShot(1500, lambda: run_deferred_macos_repair_check(app, runtime))
    QTimer.singleShot(3200, lambda: run_deferred_update_check(app, runtime))
    logging.info("Main window shown; log file: %s", log_path)
    exit_code = app.exec()
    if health is not None:
        health.closed()
    return exit_code


def run_self_test(argv: list[str]) -> int:
    """Open the new interface on a throwaway data folder, check it came up, and quit.

    Takes the same steps as a normal start (web engine flags, scheme, window, bridge) but
    never falls back to the classic window: the point is to catch a package whose web
    interface cannot start. See ``webshell.self_test``.
    """
    from webshell import self_test

    output = self_test.result_path(argv)
    home = self_test.use_throwaway_home()
    try:
        return _run_self_test(argv, output, home)
    finally:
        self_test.keep_log_and_clean_up(home, output)


def _run_self_test(argv: list[str], output, home) -> int:
    from PySide6.QtWidgets import QApplication

    from webshell import self_test

    install_startup_logging()
    logging.info("Launching LLM Extractor self-test")
    runtime = bootstrap_runtime()
    version = app_version(runtime.app_config)
    checks = self_test.run_checks(home)
    try:
        from webshell.launch import prepare_web_engine

        prepare_web_engine(runtime.app_config)
    except Exception as exc:  # noqa: BLE001 - reported as the verdict
        log_exception("Self-test: web engine could not be prepared", exc)
        return self_test.report_failure(output, version, "engine", f"{type(exc).__name__}: {exc}", checks)
    app = QApplication(argv)
    app.setApplicationName("LLM Extractor")
    app.setApplicationVersion(version)
    try:
        from webshell.launch import create_web_window

        window = create_web_window(runtime)
    except Exception as exc:  # noqa: BLE001 - reported as the verdict
        log_exception("Self-test: web window could not be created", exc)
        return self_test.report_failure(output, version, "window", f"{type(exc).__name__}: {exc}", checks)
    set_main_window(app, window)
    app._llm_extractor_self_test = self_test.attach(app, window, output, version, checks)
    window.show()
    return app.exec()


def open_web_window(app, runtime, health):
    """The web window, watched until its page is up; None if it cannot even be created."""
    from PySide6.QtCore import QTimer

    try:
        from webshell.launch import create_web_window

        window = create_web_window(runtime)
    except Exception as exc:  # noqa: BLE001 - the classic window opens instead
        log_exception("Web window could not be created; opening the classic window", exc)
        health.failed(f"the web window could not be created ({type(exc).__name__})")
        return None
    window.page_ready.connect(health.ready)
    # Leave the page's signal handler before the web window is torn down.
    window.page_failed.connect(
        lambda reason: QTimer.singleShot(0, lambda: fall_back_to_classic(app, runtime, health, reason))
    )
    return window


def plan_web_start(health, argv: list[str]) -> tuple[str, bool]:
    """Web or classic for this start, and whether the web engine runs without GPU.

    ``--web-ui`` always tries the web interface, whatever happened before.
    """
    plan = health.plan()
    if not plan.use_web and "--web-ui" not in argv:
        logging.warning("Opening the classic window: the web interface failed on this machine (%s)", plan.reason)
        return "clinical", plan.software_rendering
    if plan.software_rendering:
        logging.info("Starting the web interface without GPU rendering")
    return "web", plan.software_rendering


def create_classic_window(app, runtime):
    from gui.clinical_main_window import ClinicalMainWindow
    from gui.clinical_styles import CLINICAL_STYLE

    app.setStyleSheet(CLINICAL_STYLE)
    return ClinicalMainWindow(runtime)


def set_main_window(app, window) -> None:
    # Holding it on the app keeps the window alive and lets late timers find the current one.
    app._llm_extractor_main_window = window


def main_window(app):
    return getattr(app, "_llm_extractor_main_window", None)


FALLBACK_MESSAGES = {
    "tr": {
        "title": "Klasik arayüz açıldı",
        "body": "Yeni arayüz bu bilgisayarda açılamadı, bu yüzden uygulama klasik arayüzle açıldı. "
        "Verileriniz aynı; çalışmaya buradan devam edebilirsiniz.",
        "retry": "Bir sonraki açılışta yeni arayüz yeniden denenecek.",
        "stay": "Uygulama güncellenene kadar klasik arayüz açılacak.",
        "log": "Ayrıntılar günlük dosyasına yazıldı.",
    },
    "en": {
        "title": "Classic interface opened",
        "body": "The new interface could not open on this computer, so the app opened the classic interface. "
        "Your data is the same; you can carry on working here.",
        "retry": "The new interface will be tried again next time.",
        "stay": "The classic interface will open until the app is updated.",
        "log": "Details were written to the log file.",
    },
}


def fallback_message(language: str, will_retry: bool) -> tuple[str, str]:
    text = FALLBACK_MESSAGES.get(language, FALLBACK_MESSAGES["tr"])
    return text["title"], " ".join([text["body"], text["retry"] if will_retry else text["stay"], text["log"]])


def fall_back_to_classic(app, runtime, health, reason: str) -> None:
    """The web page did not come up: open the classic window in its place."""
    web_window = main_window(app)
    if web_window is None or getattr(web_window, "_fell_back", False):
        return
    web_window._fell_back = True
    health.failed(reason)
    try:
        classic = create_classic_window(app, runtime)
    except Exception as exc:  # noqa: BLE001 - keep the web window rather than leave nothing open
        log_exception("Classic window could not open after the web interface failed", exc)
        return
    set_main_window(app, classic)
    show_main_window(classic)
    activate_window(classic)
    web_window.close()
    # Closing released the web engine; the window object stays referenced until exit
    # so it is not destroyed in the middle of Qt's event handling.
    app._llm_extractor_closed_web_window = web_window
    logging.info("Switched to the classic window")
    from PySide6.QtWidgets import QMessageBox

    title, body = fallback_message(runtime.settings.ui.language, health.will_retry_web())
    QMessageBox.information(getattr(classic, "_window", classic), title, body)


def install_qt_translations(app, language: str, q_library_info, q_locale, q_translator) -> None:
    if language != "tr":
        return
    translations_path = q_library_info.path(q_library_info.LibraryPath.TranslationsPath)
    translators = []
    q_locale.setDefault(q_locale("tr_TR"))
    for catalog in ["qtbase_tr", "qt_tr"]:
        translator = q_translator(app)
        if translator.load(catalog, translations_path):
            app.installTranslator(translator)
            translators.append(translator)
    app._llm_extractor_translators = translators


def resolve_ui_mode(app_config: dict, argv: list[str] | None = None) -> str:
    """Which window opens: the web interface by default; the classic window on request.

    In order: a command-line switch (--classic-ui, --web-ui, --legacy-ui), the
    LLM_EXTRACTOR_UI_MODE environment variable, then app_config's ui.mode.
    """
    argv = argv or []
    if "--legacy-ui" in argv or "--dev-ui" in argv:
        return "legacy"
    if "--classic-ui" in argv:
        return "clinical"
    if "--web-ui" in argv:
        return "web"
    env_mode = os.getenv("LLM_EXTRACTOR_UI_MODE")
    if env_mode:
        return normalize_ui_mode(env_mode)
    configured = app_config.get("ui", {}).get("mode") if isinstance(app_config.get("ui"), dict) else None
    return normalize_ui_mode(configured or "web")


def normalize_ui_mode(value: str) -> str:
    normalized = str(value).strip().lower()
    if normalized in {"legacy", "dev", "developer", "advanced"}:
        return "legacy"
    if normalized in {"clinical", "classic"}:
        return "clinical"
    return "web"


def show_main_window(window) -> None:
    target = getattr(window, "_window", window)
    target.showMaximized()


def activate_window(window) -> None:
    if window is None:
        return
    target = getattr(window, "_window", window)
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication

        screen = window_screen(target, QApplication)
        target.setWindowState(
            target.windowState()
            & ~Qt.WindowState.WindowMinimized
            & ~Qt.WindowState.WindowFullScreen
        )
        if not target.isMaximized():
            target.showMaximized()
        if screen is not None:
            if not target.isMaximized():
                available = screen.availableGeometry()
                constrain_window_to_screen(target, available)
                QApplication.processEvents()
                place_window_within_screen(target, available)
        target.setWindowState(
            (target.windowState() & ~Qt.WindowState.WindowMinimized)
            | Qt.WindowState.WindowActive
        )
        target.raise_()
        target.activateWindow()
        geometry = target.geometry()
        frame = target.frameGeometry()
        logging.info(
            "Window activation requested: visible=%s active=%s geometry=%s,%s %sx%s frame=%s,%s %sx%s",
            target.isVisible(),
            target.isActiveWindow(),
            geometry.x(),
            geometry.y(),
            geometry.width(),
            geometry.height(),
            frame.x(),
            frame.y(),
            frame.width(),
            frame.height(),
        )
    except RuntimeError:
        logging.exception("Could not activate main window")


def window_screen(target, q_application):
    handle = target.windowHandle()
    if handle is not None and handle.screen() is not None:
        return handle.screen()
    frame = target.frameGeometry()
    screen = q_application.screenAt(frame.center())
    return screen or q_application.primaryScreen()


def constrain_window_to_screen(target, available_geometry) -> None:
    margin = 32
    frame = target.frameGeometry()
    geometry = target.geometry()
    frame_extra_width = max(0, frame.width() - geometry.width())
    frame_extra_height = max(0, frame.height() - geometry.height())
    max_width = max(420, available_geometry.width() - margin - frame_extra_width)
    max_height = max(360, available_geometry.height() - margin - frame_extra_height)
    width = min(target.width(), max_width)
    height = min(target.height(), max_height)
    if width != target.width() or height != target.height():
        target.resize(width, height)
        logging.info(
            "Window resized to fit screen: %sx%s available=%sx%s frame_extra=%sx%s",
            width,
            height,
            available_geometry.width(),
            available_geometry.height(),
            frame_extra_width,
            frame_extra_height,
        )


def place_window_within_screen(target, available_geometry) -> None:
    from PySide6.QtCore import QPoint

    edge_margin = 8
    frame = target.frameGeometry()
    frame.moveCenter(available_geometry.center())

    if frame.width() <= available_geometry.width():
        left = max(available_geometry.left(), min(frame.left(), available_geometry.right() - frame.width() + 1))
    else:
        left = available_geometry.left() + edge_margin
    if frame.height() <= available_geometry.height():
        top = max(available_geometry.top(), min(frame.top(), available_geometry.bottom() - frame.height() + 1))
    else:
        top = available_geometry.top() + edge_margin

    geometry = target.geometry()
    offset = geometry.topLeft() - target.frameGeometry().topLeft()
    target.move(QPoint(left, top) + offset)


def run_deferred_update_check(app, runtime) -> None:
    try:
        from updater import macos_needs_portable_repair

        if macos_needs_portable_repair():
            logging.info("Skipping update check until macOS portable repair is completed")
            return
        from gui.startup_update import run_startup_update_check_async

        run_startup_update_check_async(app, runtime)
    except Exception as exc:
        log_exception("Deferred update check failed", exc)


def run_deferred_macos_repair_check(app, runtime) -> None:
    try:
        from gui.macos_repair import run_macos_portable_repair_check

        run_macos_portable_repair_check(app, runtime)
    except Exception as exc:
        log_exception("Deferred macOS portable repair check failed", exc)

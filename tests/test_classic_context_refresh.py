"""The classic window asks the module for the user's context when it opens, like the new one.

It is the fallback where the new interface cannot open, so it must learn the AI service and
rules the module sets even on a computer that never ran the new interface.
"""

import os
import threading
import time
import unittest
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from gui.clinical_main_window import ClinicalMainWindow, make_context_notifier
from redcap_client import RedcapUserContext
from services.ai import resolve_ai
from settings_store import AppSettings, RedcapProjectToken

MODULE_AI = {
    "configured": True,
    "source": "system",
    "protocol": "openai_compatible",
    "base_url": "http://10.0.0.5:8000/v1",
    "model": "qwen3-32b",
}


def get_qapplication():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


class FakeSecrets:
    def __init__(self, values):
        self.values = dict(values)

    def get(self, name):
        return self.values.get(name)

    def set(self, name, value):
        self.values[name] = value

    def delete(self, name):
        self.values.pop(name, None)


class FakeSettingsStore:
    def __init__(self):
        self.saved = 0

    def save(self, settings):
        self.saved += 1


class ClassicContextRefreshTests(unittest.TestCase):
    def setUp(self) -> None:
        from PySide6.QtCore import Qt

        self.app = get_qapplication()
        settings = AppSettings()
        settings.redcap.selected_project_id = "17"
        settings.redcap.saved_project_tokens = [
            RedcapProjectToken(api_url="https://redcap.example/api/", project_id="17", project_name="Demo", token_secret_name="redcap_api_token_17")
        ]
        self.runtime = SimpleNamespace(
            settings=settings,
            settings_store=FakeSettingsStore(),
            secrets_store=FakeSecrets({"redcap_api_token_17": "secret"}),
            app_config={},
        )
        self.fetch_threads: list[str] = []
        self.apply_threads: list[str] = []
        context = RedcapUserContext(username="ayse", ai=dict(MODULE_AI), ai_rules={"instructions": ["Kısa yaz."]})

        def fetch(project):
            self.fetch_threads.append(threading.current_thread().name)
            return context

        window = SimpleNamespace(runtime=self.runtime, fetch_project_user_context=fetch)
        window.update_saved_project_user_context = lambda pid, ctx: ClinicalMainWindow.update_saved_project_user_context(window, pid, ctx)
        window.refresh_connection_state = lambda: self.apply_threads.append(threading.current_thread().name)
        window._context_notifier = make_context_notifier(None)
        window._context_notifier.fetched.connect(
            lambda pid, ctx: ClinicalMainWindow.apply_fetched_user_context(window, pid, ctx),
            Qt.ConnectionType.QueuedConnection,
        )
        self.window = window

    def wait_for_apply(self) -> None:
        deadline = time.monotonic() + 5
        while not self.apply_threads and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.01)

    def test_context_is_fetched_in_the_background_and_stored_on_the_ui_thread(self) -> None:
        ClinicalMainWindow.start_project_user_context_refresh(self.window)
        self.wait_for_apply()
        self.assertEqual(self.fetch_threads, ["classic-context-refresh"])
        self.assertEqual(self.apply_threads, [threading.main_thread().name])
        self.assertEqual(self.runtime.settings_store.saved, 1)

    def test_the_module_ai_service_and_rules_reach_the_classic_window(self) -> None:
        self.assertEqual(resolve_ai(self.runtime).source, "none")
        ClinicalMainWindow.start_project_user_context_refresh(self.window)
        self.wait_for_apply()
        project = self.runtime.settings.redcap.saved_project_tokens[0]
        self.assertEqual(project.username, "ayse")
        self.assertEqual(project.ai_rules["instructions"], ["Kısa yaz."])
        self.assertEqual(resolve_ai(self.runtime).settings["base_url"], "http://10.0.0.5:8000/v1")

    def test_nothing_happens_without_a_project_or_an_answer(self) -> None:
        self.window.fetch_project_user_context = lambda project: None
        ClinicalMainWindow.start_project_user_context_refresh(self.window)
        self.runtime.settings.redcap.selected_project_id = None
        self.runtime.settings.redcap.saved_project_tokens = []
        ClinicalMainWindow.start_project_user_context_refresh(self.window)
        time.sleep(0.1)
        self.app.processEvents()
        self.assertEqual((self.apply_threads, self.runtime.settings_store.saved), ([], 0))

    def test_fetch_needs_a_token_and_the_module(self) -> None:
        project = self.runtime.settings.redcap.saved_project_tokens[0]
        window = SimpleNamespace(runtime=SimpleNamespace(secrets_store=FakeSecrets({}), app_config={}))
        self.assertIsNone(ClinicalMainWindow.fetch_project_user_context(window, project))


if __name__ == "__main__":
    unittest.main()

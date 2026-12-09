"""Patient text only reaches the AI service the REDCap module (or an app administrator) set.

The release carries no AI server of its own, and every call in the app, the classic
window's included, takes its settings from ``services.ai``.
"""

import json
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from gui.review_dialog import ReviewDialog
from gui.workspace_page import WorkspacePage
from project_config import ProjectConfig
from settings_store import AppSettings, RedcapProjectToken

REPO = Path(__file__).resolve().parents[1]
OLD_GATEWAY = {"provider": "llm_gateway", "base_url": "https://gateway.example/v1", "model": "cheap/model"}
MODULE_AI = {
    "configured": True,
    "source": "system",
    "protocol": "openai_compatible",
    "base_url": "http://10.0.0.5:8000/v1",
    "model": "qwen3-32b",
}


def runtime_with(ai_service):
    settings = AppSettings()
    settings.redcap.selected_project_id = "17"
    settings.redcap.saved_project_tokens = [
        RedcapProjectToken(
            api_url="https://redcap.example/api/",
            project_id="17",
            project_name="Demo",
            token_secret_name="redcap_api_token_17",
            ai_service=ai_service,
        )
    ]
    return SimpleNamespace(settings=settings, app_config={"llm": dict(OLD_GATEWAY)}, secrets_store=None)


class Stop(Exception):
    pass


class AiSourceTests(unittest.TestCase):
    def test_the_release_has_no_ai_server_of_its_own(self) -> None:
        config = json.loads((REPO / "app_config.json").read_text(encoding="utf-8"))
        self.assertNotIn("llm", config)
        self.assertNotIn("workers.dev", json.dumps(config))

    def test_classic_document_scan_uses_the_module_service(self) -> None:
        page = SimpleNamespace(runtime=runtime_with(MODULE_AI), bundle=object())
        settings = WorkspacePage.effective_llm_settings(page)
        self.assertEqual((settings["managed_by"], settings["base_url"]), ("ai_service", "http://10.0.0.5:8000/v1"))

    def test_classic_window_has_no_ai_without_the_module(self) -> None:
        for ai_service in (None, {"configured": False, "source": "system"}):
            page = SimpleNamespace(runtime=runtime_with(ai_service), bundle=object())
            self.assertIsNone(WorkspacePage.effective_llm_settings(page))
            dialog = SimpleNamespace(runtime=page.runtime, bundle=object())
            self.assertIsNone(ReviewDialog.build_submission_llm_settings(dialog))

    def test_classic_submission_repair_uses_the_module_service(self) -> None:
        dialog = SimpleNamespace(runtime=runtime_with(MODULE_AI), bundle=object())
        self.assertEqual(ReviewDialog.build_submission_llm_settings(dialog)["model"], "qwen3-32b")

    def test_excel_import_never_falls_back_to_this_computers_own_server(self) -> None:
        # The module's service needs a key this computer does not hold yet, and an older
        # release left a remote Ollama server in this computer's settings.
        from services.spreadsheet_import import excel_llm_settings

        runtime = runtime_with({**MODULE_AI, "has_key": True})
        runtime.settings.inference.selected_provider = "remote_ollama"
        runtime.settings.inference.remote_ollama_base_url = "http://192.168.1.50:11434"
        runtime.inference_recommendation = SimpleNamespace(mode="remote_ollama")
        settings = excel_llm_settings(runtime, bundle=None)
        self.assertEqual((settings["base_url"], settings["model"]), ("http://10.0.0.5:8000/v1", "qwen3-32b"))
        self.assertNotIn("192.168.1.50", json.dumps(settings))

    def test_extraction_sends_only_the_settings_it_was_given(self) -> None:
        import run_extraction

        seen = []

        class Provider:
            def generate(self, messages, schema, settings):
                raise Stop()

        def create_provider(settings):
            seen.append(dict(settings))
            return Provider()

        own = {"provider": "ollama", "base_url": "http://10.0.0.6:11434", "model": "gemma3:27b"}
        config = ProjectConfig(project_name="Demo", project_id="17", dictionary_path="d.csv", llm=dict(own))
        with patch.object(run_extraction, "create_provider", create_provider), patch.object(
            run_extraction, "load_json", return_value={"llm": dict(OLD_GATEWAY)}
        ):
            with self.assertRaises(Stop):
                run_extraction._call_llm_with_metadata(config, [{"role": "user", "content": "x"}])
        self.assertEqual(seen, [own])


if __name__ == "__main__":
    unittest.main()

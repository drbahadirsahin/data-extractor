"""The AI service: set in the REDCap module, kept with the project, tried from Settings."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import llm_provider
from llm_provider import OllamaProvider, OpenAICompatibleProvider, ProviderHTTPError
from llm_settings import ai_service_llm_settings
from redcap_client import user_context_from_external_module_payload
from services.ai import OVERRIDE_KEY_SECRET, AiService, require_ai_settings, resolve_ai
from services.data_entry import effective_data_entry_llm_settings, optional_data_entry_llm_settings
from services.errors import ServiceError
from services.projects import ProjectService, ai_key_secret_name
from settings_store import AppSettings, RedcapProjectToken
from tests.test_services_data_entry import FakeSecretsStore, FakeSettingsStore

SERVER_KEY = "server-token-123"
MODULE_AI = {
    "configured": True,
    "source": "system",
    "protocol": "openai_compatible",
    "base_url": "http://10.0.0.5:8000/v1",
    "model": "qwen3-32b",
    "structured_output": True,
    "access_key": SERVER_KEY,
    "max_tokens": 4096,
    "thinking": "off",
    "request_options": {"chat_template_kwargs": {"enable_thinking": False}},
}


class ContextClient:
    """REDCap with the TC Identity Guard module, answering with ``answer`` as the user context."""

    answer: dict = {}

    def __init__(self, api_url, api_token, timeout_seconds=60):
        pass

    def get_external_module_user_context(self, **kwargs):
        return user_context_from_external_module_payload(dict(self.answer))


class FakeResponse:
    def __init__(self, content='{"ok": true}', model=None):
        self.content = content
        self.model = model


class FakeProvider:
    calls: list = []
    response = FakeResponse()
    error: Exception | None = None

    def __init__(self, settings):
        FakeProvider.calls.append(dict(settings))

    def generate(self, messages, schema, settings):
        if FakeProvider.error is not None:
            raise FakeProvider.error
        return FakeProvider.response


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        self.now += 0.75
        return self.now


class AiFixture(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        settings = AppSettings()
        settings.redcap.selected_project_id = "17"
        settings.redcap.saved_project_tokens = [
            RedcapProjectToken(api_url="https://redcap.example/api/", project_id="17", project_name="Prostat", token_secret_name="redcap_api_token_17")
        ]
        self.runtime = SimpleNamespace(
            app_home=Path(temp.name),
            settings=settings,
            settings_store=FakeSettingsStore(),
            secrets_store=FakeSecretsStore({"redcap_api_token_17": "secret"}),
            app_config={
                "redcap_user_context": {"enabled": True},
                "llm": {"provider": "llm_gateway", "base_url": "https://gateway.example/v1", "model": "cheap/model"},
            },
        )
        self.projects = ProjectService(self.runtime, client_factory=ContextClient)
        FakeProvider.calls = []
        FakeProvider.response = FakeResponse()
        FakeProvider.error = None
        self.clock = FakeClock()
        self.ai = AiService(self.runtime, projects=self.projects, provider_factory=FakeProvider, clock=self.clock)

    @property
    def project(self) -> RedcapProjectToken:
        return self.runtime.settings.redcap.saved_project_tokens[0]

    def refresh(self, **answer) -> None:
        ContextClient.answer = {"username": "ayse", "api_import": True, "api_export": True, "app_admin": False, **answer}
        self.assertTrue(self.projects.refresh_user_context())

    def saved_text(self) -> str:
        return json.dumps(self.runtime.settings.to_dict(), ensure_ascii=False)


class ModuleServiceTests(AiFixture):
    def test_the_module_service_is_kept_with_the_project_and_its_key_in_the_secrets(self) -> None:
        self.refresh(ai=MODULE_AI)

        self.assertEqual(self.runtime.secrets_store.get(ai_key_secret_name("17")), SERVER_KEY)
        self.assertNotIn(SERVER_KEY, self.saved_text())
        self.assertTrue(self.project.ai_service["has_key"])
        resolved = resolve_ai(self.runtime)
        self.assertEqual(resolved.source, "module")
        self.assertEqual(
            resolved.settings,
            {
                "managed_by": "ai_service",
                "provider": "openai_compatible",
                "base_url": "http://10.0.0.5:8000/v1",
                "model": "qwen3-32b",
                "temperature": 0,
                "max_tokens": 4096,
                "timeout_seconds": 600,
                "api_key_secret_name": "llm_ai_key_17",
                "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
                "use_json_schema": True,
                "think": False,
            },
        )

    def test_the_service_survives_a_restart_from_the_settings_file(self) -> None:
        self.refresh(ai=MODULE_AI)
        reloaded = AppSettings.from_dict(json.loads(self.saved_text()))
        self.assertEqual(reloaded.redcap.saved_project_tokens[0].ai_service, self.project.ai_service)

    def test_when_the_module_says_no_service_ai_is_off_and_the_key_is_dropped(self) -> None:
        self.refresh(ai=MODULE_AI)
        self.refresh(ai={"configured": False, "source": "system"})

        self.assertIsNone(self.runtime.secrets_store.get(ai_key_secret_name("17")))
        self.assertEqual(resolve_ai(self.runtime).source, "none")
        with self.assertRaises(ServiceError) as caught:
            require_ai_settings(self.runtime)
        self.assertEqual(caught.exception.code, "ai_not_configured")
        bundle = SimpleNamespace(config=SimpleNamespace(llm={}))
        with self.assertRaises(ServiceError):
            effective_data_entry_llm_settings(self.runtime, bundle)
        self.assertIsNone(optional_data_entry_llm_settings(self.runtime, bundle))
        status = self.ai.status()
        self.assertEqual((status["ready"], status["source"]), (False, "none"))
        self.assertIn("TC Identity Guard", status["message"])

    def test_an_answer_without_ai_keeps_what_the_module_said_before(self) -> None:
        self.refresh(ai=MODULE_AI)
        self.refresh()  # an older module, or REDCap's own API when the module cannot be reached
        self.assertEqual(resolve_ai(self.runtime).source, "module")
        self.assertEqual(self.runtime.secrets_store.get(ai_key_secret_name("17")), SERVER_KEY)

    def test_without_any_word_from_the_module_ai_stays_off(self) -> None:
        # The runtime still carries an older release's built-in gateway: it is never used.
        self.assertIn("llm", self.runtime.app_config)
        resolved = resolve_ai(self.runtime)
        self.assertEqual((resolved.source, resolved.settings), ("none", None))
        with self.assertRaises(ServiceError):
            require_ai_settings(self.runtime)

    def test_removing_the_project_drops_its_ai_key(self) -> None:
        self.refresh(ai=MODULE_AI)
        self.projects.remove_project("17")
        self.assertIsNone(self.runtime.secrets_store.get(ai_key_secret_name("17")))

    def test_a_keyless_ollama_service(self) -> None:
        self.refresh(ai={"configured": True, "source": "project", "protocol": "ollama", "base_url": "http://10.0.0.6:11434", "model": "gemma3:27b", "context_window": 32768})
        settings = resolve_ai(self.runtime).settings
        self.assertEqual(
            settings,
            {
                "managed_by": "ai_service",
                "provider": "ollama",
                "base_url": "http://10.0.0.6:11434",
                "model": "gemma3:27b",
                "temperature": 0,
                "max_tokens": 8192,
                "timeout_seconds": 600,
                "auth": "none",
                "stream": True,
                "think": False,
                "options": {"num_ctx": 32768},
            },
        )
        self.assertEqual(self.ai.status()["scope"], "project")


class ProviderTests(unittest.TestCase):
    def test_a_keyless_server_gets_no_header_even_with_a_gateway_token_saved(self) -> None:
        settings = ai_service_llm_settings({"protocol": "openai_compatible", "base_url": "http://ai.local/v1", "model": "m"}, key_secret_name=None)
        with mock.patch.object(llm_provider, "resolve_api_key_from_secret_store", return_value="gateway-token"), mock.patch.object(
            llm_provider, "post_json", return_value={"choices": [{"message": {"content": "{}"}}]}
        ) as post:
            OpenAICompatibleProvider().generate([], {"type": "object"}, settings)
        self.assertNotIn("Authorization", post.call_args.kwargs["headers"])

    def test_ollama_sends_the_key_and_extra_fields(self) -> None:
        settings = ai_service_llm_settings(
            {"protocol": "ollama", "base_url": "http://ai.local:11434", "model": "m", "context_window": 8192, "request_options": {"keep_alive": "10m", "options": {"top_p": 0.9}}},
            key_secret_name="llm_ai_key_17",
        )
        with mock.patch.object(llm_provider, "resolve_api_key_from_secret_store", return_value=SERVER_KEY), mock.patch.object(
            llm_provider, "post_json_stream", return_value={"message": {"content": "{}"}}
        ) as post:
            OllamaProvider().generate([], {"type": "object"}, settings)
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], f"Bearer {SERVER_KEY}")
        payload = post.call_args.kwargs["payload"]
        self.assertEqual(payload["keep_alive"], "10m")
        self.assertEqual(payload["options"], {"temperature": 0, "num_predict": 8192, "num_ctx": 8192, "top_p": 0.9})

    def test_classic_ollama_settings_send_no_header(self) -> None:
        with mock.patch.object(llm_provider, "post_json_stream", return_value={"message": {"content": "{}"}}) as post:
            OllamaProvider().generate([], {}, {"provider": "ollama", "base_url": "http://127.0.0.1:11434", "model": "m"})
        self.assertEqual(post.call_args.kwargs["headers"], {})


class TestAndOverrideTests(AiFixture):
    def make_admin(self) -> None:
        self.refresh(ai=MODULE_AI, app_admin=True)

    def test_trying_the_service_times_a_tiny_request(self) -> None:
        self.refresh(ai=MODULE_AI)
        result = self.ai.test()
        self.assertEqual(result, {"latencyMs": 750, "model": "qwen3-32b", "server": "10.0.0.5:8000", "answered": True})
        self.assertEqual(FakeProvider.calls[0]["timeout_seconds"], 120)
        FakeProvider.response = FakeResponse("not json")
        self.assertFalse(self.ai.test()["answered"])

    def test_failures_are_told_in_words(self) -> None:
        self.refresh(ai=MODULE_AI)
        for error, text in [
            (ProviderHTTPError("HTTP 401", status_code=401), "Sunucu erişim anahtarını kabul etmedi."),
            (ProviderHTTPError("HTTP 404", status_code=404), "bulunamadı"),
            (ProviderHTTPError("LLM provider request failed: refused"), "Sunucuya ulaşılamadı"),
            (ValueError("Missing API key. Provide llm.api_key"), "erişim anahtarı kayıtlı değil"),
        ]:
            FakeProvider.error = error
            with self.assertRaises(ServiceError) as caught:
                self.ai.test()
            self.assertEqual(caught.exception.code, "ai_test_failed")
            self.assertIn(text, str(caught.exception))

    def test_only_administrators_see_and_use_their_own_service(self) -> None:
        self.refresh(ai=MODULE_AI)
        self.assertIsNone(self.ai.status()["override"])
        for call in (lambda: self.ai.save_override({"base_url": "http://x.local", "model": "m"}), lambda: self.ai.test({"base_url": "http://x.local", "model": "m"})):
            with self.assertRaises(ServiceError) as caught:
                call()
            self.assertEqual(caught.exception.code, "admin_only")

    def test_a_draft_is_tried_without_saving_anything(self) -> None:
        self.make_admin()
        saves = self.runtime.settings_store.saved
        result = self.ai.test({"protocol": "ollama", "base_url": "http://10.0.0.9:11434/", "model": "gemma3:27b", "key": "draft-key"})
        self.assertEqual(result["server"], "10.0.0.9:11434")
        self.assertEqual((FakeProvider.calls[0]["provider"], FakeProvider.calls[0]["api_key"]), ("ollama", "draft-key"))
        self.assertNotIn("auth", FakeProvider.calls[0])
        self.assertEqual(self.runtime.settings_store.saved, saves)
        self.assertIsNone(self.runtime.secrets_store.get(OVERRIDE_KEY_SECRET))
        with self.assertRaises(ServiceError) as caught:
            self.ai.test({"base_url": "http://user:pw@10.0.0.9/v1", "model": "m"})
        self.assertEqual(caught.exception.code, "ai_override_invalid")

    def test_an_administrator_override_wins_on_this_computer(self) -> None:
        self.make_admin()
        status = self.ai.save_override(
            {"protocol": "openai_compatible", "base_url": "https://test-ai.example/v1", "model": "trial", "key": "own-key", "max_tokens": "2048", "temperature": "0.2", "request_options": '{"top_k": 20}'}
        )
        self.assertEqual((status["source"], status["server"], status["model"]), ("override", "test-ai.example", "trial"))
        self.assertTrue(status["override"]["hasKey"])
        self.assertEqual(status["override"]["requestOptions"], '{"top_k": 20}')
        self.assertNotIn("own-key", self.saved_text())
        settings = resolve_ai(self.runtime).settings
        self.assertEqual(
            (settings["api_key_secret_name"], settings["max_tokens"], settings["temperature"], settings["extra_body"]),
            (OVERRIDE_KEY_SECRET, 2048, 0.2, {"top_k": 20}),
        )

        # no longer an administrator: the module's service again
        self.refresh(ai=MODULE_AI, app_admin=False)
        self.assertEqual(resolve_ai(self.runtime).source, "module")
        self.refresh(ai=MODULE_AI, app_admin=True)
        self.assertEqual(self.ai.set_override_enabled(False)["source"], "module")
        self.assertEqual(self.ai.set_override_enabled(True)["source"], "override")
        self.ai.save_override({"base_url": "https://test-ai.example/v1", "model": "trial", "clear_key": True})
        self.assertIsNone(self.runtime.secrets_store.get(OVERRIDE_KEY_SECRET))
        self.assertEqual(resolve_ai(self.runtime).settings["auth"], "none")

    def test_bad_drafts_are_refused_in_words(self) -> None:
        self.make_admin()
        for draft, text in [
            ({"base_url": "", "model": "m"}, "Sunucu adresini yazın."),
            ({"base_url": "ftp://x", "model": "m"}, "http://"),
            ({"base_url": "http://x.local/v1?key=1", "model": "m"}, "sorgu"),
            ({"base_url": "http://x.local", "model": " "}, "Model adını yazın."),
            ({"base_url": "http://x.local", "model": "m", "timeout_seconds": "0"}, "Bekleme süresi"),
            ({"base_url": "http://x.local", "model": "m", "temperature": "3"}, "Sıcaklık"),
            ({"base_url": "http://x.local", "model": "m", "request_options": "[1]"}, "JSON nesnesi"),
        ]:
            with self.assertRaises(ServiceError) as caught:
                self.ai.save_override(draft)
            self.assertIn(text, str(caught.exception))
        with self.assertRaises(ServiceError):
            self.ai.set_override_enabled(True)


if __name__ == "__main__":
    unittest.main()

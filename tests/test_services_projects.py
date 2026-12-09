"""Connecting, removing and refreshing REDCap projects from Settings."""

import json
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from redcap_client import RedcapAPIError, RedcapProject, user_context_from_external_module_payload
from services import app_info
from services.errors import ServiceError
from services.projects import ProjectService, build_redcap_token_secret_name
from settings_store import AppSettings, RedcapProjectToken
from tests.test_services_data_entry import FakeSecretsStore, FakeSettingsStore

TOKEN = "0123456789ABCDEF0123456789ABCDEF"
OTHER_TOKEN = "FEDCBA9876543210FEDCBA9876543210"
URL = "https://redcap.example.org/api/"


class FakeConnectClient:
    """REDCap as seen through one token."""

    projects = {TOKEN: RedcapProject("17", "Prostat"), OTHER_TOKEN: RedcapProject("23", "Böbrek")}
    error: Exception | None = None
    created: list = []

    def __init__(self, api_url, api_token, timeout_seconds=60):
        self.api_token = api_token
        FakeConnectClient.created.append((api_url, api_token))

    def get_project(self):
        if self.error is not None:
            raise self.error
        return self.projects.get(self.api_token)

    def get_external_module_user_context(self, **kwargs):
        return user_context_from_external_module_payload(
            {"username": "ayse", "data_access_group": "Merkez A", "api_import": True, "api_export": True, "app_admin": False}
        )

    def get_user_context(self):
        raise RedcapAPIError("not used")


class ConnectionFixture(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        FakeConnectClient.error = None
        FakeConnectClient.created = []
        self.runtime = SimpleNamespace(
            app_home=self.home,
            settings=AppSettings(),
            settings_store=FakeSettingsStore(),
            secrets_store=FakeSecretsStore(),
            app_config={"redcap_user_context": {"enabled": True}},
            inference_recommendation=SimpleNamespace(mode="local_ollama"),
        )
        self.service = ProjectService(self.runtime, client_factory=FakeConnectClient)
        self.configs: list[dict] = []
        patcher = mock.patch("services.projects.workspace_flow.ensure_project_config", side_effect=self.fake_config)
        self.ensure = patcher.start()
        self.addCleanup(patcher.stop)

    def fake_config(self, **kwargs):
        self.configs.append(kwargs)
        path = self.home / "projects" / kwargs["project_id"] / f"project_config_{kwargs['project_id']}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}", encoding="utf-8")
        return path

    def connect(self, token=TOKEN, url=URL):
        self.service.check_connection(token, url)
        return self.service.save_checked_connection()


class CheckConnectionTests(ConnectionFixture):
    def test_check_tells_project_and_user_and_saves_nothing(self) -> None:
        answer = self.service.check_connection(f"  {TOKEN}\n", URL)
        self.assertEqual(
            answer,
            {"projectId": "17", "projectName": "Prostat", "user": "ayse", "dagName": "Merkez A",
             "apiImport": True, "apiExport": True, "known": False},
        )
        self.assertEqual(self.runtime.settings.redcap.saved_project_tokens, [])
        self.assertEqual(self.runtime.secrets_store.values, {})
        self.assertEqual(self.runtime.settings_store.saved, 0)

    def test_something_that_is_not_a_token_is_refused_before_any_request(self) -> None:
        for bad in ("", "abc", TOKEN + "0", "Z" * 32):
            with self.assertRaises(ServiceError) as caught:
                self.service.check_connection(bad, URL)
            self.assertEqual(caught.exception.code, "bad_token")
        self.assertEqual(FakeConnectClient.created, [])

    def test_the_address_must_be_a_web_address(self) -> None:
        with self.assertRaises(ServiceError) as caught:
            self.service.check_connection(TOKEN, "redcap.example.org/api")
        self.assertEqual(caught.exception.code, "bad_api_url")
        with self.assertRaises(ServiceError) as caught:
            self.service.check_connection(TOKEN, "")
        self.assertEqual(caught.exception.code, "no_api_url")

    def test_an_address_set_by_the_institution_wins_over_the_page(self) -> None:
        self.runtime.app_config["redcap"] = {"api_url": "https://kurum.example/api/"}
        self.service.check_connection(TOKEN, "https://elsewhere.example/api/")
        self.assertEqual(FakeConnectClient.created, [("https://kurum.example/api/", TOKEN)])

    def test_server_answers_are_told_in_plain_words(self) -> None:
        cases = {
            "REDCap API request failed with HTTP 403: {\"error\":\"You do not have permissions to use the API\"}": "token_refused",
            "REDCap API request failed: [Errno 8] nodename nor servname provided": "unreachable",
            "REDCap API request failed. Tried these endpoints: a, b. Last HTTP 404: Not Found": "not_redcap",
            "REDCap API request failed with HTTP 500: {\"error\":\"Something odd\"}": "connect_failed",
        }
        for raw, code in cases.items():
            FakeConnectClient.error = RedcapAPIError(raw)
            with self.assertRaises(ServiceError) as caught:
                self.service.check_connection(TOKEN, URL)
            self.assertEqual(caught.exception.code, code, raw)
            self.assertNotIn(TOKEN, str(caught.exception))
        self.assertIn("Something odd", str(caught.exception))

    def test_a_token_without_a_project_is_refused(self) -> None:
        with self.assertRaises(ServiceError) as caught:
            self.service.check_connection("A" * 32, URL)
        self.assertEqual(caught.exception.code, "no_project_for_token")


class SaveConnectionTests(ConnectionFixture):
    def test_saving_keeps_the_token_as_a_secret_and_selects_the_project(self) -> None:
        result = self.connect()
        self.assertEqual(result, {"projectId": "17", "projectName": "Prostat", "replaced": False, "warning": None})
        settings = self.runtime.settings
        secret = build_redcap_token_secret_name("17")
        self.assertEqual(self.runtime.secrets_store.values, {secret: TOKEN})
        self.assertNotIn(TOKEN, json.dumps(asdict(settings)))
        self.assertEqual(settings.redcap.selected_project_id, "17")
        self.assertEqual(settings.redcap.api_url, URL)
        self.assertTrue(settings.first_run_completed)
        project = settings.redcap.saved_project_tokens[0]
        self.assertEqual((project.username, project.data_access_group, project.app_admin), ("ayse", "Merkez A", False))
        self.assertEqual(self.configs[0]["api_token"], TOKEN)
        # The project file gets no AI settings: AI comes from the REDCap module (services.ai),
        # and this computer's own settings may still name a server an older release set.
        self.assertNotIn("default_llm_settings", self.configs[0])
        self.assertTrue(settings.preferred_project_config_path.endswith("project_config_17.json"))
        info = self.service.session_info()
        self.assertTrue(info["connected"])
        self.assertEqual(info["project"], {"id": "17", "name": "Prostat"})

    def test_saving_needs_a_check_first_and_happens_once(self) -> None:
        with self.assertRaises(ServiceError) as caught:
            self.service.save_checked_connection()
        self.assertEqual(caught.exception.code, "not_checked")
        self.connect()
        with self.assertRaises(ServiceError):
            self.service.save_checked_connection()

    def test_a_failed_check_forgets_the_one_before(self) -> None:
        self.service.check_connection(TOKEN, URL)
        with self.assertRaises(ServiceError):
            self.service.check_connection("short", URL)
        with self.assertRaises(ServiceError):
            self.service.save_checked_connection()

    def test_a_new_token_for_a_saved_project_replaces_it(self) -> None:
        self.connect()
        self.connect(OTHER_TOKEN)
        self.assertEqual(self.service.check_connection(TOKEN, URL)["known"], True)
        result = self.service.save_checked_connection()
        self.assertTrue(result["replaced"])
        ids = [item.project_id for item in self.runtime.settings.redcap.saved_project_tokens]
        self.assertEqual(sorted(ids), ["17", "23"])
        self.assertEqual(self.runtime.settings.redcap.selected_project_id, "17")

    def test_project_is_kept_when_its_forms_cannot_be_downloaded(self) -> None:
        self.ensure.side_effect = RedcapAPIError("REDCap API request failed: timed out")
        result = self.connect()
        self.assertIn("Form tanımlarını yenile", result["warning"])
        self.assertEqual(self.runtime.settings.redcap.selected_project_id, "17")
        self.assertIsNone(self.runtime.settings.preferred_project_config_path)


class IntroTests(ConnectionFixture):
    """The one-time note on the new interface: for people who used an earlier release."""

    def test_someone_setting_the_app_up_in_the_new_interface_does_not_get_it(self) -> None:
        self.connect()
        self.assertTrue(self.runtime.settings.ui.web_intro_seen)
        self.assertFalse(self.service.session_info()["showIntro"])

    def test_someone_who_used_an_earlier_release_gets_it_once(self) -> None:
        self.connect()
        self.runtime.settings.ui.web_intro_seen = False  # as an earlier release left the settings
        self.assertTrue(self.service.session_info()["showIntro"])
        saved = self.runtime.settings_store.saved
        self.service.dismiss_intro()
        self.assertFalse(self.service.session_info()["showIntro"])
        self.assertEqual(self.runtime.settings_store.saved, saved + 1)
        self.service.dismiss_intro()
        self.assertEqual(self.runtime.settings_store.saved, saved + 1)

    def test_adding_another_project_later_does_not_hide_it(self) -> None:
        self.connect()
        self.runtime.settings.ui.web_intro_seen = False
        self.connect()
        self.assertTrue(self.service.session_info()["showIntro"])

    def test_not_without_a_project(self) -> None:
        self.runtime.settings.first_run_completed = True
        self.assertFalse(self.service.session_info()["showIntro"])


class RemoveProjectTests(ConnectionFixture):
    def test_removing_the_active_project_moves_to_another(self) -> None:
        self.connect(OTHER_TOKEN)
        self.connect(TOKEN)
        after = self.service.remove_project("17")
        self.assertEqual(after.project_id, "23")
        self.assertNotIn(build_redcap_token_secret_name("17"), self.runtime.secrets_store.values)
        self.assertIn(build_redcap_token_secret_name("23"), self.runtime.secrets_store.values)
        self.assertEqual(self.runtime.settings.redcap.selected_project_token_secret_name, build_redcap_token_secret_name("23"))

    def test_removing_another_project_keeps_the_active_one(self) -> None:
        self.connect(OTHER_TOKEN)
        self.connect(TOKEN)
        config = self.runtime.settings.preferred_project_config_path
        self.assertEqual(self.service.remove_project("23").project_id, "17")
        self.assertEqual(self.runtime.settings.preferred_project_config_path, config)

    def test_removing_the_last_project_leaves_nothing_connected(self) -> None:
        self.runtime.app_config["redcap"] = {"api_url": "https://kurum.example/api/"}
        self.connect()
        self.assertIsNone(self.service.remove_project("17"))
        redcap = self.runtime.settings.redcap
        self.assertEqual((redcap.selected_project_id, redcap.api_url), (None, "https://kurum.example/api/"))
        self.assertEqual(self.runtime.secrets_store.values, {})
        self.assertFalse(self.service.session_info()["connected"])
        with self.assertRaises(ServiceError):
            self.service.remove_project("17")


class RefreshMetadataTests(ConnectionFixture):
    def test_forms_are_downloaded_again_into_the_projects_file(self) -> None:
        self.connect()
        with mock.patch("services.projects.workspace_flow.refresh_project_metadata", return_value={"forms": 3, "fields": 40}) as refresh:
            self.assertEqual(self.service.refresh_metadata(), {"forms": 3, "fields": 40})
        path, = refresh.call_args.args
        self.assertEqual(path.name, "project_config_17.json")
        kwargs = dict(refresh.call_args.kwargs)
        from_module = kwargs.pop("module_repeating_setup")
        self.assertEqual(kwargs, {"api_url": URL, "api_token": TOKEN})
        self.assertIsNone(from_module(), "this module sends no repeat list")
        rows = [{"event_name": "tedavi_arm_1", "form_name": "birincil_kratif_tedavi"}]
        context = user_context_from_external_module_payload({"username": "ayse", "repeating_forms_events": rows})
        with mock.patch.object(FakeConnectClient, "get_external_module_user_context", return_value=context):
            self.assertEqual(from_module()["repeating_form_event_map"], {"birincil_kratif_tedavi": ["tedavi_arm_1"]})

    def test_a_project_file_outside_the_app_folder_is_left_alone(self) -> None:
        self.connect()
        outside = self.home.parent / f"{self.home.name}-own" / "config.json"
        self.ensure.side_effect = lambda **kwargs: outside
        with mock.patch("services.projects.workspace_flow.refresh_project_metadata") as refresh:
            with self.assertRaises(ServiceError) as caught:
                self.service.refresh_metadata()
        self.assertEqual(caught.exception.code, "config_not_managed")
        refresh.assert_not_called()

    def test_refresh_failures_are_told_in_plain_words(self) -> None:
        self.connect()
        with mock.patch(
            "services.projects.workspace_flow.refresh_project_metadata",
            side_effect=RedcapAPIError("REDCap API request failed with HTTP 403: {\"error\":\"no\"}"),
        ):
            with self.assertRaises(ServiceError) as caught:
                self.service.refresh_metadata()
        self.assertEqual(caught.exception.code, "token_refused")


class AppInfoTests(unittest.TestCase):
    UPDATES = {"release": {"version": "0.3.0", "updates": {"enabled": True, "manifest_url": "https://example.org/m.json"}}}

    def test_a_source_copy_does_not_offer_updates(self) -> None:
        with mock.patch("services.app_info.is_frozen_app", return_value=False):
            self.assertFalse(app_info.updates_here(self.UPDATES))
            with self.assertRaises(ServiceError) as caught:
                app_info.check_updates(self.UPDATES)
        self.assertEqual(caught.exception.code, "updates_off")

    def test_installed_copy_reports_a_newer_version(self) -> None:
        with (
            mock.patch("services.app_info.is_frozen_app", return_value=True),
            mock.patch("services.app_info.check_for_update", return_value={"version": "0.4.0", "notes": "Yeni ekran"}),
        ):
            self.assertEqual(
                app_info.check_updates(self.UPDATES),
                {"current": "0.3.0", "newer": True, "version": "0.4.0", "notes": "Yeni ekran"},
            )
        with (
            mock.patch("services.app_info.is_frozen_app", return_value=True),
            mock.patch("services.app_info.check_for_update", return_value=None),
        ):
            self.assertFalse(app_info.check_updates(self.UPDATES)["newer"])

    def test_an_unreachable_update_server_is_told_plainly(self) -> None:
        with (
            mock.patch("services.app_info.is_frozen_app", return_value=True),
            mock.patch("services.app_info.check_for_update", side_effect=OSError("offline")),
        ):
            with self.assertRaises(ServiceError) as caught:
                app_info.check_updates(self.UPDATES)
        self.assertEqual(caught.exception.code, "update_check_failed")

    def test_paths_point_into_the_data_folder(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            info = app_info.app_info(SimpleNamespace(app_home=Path(temp), app_config={}))
        self.assertEqual(info["dataDir"], temp)
        self.assertFalse(info["updates"])


if __name__ == "__main__":
    unittest.main()

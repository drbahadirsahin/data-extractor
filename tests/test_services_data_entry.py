import csv
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from data_entry_store import DataEntryStore, RedcapDataValue
from services.data_entry import data_entry_store_path
from services.data_entry_service import DataEntryService, evaluate_fields
from redcap_client import RedcapAPIError
from services.data_entry import project_record_id_field
from services.errors import ServiceError
from services.redcap_errors import explain_import_error
from services.projects import ProjectService, apply_user_context_to_project_token
from settings_store import AppSettings, RedcapProjectToken

PROJECT_ID = "17"


class FakeSecretsStore:
    def __init__(self, values=None):
        self.values = values or {}

    def get(self, key):
        return self.values.get(key)


class FakeSettingsStore:
    def __init__(self):
        self.saved = 0

    def save(self, settings):
        self.saved += 1


class FakeRedcapClient:
    calls: list = []
    behaviors: list = []
    error: Exception | None = None

    def __init__(self, api_url, api_token, timeout_seconds=60):
        self.api_token = api_token

    def import_records(self, records, *, overwrite_behavior="normal", return_content="ids", force_auto_number=False):
        if self.error is not None:
            raise self.error
        self.calls.append(records)
        self.behaviors.append(overwrite_behavior)
        return [str(record.get("record_id", "")) for record in records]


class FakeIdentityClient:
    created: list = []

    def __init__(self, config, api_token):
        self.config = config

    def create_record_by_tc(self, tc):
        self.created.append(tc)
        return SimpleNamespace(record_id="9001", created=True, raw={})


FIELDS = [
    # field_name, form, type, label, choices, validation, section, branching, required
    ("record_id", "hasta", "text", "Kayıt no", "", "", "", "", ""),
    ("hasta_ad", "hasta", "text", "Adı", "", "", "Kimlik", "", "y"),
    ("kilo", "hasta", "text", "Kilo", "", "integer", "Ölçümler", "", ""),
    ("boy", "hasta", "text", "Boy", "", "number", "", "", ""),
    ("kilo2", "hasta", "calc", "İki kat kilo", "[kilo]*2", "", "", "", ""),
    ("sigara", "hasta", "radio", "Sigara", "1, Evet | 0, Hayır", "", "", "", "y"),
    ("sigara_yil", "hasta", "text", "Kaç yıl", "", "integer", "", "[sigara] = '1'", "y"),
    ("eslik", "hasta", "checkbox", "Eşlik eden", "1, DM | 2, HT", "", "", "", ""),
    ("tani_tarihi", "hasta", "text", "Tanı tarihi", "", "date_ymd", "", "", ""),
    ("psa", "lab", "text", "PSA", "", "number", "", "", ""),
]


def write_project(app_home: Path) -> Path:
    project_dir = app_home / "projects" / PROJECT_ID
    project_dir.mkdir(parents=True, exist_ok=True)
    columns = [
        "field_name",
        "form_name",
        "field_type",
        "field_label",
        "select_choices_or_calculations",
        "text_validation_type_or_show_slider_number",
        "section_header",
        "branching_logic",
        "required_field",
    ]
    with (project_dir / "dictionary.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(columns)
        writer.writerows(FIELDS)
    config_path = project_dir / f"project_config_{PROJECT_ID}.json"
    config_path.write_text(
        json.dumps(
            {
                "project_name": "Demo",
                "project_id": PROJECT_ID,
                "dictionary_path": "dictionary.csv",
                "target_forms": ["hasta", "lab"],
                "target_fields": [],
                "form_labels": {"hasta": "Hasta bilgileri", "lab": "Laboratuvar"},
                "repeating_forms": ["lab"],
                "dictionary_legend": {
                    "field_name": "field_name",
                    "form_name": "form_name",
                    "field_type": "field_type",
                    "field_label": "field_label",
                    "choices": "select_choices_or_calculations",
                    "text_validation": "text_validation_type_or_show_slider_number",
                    "section_header": "section_header",
                    "branching_logic": "branching_logic",
                    "required": "required_field",
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return config_path


def build_runtime(app_home: Path, config_path: Path):
    settings = AppSettings()
    settings.ui.language = "tr"
    settings.preferred_project_config_path = str(config_path)
    settings.redcap.selected_project_id = PROJECT_ID
    settings.redcap.selected_project_name = "Demo"
    settings.redcap.selected_project_token_secret_name = "redcap_api_token_17"
    settings.redcap.saved_project_tokens = [
        RedcapProjectToken(
            api_url="https://redcap.example/api/",
            project_id=PROJECT_ID,
            project_name="Demo",
            token_secret_name="redcap_api_token_17",
        )
    ]
    return SimpleNamespace(
        app_home=app_home,
        settings=settings,
        settings_store=FakeSettingsStore(),
        app_config={},
        secrets_store=FakeSecretsStore({"redcap_api_token_17": "secret"}),
    )


def remote(record, field, value, **extra):
    return RedcapDataValue(
        project_id=PROJECT_ID,
        event_id="",
        record=record,
        field_name=field,
        value=value,
        remote_updated_at="2026-05-24T10:00:00Z",
        **extra,
    )


class DataEntryServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.app_home = Path(self.temp.name)
        config_path = write_project(self.app_home)
        self.store = DataEntryStore(data_entry_store_path(self.app_home))
        self.store.initialize()
        self.store.upsert_remote_values(
            [
                remote("1", "record_id", "1"),
                remote("1", "hasta_ad", "AB"),
                remote("1", "kilo", "70"),
                remote("1", "sigara", "1"),
                remote("2", "record_id", "2"),
                remote("2", "hasta_ad", "CD"),
            ]
        )
        self.runtime = build_runtime(self.app_home, config_path)
        FakeRedcapClient.calls = []
        FakeRedcapClient.behaviors = []
        FakeRedcapClient.error = None
        FakeIdentityClient.created = []
        self.service = DataEntryService(
            self.runtime,
            redcap_client_factory=FakeRedcapClient,
            identity_client_factory=FakeIdentityClient,
        )

    def tearDown(self) -> None:
        self.temp.cleanup()

    def form_key(self, record: str, form: str) -> str:
        tree = self.service.record_tree(record)
        for event in tree["events"]:
            for instance in event["instances"]:
                for item in instance["forms"]:
                    if item["name"] == form and item["items"]:
                        return item["items"][0]["key"]
        raise AssertionError(f"form {form} not in tree")

    def test_lists_records_with_state(self) -> None:
        records = {item["id"]: item for item in self.service.list_records()}
        self.assertEqual(set(records), {"1", "2"})
        self.assertEqual(records["1"]["state"], "synced")
        self.assertEqual(records["1"]["pending"], 0)

    def test_record_tree_lists_forms_and_empty_repeating_form(self) -> None:
        tree = self.service.record_tree("1")
        forms = {form["name"]: form for event in tree["events"] for inst in event["instances"] for form in inst["forms"]}
        self.assertEqual(forms["hasta"]["items"][0]["status"], "partial")  # sigara_yil required and empty
        self.assertTrue(forms["lab"]["repeating"])
        self.assertEqual(forms["lab"]["items"], [])
        self.assertTrue(any(o["kind"] == "form" and o["form"] == "lab" for o in tree["repeatOptions"]))
        self.assertEqual(tree["state"], "synced")

    def test_form_maps_field_types_sections_and_required(self) -> None:
        form = self.service.form("1", self.form_key("1", "hasta"))
        fields = {field["name"]: field for section in form["sections"] for field in section["fields"]}
        self.assertEqual(fields["kilo"]["type"], "integer")
        self.assertEqual(fields["boy"]["type"], "number")
        self.assertEqual(fields["kilo2"]["type"], "calc")
        self.assertEqual(fields["sigara"]["type"], "radio")
        self.assertEqual(fields["eslik"]["type"], "checkbox")
        self.assertEqual(fields["tani_tarihi"]["type"], "date")
        self.assertTrue(fields["hasta_ad"]["req"])
        self.assertFalse(fields["kilo2"]["req"])
        self.assertIn("Kimlik", [section["title"] for section in form["sections"]])
        self.assertEqual(form["values"]["hasta_ad"], "AB")
        self.assertEqual(form["calc"]["kilo2"], "140")

    def test_evaluate_applies_branching_calc_and_status(self) -> None:
        key = self.form_key("1", "hasta")
        values = self.service.form("1", key)["values"]
        result = self.service.evaluate("1", key, {**values, "sigara": "0"})
        self.assertFalse(result["visible"]["sigara_yil"])
        self.assertEqual(result["status"], "complete")
        result = self.service.evaluate("1", key, {**values, "sigara": "1", "kilo": "40"})
        self.assertTrue(result["visible"]["sigara_yil"])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["missing"], 1)
        self.assertEqual(result["calc"]["kilo2"], "80")

    def test_save_skips_hidden_fields_and_expands_checkboxes(self) -> None:
        key = self.form_key("1", "hasta")
        values = self.service.form("1", key)["values"]
        values.update({"hasta_ad": "EF", "sigara": "0", "sigara_yil": "5", "eslik": ["2"]})
        result = self.service.save_form("1", key, values)
        pending = {item["field_name"]: item["new_value"] for item in self.store.pending_changes(PROJECT_ID)}
        self.assertEqual(pending.get("hasta_ad"), "EF")
        self.assertEqual(pending.get("sigara"), "0")
        self.assertNotIn("sigara_yil", pending)
        self.assertEqual(pending.get("eslik___2"), "1")
        self.assertEqual(result["changed"], len(pending))
        records = {item["id"]: item for item in self.service.list_records()}
        self.assertEqual(records["1"]["state"], "pending")

    def test_send_imports_and_clears_pending_but_skips_conflicts(self) -> None:
        for record in ("1", "2"):
            key = self.form_key(record, "hasta")
            values = self.service.form(record, key)["values"]
            self.service.save_form(record, key, {**values, "hasta_ad": "ZZ"})
        self.store.mark_record_conflicts(project_id=PROJECT_ID, records=["2"])
        result = self.service.send()
        self.assertEqual(result["sent"], 1)
        self.assertEqual(result["skippedConflicts"], 1)
        self.assertEqual(result["failed"], [])
        self.assertEqual(len(FakeRedcapClient.calls), 1)
        self.assertEqual(FakeRedcapClient.calls[0][0]["hasta_ad"], "ZZ")
        remaining = self.store.pending_changes(PROJECT_ID)
        self.assertEqual({item["record"] for item in remaining}, {"2"})

    def edit_name(self, record: str, value: str) -> None:
        key = self.form_key(record, "hasta")
        values = self.service.form(record, key)["values"]
        self.service.save_form(record, key, {**values, "hasta_ad": value})

    def test_record_id_field_comes_from_the_dictionary(self) -> None:
        bundle = self.service.bundle()
        self.assertEqual(project_record_id_field(bundle, {}), "record_id")
        self.assertEqual(project_record_id_field(bundle, {"data_entry": {"record_id_field": "kayit"}}), "kayit")

    def test_cleared_values_are_sent_with_overwrite(self) -> None:
        self.edit_name("1", "")
        self.service.send()
        self.assertEqual(FakeRedcapClient.calls[0][0]["hasta_ad"], "")
        self.assertEqual(FakeRedcapClient.behaviors, ["overwrite"])

    def test_refused_send_is_explained_remembered_and_cleared_after_success(self) -> None:
        self.edit_name("1", "ZZ")
        FakeRedcapClient.error = RedcapAPIError(
            'REDCap API request failed with HTTP 400: {"error":"The following fields were not found in the project as real data fields: hasta_ad"}'
        )
        result = self.service.send()
        self.assertEqual(result["sent"], 0)
        self.assertEqual(result["failed"][0]["reason"], "fields")
        self.assertIn("hasta_ad", result["failed"][0]["detail"])
        listed = {item["id"]: item for item in self.service.list_records()}
        self.assertEqual(listed["1"]["state"], "failed")
        self.assertEqual(listed["1"]["sendError"]["reason"], "fields")
        self.assertEqual(self.service.record_tree("1")["sendError"]["reason"], "fields")
        FakeRedcapClient.error = None
        self.assertEqual(self.service.send()["sent"], 1)
        self.assertEqual(self.service.send_failures(), {})
        self.assertEqual({item["id"]: item for item in self.service.list_records()}["1"]["state"], "synced")

    def test_discarding_changes_restores_the_synced_values(self) -> None:
        self.edit_name("1", "ZZ")
        self.edit_name("1", "YY")
        self.assertEqual(self.service.discard_changes("1"), {"discarded": 2})
        key = self.form_key("1", "hasta")
        self.assertEqual(self.service.form("1", key)["values"]["hasta_ad"], "AB")
        self.assertEqual(self.store.pending_changes(PROJECT_ID), [])
        self.assertEqual({item["id"]: item for item in self.service.list_records()}["1"]["state"], "synced")

    def test_import_errors_get_plain_explanations(self) -> None:
        dag = explain_import_error('HTTP 400: {"error":"Record 5 belongs to a Data Access Group you are not assigned to"}')
        self.assertEqual(dag["reason"], "dag")
        self.assertEqual(explain_import_error("REDCap API request failed: timed out")["reason"], "network")
        self.assertEqual(explain_import_error("something odd")["reason"], "other")

    def test_create_record_validates_number_and_calls_registry(self) -> None:
        with self.assertRaises(ServiceError):
            self.service.create_record("123")
        result = self.service.create_record("10000000146")
        self.assertEqual(result, {"id": "9001", "created": True, "tcMasked": result["tcMasked"]})
        self.assertNotIn("10000000146", result["tcMasked"])
        self.assertEqual(FakeIdentityClient.created, ["10000000146"])

    def test_add_repeat_creates_an_editable_instance(self) -> None:
        added = self.service.add_repeat("1", "form", "", "lab")
        form = self.service.form("1", added["key"])
        self.assertEqual(form["form"], "lab")
        self.assertTrue(form["repeating"])
        self.service.save_form("1", added["key"], {"psa": "4.2"})
        tree = self.service.record_tree("1")
        lab = [f for e in tree["events"] for i in e["instances"] for f in i["forms"] if f["name"] == "lab"][0]
        self.assertEqual(len(lab["items"]), 1)

    def test_missing_token_is_a_user_message(self) -> None:
        self.runtime.secrets_store = FakeSecretsStore({})
        with self.assertRaises(ServiceError) as caught:
            self.service.send()
        self.assertEqual(caught.exception.code, "no_token")

    def test_evaluate_fields_without_values_is_empty(self) -> None:
        model = self.service.record_model("2")
        section = next(s for s in model.sections if s.form_name == "lab" or s.form_name == "hasta")
        self.assertEqual(evaluate_fields(section.fields, {})["status"], "empty")


# Three groups: A (active) and B can be switched to, C cannot.
DAG_OPTIONS = [("a_grubu", "1", "A Merkezi"), ("b_grubu", "2", "B Merkezi"), ("c_grubu", "3", "C Merkezi")]


def dag_context(active_unique):
    options = [
        SimpleNamespace(
            data_access_group_unique_name=unique,
            data_access_group_id=dag_id,
            data_access_group=name,
            active=unique == active_unique,
            switchable=unique != "c_grubu",
            no_assignment=False,
        )
        for unique, dag_id, name in DAG_OPTIONS
    ]
    active = next(option for option in options if option.active)
    return SimpleNamespace(
        username="dr.test",
        data_access_group_id=active.data_access_group_id,
        data_access_group=active.data_access_group,
        data_access_group_unique_name=active.data_access_group_unique_name,
        can_switch_data_access_group=True,
        available_data_access_groups=options,
    )


class FakeDagClient:
    switches: list = []

    def __init__(self, **kwargs):
        pass

    def set_external_module_user_dag(self, *, prefix, action, data_access_group_unique_name, dag_group_id, data_access_group):
        self.switches.append(data_access_group_unique_name)
        return dag_context(data_access_group_unique_name)


class MultiGroupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.app_home = Path(self.temp.name)
        config_path = write_project(self.app_home)
        self.store = DataEntryStore(data_entry_store_path(self.app_home))
        self.store.initialize()
        self.store.upsert_remote_values(
            [
                remote("1", "record_id", "1", dag_unique_name="a_grubu"),
                remote("1", "hasta_ad", "AB", dag_unique_name="a_grubu"),
                remote("2", "record_id", "2", dag_unique_name="b_grubu"),
                remote("2", "hasta_ad", "CD", dag_unique_name="b_grubu"),
                remote("3", "record_id", "3", dag_unique_name="c_grubu"),
            ]
        )
        self.runtime = build_runtime(self.app_home, config_path)
        self.runtime.app_config = {"redcap_user_context": {"enabled": True}}
        apply_user_context_to_project_token(self.runtime.settings.redcap.saved_project_tokens[0], dag_context("a_grubu"))
        FakeDagClient.switches = []
        FakeIdentityClient.created = []
        self.projects = ProjectService(self.runtime, client_factory=FakeDagClient)
        self.imports: list[tuple[str | None, str]] = []
        service_ref = self

        class RecordingClient(FakeRedcapClient):
            def import_records(self, records, **kwargs):
                service_ref.imports.append((service_ref.projects.active_dag_id(), records[0]["record_id"]))
                return []

        self.service = DataEntryService(
            self.runtime,
            projects=self.projects,
            redcap_client_factory=RecordingClient,
            identity_client_factory=FakeIdentityClient,
            sync_client_factory=lambda config, token: object(),
        )

    def tearDown(self) -> None:
        self.temp.cleanup()

    def listed(self) -> set[str]:
        return {item["id"] for item in self.service.list_records()}

    def edit_name(self, record: str) -> None:
        tree = self.service.record_tree(record)
        key = next(
            item["key"]
            for event in tree["events"]
            for instance in event["instances"]
            for form in instance["forms"]
            if form["name"] == "hasta"
            for item in form["items"]
        )
        values = self.service.form(record, key)["values"]
        self.service.save_form(record, key, {**values, "hasta_ad": "ZZ"})

    def test_selection_starts_with_the_active_group_and_lists_its_records(self) -> None:
        self.assertEqual(self.service.dag_selection(), ["a_grubu"])
        self.assertEqual(self.listed(), {"1"})
        self.assertTrue(self.projects.session_info()["canSwitchDag"])

    def test_several_groups_list_their_records_together(self) -> None:
        self.assertEqual(self.service.set_dag_selection(["b_grubu", "a_grubu"]), ["a_grubu", "b_grubu"])
        self.assertEqual(self.listed(), {"1", "2"})
        self.assertEqual(self.service.dag_selection(), ["a_grubu", "b_grubu"])
        self.assertEqual(FakeDagClient.switches, [], "choosing groups must not touch the server")

    def test_selection_needs_one_allowed_group(self) -> None:
        with self.assertRaises(ServiceError):
            self.service.set_dag_selection([])
        with self.assertRaises(ServiceError):
            self.service.set_dag_selection(["a_grubu", "c_grubu"])
        self.assertEqual(self.service.dag_selection(), ["a_grubu"])

    def test_without_switch_rights_only_the_active_group_is_selectable(self) -> None:
        self.runtime.settings.redcap.saved_project_tokens[0].can_switch_data_access_group = False
        self.assertEqual(self.service.selectable_dag_ids(), ["a_grubu"])
        with self.assertRaises(ServiceError):
            self.service.set_dag_selection(["b_grubu"])

    def test_sync_visits_each_selected_group_and_returns_to_the_active_one(self) -> None:
        self.service.set_dag_selection(["a_grubu", "b_grubu"])
        visited = []
        projects = self.projects

        class FakeSync:
            def __init__(self, store, client):
                pass

            def sync_read_only(self):
                visited.append(projects.active_dag_id())
                return SimpleNamespace(manifest_records=2, pulled_records=["x"], conflict_records=[], values_updated=3)

        progress = []
        with mock.patch("services.data_entry_service.DataEntrySyncService", FakeSync):
            result = self.service.sync(lambda *values: progress.append(values))
        self.assertEqual(visited, ["a_grubu", "b_grubu"])
        self.assertEqual(self.projects.active_dag_id(), "a_grubu")
        self.assertEqual(FakeDagClient.switches, ["b_grubu", "a_grubu"])
        self.assertEqual((result["checked"], result["pulled"], result["values"]), (4, 2, 6))
        self.assertEqual([item[:3] for item in progress], [("dag", 0, 2), ("dag", 1, 2)])

    def test_sync_returns_to_the_active_group_after_a_failure(self) -> None:
        self.service.set_dag_selection(["a_grubu", "b_grubu"])

        class FailingSync:
            def __init__(self, store, client):
                pass

            def sync_read_only(self):
                raise RuntimeError("network down")

        with mock.patch("services.data_entry_service.DataEntrySyncService", FailingSync):
            with self.assertRaises(RuntimeError):
                self.service.sync()
        self.assertEqual(self.projects.active_dag_id(), "a_grubu")

    def test_send_moves_to_each_record_group(self) -> None:
        self.service.set_dag_selection(["a_grubu", "b_grubu"])
        self.edit_name("2")
        self.edit_name("1")
        result = self.service.send()
        self.assertEqual(result["failed"], [])
        self.assertEqual(sorted(self.imports), [("a_grubu", "1"), ("b_grubu", "2")])
        self.assertEqual(self.imports[0], ("a_grubu", "1"), "the active group goes first")
        self.assertEqual(self.projects.active_dag_id(), "a_grubu")
        self.assertEqual(self.store.pending_changes(PROJECT_ID), [])

    def test_unsent_records_outside_the_chosen_groups_stay_listed(self) -> None:
        self.service.set_dag_selection(["a_grubu", "b_grubu"])
        self.edit_name("2")
        self.service.set_dag_selection(["a_grubu"])
        self.assertEqual(self.listed(), {"1", "2"})
        self.assertEqual(self.service.list_records("zzz"), [])

    def test_send_reports_records_of_a_group_it_cannot_enter(self) -> None:
        self.store.set_record_dag(PROJECT_ID, "3", "c_grubu")
        self.edit_name("3")
        result = self.service.send()
        self.assertEqual([item["record"] for item in result["failed"]], ["3"])
        self.assertEqual(self.imports, [])
        self.assertEqual(len(self.store.pending_changes(PROJECT_ID)), 1)

    def test_new_record_in_another_group_is_tagged_and_kept_in_view(self) -> None:
        result = self.service.create_record("10000000146", "b_grubu")
        self.assertTrue(result["created"])
        self.assertEqual(FakeDagClient.switches, ["b_grubu", "a_grubu"])
        self.assertEqual(self.projects.active_dag_id(), "a_grubu")
        self.assertEqual(self.service.dag_selection(), ["a_grubu", "b_grubu"])
        records = {item["id"]: item for item in self.service.list_records()}
        self.assertEqual(records["9001"]["dag"], "b_grubu")
        self.assertEqual(self.service.record_tree("9001")["dag"], "b_grubu")


class ProjectServiceTests(unittest.TestCase):
    def test_session_without_project_is_not_connected(self) -> None:
        runtime = SimpleNamespace(
            settings=AppSettings(), settings_store=FakeSettingsStore(), secrets_store=FakeSecretsStore(), app_config={}
        )
        service = ProjectService(runtime)
        self.assertFalse(service.session_info()["connected"])
        with self.assertRaises(ServiceError):
            service.require_current()

    def test_session_lists_project_and_selects_it(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            runtime = build_runtime(Path(temp_dir), Path(temp_dir) / "x.json")
            calls = []

            class NoContextClient:
                def __init__(self, **kwargs):
                    calls.append(kwargs)

                def get_external_module_user_context(self, **kwargs):
                    raise RuntimeError("offline")

            service = ProjectService(runtime, client_factory=NoContextClient)
            info = service.session_info()
            self.assertTrue(info["connected"])
            self.assertEqual(info["project"], {"id": PROJECT_ID, "name": "Demo"})
            service.select_project(PROJECT_ID)
            self.assertEqual(runtime.settings_store.saved, 1)
            with self.assertRaises(ServiceError):
                service.select_project("999")


if __name__ == "__main__":
    unittest.main()

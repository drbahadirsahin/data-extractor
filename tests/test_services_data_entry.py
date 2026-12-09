import csv
import json
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from data_entry_store import DataEntryStore, RedcapDataValue, RemoteRecordManifest
from data_entry_sync_client import RecordDataResponse, SyncManifestResponse
from services.data_entry import data_entry_store_path
from services.data_entry_service import DataEntryService, evaluate_fields
from redcap_client import RedcapAPIError, user_context_from_external_module_payload
from services.data_entry import project_record_id_field
from services.errors import ServiceError
from services.redcap_errors import explain_import_error
from services.projects import ProjectService, apply_user_context_to_project_token
from settings_store import AppSettings, RedcapProjectToken
from tests.identity_fakes import FakeIdentityServer, valid_tc

PROJECT_ID = "17"


class FakeSecretsStore:
    def __init__(self, values=None):
        self.values = values or {}

    def get(self, key, default=None):
        return self.values.get(key, default)

    def set(self, key, value):
        self.values[key] = value

    def delete(self, key):
        self.values.pop(key, None)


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


class FakeRecordSource:
    """get-record-data for the few records the identity server matches."""

    values: dict = {}

    def __init__(self, config, api_token):
        pass

    def get_record_data(self, *, records=None, fields=None, events=None, since=None):
        found = [value for record in records or [] for value in self.values.get(str(record), [])]
        return RecordDataResponse(project_id=PROJECT_ID, values=found, raw={})


TC_NEW = valid_tc("123456789")
TC_KNOWN = valid_tc("234567891")
TC_HIDDEN = valid_tc("345678912")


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


class ServiceFixture(unittest.TestCase):
    """A demo project with two synced records, a fake REDCap and a fake identity server."""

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
        # Each sync downloads the form definitions again; here REDCap is not there to ask.
        refresh = mock.patch.object(ProjectService, "refresh_metadata", return_value={"forms": 1, "fields": 1, "repeatError": None})
        self.refresh_metadata = refresh.start()
        self.addCleanup(refresh.stop)
        self.runtime = build_runtime(self.app_home, config_path)
        FakeRedcapClient.calls = []
        FakeRedcapClient.behaviors = []
        FakeRedcapClient.error = None
        FakeRecordSource.values = {}
        self.identity = FakeIdentityServer()
        self.service = DataEntryService(
            self.runtime,
            redcap_client_factory=FakeRedcapClient,
            identity_client_factory=self.identity.factory,
            sync_client_factory=FakeRecordSource,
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


class DataEntryServiceTests(ServiceFixture):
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
        duplicate = explain_import_error(
            '"5-1","patient_identifier","<value>","Duplicate value for the Secondary Unique Field (i.e. ""patient_identifier""). '
            'This value cannot be imported because another record already has this same value for this field."'
        )
        self.assertEqual(duplicate["reason"], "duplicate")
        self.assertIn("(patient_identifier)", duplicate["message"])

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


class QuietSync:
    """A record download that finds nothing new."""

    def __init__(self, store, client):
        pass

    def sync_read_only(self):
        return SimpleNamespace(manifest_records=0, pulled_records=[], conflict_records=[], values_updated=0)


class FormDefinitionChangeTests(ServiceFixture):
    """REDCap's form design changes after this computer downloaded it."""

    def set_repeating(self, forms: list[str]) -> None:
        path = self.app_home / "projects" / PROJECT_ID / f"project_config_{PROJECT_ID}.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["repeating_forms"] = forms
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        self.service.invalidate()

    def lab_key(self, record: str, instance: str) -> str:
        for event in self.service.record_tree(record)["events"]:
            for inst in event["instances"]:
                for form in inst["forms"]:
                    for item in form["items"]:
                        if form["name"] == "lab" and item["fi"] == instance:
                            return item["key"]
        raise AssertionError(f"lab {instance!r} not in record {record}")

    def test_each_sync_downloads_the_form_definitions(self) -> None:
        with mock.patch("services.data_entry_service.DataEntrySyncService", QuietSync):
            self.assertIsNone(self.service.sync()["metadataError"])
            self.assertEqual(self.refresh_metadata.call_count, 1)
            self.refresh_metadata.return_value = {"forms": 2, "fields": 10, "repeatError": "You do not have permissions to use the API"}
            self.assertIn("You do not have permissions", self.service.sync()["metadataError"])
            self.refresh_metadata.side_effect = ServiceError("Form tanımları yenilenemedi: sunucuya ulaşılamadı.", code="metadata_refresh_failed")
            result = self.service.sync()
        self.assertIn("ulaşılamadı", result["metadataError"])
        self.assertIn("lastSync", result, "the records were still synced")

    def test_edits_made_before_a_form_turned_repeating_go_to_a_new_instance(self) -> None:
        self.store.upsert_remote_values([remote("1", "psa", "4.2", repeat_instrument="lab", instance="1")])
        self.set_repeating([])  # this computer's definitions are from before "lab" repeated
        self.service.save_form("1", self.lab_key("1", ""), {"psa": "7.5"})
        self.service.save_form("2", self.lab_key("2", ""), {"psa": "3"})
        unnumbered = {(item["record"], item["repeat_instrument"], item["instance"]) for item in self.store.pending_changes(PROJECT_ID)}
        self.assertEqual(unnumbered, {("1", "", ""), ("2", "", "")})

        self.set_repeating(["lab"])  # the next sync brings the new definitions
        tree = self.service.record_tree("1")
        moved = {
            (item["record"], item["field_name"], item["repeat_instrument"], item["instance"], item["new_value"])
            for item in self.store.pending_changes(PROJECT_ID)
        }
        self.assertEqual(moved, {("1", "psa", "lab", "2", "7.5"), ("2", "psa", "lab", "1", "3")})
        self.assertEqual((tree["sendError"]["reason"], tree["state"]), ("moved", "pending"))
        self.assertIn("“Laboratuvar” formunun 2. kopyasına", tree["sendError"]["message"])
        self.assertEqual(self.service.form("1", self.lab_key("1", "1"))["values"]["psa"], "4.2", "the server's instance is untouched")
        self.assertEqual(self.service.form("1", self.lab_key("1", "2"))["values"]["psa"], "7.5")
        self.assertFalse(any(row["instance"] == "" and row["field_name"] == "psa" and row["value"] for row in self.store.redcap_data_rows(PROJECT_ID)))

        result = self.service.send()
        rows = [row for call in FakeRedcapClient.calls for row in call]
        self.assertEqual(result["failed"], [])
        self.assertIn({"record_id": "1", "redcap_repeat_instrument": "lab", "redcap_repeat_instance": "2", "psa": "7.5"}, rows)
        self.assertIn({"record_id": "2", "redcap_repeat_instrument": "lab", "redcap_repeat_instance": "1", "psa": "3"}, rows)
        self.assertEqual(self.service.send_failures(), {})

    def test_moved_edits_can_still_be_undone(self) -> None:
        self.set_repeating([])
        self.service.save_form("2", self.lab_key("2", ""), {"psa": "3"})
        self.set_repeating(["lab"])
        self.service.record_tree("2")
        self.assertEqual(self.service.discard_changes("2"), {"discarded": 1})
        self.assertEqual(self.store.pending_changes(PROJECT_ID), [])
        self.assertFalse([row for row in self.store.redcap_data_rows(PROJECT_ID, "2") if row["field_name"] == "psa"])

    def test_an_impossible_date_is_not_sent(self) -> None:
        self.service.save_form("1", self.form_key("1", "hasta"), {"tani_tarihi": "0232-03-12"})
        result = self.service.send()
        self.assertEqual(FakeRedcapClient.calls, [])
        self.assertEqual(result["failed"][0]["reason"], "value")
        self.assertIn("Tanı tarihi (0232-03-12)", result["failed"][0]["message"])
        self.service.save_form("1", self.form_key("1", "hasta"), {"tani_tarihi": "2025-03-12"})
        self.assertEqual(self.service.send()["failed"], [])


class ConflictSource(FakeRecordSource):
    """REDCap after someone else changed record 1: its values now and its change time."""

    stamp = "2026-12-09T12:00:00Z"

    def get_sync_manifest(self, *, since=None):
        records = [RemoteRecordManifest(project_id=PROJECT_ID, record=record, remote_updated_at=self.stamp) for record in self.values]
        return SyncManifestResponse(project_id=PROJECT_ID, dag_unique_name=None, identity_hash_updated_at=None, records=records, raw={})


class ConflictTests(ServiceFixture):
    """A record changed in REDCap while edits made here waited to be sent."""

    def setUp(self) -> None:
        super().setUp()
        self.service.sync_client_factory = ConflictSource
        key = self.form_key("1", "hasta")
        self.service.save_form("1", key, {"kilo": "72", "boy": "180", "tani_tarihi": "2025-03-14"})
        self.store.mark_record_conflicts(project_id=PROJECT_ID, records=["1"])
        FakeRecordSource.values = {
            "1": [
                remote("1", "record_id", "1"),
                remote("1", "hasta_ad", "AB"),
                remote("1", "kilo", "75"),  # changed in REDCap too, differently
                remote("1", "boy", ""),
                remote("1", "sigara", "0"),  # changed in REDCap only
                remote("1", "tani_tarihi", "2025-03-14"),  # entered in both places alike
            ]
        }

    def keys(self, review: dict, kind: str) -> dict[str, tuple]:
        return {item["label"]: (item["baseText"], item["serverText"], item["localText"]) for item in review[kind]}

    def test_the_comparison_sorts_the_values(self) -> None:
        self.assertEqual(self.service.record_tree("1")["state"], "conflict")
        review = self.service.conflict_review("1")
        self.assertEqual(self.keys(review, "both"), {"Kilo": ("70", "75", "72")})
        self.assertEqual(self.keys(review, "mine"), {"Boy": ("", "", "180")})
        self.assertEqual(self.keys(review, "server"), {"Sigara": ("Evet", "Hayır", None)})
        self.assertEqual(review["same"], 1)
        self.assertEqual(review["both"][0]["formLabel"], "Hasta bilgileri")

    def test_taking_redcaps_value_keeps_the_other_edits(self) -> None:
        review = self.service.conflict_review("1")
        result = self.service.resolve_conflict("1", [review["both"][0]["key"]], [])
        self.assertEqual(result, {"kept": 1, "fromServer": 2})
        pending = {(item["field_name"], item["new_value"], item["old_value"]) for item in self.store.pending_changes(PROJECT_ID)}
        self.assertEqual(pending, {("boy", "180", "")})
        values = self.service.form("1", self.form_key("1", "hasta"))["values"]
        self.assertEqual((values["kilo"], values["boy"], values["sigara"], values["tani_tarihi"]), ("75", "180", "0", "2025-03-14"))
        self.assertEqual(self.service.record_tree("1")["state"], "pending")
        # The next sync sees REDCap's time as already known: no conflict again.
        self.assertEqual(self.store.record_remote_updated_at(PROJECT_ID, "1"), ConflictSource.stamp)
        delta = self.store.compare_remote_manifest([RemoteRecordManifest(project_id=PROJECT_ID, record="1", remote_updated_at=ConflictSource.stamp)])
        self.assertEqual((delta.conflicts, delta.unchanged), ([], ["1"]))
        self.service.send()
        self.assertEqual([row for call in FakeRedcapClient.calls for row in call], [{"record_id": "1", "boy": "180"}])

    def test_keeping_my_value_sends_it_over_redcaps(self) -> None:
        review = self.service.conflict_review("1")
        self.service.resolve_conflict("1", [], [review["both"][0]["key"]])
        pending = {(item["field_name"], item["new_value"], item["old_value"]) for item in self.store.pending_changes(PROJECT_ID)}
        self.assertEqual(pending, {("kilo", "72", "75"), ("boy", "180", "")})
        self.service.discard_changes("1")
        values = self.service.form("1", self.form_key("1", "hasta"))["values"]
        self.assertEqual((values["kilo"], values["boy"]), ("75", ""), "undoing now returns to REDCap's values")

    def test_choices_must_cover_every_disputed_value(self) -> None:
        with self.assertRaises(ServiceError) as caught:
            self.service.resolve_conflict("1", [], [])
        self.assertEqual(caught.exception.code, "no_conflict_review")
        self.service.conflict_review("1")
        with self.assertRaises(ServiceError) as caught:
            self.service.resolve_conflict("1", [], [])
        self.assertEqual(caught.exception.code, "conflict_choice_missing")
        self.assertEqual(self.service.record_tree("1")["state"], "conflict")

    def test_dates_are_shown_day_first(self) -> None:
        FakeRecordSource.values["1"][-1] = remote("1", "tani_tarihi", "2025-03-15")
        review = self.service.conflict_review("1")
        self.assertEqual(self.keys(review, "both")["Tanı tarihi"], ("", "15.03.2025", "14.03.2025"))

    def test_a_record_gone_from_redcap_is_said_so(self) -> None:
        FakeRecordSource.values = {}
        with self.assertRaises(ServiceError) as caught:
            self.service.conflict_review("1")
        self.assertEqual(caught.exception.code, "record_not_on_server")


class FakeDagClient:
    switches: list = []

    def __init__(self, **kwargs):
        pass

    def set_external_module_user_dag(self, *, prefix, action, data_access_group_unique_name, dag_group_id, data_access_group):
        self.switches.append(data_access_group_unique_name)
        return dag_context(data_access_group_unique_name)


class PatientIdentityTests(ServiceFixture):
    """New records by T.C. kimlik no: local index, identity server, offline provisional records."""

    def project(self):
        return self.service.projects.require_current()

    def register(self) -> None:
        self.service.identity.device(self.project())

    def edit(self, record: str, **changes) -> None:
        key = self.form_key(record, "hasta")
        values = self.service.form(record, key)["values"]
        self.service.save_form(record, key, {**values, **changes})

    def assert_number_not_stored(self, tc: str) -> None:
        for path in self.app_home.rglob("*"):
            if path.is_file():
                self.assertNotIn(tc.encode(), path.read_bytes(), path.name)
        self.assertNotIn(tc, json.dumps(self.runtime.secrets_store.values))

    def test_a_bad_number_is_refused_before_anything_is_asked(self) -> None:
        for bad in ("123", "12345678901"):
            with self.assertRaises(ServiceError) as caught:
                self.service.create_record(bad)
            self.assertEqual(caught.exception.code, "bad_tc")
        self.assertEqual(self.identity.calls, [])

    def test_new_patient_gets_a_record_once(self) -> None:
        result = self.service.create_record(TC_NEW)
        self.assertEqual((result["outcome"], result["created"]), ("created", True))
        record = result["id"]
        self.assertEqual(self.identity.record_of(TC_NEW), record)
        self.assertEqual(self.identity.calls, ["register-device", "resolve-identity", "resolve-identity"])

        again = self.service.create_record(TC_NEW)
        self.assertEqual((again["outcome"], again["id"], again["created"]), ("existing", record, False))
        self.assertEqual(len(self.identity.calls), 3, "a patient known here opens without the server")
        self.assertEqual([item["id"] for item in self.service.list_records(TC_NEW)], [record])
        self.assert_number_not_stored(TC_NEW)

    def test_device_is_registered_once_and_kept_with_the_secrets(self) -> None:
        self.service.create_record(TC_NEW)
        self.service.create_record(TC_KNOWN)
        self.assertEqual(self.identity.calls.count("register-device"), 1)
        names = [name for name in self.runtime.secrets_store.values if name.startswith("identity_device::")]
        self.assertEqual(names, ["identity_device::redcap.example::project-17"])

    def test_patient_known_to_the_server_opens_the_existing_record(self) -> None:
        self.identity.add_patient("7", TC_KNOWN)
        FakeRecordSource.values = {"7": [remote("7", "record_id", "7"), remote("7", "hasta_ad", "GH")]}
        result = self.service.create_record(TC_KNOWN)
        self.assertEqual((result["outcome"], result["id"], result["created"]), ("existing", "7", False))
        self.assertEqual(len(self.identity.links), 1, "nothing new on the server")
        self.assertIn("7", {item["id"] for item in self.service.list_records()})
        self.assertEqual([item["id"] for item in self.service.list_records(TC_KNOWN)], ["7"])

    def test_patient_in_a_group_the_user_cannot_see_is_only_reported(self) -> None:
        self.identity.allowed_groups = {None}
        self.identity.add_patient("55", TC_HIDDEN, group="9")
        result = self.service.create_record(TC_HIDDEN)
        self.assertEqual(result, {"outcome": "inaccessible", "id": None, "record": "55", "created": False})
        self.assertEqual(len(self.identity.links), 1)
        self.assertNotIn("55", {item["id"] for item in self.service.list_records()})

    def test_without_registration_offline_says_what_to_do(self) -> None:
        self.identity.offline = True
        with self.assertRaises(ServiceError) as caught:
            self.service.create_record(TC_NEW)
        self.assertEqual(caught.exception.code, "device_unregistered")

    def test_offline_record_is_provisional_until_sent(self) -> None:
        self.register()
        self.identity.offline = True
        result = self.service.create_record(TC_NEW)
        provisional = result["id"]
        self.assertEqual((result["outcome"], result["provisional"]), ("provisional", True))
        self.assertTrue(provisional.startswith("G-"))
        self.edit(provisional, hasta_ad="YZ", kilo="81")
        listed = {item["id"]: item for item in self.service.list_records()}
        self.assertTrue(listed[provisional]["provisional"])
        self.assertEqual([item["id"] for item in self.service.list_records(TC_NEW)], [provisional])
        self.assertEqual(self.service.create_record(TC_NEW)["id"], provisional, "found again offline")

        offline_send = self.service.send()
        self.assertEqual([item["record"] for item in offline_send["failed"]], [provisional])
        self.assertEqual(FakeRedcapClient.calls, [], "never sent under its local name")
        self.assertIn("ulaşılamadı", self.service.record_tree(provisional)["provisional"]["error"])

        self.identity.offline = False
        result = self.service.send()
        record = self.identity.record_of(TC_NEW)
        self.assertEqual(result["identity"]["created"], [{"from": provisional, "record": record}])
        self.assertEqual(result["failed"], [])
        sent = {key: value for rows in FakeRedcapClient.calls for row in rows for key, value in row.items()}
        self.assertEqual((sent["record_id"], sent["hasta_ad"], sent["kilo"]), (record, "YZ", "81"))
        listed = {item["id"]: item for item in self.service.list_records()}
        self.assertNotIn(provisional, listed)
        self.assertFalse(listed[record]["provisional"])
        self.assertEqual(self.service.send_failures(), {})
        self.assert_number_not_stored(TC_NEW)

    def test_offline_patient_who_had_a_record_is_merged_for_review(self) -> None:
        self.register()
        self.identity.add_patient("1", TC_KNOWN)
        self.identity.offline = True
        provisional = self.service.create_record(TC_KNOWN)["id"]
        self.edit(provisional, hasta_ad="AB", kilo="72", boy="180")

        self.identity.offline = False
        result = self.service.send()

        self.assertEqual(result["identity"]["merged"], [{"from": provisional, "record": "1", "differences": 1}])
        self.assertEqual(FakeRedcapClient.calls, [], "held back until reviewed")
        tree = self.service.record_tree("1")
        self.assertEqual(tree["state"], "review")
        differences = tree["mergeReview"]["differences"]
        self.assertEqual([(d["field_name"], d["label"], d["server"], d["local"]) for d in differences], [("kilo", "Kilo", "70", "72")])
        self.assertEqual({item["id"]: item["state"] for item in self.service.list_records()}["1"], "review")

        self.assertEqual(self.service.resolve_merge("1", [differences[0]["key"]]), {"keptServer": 1})
        self.assertIsNone(self.service.record_tree("1")["mergeReview"])
        self.service.send()
        sent = {key: value for rows in FakeRedcapClient.calls for row in rows for key, value in row.items()}
        self.assertEqual(sent.get("boy"), "180")
        self.assertNotIn("kilo", sent, "the REDCap value was kept")
        self.assertNotIn(provisional, {item["id"] for item in self.service.list_records()})

    def test_offline_patient_in_a_hidden_group_is_removed_on_send(self) -> None:
        self.register()
        self.identity.allowed_groups = {None}
        self.identity.add_patient("55", TC_HIDDEN, group="9")
        self.identity.offline = True
        provisional = self.service.create_record(TC_HIDDEN)["id"]
        self.edit(provisional, hasta_ad="QQ")

        self.identity.offline = False
        result = self.service.send()

        self.assertEqual(result["identity"]["removed"], [{"from": provisional, "record": "55"}])
        self.assertEqual(FakeRedcapClient.calls, [])
        self.assertEqual(self.store.pending_changes(PROJECT_ID), [])
        self.assertNotIn(provisional, {item["id"] for item in self.service.list_records()})
        self.assertEqual(len(self.identity.links), 1)

    def test_sync_downloads_the_identity_index(self) -> None:
        self.identity.add_patient("2", TC_KNOWN)

        class QuietSync:
            def __init__(self, store, client):
                pass

            def sync_read_only(self):
                return SimpleNamespace(manifest_records=0, pulled_records=[], conflict_records=[], values_updated=0)

        with mock.patch("services.data_entry_service.DataEntrySyncService", QuietSync):
            result = self.service.sync()
            self.assertEqual((result["identities"], result["identityError"]), (1, None))
            self.assertEqual([item["id"] for item in self.service.list_records(TC_KNOWN)], ["2"])

            self.identity.rotate(bytes(32))
            result = self.service.sync()
        self.assertEqual(result["identities"], 1)
        self.assertEqual(self.store.records_with_identity(PROJECT_ID), {"2"})
        self.assertEqual([item["id"] for item in self.service.list_records(TC_KNOWN)], ["2"], "found with the new key")

    def test_sync_still_works_when_the_identity_server_refuses(self) -> None:
        self.register()
        self.identity.revoked.update(self.identity.devices)

        class QuietSync:
            def __init__(self, store, client):
                pass

            def sync_read_only(self):
                return SimpleNamespace(manifest_records=0, pulled_records=[], conflict_records=[], values_updated=0)

        with mock.patch("services.data_entry_service.DataEntrySyncService", QuietSync):
            result = self.service.sync()
        self.assertIn("yöneticisi", result["identityError"])

    def test_revoked_device_is_refused_and_not_registered_again(self) -> None:
        self.register()
        self.identity.revoked.update(self.identity.devices)
        with self.assertRaises(ServiceError) as caught:
            self.service.create_record(TC_NEW)
        self.assertEqual(caught.exception.code, "device_revoked")
        self.assertEqual(len(self.identity.devices), 1)


class LinkIdentityTests(ServiceFixture):
    """Binding records that exist without a patient identity (the old ones) to their T.C."""

    def setUp(self) -> None:
        super().setUp()
        self.identity.add_record("1")
        self.identity.add_record("2")

    def test_linking_binds_the_record_on_the_server_and_here(self) -> None:
        self.assertEqual(self.service.record_tree("1")["identity"], "none")
        self.assertEqual(self.service.link_identity("1", TC_KNOWN), {"outcome": "attached", "record": "1"})
        self.assertEqual(self.identity.record_of(TC_KNOWN), "1")
        self.assertEqual(self.service.record_tree("1")["identity"], "linked")
        self.assertEqual({item["id"]: item["identity"] for item in self.service.list_records()}["1"], "linked")
        self.assertEqual([item["id"] for item in self.service.list_records(TC_KNOWN)], ["1"])
        self.assertEqual(self.service.create_record(TC_KNOWN)["id"], "1", "a new record is not opened for this patient")
        self.assertEqual(self.service.link_identity("1", TC_KNOWN)["outcome"], "unchanged")

    def test_a_patient_with_another_record_is_not_linked_twice(self) -> None:
        self.service.link_identity("1", TC_KNOWN)
        self.assertEqual(self.service.link_identity("2", TC_KNOWN), {"outcome": "duplicate", "record": "1", "accessible": True})
        self.assertEqual(self.service.record_tree("2")["identity"], "none")

        self.identity.allowed_groups = {None}
        self.identity.add_patient("55", TC_HIDDEN, group="9")
        self.assertEqual(self.service.link_identity("2", TC_HIDDEN), {"outcome": "duplicate", "record": "55", "accessible": False})

    def test_a_record_bound_to_another_patient_is_only_rebound_when_asked(self) -> None:
        self.service.link_identity("1", TC_KNOWN)
        self.assertEqual(self.service.link_identity("1", TC_NEW), {"outcome": "other_identity", "record": "1"})
        self.assertEqual(self.identity.record_of(TC_KNOWN), "1")

        self.assertEqual(self.service.link_identity("1", TC_NEW, replace=True), {"outcome": "replaced", "record": "1"})
        self.assertEqual(self.identity.record_of(TC_NEW), "1")
        self.assertEqual([item["id"] for item in self.service.list_records(TC_NEW)], ["1"])
        self.assertEqual(self.service.list_records(TC_KNOWN), [])

    def test_linking_needs_the_server_and_a_real_record(self) -> None:
        with self.assertRaises(ServiceError) as caught:
            self.service.link_identity("1", "12345678901")
        self.assertEqual(caught.exception.code, "bad_tc")

        with self.assertRaises(ServiceError) as caught:
            self.service.link_identity("404", TC_KNOWN)
        self.assertEqual(caught.exception.code, "record_not_found")

        self.identity.offline = True
        with self.assertRaises(ServiceError) as caught:
            self.service.link_identity("1", TC_KNOWN)
        self.assertEqual(caught.exception.code, "offline")
        self.assertEqual(self.service.record_tree("1")["identity"], "none")

    def test_a_provisional_record_already_has_its_patient(self) -> None:
        self.register_device()
        self.identity.offline = True
        provisional = self.service.create_record(TC_NEW)["id"]
        self.assertEqual(self.service.record_tree(provisional)["identity"], "provisional")
        with self.assertRaises(ServiceError) as caught:
            self.service.link_identity(provisional, TC_KNOWN)
        self.assertEqual(caught.exception.code, "provisional")

    def test_the_number_is_not_stored(self) -> None:
        self.service.link_identity("1", TC_KNOWN)
        for path in self.app_home.rglob("*"):
            if path.is_file():
                self.assertNotIn(TC_KNOWN.encode(), path.read_bytes(), path.name)

    def register_device(self) -> None:
        self.service.identity.device(self.service.projects.require_current())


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
        # Each sync downloads the form definitions again; here REDCap is not there to ask.
        refresh = mock.patch.object(ProjectService, "refresh_metadata", return_value={"forms": 1, "fields": 1, "repeatError": None})
        self.refresh_metadata = refresh.start()
        self.addCleanup(refresh.stop)
        self.runtime = build_runtime(self.app_home, config_path)
        self.runtime.app_config = {"redcap_user_context": {"enabled": True}}
        apply_user_context_to_project_token(self.runtime.settings.redcap.saved_project_tokens[0], dag_context("a_grubu"))
        FakeDagClient.switches = []
        self.projects = ProjectService(self.runtime, client_factory=FakeDagClient)
        group_ids = {unique: dag_id for unique, dag_id, _name in DAG_OPTIONS}
        self.identity = FakeIdentityServer(active_group=lambda: group_ids.get(self.projects.active_dag_id()))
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
            identity_client_factory=self.identity.factory,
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
        result = self.service.create_record(TC_NEW, "b_grubu")
        self.assertTrue(result["created"])
        record = result["id"]
        self.assertEqual(self.identity.groups[record], "2", "created while the chosen group was active")
        self.assertEqual(FakeDagClient.switches, ["b_grubu", "a_grubu"])
        self.assertEqual(self.projects.active_dag_id(), "a_grubu")
        self.assertEqual(self.service.dag_selection(), ["a_grubu", "b_grubu"])
        records = {item["id"]: item for item in self.service.list_records()}
        self.assertEqual(records[record]["dag"], "b_grubu")
        self.assertEqual(self.service.record_tree(record)["dag"], "b_grubu")

    def test_record_opened_offline_is_created_in_its_group_on_send(self) -> None:
        self.service.identity.device(self.projects.require_current())
        self.identity.offline = True
        provisional = self.service.create_record(TC_NEW, "b_grubu")["id"]
        self.assertEqual(FakeDagClient.switches, [], "nothing to switch while offline")
        self.edit_name(provisional)

        self.identity.offline = False
        result = self.service.send()

        record = result["identity"]["created"][0]["record"]
        self.assertEqual(result["identity"]["created"], [{"from": provisional, "record": record}])
        self.assertEqual(self.identity.groups[record], "2")
        self.assertEqual(self.imports, [("b_grubu", record)])
        self.assertEqual(self.projects.active_dag_id(), "a_grubu")
        self.assertEqual(self.store.pending_changes(PROJECT_ID), [])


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

    def test_administrator_tools_follow_the_servers_list(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            runtime = build_runtime(Path(temp_dir), Path(temp_dir) / "x.json")
            runtime.app_config = {"redcap_user_context": {"enabled": True}}
            answer = {"username": "admin", "api_import": True, "api_export": True, "app_admin": True}

            class ContextClient:
                def __init__(self, **kwargs):
                    pass

                def get_external_module_user_context(self, **kwargs):
                    if answer is None:
                        raise RuntimeError("offline")
                    return user_context_from_external_module_payload(dict(answer))

            service = ProjectService(runtime, client_factory=ContextClient)
            shown = lambda: (service.session_info()["isAdmin"], service.session_info()["canBulkLink"])  # noqa: E731
            self.assertEqual(shown(), (False, False))  # nothing known yet: nothing shown

            self.assertTrue(service.refresh_user_context())
            self.assertEqual(shown(), (True, True))
            saved = RedcapProjectToken.from_dict(asdict(runtime.settings.redcap.saved_project_tokens[0]))
            self.assertEqual((saved.app_admin, saved.api_import), (True, True))

            answer = None  # offline: the saved answer stays
            self.assertFalse(service.refresh_user_context())
            self.assertEqual(shown(), (True, True))

            answer = {"username": "admin", "api_import": False, "app_admin": True}
            service.refresh_user_context()
            self.assertEqual(shown(), (True, False))  # no API import here: no bulk upload

            answer = {"username": "admin", "api_import": True, "app_admin": False}
            service.refresh_user_context()
            self.assertEqual(shown(), (False, False))  # taken off the list on the server


if __name__ == "__main__":
    unittest.main()

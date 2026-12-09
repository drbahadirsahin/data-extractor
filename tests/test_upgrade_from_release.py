"""A data folder the last release (v0.2.0-early.1) left behind opens in this version with
nothing lost: the connected project, its records, and edits not yet sent to REDCap.

``tests/fixtures/release_0_2_0/`` was written by v0.2.0-early.1's own code for a synthetic
project 900 against a stand-in REDCap: connect the project, download its dictionary, sync
three records, then edit two fields without sending them. The database is kept as SQL text
(``data_entry.sql``, schema 2); the REDCap token is written here, not kept in the repository.
The release's cloud AI service is in the settings and the project file on purpose (with a
neutral address): it must never be used again.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from runtime_context import bootstrap_runtime
from services.data_entry_service import DataEntryService
from services.projects import ProjectService
from webshell.api import WebApi

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "release_0_2_0"
TOKEN = "0123456789ABCDEF0123456789ABCDEF"
TOKEN_SECRET = "redcap_project_900_token"


class Offline:
    """Identity and sync servers that cannot be reached."""

    def __init__(self, *args, **kwargs) -> None:
        pass

    def __getattr__(self, name):
        def unreachable(*args, **kwargs):
            raise OSError("offline")

        return unreachable


class RecordingRedcap:
    imports: list[list[dict]] = []

    def __init__(self, api_url, api_token, timeout_seconds=60) -> None:
        assert api_token == TOKEN

    def import_records(self, records, **kwargs):
        RecordingRedcap.imports.append(records)
        return [str(record.get("record_id", "")) for record in records]


class UpgradeFromReleaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name) / "data"
        shutil.copytree(FIXTURE, self.home, ignore=shutil.ignore_patterns("data_entry.sql"))
        db = sqlite3.connect(self.home / "data_entry.sqlite3")
        db.executescript((FIXTURE / "data_entry.sql").read_text(encoding="utf-8"))
        db.close()
        (self.home / "secrets.json").write_text(
            json.dumps({TOKEN_SECRET: TOKEN, "llm_gateway_client_token": "old-gateway-client-token"}), encoding="utf-8"
        )
        RecordingRedcap.imports = []
        runtime = bootstrap_runtime(self.home)
        projects = ProjectService(runtime, client_factory=Offline)
        data = DataEntryService(
            runtime,
            projects=projects,
            redcap_client_factory=RecordingRedcap,
            identity_client_factory=Offline,
            sync_client_factory=Offline,
        )
        self.api = WebApi(runtime, projects=projects, data=data)

    def form_value(self, record: str, form: str, field: str) -> tuple[str, bool]:
        state = self.api.form(record, form)
        return state["values"].get(field), field in state["dirtyFields"]

    def test_the_project_is_still_connected(self) -> None:
        session = self.api.session()
        self.assertTrue(session["connected"])
        self.assertEqual(session["project"], {"id": "900", "name": "Sentetik Yükseltme Çalışması"})
        self.assertEqual(session["user"], "sentetik_kullanici")

    def test_records_and_unsent_edits_are_kept(self) -> None:
        records = {item["id"]: item["pending"] for item in self.api.records()}
        self.assertEqual(records, {"1": 0, "2": 1, "3": 1})
        self.assertEqual(self.form_value("2", "takip", "notlar"), ("Gönderilmemiş sentetik not", True))
        self.assertEqual(self.form_value("3", "takip", "psa"), ("5.6", True))
        self.assertEqual(self.form_value("1", "takip", "psa"), ("7.4", False))
        self.assertEqual(self.form_value("1", "demografi", "cinsiyet"), ("1", False))

    def test_the_database_moves_to_the_new_layout(self) -> None:
        self.api.records()
        db = sqlite3.connect(self.home / "data_entry.sqlite3")
        self.addCleanup(db.close)
        version = db.execute("SELECT value FROM data_entry_meta WHERE key = 'schema_version'").fetchone()[0]
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertEqual(version, "3")
        self.assertNotIn("identity_hash_map", tables)  # the release's hashes cannot be matched any more
        self.assertTrue({"identity_index", "provisional_records"} <= tables)

    def test_unsent_edits_reach_redcap_once_sent(self) -> None:
        result = self.api.send()
        self.assertEqual((result["sent"], result["failed"]), (2, []))
        sent = sorted((row["record_id"], key, value) for batch in RecordingRedcap.imports for row in batch
                      for key, value in row.items() if key != "record_id")
        self.assertEqual(sent, [("2", "notlar", "Gönderilmemiş sentetik not"), ("3", "psa", "5.6")])
        self.assertEqual({item["id"]: item["pending"] for item in self.api.records()}, {"1": 0, "2": 0, "3": 0})

    def test_the_new_interface_is_introduced_once(self) -> None:
        self.assertTrue(self.api.session()["showIntro"])
        self.api.dismiss_intro()
        self.assertFalse(self.api.session()["showIntro"])
        again = WebApi(bootstrap_runtime(self.home))
        self.assertFalse(again.session()["showIntro"])

    def test_the_old_cloud_ai_service_is_never_used(self) -> None:
        status = self.api.ai_status()
        self.assertEqual((status["source"], status["ready"]), ("none", False))
        self.assertNotIn("llm-gateway.example", json.dumps(status))


if __name__ == "__main__":
    unittest.main()

import sqlite3
import tempfile
import unittest
from pathlib import Path

from data_entry_store import (
    DataEntryStore,
    IdentityIndexEntry,
    RedcapDataValue,
    RemoteRecordManifest,
)


class DataEntryStoreTests(unittest.TestCase):
    def test_initialize_creates_schema(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = DataEntryStore(Path(temp_dir) / "data_entry.sqlite3")
            store.initialize()

            self.assertEqual(store.schema_version(), 3)

            with store.connect() as db:
                row = db.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'view' AND name = 'redcap_data'"
                ).fetchone()
            self.assertIsNotNone(row)

    def test_the_first_call_prepares_the_database(self) -> None:
        # After an update, sending or checking a patient may come before the record list.
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "data_entry.sqlite3"
            with sqlite3.connect(path) as db:
                db.executescript(
                    """
                    CREATE TABLE data_entry_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                    INSERT INTO data_entry_meta VALUES ('schema_version', '2');
                    CREATE TABLE identity_hash_map (project_id TEXT, tc_hash TEXT, record TEXT);
                    """
                )
            db.close()
            store = DataEntryStore(path)
            self.assertEqual(store.provisional_records("17"), [])
            self.assertIsNone(store.record_for_identity_value("17", "v", "k"))
            self.assertEqual(store.schema_version(), 3)
            with store.connect() as db:
                tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            self.assertNotIn("identity_hash_map", tables)

    def test_identity_index_round_trip_is_per_key(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = DataEntryStore(Path(temp_dir) / "data_entry.sqlite3")
            store.initialize()

            count = store.replace_identity_index(
                "17",
                [IdentityIndexEntry(record="1001", value="v-1"), IdentityIndexEntry(record="1002", value="v-2")],
                "key-a",
            )

            self.assertEqual(count, 2)
            self.assertEqual(store.record_for_identity_value("17", "v-1", "key-a"), "1001")
            self.assertIsNone(store.record_for_identity_value("17", "v-1", "key-b"))
            self.assertIsNone(store.record_for_identity_value("17", "missing", "key-a"))

            store.replace_identity_index("17", [IdentityIndexEntry(record="1002", value="v-2")], "key-a")
            self.assertIsNone(store.record_for_identity_value("17", "v-1", "key-a"))

            store.set_identity_value("17", "1003", "v-2", "key-a")
            self.assertEqual(store.record_for_identity_value("17", "v-2", "key-a"), "1003")

            store.clear_identity_data("key-a")
            self.assertEqual(store.records_with_identity("17"), set())

    def test_rename_record_moves_a_provisional_record_to_its_redcap_name(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = DataEntryStore(Path(temp_dir) / "data_entry.sqlite3")
            store.initialize()
            store.add_provisional_record("17", "G-ABC123", value="v", sealed="s", key_id="k", dag_id="marmara")
            store.set_record_dag("17", "G-ABC123", "marmara")
            store.queue_local_change(project_id="17", record="G-ABC123", field_name="record_id", new_value="G-ABC123")
            store.queue_local_change(project_id="17", record="G-ABC123", field_name="hasta_ad", new_value="AB")

            store.rename_record("17", "G-ABC123", "42", record_id_field="record_id")

            self.assertEqual(store.provisional_records("17"), [])
            pending = {item["field_name"]: item for item in store.pending_changes("17")}
            self.assertEqual({item["record"] for item in pending.values()}, {"42"})
            self.assertEqual(pending["record_id"]["new_value"], "42")
            self.assertEqual(pending["hasta_ad"]["new_value"], "AB")
            with store.connect() as db:
                state = db.execute("SELECT record, dag_unique_name FROM record_sync_state WHERE project_id = '17'").fetchall()
            self.assertEqual([(row["record"], row["dag_unique_name"]) for row in state], [("42", "marmara")])

    def test_merge_moves_edits_onto_the_existing_record_and_reports_differences(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = DataEntryStore(Path(temp_dir) / "data_entry.sqlite3")
            store.initialize()
            store.upsert_remote_values(
                [
                    RedcapDataValue(project_id="17", event_id="", record="7", field_name="kilo", value="70"),
                    RedcapDataValue(project_id="17", event_id="", record="7", field_name="boy", value="170"),
                ]
            )
            store.add_provisional_record("17", "G-1", value="v", sealed="s", key_id="k", dag_id=None)
            store.queue_local_change(project_id="17", record="G-1", field_name="record_id", new_value="G-1")
            store.queue_local_change(project_id="17", record="G-1", field_name="kilo", new_value="72")
            store.queue_local_change(project_id="17", record="G-1", field_name="boy", new_value="170")
            store.queue_local_change(project_id="17", record="G-1", field_name="tani", new_value="DM")

            differences = store.merge_record_into("17", "G-1", "7", skip_fields=["record_id"])

            self.assertEqual([(d["field_name"], d["server"], d["local"]) for d in differences], [("kilo", "70", "72")])
            pending = {item["field_name"]: item for item in store.pending_changes("17")}
            self.assertEqual(set(pending), {"kilo", "tani"})
            self.assertEqual({item["record"] for item in pending.values()}, {"7"})
            self.assertEqual(pending["kilo"]["old_value"], "70")
            self.assertEqual(store.provisional_records("17"), [])

            undone = store.discard_field_changes("17", "7", [("", "kilo", "", "")])
            self.assertEqual(undone, 1)
            self.assertEqual({item["field_name"] for item in store.pending_changes("17")}, {"tani"})
            with store.connect() as db:
                kilo = db.execute("SELECT value FROM redcap_data_values WHERE record = '7' AND field_name = 'kilo'").fetchone()
            self.assertEqual(kilo["value"], "70")

    def test_redcap_data_values_are_available_through_redcap_data_view(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = DataEntryStore(Path(temp_dir) / "data_entry.sqlite3")
            store.initialize()

            store.upsert_remote_values(
                [
                    RedcapDataValue(
                        project_id="17",
                        event_id=None,
                        record="1",
                        field_name="hasta_ad",
                        value="AB",
                        remote_updated_at="2026-05-24T10:00:00Z",
                    ),
                    RedcapDataValue(
                        project_id="17",
                        event_id=None,
                        record="1",
                        field_name="hasta_soyad",
                        value="CD",
                        remote_updated_at="2026-05-24T10:00:00Z",
                    ),
                ]
            )

            rows = store.redcap_data_rows("17", "1")
            self.assertEqual(
                [(row["field_name"], row["value"]) for row in rows],
                [("hasta_ad", "AB"), ("hasta_soyad", "CD")],
            )

            with store.connect() as db:
                view_rows = db.execute(
                    """
                    SELECT project_id, event_id, record, field_name, value, instance
                    FROM redcap_data
                    WHERE project_id = '17' AND record = '1'
                    ORDER BY field_name
                    """
                ).fetchall()
            self.assertEqual(view_rows[0]["field_name"], "hasta_ad")
            self.assertEqual(view_rows[0]["event_id"], "")
            self.assertEqual(view_rows[0]["instance"], "")

    def test_queue_local_change_marks_record_dirty_and_pending(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = DataEntryStore(Path(temp_dir) / "data_entry.sqlite3")
            store.initialize()
            store.upsert_remote_values(
                [
                    RedcapDataValue(
                        project_id="17",
                        event_id="",
                        record="1",
                        field_name="hasta_ad",
                        value="AB",
                        remote_updated_at="2026-05-24T10:00:00Z",
                    )
                ]
            )

            change_id = store.queue_local_change(
                project_id="17",
                record="1",
                field_name="hasta_ad",
                new_value="EF",
                base_remote_updated_at="2026-05-24T10:00:00Z",
            )

            self.assertGreater(change_id, 0)
            pending = store.pending_changes("17")
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0]["old_value"], "AB")
            self.assertEqual(pending[0]["new_value"], "EF")

            rows = store.redcap_data_rows("17", "1")
            self.assertEqual(rows[0]["value"], "EF")

            with store.connect() as db:
                state = db.execute(
                    "SELECT dirty FROM record_sync_state WHERE project_id = '17' AND record = '1'"
                ).fetchone()
            self.assertEqual(state["dirty"], 1)

    def test_compare_remote_manifest_detects_pull_and_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = DataEntryStore(Path(temp_dir) / "data_entry.sqlite3")
            store.initialize()
            store.upsert_remote_values(
                [
                    RedcapDataValue(
                        project_id="17",
                        event_id="",
                        record="clean",
                        field_name="hasta_ad",
                        value="AB",
                        remote_updated_at="2026-05-24T10:00:00Z",
                    ),
                    RedcapDataValue(
                        project_id="17",
                        event_id="",
                        record="dirty",
                        field_name="hasta_ad",
                        value="CD",
                        remote_updated_at="2026-05-24T10:00:00Z",
                    ),
                    RedcapDataValue(
                        project_id="17",
                        event_id="",
                        record="same",
                        field_name="hasta_ad",
                        value="EF",
                        remote_updated_at="2026-05-24T10:00:00Z",
                    ),
                ]
            )
            store.queue_local_change(
                project_id="17",
                record="dirty",
                field_name="hasta_ad",
                new_value="GH",
                base_remote_updated_at="2026-05-24T10:00:00Z",
            )

            delta = store.compare_remote_manifest(
                [
                    RemoteRecordManifest(
                        project_id="17",
                        record="clean",
                        remote_updated_at="2026-05-24T11:00:00Z",
                    ),
                    RemoteRecordManifest(
                        project_id="17",
                        record="dirty",
                        remote_updated_at="2026-05-24T11:00:00Z",
                    ),
                    RemoteRecordManifest(
                        project_id="17",
                        record="same",
                        remote_updated_at="2026-05-24T10:00:00Z",
                    ),
                    RemoteRecordManifest(
                        project_id="17",
                        record="new",
                        remote_updated_at="2026-05-24T11:00:00Z",
                    ),
                ]
            )

            self.assertEqual(delta.to_pull, ["clean", "new"])
            self.assertEqual(delta.conflicts, ["dirty"])
            self.assertEqual(delta.unchanged, ["same"])


if __name__ == "__main__":
    unittest.main()

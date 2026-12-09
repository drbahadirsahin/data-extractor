from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterable


SCHEMA_VERSION = 3


@dataclass(frozen=True)
class IdentityIndexEntry:
    """One record of this device's offline identity index (see identity_crypto.py)."""

    record: str
    value: str
    updated_at: str | None = None


@dataclass(frozen=True)
class RedcapDataValue:
    project_id: str
    event_id: str | None
    record: str
    field_name: str
    value: str
    repeat_instrument: str | None = None
    instance: str | None = None
    dag_unique_name: str | None = None
    remote_updated_at: str | None = None


@dataclass(frozen=True)
class RemoteRecordManifest:
    project_id: str
    record: str
    remote_updated_at: str
    dag_unique_name: str | None = None
    record_last_modified_at: str | None = None
    identity_hash_updated_at: str | None = None


@dataclass(frozen=True)
class SyncDelta:
    to_pull: list[str]
    conflicts: list[str]
    unchanged: list[str]


class DataEntryStore:
    """
    SQLite-backed local cache for the upcoming REDCap data-entry mode.

    The main value table intentionally mirrors REDCap's redcap_data shape:
    project_id, event_id, record, field_name, value, instance. Extra sync columns
    live next to those fields so later UI and dynamic-query work can reuse the
    same local data model without committing to the final form renderer yet.
    """

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self._ready = False

    def initialize(self) -> None:
        """Create the tables and bring an older release's database up to this layout.

        Runs on the first ``connect`` too, so no call can meet a database still in an older
        layout: after an update, sending or checking a patient may come before the record list.
        """
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._open() as db:
            db.executescript(
                """
                PRAGMA foreign_keys = ON;

                CREATE TABLE IF NOT EXISTS data_entry_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS project_context (
                    project_id TEXT PRIMARY KEY,
                    project_title TEXT,
                    username TEXT,
                    dag_unique_name TEXT,
                    context_json TEXT NOT NULL DEFAULT '{}',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS record_sync_state (
                    project_id TEXT NOT NULL,
                    record TEXT NOT NULL,
                    dag_unique_name TEXT,
                    remote_updated_at TEXT,
                    local_updated_at TEXT,
                    last_synced_at TEXT,
                    dirty INTEGER NOT NULL DEFAULT 0,
                    conflict INTEGER NOT NULL DEFAULT 0,
                    deleted_remote INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (project_id, record)
                );

                CREATE TABLE IF NOT EXISTS redcap_data_values (
                    project_id TEXT NOT NULL,
                    event_id TEXT NOT NULL DEFAULT '',
                    record TEXT NOT NULL,
                    field_name TEXT NOT NULL,
                    value TEXT NOT NULL DEFAULT '',
                    repeat_instrument TEXT NOT NULL DEFAULT '',
                    instance TEXT NOT NULL DEFAULT '',
                    dag_unique_name TEXT,
                    remote_updated_at TEXT,
                    local_updated_at TEXT,
                    source TEXT NOT NULL DEFAULT 'remote',
                    dirty INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (project_id, event_id, record, field_name, repeat_instrument, instance)
                );

                CREATE VIEW IF NOT EXISTS redcap_data AS
                    SELECT project_id, event_id, record, field_name, value, repeat_instrument, instance
                    FROM redcap_data_values;

                -- This device's identity index: v = HMAC(device key, identity key) per record.
                -- It holds no T.C. number and is useless without this device's key.
                CREATE TABLE IF NOT EXISTS identity_index (
                    project_id TEXT NOT NULL,
                    record TEXT NOT NULL,
                    value TEXT NOT NULL,
                    key_id TEXT NOT NULL,
                    remote_updated_at TEXT,
                    last_synced_at TEXT NOT NULL,
                    PRIMARY KEY (project_id, record)
                );

                -- Records entered while the server could not be reached. They wait here with
                -- the identity sealed for the server until it says create, merge or refuse.
                CREATE TABLE IF NOT EXISTS provisional_records (
                    project_id TEXT NOT NULL,
                    record TEXT NOT NULL,
                    value TEXT NOT NULL,
                    sealed TEXT NOT NULL,
                    key_id TEXT NOT NULL,
                    dag_id TEXT,
                    created_at TEXT NOT NULL,
                    last_error TEXT,
                    PRIMARY KEY (project_id, record)
                );

                CREATE TABLE IF NOT EXISTS pending_changes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id TEXT NOT NULL,
                    event_id TEXT NOT NULL DEFAULT '',
                    record TEXT NOT NULL,
                    field_name TEXT NOT NULL,
                    repeat_instrument TEXT NOT NULL DEFAULT '',
                    instance TEXT NOT NULL DEFAULT '',
                    old_value TEXT,
                    new_value TEXT NOT NULL DEFAULT '',
                    base_remote_updated_at TEXT,
                    created_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued',
                    source TEXT NOT NULL DEFAULT 'manual',
                    payload_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS metadata_cache (
                    project_id TEXT NOT NULL,
                    cache_key TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (project_id, cache_key)
                );

                CREATE TABLE IF NOT EXISTS dynamic_query_cache (
                    project_id TEXT NOT NULL,
                    field_name TEXT NOT NULL,
                    record TEXT NOT NULL DEFAULT '',
                    event_id TEXT NOT NULL DEFAULT '',
                    instance TEXT NOT NULL DEFAULT '',
                    dag_unique_name TEXT,
                    context_hash TEXT NOT NULL DEFAULT '',
                    options_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    expires_at TEXT,
                    PRIMARY KEY (
                        project_id,
                        field_name,
                        record,
                        event_id,
                        instance,
                        context_hash
                    )
                );

                CREATE INDEX IF NOT EXISTS idx_redcap_data_record
                    ON redcap_data_values (project_id, record);
                CREATE INDEX IF NOT EXISTS idx_redcap_data_field
                    ON redcap_data_values (project_id, field_name);
                CREATE INDEX IF NOT EXISTS idx_identity_index_value
                    ON identity_index (project_id, value);
                CREATE INDEX IF NOT EXISTS idx_provisional_value
                    ON provisional_records (project_id, value);
                CREATE INDEX IF NOT EXISTS idx_pending_changes_status
                    ON pending_changes (project_id, status);
                """
            )
            self._migrate_schema(db)
            db.execute(
                """
                INSERT INTO data_entry_meta(key, value)
                VALUES ('schema_version', ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (str(SCHEMA_VERSION),),
            )
        self._ready = True

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        if not self._ready:
            self.initialize()
        with self._open() as db:
            yield db

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.db_path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA journal_mode = WAL")
        try:
            yield db
            db.commit()
        finally:
            db.close()

    def schema_version(self) -> int:
        with self.connect() as db:
            row = db.execute(
                "SELECT value FROM data_entry_meta WHERE key = 'schema_version'"
            ).fetchone()
        return int(row["value"]) if row is not None else 0

    def upsert_project_context(
        self,
        *,
        project_id: str,
        project_title: str | None = None,
        username: str | None = None,
        dag_unique_name: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> None:
        updated_at = utc_now()
        with self.connect() as db:
            db.execute(
                """
                INSERT INTO project_context(
                    project_id,
                    project_title,
                    username,
                    dag_unique_name,
                    context_json,
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(project_id) DO UPDATE SET
                    project_title = excluded.project_title,
                    username = excluded.username,
                    dag_unique_name = excluded.dag_unique_name,
                    context_json = excluded.context_json,
                    updated_at = excluded.updated_at
                """,
                (
                    str(project_id),
                    project_title,
                    username,
                    dag_unique_name,
                    json.dumps(context or {}, ensure_ascii=False, sort_keys=True),
                    updated_at,
                ),
            )

    # ---------- identity index ----------
    def replace_identity_index(self, project_id: str, entries: Iterable[IdentityIndexEntry], key_id: str) -> int:
        """Replace this device's index of a project with what the server just sent."""
        synced_at = utc_now()
        rows = [
            (str(project_id), str(entry.record), str(entry.value), str(key_id), entry.updated_at, synced_at)
            for entry in entries
        ]
        with self.connect() as db:
            db.execute("DELETE FROM identity_index WHERE project_id = ?", (str(project_id),))
            db.executemany(
                """
                INSERT OR REPLACE INTO identity_index(project_id, record, value, key_id, remote_updated_at, last_synced_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
        return len(rows)

    def set_identity_value(self, project_id: str, record: str, value: str, key_id: str) -> None:
        """Index one record right away, e.g. one just created, before the next sync."""
        self.set_identity_values(project_id, [(record, value)], key_id)

    def set_identity_values(self, project_id: str, entries: Iterable[tuple[str, str]], key_id: str) -> None:
        """``set_identity_value`` for many records at once: ``(record, value)`` pairs."""
        entries = [(str(record), str(value)) for record, value in entries]
        if not entries:
            return
        now = utc_now()
        with self.connect() as db:
            for record, value in entries:
                db.execute("DELETE FROM identity_index WHERE project_id = ? AND value = ? AND record <> ?", (str(project_id), value, record))
                db.execute(
                    """
                    INSERT INTO identity_index(project_id, record, value, key_id, remote_updated_at, last_synced_at)
                    VALUES (?, ?, ?, ?, NULL, ?)
                    ON CONFLICT(project_id, record) DO UPDATE SET value = excluded.value, key_id = excluded.key_id
                    """,
                    (str(project_id), record, value, str(key_id), now),
                )

    def record_for_identity_value(self, project_id: str, value: str, key_id: str) -> str | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT record FROM identity_index WHERE project_id = ? AND value = ? AND key_id = ? ORDER BY record LIMIT 1",
                (str(project_id), str(value), str(key_id)),
            ).fetchone()
        return str(row["record"]) if row is not None else None

    def record_has_identity(self, project_id: str, record: str) -> bool:
        with self.connect() as db:
            row = db.execute(
                "SELECT 1 FROM identity_index WHERE project_id = ? AND record = ? LIMIT 1", (str(project_id), str(record))
            ).fetchone()
        return row is not None

    def records_with_identity(self, project_id: str) -> set[str]:
        with self.connect() as db:
            rows = db.execute("SELECT record FROM identity_index WHERE project_id = ?", (str(project_id),)).fetchall()
        return {str(row["record"]) for row in rows}

    def clear_identity_data(self, key_id: str | None = None) -> None:
        """Forget index values made with a device key that is no longer valid."""
        with self.connect() as db:
            if key_id is None:
                db.execute("DELETE FROM identity_index")
            else:
                db.execute("DELETE FROM identity_index WHERE key_id = ?", (str(key_id),))

    # ---------- provisional records ----------
    def add_provisional_record(
        self, project_id: str, record: str, *, value: str, sealed: str, key_id: str, dag_id: str | None
    ) -> None:
        created_at = utc_now()
        with self.connect() as db:
            db.execute(
                """
                INSERT INTO provisional_records(project_id, record, value, sealed, key_id, dag_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (str(project_id), str(record), str(value), str(sealed), str(key_id), dag_id, created_at),
            )
            self._upsert_record_sync_state(db, project_id=str(project_id), record=str(record), local_updated_at=created_at, dirty=True)

    def provisional_records(self, project_id: str) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM provisional_records WHERE project_id = ? ORDER BY created_at, record", (str(project_id),)
            ).fetchall()
        return [dict(row) for row in rows]

    def provisional_record_for_value(self, project_id: str, value: str, key_id: str) -> str | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT record FROM provisional_records WHERE project_id = ? AND value = ? AND key_id = ? LIMIT 1",
                (str(project_id), str(value), str(key_id)),
            ).fetchone()
        return str(row["record"]) if row is not None else None

    def note_provisional_error(self, project_id: str, record: str, message: str | None) -> None:
        with self.connect() as db:
            db.execute(
                "UPDATE provisional_records SET last_error = ? WHERE project_id = ? AND record = ?",
                (message, str(project_id), str(record)),
            )

    def rename_record(self, project_id: str, old: str, new: str, *, record_id_field: str | None = None) -> None:
        """Move everything this computer holds for a provisional record to its REDCap name."""
        project_id, old, new = str(project_id), str(old), str(new)
        with self.connect() as db:
            for table in ("redcap_data_values", "pending_changes", "dynamic_query_cache"):
                db.execute(f"UPDATE {table} SET record = ? WHERE project_id = ? AND record = ?", (new, project_id, old))
            if record_id_field:
                db.execute(
                    "UPDATE redcap_data_values SET value = ? WHERE project_id = ? AND record = ? AND field_name = ?",
                    (new, project_id, new, record_id_field),
                )
                db.execute(
                    "UPDATE pending_changes SET new_value = ? WHERE project_id = ? AND record = ? AND field_name = ? AND status = 'queued'",
                    (new, project_id, new, record_id_field),
                )
            state = db.execute("SELECT * FROM record_sync_state WHERE project_id = ? AND record = ?", (project_id, old)).fetchone()
            db.execute("DELETE FROM record_sync_state WHERE project_id = ? AND record = ?", (project_id, old))
            if state is not None:
                self._upsert_record_sync_state(
                    db,
                    project_id=project_id,
                    record=new,
                    dag_unique_name=state["dag_unique_name"],
                    local_updated_at=state["local_updated_at"],
                    dirty=bool(state["dirty"]),
                )
            db.execute("DELETE FROM provisional_records WHERE project_id = ? AND record = ?", (project_id, old))

    def merge_record_into(
        self, project_id: str, source: str, target: str, *, skip_fields: Iterable[str] = ()
    ) -> list[dict[str, Any]]:
        """Move a provisional record's edits onto an existing record.

        Each edit becomes an edit of the target, remembering the target's value it replaces
        so that it can still be undone. Returns the edits that overwrite a different,
        non-empty value of the target: the user must look at those. ``skip_fields`` (the
        record id field) are dropped rather than moved.
        """
        project_id, source, target = str(project_id), str(source), str(target)
        skipped = {str(name) for name in skip_fields if name}
        differences: list[dict[str, Any]] = []
        with self.connect() as db:
            changes = db.execute(
                """
                SELECT * FROM pending_changes
                WHERE project_id = ? AND record = ? AND status = 'queued'
                ORDER BY created_at, id
                """,
                (project_id, source),
            ).fetchall()
            latest: dict[tuple[str, str, str, str], Any] = {}
            for change in changes:
                latest[(change["event_id"], change["field_name"], change["repeat_instrument"], change["instance"])] = change
            for key, change in latest.items():
                if key[1] in skipped:
                    continue
                where = "project_id = ? AND event_id = ? AND record = ? AND field_name = ? AND repeat_instrument = ? AND instance = ?"
                current = db.execute(f"SELECT value, remote_updated_at, dag_unique_name FROM redcap_data_values WHERE {where}", (project_id, key[0], target, *key[1:])).fetchone()
                theirs = str(current["value"]) if current is not None else None
                ours = str(change["new_value"])
                if theirs == ours:
                    continue
                if theirs not in (None, "") and ours != "":
                    differences.append(
                        {"event_id": key[0], "field_name": key[1], "repeat_instrument": key[2], "instance": key[3], "server": theirs, "local": ours}
                    )
                db.execute(
                    """
                    INSERT INTO pending_changes(project_id, event_id, record, field_name, repeat_instrument, instance,
                        old_value, new_value, base_remote_updated_at, created_at, status, source, payload_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', 'merge', ?)
                    """,
                    (project_id, key[0], target, key[1], key[2], key[3], theirs, ours,
                     current["remote_updated_at"] if current is not None else None, utc_now(), change["payload_json"]),
                )
                db.execute(
                    f"""
                    INSERT INTO redcap_data_values(project_id, event_id, record, field_name, value, repeat_instrument, instance,
                        dag_unique_name, remote_updated_at, local_updated_at, source, dirty)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'local', 1)
                    ON CONFLICT(project_id, event_id, record, field_name, repeat_instrument, instance)
                    DO UPDATE SET value = excluded.value, local_updated_at = excluded.local_updated_at, source = 'local', dirty = 1
                    """,
                    (project_id, key[0], target, key[1], ours, key[2], key[3],
                     current["dag_unique_name"] if current is not None else None,
                     current["remote_updated_at"] if current is not None else None, utc_now()),
                )
            self._upsert_record_sync_state(db, project_id=project_id, record=target, local_updated_at=utc_now(), dirty=True)
        self.delete_record_locally(project_id, source)
        return differences

    def delete_record_locally(self, project_id: str, record: str) -> None:
        """Remove a record from this computer only: its values, unsent edits and state."""
        project_id, record = str(project_id), str(record)
        with self.connect() as db:
            for table in ("redcap_data_values", "pending_changes", "record_sync_state", "provisional_records", "identity_index", "dynamic_query_cache"):
                db.execute(f"DELETE FROM {table} WHERE project_id = ? AND record = ?", (project_id, record))

    def discard_field_changes(self, project_id: str, record: str, keys: Iterable[tuple[str, str, str, str]]) -> int:
        """Undo the queued edits of some fields of a record, as discard_record_changes does for all."""
        project_id, record = str(project_id), str(record)
        wanted = {tuple(str(part) for part in key) for key in keys}
        undone = 0
        with self.connect() as db:
            changes = db.execute(
                """
                SELECT id, event_id, field_name, repeat_instrument, instance, old_value FROM pending_changes
                WHERE project_id = ? AND record = ? AND status = 'queued' ORDER BY created_at DESC, id DESC
                """,
                (project_id, record),
            ).fetchall()
            for change in changes:
                key = (change["event_id"], change["field_name"], change["repeat_instrument"], change["instance"])
                if key not in wanted:
                    continue
                where = "project_id = ? AND event_id = ? AND record = ? AND field_name = ? AND repeat_instrument = ? AND instance = ?"
                params = (project_id, key[0], record, *key[1:])
                if change["old_value"] is None:
                    db.execute(f"DELETE FROM redcap_data_values WHERE {where}", params)
                else:
                    db.execute(f"UPDATE redcap_data_values SET value = ?, dirty = 0, source = 'remote' WHERE {where}", (change["old_value"], *params))
                db.execute("UPDATE pending_changes SET status = 'discarded' WHERE id = ?", (change["id"],))
                undone += 1
            remaining = db.execute(
                "SELECT COUNT(*) AS n FROM pending_changes WHERE project_id = ? AND record = ? AND status = 'queued'", (project_id, record)
            ).fetchone()["n"]
            if not remaining:
                self._upsert_record_sync_state(db, project_id=project_id, record=record, dirty=False)
        return undone

    def move_changes_to_instance(
        self,
        project_id: str,
        record: str,
        event_id: str,
        change_ids: Iterable[int],
        *,
        repeat_instrument: str,
        instance: str,
    ) -> int:
        """Re-file queued edits made without a repeat instance into one instance.

        Used when a form turns out to repeat (its definition changed in REDCap after the edit
        was made): REDCap refuses data of a repeating form without an instance. The edited
        values move with them, and the unrepeated place gets back what it held before.
        Returns the number of edits moved.
        """
        project_id, record, event_id = str(project_id), str(record), normalize_key_part(event_id)
        repeat_instrument, instance = normalize_key_part(repeat_instrument), normalize_key_part(instance)
        ids = [int(item) for item in change_ids]
        if not ids or not instance:
            return 0
        marks = ",".join("?" for _ in ids)
        now = utc_now()
        with self.connect() as db:
            changes = db.execute(
                f"""
                SELECT id, field_name, old_value FROM pending_changes
                WHERE project_id = ? AND record = ? AND event_id = ? AND status = 'queued'
                  AND repeat_instrument = '' AND instance = '' AND id IN ({marks})
                ORDER BY created_at, id
                """,
                (project_id, record, event_id, *ids),
            ).fetchall()
            first_of_field: dict[str, Any] = {}
            for change in changes:
                first_of_field.setdefault(change["field_name"], change)
            where = "project_id = ? AND event_id = ? AND record = ? AND field_name = ? AND repeat_instrument = ? AND instance = ?"
            for field_name, first in first_of_field.items():
                plain = (project_id, event_id, record, field_name, "", "")
                target = (project_id, event_id, record, field_name, repeat_instrument, instance)
                edited = db.execute(f"SELECT value, dag_unique_name FROM redcap_data_values WHERE {where}", plain).fetchone()
                existing = db.execute(f"SELECT value FROM redcap_data_values WHERE {where}", target).fetchone()
                if edited is not None:
                    db.execute(
                        """
                        INSERT INTO redcap_data_values(
                            project_id, event_id, record, field_name, value, repeat_instrument, instance,
                            dag_unique_name, local_updated_at, source, dirty
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'local', 1)
                        ON CONFLICT(project_id, event_id, record, field_name, repeat_instrument, instance)
                        DO UPDATE SET value = excluded.value, local_updated_at = excluded.local_updated_at, source = 'local', dirty = 1
                        """,
                        (project_id, event_id, record, field_name, edited["value"], repeat_instrument, instance, edited["dag_unique_name"], now),
                    )
                # The unrepeated place gets back its value from before the first edit.
                if first["old_value"] is None:
                    db.execute(f"DELETE FROM redcap_data_values WHERE {where}", plain)
                else:
                    db.execute(
                        f"UPDATE redcap_data_values SET value = ?, dirty = 0, source = 'remote' WHERE {where}", (first["old_value"], *plain)
                    )
                # Undoing the edits now ends at what the instance held before (nothing, if new).
                db.execute(
                    "UPDATE pending_changes SET old_value = ? WHERE id = ?",
                    (existing["value"] if existing is not None else None, first["id"]),
                )
            moved = [change["id"] for change in changes]
            if moved:
                db.execute(
                    f"UPDATE pending_changes SET repeat_instrument = ?, instance = ? WHERE id IN ({','.join('?' for _ in moved)})",
                    (repeat_instrument, instance, *moved),
                )
        return len(changes)

    def record_remote_updated_at(self, project_id: str, record: str) -> str | None:
        """When REDCap last changed the record, as of this computer's last sync of it."""
        with self.connect() as db:
            row = db.execute(
                "SELECT remote_updated_at FROM record_sync_state WHERE project_id = ? AND record = ?",
                (str(project_id), str(record)),
            ).fetchone()
        return str(row["remote_updated_at"]) if row is not None and row["remote_updated_at"] else None

    def resolve_conflict(
        self,
        project_id: str,
        record: str,
        server_values: Iterable[RedcapDataValue],
        *,
        remote_updated_at: str | None,
        drop: Iterable[tuple[str, str, str, str]],
    ) -> dict[str, int]:
        """Settle a record changed both here and in REDCap, in one transaction.

        The queued edits of the values in ``drop`` (event, field, repeat instrument, instance)
        are given up. REDCap's current values become the synced values, the remaining edits are
        put back on top of them (undoing one now returns to REDCap's value), and the record is
        no longer in conflict: its REDCap time is the one the user compared with.
        """
        project_id, record = str(project_id), str(record)
        dropped_keys = {tuple(str(part) for part in key) for key in drop}
        now = utc_now()
        where = "project_id = ? AND event_id = ? AND record = ? AND field_name = ? AND repeat_instrument = ? AND instance = ?"
        with self.connect() as db:
            changes = db.execute(
                """
                SELECT id, event_id, field_name, repeat_instrument, instance, old_value, new_value FROM pending_changes
                WHERE project_id = ? AND record = ? AND status = 'queued' ORDER BY created_at, id
                """,
                (project_id, record),
            ).fetchall()
            kept: dict[tuple[str, str, str, str], dict[str, Any]] = {}
            first_dropped: dict[tuple[str, str, str, str], Any] = {}
            for change in changes:
                key = (change["event_id"], change["field_name"], change["repeat_instrument"], change["instance"])
                if key in dropped_keys:
                    first_dropped.setdefault(key, change["old_value"])
                    db.execute("UPDATE pending_changes SET status = 'discarded' WHERE id = ?", (change["id"],))
                else:
                    entry = kept.setdefault(key, {"first": change["id"]})
                    entry["value"] = change["new_value"]
            # A given-up edit leaves the value as it was synced; REDCap's value comes next.
            for key, old_value in first_dropped.items():
                params = (project_id, key[0], record, *key[1:])
                if old_value is None:
                    db.execute(f"DELETE FROM redcap_data_values WHERE {where}", params)
                else:
                    db.execute(f"UPDATE redcap_data_values SET value = ?, dirty = 0, source = 'remote' WHERE {where}", (old_value, *params))
            server: dict[tuple[str, str, str, str], str] = {}
            dag = None
            for value in server_values:
                key = (normalize_key_part(value.event_id), str(value.field_name), normalize_key_part(value.repeat_instrument), normalize_key_part(value.instance))
                server[key] = str(value.value)
                dag = dag or value.dag_unique_name
                db.execute(
                    """
                    INSERT INTO redcap_data_values(
                        project_id, event_id, record, field_name, value, repeat_instrument, instance,
                        dag_unique_name, remote_updated_at, local_updated_at, source, dirty
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'remote', 0)
                    ON CONFLICT(project_id, event_id, record, field_name, repeat_instrument, instance)
                    DO UPDATE SET
                        value = excluded.value,
                        dag_unique_name = COALESCE(excluded.dag_unique_name, dag_unique_name),
                        remote_updated_at = excluded.remote_updated_at,
                        local_updated_at = excluded.local_updated_at,
                        source = 'remote',
                        dirty = 0
                    """,
                    (project_id, key[0], record, key[1], str(value.value), key[2], key[3], value.dag_unique_name, remote_updated_at, now),
                )
            for key, entry in kept.items():
                db.execute(
                    """
                    INSERT INTO redcap_data_values(
                        project_id, event_id, record, field_name, value, repeat_instrument, instance,
                        dag_unique_name, remote_updated_at, local_updated_at, source, dirty
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'local', 1)
                    ON CONFLICT(project_id, event_id, record, field_name, repeat_instrument, instance)
                    DO UPDATE SET value = excluded.value, local_updated_at = excluded.local_updated_at, source = 'local', dirty = 1
                    """,
                    (project_id, key[0], record, key[1], str(entry["value"]), key[2], key[3], dag, remote_updated_at, now),
                )
                db.execute(
                    "UPDATE pending_changes SET old_value = ? WHERE id = ?",
                    (server.get(key), entry["first"]),
                )
            ids = [change["id"] for change in changes if (change["event_id"], change["field_name"], change["repeat_instrument"], change["instance"]) in kept]
            if ids:
                db.execute(
                    f"UPDATE pending_changes SET base_remote_updated_at = ? WHERE id IN ({','.join('?' for _ in ids)})",
                    (remote_updated_at, *ids),
                )
            self._upsert_record_sync_state(
                db,
                project_id=project_id,
                record=record,
                dag_unique_name=dag,
                remote_updated_at=remote_updated_at,
                local_updated_at=now,
                last_synced_at=now,
                dirty=bool(kept),
                conflict=False,
            )
        return {"kept": len(kept), "dropped": len(first_dropped), "server": len(server)}

    def upsert_remote_values(self, values: Iterable[RedcapDataValue]) -> None:
        synced_at = utc_now()
        with self.connect() as db:
            for value in values:
                event_id = normalize_key_part(value.event_id)
                repeat_instrument = normalize_key_part(value.repeat_instrument)
                instance = normalize_key_part(value.instance)
                remote_updated_at = value.remote_updated_at
                db.execute(
                    """
                    INSERT INTO redcap_data_values(
                        project_id,
                        event_id,
                        record,
                        field_name,
                        value,
                        repeat_instrument,
                        instance,
                        dag_unique_name,
                        remote_updated_at,
                        local_updated_at,
                        source,
                        dirty
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'remote', 0)
                    ON CONFLICT(project_id, event_id, record, field_name, repeat_instrument, instance)
                    DO UPDATE SET
                        value = excluded.value,
                        dag_unique_name = excluded.dag_unique_name,
                        remote_updated_at = excluded.remote_updated_at,
                        local_updated_at = excluded.local_updated_at,
                        source = 'remote',
                        dirty = 0
                    """,
                    (
                        str(value.project_id),
                        event_id,
                        str(value.record),
                        str(value.field_name),
                        str(value.value),
                        repeat_instrument,
                        instance,
                        value.dag_unique_name,
                        remote_updated_at,
                        synced_at,
                    ),
                )
                self._upsert_record_sync_state(
                    db,
                    project_id=str(value.project_id),
                    record=str(value.record),
                    dag_unique_name=value.dag_unique_name,
                    remote_updated_at=remote_updated_at,
                    local_updated_at=synced_at,
                    last_synced_at=synced_at,
                    dirty=False,
                    conflict=False,
                )

    def upsert_remote_manifest(self, manifest: Iterable[RemoteRecordManifest]) -> None:
        synced_at = utc_now()
        with self.connect() as db:
            for item in manifest:
                self._upsert_record_sync_state(
                    db,
                    project_id=str(item.project_id),
                    record=str(item.record),
                    dag_unique_name=item.dag_unique_name,
                    remote_updated_at=item.remote_updated_at,
                    local_updated_at=synced_at,
                    last_synced_at=synced_at,
                    dirty=False,
                    conflict=False,
                )

    def mark_record_conflicts(
        self,
        *,
        project_id: str,
        records: Iterable[str],
        conflict: bool = True,
    ) -> None:
        with self.connect() as db:
            for record in records:
                self._upsert_record_sync_state(
                    db,
                    project_id=str(project_id),
                    record=str(record),
                    conflict=conflict,
                )

    def redcap_data_rows(self, project_id: str, record: str | None = None) -> list[dict[str, Any]]:
        query = """
            SELECT project_id, event_id, record, field_name, value, repeat_instrument, instance
            FROM redcap_data_values
            WHERE project_id = ?
        """
        params: list[Any] = [str(project_id)]
        if record is not None:
            query += " AND record = ?"
            params.append(str(record))
        query += " ORDER BY record, event_id, instance, field_name"
        with self.connect() as db:
            rows = db.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def queue_local_change(
        self,
        *,
        project_id: str,
        record: str,
        field_name: str,
        new_value: str,
        event_id: str | None = None,
        repeat_instrument: str | None = None,
        instance: str | None = None,
        base_remote_updated_at: str | None = None,
        source: str = "manual",
        payload: dict[str, Any] | None = None,
    ) -> int:
        event_key = normalize_key_part(event_id)
        repeat_instrument_key = normalize_key_part(repeat_instrument)
        instance_key = normalize_key_part(instance)
        created_at = utc_now()
        with self.connect() as db:
            existing = db.execute(
                """
                SELECT value, dag_unique_name, remote_updated_at
                FROM redcap_data_values
                WHERE project_id = ? AND event_id = ? AND record = ? AND field_name = ? AND repeat_instrument = ? AND instance = ?
                """,
                (str(project_id), event_key, str(record), str(field_name), repeat_instrument_key, instance_key),
            ).fetchone()
            old_value = str(existing["value"]) if existing is not None else None
            remote_updated_at = (
                base_remote_updated_at
                or (str(existing["remote_updated_at"]) if existing is not None and existing["remote_updated_at"] else None)
            )
            db.execute(
                """
                INSERT INTO redcap_data_values(
                    project_id,
                    event_id,
                    record,
                    field_name,
                    value,
                    repeat_instrument,
                    instance,
                    dag_unique_name,
                    remote_updated_at,
                    local_updated_at,
                    source,
                    dirty
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'local', 1)
                ON CONFLICT(project_id, event_id, record, field_name, repeat_instrument, instance)
                DO UPDATE SET
                    value = excluded.value,
                    local_updated_at = excluded.local_updated_at,
                    source = 'local',
                    dirty = 1
                """,
                (
                    str(project_id),
                    event_key,
                    str(record),
                    str(field_name),
                    str(new_value),
                    repeat_instrument_key,
                    instance_key,
                    str(existing["dag_unique_name"]) if existing is not None and existing["dag_unique_name"] else None,
                    remote_updated_at,
                    created_at,
                ),
            )
            cursor = db.execute(
                """
                INSERT INTO pending_changes(
                    project_id,
                    event_id,
                    record,
                    field_name,
                    repeat_instrument,
                    instance,
                    old_value,
                    new_value,
                    base_remote_updated_at,
                    created_at,
                    status,
                    source,
                    payload_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?)
                """,
                (
                    str(project_id),
                    event_key,
                    str(record),
                    str(field_name),
                    repeat_instrument_key,
                    instance_key,
                    old_value,
                    str(new_value),
                    remote_updated_at,
                    created_at,
                    str(source),
                    json.dumps(payload or {}, ensure_ascii=False, sort_keys=True),
                ),
            )
            self._upsert_record_sync_state(
                db,
                project_id=str(project_id),
                record=str(record),
                local_updated_at=created_at,
                dirty=True,
            )
            return int(cursor.lastrowid)

    def pending_changes(self, project_id: str | None = None) -> list[dict[str, Any]]:
        query = "SELECT * FROM pending_changes WHERE status = 'queued'"
        params: list[Any] = []
        if project_id is not None:
            query += " AND project_id = ?"
            params.append(str(project_id))
        query += " ORDER BY created_at, id"
        with self.connect() as db:
            rows = db.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def mark_change_status(self, change_id: int, status: str) -> None:
        with self.connect() as db:
            db.execute(
                "UPDATE pending_changes SET status = ? WHERE id = ?",
                (str(status), int(change_id)),
            )

    def mark_record_clean(self, project_id: str, record: str) -> None:
        cleaned_at = utc_now()
        with self.connect() as db:
            db.execute(
                """
                UPDATE redcap_data_values
                SET dirty = 0,
                    source = 'remote',
                    local_updated_at = ?
                WHERE project_id = ? AND record = ?
                """,
                (cleaned_at, str(project_id), str(record)),
            )
            self._upsert_record_sync_state(
                db,
                project_id=str(project_id),
                record=str(record),
                local_updated_at=cleaned_at,
                last_synced_at=cleaned_at,
                dirty=False,
            )

    def discard_record_changes(self, project_id: str, record: str) -> int:
        """Undo the queued local edits of one record, putting back the values they replaced.

        Edits are undone newest first, so a field edited twice ends at its value
        before the first edit. Returns the number of edits undone.
        """
        project_id = str(project_id)
        record = str(record)
        with self.connect() as db:
            changes = db.execute(
                """
                SELECT id, event_id, field_name, repeat_instrument, instance, old_value
                FROM pending_changes
                WHERE project_id = ? AND record = ? AND status = 'queued'
                ORDER BY created_at DESC, id DESC
                """,
                (project_id, record),
            ).fetchall()
            for change in changes:
                key = (
                    project_id,
                    change["event_id"],
                    record,
                    change["field_name"],
                    change["repeat_instrument"],
                    change["instance"],
                )
                where = "project_id = ? AND event_id = ? AND record = ? AND field_name = ? AND repeat_instrument = ? AND instance = ?"
                if change["old_value"] is None:
                    db.execute(f"DELETE FROM redcap_data_values WHERE {where}", key)
                else:
                    db.execute(f"UPDATE redcap_data_values SET value = ? WHERE {where}", (change["old_value"], *key))
                db.execute("UPDATE pending_changes SET status = 'discarded' WHERE id = ?", (change["id"],))
            if changes:
                db.execute(
                    "UPDATE redcap_data_values SET dirty = 0, source = 'remote' WHERE project_id = ? AND record = ? AND dirty = 1",
                    (project_id, record),
                )
                self._upsert_record_sync_state(db, project_id=project_id, record=record, dirty=False)
        return len(changes)

    def set_record_dag(self, project_id: str, record: str, dag_unique_name: str | None) -> None:
        """Remember a record (e.g. one just created) and, when known, its data access group.

        Without a group an existing record keeps the group it had.
        """
        with self.connect() as db:
            self._upsert_record_sync_state(
                db,
                project_id=str(project_id),
                record=str(record),
                dag_unique_name=str(dag_unique_name) if dag_unique_name else None,
            )

    def compare_remote_manifest(self, manifest: Iterable[RemoteRecordManifest]) -> SyncDelta:
        to_pull: list[str] = []
        conflicts: list[str] = []
        unchanged: list[str] = []
        with self.connect() as db:
            for item in manifest:
                row = db.execute(
                    """
                    SELECT remote_updated_at, dirty
                    FROM record_sync_state
                    WHERE project_id = ? AND record = ?
                    """,
                    (str(item.project_id), str(item.record)),
                ).fetchone()
                if row is None:
                    to_pull.append(item.record)
                    continue
                value_count = db.execute(
                    """
                    SELECT COUNT(*) AS value_count
                    FROM redcap_data_values
                    WHERE project_id = ? AND record = ?
                    """,
                    (str(item.project_id), str(item.record)),
                ).fetchone()
                if int(value_count["value_count"] or 0) == 0 and not int(row["dirty"] or 0):
                    to_pull.append(item.record)
                    continue
                local_remote_updated_at = row["remote_updated_at"]
                server_newer = timestamp_is_newer(item.remote_updated_at, local_remote_updated_at)
                if server_newer and int(row["dirty"] or 0):
                    conflicts.append(item.record)
                elif server_newer:
                    to_pull.append(item.record)
                else:
                    unchanged.append(item.record)
        return SyncDelta(to_pull=to_pull, conflicts=conflicts, unchanged=unchanged)

    def cache_metadata(self, project_id: str, cache_key: str, payload: Any) -> None:
        with self.connect() as db:
            db.execute(
                """
                INSERT INTO metadata_cache(project_id, cache_key, payload_json, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(project_id, cache_key) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at
                """,
                (
                    str(project_id),
                    str(cache_key),
                    json.dumps(payload, ensure_ascii=False, sort_keys=True),
                    utc_now(),
                ),
            )

    def load_metadata(self, project_id: str, cache_key: str) -> Any | None:
        with self.connect() as db:
            row = db.execute(
                """
                SELECT payload_json FROM metadata_cache
                WHERE project_id = ? AND cache_key = ?
                """,
                (str(project_id), str(cache_key)),
            ).fetchone()
        if row is None:
            return None
        return json.loads(str(row["payload_json"]))

    def _upsert_record_sync_state(
        self,
        db: sqlite3.Connection,
        *,
        project_id: str,
        record: str,
        dag_unique_name: str | None = None,
        remote_updated_at: str | None = None,
        local_updated_at: str | None = None,
        last_synced_at: str | None = None,
        dirty: bool | None = None,
        conflict: bool | None = None,
    ) -> None:
        existing = db.execute(
            """
            SELECT dag_unique_name, remote_updated_at, local_updated_at, last_synced_at, dirty, conflict
            FROM record_sync_state
            WHERE project_id = ? AND record = ?
            """,
            (project_id, record),
        ).fetchone()
        if existing is None:
            db.execute(
                """
                INSERT INTO record_sync_state(
                    project_id,
                    record,
                    dag_unique_name,
                    remote_updated_at,
                    local_updated_at,
                    last_synced_at,
                    dirty,
                    conflict
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    project_id,
                    record,
                    dag_unique_name,
                    remote_updated_at,
                    local_updated_at,
                    last_synced_at,
                    1 if dirty else 0,
                    1 if conflict else 0,
                ),
            )
            return
        db.execute(
            """
            UPDATE record_sync_state
            SET
                dag_unique_name = COALESCE(?, dag_unique_name),
                remote_updated_at = COALESCE(?, remote_updated_at),
                local_updated_at = COALESCE(?, local_updated_at),
                last_synced_at = COALESCE(?, last_synced_at),
                dirty = COALESCE(?, dirty),
                conflict = COALESCE(?, conflict)
            WHERE project_id = ? AND record = ?
            """,
            (
                dag_unique_name,
                remote_updated_at,
                local_updated_at,
                last_synced_at,
                None if dirty is None else 1 if dirty else 0,
                None if conflict is None else 1 if conflict else 0,
                project_id,
                record,
            ),
        )

    def _migrate_schema(self, db: sqlite3.Connection) -> None:
        # Version 3: the old pepper hashes cannot be matched by the new identity scheme.
        db.execute("DROP INDEX IF EXISTS idx_identity_hash_record")
        db.execute("DROP TABLE IF EXISTS identity_hash_map")
        redcap_columns = {
            str(row["name"])
            for row in db.execute("PRAGMA table_info(redcap_data_values)").fetchall()
        }
        if redcap_columns and "repeat_instrument" not in redcap_columns:
            db.executescript(
                """
                DROP VIEW IF EXISTS redcap_data;

                CREATE TABLE redcap_data_values_v2 (
                    project_id TEXT NOT NULL,
                    event_id TEXT NOT NULL DEFAULT '',
                    record TEXT NOT NULL,
                    field_name TEXT NOT NULL,
                    value TEXT NOT NULL DEFAULT '',
                    repeat_instrument TEXT NOT NULL DEFAULT '',
                    instance TEXT NOT NULL DEFAULT '',
                    dag_unique_name TEXT,
                    remote_updated_at TEXT,
                    local_updated_at TEXT,
                    source TEXT NOT NULL DEFAULT 'remote',
                    dirty INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (project_id, event_id, record, field_name, repeat_instrument, instance)
                );

                INSERT OR REPLACE INTO redcap_data_values_v2(
                    project_id,
                    event_id,
                    record,
                    field_name,
                    value,
                    repeat_instrument,
                    instance,
                    dag_unique_name,
                    remote_updated_at,
                    local_updated_at,
                    source,
                    dirty
                )
                SELECT
                    project_id,
                    event_id,
                    record,
                    field_name,
                    value,
                    '',
                    instance,
                    dag_unique_name,
                    remote_updated_at,
                    local_updated_at,
                    source,
                    dirty
                FROM redcap_data_values;

                DROP TABLE redcap_data_values;
                ALTER TABLE redcap_data_values_v2 RENAME TO redcap_data_values;

                CREATE VIEW redcap_data AS
                    SELECT project_id, event_id, record, field_name, value, repeat_instrument, instance
                    FROM redcap_data_values;
                """
            )
        pending_columns = {
            str(row["name"])
            for row in db.execute("PRAGMA table_info(pending_changes)").fetchall()
        }
        if pending_columns and "repeat_instrument" not in pending_columns:
            db.execute(
                "ALTER TABLE pending_changes ADD COLUMN repeat_instrument TEXT NOT NULL DEFAULT ''"
            )
        db.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_redcap_data_record
                ON redcap_data_values (project_id, record)
            """
        )
        db.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_redcap_data_field
                ON redcap_data_values (project_id, field_name)
            """
        )


def normalize_key_part(value: str | None) -> str:
    if value in {None, ""}:
        return ""
    return str(value)


def timestamp_is_newer(candidate: str | None, baseline: str | None) -> bool:
    if not candidate:
        return False
    if not baseline:
        return True
    return str(candidate) > str(baseline)


def utc_now() -> str:
    return datetime.now(tz=UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")

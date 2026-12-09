BEGIN TRANSACTION;
CREATE TABLE data_entry_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
INSERT INTO "data_entry_meta" VALUES('schema_version','2');
CREATE TABLE dynamic_query_cache (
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
CREATE TABLE identity_hash_map (
                    project_id TEXT NOT NULL,
                    tc_hash TEXT NOT NULL,
                    record TEXT NOT NULL,
                    dag_unique_name TEXT,
                    remote_updated_at TEXT,
                    last_synced_at TEXT NOT NULL,
                    PRIMARY KEY (project_id, tc_hash)
                );
INSERT INTO "identity_hash_map" VALUES('900','abababababababababababababababababababababababababababababababab','1',NULL,NULL,'2026-12-09T10:13:10Z');
CREATE TABLE metadata_cache (
                    project_id TEXT NOT NULL,
                    cache_key TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (project_id, cache_key)
                );
CREATE TABLE pending_changes (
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
INSERT INTO "pending_changes" VALUES(1,'900','','2','notlar','','','Sentetik hasta iki','Gönderilmemiş sentetik not','2026-11-20 10:00:00','2026-12-09T10:13:10Z','queued','manual_form','{"editor": "sentetik_kullanici", "field_label": "notlar", "old_value": "Sentetik hasta iki"}');
INSERT INTO "pending_changes" VALUES(2,'900','','3','psa','','','4.9','5.6','2026-11-20 10:00:00','2026-12-09T10:13:10Z','queued','manual_form','{"editor": "sentetik_kullanici", "field_label": "psa", "old_value": "4.9"}');
CREATE TABLE project_context (
                    project_id TEXT PRIMARY KEY,
                    project_title TEXT,
                    username TEXT,
                    dag_unique_name TEXT,
                    context_json TEXT NOT NULL DEFAULT '{}',
                    updated_at TEXT NOT NULL
                );
INSERT INTO "project_context" VALUES('900','Sentetik Yükseltme Çalışması','sentetik_kullanici',NULL,'{}','2026-12-09T10:13:10Z');
CREATE TABLE record_sync_state (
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
INSERT INTO "record_sync_state" VALUES('900','1',NULL,'2026-11-20 10:00:00','2026-12-09T10:13:10Z','2026-12-09T10:13:10Z',0,0,0);
INSERT INTO "record_sync_state" VALUES('900','2',NULL,'2026-11-20 10:00:00','2026-12-09T10:13:10Z','2026-12-09T10:13:10Z',1,0,0);
INSERT INTO "record_sync_state" VALUES('900','3',NULL,'2026-11-20 10:00:00','2026-12-09T10:13:10Z','2026-12-09T10:13:10Z',1,0,0);
CREATE TABLE redcap_data_values (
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
INSERT INTO "redcap_data_values" VALUES('900','','1','record_id','1','','',NULL,'2026-11-20 10:00:00','2026-12-09T10:13:10Z','remote',0);
INSERT INTO "redcap_data_values" VALUES('900','','1','yas','64','','',NULL,'2026-11-20 10:00:00','2026-12-09T10:13:10Z','remote',0);
INSERT INTO "redcap_data_values" VALUES('900','','1','cinsiyet','1','','',NULL,'2026-11-20 10:00:00','2026-12-09T10:13:10Z','remote',0);
INSERT INTO "redcap_data_values" VALUES('900','','1','tani_tarihi','2026-03-02','','',NULL,'2026-11-20 10:00:00','2026-12-09T10:13:10Z','remote',0);
INSERT INTO "redcap_data_values" VALUES('900','','1','psa','7.4','','',NULL,'2026-11-20 10:00:00','2026-12-09T10:13:10Z','remote',0);
INSERT INTO "redcap_data_values" VALUES('900','','1','notlar','Sentetik hasta bir','','',NULL,'2026-11-20 10:00:00','2026-12-09T10:13:10Z','remote',0);
INSERT INTO "redcap_data_values" VALUES('900','','2','record_id','2','','',NULL,'2026-11-20 10:00:00','2026-12-09T10:13:10Z','remote',0);
INSERT INTO "redcap_data_values" VALUES('900','','2','yas','71','','',NULL,'2026-11-20 10:00:00','2026-12-09T10:13:10Z','remote',0);
INSERT INTO "redcap_data_values" VALUES('900','','2','cinsiyet','1','','',NULL,'2026-11-20 10:00:00','2026-12-09T10:13:10Z','remote',0);
INSERT INTO "redcap_data_values" VALUES('900','','2','tani_tarihi','2026-05-19','','',NULL,'2026-11-20 10:00:00','2026-12-09T10:13:10Z','remote',0);
INSERT INTO "redcap_data_values" VALUES('900','','2','psa','12.1','','',NULL,'2026-11-20 10:00:00','2026-12-09T10:13:10Z','remote',0);
INSERT INTO "redcap_data_values" VALUES('900','','2','notlar','Gönderilmemiş sentetik not','','',NULL,'2026-11-20 10:00:00','2026-12-09T10:13:10Z','local',1);
INSERT INTO "redcap_data_values" VALUES('900','','3','record_id','3','','',NULL,'2026-11-20 10:00:00','2026-12-09T10:13:10Z','remote',0);
INSERT INTO "redcap_data_values" VALUES('900','','3','yas','58','','',NULL,'2026-11-20 10:00:00','2026-12-09T10:13:10Z','remote',0);
INSERT INTO "redcap_data_values" VALUES('900','','3','cinsiyet','1','','',NULL,'2026-11-20 10:00:00','2026-12-09T10:13:10Z','remote',0);
INSERT INTO "redcap_data_values" VALUES('900','','3','tani_tarihi','2026-07-08','','',NULL,'2026-11-20 10:00:00','2026-12-09T10:13:10Z','remote',0);
INSERT INTO "redcap_data_values" VALUES('900','','3','psa','5.6','','',NULL,'2026-11-20 10:00:00','2026-12-09T10:13:10Z','local',1);
INSERT INTO "redcap_data_values" VALUES('900','','3','notlar','','','',NULL,'2026-11-20 10:00:00','2026-12-09T10:13:10Z','remote',0);
CREATE VIEW redcap_data AS
                    SELECT project_id, event_id, record, field_name, value, repeat_instrument, instance
                    FROM redcap_data_values;
CREATE INDEX idx_redcap_data_record
                    ON redcap_data_values (project_id, record);
CREATE INDEX idx_redcap_data_field
                    ON redcap_data_values (project_id, field_name);
CREATE INDEX idx_identity_hash_record
                    ON identity_hash_map (project_id, record);
CREATE INDEX idx_pending_changes_status
                    ON pending_changes (project_id, status);
DELETE FROM "sqlite_sequence";
INSERT INTO "sqlite_sequence" VALUES('pending_changes',2);
COMMIT;

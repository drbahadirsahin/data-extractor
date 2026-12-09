"""Record list, record map, form editing, saving and sending for the web interface.

Everything here is plain Python over the local SQLite cache (``DataEntryStore``) and
the project's REDCap metadata (``WorkspaceBundle``). Results are JSON-ready dicts.

A record is shown as a tree: events -> event instances -> forms -> form instances.
Each form instance is addressed by its ``context_key`` from the form model, so the
interface never has to understand REDCap's event/repeat rules.
"""

from __future__ import annotations

import logging
import re
import secrets
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from data_entry_browser import DataEntryRecordBrowser, RecordDetail
from data_entry_form_changes import apply_form_changes
from data_entry_form_model import (
    CHECKBOX_EDITOR,
    DATE_EDITOR,
    DESCRIPTION_EDITOR,
    DROPDOWN_EDITOR,
    DYNAMIC_DROPDOWN_EDITOR,
    RADIO_EDITOR,
    READONLY_EDITOR,
    TEXT_AREA_EDITOR,
    FormFieldModel,
    FormRenderModel,
    FormSectionModel,
    build_form_render_model,
    metadata_optional_text,
)
from data_entry_store import DataEntryStore
from data_entry_sync_client import DataEntrySyncClient, load_data_entry_sync_config
from data_entry_sync_service import DataEntrySyncService
from dynamic_sql import DynamicSqlError, DynamicSqlEvaluator
from identity_crypto import valid_tc_or_none
from identity_registry_client import IdentityRegistryClient, IdentityRegistryError
from redcap_calc import evaluate_redcap_calc
from redcap_client import RedcapClient
from redcap_numeric import is_redcap_integer_validation, is_redcap_number_validation
from services.data_entry import (
    active_project_dag_identifiers,
    build_redcap_import_rows_from_pending,
    candidate_project_config_paths,
    data_entry_label_fields,
    data_entry_store_path,
    field_repeat_instrument_map_for_bundle,
    impossible_dates,
    next_free_instance,
    project_config_needs_server_metadata,
    project_record_id_field,
    repeat_context_options,
    unnumbered_repeat_changes,
)
from services.errors import ServiceError
from services.identity import (
    OUTCOME_ACCESSIBLE,
    OUTCOME_CREATED,
    OUTCOME_INACCESSIBLE,
    OUTCOME_NONE,
    IdentityKeys,
    PatientIdentity,
    result_error_message,
)
from services.identity import service_error as identity_service_error
from services.identity_bulk import BulkIdentityLink, describe_sheet, page_report, read_sheet, report_csv, sheet_rows
from services.conflicts import compare_with_server, key_text
from services.projects import NO_DAG_ID, ProjectService, connection_error, dag_option_id, dag_option_identifiers, dag_option_name, dag_options
from services.redcap_branching import evaluate_branching_logic
from services.redcap_errors import explain_import_error
from workspace_flow import WorkspaceBundle, ensure_server_metadata_in_config, load_workspace_bundle

STATUS_EMPTY = "empty"
STATUS_PARTIAL = "partial"
STATUS_COMPLETE = "complete"
RECORD_LIST_LIMIT = 1000
ALL_RECORDS = 1_000_000
LAST_SYNC_CACHE_KEY = "web_ui_last_sync"
DAG_SELECTION_CACHE_KEY = "web_ui_dag_selection"
SEND_FAILURES_CACHE_KEY = "web_ui_send_failures"
SEARCHABLE_CHOICE_COUNT = 12
PROVISIONAL_PREFIX = "G-"
MERGE_REVIEWS_CACHE_KEY = "identity_merge_reviews"
IDENTITY_BATCH = 100


def value_is_filled(value: Any) -> bool:
    if isinstance(value, (list, tuple, set)):
        return any(str(item or "").strip() for item in value)
    return str(value or "").strip() != ""


def field_kind(field: FormFieldModel) -> str:
    """The interface's editor type for a field."""
    if field.editor == DESCRIPTION_EDITOR:
        return "descriptive"
    if field.field_type == "calc":
        return "calc"
    if field.editor == READONLY_EDITOR:
        return "readonly"
    if field.editor == DATE_EDITOR:
        validation = str(field.validation or "").lower()
        if validation.startswith("datetime_seconds"):
            return "datetime_seconds"
        return "datetime" if validation.startswith("datetime") else "date"
    if field.editor == TEXT_AREA_EDITOR:
        return "textarea"
    if field.editor in {DROPDOWN_EDITOR, DYNAMIC_DROPDOWN_EDITOR}:
        return "dropdown"
    if field.editor == RADIO_EDITOR:
        return "radio"
    if field.editor == CHECKBOX_EDITOR:
        return "checkbox"
    if is_redcap_integer_validation(field.validation):
        return "integer"
    if is_redcap_number_validation(field.validation):
        return "number"
    return "text"


def field_is_editable(field: FormFieldModel) -> bool:
    return not field.read_only and field.editor not in {DESCRIPTION_EDITOR, READONLY_EDITOR} and field.field_type != "calc"


def field_payload(field: FormFieldModel) -> dict[str, Any]:
    kind = field_kind(field)
    payload: dict[str, Any] = {
        "name": field.field_name,
        "label": field.label,
        "type": kind,
        "req": bool(field.required) and field_is_editable(field),
        "note": field.note or None,
        "readOnly": not field_is_editable(field),
        "hasBranching": bool(field.branching_logic),
    }
    if field.choices:
        payload["choices"] = [{"code": choice.code, "label": choice.label} for choice in field.choices]
        payload["search"] = kind == "dropdown" and len(field.choices) > SEARCHABLE_CHOICE_COUNT
    if field.validation:
        payload["validation"] = field.validation
    if field.validation_min:
        payload["min"] = field.validation_min
    if field.validation_max:
        payload["max"] = field.validation_max
    if kind == "calc" and field.calc_expression:
        payload["formula"] = field.calc_expression
    return payload


def section_values(section: FormSectionModel) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for field in section.fields:
        if field.editor == DESCRIPTION_EDITOR:
            continue
        values[field.field_name] = list(field.value) if isinstance(field.value, list) else str(field.value or "")
    return values


def expand_for_logic(fields: list[FormFieldModel], values: dict[str, Any]) -> dict[str, Any]:
    """REDCap logic reads checkboxes as ``name___code`` = "1"/"0"."""
    expanded: dict[str, Any] = {}
    for field in fields:
        value = values.get(field.field_name, "")
        if field.editor == CHECKBOX_EDITOR:
            selected = {str(item) for item in value} if isinstance(value, list) else set()
            for choice in field.choices:
                expanded[f"{field.field_name}___{choice.code}"] = "1" if choice.code in selected else "0"
            continue
        expanded[field.field_name] = value
    return expanded


def evaluate_fields(
    fields: list[FormFieldModel],
    values: dict[str, Any],
    context_values: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Visibility, calculated values and required-field counts for one form instance.

    ``context_values`` are the saved values of the other forms in the same event and
    instance; branching logic may refer to them.
    """
    logic_values = dict(context_values or {})
    logic_values.update(expand_for_logic(fields, values))
    calc_inputs = {key: value for key, value in logic_values.items()}
    calc: dict[str, str] = {}
    for field in fields:
        if field.field_type == "calc" and field.calc_expression:
            calc_inputs.pop(field.field_name, None)
    for field in fields:
        if field.field_type == "calc" and field.calc_expression:
            calc[field.field_name] = evaluate_redcap_calc(field.calc_expression, calc_inputs)
    logic_values.update(calc)

    visible: dict[str, bool] = {}
    filled = missing = required = 0
    for field in fields:
        show = evaluate_branching_logic(field.branching_logic or "", logic_values)
        visible[field.field_name] = show
        if not show or not field_is_editable(field):
            continue
        has_value = value_is_filled(values.get(field.field_name))
        filled += 1 if has_value else 0
        if field.required:
            required += 1
            missing += 0 if has_value else 1
    status = STATUS_EMPTY if filled == 0 else STATUS_PARTIAL if missing else STATUS_COMPLETE
    return {"visible": visible, "calc": calc, "status": status, "required": required, "missing": missing, "filled": filled}


def section_is_repeating_form(section: FormSectionModel) -> bool:
    return bool(section.repeat_instrument)


class DataEntryService:
    def __init__(
        self,
        runtime: Any,
        *,
        projects: ProjectService | None = None,
        redcap_client_factory: Callable[..., Any] = RedcapClient,
        identity_client_factory: Callable[..., Any] = IdentityRegistryClient,
        sync_client_factory: Callable[..., Any] = DataEntrySyncClient,
    ) -> None:
        self.runtime = runtime
        self.projects = projects or ProjectService(runtime)
        self.redcap_client_factory = redcap_client_factory
        self.identity_client_factory = identity_client_factory
        self.sync_client_factory = sync_client_factory
        self.store = DataEntryStore(data_entry_store_path(runtime.app_home))
        self.browser = DataEntryRecordBrowser(self.store)
        self.identity = PatientIdentity(runtime, self.store, self.projects.token, client_factory=identity_client_factory)
        self._lock = threading.RLock()
        self._bundle: tuple[str, WorkspaceBundle] | None = None
        # Repeat instances the user added but has not saved yet, per record.
        self._extra_contexts: dict[str, dict[str, list[tuple[str, str, str]]]] = {}
        self._models: dict[str, FormRenderModel] = {}
        self._record_dags: dict[str, str | None] = {}
        self._bulk_report: dict[str, Any] | None = None
        # REDCap's values of a record in conflict, as fetched for the comparison the user sees.
        self._conflict_snapshots: dict[str, dict[str, Any]] = {}

    # ---------- project metadata ----------
    def invalidate(self) -> None:
        with self._lock:
            self._bundle = None
            self._models.clear()
            self._record_dags.clear()
            self._extra_contexts.clear()

    def bundle(self) -> WorkspaceBundle:
        project = self.projects.require_current()
        with self._lock:
            if self._bundle is not None and self._bundle[0] == project.project_id:
                return self._bundle[1]
            bundle = self._load_bundle(project)
            self._bundle = (project.project_id, bundle)
            try:
                self._file_unnumbered_changes(project, bundle)
            except Exception:  # noqa: BLE001 - the edits stay queued as they were
                logging.exception("Moving unnumbered edits into a repeat instance failed")
            return bundle

    def _file_unnumbered_changes(self, project: Any, bundle: WorkspaceBundle) -> None:
        """Put queued edits that REDCap would refuse for lack of a repeat instance into a new
        instance of their form (or event). They stay queued, so the user sees them there and
        sends them; a new instance never overwrites one already on the server."""
        pending = self.store.pending_changes(project.project_id)
        groups = unnumbered_repeat_changes(pending, bundle)
        if not groups:
            return
        failures = self.send_failures()
        labels = bundle.config.form_labels or {}
        for (record, event_id, instrument), changes in groups.items():
            rows = self.store.redcap_data_rows(project.project_id, record)
            mine = [item for item in pending if str(item.get("record")) == record]
            instance = next_free_instance(rows, mine, event_id=event_id, repeat_instrument=instrument)
            moved = self.store.move_changes_to_instance(
                project.project_id, record, event_id, [int(item["id"]) for item in changes],
                repeat_instrument=instrument, instance=str(instance),
            )
            if not moved:
                continue
            logging.info("Moved %s unnumbered edit(s) into repeat instance %s", moved, instance)
            if instrument:
                place = f"“{labels.get(instrument) or instrument}” formunun {instance}. kopyasına"
            else:
                event_label = (bundle.config.event_labels or {}).get(event_id) or event_id
                place = f"“{event_label}” olayının {instance}. tekrarına"
            failures[record] = {
                "reason": "moved",
                "message": (
                    "Bu form REDCap'te tekrarlanan bir form; değişiklikleriniz tekrar numarası olmadan girildiği için "
                    f"gönderilemedi. Değişiklikler {place} taşındı. Kontrol edip yeniden gönderin."
                ),
                "detail": "",
                "at": datetime.now().astimezone().isoformat(timespec="minutes"),
            }
            self._models.pop(record, None)
        self.store.cache_metadata(project.project_id, SEND_FAILURES_CACHE_KEY, failures)

    def _load_bundle(self, project: Any) -> WorkspaceBundle:
        for config_path in candidate_project_config_paths(self.runtime, project.project_id):
            if not config_path.exists():
                continue
            try:
                token = self.runtime.secrets_store.get(project.token_secret_name)
                if token and project_config_needs_server_metadata(config_path):
                    ensure_server_metadata_in_config(config_path, api_url=project.api_url, api_token=token)
                bundle = load_workspace_bundle(config_path, data_entry=True)
            except Exception as exc:  # noqa: BLE001
                raise ServiceError(f"Proje formları okunamadı: {exc}", code="metadata_failed") from exc
            if bundle.config.project_id and str(bundle.config.project_id) != str(project.project_id):
                continue
            return bundle
        raise ServiceError(
            "Bu projenin form tanımları bu bilgisayarda yok. Ayarlar > REDCap bağlantısı bölümünden “Form tanımlarını yenile”yi kullanın.",
            code="metadata_missing",
        )

    # ---------- data access groups ----------
    # The user may work on several groups at once. REDCap itself only knows one
    # active group per user, so the chosen groups are kept here, the record list
    # shows all of them, and sync/send move the server to each group in turn and
    # back again afterwards.
    def selectable_dag_ids(self, project: Any = None) -> list[str]:
        project = project or self.projects.require_current()
        can_switch = self.projects.can_switch_dag(project)
        return [
            dag_option_id(option)
            for option in dag_options(project)
            if option.get("active") or (can_switch and option.get("switchable"))
        ]

    def dag_selection(self) -> list[str]:
        project = self.projects.current()
        if project is None:
            return []
        selectable = self.selectable_dag_ids(project)
        payload = self.store.load_metadata(project.project_id, DAG_SELECTION_CACHE_KEY)
        stored = {str(item) for item in payload.get("ids") or []} if isinstance(payload, dict) else set()
        chosen = [dag_id for dag_id in selectable if dag_id in stored]
        if chosen:
            return chosen
        active = self.projects.active_dag_id(project)
        return [active] if active in selectable else selectable[:1]

    def set_dag_selection(self, dag_ids: list[str]) -> list[str]:
        project = self.projects.require_current()
        selectable = self.selectable_dag_ids(project)
        wanted = {str(item) for item in dag_ids or []}
        if wanted - set(selectable):
            raise ServiceError("Seçilen gruplardan birine geçme yetkiniz yok.", code="dag_not_switchable")
        chosen = [dag_id for dag_id in selectable if dag_id in wanted]
        if not chosen:
            raise ServiceError("En az bir grup seçin.", code="no_dag_selected")
        self.store.cache_metadata(project.project_id, DAG_SELECTION_CACHE_KEY, {"ids": chosen})
        return chosen

    def _listed_dag_identifiers(self, project: Any) -> list[str] | None:
        """Local group values whose records are listed; ``None`` lists every record."""
        options = {dag_option_id(option): option for option in dag_options(project)}
        selection = self.dag_selection()
        if not options or not selection:
            return active_project_dag_identifiers(project)
        if NO_DAG_ID in selection:
            # Without a group the user sees every record of the project.
            return None
        active = self.projects.active_dag_id(project)
        identifiers: list[str] = []
        for dag_id in selection:
            identifiers.extend(dag_option_identifiers(options[dag_id]))
            if dag_id == active:
                identifiers.extend(active_project_dag_identifiers(project))
        return list(dict.fromkeys(identifiers))

    def _dag_of_record(self, project: Any, record_dag: str | None) -> str | None:
        """The group option a record belongs to, or ``None`` when no switch is needed."""
        active = self.projects.active_dag_id(project)
        if not record_dag or active == NO_DAG_ID:
            return None
        for option in dag_options(project):
            if record_dag in dag_option_identifiers(option):
                dag_id = dag_option_id(option)
                return None if dag_id == active else dag_id
        return None

    def _return_to_dag(self, dag_id: str | None) -> None:
        if not dag_id or self.projects.active_dag_id() == dag_id:
            return
        try:
            self.projects.switch_dag(dag_id)
        except Exception as exc:  # noqa: BLE001 - the work itself is done; the user can switch back
            logging.warning("Returning to the original data access group failed: %s", type(exc).__name__)

    # ---------- record list ----------
    def list_records(self, search: str = "") -> list[dict[str, Any]]:
        project = self.projects.require_current()
        search_text = str(search or "").strip() or None
        # A T.C. number is never searched as text: it becomes this device's index value.
        identity_value = self.identity.local_value(project, search_text) if valid_tc_or_none(search_text) else None
        if identity_value:
            search_text = None
        label_fields = data_entry_label_fields(self.runtime.app_config)
        records = self.browser.list_records(
            project.project_id,
            search=search_text,
            identity_value=identity_value,
            dag_identifiers=None if identity_value else self._listed_dag_identifiers(project),
            label_fields=label_fields,
            limit=RECORD_LIST_LIMIT,
        )
        # Records with unsent changes never disappear from view, whatever group they are in.
        listed = {item.record for item in records}
        waiting = {str(item.get("record")) for item in self.store.pending_changes(project.project_id)} - listed
        if waiting and not identity_value:
            records = sorted(
                [
                    *records,
                    *self.browser.list_records(
                        project.project_id, search=search_text, label_fields=label_fields, records=waiting, limit=len(waiting)
                    ),
                ],
                key=lambda item: item.record,
            )
        failures = self.send_failures()
        reviews = self.merge_reviews()
        return [
            {
                "id": item.record,
                "provisional": bool(item.provisional),
                "identity": "provisional" if item.provisional else "linked" if item.identity_hash_count else "none",
                "mergeReview": item.record in reviews,
                "label": item.label if item.label and item.label != item.record else "",
                "dag": item.dag_unique_name,
                "pending": int(item.pending_change_count or 0),
                "conflict": bool(item.conflict),
                "dirty": bool(item.dirty),
                "updated": item.local_updated_at or item.remote_updated_at or item.last_synced_at,
                "state": "review" if item.record in reviews else self._record_state(item.conflict, item.pending_change_count, failures.get(item.record)),
                "sendError": failures.get(item.record) if item.pending_change_count else None,
            }
            for item in records
        ]

    @staticmethod
    def _record_state(conflict: bool, pending: int, failure: dict[str, Any] | None) -> str:
        if conflict:
            return "conflict"
        # "moved": refused edits were put into a new repeat instance and wait to be sent again.
        if pending and failure and failure.get("reason") != "moved":
            return "failed"
        return "pending" if pending else "synced"

    # ---------- failed sends ----------
    def send_failures(self) -> dict[str, dict[str, Any]]:
        """Why the last send of a record failed, per record, until it goes through."""
        project = self.projects.current()
        if project is None:
            return {}
        payload = self.store.load_metadata(project.project_id, SEND_FAILURES_CACHE_KEY)
        return payload if isinstance(payload, dict) else {}

    def _note_send_results(self, project: Any, failed: dict[str, dict[str, Any]], sent: set[str]) -> None:
        if not failed and not sent:
            return
        failures = {record: item for record, item in self.send_failures().items() if record not in sent}
        failures.update(failed)
        self.store.cache_metadata(project.project_id, SEND_FAILURES_CACHE_KEY, failures)

    def discard_changes(self, record_id: str) -> dict[str, int]:
        """Throw away this computer's unsent edits of a record and show the last synced values again."""
        project = self.projects.require_current()
        record_id = str(record_id)
        count = self.store.discard_record_changes(project.project_id, record_id)
        failures = self.send_failures()
        if failures.pop(record_id, None) is not None:
            self.store.cache_metadata(project.project_id, SEND_FAILURES_CACHE_KEY, failures)
        with self._lock:
            self._models.pop(record_id, None)
            self._extra_contexts.pop(record_id, None)
        return {"discarded": count}

    def records_progress(self, record_ids: list[str]) -> dict[str, dict[str, int]]:
        """Completed vs total form instances per record, for the list's progress bars."""
        progress: dict[str, dict[str, int]] = {}
        for record_id in record_ids or []:
            try:
                model = self.record_model(str(record_id), dynamic_options=False)
            except ServiceError:
                raise
            except Exception:  # noqa: BLE001 - one broken record must not hide the list
                continue
            summaries = [self.section_summary(model, section) for section in model.sections]
            progress[str(record_id)] = {
                "complete": sum(1 for item in summaries if item["status"] == STATUS_COMPLETE),
                "total": len(summaries),
            }
        return progress

    def pending_total(self) -> dict[str, int]:
        project = self.projects.current()
        if project is None:
            return {"changes": 0, "records": 0}
        pending = self.store.pending_changes(project.project_id)
        return {"changes": len(pending), "records": len({str(item.get("record")) for item in pending})}

    # ---------- record model ----------
    def record_model(self, record_id: str, *, dynamic_options: bool = True, refresh: bool = False) -> FormRenderModel:
        project = self.projects.require_current()
        bundle = self.bundle()
        record_id = str(record_id)
        with self._lock:
            if dynamic_options and not refresh and record_id in self._models:
                return self._models[record_id]
            detail = self.browser.get_record_detail(project.project_id, record_id)
            self._record_dags[record_id] = detail.dag_unique_name
            model = self._build_model(detail, bundle, dynamic_options=dynamic_options)
            if dynamic_options:
                self._models[record_id] = model
            return model

    def _build_model(self, detail: RecordDetail, bundle: WorkspaceBundle, *, dynamic_options: bool) -> FormRenderModel:
        config = bundle.config
        return build_form_render_model(
            detail,
            bundle.grouped_fields,
            form_labels=config.form_labels,
            event_labels=config.event_labels,
            form_event_map=config.form_event_map,
            repeating_forms=config.repeating_forms,
            repeating_form_event_map=config.repeating_form_event_map,
            repeating_events=config.repeating_events,
            additional_contexts_by_form=self._extra_contexts.setdefault(detail.record, {}),
            dynamic_options_provider=self._dynamic_options if dynamic_options else None,
            title=detail.record,
        )

    def _dynamic_options(self, field_spec: Any, record: str) -> list[dict[str, str]]:
        sql = metadata_optional_text(field_spec, "choices")
        if not sql:
            return []
        project = self.projects.current()
        try:
            options = DynamicSqlEvaluator(
                self.store,
                field_repeat_instrument_map=field_repeat_instrument_map_for_bundle(self._bundle[1] if self._bundle else None),
            ).evaluate(sql, record=record, project_id=project.project_id if project is not None else None)
        except DynamicSqlError:
            return []
        return [{"code": option.value, "label": option.label} for option in options]

    def section_for(self, model: FormRenderModel, key: str) -> FormSectionModel:
        for section in model.sections:
            if section.context_key == key:
                return section
        raise ServiceError("Bu form kayıtta bulunamadı. Kayıt listesine dönüp yeniden açın.", code="unknown_form")

    def context_values(self, model: FormRenderModel, section: FormSectionModel) -> dict[str, Any]:
        """Saved values of the other forms in the same event and instance (for branching logic)."""
        others = [
            field
            for other in model.sections
            if other is not section
            and other.event_id == section.event_id
            and other.repeat_instrument == section.repeat_instrument
            and other.instance == section.instance
            for field in other.fields
        ]
        values = {field.field_name: field.value for field in others}
        return expand_for_logic(others, values)

    def section_summary(self, model: FormRenderModel, section: FormSectionModel) -> dict[str, Any]:
        result = evaluate_fields(section.fields, section_values(section), self.context_values(model, section))
        return {
            "status": result["status"],
            "missing": result["missing"],
            "dirty": any(field.dirty for field in section.fields),
        }

    # ---------- record map ----------
    def record_tree(self, record_id: str) -> dict[str, Any]:
        project = self.projects.require_current()
        bundle = self.bundle()
        model = self.record_model(record_id, refresh=True)
        config = bundle.config
        event_order = list(config.event_labels or {})
        form_order = list(bundle.grouped_fields)

        events: dict[str, dict[str, Any]] = {}
        for section in model.sections:
            event_id = section.event_id or ""
            event = events.setdefault(
                event_id,
                {
                    "id": event_id,
                    "label": (config.event_labels or {}).get(event_id) or event_id or "Formlar",
                    "repeating": event_id in {str(item) for item in (config.repeating_events or [])},
                    "instances": {},
                },
            )
            event_instance = "" if section.repeat_instrument else (section.instance or "")
            instance = event["instances"].setdefault(event_instance, {"n": event_instance, "forms": {}})
            form = instance["forms"].setdefault(
                section.form_name,
                {"name": section.form_name, "label": section.title, "repeating": section_is_repeating_form(section), "items": []},
            )
            summary = self.section_summary(model, section)
            form["items"].append(
                {"key": section.context_key, "fi": section.instance if section.repeat_instrument else "", **summary}
            )

        # Repeating forms and events appear in the model only once they have an
        # instance. List the empty ones too, so the first instance can be added in place.
        options = repeat_context_options(model, bundle, self.runtime.settings.ui.language)
        repeating_events = {str(item) for item in (config.repeating_events or [])}
        for option in options:
            event_id = str(option.get("event_id") or "")
            event = events.setdefault(
                event_id,
                {
                    "id": event_id,
                    "label": option.get("event_label") or (config.event_labels or {}).get(event_id) or event_id,
                    "repeating": event_id in repeating_events,
                    "instances": {},
                },
            )
            if option["kind"] != "form" or event["repeating"]:
                continue
            instance = event["instances"].setdefault("", {"n": "", "forms": {}})
            form_name = str(option.get("form_name") or "")
            instance["forms"].setdefault(
                form_name,
                {"name": form_name, "label": option.get("form_label") or form_name, "repeating": True, "items": []},
            )

        def order(values: list[str], ordering: list[str]) -> list[str]:
            rank = {value: index for index, value in enumerate(ordering)}
            return sorted(values, key=lambda value: (rank.get(value, len(rank)), value))

        def numeric(value: str) -> tuple[int, str]:
            return (int(value), value) if str(value).isdigit() else (0, str(value))

        tree_events = []
        for event_id in order(list(events), event_order):
            event = events[event_id]
            instances = []
            for key in sorted(event["instances"], key=numeric):
                instance = event["instances"][key]
                forms = [instance["forms"][name] for name in order(list(instance["forms"]), form_order)]
                for form in forms:
                    form["items"].sort(key=lambda item: numeric(item["fi"]))
                instances.append({"n": instance["n"], "forms": forms})
            tree_events.append({**{k: v for k, v in event.items() if k != "instances"}, "instances": instances})

        statuses = [item for event in tree_events for inst in event["instances"] for form in inst["forms"] for item in form["items"]]
        pending = [item for item in self.store.pending_changes(project.project_id) if str(item.get("record")) == str(record_id)]
        failure = self.send_failures().get(str(record_id)) if pending else None
        review = self.merge_review(str(record_id))
        provisional = self._provisional_row(project, str(record_id))
        if provisional is not None:
            identity = "provisional"
        else:
            identity = "linked" if self.store.record_has_identity(project.project_id, str(record_id)) else "none"
        return {
            "id": str(record_id),
            "dag": self._record_dags.get(str(record_id)),
            "conflict": bool(model.conflict),
            "state": "review" if review else self._record_state(model.conflict, len(pending), failure),
            "sendError": failure,
            "provisional": {"error": provisional.get("last_error")} if provisional else None,
            "identity": identity,
            "mergeReview": review,
            "pending": len(pending),
            "complete": sum(1 for item in statuses if item["status"] == STATUS_COMPLETE),
            "total": len(statuses),
            "events": tree_events,
            "repeatOptions": [
                {
                    "kind": option["kind"],
                    "event": option.get("event_id", ""),
                    "form": option.get("form_name", ""),
                    "label": option["label"],
                    "eventLabel": option.get("event_label", ""),
                    "formLabel": option.get("form_label", ""),
                    "next": option.get("next_instance", ""),
                }
                for option in options
            ],
        }

    # ---------- one form ----------
    def form(self, record_id: str, key: str) -> dict[str, Any]:
        model = self.record_model(record_id)
        section = self.section_for(model, key)
        groups: list[dict[str, Any]] = []
        for field in section.fields:
            if field.section_header or not groups:
                groups.append({"title": field.section_header or None, "fields": []})
            groups[-1]["fields"].append(field_payload(field))
        values = section_values(section)
        return {
            "key": section.context_key,
            "record": model.record,
            "form": section.form_name,
            "label": section.title,
            "eventLabel": " ".join(str(section.event_label or "").split()),
            "instance": section.instance,
            "repeating": section_is_repeating_form(section),
            "completion": section.completion_status,
            "conflict": bool(model.conflict),
            "sections": groups,
            "values": values,
            "dirtyFields": [field.field_name for field in section.fields if field.dirty],
            **self.evaluate(record_id, key, values),
        }

    def evaluate(self, record_id: str, key: str, values: dict[str, Any]) -> dict[str, Any]:
        model = self.record_model(record_id)
        section = self.section_for(model, key)
        return evaluate_fields(section.fields, dict(values or {}), self.context_values(model, section))

    def save_form(self, record_id: str, key: str, values: dict[str, Any]) -> dict[str, Any]:
        model = self.record_model(record_id)
        section = self.section_for(model, key)
        values = dict(values or {})
        visible = self.evaluate(record_id, key, values)["visible"]
        submitted: dict[str, Any] = {}
        for field in section.fields:
            # Hidden fields keep their stored value, as in the classic data entry screen.
            if not field_is_editable(field) or not visible.get(field.field_name, True):
                continue
            if field.field_name not in values:
                continue
            submission_key = field.context_key or field.field_name
            value = values[field.field_name]
            if field.editor == CHECKBOX_EDITOR:
                selected = {str(item) for item in value} if isinstance(value, list) else set()
                for choice in field.choices:
                    submitted[f"{submission_key}___{choice.code}"] = "1" if choice.code in selected else "0"
            else:
                submitted[submission_key] = "" if value is None else str(value)
        result = apply_form_changes(self.store, model, submitted)
        with self._lock:
            self._models.pop(str(record_id), None)
        return {"changed": result.queued_count}

    # ---------- sending ----------
    def send(self, record_ids: list[str] | None = None) -> dict[str, Any]:
        """Send pending local changes to REDCap. Records in conflict are skipped.

        Records opened offline are first checked with the identity server (see
        ``settle_provisional``); one still provisional is never sent under its local name.
        """
        project = self.projects.require_current()
        token = self.projects.token(project)
        bundle = self.bundle()
        wanted = {str(item) for item in record_ids} if record_ids else None
        settled = self.settle_provisional(project, wanted)
        if wanted is not None:
            renamed = {item["from"]: item["record"] for item in [*settled["created"], *settled["merged"]]}
            wanted = {renamed.get(record, record) for record in wanted}
        provisional = {str(item["record"]) for item in self.store.provisional_records(project.project_id)}
        pending = self.store.pending_changes(project.project_id)
        by_record: dict[str, list[dict[str, Any]]] = {}
        for item in pending:
            record = str(item.get("record"))
            if (wanted is None or record in wanted) and record not in provisional:
                by_record.setdefault(record, []).append(item)
        summaries = self.browser.list_records(project.project_id, limit=ALL_RECORDS)
        conflicts = {item.record for item in summaries if item.conflict}
        record_dags = {item.record: item.dag_unique_name for item in summaries}
        # REDCap accepts data only for records of the user's active group, so the
        # records are sent group by group: the active group first, then the others.
        groups: dict[str | None, list[str]] = {}
        for record in by_record:
            groups.setdefault(self._dag_of_record(project, record_dags.get(record)), []).append(record)
        ordered = sorted(groups.items(), key=lambda item: item[0] is not None)
        client = self.redcap_client_factory(project.api_url, token, timeout_seconds=600)
        sent = skipped = 0
        failed: list[dict[str, str]] = []
        sent_records: set[str] = set()
        original_dag = self.projects.active_dag_id(project)
        try:
            for dag_id, records in ordered:
                if dag_id is not None:
                    try:
                        self.projects.switch_dag(dag_id)
                    except ServiceError as exc:
                        failed.extend(
                            {"record": record, "reason": "dag", "message": str(exc), "detail": ""}
                            for record in records
                            if record not in conflicts
                        )
                        skipped += sum(len(by_record[record]) for record in records if record in conflicts)
                        continue
                result = self._send_records(project, client, bundle, {record: by_record[record] for record in records}, conflicts)
                sent += result["sent"]
                skipped += result["skippedConflicts"]
                failed.extend(result["failed"])
                sent_records.update(result["sentRecords"])
        finally:
            self._return_to_dag(original_dag)
            stamp = datetime.now().astimezone().isoformat(timespec="minutes")
            # Provisional records that got their REDCap name no longer exist under the old one.
            gone = {item["from"] for key in ("created", "merged", "removed") for item in settled[key]}
            self._note_send_results(
                project,
                {
                    item["record"]: {"reason": item.get("reason", "other"), "message": item["message"], "detail": item.get("detail", ""), "at": stamp}
                    for item in [*settled["failed"], *failed]
                },
                sent_records | gone,
            )
        return {"sent": sent, "skippedConflicts": skipped, "failed": [*settled["failed"], *failed], "identity": settled}

    def _send_records(
        self,
        project: Any,
        client: Any,
        bundle: WorkspaceBundle,
        by_record: dict[str, list[dict[str, Any]]],
        conflicts: set[str],
    ) -> dict[str, Any]:
        sent = skipped = 0
        failed: list[dict[str, str]] = []
        sent_records: list[str] = []
        record_id_field = project_record_id_field(bundle, self.runtime.app_config)
        for record, changes in by_record.items():
            if record in conflicts:
                skipped += len(changes)
                continue
            wrong_dates = impossible_dates(changes, bundle)
            if wrong_dates:
                failed.append(
                    {
                        "record": record,
                        "reason": "value",
                        "message": f"Şu tarihler geçerli değil: {'; '.join(wrong_dates)}. Formda düzeltip yeniden gönderin.",
                        "detail": "",
                    }
                )
                continue
            try:
                model = self.record_model(record, dynamic_options=False)
                rows, change_ids = build_redcap_import_rows_from_pending(
                    changes, model=model, bundle=bundle, app_config=self.runtime.app_config, record_id_field=record_id_field
                )
                if rows:
                    # Rows hold only the changed fields, so "overwrite" changes nothing else;
                    # it is what lets a cleared value reach REDCap ("normal" ignores blanks).
                    client.import_records(rows, overwrite_behavior="overwrite", return_content="ids")
                for change_id in change_ids:
                    self.store.mark_change_status(change_id, "submitted")
            except Exception as exc:  # noqa: BLE001 - report per record and continue
                failed.append({"record": record, **explain_import_error(exc)})
                continue
            sent += len(change_ids)
            sent_records.append(record)
            remaining = [
                item for item in self.store.pending_changes(project.project_id) if str(item.get("record")) == record
            ]
            if not remaining:
                self.store.mark_record_clean(project.project_id, record)
            with self._lock:
                self._models.pop(record, None)
        return {"sent": sent, "skippedConflicts": skipped, "failed": failed, "sentRecords": sent_records}

    # ---------- records opened offline ----------
    def settle_provisional(self, project: Any, wanted: set[str] | None = None) -> dict[str, list[dict[str, Any]]]:
        """Check records opened offline with the identity server.

        * created: the server opened the record; the provisional one takes its name.
        * merged: the patient already had a record the user can reach; the edits move
          onto it, and values that differ from it wait there for the user's review.
        * removed: the patient has a record in a group this user cannot see; the
          provisional record is deleted and only the other record's number is reported.
        * failed: still provisional, with the reason.
        """
        report: dict[str, list[dict[str, Any]]] = {"created": [], "merged": [], "removed": [], "failed": []}
        waiting = [
            item
            for item in self.store.provisional_records(project.project_id)
            if wanted is None or str(item["record"]) in wanted
        ]
        if not waiting:
            return report
        try:
            device = self.identity.device(project, refresh=True)
        except ServiceError as exc:
            report["failed"].extend(self._provisional_failure(project, item, str(exc)) for item in waiting)
            return report
        current = []
        for item in waiting:
            if item["key_id"] != device.key_id:
                message = "Kimlik sunucusunun anahtarı değişti. Bu geçici kaydı silip hastayı T.C. kimlik numarasıyla yeniden açın."
                report["failed"].append(self._provisional_failure(project, item, message))
            else:
                current.append(item)
        if not current:
            return report
        record_id_field = project_record_id_field(self.bundle(), self.runtime.app_config)
        by_ref = {str(item["record"]): item for item in current}
        original_dag = self.projects.active_dag_id(project)
        try:
            # First without creating: the answer needs no group switch.
            answers: dict[str, dict[str, Any]] = {}
            for batch in batched_items(current, IDENTITY_BATCH):
                answers.update(self.identity.resolve(project, [{"ref": item["record"], "sealed": item["sealed"]} for item in batch], create=False))
            to_create: dict[str | None, list[dict[str, Any]]] = {}
            for ref, item in by_ref.items():
                answer = answers.get(ref) or {"outcome": "error", "message": "Kimlik sunucusu bu kaydı yanıtlamadı."}
                if answer.get("outcome") == OUTCOME_NONE:
                    to_create.setdefault(item.get("dag_id") or None, []).append(item)
                else:
                    self._settle_one(project, item, answer, record_id_field, report)
            # Then create, group by group: REDCap opens a record in the user's active group.
            for dag_id, items in to_create.items():
                if dag_id and dag_id != self.projects.active_dag_id():
                    try:
                        self.projects.switch_dag(dag_id)
                    except ServiceError as exc:
                        report["failed"].extend(self._provisional_failure(project, item, str(exc)) for item in items)
                        continue
                for batch in batched_items(items, IDENTITY_BATCH):
                    created = self.identity.resolve(project, [{"ref": item["record"], "sealed": item["sealed"]} for item in batch], create=True)
                    for item in batch:
                        answer = created.get(str(item["record"])) or {"outcome": "error", "message": "Kimlik sunucusu bu kaydı yanıtlamadı."}
                        self._settle_one(project, item, answer, record_id_field, report)
        except IdentityRegistryError as exc:
            done = {entry["from"] for key in ("created", "merged", "removed") for entry in report[key]} | {
                entry["record"] for entry in report["failed"]
            }
            message = identity_service_error(exc).args[0]
            report["failed"].extend(
                self._provisional_failure(project, item, message) for ref, item in by_ref.items() if ref not in done
            )
        finally:
            self._return_to_dag(original_dag)
            with self._lock:
                for ref in by_ref:
                    self._models.pop(ref, None)
                    self._extra_contexts.pop(ref, None)
        return report

    def _settle_one(
        self,
        project: Any,
        item: dict[str, Any],
        answer: dict[str, Any],
        record_id_field: str | None,
        report: dict[str, list[dict[str, Any]]],
    ) -> None:
        provisional = str(item["record"])
        outcome = str(answer.get("outcome") or "")
        record = str(answer.get("record") or "").strip()
        keys = IdentityKeys(value=str(item["value"]), sealed=str(item["sealed"]), key_id=str(item["key_id"]))
        if outcome == OUTCOME_CREATED and record:
            self.store.rename_record(project.project_id, provisional, record, record_id_field=record_id_field)
            self.identity.remember(project, record, keys)
            report["created"].append({"from": provisional, "record": record})
        elif outcome == OUTCOME_ACCESSIBLE and record:
            if not self._record_is_local(project, record):
                self._pull_records(project, [record])
                dag_id = self._dag_id_of_group(project, answer.get("dag_group_id"))
                if dag_id:
                    self._remember_new_record_dag(project, record, dag_id)
            differences = self.store.merge_record_into(
                project.project_id, provisional, record, skip_fields=[record_id_field] if record_id_field else []
            )
            self.identity.remember(project, record, keys)
            if differences:
                self._add_merge_review(project, record, provisional, differences)
            with self._lock:
                self._models.pop(record, None)
            report["merged"].append({"from": provisional, "record": record, "differences": len(differences)})
        elif outcome == OUTCOME_INACCESSIBLE and record:
            self.store.delete_record_locally(project.project_id, provisional)
            report["removed"].append({"from": provisional, "record": record})
        else:
            report["failed"].append(self._provisional_failure(project, item, result_error_message(answer)))

    def _provisional_failure(self, project: Any, item: dict[str, Any], message: str) -> dict[str, Any]:
        self.store.note_provisional_error(project.project_id, str(item["record"]), message)
        return {"record": str(item["record"]), "reason": "provisional", "message": message, "detail": ""}

    # ---------- reviewing a merge ----------
    # When a patient opened offline already had a record, the offline values that
    # differ from that record's are held back until the user picks a value for each.
    def merge_reviews(self) -> dict[str, dict[str, Any]]:
        project = self.projects.current()
        if project is None:
            return {}
        payload = self.store.load_metadata(project.project_id, MERGE_REVIEWS_CACHE_KEY)
        return payload if isinstance(payload, dict) else {}

    def _add_merge_review(self, project: Any, record: str, provisional: str, differences: list[dict[str, Any]]) -> None:
        reviews = self.merge_reviews()
        previous = reviews.get(record, {}).get("differences") or []
        keys = {(d["event_id"], d["field_name"], d["repeat_instrument"], d["instance"]) for d in differences}
        kept = [d for d in previous if (d["event_id"], d["field_name"], d["repeat_instrument"], d["instance"]) not in keys]
        reviews[record] = {
            "from": provisional,
            "at": datetime.now().astimezone().isoformat(timespec="minutes"),
            "differences": [*kept, *differences],
        }
        self.store.cache_metadata(project.project_id, MERGE_REVIEWS_CACHE_KEY, reviews)
        self.store.mark_record_conflicts(project_id=project.project_id, records=[record])

    def merge_review(self, record_id: str) -> dict[str, Any] | None:
        """The values to review on a record, with field labels, or ``None``."""
        review = self.merge_reviews().get(str(record_id))
        if not review:
            return None
        fields = self._field_specs()
        differences = []
        for item in review.get("differences") or []:
            label, server_text, local_text = describe_value_pair(fields, str(item["field_name"]), item.get("server"), item.get("local"))
            differences.append({**item, "key": merge_key(item), "label": label, "serverText": server_text, "localText": local_text})
        return {"from": review.get("from"), "at": review.get("at"), "differences": differences}

    def resolve_merge(self, record_id: str, keep_server: list[str]) -> dict[str, Any]:
        """Finish a merge review: ``keep_server`` lists the values that stay as in REDCap."""
        project = self.projects.require_current()
        record_id = str(record_id)
        reviews = self.merge_reviews()
        review = reviews.get(record_id)
        if not review:
            raise ServiceError("Bu kayıtta incelenecek birleştirme yok.", code="no_merge_review")
        chosen = {str(key) for key in keep_server or []}
        keys = [
            (str(item["event_id"]), str(item["field_name"]), str(item["repeat_instrument"]), str(item["instance"]))
            for item in review.get("differences") or []
            if merge_key(item) in chosen
        ]
        undone = self.store.discard_field_changes(project.project_id, record_id, keys) if keys else 0
        reviews.pop(record_id, None)
        self.store.cache_metadata(project.project_id, MERGE_REVIEWS_CACHE_KEY, reviews)
        self.store.mark_record_conflicts(project_id=project.project_id, records=[record_id], conflict=False)
        with self._lock:
            self._models.pop(record_id, None)
        return {"keptServer": undone}

    # ---------- records changed here and in REDCap ----------
    def conflict_review(self, record_id: str) -> dict[str, Any]:
        """Compare a record's unsent edits with its values in REDCap now, fetched for this.

        The sync leaves a record alone when it changed in REDCap while edits made here wait to
        be sent; this is where the user sees both sides and chooses.
        """
        project = self.projects.require_current()
        record_id = str(record_id)
        bundle = self.bundle()
        values, remote_updated_at = self._fetch_server_record(project, record_id)
        fetched_at = datetime.now().astimezone().isoformat(timespec="minutes")
        self._conflict_snapshots[record_id] = {"values": values, "remote_updated_at": remote_updated_at, "at": fetched_at}
        sorted_values = self._compare_with_server(project, record_id, values)
        describe = self._conflict_item_describer(bundle)
        return {
            "record": record_id,
            "fetchedAt": fetched_at,
            "both": [describe(item) for item in sorted_values["both"]],
            "mine": [describe(item) for item in sorted_values["mine"]],
            "server": [describe(item) for item in sorted_values["server"]],
            "same": len(sorted_values["same"]),
        }

    def resolve_conflict(self, record_id: str, keep_server: list[str], keep_local: list[str]) -> dict[str, int]:
        """Apply the user's choices: REDCap's values come in, the chosen edits stay to be sent."""
        project = self.projects.require_current()
        record_id = str(record_id)
        snapshot = self._conflict_snapshots.get(record_id)
        if not snapshot:
            raise ServiceError("Karşılaştırma bilgisi artık yok; “Farkları göster”e yeniden basın.", code="no_conflict_review")
        sorted_values = self._compare_with_server(project, record_id, snapshot["values"])
        both = {key_text(item["key"]): item["key"] for item in sorted_values["both"]}
        take_server = {str(key) for key in keep_server or []} & set(both)
        take_local = {str(key) for key in keep_local or []} & set(both)
        if set(both) - take_server - take_local:
            raise ServiceError(
                "Bu kayıt karşılaştırmayı açtığınızdan beri değişti; karşılaştırmayı yeniden açıp her alan için seçim yapın.",
                code="conflict_choice_missing",
            )
        drop = [both[key] for key in take_server] + [item["key"] for item in sorted_values["same"]]
        result = self.store.resolve_conflict(
            project.project_id, record_id, snapshot["values"], remote_updated_at=snapshot["remote_updated_at"], drop=drop
        )
        self._conflict_snapshots.pop(record_id, None)
        with self._lock:
            self._models.pop(record_id, None)
        return {"kept": result["kept"], "fromServer": len(sorted_values["server"]) + len(take_server)}

    def _compare_with_server(self, project: Any, record_id: str, values: list[Any]) -> dict[str, list[dict[str, Any]]]:
        pending = [item for item in self.store.pending_changes(project.project_id) if str(item.get("record")) == record_id]
        return compare_with_server(pending, self.store.redcap_data_rows(project.project_id, record_id), values)

    def _fetch_server_record(self, project: Any, record_id: str) -> tuple[list[Any], str | None]:
        """The record's values in REDCap now, and REDCap's time of its last change."""
        token = self.projects.token(project)
        config = load_data_entry_sync_config(self.runtime.app_config, api_url=project.api_url)
        record_dag = self._record_dags.get(record_id)
        if record_dag is None:
            found = self.browser.list_records(project.project_id, records={record_id}, limit=1)
            record_dag = found[0].dag_unique_name if found else None
        dag_id = self._dag_of_record(project, record_dag)
        original_dag = self.projects.active_dag_id(project)
        try:
            if dag_id is not None:
                self.projects.switch_dag(dag_id)
            client = self.sync_client_factory(config, token)
            values = [value for value in client.get_record_data(records=[record_id]).values if str(value.record) == record_id]
            remote_updated_at = None
            synced_at = self.store.record_remote_updated_at(project.project_id, record_id)
            for since in dict.fromkeys([synced_at, None]):
                manifest = client.get_sync_manifest(since=since)
                remote_updated_at = next(
                    (item.remote_updated_at for item in manifest.records if str(item.record) == record_id and item.remote_updated_at), None
                )
                if remote_updated_at:
                    break
        except ServiceError:
            raise
        except Exception as exc:  # noqa: BLE001
            logging.warning("Fetching a record in conflict failed: %s", type(exc).__name__)
            raise connection_error(exc, "REDCap'teki güncel değerler alınamadı", "conflict_fetch_failed") from exc
        finally:
            if dag_id is not None:
                self._return_to_dag(original_dag)
        if not values:
            raise ServiceError(
                "Bu kayıt REDCap'te bulunamadı ya da artık size açık değil. Kaydın REDCap'teki durumunu kontrol edin; "
                "bu bilgisayardaki değişiklikleri geri alabilirsiniz.",
                code="record_not_on_server",
            )
        if not remote_updated_at:
            logging.warning("REDCap gave no change time for a record in conflict")
        return values, remote_updated_at

    def _conflict_item_describer(self, bundle: WorkspaceBundle) -> Callable[[dict[str, Any]], dict[str, Any]]:
        """Turns a compared value into what the comparison screen shows (labels, choice texts)."""
        config = bundle.config
        form_order = {name: index for index, name in enumerate(bundle.grouped_fields)}
        event_order = {name: index for index, name in enumerate(config.event_labels or {})}
        specs: dict[str, Any] = {}
        field_order: dict[str, int] = {}
        for fields in bundle.grouped_fields.values():
            for field in fields:
                specs[field.field_name] = field
                field_order[field.field_name] = len(field_order)
        form_labels = config.form_labels or {}
        event_labels = config.event_labels or {}

        def describe(item: dict[str, Any]) -> dict[str, Any]:
            event_id, field_name, instrument, instance = item["key"]
            base_name = field_name.partition("___")[0]
            spec = specs.get(base_name)
            if spec is not None:
                form = str(spec.form_name)
                label, *texts = describe_values(specs, field_name, item["base"], item["server"], item["local"])
            elif field_name.endswith("_complete") and field_name[: -len("_complete")] in form_order:
                form = field_name[: -len("_complete")]
                label = "Form durumu"
                texts = [FORM_STATUS_TEXT.get(str(value or ""), str(value or "")) for value in (item["base"], item["server"], item["local"])]
            else:
                form, label = "", field_name
                texts = [str(value or "") for value in (item["base"], item["server"], item["local"])]
            return {
                "key": key_text(item["key"]),
                "form": form,
                "formLabel": form_labels.get(form) or form,
                "event": event_id,
                "eventLabel": event_labels.get(event_id) or event_id,
                "instance": instance,
                "instrument": instrument,
                "label": label,
                "baseText": texts[0],
                "serverText": texts[1],
                "localText": texts[2] if item["local"] is not None else None,
                "order": [
                    event_order.get(event_id, len(event_order)),
                    form_order.get(form, len(form_order)),
                    int(instance) if instance.isdigit() else 0,
                    field_order.get(base_name, len(field_order)),
                ],
            }

        return describe

    def _field_specs(self) -> dict[str, Any]:
        try:
            bundle = self.bundle()
        except ServiceError:
            return {}
        return {field.field_name: field for fields in bundle.grouped_fields.values() for field in fields}

    # ---------- sync ----------
    def sync(self, progress: Callable[..., None] | None = None) -> dict[str, Any]:
        project = self.projects.require_current()
        token = self.projects.token(project)
        config = load_data_entry_sync_config(self.runtime.app_config, api_url=project.api_url)
        metadata_error = self._refresh_form_definitions()
        passes = self._sync_passes(project)
        names = {dag_option_id(option): dag_option_name(option) for option in dag_options(project)}
        totals = {"checked": 0, "pulled": 0, "conflicts": 0, "values": 0}
        original_dag = self.projects.active_dag_id(project)
        try:
            for index, dag_id in enumerate(passes):
                if progress:
                    progress("dag", index, len(passes), names.get(dag_id or original_dag or "", ""))
                if dag_id is not None:
                    self.projects.switch_dag(dag_id)
                report = DataEntrySyncService(self.store, self.sync_client_factory(config, token)).sync_read_only()
                totals["checked"] += report.manifest_records
                totals["pulled"] += len(report.pulled_records)
                totals["conflicts"] += len(report.conflict_records)
                totals["values"] += report.values_updated
        finally:
            self._return_to_dag(original_dag)
        # The patient index covers every group the user can reach, so one download is enough.
        identity_error = None
        try:
            totals["identities"] = self.identity.refresh_index(project)
        except ServiceError as exc:
            identity_error = str(exc)
        stamp = datetime.now().astimezone().isoformat(timespec="minutes")
        self.store.cache_metadata(project.project_id, LAST_SYNC_CACHE_KEY, {"at": stamp})
        self.invalidate()
        return {**totals, "lastSync": stamp, "identityError": identity_error, "metadataError": metadata_error}

    def _refresh_form_definitions(self) -> str | None:
        """Download the form definitions with each sync, so changes made in REDCap (a form that
        now repeats, a new field) reach this computer. A failure does not stop the sync; it is
        returned for the user."""
        try:
            result = self.projects.refresh_metadata()
        except ServiceError as exc:
            if exc.code == "config_not_managed":
                return None  # a project file kept outside the app folder is updated by hand
            return str(exc)
        if result.get("repeatError"):
            return f"Tekrarlanan formların listesi alınamadı ({result['repeatError']})."
        return None

    def _sync_passes(self, project: Any) -> list[str | None]:
        """Groups to pull, one server pass each; ``None`` means the active group as it is."""
        selection = self.dag_selection()
        active = self.projects.active_dag_id(project)
        if not selection:
            return [None]
        if NO_DAG_ID in selection:
            # Without a group the server already returns every record.
            return [None if active == NO_DAG_ID else NO_DAG_ID]
        others = [dag_id for dag_id in selection if dag_id != active]
        return ([None] if active in selection else []) + others

    def last_sync(self) -> str | None:
        project = self.projects.current()
        if project is None:
            return None
        payload = self.store.load_metadata(project.project_id, LAST_SYNC_CACHE_KEY)
        return payload.get("at") if isinstance(payload, dict) else None

    # ---------- new record ----------
    def create_record(self, tc_identity_no: str, dag_id: str | None = None) -> dict[str, Any]:
        """Find or open the record of a patient by T.C. kimlik no.

        A patient in this computer's index opens at once. Otherwise the server decides,
        because the patient may have a record in a group this user cannot see: then
        nothing is created and only that record's number is shown. Offline, a
        provisional record is opened here and checked with the server on sending.
        """
        project = self.projects.require_current()
        keys = self.identity.keys_for(project, tc_identity_no)
        local = self.identity.find_local(project, keys)
        if local is not None:
            return {"outcome": "existing", "id": local["record"], "created": False, "provisional": local["provisional"]}
        dag_id = str(dag_id) if dag_id else None
        try:
            found = self.identity.resolve_one(project, keys, create=False)
        except IdentityRegistryError as exc:
            if exc.offline:
                return self._open_provisional(project, keys, dag_id)
            raise identity_service_error(exc) from exc
        if found.get("outcome") == OUTCOME_NONE:
            # The record is created in the user's active group, so switch to the chosen one first.
            original_dag = self.projects.active_dag_id(project)
            try:
                if dag_id:
                    self.projects.switch_dag(dag_id)
                found = self.identity.resolve_one(project, keys, create=True)
            except IdentityRegistryError as exc:
                raise identity_service_error(exc) from exc
            finally:
                if dag_id:
                    self._return_to_dag(original_dag)
        return self._resolved_record(project, keys, found)

    def link_identity(self, record_id: str, tc_identity_no: str, *, replace: bool = False) -> dict[str, Any]:
        """Bind an existing record to its patient's T.C. kimlik no (needs the server).

        Outcomes: ``attached``, ``unchanged`` (already bound to this patient),
        ``replaced`` (with ``replace``), ``duplicate`` (the patient has another record:
        ``record``, ``accessible``) and ``other_identity`` (the record is bound to another
        patient; asking again with ``replace`` rebinds it).
        """
        project = self.projects.require_current()
        record_id = str(record_id)
        if self._provisional_row(project, record_id) is not None:
            raise ServiceError(
                "Bu geçici kaydın hastası zaten belli; gönderdiğinizde sunucuda doğrulanacak.", code="provisional"
            )
        keys = self.identity.keys_for(project, tc_identity_no)
        try:
            result = self.identity.link(project, record_id, keys, replace=replace)
        except IdentityRegistryError as exc:
            if exc.code == "duplicate_identity":
                return {
                    "outcome": "duplicate",
                    "record": str(exc.extra.get("record") or ""),
                    "accessible": bool(exc.extra.get("accessible")),
                }
            if exc.code == "record_has_other_identity":
                return {"outcome": "other_identity", "record": record_id}
            if exc.code == "record_not_found":
                raise ServiceError(
                    "Bu kayıt REDCap'te bulunamadı. Yeni açıldıysa önce değişikliklerini gönderin.", code="record_not_found"
                ) from exc
            raise identity_service_error(exc) from exc
        return {"outcome": str(result.get("outcome") or "attached"), "record": record_id}

    # ---------- bulk identity, for app administrators ----------
    def bulk_identity_access(self) -> dict[str, Any]:
        project = self.projects.require_current()
        try:
            BulkIdentityLink(self.identity, project).access()
        except ServiceError as exc:
            return {"allowed": False, "message": str(exc), "code": exc.code}
        return {"allowed": True}

    def identity_sheet(self, path: str, sheet: str | None = None) -> dict[str, Any]:
        """Columns of a spreadsheet and how many valid numbers each holds; no cell values."""
        return describe_sheet(read_sheet(path, sheet))

    def bulk_link_identity(
        self,
        path: str,
        sheet: str | None,
        record_column: str,
        tc_column: str,
        *,
        skip_linked: bool = True,
        progress: Callable[..., None] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """Bind the spreadsheet's records to their patients. The page gets the problem rows."""
        project = self.projects.require_current()
        rows = sheet_rows(read_sheet(path, sheet), record_column, tc_column)
        report = BulkIdentityLink(self.identity, project).run(
            rows, skip_linked=skip_linked, progress=progress, cancelled=cancelled
        )
        self._bulk_report = report
        return page_report(report)

    def bulk_identity_report_csv(self) -> str:
        if not self._bulk_report:
            raise ServiceError("Kaydedilecek bir yükleme raporu yok.", code="no_report")
        return report_csv(self._bulk_report)

    def _provisional_row(self, project: Any, record_id: str) -> dict[str, Any] | None:
        return next(
            (item for item in self.store.provisional_records(project.project_id) if str(item["record"]) == str(record_id)),
            None,
        )

    def _resolved_record(self, project: Any, keys: IdentityKeys, result: dict[str, Any]) -> dict[str, Any]:
        outcome = str(result.get("outcome") or "")
        record = str(result.get("record") or "").strip()
        if outcome == OUTCOME_INACCESSIBLE and record:
            return {"outcome": "inaccessible", "id": None, "record": record, "created": False}
        if outcome not in (OUTCOME_CREATED, OUTCOME_ACCESSIBLE) or not record:
            raise ServiceError(result_error_message(result), code=str(result.get("error") or "create_failed"))
        self.identity.remember(project, record, keys)
        self.store.set_record_dag(project.project_id, record, None)
        dag_id = self._dag_id_of_group(project, result.get("dag_group_id"))
        if outcome == OUTCOME_CREATED:
            if dag_id:
                self._remember_new_record_dag(project, record, dag_id)
            return {"outcome": "created", "id": record, "created": True}
        if not self._record_is_local(project, record):
            self._pull_records(project, [record])
            if dag_id:
                self._remember_new_record_dag(project, record, dag_id)
        return {"outcome": "existing", "id": record, "created": False}

    def _open_provisional(self, project: Any, keys: IdentityKeys, dag_id: str | None) -> dict[str, Any]:
        """A record that exists only here until the server has checked the patient."""
        known = {item.record for item in self.browser.list_records(project.project_id, limit=ALL_RECORDS)}
        record = new_provisional_record_id(known)
        dag_id = dag_id or self.projects.active_dag_id(project)
        self.store.add_provisional_record(
            project.project_id, record, value=keys.value, sealed=keys.sealed, key_id=keys.key_id, dag_id=dag_id
        )
        if dag_id:
            self._remember_new_record_dag(project, record, dag_id)
        return {"outcome": "provisional", "id": record, "created": True, "provisional": True}

    def _record_is_local(self, project: Any, record: str) -> bool:
        return bool(self.browser.list_records(project.project_id, records={str(record)}, limit=1))

    def _pull_records(self, project: Any, records: list[str]) -> None:
        """Fetch a few records the user can reach but has not synced yet."""
        token = self.projects.token(project)
        config = load_data_entry_sync_config(self.runtime.app_config, api_url=project.api_url)
        try:
            DataEntrySyncService(self.store, self.sync_client_factory(config, token)).pull_records(records)
        except Exception as exc:  # noqa: BLE001 - the record opens empty and arrives with the next sync
            logging.warning("Pulling a matched record failed: %s", type(exc).__name__)

    @staticmethod
    def _dag_id_of_group(project: Any, group_id: Any) -> str | None:
        """The group option of a REDCap group id from the identity server."""
        if group_id in (None, "", 0, "0"):
            return None
        for option in dag_options(project):
            if not option.get("no_assignment") and str(option.get("data_access_group_id") or "") == str(group_id):
                return dag_option_id(option)
        return None

    def _remember_new_record_dag(self, project: Any, record_id: str, dag_id: str) -> None:
        """Tag a new record with its group locally and keep that group in view."""
        option = next((item for item in dag_options(project) if dag_option_id(item) == dag_id), None)
        identifiers = dag_option_identifiers(option) if option and dag_id != NO_DAG_ID else []
        if identifiers:
            self.store.set_record_dag(project.project_id, record_id, identifiers[0])
        selection = self.dag_selection()
        if selection and dag_id not in selection:
            self.set_dag_selection([*selection, dag_id])

    # ---------- repeating events and forms ----------
    def add_repeat(self, record_id: str, kind: str, event_id: str, form_name: str = "") -> dict[str, Any]:
        bundle = self.bundle()
        model = self.record_model(record_id, refresh=True)
        options = repeat_context_options(model, bundle, self.runtime.settings.ui.language)
        option = next(
            (
                item
                for item in options
                if item["kind"] == kind
                and str(item.get("event_id", "")) == str(event_id or "")
                and (kind != "form" or str(item.get("form_name", "")) == str(form_name or ""))
            ),
            None,
        )
        if option is None:
            raise ServiceError("Bu form veya olay için yeni tekrar eklenemiyor.", code="no_repeat")
        with self._lock:
            bucket = self._extra_contexts.setdefault(str(record_id), {})
            for name, context in (option.get("contexts_by_form") or {}).items():
                contexts = bucket.setdefault(str(name), [])
                if tuple(context) not in contexts:
                    contexts.append(tuple(context))
            self._models.pop(str(record_id), None)
        model = self.record_model(record_id, refresh=True)
        form_name_sel, event_sel, repeat_sel, instance_sel = option["select_context"]
        for section in model.sections:
            if (section.form_name, section.event_id, section.repeat_instrument, section.instance) == (
                form_name_sel,
                event_sel,
                repeat_sel,
                instance_sel,
            ):
                name = option.get("form_label") if kind == "form" else option.get("event_label")
                label = " ".join(f"{name or option['label']} {option.get('next_instance') or ''}".split())
                return {"key": section.context_key, "label": label}
        raise ServiceError("Yeni tekrar oluşturulamadı.", code="no_repeat")


def describe_value_pair(fields: dict[str, Any], field_name: str, server: Any, local: Any) -> tuple[str, str, str]:
    """A field's label and two of its stored values as the user reads them (choice labels)."""
    label, server_text, local_text = describe_values(fields, field_name, server, local)
    return label, server_text, local_text


def describe_values(fields: dict[str, Any], field_name: str, *values: Any) -> tuple[str, ...]:
    """A field's label and some of its stored values as the user reads them (choice labels)."""
    base, _, code = field_name.partition("___")
    spec = fields.get(base)
    label = str(getattr(spec, "field_label", "") or base) if spec else field_name
    choices = {str(choice.code): str(choice.label) for choice in getattr(spec, "choices_options", None) or []}
    if code:
        # One box of a checkbox field: "1" ticked, "0" not.
        label = f"{label}: {choices.get(code, code)}"
        return label, *("İşaretli" if str(value) == "1" else "İşaretsiz" for value in values)
    if str(getattr(spec, "text_validation", "") or "").strip().lower().startswith("date"):
        return label, *(shown_date(str(value if value is not None else "")) for value in values)
    return label, *(choices.get(str(value), str(value if value is not None else "")) for value in values)


def shown_date(value: str) -> str:
    """A stored date (2025-03-14, maybe with a time) as people write it: 14.03.2025."""
    match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})(.*)", value)
    return f"{match[3]}.{match[2]}.{match[1]}{match[4]}" if match else value


# REDCap's form status field (<form>_complete).
FORM_STATUS_TEXT = {"": "", "0": "Tamamlanmadı", "1": "Doğrulanmadı", "2": "Tamamlandı"}


def merge_key(item: dict[str, Any]) -> str:
    return "|".join(str(item.get(part) or "") for part in ("event_id", "field_name", "repeat_instrument", "instance"))


def batched_items(items: list[Any], size: int) -> list[list[Any]]:
    return [items[index : index + size] for index in range(0, len(items), size)]


def new_provisional_record_id(taken: set[str]) -> str:
    """A local name for a record the server has not created yet ("G" for geçici)."""
    while True:
        record = PROVISIONAL_PREFIX + secrets.token_hex(3).upper()
        if record not in taken:
            return record


def store_path_for(app_home: str | Path) -> Path:
    return data_entry_store_path(app_home)

"""Record list, record map, form editing, saving and sending for the web interface.

Everything here is plain Python over the local SQLite cache (``DataEntryStore``) and
the project's REDCap metadata (``WorkspaceBundle``). Results are JSON-ready dicts.

A record is shown as a tree: events -> event instances -> forms -> form instances.
Each form instance is addressed by its ``context_key`` from the form model, so the
interface never has to understand REDCap's event/repeat rules.
"""

from __future__ import annotations

import logging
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
from identity_registry_client import IdentityRegistryClient, load_identity_registry_config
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
    mask_tc_identity,
    project_config_needs_server_metadata,
    project_record_id_field,
    repeat_context_options,
)
from services.errors import ServiceError
from services.projects import NO_DAG_ID, ProjectService, dag_option_id, dag_option_identifiers, dag_option_name, dag_options
from services.redcap_branching import evaluate_branching_logic
from services.redcap_errors import explain_import_error
from submission_service import normalize_tc_identity_no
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
        self._lock = threading.RLock()
        self._bundle: tuple[str, WorkspaceBundle] | None = None
        # Repeat instances the user added but has not saved yet, per record.
        self._extra_contexts: dict[str, dict[str, list[tuple[str, str, str]]]] = {}
        self._models: dict[str, FormRenderModel] = {}
        self._record_dags: dict[str, str | None] = {}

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
            return bundle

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
            "Bu projenin form tanımları bu bilgisayarda yok. Ayarlar'dan projeyi yeniden bağlayın.",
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
        label_fields = data_entry_label_fields(self.runtime.app_config)
        records = self.browser.list_records(
            project.project_id,
            search=search_text,
            dag_identifiers=self._listed_dag_identifiers(project),
            label_fields=label_fields,
            limit=RECORD_LIST_LIMIT,
        )
        # Records with unsent changes never disappear from view, whatever group they are in.
        listed = {item.record for item in records}
        waiting = {str(item.get("record")) for item in self.store.pending_changes(project.project_id)} - listed
        if waiting:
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
        return [
            {
                "id": item.record,
                "label": item.label if item.label and item.label != item.record else "",
                "dag": item.dag_unique_name,
                "pending": int(item.pending_change_count or 0),
                "conflict": bool(item.conflict),
                "dirty": bool(item.dirty),
                "updated": item.local_updated_at or item.remote_updated_at or item.last_synced_at,
                "state": self._record_state(item.conflict, item.pending_change_count, failures.get(item.record)),
                "sendError": failures.get(item.record) if item.pending_change_count else None,
            }
            for item in records
        ]

    @staticmethod
    def _record_state(conflict: bool, pending: int, failure: dict[str, Any] | None) -> str:
        if conflict:
            return "conflict"
        if pending and failure:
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
        return {
            "id": str(record_id),
            "dag": self._record_dags.get(str(record_id)),
            "conflict": bool(model.conflict),
            "state": self._record_state(model.conflict, len(pending), failure),
            "sendError": failure,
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
        """Send pending local changes to REDCap. Records in conflict are skipped."""
        project = self.projects.require_current()
        token = self.projects.token(project)
        bundle = self.bundle()
        pending = self.store.pending_changes(project.project_id)
        wanted = {str(item) for item in record_ids} if record_ids else None
        by_record: dict[str, list[dict[str, Any]]] = {}
        for item in pending:
            record = str(item.get("record"))
            if wanted is None or record in wanted:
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
            self._note_send_results(
                project,
                {item["record"]: {"reason": item.get("reason", "other"), "message": item["message"], "detail": item.get("detail", ""), "at": stamp} for item in failed},
                sent_records,
            )
        return {"sent": sent, "skippedConflicts": skipped, "failed": failed}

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

    # ---------- sync ----------
    def sync(self, progress: Callable[..., None] | None = None) -> dict[str, Any]:
        project = self.projects.require_current()
        token = self.projects.token(project)
        config = load_data_entry_sync_config(self.runtime.app_config, api_url=project.api_url)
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
        stamp = datetime.now().astimezone().isoformat(timespec="minutes")
        self.store.cache_metadata(project.project_id, LAST_SYNC_CACHE_KEY, {"at": stamp})
        self.invalidate()
        return {**totals, "lastSync": stamp}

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
        """Open a record for a patient on the server (or find the existing one).

        The record is created in the chosen group, so the group is switched first.
        """
        project = self.projects.require_current()
        normalized = normalize_tc_identity_no(tc_identity_no)
        if not normalized:
            raise ServiceError("Geçerli bir T.C. kimlik numarası girin.", code="bad_tc")
        original_dag = self.projects.active_dag_id(project)
        dag_id = str(dag_id) if dag_id else None
        token = self.projects.token(project)
        identity_config = load_identity_registry_config(self.runtime.app_config)
        if not identity_config.api_url:
            identity_config.api_url = project.api_url
        try:
            if dag_id:
                self.projects.switch_dag(dag_id)
            try:
                result = self.identity_client_factory(identity_config, token).create_record_by_tc(normalized)
            except Exception as exc:  # noqa: BLE001
                raise ServiceError(f"Kayıt açılamadı: {exc}", code="create_failed") from exc
        finally:
            if dag_id:
                self._return_to_dag(original_dag)
        record_id = str(result.record_id or "").strip()
        if not record_id:
            raise ServiceError("Kayıt açılamadı: sunucu kayıt numarası döndürmedi.", code="create_failed")
        if result.created and dag_id:
            self._remember_new_record_dag(project, record_id, dag_id)
        return {"id": record_id, "created": bool(result.created), "tcMasked": mask_tc_identity(normalized)}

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


def store_path_for(app_home: str | Path) -> Path:
    return data_entry_store_path(app_home)

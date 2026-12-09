"""Data entry rules that do not depend on any GUI.

Moved out of ``gui/data_entry_page.py`` so the classic Qt screens and the web interface
share one implementation: project and DAG resolution, REDCap import rows for pending
changes, repeating event/form contexts and AI-fill configuration.
"""

from __future__ import annotations

import csv
import json
import re
from copy import deepcopy
from datetime import date
from pathlib import Path
from typing import Any, Callable

from data_entry_form_model import DESCRIPTION_EDITOR, READONLY_EDITOR
from gui.i18n import tr
from services.ai import NOT_CONFIGURED_TEXT, resolve_ai
from services.central_rules import use_central_rules
from services.errors import ServiceError
from settings_store import RedcapProjectToken
from workspace_flow import WorkspaceBundle


def data_entry_store_path(app_home: str | Path) -> Path:
    return Path(app_home).expanduser().resolve() / "data_entry.sqlite3"


def current_redcap_project_token(settings: Any) -> RedcapProjectToken | None:
    redcap = getattr(settings, "redcap", None)
    selected_project_id = getattr(redcap, "selected_project_id", None)
    if not selected_project_id:
        return None
    for project in getattr(redcap, "saved_project_tokens", []) or []:
        if project.project_id == str(selected_project_id):
            return project
    return None


def active_project_dag_identifiers(project: RedcapProjectToken) -> list[str]:
    identifiers: list[Any] = [
        project.data_access_group_unique_name,
        project.data_access_group_id,
        project.data_access_group,
    ]
    for option in project.available_data_access_groups or []:
        if not isinstance(option, dict) or not option.get("active"):
            continue
        identifiers.extend(
            [
                option.get("data_access_group_unique_name"),
                option.get("unique_group_name"),
                option.get("dag"),
                option.get("redcap_data_access_group"),
                option.get("data_access_group_id"),
                option.get("dag_group_id"),
                option.get("data_access_group"),
                option.get("group_name"),
            ]
        )
    seen: set[str] = set()
    normalized: list[str] = []
    for value in identifiers:
        if value in {None, ""}:
            continue
        text = str(value)
        if text in seen:
            continue
        seen.add(text)
        normalized.append(text)
    return normalized


def candidate_project_config_paths(runtime: Any, project_id: str) -> list[Path]:
    candidates: list[Path] = []
    preferred = getattr(runtime.settings, "preferred_project_config_path", None)
    if preferred:
        candidates.append(Path(preferred).expanduser().resolve())
    app_home = Path(runtime.app_home).expanduser().resolve()
    candidates.append(app_home / "projects" / str(project_id) / f"project_config_{project_id}.json")
    deduped: list[Path] = []
    seen: set[Path] = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        deduped.append(candidate)
    return deduped


def project_config_needs_server_metadata(config_path: Path) -> bool:
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except Exception:
        return False
    event_labels = payload.get("event_labels")
    form_event_map = payload.get("form_event_map")
    if not isinstance(form_event_map, dict):
        return False
    has_event_mapped_forms = any(bool(events) for events in form_event_map.values())
    repeating_forms = payload.get("repeating_forms")
    repeating_form_event_map = payload.get("repeating_form_event_map")
    return bool(
        (has_event_mapped_forms and not event_labels)
        or (repeating_forms and not repeating_form_event_map)
    )


def data_entry_label_fields(app_config: dict[str, Any]) -> list[str]:
    data_entry_config = app_config.get("data_entry")
    configured = data_entry_config.get("label_fields") if isinstance(data_entry_config, dict) else None
    if isinstance(configured, list) and configured:
        return [str(item) for item in configured if str(item)]
    return ["hasta_ad", "hasta_soyad", "patient_identifier", "record_id"]


def data_entry_section_context(section: Any | None) -> tuple[str, str, str, str] | None:
    if section is None:
        return None
    return (
        str(getattr(section, "form_name", "") or ""),
        str(getattr(section, "event_id", "") or ""),
        str(getattr(section, "repeat_instrument", "") or ""),
        str(getattr(section, "instance", "") or ""),
    )


def build_redcap_import_rows_from_pending(
    pending: list[dict[str, Any]],
    *,
    model: Any,
    bundle: WorkspaceBundle | None,
    app_config: dict[str, Any],
    record_id_field: str | None = None,
) -> tuple[list[dict[str, Any]], list[int]]:
    record_id_field = record_id_field or data_entry_record_id_field(app_config)
    fields_by_name = {field.field_name: field for field in getattr(model, "fields", [])}
    grouped_rows: dict[tuple[str, str, str], dict[str, Any]] = {}
    change_ids: list[int] = []
    for change in pending:
        field_name = str(change.get("field_name") or "")
        if not field_name:
            continue
        field = fields_by_name.get(field_name) or fields_by_name.get(field_name.split("___", 1)[0])
        event_name = redcap_event_name_for_change(change, field, bundle)
        instance = str(change.get("instance") or "")
        repeat_instrument = redcap_repeat_instrument_for_change(change, field, bundle)
        row_key = (event_name, repeat_instrument, instance)
        row = grouped_rows.setdefault(row_key, {record_id_field: str(change.get("record") or model.record)})
        if event_name:
            row["redcap_event_name"] = event_name
        if repeat_instrument:
            row["redcap_repeat_instrument"] = repeat_instrument
        if instance:
            row["redcap_repeat_instance"] = instance
        row[field_name] = str(change.get("new_value") or "")
        if change.get("id") is not None:
            change_ids.append(int(change["id"]))
    reserved = {record_id_field, "redcap_event_name", "redcap_repeat_instrument", "redcap_repeat_instance"}
    rows = [row for row in grouped_rows.values() if any(key not in reserved for key in row)]
    return rows, change_ids


def data_entry_record_id_field(app_config: dict[str, Any]) -> str:
    payload = app_config.get("data_entry") if isinstance(app_config, dict) else None
    configured = payload.get("record_id_field") if isinstance(payload, dict) else None
    return str(configured or "record_id")


def project_record_id_field(bundle: WorkspaceBundle | None, app_config: dict[str, Any]) -> str:
    """The project's record ID field: REDCap always makes it the first field of the dictionary.

    Projects name it differently (``record_id``, ``participant_id`` ...), so it is read
    from the project's data dictionary unless the app configuration names one.
    """
    payload = app_config.get("data_entry") if isinstance(app_config, dict) else None
    configured = payload.get("record_id_field") if isinstance(payload, dict) else None
    if configured:
        return str(configured)
    if bundle is not None:
        legend = getattr(bundle.config, "dictionary_legend", None) or {}
        column = str(legend.get("field_name") or "field_name")
        try:
            with open(bundle.config.dictionary_path, encoding="utf-8-sig", newline="") as handle:
                first = next(csv.DictReader(handle), None)
        except (OSError, csv.Error, TypeError):
            first = None
        if first and str(first.get(column) or "").strip():
            return str(first[column]).strip()
    return "record_id"


def redcap_event_name_for_change(change: dict[str, Any], field: Any, bundle: WorkspaceBundle | None) -> str:
    event_id = str(change.get("event_id") or "")
    if event_id and not event_id.isdigit():
        return event_id
    if bundle is None or field is None:
        return ""
    events = bundle.config.form_event_map.get(field.form_name) or []
    return str(events[0]).strip() if events else ""


def redcap_repeat_instrument_for_change(change: dict[str, Any], field: Any, bundle: WorkspaceBundle | None) -> str:
    configured = str(change.get("repeat_instrument") or "")
    if configured:
        return configured
    if not str(change.get("instance") or ""):
        return ""
    if bundle is None or field is None:
        return ""
    form_name = str(field.form_name)
    event_name = redcap_event_name_for_change(change, field, bundle)
    repeating_form_event_map = bundle.config.repeating_form_event_map or {}
    if form_name in repeating_form_event_map:
        events = {str(item) for item in repeating_form_event_map.get(form_name, [])}
        if not events or event_name in events:
            return form_name
    repeating_forms = set(bundle.config.repeating_forms or [])
    return form_name if form_name in repeating_forms and event_name not in set(bundle.config.repeating_events or []) else ""


def repeat_context_options(model: Any, bundle: WorkspaceBundle, language: str) -> list[dict[str, Any]]:
    options: list[dict[str, Any]] = []
    form_event_map = bundle.config.form_event_map or {}
    form_labels = bundle.config.form_labels or {}
    event_labels = bundle.config.event_labels or {}
    grouped_fields = bundle.grouped_fields or {}
    for event_id in bundle.config.repeating_events or []:
        event_key = str(event_id)
        event_forms = [
            form_name
            for form_name in grouped_fields
            if event_key in {str(item) for item in form_event_map.get(form_name, [])}
            and not form_repeats_in_event(bundle, form_name, event_key)
        ]
        if not event_forms:
            continue
        instance = str(next_event_instance(model, event_key))
        event_label = event_labels.get(event_key) or event_key
        contexts = {
            form_name: (
                event_key,
                "",
                instance,
            )
            for form_name in event_forms
        }
        first_form = event_forms[0]
        first_event_id, first_repeat_instrument, first_instance = contexts[first_form]
        options.append(
            {
                "kind": "event",
                "event_id": event_key,
                "event_label": event_label,
                "next_instance": instance,
                "form_labels": {
                    form_name: form_labels.get(form_name) or form_name
                    for form_name in event_forms
                },
                "label": tr("data_entry_repeat_event_option", language, event=event_label, instance=instance),
                "contexts_by_form": contexts,
                "select_context": (first_form, first_event_id, first_repeat_instrument, first_instance),
            }
        )
    repeating_form_events = repeating_form_events_for_options(bundle)
    for form_name in grouped_fields:
        events = repeating_form_events.get(form_name, [])
        if not events:
            continue
        form_label = form_labels.get(form_name) or form_name
        for event_id in events:
            event_key = str(event_id)
            instance = str(next_form_instance(model, form_name, event_key))
            event_label = event_labels.get(event_key) or event_key or tr("data_entry_event_unspecified", language)
            options.append(
                {
                    "kind": "form",
                    "form_name": form_name,
                    "event_id": event_key,
                    "form_label": form_label,
                    "event_label": event_label,
                    "next_instance": instance,
                    "label": tr(
                        "data_entry_repeat_form_option",
                        language,
                        event=event_label,
                        form=form_label,
                        instance=instance,
                    ),
                    "contexts_by_form": {
                        form_name: (event_key, form_name, instance),
                    },
                    "select_context": (form_name, event_key, form_name, instance),
                }
            )
    return options


def repeating_form_events_for_options(bundle: WorkspaceBundle) -> dict[str, list[str]]:
    configured = bundle.config.repeating_form_event_map or {}
    if configured:
        return {
            str(form_name): [str(event_id) for event_id in events or []]
            for form_name, events in configured.items()
        }
    form_event_map = bundle.config.form_event_map or {}
    # Classic projects have no events; their repeating forms live in the empty event.
    return {
        str(form_name): [str(event_id) for event_id in form_event_map.get(str(form_name), [])] or ([""] if not form_event_map else [])
        for form_name in bundle.config.repeating_forms or []
    }


def form_repeats_in_event(bundle: WorkspaceBundle, form_name: str, event_id: str) -> bool:
    configured = bundle.config.repeating_form_event_map or {}
    form_key = str(form_name)
    event_key = str(event_id)
    if form_key in configured:
        events = {str(item) for item in configured.get(form_key) or []}
        return not events or event_key in events
    return form_key in {str(item) for item in bundle.config.repeating_forms or []}


def unnumbered_repeat_changes(
    pending: list[dict[str, Any]], bundle: WorkspaceBundle
) -> dict[tuple[str, str, str], list[dict[str, Any]]]:
    """Queued edits without a repeat instance to a form that repeats where they were made.

    They were made while this computer's form definitions were out of date (the form was made
    repeating in REDCap later); REDCap refuses them. Grouped by (record, event, repeat
    instrument), the instrument being "" when the whole event repeats.
    """
    form_of: dict[str, str] = {}
    for form_name, fields in (bundle.grouped_fields or {}).items():
        for field in fields or []:
            name = str(getattr(field, "field_name", "") or "")
            if name:
                form_of[name] = str(form_name)
        form_of[f"{form_name}_complete"] = str(form_name)
    repeating_events = {str(item) for item in bundle.config.repeating_events or []}
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for change in pending:
        if str(change.get("instance") or "") or str(change.get("repeat_instrument") or ""):
            continue
        field_name = str(change.get("field_name") or "")
        form_name = form_of.get(field_name) or form_of.get(field_name.split("___", 1)[0])
        if not form_name:
            continue
        event_id = str(change.get("event_id") or "")
        if form_repeats_in_event(bundle, form_name, event_id):
            instrument = form_name
        elif event_id and event_id in repeating_events:
            instrument = ""
        else:
            continue
        groups.setdefault((str(change.get("record") or ""), event_id, instrument), []).append(change)
    return groups


def impossible_dates(pending: list[dict[str, Any]], bundle: WorkspaceBundle) -> list[str]:
    """Labels and values of date fields whose queued value is no real date between 1800 and 2200.

    REDCap checks only the shape of a date, so a year typed as 0232 would be stored as it is.
    """
    specs = {
        str(getattr(field, "field_name", "")): field
        for fields in (bundle.grouped_fields or {}).values()
        for field in fields or []
    }
    latest: dict[tuple[str, str, str, str], str] = {}
    for change in pending:
        field_name = str(change.get("field_name") or "")
        key = (str(change.get("event_id") or ""), str(change.get("repeat_instrument") or ""), str(change.get("instance") or ""), field_name)
        latest[key] = str(change.get("new_value") or "")
    found: list[str] = []
    for (_event, _instrument, _instance, field_name), value in latest.items():
        spec = specs.get(field_name)
        validation = str(getattr(spec, "text_validation", "") or "").strip().lower()
        if spec is None or not validation.startswith("date") or not value.strip():
            continue
        if not real_date(value.strip()[:10]):
            label = str(getattr(spec, "field_label", "") or field_name).strip()
            found.append(f"{label} ({value.strip()})")
    return found


def real_date(text: str) -> bool:
    match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", text)
    if not match:
        return False
    year, month, day = (int(part) for part in match.groups())
    if not 1800 <= year <= 2200:
        return False
    try:
        date(year, month, day)
    except ValueError:
        return False
    return True


def next_free_instance(
    rows: list[dict[str, Any]], pending: list[dict[str, Any]], *, event_id: str, repeat_instrument: str
) -> int:
    """The instance after every one this computer knows of, in synced values and in queued edits."""
    used = [
        numeric_instance(item.get("instance"))
        for item in [*rows, *pending]
        if str(item.get("event_id") or "") == str(event_id)
        and str(item.get("repeat_instrument") or "") == str(repeat_instrument)
        and str(item.get("instance") or "")
    ]
    return max(used or [0]) + 1


def field_repeat_instrument_map_for_bundle(bundle: WorkspaceBundle | None) -> dict[str, str]:
    if bundle is None:
        return {}
    repeating_forms = set(str(item) for item in (bundle.config.repeating_forms or []))
    repeating_forms.update(str(form_name) for form_name in (bundle.config.repeating_form_event_map or {}))
    mapping: dict[str, str] = {}
    for form_name, fields in (bundle.grouped_fields or {}).items():
        form_key = str(form_name)
        if form_key not in repeating_forms:
            continue
        for field in fields or []:
            field_name = str(getattr(field, "field_name", "") or "").strip()
            if field_name:
                mapping[field_name] = form_key
    return mapping


def next_event_instance(model: Any, event_id: str) -> int:
    instances = [
        numeric_instance(getattr(section, "instance", ""))
        for section in getattr(model, "sections", []) or []
        if str(getattr(section, "event_id", "")) == str(event_id)
        and not str(getattr(section, "repeat_instrument", "") or "")
    ]
    return max(instances or [0]) + 1


def next_form_instance(model: Any, form_name: str, event_id: str) -> int:
    instances = [
        numeric_instance(getattr(section, "instance", ""))
        for section in getattr(model, "sections", []) or []
        if str(getattr(section, "form_name", "")) == str(form_name)
        and str(getattr(section, "event_id", "")) == str(event_id)
        and str(getattr(section, "repeat_instrument", "")) == str(form_name)
    ]
    return max(instances or [0]) + 1


def numeric_instance(value: Any) -> int:
    try:
        return int(str(value or "0"))
    except ValueError:
        return 0


def contexts_for_repeat_option(option: dict[str, Any], bundle: WorkspaceBundle) -> dict[str, tuple[str, str, str]]:
    contexts = option.get("contexts_by_form")
    if isinstance(contexts, dict):
        return {
            str(form_name): tuple(context)  # type: ignore[arg-type]
            for form_name, context in contexts.items()
        }
    return {}


def reusable_repeat_section_index(
    model: Any,
    additional_contexts_by_form: dict[str, list[tuple[str, str, str]]],
    option: dict[str, Any],
    *,
    section_has_values: Callable[[Any], bool],
) -> int | None:
    kind = str(option.get("kind") or "")
    event_id = str(option.get("event_id") or "")
    form_name = str(option.get("form_name") or "")
    candidates: list[tuple[int, int]] = []
    for index, section in enumerate(getattr(model, "sections", []) or []):
        section_form = str(getattr(section, "form_name", "") or "")
        section_event = str(getattr(section, "event_id", "") or "")
        section_repeat = str(getattr(section, "repeat_instrument", "") or "")
        section_instance = str(getattr(section, "instance", "") or "")
        if section_event != event_id:
            continue
        if kind == "form" and (section_form != form_name or section_repeat != form_name):
            continue
        if kind == "event" and section_repeat:
            continue
        if kind not in {"event", "form"}:
            continue
        context = (section_event, section_repeat, section_instance)
        if context not in additional_contexts_by_form.get(section_form, []):
            continue
        if section_has_values(section):
            continue
        candidates.append((numeric_instance(section_instance), index))
    if not candidates:
        return None
    latest_instance = max(instance for instance, _index in candidates)
    return min(index for instance, index in candidates if instance == latest_instance)


def field_is_ai_fillable(field: Any) -> bool:
    return not bool(getattr(field, "read_only", False)) and getattr(field, "editor", "") not in {
        DESCRIPTION_EDITOR,
        READONLY_EDITOR,
    }


def build_data_entry_ai_config(
    *,
    runtime: Any,
    bundle: WorkspaceBundle,
    form_name: str,
    field_names: list[str],
    form_override: dict[str, Any] | None,
    field_overrides: dict[str, dict[str, Any]] | None,
) -> Any:
    scoped_config = deepcopy(bundle.config)
    scoped_config.dictionary_path = str(bundle.config.dictionary_path)
    selected_field_names = list(
        dict.fromkeys(
            str(field_name).strip()
            for field_name in field_names
            if str(field_name).strip()
        )
    )
    selected_field_name_set = set(selected_field_names)

    # ``parse_form_fields`` treats target_forms as an instruction to include
    # every field in the form.  AI fill is field-selective, so use the fieldset
    # path exclusively and retain only selected appended metadata rows.  The
    # latter is necessary because ``parse_fieldset`` otherwise unions every
    # append_fields entry into target_fields.
    scoped_config.target_forms = []
    scoped_config.target_fields = selected_field_names
    source_field_name_key = scoped_config.dictionary_legend.get("field_name", "field_name")
    scoped_config.append_fields = [
        deepcopy(field_payload)
        for field_payload in (scoped_config.append_fields or [])
        if isinstance(field_payload, dict)
        and str(
            field_payload.get(source_field_name_key)
            or field_payload.get("field_name")
            or ""
        ).strip()
        in selected_field_name_set
    ]
    scoped_config.llm = effective_data_entry_llm_settings(runtime, bundle)
    apply_ai_fill_overrides(
        scoped_config,
        form_name=form_name,
        form_override=form_override,
        field_overrides=field_overrides,
    )
    return use_central_rules(scoped_config, runtime)


def effective_data_entry_llm_settings(runtime: Any, bundle: WorkspaceBundle) -> dict[str, Any]:
    """Provider settings of the AI service in use (see ``services.ai``); refused when AI is off.

    The project file's own AI settings are not used: they may still name a server an older
    release wrote there.
    """
    resolved = resolve_ai(runtime)
    if resolved.settings is None:
        raise ServiceError(NOT_CONFIGURED_TEXT, code="ai_not_configured")
    return dict(resolved.settings)


def optional_data_entry_llm_settings(runtime: Any, bundle: WorkspaceBundle) -> dict[str, Any] | None:
    """As ``effective_data_entry_llm_settings``, but None when AI is off, for steps that can go without."""
    try:
        return effective_data_entry_llm_settings(runtime, bundle)
    except ServiceError:
        return None


def apply_ai_fill_overrides(
    config: Any,
    *,
    form_name: str,
    form_override: dict[str, Any] | None,
    field_overrides: dict[str, dict[str, Any]] | None,
) -> None:
    config.form_overrides = dict(getattr(config, "form_overrides", {}) or {})
    config.field_overrides = dict(getattr(config, "field_overrides", {}) or {})
    if form_override:
        config.form_overrides[form_name] = merged_override_payload(
            config.form_overrides.get(form_name, {}),
            form_override,
        )
    for field_name, payload in (field_overrides or {}).items():
        if not payload:
            continue
        config.field_overrides[field_name] = merged_override_payload(
            config.field_overrides.get(field_name, {}),
            payload,
        )


def merged_override_payload(existing: dict[str, Any] | None, override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(existing or {})
    for key, value in (override or {}).items():
        if value is None or value == "":
            merged.pop(key, None)
            continue
        merged[key] = value
    return merged


def dag_option_matches_project(option: dict[str, Any], project: RedcapProjectToken | None) -> bool:
    if project is None:
        return False
    if option.get("no_assignment"):
        return not project.data_access_group_unique_name and not project.data_access_group_id
    unique_name = option.get("data_access_group_unique_name")
    dag_id = option.get("data_access_group_id")
    return bool(
        (unique_name and unique_name == project.data_access_group_unique_name)
        or (dag_id and dag_id == project.data_access_group_id)
    )


def mask_tc_identity(value: str) -> str:
    cleaned = "".join(ch for ch in str(value) if ch.isdigit())
    if len(cleaned) < 4:
        return "***"
    return f"{cleaned[:2]}*******{cleaned[-2:]}"

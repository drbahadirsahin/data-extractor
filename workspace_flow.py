from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import json
import logging
from pathlib import Path
import sys
from typing import Any, Callable

import pandas as pd

from dictionary_parser import (
    FieldSpec,
    apply_overrides,
    apply_repeating_forms,
    get_extractable_fields,
    group_fields_by_form,
    load_data_dictionary,
    parse_field,
)
from helpers import load_json
from project_config import ProjectConfig, load_project_config, save_project_config
from redcap_client import RedcapClient


@dataclass
class WorkspaceBundle:
    config_path: Path
    config: ProjectConfig
    grouped_fields: dict[str, list[FieldSpec]]

    @property
    def form_names(self) -> list[str]:
        return list(self.grouped_fields.keys())

    def form_display_name(self, form_name: str) -> str:
        verbose = str(self.config.form_labels.get(form_name, "")).strip()
        if verbose and verbose != form_name:
            return f"{verbose} | {form_name}"
        return form_name

    @property
    def all_field_names(self) -> list[str]:
        field_names: list[str] = []
        seen: set[str] = set()
        for fields in self.grouped_fields.values():
            for field in fields:
                if field.field_name in seen:
                    continue
                seen.add(field.field_name)
                field_names.append(field.field_name)
        return field_names

    def field_names_for_form(self, form_name: str) -> list[str]:
        return [field.field_name for field in self.grouped_fields.get(form_name, [])]


def load_workspace_bundle(config_path: str | Path, *, data_entry: bool = False) -> WorkspaceBundle:
    resolved = Path(config_path).expanduser().resolve()
    config = load_project_config(str(resolved))
    config.dictionary_path = resolve_relative_to_config(resolved, config.dictionary_path)
    grouped_fields = load_workspace_dictionary(config, extractable_only=not data_entry)
    return WorkspaceBundle(
        config_path=resolved,
        config=config,
        grouped_fields=grouped_fields,
    )


def reload_workspace_bundle(bundle: WorkspaceBundle) -> WorkspaceBundle:
    return load_workspace_bundle(bundle.config_path)


def ensure_project_config(
    *,
    app_home: str | Path,
    project_id: str,
    project_name: str,
    api_url: str,
    api_token: str,
    default_llm_settings: dict[str, Any] | None = None,
    project_defaults: dict[str, Any] | None = None,
    search_roots: list[str | Path] | None = None,
) -> Path:
    for root in search_roots or default_search_roots(app_home):
        match = find_project_config_by_project_id(project_id, Path(root))
        if match is not None:
            ensure_server_metadata_in_config(match, api_url=api_url, api_token=api_token)
            ensure_project_defaults_in_config(
                match,
                project_id=project_id,
                default_llm_settings=default_llm_settings,
                project_defaults=project_defaults,
            )
            return match

    managed_dir = Path(app_home).expanduser().resolve() / "projects" / project_id
    managed_dir.mkdir(parents=True, exist_ok=True)
    dictionary_path = managed_dir / "dictionary.csv"
    config_path = managed_dir / f"project_config_{project_id}.json"

    metadata_csv = RedcapClient(api_url=api_url, api_token=api_token).export_metadata_csv()
    dictionary_path.write_text(metadata_csv, encoding="utf-8")
    client = RedcapClient(api_url=api_url, api_token=api_token)
    try:
        form_labels = client.export_instruments()
    except Exception:
        form_labels = {}
    try:
        event_labels = client.export_event_labels()
    except Exception:
        event_labels = {}
    try:
        repeating_forms = client.export_repeating_forms()
    except Exception:
        repeating_forms = []
    try:
        repeating_form_event_map = client.export_repeating_form_event_map()
    except Exception:
        repeating_form_event_map = {}
    try:
        repeating_events = client.export_repeating_events()
    except Exception:
        repeating_events = []
    try:
        form_event_map = client.export_form_event_mapping()
    except Exception:
        form_event_map = {}

    blank_config = load_blank_project_config()
    blank_config["project_name"] = project_name
    blank_config["project_id"] = project_id
    blank_config["dictionary_path"] = dictionary_path.name
    if default_llm_settings:
        blank_config["llm"] = dict(default_llm_settings)
    blank_config["form_labels"] = dict(form_labels)
    blank_config["event_labels"] = dict(event_labels)
    blank_config["repeating_forms"] = list(repeating_forms)
    blank_config["repeating_form_event_map"] = dict(repeating_form_event_map)
    blank_config["repeating_events"] = list(repeating_events)
    blank_config["form_event_map"] = dict(form_event_map)
    blank_config["dictionary_legend"] = default_redcap_api_dictionary_legend()
    blank_config["append_fields"] = []
    blank_config["field_overrides"] = {}
    blank_config["form_overrides"] = {}
    blank_config["target_forms"] = []
    blank_config["target_fields"] = []
    apply_project_defaults_to_payload(blank_config, project_id=project_id, project_defaults=project_defaults)
    config_path.write_text(
        json.dumps(blank_config, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return config_path


def refresh_project_metadata(
    config_path: str | Path,
    *,
    api_url: str,
    api_token: str,
    module_repeating_setup: Callable[[], dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    """Download the project's form definitions again, after they changed in REDCap.

    Replaces the data dictionary and the form, event and repeat lists. What the user set in
    the project file (extra fields, overrides, AI settings, scan scope) stays. The new
    dictionary is read once before it replaces the old one, so a failed download or an
    unreadable answer leaves everything as it was.

    The repeat lists come from the REDCap module when it gives them
    (``module_repeating_setup``): REDCap's own export answers only users with design rights.
    """
    config_path = Path(config_path).expanduser().resolve()
    payload = load_json(config_path)
    if not isinstance(payload, dict):
        raise ValueError("The project file is not a JSON object.")
    dictionary_name = str(payload.get("dictionary_path") or "").strip() or "dictionary.csv"
    dictionary_path = Path(resolve_relative_to_config(config_path, dictionary_name))

    client = RedcapClient(api_url=api_url, api_token=api_token)
    metadata_csv = client.export_metadata_csv()
    legend = default_redcap_api_dictionary_legend()
    staged = dictionary_path.with_name(dictionary_path.name + ".new")
    staged.write_text(metadata_csv, encoding="utf-8")
    try:
        config = load_project_config(str(config_path))
        config.dictionary_path = str(staged)
        config.dictionary_legend = dict(legend)
        grouped = load_workspace_dictionary(config, extractable_only=False)
    except Exception:
        staged.unlink(missing_ok=True)
        raise

    exports = {
        "form_labels": client.export_instruments,
        "event_labels": client.export_event_labels,
        "form_event_map": client.export_form_event_mapping,
    }
    for key, export in exports.items():
        try:
            value = export()
        except Exception as exc:  # noqa: BLE001 - a classic project has no events; keep what is there
            logging.info("Project metadata: %s not refreshed (%s)", key, type(exc).__name__)
            continue
        payload[key] = dict(value) if isinstance(value, dict) else list(value)
    # Which forms repeat decides how entered data is sent; a refused answer keeps the old
    # lists and is reported, so the user is not left with forms that silently do not repeat.
    repeat_error = None
    repeating = None
    if module_repeating_setup is not None:
        try:
            repeating = module_repeating_setup()
        except Exception as exc:  # noqa: BLE001 - REDCap's own export is tried next
            logging.info("Project metadata: module gave no repeating forms (%s)", type(exc).__name__)
    if repeating is None:
        try:
            repeating = client.export_repeating_setup()
        except Exception as exc:  # noqa: BLE001
            repeat_error = str(exc).strip() or type(exc).__name__
            logging.warning("Project metadata: repeating forms not refreshed (%s)", type(exc).__name__)
    if repeating is not None:
        payload.update({key: dict(value) if isinstance(value, dict) else list(value) for key, value in repeating.items()})
    payload["dictionary_legend"] = dict(legend)

    staged.replace(dictionary_path)
    written = config_path.with_name(config_path.name + ".new")
    written.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    written.replace(config_path)
    return {
        "forms": len(grouped),
        "fields": sum(len(fields) for fields in grouped.values()),
        "repeatError": repeat_error,
    }


def ensure_project_defaults_in_config(
    config_path: Path,
    *,
    project_id: str,
    default_llm_settings: dict[str, Any] | None = None,
    project_defaults: dict[str, Any] | None = None,
) -> None:
    try:
        payload = load_project_config_payload(config_path)
    except Exception:
        return
    if not payload:
        return
    changed = False
    if sync_managed_llm_settings(payload, default_llm_settings):
        changed = True
    if apply_project_defaults_to_payload(payload, project_id=project_id, project_defaults=project_defaults):
        changed = True
    if changed:
        config_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def sync_managed_llm_settings(payload: dict[str, Any], default_llm_settings: dict[str, Any] | None) -> bool:
    if not default_llm_settings:
        return False
    provider = str(default_llm_settings.get("provider") or "").strip().lower()
    if provider not in {"llm_gateway", "managed_gateway"}:
        if payload.get("llm"):
            return False
        payload["llm"] = dict(default_llm_settings)
        return True
    desired = dict(default_llm_settings)
    if payload.get("llm") == desired:
        return False
    payload["llm"] = desired
    return True


def apply_project_defaults_to_payload(
    payload: dict[str, Any],
    *,
    project_id: str,
    project_defaults: dict[str, Any] | None,
) -> bool:
    defaults = defaults_for_project(project_defaults, project_id)
    if not defaults:
        return False
    changed = False
    for key in ("field_overrides", "form_overrides"):
        default_values = defaults.get(key)
        if not isinstance(default_values, dict) or not default_values:
            continue
        existing_values = payload.get(key)
        if not isinstance(existing_values, dict):
            existing_values = {}
        merged = merge_nested_defaults(default_values, existing_values)
        if payload.get(key) != merged:
            payload[key] = merged
            changed = True
    for key in ("prompting",):
        default_values = defaults.get(key)
        if not isinstance(default_values, dict) or not default_values:
            continue
        existing_values = payload.get(key)
        if not isinstance(existing_values, dict):
            existing_values = {}
        merged = merge_nested_defaults(default_values, existing_values)
        if payload.get(key) != merged:
            payload[key] = merged
            changed = True
    for key in ("batch_size",):
        if key in defaults and key not in payload:
            payload[key] = defaults[key]
            changed = True
    return changed


def defaults_for_project(project_defaults: dict[str, Any] | None, project_id: str) -> dict[str, Any]:
    if not isinstance(project_defaults, dict):
        return {}
    merged: dict[str, Any] = {}
    global_defaults = project_defaults.get("global")
    if isinstance(global_defaults, dict):
        merged = merge_nested_defaults(global_defaults, merged)
    projects = project_defaults.get("projects")
    if isinstance(projects, dict):
        for key in (str(project_id), int(project_id) if str(project_id).isdigit() else str(project_id)):
            project_specific = projects.get(key)
            if isinstance(project_specific, dict):
                merged = merge_nested_defaults(project_specific, merged)
                break
    return merged


def merge_nested_defaults(defaults: dict[str, Any], existing: dict[str, Any]) -> dict[str, Any]:
    merged = dict(defaults)
    for key, value in existing.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = merge_nested_defaults(merged[key], value)
        else:
            merged[key] = value
    return merged


def save_workspace_bundle(bundle: WorkspaceBundle) -> None:
    config = deepcopy(bundle.config)
    config.dictionary_path = make_path_relative_to_config(bundle.config_path, config.dictionary_path)
    save_project_config(bundle.config_path, config)


def load_workspace_dictionary(config: ProjectConfig, *, extractable_only: bool = True) -> dict[str, list[FieldSpec]]:
    df = pd.read_csv(config.dictionary_path)
    missing_columns = [col for col in config.dictionary_legend.values() if col not in df.columns]
    if missing_columns:
        raise ValueError(f"Missing columns in data dictionary: {missing_columns}")

    rename_map = {source_name: target_name for target_name, source_name in config.dictionary_legend.items()}
    df = df.rename(columns=rename_map)
    records = df.to_dict(orient="records")
    field_specs = [parse_field(config, record) for record in records]
    field_specs = apply_repeating_forms(config, field_specs)
    field_specs = apply_overrides(config, field_specs)
    if extractable_only:
        field_specs = get_extractable_fields(field_specs)
    field_specs = filter_hidden_fields(field_specs)
    return group_fields_by_form(field_specs)


def resolve_relative_to_config(config_path: Path, target_path: str) -> str:
    target = Path(target_path)
    if target.is_absolute():
        return str(target)
    return str((config_path.parent / target).resolve())


def make_path_relative_to_config(config_path: Path, target_path: str) -> str:
    target = Path(target_path)
    if not target.is_absolute():
        return str(target)
    try:
        return str(target.relative_to(config_path.parent))
    except ValueError:
        return str(target)


def load_blank_project_config() -> dict[str, Any]:
    return load_json("project_config_blank.json")


def default_redcap_api_dictionary_legend() -> dict[str, str]:
    return {
        "field_name": "field_name",
        "form_name": "form_name",
        "section_header": "section_header",
        "field_type": "field_type",
        "field_label": "field_label",
        "choices": "select_choices_or_calculations",
        "field_note": "field_note",
        "text_validation": "text_validation_type_or_show_slider_number",
        "text_validation_min": "text_validation_min",
        "text_validation_max": "text_validation_max",
        "identifier": "identifier",
        "branching_logic": "branching_logic",
        "required": "required_field",
        "custom_alignment": "custom_alignment",
        "question_number": "question_number",
        "matrix_group_name": "matrix_group_name",
        "matrix_ranking": "matrix_ranking",
        "field_annotation": "field_annotation",
    }


def default_search_roots(app_home: str | Path) -> list[Path]:
    roots = [Path(app_home).expanduser().resolve() / "projects"]
    cwd = Path.cwd().resolve()
    if should_search_current_working_directory(cwd):
        roots.append(cwd)
    deduped: list[Path] = []
    seen: set[Path] = set()
    for root in roots:
        if root in seen or not root.exists():
            continue
        seen.add(root)
        deduped.append(root)
    return deduped


def should_search_current_working_directory(cwd: Path) -> bool:
    if is_packaged_app():
        return False
    try:
        home = Path.home().resolve()
    except Exception:
        home = None
    if home is not None and cwd == home:
        return False
    if cwd == cwd.parent:
        return False
    return any((cwd / marker).exists() for marker in ("app_config.json", "project_config_blank.json", ".git"))


def is_packaged_app() -> bool:
    return bool(getattr(sys, "frozen", False))


def find_project_config_by_project_id(project_id: str, root: Path) -> Path | None:
    if not root.exists():
        return None
    candidates = sorted(root.rglob("*.json"))
    for candidate in candidates:
        if candidate.name in {"app_config.json", "project_config_blank.json"}:
            continue
        payload = load_project_config_payload(candidate)
        if payload.get("project_id") != project_id:
            continue
        dictionary_path = payload.get("dictionary_path")
        if not isinstance(dictionary_path, str) or not dictionary_path.strip():
            continue
        if not is_workspace_config_compatible(candidate.resolve()):
            continue
        return candidate.resolve()
    return None


def load_project_config_payload(path: Path) -> dict[str, Any]:
    try:
        payload = load_json(path)
    except Exception:
        return {}
    if not isinstance(payload, dict):
        return {}
    return payload


def is_workspace_config_compatible(config_path: Path) -> bool:
    try:
        config = load_project_config(str(config_path))
    except Exception:
        return False
    try:
        config.dictionary_path = resolve_relative_to_config(config_path, config.dictionary_path)
        load_workspace_dictionary(config)
    except Exception:
        return False
    return True


def ensure_server_metadata_in_config(config_path: Path, *, api_url: str, api_token: str) -> None:
    try:
        config = load_project_config(str(config_path))
    except Exception:
        return
    needs_form_labels = not (
        config.form_labels and any(
        str(label).strip() and str(label).strip() != str(form_name).strip()
        for form_name, label in config.form_labels.items()
        )
    )
    needs_event_labels = not bool(config.event_labels)
    needs_repeating_forms = not bool(config.repeating_forms)
    needs_repeating_form_event_map = not bool(config.repeating_form_event_map)
    needs_repeating_events = not bool(config.repeating_events)
    needs_form_event_map = not bool(config.form_event_map)
    if (
        not needs_form_labels
        and not needs_event_labels
        and not needs_repeating_forms
        and not needs_repeating_form_event_map
        and not needs_repeating_events
        and not needs_form_event_map
    ):
        return

    client = RedcapClient(api_url=api_url, api_token=api_token)
    changed = False

    if needs_form_labels:
        try:
            form_labels = client.export_instruments()
        except Exception:
            form_labels = {}
        if form_labels:
            config.form_labels = dict(form_labels)
            changed = True

    if needs_event_labels:
        try:
            event_labels = client.export_event_labels()
        except Exception:
            event_labels = {}
        if event_labels:
            config.event_labels = dict(event_labels)
            changed = True

    if needs_repeating_forms:
        try:
            repeating_forms = client.export_repeating_forms()
        except Exception:
            repeating_forms = []
        if repeating_forms:
            config.repeating_forms = list(repeating_forms)
            changed = True

    if needs_repeating_form_event_map:
        try:
            repeating_form_event_map = client.export_repeating_form_event_map()
        except Exception:
            repeating_form_event_map = {}
        if repeating_form_event_map:
            config.repeating_form_event_map = dict(repeating_form_event_map)
            changed = True

    if needs_repeating_events:
        try:
            repeating_events = client.export_repeating_events()
        except Exception:
            repeating_events = []
        if repeating_events:
            config.repeating_events = list(repeating_events)
            changed = True

    if needs_form_event_map:
        try:
            form_event_map = client.export_form_event_mapping()
        except Exception:
            form_event_map = {}
        if form_event_map:
            config.form_event_map = dict(form_event_map)
            changed = True

    if not changed:
        return

    config.dictionary_path = resolve_relative_to_config(config_path, config.dictionary_path)
    save_workspace_bundle(
        WorkspaceBundle(
            config_path=config_path,
            config=config,
            grouped_fields={},
        )
    )


def filter_hidden_fields(fields_: list[FieldSpec]) -> list[FieldSpec]:
    visible_fields: list[FieldSpec] = []
    for field_ in fields_:
        annotations = [str(item).strip().lower() for item in (field_.field_annotation or [])]
        if any("@hidden" in item for item in annotations):
            continue
        visible_fields.append(field_)
    return visible_fields


def get_fields_for_forms(bundle: WorkspaceBundle, selected_forms: set[str] | None = None) -> list[FieldSpec]:
    form_names = selected_forms or set(bundle.form_names)
    fields: list[FieldSpec] = []
    for form_name in bundle.form_names:
        if form_name not in form_names:
            continue
        fields.extend(bundle.grouped_fields.get(form_name, []))
    return fields


def build_scoped_project_config(
    bundle: WorkspaceBundle,
    selected_forms: set[str],
    selected_fields: set[str],
) -> ProjectConfig:
    scoped = deepcopy(bundle.config)
    scoped.dictionary_path = str(bundle.config.dictionary_path)

    if selected_forms:
        scoped.target_forms = sorted(selected_forms)
    else:
        scoped.target_forms = []

    if selected_fields:
        scoped.target_fields = sorted(selected_fields)
    else:
        scoped.target_fields = []

    return scoped


def summarize_selection(
    bundle: WorkspaceBundle,
    selected_forms: set[str],
    selected_fields: set[str],
) -> tuple[int, int, int, int]:
    forms_count = len(selected_forms)
    fields_count = len(selected_fields)
    total_forms = len(bundle.form_names)
    total_fields = len(bundle.all_field_names)
    return forms_count, total_forms, fields_count, total_fields

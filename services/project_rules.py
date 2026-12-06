"""Scan instructions and extra fields of the active project (Settings > Fields and instructions).

Both live in the project file on this computer, as in the classic window: instructions
for a form or a field (``form_overrides``/``field_overrides``) steer how the AI picks a
value from documents; extra fields (``append_fields``) are fields the AI should look for
that are not in the REDCap dictionary. They are never sent to REDCap.
"""

from __future__ import annotations

import re
from typing import Any

from services.central_rules import central_view, project_rules
from services.errors import ServiceError
from workspace_flow import WorkspaceBundle, load_workspace_bundle, save_workspace_bundle

CARDINALITIES = {"single", "multiple", "repeat_entity"}
SELECTION_RULES = {"latest", "earliest", "highest", "lowest", "all", "manual_review"}
EXTRA_FIELD_TYPES = {"text", "radio", "dropdown", "checkbox", "yesno"}
CHOICE_TYPES = {"radio", "dropdown", "checkbox", "yesno"}
YESNO_CHOICES = "1, Evet | 0, Hayır"
FIELD_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,99}$")
MAX_PROMPT_LENGTH = 4000
LIMIT = "limit_output_length"


def limit_of(post_processing: Any) -> int | None:
    for item in post_processing or []:
        if isinstance(item, (list, tuple)) and len(item) >= 2 and item[0] == LIMIT:
            try:
                return int(item[1])
            except (TypeError, ValueError):
                return None
    return None


def rule_to_page(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    """An instruction as the page edits it; None when there is none."""
    if not payload:
        return None
    rule: dict[str, Any] = {}
    for key in ("prompt_append", "cardinality", "selection_rule", "max_candidates"):
        if payload.get(key) not in (None, ""):
            rule[key] = payload[key]
    limit = limit_of(payload.get("post_processing"))
    if limit is not None:
        rule[LIMIT] = limit
    return rule or None


def bounded_int(value: Any, low: int, high: int, what: str) -> int | None:
    if value in (None, ""):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = low - 1
    if isinstance(value, bool) or not low <= number <= high:
        raise ServiceError(f"{what} {low} ile {high} arasında bir tam sayı olmalı.", code="rule_invalid")
    return number


def rule_from_page(page: dict[str, Any] | None, existing: dict[str, Any] | None) -> dict[str, Any]:
    """The project file's form of an instruction; other post-processing steps are kept."""
    page = dict(page or {})
    result: dict[str, Any] = {}
    prompt = str(page.get("prompt_append") or "").strip()
    if len(prompt) > MAX_PROMPT_LENGTH:
        raise ServiceError(f"Ek talimat en fazla {MAX_PROMPT_LENGTH} karakter olabilir.", code="rule_invalid")
    if prompt:
        result["prompt_append"] = prompt
    cardinality = str(page.get("cardinality") or "").strip()
    if cardinality:
        if cardinality not in CARDINALITIES:
            raise ServiceError("Bilinmeyen değer sayısı seçimi.", code="rule_invalid")
        result["cardinality"] = cardinality
    selection = str(page.get("selection_rule") or "").strip()
    if selection:
        if selection not in SELECTION_RULES:
            raise ServiceError("Bilinmeyen seçim kuralı.", code="rule_invalid")
        result["selection_rule"] = selection
    max_candidates = bounded_int(page.get("max_candidates"), 1, 50, "En fazla aday sayısı")
    if max_candidates is not None:
        result["max_candidates"] = max_candidates
    limit = bounded_int(page.get(LIMIT), 1, 5000, "Yanıt uzunluğu sınırı")
    post_processing = [
        item
        for item in (existing or {}).get("post_processing") or []
        if not (isinstance(item, (list, tuple)) and item and item[0] == LIMIT)
    ]
    if limit is not None:
        post_processing.append([LIMIT, limit])
    if post_processing:
        result["post_processing"] = post_processing
    return result


def parse_choices(raw: Any) -> list[dict[str, str]]:
    choices = []
    for part in str(raw or "").split("|"):
        part = part.strip()
        if not part:
            continue
        code, _, label = part.partition(",")
        choices.append({"code": code.strip(), "label": (label or code).strip()})
    return choices


class ProjectRulesService:
    def __init__(self, runtime: Any, *, data: Any) -> None:
        self.runtime = runtime
        self.data = data

    def _bundle(self) -> WorkspaceBundle:
        """The project file with the fields the AI can fill (a fresh copy, edited and saved)."""
        config_path = self.data.bundle().config_path
        try:
            return load_workspace_bundle(config_path)
        except Exception as exc:  # noqa: BLE001
            raise ServiceError(f"Proje formları okunamadı: {exc}", code="metadata_failed") from exc

    def _save(self, bundle: WorkspaceBundle) -> dict[str, Any]:
        save_workspace_bundle(bundle)
        self.data.invalidate()
        return self.state()

    @staticmethod
    def _legend(bundle: WorkspaceBundle) -> dict[str, str]:
        legend = bundle.config.dictionary_legend
        return {
            key: legend.get(key, default)
            for key, default in (
                ("field_name", "Variable / Field Name"),
                ("form_name", "Form Name"),
                ("field_type", "Field Type"),
                ("field_label", "Field Label"),
                ("field_note", "Field Note"),
                ("choices", "Choices, Calculations, OR Slider Labels"),
            )
        }

    def _extras(self, bundle: WorkspaceBundle) -> list[dict[str, Any]]:
        legend = self._legend(bundle)
        extras = []
        for item in bundle.config.append_fields or []:
            if not isinstance(item, dict):
                continue
            extras.append(
                {
                    "name": str(item.get(legend["field_name"], "")).strip(),
                    "form": str(item.get(legend["form_name"], "")).strip(),
                    "type": str(item.get(legend["field_type"], "")).strip() or "text",
                    "label": str(item.get(legend["field_label"], "")).strip(),
                    "note": str(item.get(legend["field_note"], "")).strip(),
                    "choices": parse_choices(item.get(legend["choices"])),
                }
            )
        return extras

    def state(self) -> dict[str, Any]:
        bundle = self._bundle()
        labels = bundle.config.form_labels or {}
        form_label = {name: str(labels.get(name) or name).strip() or name for name in bundle.form_names}
        fields = []
        field_form: dict[str, str] = {}
        for form_name, specs in bundle.grouped_fields.items():
            for spec in specs:
                if spec.field_name in field_form:
                    continue
                field_form[spec.field_name] = form_name
                fields.append(
                    {
                        "code": spec.field_name,
                        "label": f"{(spec.field_label or spec.field_name).strip()} · {form_label.get(form_name, form_name)}",
                        "hint": spec.field_name,
                    }
                )
        extras = self._extras(bundle)
        for extra in extras:
            field_form.setdefault(extra["name"], extra["form"])
        field_labels = {item["code"]: item["label"] for item in fields}
        return {
            "forms": [
                {"name": name, "label": form_label[name], "rule": rule_to_page(bundle.config.form_overrides.get(name))}
                for name in bundle.form_names
            ],
            "fieldRules": [
                {"name": name, "label": field_labels.get(name, name), "rule": rule_to_page(payload)}
                for name, payload in sorted((bundle.config.field_overrides or {}).items())
                if rule_to_page(payload)
            ],
            "fields": fields,
            "extras": extras,
            "central": central_view(project_rules(self.runtime), form_label, field_labels),
        }

    # ---------- instructions ----------
    def save_form_rule(self, form_name: str, page: dict[str, Any] | None) -> dict[str, Any]:
        bundle = self._bundle()
        if form_name not in bundle.form_names:
            raise ServiceError("Bu form projede yok.", code="unknown_form")
        overrides = bundle.config.form_overrides
        rule = rule_from_page(page, overrides.get(form_name))
        if rule:
            overrides[form_name] = rule
        else:
            overrides.pop(form_name, None)
        return self._save(bundle)

    def save_field_rule(self, field_name: str, page: dict[str, Any] | None) -> dict[str, Any]:
        bundle = self._bundle()
        known = set(bundle.all_field_names) | {extra["name"] for extra in self._extras(bundle)}
        if field_name not in known:
            raise ServiceError("Bu alan projede yok.", code="unknown_field")
        overrides = bundle.config.field_overrides
        rule = rule_from_page(page, overrides.get(field_name))
        if rule:
            overrides[field_name] = rule
        else:
            overrides.pop(field_name, None)
        return self._save(bundle)

    # ---------- extra fields ----------
    def save_extra_field(self, original_name: str | None, page: dict[str, Any]) -> dict[str, Any]:
        """Add an extra field, or replace the one called ``original_name``."""
        bundle = self._bundle()
        legend = self._legend(bundle)
        page = dict(page or {})
        name = str(page.get("name") or "").strip()
        form_name = str(page.get("form") or "").strip()
        label = str(page.get("label") or "").strip()
        field_type = str(page.get("type") or "text").strip()
        if not name or not label or not form_name:
            raise ServiceError("Form, alan adı ve etiket gerekli.", code="extra_field_invalid")
        if not FIELD_NAME_PATTERN.match(name):
            raise ServiceError(
                "Alan adı küçük harfle başlamalı; yalnızca küçük harf, rakam ve alt çizgi içerebilir.",
                code="extra_field_invalid",
            )
        if form_name not in bundle.form_names:
            raise ServiceError("Bu form projede yok.", code="unknown_form")
        if field_type not in EXTRA_FIELD_TYPES:
            raise ServiceError("Bilinmeyen alan tipi.", code="extra_field_invalid")
        original = str(original_name or "").strip() or None
        taken = set(bundle.all_field_names) | {extra["name"] for extra in self._extras(bundle) if extra["name"] != original}
        if name in taken:
            raise ServiceError("Bu alan adı projede zaten var. Başka bir ad seçin.", code="extra_field_exists")
        choices = []
        for choice in page.get("choices") or []:
            code = str((choice or {}).get("code") or "").strip()
            choice_label = str((choice or {}).get("label") or "").strip()
            if not code and not choice_label:
                continue
            if not code or not choice_label or "|" in code + choice_label or "," in code:
                raise ServiceError("Her seçeneğin kodu ve etiketi olmalı; kodda virgül, ikisinde de | olamaz.", code="extra_field_invalid")
            choices.append(f"{code}, {choice_label}")
        if field_type == "yesno" and not choices:
            choices_text = YESNO_CHOICES
        elif field_type in CHOICE_TYPES and not choices:
            raise ServiceError("Seçenekli alanlara en az bir seçenek ekleyin.", code="extra_field_invalid")
        else:
            choices_text = " | ".join(choices) if field_type in CHOICE_TYPES else ""
        payload = {source_name: "" for source_name in bundle.config.dictionary_legend.values()}
        payload.update(
            {
                legend["field_name"]: name,
                legend["form_name"]: form_name,
                legend["field_type"]: field_type,
                legend["field_label"]: label,
                legend["field_note"]: str(page.get("note") or "").strip(),
                legend["choices"]: choices_text,
            }
        )
        items = list(bundle.config.append_fields or [])
        if original is None:
            items.append(payload)
        else:
            positions = [i for i, item in enumerate(items) if str(item.get(legend["field_name"], "")).strip() == original]
            if not positions:
                raise ServiceError("Bu ek alan artık yok.", code="unknown_field")
            items[positions[0]] = payload
            if original != name and original in bundle.config.field_overrides:
                bundle.config.field_overrides[name] = bundle.config.field_overrides.pop(original)
        bundle.config.append_fields = items
        return self._save(bundle)

    def remove_extra_field(self, name: str) -> dict[str, Any]:
        bundle = self._bundle()
        legend = self._legend(bundle)
        items = [item for item in bundle.config.append_fields or [] if str(item.get(legend["field_name"], "")).strip() != name]
        if len(items) == len(bundle.config.append_fields or []):
            raise ServiceError("Bu ek alan artık yok.", code="unknown_field")
        bundle.config.append_fields = items
        bundle.config.field_overrides.pop(name, None)
        return self._save(bundle)

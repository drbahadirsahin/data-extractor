"""Filling the open form from a patient's documents (the record screen's AI drawer).

The documents are read here and sent, with the chosen fields of the open form, to the
AI service in use, as the classic window's "Fill with AI" does. Nothing is written to
the form: each value comes back as a suggestion the user accepts or rejects. Values
are given in the form's own terms (choice codes, REDCap dates and numbers).

Instructions edited in the drawer apply to this scan only; the project file is not
changed (Settings > Fields and instructions changes it).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Callable

from dictionary_parser import FieldSpec, load_data_dictionary
from document_parser import SUPPORTED_EXTENSIONS, load_file
from run_extraction import ExtractionFieldResult, ExtractionResponse, get_response
from services.ai import NOT_CONFIGURED_TEXT, ai_error_text, resolve_ai
from services.central_rules import excluded_fields, project_rules, rule_for_page
from services.data_entry import build_data_entry_ai_config, project_record_id_field
from services.data_entry_service import field_is_editable
from services.document_import import MAX_DOCUMENTS_PER_PATIENT, document_error_text
from services.errors import ServiceError
from services.project_rules import rule_from_page, rule_to_page
from services.review import evidence_text, mask_tcs_in_text, page_value
from submission_service import (
    build_field_specs_by_name,
    is_blank_submission_value,
    is_redcap_date_field,
    is_redcap_numeric_field,
    normalize_redcap_date_value,
    normalize_redcap_numeric_value,
)
from tc_guard import TC_REMOVED
from workspace_extraction import merge_document_responses

MAX_CANDIDATES = 6


def form_value(spec: FieldSpec | None, value: Any, code: Any) -> Any:
    """A found value as the form edits it; dates and numbers in REDCap's format when they can be read."""
    shown = page_value(spec, value, code)
    if isinstance(shown, list) or shown in (None, ""):
        return shown
    if is_redcap_date_field(spec) and not str(spec.text_validation or "").lower().startswith("datetime"):
        return normalize_redcap_date_value(shown) or shown
    if is_redcap_numeric_field(spec):
        number, problem = normalize_redcap_numeric_value(shown, spec)
        return shown if problem or number is None else str(number)
    return shown


def is_empty(value: Any) -> bool:
    return value in (None, "", []) or (isinstance(value, list) and not any(str(item).strip() for item in value))


def same_value(a: Any, b: Any) -> bool:
    return json.dumps(a, ensure_ascii=False, sort_keys=True, default=str) == json.dumps(b, ensure_ascii=False, sort_keys=True, default=str)


class AiFillService:
    def __init__(self, runtime: Any, *, data: Any) -> None:
        self.runtime = runtime
        self.data = data

    def _section(self, record_id: str, key: str) -> Any:
        model = self.data.record_model(str(record_id))
        return self.data.section_for(model, str(key))

    def _fillable(self, section: Any, bundle: Any) -> list[str]:
        """Fields of the open form the AI may suggest: editable ones, never the record ID or a
        field the module keeps from the AI."""
        hidden = excluded_fields(project_rules(self.runtime)) | {project_record_id_field(bundle, self.runtime.app_config or {})}
        return [field.field_name for field in section.fields if field_is_editable(field) and field.field_name not in hidden]

    def state(self, record_id: str, key: str) -> dict[str, Any]:
        """Whether AI can be used, and the instructions saved for this form and its fields."""
        section = self._section(record_id, key)
        bundle = self.data.bundle()
        field_rules = bundle.config.field_overrides or {}
        central = project_rules(self.runtime)
        resolved = resolve_ai(self.runtime)
        return {
            "aiReady": resolved.ready,
            "aiMessage": None if resolved.ready else NOT_CONFIGURED_TEXT,
            "fields": self._fillable(section, bundle),
            "formRule": rule_to_page((bundle.config.form_overrides or {}).get(section.form_name)),
            "fieldRules": {
                field.field_name: rule_to_page(field_rules.get(field.field_name))
                for field in section.fields
                if rule_to_page(field_rules.get(field.field_name))
            },
            "extensions": sorted(SUPPORTED_EXTENSIONS),
            "central": {
                "instructions": list(central.get("instructions") or []),
                "form": rule_for_page((central.get("forms") or {}).get(section.form_name)),
                "fields": {
                    field.field_name: rule_for_page(rule)
                    for field in section.fields
                    if (rule := (central.get("fields") or {}).get(field.field_name)) and rule_for_page(rule)
                },
            },
        }

    def fill(
        self,
        record_id: str,
        key: str,
        paths: list[str],
        fields: list[str],
        form_rule: dict[str, Any] | None = None,
        field_rules: dict[str, Any] | None = None,
        progress: Callable[..., None] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        section = self._section(record_id, key)
        form_name = section.form_name
        bundle = self.data.bundle()
        wanted = {str(name) for name in fields or []}
        chosen = [name for name in self._fillable(section, bundle) if name in wanted]
        if not chosen:
            raise ServiceError("Doldurulacak en az bir alan seçin.", code="ai_fill_no_fields")
        documents: list[str] = []
        for path in paths or []:
            path = str(path or "").strip()
            if path and path not in documents:
                documents.append(path)
        if not documents:
            raise ServiceError("Önce en az bir belge ekleyin.", code="ai_fill_no_documents")
        if len(documents) > MAX_DOCUMENTS_PER_PATIENT:
            raise ServiceError(f"Bir seferde en fazla {MAX_DOCUMENTS_PER_PATIENT} belge taranabilir.", code="ai_fill_too_many")

        config = build_data_entry_ai_config(
            runtime=self.runtime, bundle=bundle, form_name=form_name, field_names=chosen, form_override=None, field_overrides=None
        )
        # Instructions from the drawer replace the saved ones for this scan only.
        if form_rule is not None:
            rule = rule_from_page(form_rule, bundle.config.form_overrides.get(form_name))
            config.form_overrides = {**config.form_overrides, form_name: rule} if rule else {
                name: value for name, value in config.form_overrides.items() if name != form_name
            }
        for name, page in (field_rules or {}).items():
            if name not in chosen:
                continue
            rule = rule_from_page(page, bundle.config.field_overrides.get(name))
            overrides = dict(config.field_overrides)
            if rule:
                overrides[name] = rule
            else:
                overrides.pop(name, None)
            config.field_overrides = overrides

        dictionary = load_data_dictionary(config)
        responses: list[tuple[str, ExtractionResponse]] = []
        skipped: list[str] = []
        stopped: str | None = None
        error: str | None = None
        for index, path in enumerate(documents):
            if cancelled is not None and cancelled():
                stopped = "cancelled"
                break
            if progress is not None:
                progress(index, len(documents), Path(path).name)
            try:
                text = load_file(path)
            except Exception as exc:  # noqa: BLE001 - one unreadable file does not stop the rest
                logging.info("Document could not be read: %s", type(exc).__name__)
                skipped.append(f"{Path(path).name}: {document_error_text(exc)}")
                continue
            try:
                responses.append((path, get_response(config, dictionary, text)))
            except Exception as exc:  # noqa: BLE001 - the AI service failed: keep what is done
                logging.warning("AI fill stopped: %s", type(exc).__name__)
                stopped, error = "error", ai_error_text(exc)
                break
        if progress is not None:
            progress(len(documents), len(documents), "")

        suggestions = []
        if responses:
            specs = build_field_specs_by_name(
                bundle.grouped_fields, append_fields=config.append_fields, dictionary_legend=bundle.config.dictionary_legend
            )
            merged = merge_document_responses(project_name=config.project_name, responses=[response for _, response in responses])
            for item in merged.results:
                if item.field_name in chosen:
                    suggestion = self._suggestion(item, specs.get(item.field_name), responses)
                    if suggestion is not None:
                        suggestions.append(suggestion)
            suggestions.sort(key=lambda s: chosen.index(s["field"]))
        tc_removed = [
            name for name in chosen
            if any(
                result.field_name == name and TC_REMOVED in (result.review_reasons or [])
                for _, response in responses
                for result in response.results
            )
        ]
        return {
            "suggestions": suggestions,
            "tcRemoved": tc_removed,
            "read": len(responses),
            "total": len(documents),
            "skipped": skipped,
            "stopped": stopped,
            "error": error,
        }

    @staticmethod
    def _suggestion(
        item: ExtractionFieldResult, spec: FieldSpec | None, responses: list[tuple[str, ExtractionResponse]]
    ) -> dict[str, Any] | None:
        if is_blank_submission_value(item.final_value) and item.final_value_code in (None, "", []):
            return None
        value = form_value(spec, item.final_value, item.final_value_code)
        if is_empty(value):
            return None
        source = ""
        evidence = ""
        candidates: list[dict[str, Any]] = []

        def add(candidate_value: Any, candidate_evidence: str) -> None:
            if is_empty(candidate_value) or any(same_value(c["value"], candidate_value) for c in candidates):
                return
            candidates.append({"value": candidate_value, "evidence": candidate_evidence})

        # Each document's answer first (they differ when documents disagree), then the model's own candidates.
        for path, response in responses:
            for result in response.results:
                if result.field_name != item.field_name or is_blank_submission_value(result.final_value):
                    continue
                result_value = form_value(spec, result.final_value, result.final_value_code)
                result_evidence = mask_tcs_in_text(evidence_text((result.candidates or [{}])[0].get("evidence")))
                if not source and same_value(result_value, value):
                    source, evidence = Path(path).name, result_evidence
                add(result_value, result_evidence)
        for candidate in item.candidates or []:
            add(
                form_value(spec, candidate.get("value_normalized"), candidate.get("value_code")),
                mask_tcs_in_text(evidence_text(candidate.get("evidence"))),
            )
        if not evidence and candidates:
            evidence = next((c["evidence"] for c in candidates if same_value(c["value"], value)), "")
        reason = str(item.selection_reason or "").strip()
        if not evidence and " " in reason:  # a sentence from the model, not a code such as "multiple_documents_disagree"
            evidence = mask_tcs_in_text(reason)
        confidence = item.confidence
        if confidence is None:
            confidence = max((float(c.get("confidence") or 0) for c in item.candidates or []), default=0.0)
        suggestion: dict[str, Any] = {
            "field": item.field_name,
            "value": value,
            "conf": round(float(confidence or 0), 2),
            "evidence": evidence,
            "source": source,
            "review": bool(item.needs_review) or item.status in {"uncertain", "conflict"},
        }
        if len(candidates) > 1:
            suggestion["candidates"] = candidates[:MAX_CANDIDATES]
        return suggestion

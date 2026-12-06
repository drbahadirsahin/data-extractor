"""Document import for the web interface: patients' documents in, reviewed values out.

Each document is read here (text, PDF, Word, OpenDocument, RTF, or an image through OCR)
and sent with the chosen fields to the AI service in use (``services.ai``); the answers of
one patient's documents are merged as in the classic window (``workspace_extraction``).
The patients then go to :class:`ReviewService`, shared with the Excel import.

T.C. numbers typed for registered patients stay in memory only. For new patients the
AI also looks for the T.C. number in the documents, through a field that exists only
for the scan and is never written to the project file or sent to REDCap.
"""

from __future__ import annotations

import logging
from copy import deepcopy
from pathlib import Path
from typing import Any, Callable

from dictionary_parser import FieldSpec, load_data_dictionary
from document_parser import SUPPORTED_EXTENSIONS, load_file
from identity_crypto import valid_tc_or_none
from project_config import ProjectConfig
from run_extraction import ExtractionResponse, get_response
from services.ai import NOT_CONFIGURED_TEXT, ai_error_text, resolve_ai
from services.central_rules import excluded_fields, project_rules, rule_for_page, use_central_rules
from services.data_entry import optional_data_entry_llm_settings
from services.errors import ServiceError
from services.project_rules import rule_to_page
from services.review import TC_FIELD, ReviewService, mask_tcs_in_text
from services.spreadsheet_import import tc_field_spec
from submission_service import build_append_field_name_set, build_field_specs_by_name
from tc_guard import TC_REMOVED
from workspace_extraction import PatientExtractionResult, merge_document_responses
from workspace_flow import WorkspaceBundle, load_workspace_bundle, save_workspace_bundle

DOCUMENT_FILTER = "Belgeler (" + " ".join(f"*{ext}" for ext in sorted(SUPPORTED_EXTENSIONS)) + ")"
MAX_PATIENTS = 200
MAX_DOCUMENTS_PER_PATIENT = 50


def document_error_text(exc: BaseException) -> str:
    """Why a document could not be read, in words (no file content)."""
    text = str(exc)
    if isinstance(exc, FileNotFoundError):
        return "Dosya bulunamadı."
    if "Tesseract" in text:
        return "Görüntüdeki yazıyı okumak (OCR) için bu bilgisayarda Tesseract kurulu değil."
    if "PDF contains no extractable text" in text:
        return "PDF'te okunabilir yazı bulunamadı."
    if "No extractable text" in text:
        return "Dosyada okunabilir yazı bulunamadı."
    if "Unsupported file type" in text:
        return "Bu dosya türü okunamıyor."
    return "Dosya okunamadı."


def tc_append_field(bundle: WorkspaceBundle) -> dict[str, Any]:
    """The T.C. number as an extra field, for the scan only (as the classic window adds it)."""
    legend = bundle.config.dictionary_legend
    payload = {source_name: "" for source_name in legend.values()}
    payload.update(
        {
            legend.get("field_name", "Variable / Field Name"): TC_FIELD,
            legend.get("form_name", "Form Name"): bundle.form_names[0],
            legend.get("field_type", "Field Type"): "text",
            legend.get("field_label", "Field Label"): "T.C. Kimlik Numarası",
            legend.get("field_note", "Field Note"): "11 haneli Türkiye Cumhuriyeti kimlik numarasını tarayın.",
            legend.get("identifier", "Identifier?"): "y",
            legend.get("text_validation", "Text Validation Type OR Show Slider Number"): "integer",
        }
    )
    return payload


class DocumentImportService:
    def __init__(self, runtime: Any, *, projects: Any, data: Any, review: ReviewService) -> None:
        self.runtime = runtime
        self.projects = projects
        self.data = data
        self.review = review

    def _bundle(self) -> WorkspaceBundle:
        config_path = self.data.bundle().config_path
        try:
            return load_workspace_bundle(config_path)
        except Exception as exc:  # noqa: BLE001
            raise ServiceError(f"Proje formları okunamadı: {exc}", code="metadata_failed") from exc

    @staticmethod
    def _legend_name(bundle: WorkspaceBundle, key: str, default: str) -> str:
        return bundle.config.dictionary_legend.get(key, default)

    def _extras(self, bundle: WorkspaceBundle) -> list[tuple[str, str, str]]:
        """Extra fields as (name, form, label)."""
        name_key = self._legend_name(bundle, "field_name", "Variable / Field Name")
        form_key = self._legend_name(bundle, "form_name", "Form Name")
        label_key = self._legend_name(bundle, "field_label", "Field Label")
        extras = []
        for item in bundle.config.append_fields or []:
            name = str(item.get(name_key, "")).strip()
            if name and name != TC_FIELD:
                extras.append((name, str(item.get(form_key, "")).strip(), str(item.get(label_key, "")).strip() or name))
        return extras

    def _choosable(self, bundle: WorkspaceBundle) -> dict[str, list[str]]:
        """Field names the scan can look for, by form (not those the module keeps from the AI)."""
        hidden = excluded_fields(project_rules(self.runtime, self.projects.current())) | {TC_FIELD}
        by_form = {form: [spec.field_name for spec in specs if spec.field_name not in hidden] for form, specs in bundle.grouped_fields.items()}
        for name, form, _ in self._extras(bundle):
            if form in by_form and name not in by_form[form] and name not in hidden:
                by_form[form].append(name)
        return by_form

    # ---------- the screen ----------
    def state(self) -> dict[str, Any]:
        bundle = self._bundle()
        labels = bundle.config.form_labels or {}
        extras = {name: label for name, _, label in self._extras(bundle)}
        field_rules = bundle.config.field_overrides or {}
        central = project_rules(self.runtime, self.projects.current())
        hidden = excluded_fields(central) | {TC_FIELD}

        def central_rule(kind: str, name: str) -> dict[str, Any] | None:
            return rule_for_page((central.get(kind) or {}).get(name))

        forms = []
        for form_name in bundle.form_names:
            fields = []
            for spec in bundle.grouped_fields.get(form_name, []):
                if spec.field_name in hidden:
                    continue
                fields.append(
                    {
                        "name": spec.field_name,
                        "label": (spec.field_label or spec.field_name).strip(),
                        "rule": rule_to_page(field_rules.get(spec.field_name)),
                        "central": central_rule("fields", spec.field_name),
                        "extra": False,
                    }
                )
            for name, form, label in self._extras(bundle):
                if form == form_name and name not in hidden:
                    fields.append({"name": name, "label": label, "rule": rule_to_page(field_rules.get(name)), "central": central_rule("fields", name), "extra": True})
            forms.append(
                {
                    "name": form_name,
                    "label": str(labels.get(form_name) or form_name).strip() or form_name,
                    "rule": rule_to_page((bundle.config.form_overrides or {}).get(form_name)),
                    "central": central_rule("forms", form_name),
                    "fields": fields,
                }
            )
        resolved = resolve_ai(self.runtime, self.projects.current())
        pending = self.review.payload()
        return {
            "forms": forms,
            "selection": self._selection(bundle),
            "aiReady": resolved.ready,
            "aiMessage": None if resolved.ready else NOT_CONFIGURED_TEXT,
            "pendingReview": {"source": pending["source"], "patients": len(pending["patients"])} if pending else None,
            "extensions": sorted(SUPPORTED_EXTENSIONS),
            "centralInstructions": list(central.get("instructions") or []),
        }

    def _selection(self, bundle: WorkspaceBundle) -> dict[str, Any]:
        """The fields chosen last time in this project (kept in the project file, as the classic window did)."""
        choosable = self._choosable(bundle)
        target_forms = set(bundle.config.target_forms or [])
        target_fields = set(bundle.config.target_fields or [])
        if not target_forms and not target_fields:
            return {"mode": "all", "fields": []}
        if set(choosable) <= target_forms and not target_fields:
            return {"mode": "all", "fields": []}
        chosen = []
        for form, names in choosable.items():
            for name in names:
                if form in target_forms or name in target_fields:
                    chosen.append(name)
        return {"mode": "custom", "fields": chosen}

    def _remember_selection(self, bundle: WorkspaceBundle, everything: bool, fields: list[str]) -> None:
        if everything:
            bundle.config.target_forms = list(bundle.form_names)
            bundle.config.target_fields = []
        else:
            bundle.config.target_forms = []
            bundle.config.target_fields = list(fields)
        try:
            save_workspace_bundle(bundle)
        except OSError as exc:
            logging.warning("Document field selection could not be saved: %s", type(exc).__name__)

    # ---------- checking the request ----------
    @staticmethod
    def _patients(queue: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not queue:
            raise ServiceError("Taranacak hasta yok. Önce hasta ve belgelerini ekleyin.", code="documents_empty")
        if len(queue) > MAX_PATIENTS:
            raise ServiceError(f"Bir taramada en fazla {MAX_PATIENTS} hasta olabilir.", code="documents_too_many")
        patients = []
        for number, item in enumerate(queue, start=1):
            item = dict(item or {})
            mode = "existing" if item.get("mode") == "existing" else "new"
            label = str(item.get("label") or "").strip()[:80]
            id_type = id_value = None
            if mode == "existing":
                if item.get("idType") == "record":
                    id_type, id_value = "record_id", str(item.get("identifier") or "").strip()
                    if not id_value:
                        raise ServiceError(f"{number}. hastanın kayıt numarası boş.", code="documents_identifier")
                else:
                    id_type, id_value = "tc_kimlik_no", valid_tc_or_none(item.get("identifier"))
                    if not id_value:
                        raise ServiceError(f"{number}. hastanın T.C. kimlik numarası geçerli değil.", code="documents_identifier")
            paths = []
            for doc in item.get("docs") or []:
                path = str((doc or {}).get("path") or "").strip()
                if path and path not in paths:
                    paths.append(path)
            if not paths:
                raise ServiceError(f"{number}. hastanın belgesi yok.", code="documents_empty")
            if len(paths) > MAX_DOCUMENTS_PER_PATIENT:
                raise ServiceError(f"Bir hastanın en fazla {MAX_DOCUMENTS_PER_PATIENT} belgesi taranabilir.", code="documents_too_many")
            if not label:
                label = f"Kayıt {id_value}" if id_type == "record_id" else f"Hasta {number}"
            patients.append({"label": label, "mode": mode, "id_type": id_type, "id_value": id_value, "paths": paths})
        return patients

    def _scoped_config(self, bundle: WorkspaceBundle, everything: bool, fields: list[str], *, with_tc: bool, llm: dict[str, Any]) -> ProjectConfig:
        config = deepcopy(bundle.config)
        config.dictionary_path = str(bundle.config.dictionary_path)
        name_key = self._legend_name(bundle, "field_name", "Variable / Field Name")
        extra_names = {name for name, _, _ in self._extras(bundle)}
        chosen = set(fields)
        if everything:
            config.target_forms = list(bundle.form_names)
            config.target_fields = []
            config.append_fields = [deepcopy(item) for item in config.append_fields or [] if str(item.get(name_key, "")).strip() in extra_names]
        else:
            config.target_forms = []
            config.target_fields = sorted(chosen - extra_names)
            config.append_fields = [deepcopy(item) for item in config.append_fields or [] if str(item.get(name_key, "")).strip() in chosen & extra_names]
        if with_tc and TC_FIELD not in bundle.all_field_names:
            config.append_fields.append(tc_append_field(bundle))
        elif with_tc:
            config.target_fields = sorted(set(config.target_fields) | {TC_FIELD})
        config.llm = dict(llm)
        return config

    # ---------- scanning ----------
    def scan(
        self,
        queue: list[dict[str, Any]],
        scope: dict[str, Any],
        progress: Callable[..., None] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        project = self.projects.require_current()
        bundle = self._bundle()
        if not bundle.form_names:
            raise ServiceError("Projede taranabilecek form yok.", code="documents_no_forms")
        patients = self._patients(queue)
        scope = dict(scope or {})
        everything = scope.get("mode") != "custom"
        choosable = {name for names in self._choosable(bundle).values() for name in names}
        fields = [name for name in scope.get("fields") or [] if name in choosable]
        if not everything and not fields:
            raise ServiceError("Aranacak en az bir alan seçin.", code="documents_no_fields")
        resolved = resolve_ai(self.runtime, project)
        if resolved.settings is None:
            raise ServiceError(NOT_CONFIGURED_TEXT, code="ai_not_configured")
        self._remember_selection(bundle, everything, fields)

        with_tc = any(patient["mode"] == "new" for patient in patients)
        config = self._scoped_config(bundle, everything, fields, with_tc=with_tc, llm=resolved.settings)
        use_central_rules(config, self.runtime, project)
        dictionary = load_data_dictionary(config)
        specs = build_field_specs_by_name(bundle.grouped_fields, append_fields=config.append_fields, dictionary_legend=bundle.config.dictionary_legend)
        excluded = build_append_field_name_set(bundle.config.append_fields, bundle.config.dictionary_legend) | {TC_FIELD}
        if TC_FIELD not in specs:
            specs[TC_FIELD] = tc_field_spec(bundle.form_names[0])

        def report(patient: int, document: int) -> None:
            if progress is not None:
                progress(patient, document, len(patients))

        done: list[PatientExtractionResult] = []
        skipped: list[dict[str, str]] = []
        stopped: str | None = None
        error: str | None = None
        processed = 0
        for index, patient in enumerate(patients):
            if cancelled is not None and cancelled():
                stopped = "cancelled"
                break
            responses: list[tuple[str, ExtractionResponse]] = []
            unread: list[str] = []
            try:
                for doc_index, path in enumerate(patient["paths"]):
                    if cancelled is not None and cancelled():
                        stopped = "cancelled"
                        break
                    report(index, doc_index)
                    try:
                        text = load_file(path)
                    except Exception as exc:  # noqa: BLE001 - one unreadable file does not stop the rest
                        logging.info("Document could not be read: %s", type(exc).__name__)
                        unread.append(f"{Path(path).name}: {document_error_text(exc)}")
                        continue
                    responses.append((path, get_response(config, dictionary, text)))
            except Exception as exc:  # noqa: BLE001 - the AI service failed: stop, keep what is done
                logging.warning("Document scan stopped: %s", type(exc).__name__)
                stopped, error = "error", ai_error_text(exc)
                break
            if stopped:
                break
            processed = index + 1
            label = mask_tcs_in_text(patient["label"])
            for note in unread:
                skipped.append({"label": label, "error": note})
            if not responses:
                continue
            done.append(
                PatientExtractionResult(
                    queue_label=patient["label"],
                    patient_mode=patient["mode"],
                    identifier_type=patient["id_type"],
                    identifier_value=patient["id_value"],
                    documents=[path for path, _ in responses],
                    document_results=responses,
                    merged_response=merge_document_responses(project_name=config.project_name, responses=[r for _, r in responses]),
                )
            )
        report(len(patients), 0)

        review = None
        if done:
            labels = bundle.config.form_labels or {}
            review = self.review.load(
                done,
                source="documents",
                project_id=project.project_id,
                field_specs_by_name=specs,
                excluded_field_names=excluded,
                form_labels={name: str(labels.get(name) or name).strip() or name for name in bundle.form_names},
                repeating_forms=set(bundle.config.repeating_forms or []),
                repeating_events=set(bundle.config.repeating_events or []),
                form_event_map=dict(bundle.config.form_event_map or {}),
                llm_settings=optional_data_entry_llm_settings(self.runtime, bundle),
            )
        tc_removed = sum(
            len({result.field_name for _, response in item.document_results for result in response.results if TC_REMOVED in (result.review_reasons or [])})
            for item in done
        )
        return {
            "review": review,
            "tcRemoved": tc_removed,
            "scanned": len(done),
            "processed": processed,
            "total": len(patients),
            "skipped": skipped,
            "stopped": stopped,
            "error": error,
        }

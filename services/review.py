"""Imported results the user checks before they go to REDCap.

The Excel import (and later the document import) produce one
``PatientExtractionResult`` per patient. They stay here, not in the page: the page
shows them, sends the user's corrections and approvals back, and asks for the
approved patients to be sent. Full T.C. kimlik numbers never go to the page; it sees
the last four digits.

Sending follows the classic review window (``gui/review_dialog.py``): values REDCap
would refuse are repaired first, fields that still cannot be sent are left out with
the user's consent, new patients get their record through the TC Identity Guard
module. Unlike the classic window one patient's failure does not stop the others.
"""

from __future__ import annotations

import logging
import re
import threading
import traceback
import uuid
from pathlib import Path
from typing import Any, Callable

from dictionary_parser import FieldSpec
from identity_registry_client import IdentityRegistryError
from redcap_client import RedcapAPIError, RedcapClient
from run_extraction import ExtractionFieldResult
from services.errors import ServiceError
from services.identity import SubmissionIdentity
from submission_service import (
    SubmissionValidationError,
    UnsubmittableFieldIssue,
    checkbox_codes_for_submission,
    collect_unsubmittable_review_fields,
    export_review_results_to_excel,
    extract_record_id,
    extract_tc_identity_no,
    is_blank_submission_value,
    normalize_tc_identity_no,
    repair_unsubmittable_fields_for_submission,
    resolve_patient_submission_plan,
    single_choice_code_for_submission,
    split_checkbox_submission_value,
    submit_patient_plan,
)
from workspace_extraction import PatientExtractionResult
from workspace_review import serialize_review_value

TC_FIELD = "tc_kimlik_no"
SINGLE_CHOICE_TYPES = {"radio", "dropdown", "yesno", "truefalse"}
YESNO_CHOICES = [{"code": "1", "label": "Evet"}, {"code": "0", "label": "Hayır"}]
TRUEFALSE_CHOICES = [{"code": "1", "label": "Doğru"}, {"code": "0", "label": "Yanlış"}]
TC_PATTERN = re.compile(r"(?<!\d)\d{11}(?!\d)")
EXCEL_EVIDENCE = re.compile(r"^Excel row (\d+), column (.+?)(?:, transform (\w+))?$")

REVIEW_REASON_TEXT = {
    "choice_code_unmapped": "Değer, alanın seçeneklerinden biriyle eşleşmedi.",
    "choice_code_invalid": "Değer, alanın seçeneklerinden biriyle eşleşmedi.",
    "date_validation_failed": "Tarih biçimi tanınmadı.",
    "integer_validation_failed": "Tam sayı değil.",
    "number_validation_failed": "Sayı değil.",
    "min_validation_failed": "Alanın alt sınırından küçük.",
    "max_validation_failed": "Alanın üst sınırından büyük.",
    "invalid_date_format": "Tarih biçimi tanınmadı.",
    "invalid_number_format": "Sayı biçimi tanınmadı.",
    "number_out_of_range": "Alanın sınırları dışında.",
    "tc_removed": "Yapay zekâ bu alana T.C. kimlik numarası yazdı; numara çıkarıldı.",
    "multiple_documents_disagree": "Belgeler farklı değerler veriyor.",
}

TRANSFORM_TEXT = {
    "name_given": "adı alındı",
    "name_family": "soyadı alındı",
    "first_2": "ilk 2 karakter alındı",
    "name_given_first_2": "adın ilk 2 harfi alındı",
    "name_family_first_2": "soyadın ilk 2 harfi alındı",
}

SUBMISSION_ERROR_TEXT = {
    "missing_tc_identity": "T.C. kimlik numarası gerekli.",
    "identity_registry_required": "Hastayı bulmak için T.C. eşleştirme modülü gerekli.",
    "identity_registry_create_failed": "T.C. eşleştirme modülü bu hasta için kayıt açamadı.",
    "record_id_not_found_for_tc": "Bu T.C. kimlik numarasına bağlı bir kayıt bulunamadı.",
    "missing_record_id": "Kayıt numarası gerekli.",
    "unsupported_patient_identifier": "Hastanın nasıl bulunacağı anlaşılamadı.",
    "redcap_auto_id_not_returned": "REDCap yeni kaydın numarasını döndürmedi.",
    "no_submittable_fields": "Gönderilecek geçerli değer kalmadı.",
}

PLAN_WARNING_TEXT = {
    "skipped_choice_code_unmapped": "seçeneklerle eşleşmediği için gönderilmedi",
    "skipped_invalid_date_format": "tarih biçimi tanınmadığı için gönderilmedi",
    "skipped_invalid_number_format": "sayı biçimi tanınmadığı için gönderilmedi",
    "skipped_number_out_of_range": "alanın sınırları dışında olduğu için gönderilmedi",
}


def mask_tc(value: Any) -> str:
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    return "•••••••" + digits[-4:] if len(digits) >= 4 else ""


def mask_tcs_in_text(text: Any) -> str:
    """Hide anything that looks like a T.C. kimlik no inside free text (labels, samples)."""
    return TC_PATTERN.sub(lambda match: mask_tc(match.group(0)), str(text or ""))


def patient_tc(result: PatientExtractionResult) -> str | None:
    return extract_tc_identity_no(result) or (
        normalize_tc_identity_no(result.identifier_value) if result.identifier_type == "tc_kimlik_no" else None
    )


def patient_record(result: PatientExtractionResult) -> str | None:
    return extract_record_id(result) or (
        (result.identifier_value or "").strip() or None if result.identifier_type == "record_id" else None
    )


def needs_manual_tc(result: PatientExtractionResult) -> bool:
    """Whether sending this patient needs a T.C. number from the user (same rule as the classic window)."""
    if result.patient_mode not in {"new", "auto"}:
        return False
    if result.patient_mode == "auto" and (result.identifier_type == "record_id" or extract_record_id(result)):
        return False
    return patient_tc(result) is None


def review_kind(spec: FieldSpec | None) -> str:
    if spec is None:
        return "text"
    field_type = str(spec.field_type or "text").lower()
    validation = str(spec.text_validation or "").lower()
    if field_type in {"radio", "dropdown", "checkbox", "yesno"}:
        return field_type
    if field_type == "truefalse":
        return "radio"
    if field_type == "notes":
        return "textarea"
    if validation.startswith("date_"):
        return "date"
    if validation in {"integer", "number"} or validation.startswith("number_"):
        return "number"
    return "text"


def field_definition(spec: FieldSpec | None, name: str, form_labels: dict[str, str]) -> dict[str, Any]:
    form = str(spec.form_name or "") if spec else ""
    definition: dict[str, Any] = {
        "label": str(spec.field_label or name).strip() if spec else name,
        "form": form,
        "formLabel": str(form_labels.get(form) or form),
        "type": review_kind(spec),
    }
    if spec is not None:
        field_type = str(spec.field_type or "").lower()
        if field_type == "yesno":
            definition["choices"] = YESNO_CHOICES
        elif field_type == "truefalse":
            definition["choices"] = TRUEFALSE_CHOICES
        elif spec.choices_options:
            definition["choices"] = [{"code": str(c.code).strip(), "label": str(c.label).strip()} for c in spec.choices_options]
    return definition


def page_value(spec: FieldSpec | None, value: Any, code: Any) -> Any:
    """The value as the page edits it: choice codes for choice fields, text otherwise."""
    if is_blank_submission_value(value) and (code is None or code == "" or code == []):
        return [] if spec is not None and spec.field_type == "checkbox" else ""
    probe = ExtractionFieldResult.model_construct(
        field_name=spec.field_name if spec else "",
        final_value=value,
        final_value_code=code,
        needs_review=False,
        review_reasons=[],
    )
    field_type = str(spec.field_type or "").lower() if spec else "text"
    if field_type in SINGLE_CHOICE_TYPES:
        if field_type == "truefalse":
            text = serialize_review_value(code if code not in {None, ""} else value).strip()
            return text
        chosen = single_choice_code_for_submission(probe, spec)
        return chosen if chosen is not None else serialize_review_value(value)
    if field_type == "checkbox":
        codes = checkbox_codes_for_submission(probe, spec)
        if codes:
            return codes
        return [serialize_review_value(item) for item in split_checkbox_submission_value(value)]
    return serialize_review_value(value)


def evidence_text(evidence: Any) -> str:
    """Excel's evidence is written for the log ("Excel row 1, column X"); say it in Turkish."""
    text = str(evidence or "").strip()
    match = EXCEL_EVIDENCE.match(text)
    if not match:
        return text
    row, column, transform = match.groups()
    out = f"Excel'de “{column}” sütunu"
    if int(row) > 1:
        out += f", hastanın {row}. satırı"
    if transform and transform in TRANSFORM_TEXT:
        out += f" · {TRANSFORM_TEXT[transform]}"
    return out


def reason_text(code: str) -> str:
    return REVIEW_REASON_TEXT.get(str(code), str(code))


def submission_error_text(error: str) -> str:
    error = str(error or "")
    if error in SUBMISSION_ERROR_TEXT:
        return SUBMISSION_ERROR_TEXT[error]
    if error.startswith("duplicate_tc_identity:"):
        record = error.split(":", 1)[1].strip() or "-"
        return f"Bu T.C. kimlik numarasıyla zaten bir kayıt var (kayıt {record}). Hastayı “REDCap'te kayıtlı” olarak gönderin."
    if error.startswith("Identity registry request failed with HTTP 403") and "API" in error:
        return "T.C. eşleştirme modülü kayıt açma iznini reddetti. Bu projedeki API içe aktarma yetkinizi kontrol edin."
    return error


def repair_warning_text(warning: str) -> str:
    warning = str(warning or "")
    if warning == "llm_submission_value_repair_skipped_missing_api_key":
        return "Yapay zekâ için API anahtarı bulunamadığından bazı değerler düzeltilemedi."
    if warning.startswith("llm_submission_value_repair_failed:"):
        return "Yapay zekâ bazı değerleri düzeltemedi: " + warning.split(":", 1)[1]
    return warning


class ReviewService:
    """The imported patients waiting for review, for the active project."""

    def __init__(
        self,
        runtime: Any,
        *,
        projects: Any,
        identity: Any,
        redcap_client_factory: Callable[..., Any] = RedcapClient,
    ) -> None:
        self.runtime = runtime
        self.projects = projects
        self.identity = identity
        self.redcap_client_factory = redcap_client_factory
        self._lock = threading.RLock()
        # Preparing and sending talk to REDCap and the AI model for a long time. They
        # do not hold the lock meanwhile (the record screens share the call thread);
        # instead nothing may change the list while ``_busy`` is set.
        self._busy = False
        self._clear_when_done = False
        self._clear()

    def _clear(self) -> None:
        self._batch = ""
        self._source = ""
        self._project_id: str | None = None
        self._results: list[PatientExtractionResult] = []
        self._ids: list[str] = []
        self._edited: dict[str, set[str]] = {}
        self._specs: dict[str, FieldSpec] = {}
        self._excluded: set[str] = set()
        self._form_labels: dict[str, str] = {}
        self._submission_context: dict[str, Any] = {}
        self._llm_settings: dict[str, Any] | None = None

    # ---------- state ----------
    def load(
        self,
        results: list[PatientExtractionResult],
        *,
        source: str,
        project_id: str,
        field_specs_by_name: dict[str, FieldSpec],
        excluded_field_names: set[str],
        form_labels: dict[str, str],
        repeating_forms: set[str] | None = None,
        repeating_events: set[str] | None = None,
        form_event_map: dict[str, list[str]] | None = None,
        llm_settings: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            self._require_idle()
            self._clear()
            self._batch = uuid.uuid4().hex[:8]
            self._source = source
            self._project_id = str(project_id)
            self._results = list(results)
            self._ids = [f"{self._batch}-{index}" for index in range(len(self._results))]
            self._specs = dict(field_specs_by_name)
            self._excluded = set(excluded_field_names)
            self._form_labels = dict(form_labels)
            self._submission_context = {
                "repeating_forms": set(repeating_forms or []),
                "repeating_events": set(repeating_events or []),
                "form_event_map": dict(form_event_map or {}),
            }
            self._llm_settings = llm_settings
            return self.payload()

    def clear(self) -> None:
        with self._lock:
            self._require_idle()
            self._clear()

    def clear_if_other_project(self, project_id: str | None) -> None:
        """The results belong to one project; switching away drops them (after a running send)."""
        with self._lock:
            if self._project_id is not None and str(project_id or "") != self._project_id:
                if self._busy:
                    self._clear_when_done = True
                else:
                    self._clear()

    def _require_idle(self) -> None:
        if self._busy:
            raise ServiceError("Gönderim sürüyor; bitince tekrar deneyin.", code="review_busy")

    def _begin(self) -> None:
        with self._lock:
            self._require_idle()
            self._busy = True

    def _end(self) -> None:
        with self._lock:
            self._busy = False
            if self._clear_when_done:
                self._clear_when_done = False
                self._clear()

    def payload(self) -> dict[str, Any] | None:
        """Everything the review screen shows, or ``None`` when nothing waits for review."""
        with self._lock:
            if not self._results:
                return None
            names: list[str] = []
            for result in self._results:
                for item in result.merged_response.results:
                    if item.field_name != TC_FIELD and item.field_name not in names:
                        names.append(item.field_name)
            return {
                "source": self._source,
                "project": self._project_id,
                "busy": self._busy,
                "defs": {name: field_definition(self._specs.get(name), name, self._form_labels) for name in names},
                "patients": [self._patient(index) for index in range(len(self._results))],
            }

    def _patient(self, index: int) -> dict[str, Any]:
        result = self._results[index]
        pid = self._ids[index]
        tc = patient_tc(result)
        record = patient_record(result)
        if result.patient_mode == "new":
            mode, id_type, identifier = "new", ("tc" if tc else None), mask_tc(tc) if tc else ""
        elif record:
            mode, id_type, identifier = ("existing" if result.patient_mode == "existing" else "auto"), "record", record
        elif tc:
            mode, id_type, identifier = ("existing" if result.patient_mode == "existing" else "auto"), "tc", mask_tc(tc)
        else:
            mode, id_type, identifier = result.patient_mode or "auto", None, ""
        edited = self._edited.get(pid, set())
        return {
            "id": pid,
            "label": mask_tcs_in_text(result.queue_label),
            "mode": mode,
            "idType": id_type,
            "identifier": identifier,
            "needsTc": needs_manual_tc(result),
            "approved": bool(result.approved),
            "docs": len(result.documents) if self._source == "documents" else None,
            "fields": [
                self._field(item, edited) for item in result.merged_response.results if item.field_name != TC_FIELD
            ],
        }

    def _field(self, item: ExtractionFieldResult, edited: set[str]) -> dict[str, Any]:
        spec = self._specs.get(item.field_name)
        candidates = []
        seen: set[str] = set()
        for candidate in item.candidates or []:
            value = page_value(spec, candidate.get("value_normalized"), candidate.get("value_code"))
            key = repr(value)
            if key in seen:
                continue
            seen.add(key)
            candidates.append(
                {
                    "value": value,
                    "evidence": evidence_text(candidate.get("evidence")),
                    "conf": round(float(candidate.get("confidence") or 0), 2),
                    "date": candidate.get("context_date"),
                }
            )
        evidence = candidates[0]["evidence"] if candidates else ""
        if not evidence and item.selection_reason not in {None, "", "excel_import"}:
            evidence = str(item.selection_reason)
        needs_review = bool(item.needs_review) or item.status in {"uncertain", "conflict"}
        return {
            "field": item.field_name,
            "form": item.form_name or (spec.form_name if spec else ""),
            "value": page_value(spec, item.final_value, item.final_value_code) if item.status != "not_found" else page_value(spec, None, None),
            "status": item.status,
            "conf": round(float(item.confidence or 0), 2),
            "evidence": evidence,
            "candidates": candidates if len(candidates) > 1 else None,
            "needsReview": needs_review,
            "reasons": [reason_text(code) for code in item.review_reasons or []],
            "edited": item.field_name in edited,
        }

    def _index(self, pid: str) -> int:
        try:
            return self._ids.index(str(pid))
        except ValueError:
            raise ServiceError("Bu hasta artık inceleme listesinde değil. Sayfayı yenileyin.", code="review_stale") from None

    # ---------- the user's changes ----------
    def set_value(self, pid: str, field_name: str, value: Any) -> dict[str, Any]:
        with self._lock:
            self._require_idle()
            index = self._index(pid)
            result = self._results[index]
            if result.approved:
                raise ServiceError("Onaylanmış hastanın değerleri değiştirilemez; önce onayı kaldırın.", code="review_locked")
            item = next((entry for entry in result.merged_response.results if entry.field_name == field_name), None)
            if item is None or field_name == TC_FIELD:
                raise ServiceError("Bu alan bu hastanın sonuçlarında yok.", code="review_field_missing")
            self._apply_value(item, self._specs.get(field_name), value)
            self._edited.setdefault(self._ids[index], set()).add(field_name)
            return self._patient(index)

    @staticmethod
    def _apply_value(item: ExtractionFieldResult, spec: FieldSpec | None, value: Any) -> None:
        blank = value is None or (isinstance(value, list) and not [v for v in value if str(v).strip()]) or (
            not isinstance(value, list) and not str(value).strip()
        )
        if blank:
            item.final_value = None
            item.final_value_code = None
            item.status = "not_found"
        else:
            field_type = str(spec.field_type or "text").lower() if spec else "text"
            choices = {str(c.code).strip(): str(c.label).strip() for c in (spec.choices_options if spec else [])}
            if field_type in {"radio", "dropdown"}:
                code = str(value).strip()
                if choices and code not in choices:
                    raise ServiceError("Bu değer alanın seçenekleri arasında yok.", code="review_bad_choice")
                item.final_value = choices.get(code, code)
                item.final_value_code = code
            elif field_type in {"yesno", "truefalse"}:
                code = str(value).strip()
                if code not in {"0", "1"}:
                    raise ServiceError("Bu değer alanın seçenekleri arasında yok.", code="review_bad_choice")
                item.final_value = ("Evet" if code == "1" else "Hayir") if field_type == "yesno" else code
                item.final_value_code = code
            elif field_type == "checkbox":
                codes = [str(v).strip() for v in (value if isinstance(value, list) else str(value).split(",")) if str(v).strip()]
                if choices and any(code not in choices for code in codes):
                    raise ServiceError("Bu değer alanın seçenekleri arasında yok.", code="review_bad_choice")
                item.final_value = [choices.get(code, code) for code in codes]
                item.final_value_code = ",".join(codes)
            else:
                item.final_value = str(value).strip()
                item.final_value_code = None
            item.status = "found"
            item.confidence = 1.0
        item.needs_review = False
        item.review_reasons = []
        item.selection_reason = "manual"

    def set_approved(self, pid: str, approved: bool) -> dict[str, Any]:
        with self._lock:
            self._require_idle()
            index = self._index(pid)
            self._results[index].approved = bool(approved)
            return self._patient(index)

    def set_all_approved(self, approved: bool) -> list[dict[str, Any]]:
        with self._lock:
            self._require_idle()
            for result in self._results:
                result.approved = bool(approved)
            return [self._patient(index) for index in range(len(self._results))]

    # ---------- sending ----------
    def _require_same_project(self) -> Any:
        project = self.projects.require_current()
        if self._project_id is not None and str(project.project_id) != self._project_id:
            raise ServiceError(
                "Bu sonuçlar başka bir REDCap projesi için hazırlandı. O projeye geçin ya da aktarımı baştan başlatın.",
                code="review_other_project",
            )
        return project

    def _approved(self) -> list[int]:
        approved = [index for index, result in enumerate(self._results) if result.approved]
        if not approved:
            raise ServiceError("Önce gönderilecek hastaları onaylayın.", code="review_nothing_approved")
        return approved

    def prepare(self, progress: Callable[..., None] | None = None) -> dict[str, Any]:
        """Repair values REDCap would refuse, then say what still blocks sending.

        Returns the fields that will be left out and the patients that need a T.C.
        number; the page asks the user about both before calling :meth:`submit`.
        """
        with self._lock:
            self._require_same_project()
            indexes = self._approved()
            self._begin()
        try:
            results = [self._results[index] for index in indexes]

            def report(current: int = 0, total: int = 0, *_: Any) -> None:
                if progress is not None:
                    progress(current, total)

            repaired, warnings = repair_unsubmittable_fields_for_submission(
                results, self._specs, llm_settings=self._llm_settings, progress_callback=report
            )
            issues = collect_unsubmittable_review_fields(results, self._specs)
        finally:
            self._end()
        with self._lock:
            return {
                "repaired": repaired,
                "warnings": [repair_warning_text(item) for item in warnings],
                "issues": [self._issue(indexes[issue.result_index], issue) for issue in issues],
                "needTc": [
                    {"id": self._ids[index], "label": mask_tcs_in_text(self._results[index].queue_label)}
                    for index in indexes
                    if needs_manual_tc(self._results[index])
                ],
                "patients": [self._patient(index) for index in indexes],
            }

    def _issue(self, index: int, issue: UnsubmittableFieldIssue) -> dict[str, Any]:
        value = issue.value
        shown = ", ".join(serialize_review_value(v) for v in value) if isinstance(value, list) else serialize_review_value(value)
        return {
            "id": self._ids[index],
            "label": mask_tcs_in_text(issue.queue_label),
            "field": issue.field_name,
            "fieldLabel": issue.field_label or issue.field_name,
            "value": mask_tcs_in_text(shown),
            "reason": reason_text(issue.reason),
        }

    def submit(
        self,
        tcs: dict[str, str] | None = None,
        progress: Callable[..., None] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """Send the approved patients one by one. Sent patients leave the review list."""
        with self._lock:
            project = self._require_same_project()
            indexes = self._approved()
            token = self.projects.token(project)
            self._begin()
        try:
            return self._submit(project, token, indexes, tcs or {}, progress, cancelled)
        finally:
            self._end()

    def _submit(
        self,
        project: Any,
        token: str,
        indexes: list[int],
        tcs: dict[str, str],
        progress: Callable[..., None] | None,
        cancelled: Callable[[], bool] | None,
    ) -> dict[str, Any]:
        redcap = self.redcap_client_factory(project.api_url, token, timeout_seconds=600)
        identity = SubmissionIdentity(self.identity, project)
        results = [self._results[index] for index in indexes]
        skipped: dict[int, list[UnsubmittableFieldIssue]] = {}
        for issue in collect_unsubmittable_review_fields(results, self._specs):
            skipped.setdefault(indexes[issue.result_index], []).append(issue)
        manual = {str(key): str(value) for key, value in tcs.items()}

        done: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []
        warnings: list[str] = []
        sent: set[int] = set()
        total = len(indexes)
        for position, index in enumerate(indexes):
            if cancelled is not None and cancelled():
                break
            if progress is not None:
                progress(position, total)
            result = self._results[index]
            pid = self._ids[index]
            label = mask_tcs_in_text(result.queue_label)
            manual_tc = None
            if needs_manual_tc(result):
                manual_tc = normalize_tc_identity_no(manual.get(pid))
                if not manual_tc:
                    failed.append({"id": pid, "label": label, "error": SUBMISSION_ERROR_TEXT["missing_tc_identity"]})
                    continue
            excluded = set(self._excluded) | {issue.field_name for issue in skipped.get(index, [])}
            try:
                plan = resolve_patient_submission_plan(
                    result=result,
                    field_specs_by_name=self._specs,
                    append_field_names=excluded,
                    repeating_forms=self._submission_context["repeating_forms"],
                    repeating_events=self._submission_context["repeating_events"],
                    form_event_map=self._submission_context["form_event_map"],
                    identity_client=identity,
                    manual_tc_identity_no=manual_tc,
                )
                record = submit_patient_plan(plan=plan, redcap_client=redcap, identity_client=identity)
            except (SubmissionValidationError, IdentityRegistryError, RedcapAPIError) as exc:
                failed.append({"id": pid, "label": label, "error": submission_error_text(str(exc))})
                continue
            except Exception as exc:  # noqa: BLE001
                logging.error(
                    "review submit failed: %s\n%s", type(exc).__name__, "".join(traceback.format_tb(exc.__traceback__))
                )
                failed.append({"id": pid, "label": label, "error": f"Beklenmeyen hata: {type(exc).__name__}"})
                continue
            sent.add(index)
            done.append({"id": pid, "label": label, "record": str(record), "created": plan.action == "create"})
            for issue in skipped.get(index, []):
                warnings.append(f"{label}: {issue.field_label or issue.field_name} gönderilmedi ({reason_text(issue.reason)})")
            for warning in plan.warnings:
                warnings.append(f"{label}: {self._plan_warning(warning)}")
        if progress is not None:
            progress(total, total)

        with self._lock:
            self._results = [result for index, result in enumerate(self._results) if index not in sent]
            kept_ids = [pid for index, pid in enumerate(self._ids) if index not in sent]
            self._edited = {pid: names for pid, names in self._edited.items() if pid in kept_ids}
            self._ids = kept_ids
            return {"done": done, "failed": failed, "warnings": warnings, "review": self.payload()}

    def _plan_warning(self, warning: str) -> str:
        field_name, _, code = str(warning).partition(": ")
        if code in PLAN_WARNING_TEXT:
            spec = self._specs.get(field_name)
            return f"{(spec.field_label if spec else '') or field_name} {PLAN_WARNING_TEXT[code]}"
        return str(warning)

    def export(self, path: str | Path) -> str:
        with self._lock:
            self._require_idle()
            if not self._results:
                raise ServiceError("Kaydedilecek sonuç yok.", code="review_empty")
            return str(export_review_results_to_excel(path, self._results, self._specs))

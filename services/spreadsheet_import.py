"""Excel import for the web interface: read a workbook, map its columns, import.

The matching, value conversion and patient grouping are ``excel_import``'s, the
same as the classic window. The imported patients go to :class:`ReviewService`,
where the user checks and sends them.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from openpyxl import load_workbook

from dictionary_parser import FieldSpec
from excel_import import (
    LABEL_COLUMN_CANDIDATES,
    ExcelColumnMapping,
    ExcelImportOptions,
    build_procedural_column_mappings,
    import_patient_excel,
    read_excel_table,
    resolve_optional_column,
    resolve_patient_id_column,
    sample_column_values,
)
from gui.i18n import tr
from llm_provider import API_KEY_PROVIDER_NAMES, can_resolve_api_key
from llm_settings import default_llm_settings, is_ollama_base_url
from run_extraction import ExtractionFieldResult
from services.ai import resolve_ai
from services.data_entry import effective_data_entry_llm_settings, optional_data_entry_llm_settings
from services.errors import ServiceError
from services.review import TC_FIELD, ReviewService, mask_tcs_in_text
from submission_service import build_append_field_name_set, build_field_specs_by_name
from workspace_flow import WorkspaceBundle, load_workspace_bundle

EXCEL_SUFFIXES = {".xlsx", ".xlsm"}
TRANSFORMS = ["direct", "name_given", "name_family", "first_2", "name_given_first_2", "name_family_first_2"]
SAMPLE_COUNT = 3

READ_ERRORS = {
    "Excel sheet is empty.": "Bu sayfa boş.",
    "Excel sheet does not contain a header row.": "Bu sayfada başlık satırı bulunamadı.",
    "Excel header row is empty.": "Bu sayfanın başlık satırı boş.",
    "Excel sheet does not contain data rows.": "Bu sayfada başlıktan sonra veri satırı yok.",
}

MAPPING_WARNING_TEXT = {
    "llm_mapping_skipped_missing_settings": "Yapay zekâ ayarları olmadığı için eşleşmeyen sütunlara öneri yapılamadı.",
    "llm_mapping_skipped_missing_api_key": "Yapay zekâ için API anahtarı bulunamadığından eşleşmeyen sütunlara öneri yapılamadı.",
    "llm_value_normalization_skipped_missing_settings": "Yapay zekâ ayarları olmadığı için değerler düzeltilemedi.",
    "llm_value_normalization_skipped_missing_api_key": "Yapay zekâ için API anahtarı bulunamadığından değerler düzeltilemedi.",
}


def tc_field_spec(form_name: str) -> FieldSpec:
    """A column holding T.C. numbers can be mapped to this field.

    It only tells the import who the patient is; it is never sent to REDCap (the TC
    Identity Guard module keeps the link). The classic window wrote it into the
    project file; here it exists only during the import.
    """
    return FieldSpec(
        field_name=TC_FIELD,
        form_name=form_name,
        field_type="text",
        field_label="T.C. Kimlik Numarası",
        field_note="11 haneli Türkiye Cumhuriyeti kimlik numarası.",
        text_validation="integer",
        identifier="y",
    )


def excel_llm_settings(runtime: Any, bundle: WorkspaceBundle) -> dict[str, Any]:
    """AI settings for column suggestions and value fixes (``build_excel_llm_settings`` of the classic window)."""
    settings = effective_data_entry_llm_settings(runtime, bundle)
    provider = str(settings.get("provider", "ollama")).strip().lower()
    base_url = str(settings.get("base_url", "") or "")
    if provider in {"openai", "openai_compatible", "openrouter"} and is_ollama_base_url(base_url):
        settings["provider"] = "ollama"
        settings["stream"] = True
        settings["think"] = bool(settings.get("think", False))
        settings.setdefault("options", {"num_ctx": 32768})
        settings.pop("use_json_schema", None)
        return settings
    selected = runtime.settings.inference.selected_provider or runtime.inference_recommendation.mode
    if provider in API_KEY_PROVIDER_NAMES and not can_resolve_api_key(settings) and selected in {"local_ollama", "remote_ollama"}:
        return default_llm_settings(runtime)
    return settings


def import_warning_text(warning: str) -> str:
    warning = str(warning or "")
    if warning in MAPPING_WARNING_TEXT:
        return MAPPING_WARNING_TEXT[warning]
    if warning.startswith("llm_mapping_failed:"):
        return "Yapay zekâ sütun önerisi yapamadı: " + warning.split(":", 1)[1]
    if warning.startswith("llm_value_normalization_failed:"):
        return "Yapay zekâ değerleri düzeltemedi: " + warning.split(":", 1)[1]
    return warning


def add_empty_mapped_fields(results: list[Any], mappings: list[ExcelColumnMapping], specs: dict[str, FieldSpec]) -> None:
    """List mapped fields whose cells were empty as not found, so the user can fill them in review."""
    names = [m.field_name for m in mappings if m.field_name != TC_FIELD]
    for result in results:
        present = {item.field_name for item in result.merged_response.results}
        for name in names:
            if name in present:
                continue
            present.add(name)
            spec = specs.get(name)
            result.merged_response.results.append(
                ExtractionFieldResult(field_name=name, form_name=spec.form_name if spec else None, status="not_found")
            )


class SpreadsheetImportService:
    def __init__(self, runtime: Any, *, projects: Any, data: Any, review: ReviewService) -> None:
        self.runtime = runtime
        self.projects = projects
        self.data = data
        self.review = review

    # ---------- project fields ----------
    def _fields(self) -> tuple[WorkspaceBundle, dict[str, FieldSpec], set[str]]:
        """The project's importable fields, plus which of them never go to REDCap."""
        config_path = self.data.bundle().config_path
        try:
            bundle = load_workspace_bundle(config_path)
        except Exception as exc:  # noqa: BLE001
            raise ServiceError(f"Proje formları okunamadı: {exc}", code="metadata_failed") from exc
        legend = bundle.config.dictionary_legend
        specs = build_field_specs_by_name(bundle.grouped_fields, append_fields=bundle.config.append_fields, dictionary_legend=legend)
        excluded = build_append_field_name_set(bundle.config.append_fields, legend)
        if TC_FIELD not in specs and bundle.form_names:
            specs[TC_FIELD] = tc_field_spec(bundle.form_names[0])
            excluded.add(TC_FIELD)
        return bundle, specs, excluded

    @staticmethod
    def _form_labels(bundle: WorkspaceBundle) -> dict[str, str]:
        labels = bundle.config.form_labels or {}
        return {name: str(labels.get(name) or name).strip() or name for name in bundle.form_names}

    # ---------- reading ----------
    @staticmethod
    def _read(path: str, sheet: str | None) -> tuple[Path, list[str], Any]:
        source = Path(str(path or "")).expanduser()
        if not source.is_file():
            raise ServiceError("Dosya bulunamadı. Başka bir dosya seçin.", code="excel_missing")
        if source.suffix.lower() not in EXCEL_SUFFIXES:
            raise ServiceError(
                "Yalnızca .xlsx ve .xlsm dosyaları okunabilir. CSV ya da eski .xls dosyasını Excel'de “.xlsx” olarak kaydedip tekrar seçin.",
                code="excel_format",
            )
        try:
            workbook = load_workbook(source, read_only=True, data_only=True)
            try:
                sheets = list(workbook.sheetnames)
            finally:
                workbook.close()
            if sheet and sheet not in sheets:
                sheet = None
            table = read_excel_table(source, sheet)
        except ValueError as exc:
            raise ServiceError(READ_ERRORS.get(str(exc), f"Excel dosyası okunamadı: {exc}"), code="excel_read") from exc
        except Exception as exc:  # noqa: BLE001
            raise ServiceError(f"Excel dosyası okunamadı: {exc}", code="excel_read") from exc
        return source, sheets, table

    def open(self, path: str, sheet: str | None = None) -> dict[str, Any]:
        """The workbook's columns with a few sample values and the suggested mapping."""
        source, sheets, table = self._read(path, sheet)
        bundle, specs, _ = self._fields()
        form_labels = self._form_labels(bundle)
        try:
            patient_column = resolve_patient_id_column(table.headers)
        except ValueError:
            patient_column = table.headers[0]
        label_column = resolve_optional_column(table.headers, LABEL_COLUMN_CANDIDATES)
        excluded = {patient_column} | ({label_column} if label_column else set())
        suggestions = build_procedural_column_mappings(table.headers, table.rows, specs, excluded_columns=excluded)
        by_column: dict[str, list[ExcelColumnMapping]] = {}
        for mapping in suggestions:
            by_column.setdefault(mapping.column_name, []).append(mapping)
        mappings: list[dict[str, Any]] = []
        for header in table.headers:
            if header in excluded:
                continue
            found = by_column.get(header) or []
            if found:
                mappings.extend({"col": m.column_name, "field": m.field_name, "tf": m.value_transform or "direct", "auto": True} for m in found)
            else:
                mappings.append({"col": header, "field": "", "tf": "direct"})
        return {
            "path": str(source),
            "name": source.name,
            "sheets": sheets,
            "sheet": table.sheet_name,
            "rows": len(table.rows),
            "columns": [
                {"name": header, "samples": [mask_tcs_in_text(value) for value in sample_column_values(table.rows, header, limit=SAMPLE_COUNT)]}
                for header in table.headers
            ],
            "patientColumn": patient_column,
            "labelColumn": label_column,
            "mappings": mappings,
            "aiReady": resolve_ai(self.runtime).ready,
            "fields": [
                {
                    "code": name,
                    "label": f"{(spec.field_label or name).strip()} · {form_labels.get(spec.form_name, spec.form_name)}",
                    "hint": name,
                }
                for name, spec in specs.items()
            ],
            "transforms": [{"code": code, "label": tr(f"excel_transform_{code}", "tr")} for code in TRANSFORMS],
        }

    # ---------- importing ----------
    def run(
        self,
        path: str,
        sheet: str | None,
        patient_column: str,
        mappings: list[dict[str, Any]],
        *,
        use_llm_mapping: bool = False,
        use_llm_values: bool = False,
        progress: Callable[..., None] | None = None,
    ) -> dict[str, Any]:
        """Import the rows; the patients wait in the review list afterwards."""
        project = self.projects.require_current()
        source, _, table = self._read(path, sheet)
        bundle, specs, excluded = self._fields()
        if patient_column not in table.headers:
            raise ServiceError("Hastayı belirten sütun bu sayfada yok. Sütunu yeniden seçin.", code="excel_patient_column")
        column_mappings: list[ExcelColumnMapping] = []
        used: set[str] = set()
        duplicates: set[str] = set()
        for item in mappings or []:
            column = str(item.get("col") or "")
            field_name = str(item.get("field") or "")
            if not field_name or column == patient_column:
                continue
            if field_name not in specs:
                raise ServiceError(f"“{field_name}” alanı bu projede yok. Eşleştirmeyi kontrol edin.", code="excel_unknown_field")
            if field_name in used:
                duplicates.add(field_name)
                continue
            used.add(field_name)
            column_mappings.append(
                ExcelColumnMapping(
                    column_name=column,
                    field_name=field_name,
                    match_type="manual",
                    value_transform=str(item.get("tf") or "direct"),
                )
            )
        if duplicates:
            labels = ", ".join(sorted((specs[name].field_label or name) for name in duplicates))
            raise ServiceError(f"Aynı REDCap alanı birden fazla sütuna bağlı: {labels}", code="excel_duplicate_field")
        if not column_mappings and not use_llm_mapping:
            raise ServiceError("En az bir sütunu bir REDCap alanıyla eşleştirin.", code="excel_no_mapping")

        llm_settings = excel_llm_settings(self.runtime, bundle) if (use_llm_mapping or use_llm_values) else None
        options = ExcelImportOptions(
            sheet_name=table.sheet_name,
            patient_id_column=patient_column,
            patient_mode="auto",
            use_llm_mapping=bool(use_llm_mapping),
            use_llm_value_normalization=bool(use_llm_values),
            llm_settings=llm_settings,
            column_mappings=column_mappings,
            automatic_mapping=False,
        )

        def report(current: int = 0, total: int = 0, stage: str = "") -> None:
            if progress is not None:
                progress(current, total, stage)

        try:
            result = import_patient_excel(
                path=source,
                project_name=bundle.config.project_name,
                field_specs_by_name=specs,
                options=options,
                progress_callback=report,
            )
        except ValueError as exc:
            raise ServiceError(READ_ERRORS.get(str(exc), f"Excel aktarılamadı: {exc}"), code="excel_import") from exc
        if not result.mapped_columns:
            raise ServiceError("Hiçbir sütun bir REDCap alanıyla eşleşmedi. Eşleştirmeyi kontrol edin.", code="excel_no_mapping")
        add_empty_mapped_fields(result.results, result.mapped_columns, specs)

        self.runtime.settings.ui.last_open_directory = str(source.resolve().parent)
        self.runtime.settings_store.save(self.runtime.settings)
        review = self.review.load(
            result.results,
            source="excel",
            project_id=project.project_id,
            field_specs_by_name=specs,
            excluded_field_names=excluded,
            form_labels=self._form_labels(bundle),
            repeating_forms=set(bundle.config.repeating_forms or []),
            repeating_events=set(bundle.config.repeating_events or []),
            form_event_map=dict(bundle.config.form_event_map or {}),
            llm_settings=optional_data_entry_llm_settings(self.runtime, bundle),
        )
        ai_mapped = [
            {"col": m.column_name, "field": m.field_name, "label": (specs[m.field_name].field_label or m.field_name) if m.field_name in specs else m.field_name}
            for m in result.mapped_columns
            if m.match_type == "llm"
        ]
        return {
            "summary": {
                "patients": len(result.results),
                "mapped": len(result.mapped_columns),
                "ignored": len(result.ignored_columns),
                "normalized": int(result.normalized_value_count or 0),
                "aiMapped": ai_mapped,
            },
            "warnings": [import_warning_text(w) for w in [*result.mapping_warnings, *result.value_normalization_warnings]],
            "review": review,
        }

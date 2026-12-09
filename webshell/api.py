"""What the web page can ask Python to do.

Each ``@expose`` method is one call from ``webui/js/api.js``. Arguments arrive as
JSON values in the order the page sends them; return values go back as JSON.
Methods stay thin: the work is done in ``services``.
"""

from __future__ import annotations

import logging
import traceback
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

from services import app_info
from services.ai import AiService
from services.ai_fill import AiFillService
from services.project_rules import ProjectRulesService
from services.data_entry_service import DataEntryService
from services.document_import import DOCUMENT_FILTER, DocumentImportService
from services.errors import ServiceError
from services.projects import ProjectService
from services.review import ReviewService
from services.spreadsheet_import import SpreadsheetImportService
from webshell.bridge import expose


@contextmanager
def user_error(prefix: str, code: str) -> Iterator[None]:
    """Turn an unexpected failure into a message for the user, keeping a trace in the log.

    Only the error type and stack are logged; the message can contain patient data.
    """
    try:
        yield
    except ServiceError:
        raise
    except Exception as exc:  # noqa: BLE001
        logging.error("%s failed: %s\n%s", code, type(exc).__name__, "".join(traceback.format_tb(exc.__traceback__)))
        raise ServiceError(f"{prefix}: {exc}", code=code) from exc


class WebApi:
    def __init__(self, runtime: Any, *, projects: ProjectService | None = None, data: DataEntryService | None = None) -> None:
        self.runtime = runtime
        self.projects = projects or ProjectService(runtime)
        self.data = data or DataEntryService(runtime, projects=self.projects)
        self.review = ReviewService(
            runtime, projects=self.projects, identity=self.data.identity, redcap_client_factory=self.data.redcap_client_factory
        )
        self.spreadsheets = SpreadsheetImportService(runtime, projects=self.projects, data=self.data, review=self.review)
        self.ai = AiService(runtime, projects=self.projects)
        self.rules = ProjectRulesService(runtime, data=self.data)
        self.documents = DocumentImportService(runtime, projects=self.projects, data=self.data, review=self.review)
        self.ai_fill = AiFillService(runtime, data=self.data)
        self._push: Callable[[str, Any], None] = lambda name, payload=None: None
        self._classic_window: Any = None

    def attach_events(self, push: Callable[[str, Any], None]) -> None:
        self._push = push

    # ---------- session ----------
    @expose()
    def session(self) -> dict[str, Any]:
        info = self.projects.session_info()
        for item in info["projects"]:
            item["pending"] = len(self.data.store.pending_changes(item["id"]))
        pending = self.data.pending_total()
        info["pending"] = pending["changes"]
        info["pendingRecords"] = pending["records"]
        info["lastSync"] = self.data.last_sync()
        info["dagSelection"] = self.data.dag_selection()
        info["desktop"] = True
        return info

    @expose("dismissIntro")
    def dismiss_intro(self) -> bool:
        """The one-time note on the new interface was read; do not show it again."""
        self.projects.dismiss_intro()
        return True

    @expose("refreshContext", kind="job")
    def refresh_context(self, progress: Any = None, cancelled: Any = None) -> bool:
        """Ask the server again who this user is in the project (rights, groups, administrator).

        Best effort: offline the saved answer stays.
        """
        return self.projects.refresh_user_context()

    @expose("setProject")
    def set_project(self, project_id: str) -> dict[str, Any]:
        self.projects.select_project(str(project_id))
        self.data.invalidate()
        self.review.clear_if_other_project(str(project_id))
        return self.session()

    @expose("setDagSelection")
    def set_dag_selection(self, dag_ids: list[str]) -> dict[str, Any]:
        """Which data access groups the record list shows (one or more)."""
        self.data.set_dag_selection([str(item) for item in dag_ids or []])
        return self.session()

    # ---------- settings: projects ----------
    @expose("checkConnection", kind="job")
    def check_connection(self, token: str, api_url: str | None = None, progress: Any = None, cancelled: Any = None) -> dict[str, Any]:
        """Which project and user an API token belongs to; nothing is saved yet."""
        return self.projects.check_connection(str(token or ""), str(api_url) if api_url else None)

    @expose("saveConnection", kind="job")
    def save_connection(self, progress: Any = None, cancelled: Any = None) -> dict[str, Any]:
        """Keep the connection last checked and make it the active project."""
        result = self.projects.save_checked_connection()
        self.data.invalidate()
        result["session"] = self.session()
        return result

    @expose("removeProject")
    def remove_project(self, project_id: str) -> dict[str, Any]:
        self.projects.remove_project(str(project_id))
        self.data.invalidate()
        current = self.projects.current()
        self.review.clear_if_other_project(current.project_id if current else None)
        return self.session()

    @expose("refreshMetadata", kind="job")
    def refresh_metadata(self, progress: Any = None, cancelled: Any = None) -> dict[str, Any]:
        """Download the active project's forms again after they changed in REDCap."""
        counts = self.projects.refresh_metadata()
        self.data.invalidate()
        return counts

    # ---------- settings: the app ----------
    @expose("appInfo")
    def app_info(self) -> dict[str, Any]:
        return app_info.app_info(self.runtime)

    @expose("checkUpdates", kind="job")
    def check_updates(self, progress: Any = None, cancelled: Any = None) -> dict[str, Any]:
        return app_info.check_updates(self.runtime.app_config)

    # ---------- settings: the AI service ----------
    @expose("aiStatus")
    def ai_status(self) -> dict[str, Any]:
        """Which AI service is in use and where it was set; an administrator's own one too."""
        return self.ai.status()

    @expose("testModel", kind="job")
    def test_model(self, draft: dict[str, Any] | None = None, progress: Any = None, cancelled: Any = None) -> dict[str, Any]:
        """Send a tiny request with no patient data; with ``draft``, try an administrator's form first."""
        with user_error("Yapay zekâ sunucusu denenemedi", "ai_test_failed"):
            return self.ai.test(dict(draft) if isinstance(draft, dict) else None)

    @expose("aiSaveOverride")
    def ai_save_override(self, draft: dict[str, Any]) -> dict[str, Any]:
        with user_error("Yapay zekâ ayarı kaydedilemedi", "ai_override_failed"):
            return self.ai.save_override(dict(draft or {}))

    @expose("aiUseOverride")
    def ai_use_override(self, enabled: bool) -> dict[str, Any]:
        with user_error("Yapay zekâ ayarı değiştirilemedi", "ai_override_failed"):
            return self.ai.set_override_enabled(bool(enabled))

    # ---------- settings: scan instructions and extra fields ----------
    @expose("rulesState")
    def rules_state(self) -> dict[str, Any]:
        with user_error("Talimatlar okunamadı", "rules_failed"):
            return self.rules.state()

    @expose("saveFormRule")
    def save_form_rule(self, form_name: str, rule: dict[str, Any] | None) -> dict[str, Any]:
        with user_error("Talimat kaydedilemedi", "rules_failed"):
            return self.rules.save_form_rule(str(form_name or ""), rule)

    @expose("saveFieldRule")
    def save_field_rule(self, field_name: str, rule: dict[str, Any] | None) -> dict[str, Any]:
        with user_error("Talimat kaydedilemedi", "rules_failed"):
            return self.rules.save_field_rule(str(field_name or ""), rule)

    @expose("saveExtraField")
    def save_extra_field(self, original_name: str | None, field: dict[str, Any]) -> dict[str, Any]:
        with user_error("Ek alan kaydedilemedi", "rules_failed"):
            return self.rules.save_extra_field(str(original_name) if original_name else None, dict(field or {}))

    @expose("removeExtraField")
    def remove_extra_field(self, name: str) -> dict[str, Any]:
        with user_error("Ek alan silinemedi", "rules_failed"):
            return self.rules.remove_extra_field(str(name or ""))

    @expose("installUpdate", kind="main")
    def install_update(self) -> bool:
        """Download and install the new version, then restart (the classic update window shows progress)."""
        from PySide6.QtWidgets import QApplication

        from gui.startup_update import run_startup_update_check_async

        return run_startup_update_check_async(QApplication.instance(), self.runtime, manual=True)

    @expose("openDataFolder", kind="main")
    def open_data_folder(self) -> bool:
        return self._open_local(app_info.app_info(self.runtime)["dataDir"])

    @expose("openLogFile", kind="main")
    def open_log_file(self) -> bool:
        return self._open_local(str(app_info.log_file(self.runtime)))

    @staticmethod
    def _open_local(path: str) -> bool:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        if not Path(path).exists():
            raise ServiceError(f"Bulunamadı: {path}", code="not_found")
        return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(path)))

    # ---------- records ----------
    @expose()
    def records(self, search: str = "") -> list[dict[str, Any]]:
        return self.data.list_records(search)

    @expose("recordsProgress")
    def records_progress(self, record_ids: list[str]) -> dict[str, dict[str, int]]:
        return self.data.records_progress(list(record_ids or []))

    @expose()
    def record(self, record_id: str) -> dict[str, Any]:
        return self.data.record_tree(str(record_id))

    @expose()
    def form(self, record_id: str, key: str) -> dict[str, Any]:
        return self.data.form(str(record_id), str(key))

    @expose()
    def evaluate(self, record_id: str, key: str, values: dict[str, Any]) -> dict[str, Any]:
        return self.data.evaluate(str(record_id), str(key), dict(values or {}))

    @expose("saveForm")
    def save_form(self, record_id: str, key: str, values: dict[str, Any]) -> dict[str, Any]:
        result = self.data.save_form(str(record_id), str(key), dict(values or {}))
        self._push("pending", self.data.pending_total()["changes"])
        return result

    @expose("addRepeat")
    def add_repeat(self, record_id: str, kind: str, event_id: str = "", form_name: str = "") -> dict[str, Any]:
        return self.data.add_repeat(str(record_id), str(kind), str(event_id or ""), str(form_name or ""))

    @expose("discardChanges")
    def discard_changes(self, record_id: str) -> dict[str, int]:
        result = self.data.discard_changes(str(record_id))
        self._push("pending", self.data.pending_total()["changes"])
        return result

    @expose("linkIdentity", kind="job")
    def link_identity(self, record_id: str, tc_identity_no: str, replace: bool = False, progress: Any = None, cancelled: Any = None) -> dict[str, Any]:
        """Bind an existing record to its patient's T.C. kimlik no."""
        return self.data.link_identity(str(record_id), str(tc_identity_no or ""), replace=bool(replace))

    @expose("conflict", kind="job")
    def conflict(self, record_id: str, progress: Any = None, cancelled: Any = None) -> dict[str, Any]:
        """A record changed both here and in REDCap: both sides, for the user to choose."""
        with user_error("REDCap'teki güncel değerler alınamadı", "conflict_failed"):
            return self.data.conflict_review(str(record_id))

    @expose("resolveConflict")
    def resolve_conflict(self, record_id: str, keep_server: list[str] | None = None, keep_local: list[str] | None = None) -> dict[str, int]:
        result = self.data.resolve_conflict(str(record_id), [str(k) for k in keep_server or []], [str(k) for k in keep_local or []])
        self._push("pending", self.data.pending_total()["changes"])
        return result

    @expose("resolveMerge")
    def resolve_merge(self, record_id: str, keep_server: list[str] | None = None) -> dict[str, Any]:
        """Finish reviewing a record that took over a provisional record's values."""
        result = self.data.resolve_merge(str(record_id), [str(item) for item in keep_server or []])
        self._push("pending", self.data.pending_total()["changes"])
        return result

    # ---------- bulk identity, for app administrators ----------
    @expose("chooseSpreadsheet", kind="main")
    def choose_spreadsheet(self) -> str | None:
        from PySide6.QtWidgets import QApplication, QFileDialog

        path, _ = QFileDialog.getOpenFileName(
            QApplication.activeWindow(), "Kayıt ve T.C. listesi", "", "Tablolar (*.xlsx *.xlsm *.csv *.txt);;Tüm dosyalar (*)"
        )
        return path or None

    @expose("identitySheet")
    def identity_sheet(self, path: str, sheet: str | None = None) -> dict[str, Any]:
        return self.data.identity_sheet(str(path), str(sheet) if sheet else None)

    @expose("bulkIdentityAccess", kind="job")
    def bulk_identity_access(self, progress: Any = None, cancelled: Any = None) -> dict[str, Any]:
        return self.data.bulk_identity_access()

    @expose("bulkLinkIdentity", kind="job")
    def bulk_link_identity(
        self,
        path: str,
        sheet: str | None,
        record_column: str,
        tc_column: str,
        skip_linked: bool = True,
        progress: Any = None,
        cancelled: Any = None,
    ) -> dict[str, Any]:
        with user_error("Toplu T.C. yüklemesi yapılamadı", "bulk_link_failed"):
            return self.data.bulk_link_identity(
                str(path),
                str(sheet) if sheet else None,
                str(record_column),
                str(tc_column),
                skip_linked=bool(skip_linked),
                progress=progress,
                cancelled=cancelled,
            )

    @expose("saveBulkReport", kind="main")
    def save_bulk_report(self) -> str | None:
        from PySide6.QtWidgets import QApplication, QFileDialog

        content = self.data.bulk_identity_report_csv()
        path, _ = QFileDialog.getSaveFileName(
            QApplication.activeWindow(), "Yükleme raporunu kaydet", "tc_yukleme_raporu.csv", "CSV (*.csv)"
        )
        if not path:
            return None
        Path(path).write_text(content, encoding="utf-8-sig")
        return path

    # ---------- Excel import ----------
    # ---------- document import ----------
    @expose("documentsState")
    def documents_state(self) -> dict[str, Any]:
        """Forms and fields to scan, the choice made last time, and whether AI can be used."""
        with user_error("Belge aktarımı hazırlanamadı", "documents_failed"):
            return self.documents.state()

    @expose("chooseDocuments", kind="main")
    def choose_documents(self) -> list[dict[str, str]]:
        from PySide6.QtWidgets import QApplication, QFileDialog

        start = self.runtime.settings.ui.last_open_directory or ""
        paths, _ = QFileDialog.getOpenFileNames(QApplication.activeWindow(), "Hastanın belgeleri", start, f"{DOCUMENT_FILTER};;Tüm dosyalar (*)")
        if paths:
            self.runtime.settings.ui.last_open_directory = str(Path(paths[0]).parent)
            self.runtime.settings_store.save(self.runtime.settings)
        return [{"path": path, "name": Path(path).name} for path in paths]

    @expose("scanDocuments", kind="job")
    def scan_documents(
        self, queue: list[dict[str, Any]], scope: dict[str, Any], progress: Any = None, cancelled: Any = None
    ) -> dict[str, Any]:
        with user_error("Belgeler taranamadı", "documents_scan_failed"):
            return self.documents.scan(list(queue or []), dict(scope or {}), progress=progress, cancelled=cancelled)

    # ---------- filling the open form from documents ----------
    @expose("aiFillState")
    def ai_fill_state(self, record_id: str, key: str) -> dict[str, Any]:
        """Whether AI can be used, and the instructions saved for the open form."""
        with user_error("Yapay zekâ ile doldurma hazırlanamadı", "ai_fill_failed"):
            return self.ai_fill.state(str(record_id), str(key))

    @expose("aiFill", kind="job")
    def ai_fill_form(
        self,
        record_id: str,
        key: str,
        paths: list[str],
        fields: list[str],
        form_rule: dict[str, Any] | None = None,
        field_rules: dict[str, Any] | None = None,
        progress: Any = None,
        cancelled: Any = None,
    ) -> dict[str, Any]:
        """Suggestions for the open form's chosen fields; nothing is written to the form."""
        with user_error("Belgeler taranamadı", "ai_fill_failed"):
            return self.ai_fill.fill(
                str(record_id),
                str(key),
                list(paths or []),
                list(fields or []),
                form_rule,
                dict(field_rules or {}),
                progress=progress,
                cancelled=cancelled,
            )

    @expose("chooseExcel", kind="main")
    def choose_excel(self) -> str | None:
        from PySide6.QtWidgets import QApplication, QFileDialog

        start = self.runtime.settings.ui.last_open_directory or ""
        path, _ = QFileDialog.getOpenFileName(
            QApplication.activeWindow(), "Hasta verilerinin olduğu Excel dosyası", start, "Excel (*.xlsx *.xlsm);;Tüm dosyalar (*)"
        )
        return path or None

    @expose("excelOpen", kind="job")
    def excel_open(self, path: str, sheet: str | None = None, progress: Any = None, cancelled: Any = None) -> dict[str, Any]:
        """Columns, sample values and suggested mapping of a workbook sheet."""
        with user_error("Excel dosyası açılamadı", "excel_open_failed"):
            return self.spreadsheets.open(str(path or ""), str(sheet) if sheet else None)

    @expose("excelImport", kind="job")
    def excel_import(
        self,
        path: str,
        sheet: str | None,
        patient_column: str,
        mappings: list[dict[str, Any]],
        use_llm_mapping: bool = False,
        use_llm_values: bool = False,
        progress: Any = None,
        cancelled: Any = None,
    ) -> dict[str, Any]:
        with user_error("Excel aktarılamadı", "excel_import_failed"):
            return self.spreadsheets.run(
                str(path or ""),
                str(sheet) if sheet else None,
                str(patient_column or ""),
                list(mappings or []),
                use_llm_mapping=bool(use_llm_mapping),
                use_llm_values=bool(use_llm_values),
                progress=progress,
            )

    # ---------- review of imported patients ----------
    @expose("reviewState")
    def review_state(self) -> dict[str, Any] | None:
        return self.review.payload()

    @expose("reviewSetValue")
    def review_set_value(self, patient_id: str, field_name: str, value: Any) -> dict[str, Any]:
        return self.review.set_value(str(patient_id), str(field_name), value)

    @expose("reviewApprove")
    def review_approve(self, patient_id: str, approved: bool) -> dict[str, Any]:
        return self.review.set_approved(str(patient_id), bool(approved))

    @expose("reviewApproveAll")
    def review_approve_all(self, approved: bool) -> list[dict[str, Any]]:
        return self.review.set_all_approved(bool(approved))

    @expose("reviewClear")
    def review_clear(self) -> bool:
        self.review.clear()
        return True

    @expose("reviewPrepare", kind="job")
    def review_prepare(self, progress: Any = None, cancelled: Any = None) -> dict[str, Any]:
        """Fix what can be fixed before sending; report what cannot and who needs a T.C. number."""
        with user_error("Gönderim hazırlanamadı", "review_prepare_failed"):
            return self.review.prepare(progress)

    @expose("reviewSubmit", kind="job")
    def review_submit(self, tcs: dict[str, str] | None = None, progress: Any = None, cancelled: Any = None) -> dict[str, Any]:
        with user_error("REDCap'e gönderilemedi", "review_submit_failed"):
            return self.review.submit(dict(tcs or {}), progress=progress, cancelled=cancelled)

    @expose("reviewExport", kind="main")
    def review_export(self) -> str | None:
        from PySide6.QtWidgets import QApplication, QFileDialog

        start = str(Path(self.runtime.settings.ui.last_open_directory or "") / "aktarim_sonuclari.xlsx")
        path, _ = QFileDialog.getSaveFileName(QApplication.activeWindow(), "Sonuçları Excel olarak kaydet", start, "Excel (*.xlsx)")
        if not path:
            return None
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        return self.review.export(path)

    # ---------- server ----------
    @expose(kind="job")
    def send(self, record_ids: list[str] | None = None, progress: Any = None, cancelled: Any = None) -> dict[str, Any]:
        with user_error("Değişiklikler gönderilemedi", "send_failed"):
            result = self.data.send(list(record_ids) if record_ids else None)
        self._push("pending", self.data.pending_total()["changes"])
        return result

    @expose(kind="job")
    def sync(self, progress: Any = None, cancelled: Any = None) -> dict[str, Any]:
        with user_error("Sunucuyla eşitlenemedi", "sync_failed"):
            result = self.data.sync(progress)
        self._push("pending", self.data.pending_total()["changes"])
        return result

    @expose("createRecord", kind="job")
    def create_record(self, tc_identity_no: str, dag_id: str | None = None, progress: Any = None, cancelled: Any = None) -> dict[str, Any]:
        result = self.data.create_record(str(tc_identity_no or ""), str(dag_id) if dag_id else None)
        self._push("pending", self.data.pending_total()["changes"])
        return result

    # ---------- transition ----------
    @expose("openClassic", kind="main")
    def open_classic(self) -> bool:
        """Open the classic window (Settings > Application, while users move to the new interface)."""
        from PySide6.QtWidgets import QApplication

        from gui.clinical_main_window import ClinicalMainWindow
        from gui.clinical_styles import CLINICAL_STYLE

        if self._classic_window is None:
            app = QApplication.instance()
            if app is not None and not app.styleSheet():
                app.setStyleSheet(CLINICAL_STYLE)
            self._classic_window = ClinicalMainWindow(self.runtime)
        target = getattr(self._classic_window, "_window", self._classic_window)
        target.show()
        target.raise_()
        target.activateWindow()
        return True

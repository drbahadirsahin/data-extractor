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

from services.data_entry_service import DataEntryService
from services.errors import ServiceError
from services.projects import ProjectService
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
        self._push: Callable[[str, Any], None] = lambda name, payload=None: None
        self._classic_window: Any = None

    def attach_events(self, push: Callable[[str, Any], None]) -> None:
        self._push = push

    # ---------- session ----------
    @expose()
    def session(self) -> dict[str, Any]:
        info = self.projects.session_info()
        pending = self.data.pending_total()
        info["pending"] = pending["changes"]
        info["pendingRecords"] = pending["records"]
        info["lastSync"] = self.data.last_sync()
        info["dagSelection"] = self.data.dag_selection()
        info["desktop"] = True
        return info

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
        return self.session()

    @expose("setDagSelection")
    def set_dag_selection(self, dag_ids: list[str]) -> dict[str, Any]:
        """Which data access groups the record list shows (one or more)."""
        self.data.set_dag_selection([str(item) for item in dag_ids or []])
        return self.session()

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
        """Open the classic window for screens the new interface does not have yet."""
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

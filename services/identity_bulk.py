"""Bind existing records to their patients from a spreadsheet, for app administrators.

The administrator picks an Excel or CSV file with a record column and a T.C. column. The
file is read here, in memory, and nothing in it is copied, kept or logged:

1. every row is checked (valid number, filled record) and the file against itself (one
   record with two numbers, one number on two records);
2. numbers become identity keys on this computer's cores, the slow part;
3. the keys go sealed, 200 at a time, to the module's ``bulk-link-identity`` action, which
   never replaces a binding already in place.

The report names spreadsheet rows and records only, never numbers.
"""

from __future__ import annotations

import csv
import io
import logging
import os
import re
import unicodedata
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from identity_crypto import device_index_value, identity_key, seal, valid_tc_or_none
from identity_registry_client import IdentityRegistryError
from services.errors import ServiceError
from services.identity import ERROR_MESSAGES, DeviceCredentials, PatientIdentity, identity_error_message, service_error

BATCH_SIZE = 200  # the module's MAX_BATCH
EXCEL_SUFFIXES = {".xlsx", ".xlsm"}
CSV_SUFFIXES = {".csv", ".txt", ".tsv"}
SUFFIXES = EXCEL_SUFFIXES | CSV_SUFFIXES

RECORD_HEADERS = ("record_id", "record", "kayit", "kayit_no", "kayit_numarasi", "redcap_record_id", "redcap_kayit")
TC_HEADERS = ("tc", "tckn", "tc_no", "tc_kimlik", "tc_kimlik_no", "tc_kimlik_numarasi", "kimlik_no", "tc_identity_no")

# Outcomes of one row. The first two mean the record now carries the patient; rows
# skipped or not sent are counted but are not problems to look at.
LINKED = ("attached", "unchanged")
NOT_PROBLEMS = LINKED + ("skipped_linked", "not_sent")
OUTCOME_LABELS = {
    "attached": "Bağlandı",
    "unchanged": "Zaten bu T.C.'ye bağlıydı",
    "skipped_linked": "Atlandı: kayıt zaten bir T.C.'ye bağlı",
    "duplicate_identity": "Bu hasta başka bir kayıtta",
    "record_has_other_identity": "Kayıt başka bir T.C.'ye bağlı",
    "record_not_found": "Kayıt REDCap'te yok",
    "invalid_tc": "T.C. geçersiz",
    "missing_record": "Kayıt numarası boş",
    "missing_tc": "T.C. boş",
    "conflict_record": "Kayıt dosyada farklı T.C.'lerle geçiyor",
    "conflict_tc": "T.C. dosyada başka kayıtla da geçiyor",
    "repeat": "Aynı satır dosyada tekrar ediyor",
    "not_sent": "Gönderilmedi",
    "error": "Sunucu hatası",
}


def default_workers() -> int:
    """Hashing threads: each Argon2id call takes 64 MiB, so not more than twelve."""
    return max(1, min((os.cpu_count() or 2) - 1, 12))


# ---------- reading ----------
@dataclass(frozen=True)
class SheetRow:
    row: int  # the spreadsheet's own row number
    record: str
    tc: str  # as typed, digits only; may be invalid


@dataclass
class Sheet:
    name: str
    sheets: list[str]
    sheet: str
    headers: list[str]
    rows: list[tuple[int, list[Any]]]  # (row number, cells), header row left out


def read_sheet(path: str | Path, sheet: str | None = None) -> Sheet:
    file = Path(path).expanduser()
    suffix = file.suffix.lower()
    if suffix == ".xls":
        raise ServiceError("Eski .xls biçimi okunamıyor. Dosyayı Excel'de .xlsx olarak kaydedip yeniden seçin.", code="bad_file")
    if suffix not in SUFFIXES:
        raise ServiceError("Bir Excel (.xlsx) ya da CSV dosyası seçin.", code="bad_file")
    if not file.is_file():
        raise ServiceError("Dosya bulunamadı.", code="bad_file")
    try:
        names, title, raw = _read_excel(file, sheet) if suffix in EXCEL_SUFFIXES else _read_csv(file)
    except ServiceError:
        raise
    except Exception as exc:  # noqa: BLE001 - the message may hold cell values; keep it out of logs
        logging.warning("Spreadsheet could not be read: %s", type(exc).__name__)
        raise ServiceError("Dosya okunamadı. Bozuk ya da parola korumalı olabilir.", code="bad_file") from exc

    header_at = next((i for i, (_, cells) in enumerate(raw) if any(_text(cell) for cell in cells)), None)
    if header_at is None:
        raise ServiceError("Dosyada veri yok.", code="empty_file")
    headers = _headers(raw[header_at][1])
    width = len(headers)
    rows = [(number, (list(cells) + [None] * width)[:width]) for number, cells in raw[header_at + 1 :]]
    return Sheet(name=file.name, sheets=names, sheet=title, headers=headers, rows=rows)


def _read_excel(file: Path, sheet: str | None) -> tuple[list[str], str, list[tuple[int, list[Any]]]]:
    from openpyxl import load_workbook

    book = load_workbook(file, read_only=True, data_only=True)
    try:
        names = list(book.sheetnames)
        if sheet and sheet not in names:
            raise ServiceError(f"“{sheet}” sayfası dosyada yok.", code="bad_sheet")
        worksheet = book[sheet] if sheet else book.worksheets[0]
        start = worksheet.min_row or 1
        rows = [(start + i, list(cells)) for i, cells in enumerate(worksheet.iter_rows(values_only=True))]
        return names, str(worksheet.title), rows
    finally:
        book.close()


def _read_csv(file: Path) -> tuple[list[str], str, list[tuple[int, list[Any]]]]:
    data = file.read_bytes()
    for encoding in ("utf-8-sig", "cp1254"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ServiceError("Dosyanın karakter kodlaması okunamadı. UTF-8 olarak kaydedin.", code="bad_file")
    sample = text[:4096]
    try:
        delimiter = csv.Sniffer().sniff(sample, delimiters=";,\t").delimiter
    except csv.Error:
        delimiter = ";" if sample.count(";") > sample.count(",") else ","
    rows = [(i, list(cells)) for i, cells in enumerate(csv.reader(io.StringIO(text), delimiter=delimiter), start=1)]
    return [file.stem], file.stem, rows


def _text(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else str(value)
    return str(value).strip()


def _headers(cells: Iterable[Any]) -> list[str]:
    headers: list[str] = []
    for index, cell in enumerate(cells):
        name = _text(cell) or f"Sütun {index + 1}"
        base, n = name, 2
        while name in headers:
            name, n = f"{base} ({n})", n + 1
        headers.append(name)
    return headers


def _key(header: str) -> str:
    text = unicodedata.normalize("NFKD", header.replace("ı", "i").replace("İ", "I")).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def describe_sheet(sheet: Sheet) -> dict[str, Any]:
    """What the page shows before linking: columns and counts, never a cell value."""
    columns = []
    for index, name in enumerate(sheet.headers):
        values = [_text(cells[index]) for _, cells in sheet.rows]
        filled = [value for value in values if value]
        columns.append(
            {
                "name": name,
                "filled": len(filled),
                "validTc": sum(1 for value in filled if valid_tc_or_none(value)),
            }
        )
    tc_column = _guess(sheet.headers, TC_HEADERS) or max(
        (c for c in columns if c["validTc"]), key=lambda c: c["validTc"], default={"name": None}
    )["name"]
    record_column = _guess([h for h in sheet.headers if h != tc_column], RECORD_HEADERS)
    if record_column is None:
        record_column = next((c["name"] for c in columns if c["name"] != tc_column and c["filled"]), None)
    return {
        "name": sheet.name,
        "sheets": sheet.sheets,
        "sheet": sheet.sheet,
        "rows": sum(1 for _, cells in sheet.rows if any(_text(cell) for cell in cells)),
        "columns": columns,
        "recordColumn": record_column,
        "tcColumn": tc_column,
    }


def _guess(headers: list[str], wanted: tuple[str, ...]) -> str | None:
    keys = {header: _key(header) for header in headers}
    for want in wanted:
        for header, key in keys.items():
            if key == want:
                return header
    for want in wanted:
        for header, key in keys.items():
            if key.startswith(want + "_") or key.endswith("_" + want):
                return header
    return None


def sheet_rows(sheet: Sheet, record_column: str, tc_column: str) -> list[SheetRow]:
    if record_column not in sheet.headers or tc_column not in sheet.headers:
        raise ServiceError("Seçilen sütun dosyada yok.", code="bad_column")
    if record_column == tc_column:
        raise ServiceError("Kayıt ve T.C. için farklı sütunlar seçin.", code="bad_column")
    record_at, tc_at = sheet.headers.index(record_column), sheet.headers.index(tc_column)
    rows = []
    for number, cells in sheet.rows:
        record, tc = _text(cells[record_at]), re.sub(r"\D+", "", _text(cells[tc_at]))
        if record or tc or any(_text(cell) for cell in cells):
            rows.append(SheetRow(number, record, tc))
    return rows


# ---------- checking the file against itself ----------
@dataclass
class Plan:
    send: list[SheetRow] = field(default_factory=list)
    report: dict[int, dict[str, Any]] = field(default_factory=dict)  # row number => outcome


def plan_rows(rows: list[SheetRow], linked: set[str], *, skip_linked: bool) -> Plan:
    plan = Plan()

    def refuse(row: SheetRow, outcome: str, **extra: Any) -> None:
        plan.report[row.row] = {"row": row.row, "record": row.record, "outcome": outcome, **extra}

    usable: list[SheetRow] = []
    for row in rows:
        if not row.record and not row.tc:
            continue
        if not row.record:
            refuse(row, "missing_record")
        elif not row.tc:
            refuse(row, "missing_tc")
        elif valid_tc_or_none(row.tc) is None:
            refuse(row, "invalid_tc")
        else:
            usable.append(row)

    numbers_of: dict[str, set[str]] = {}
    records_of: dict[str, set[str]] = {}
    for row in usable:
        numbers_of.setdefault(row.record, set()).add(row.tc)
        records_of.setdefault(row.tc, set()).add(row.record)

    first_of: dict[tuple[str, str], int] = {}
    for row in usable:
        if len(numbers_of[row.record]) > 1:
            refuse(row, "conflict_record")
        elif len(records_of[row.tc]) > 1:
            refuse(row, "conflict_tc")
        elif (row.record, row.tc) in first_of:
            refuse(row, "repeat", sameAs=first_of[(row.record, row.tc)])
        else:
            first_of[(row.record, row.tc)] = row.row
            if skip_linked and row.record in linked:
                refuse(row, "skipped_linked")
            else:
                plan.send.append(row)
    return plan


# ---------- linking ----------
Progress = Callable[..., None]


class BulkIdentityLink:
    """One administrator's run over one spreadsheet, for the current project."""

    def __init__(self, identity: PatientIdentity, project: Any, *, workers: int | None = None) -> None:
        self.identity = identity
        self.project = project
        self.workers = workers or default_workers()

    def access(self) -> DeviceCredentials:
        device = self.identity.device(self.project, refresh=True)
        if not device.can_bulk_link:
            raise ServiceError(ERROR_MESSAGES["admin_only"], code="admin_only")
        return device

    def run(
        self,
        rows: list[SheetRow],
        *,
        skip_linked: bool = True,
        progress: Progress | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        device = self.access()
        store, project_id = self.identity.store, str(self.project.project_id)
        plan = plan_rows(rows, store.records_with_identity(project_id) if skip_linked else set(), skip_linked=skip_linked)
        report = plan.report
        total = len(plan.send)
        stopped: str | None = None
        done = 0
        if progress:
            progress(0, total)

        batches = [plan.send[i : i + BATCH_SIZE] for i in range(0, total, BATCH_SIZE)]
        with ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="identity-key") as pool:
            hashing = self._hash(pool, device, batches[0]) if batches else []
            for index, batch in enumerate(batches):
                keys = [future.result() for future in hashing]
                # The next batch is hashed while this one is on its way to the server.
                hashing = self._hash(pool, device, batches[index + 1]) if index + 1 < len(batches) else []
                if cancelled and cancelled():
                    stopped = "cancelled"
                    break
                try:
                    results, device = self._send(device, batch, keys)
                except IdentityRegistryError as exc:
                    stopped = identity_error_message(exc)
                    break
                except ServiceError as exc:
                    stopped = str(exc)
                    break
                remembered = []
                for row, (value, _sealed), result in zip(batch, keys, results):
                    outcome = str(result.get("outcome") or "")
                    if outcome in LINKED:
                        report[row.row] = {"row": row.row, "record": row.record, "outcome": outcome}
                        remembered.append((row.record, value))
                    else:
                        code = str(result.get("error") or "error")
                        entry = {"row": row.row, "record": row.record, "outcome": code if code in OUTCOME_LABELS else "error"}
                        if code == "duplicate_identity" and result.get("record"):
                            entry["otherRecord"] = str(result["record"])
                        if entry["outcome"] == "error":
                            entry["message"] = str(result.get("message") or code)
                        report[row.row] = entry
                store.set_identity_values(project_id, remembered, device.key_id)
                done += len(batch)
                if progress:
                    progress(done, total)
            for future in hashing:
                future.cancel()

        for row in plan.send:
            report.setdefault(row.row, {"row": row.row, "record": row.record, "outcome": "not_sent"})
        return summarize(report, stopped=stopped, sent=done)

    def _hash(self, pool: ThreadPoolExecutor, device: DeviceCredentials, batch: list[SheetRow]) -> list[Future]:
        def keys(row: SheetRow) -> tuple[str, str]:
            x = identity_key(row.tc, device.profile)
            return device_index_value(device.device_key, x), seal(x, device.box_public_key)

        return [pool.submit(keys, row) for row in batch]

    def _send(
        self, device: DeviceCredentials, batch: list[SheetRow], keys: list[tuple[str, str]]
    ) -> tuple[list[dict[str, Any]], DeviceCredentials]:
        items = [{"ref": str(row.row), "record": row.record, "sealed": sealed} for row, (_value, sealed) in zip(batch, keys)]
        client = self.identity.client(self.project)
        try:
            answer = client.bulk_link(device.device_id, items)
        except IdentityRegistryError as exc:
            if exc.code in ("admin_only", "device_revoked", "export_rights", "no_rights", "key_file_mismatch"):
                raise service_error(exc) from exc
            if exc.code != "device_unknown":
                raise
            fresh = self.access()
            if fresh.key_id != device.key_id:
                raise ServiceError("Kimlik sunucusunun anahtarı değişti. Yüklemeyi yeniden başlatın.", code="key_changed") from exc
            device = fresh
            answer = client.bulk_link(device.device_id, items)
        by_ref = {str(item.get("ref")): item for item in answer}
        return [by_ref.get(item["ref"], {"outcome": "error", "error": "error", "message": "Yanıt yok"}) for item in items], device


def summarize(report: dict[int, dict[str, Any]], *, stopped: str | None, sent: int) -> dict[str, Any]:
    rows = [report[number] for number in sorted(report)]
    counts: dict[str, int] = {}
    for entry in rows:
        counts[entry["outcome"]] = counts.get(entry["outcome"], 0) + 1
    return {
        "rows": rows,
        "counts": counts,
        "linked": sum(counts.get(code, 0) for code in LINKED),
        "problems": sum(n for code, n in counts.items() if code not in NOT_PROBLEMS),
        "sent": sent,
        "stopped": stopped,
        "labels": OUTCOME_LABELS,
    }


PAGE_ROWS = 1000


def page_report(report: dict[str, Any]) -> dict[str, Any]:
    """The report for the screen: the rows that need a look, at most PAGE_ROWS of them."""
    problems = [entry for entry in report["rows"] if entry["outcome"] not in NOT_PROBLEMS]
    return {**report, "rows": problems[:PAGE_ROWS], "rowsShown": min(len(problems), PAGE_ROWS), "rowsTotal": len(problems)}


def report_csv(report: dict[str, Any]) -> str:
    """The run's report for a spreadsheet: rows and records, never numbers."""
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";")
    writer.writerow(["Satır", "Kayıt", "Sonuç", "Açıklama"])
    labels = report.get("labels") or OUTCOME_LABELS
    for entry in report.get("rows") or []:
        writer.writerow([entry["row"], entry["record"], labels.get(entry["outcome"], entry["outcome"]), row_note(entry)])
    return out.getvalue()


def row_note(entry: dict[str, Any]) -> str:
    if entry.get("otherRecord"):
        return f"Hastanın kaydı: {entry['otherRecord']}"
    if entry.get("sameAs"):
        return f"Satır {entry['sameAs']} ile aynı"
    return str(entry.get("message") or "")


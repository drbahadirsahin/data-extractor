import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from openpyxl import Workbook

from data_entry_store import DataEntryStore
from services import identity_bulk
from services.errors import ServiceError
from services.identity import PatientIdentity
from services.identity_bulk import (
    BulkIdentityLink,
    SheetRow,
    describe_sheet,
    page_report,
    plan_rows,
    read_sheet,
    report_csv,
    sheet_rows,
)
from tests.identity_fakes import FakeIdentityServer, valid_tc

TC = [valid_tc(f"{n}2345678{n}") for n in range(1, 10)]


class FakeSecrets:
    def __init__(self):
        self.values = {}

    def get(self, key, default=None):
        return self.values.get(key, default)

    def set(self, key, value):
        self.values[key] = value

    def delete(self, key):
        self.values.pop(key, None)


class SpreadsheetTests(unittest.TestCase):
    """The file is read in memory; the page learns columns and counts, never a number."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.dir = Path(self.temp.name)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def workbook(self, rows, name="liste.xlsx", title="Hastalar") -> Path:
        book = Workbook()
        sheet = book.active
        sheet.title = title
        for row in rows:
            sheet.append(row)
        book.create_sheet("Notlar")
        path = self.dir / name
        book.save(path)
        return path

    def test_excel_columns_are_guessed_and_counted_without_values(self) -> None:
        path = self.workbook(
            [
                ["Not", "Kayıt No", "T.C. Kimlik No"],
                ["a", 17, int(TC[0])],
                [None, None, None],
                ["b", "18", f" {TC[1][:3]} {TC[1][3:]} "],
                ["c", 19.0, "12345678901"],
            ]
        )
        sheet = read_sheet(path)
        described = describe_sheet(sheet)

        self.assertEqual((described["recordColumn"], described["tcColumn"]), ("Kayıt No", "T.C. Kimlik No"))
        self.assertEqual(described["sheets"], ["Hastalar", "Notlar"])
        self.assertEqual(described["rows"], 3)
        tc_column = next(c for c in described["columns"] if c["name"] == "T.C. Kimlik No")
        self.assertEqual((tc_column["filled"], tc_column["validTc"]), (3, 2))
        self.assertNotIn(TC[0], json.dumps(described))
        self.assertNotIn(TC[1][3:], json.dumps(described))

        rows = sheet_rows(sheet, "Kayıt No", "T.C. Kimlik No")
        self.assertEqual([(r.row, r.record) for r in rows], [(2, "17"), (4, "18"), (5, "19")])
        self.assertEqual(rows[1].tc, TC[1])

    def test_tc_column_found_by_its_numbers_when_headers_say_nothing(self) -> None:
        path = self.workbook([["A", "B"], ["1", TC[0]], ["2", TC[1]]])
        described = describe_sheet(read_sheet(path))
        self.assertEqual((described["recordColumn"], described["tcColumn"]), ("A", "B"))

    def test_csv_with_semicolons_and_turkish_encoding(self) -> None:
        path = self.dir / "liste.csv"
        path.write_bytes(f"Kayıt;TC\n5;{TC[2]}\n6;{TC[3]}\n".encode("cp1254"))
        sheet = read_sheet(path)
        described = describe_sheet(sheet)
        self.assertEqual((described["recordColumn"], described["tcColumn"], described["rows"]), ("Kayıt", "TC", 2))
        self.assertEqual([r.tc for r in sheet_rows(sheet, "Kayıt", "TC")], [TC[2], TC[3]])

    def test_unreadable_files_get_plain_messages(self) -> None:
        old = self.dir / "eski.xls"
        old.write_bytes(b"\xd0\xcf\x11\xe0")
        with self.assertRaises(ServiceError) as caught:
            read_sheet(old)
        self.assertIn(".xlsx", str(caught.exception))
        broken = self.dir / "bozuk.xlsx"
        broken.write_bytes(b"not a zip")
        with self.assertRaises(ServiceError) as caught:
            read_sheet(broken)
        self.assertEqual(caught.exception.code, "bad_file")
        with self.assertRaises(ServiceError):
            read_sheet(self.workbook([["A"], ["1"]]), "Yok")
        sheet = read_sheet(self.workbook([["A", "B"], ["1", TC[0]]]))
        with self.assertRaises(ServiceError):
            sheet_rows(sheet, "A", "A")

    def test_the_file_is_checked_against_itself(self) -> None:
        rows = [
            SheetRow(2, "1", TC[0]),
            SheetRow(3, "2", TC[1]),
            SheetRow(4, "2", TC[2]),  # record 2 with two numbers
            SheetRow(5, "3", TC[3]),
            SheetRow(6, "4", TC[3]),  # one number on records 3 and 4
            SheetRow(7, "1", TC[0]),  # row 2 again
            SheetRow(8, "5", "12345678901"),
            SheetRow(9, "", TC[4]),
            SheetRow(10, "6", ""),
            SheetRow(11, "", ""),
            SheetRow(12, "7", TC[5]),
        ]
        plan = plan_rows(rows, {"7"}, skip_linked=True)
        self.assertEqual([r.row for r in plan.send], [2])
        outcomes = {n: entry["outcome"] for n, entry in plan.report.items()}
        self.assertEqual(
            outcomes,
            {
                3: "conflict_record",
                4: "conflict_record",
                5: "conflict_tc",
                6: "conflict_tc",
                7: "repeat",
                8: "invalid_tc",
                9: "missing_record",
                10: "missing_tc",
                12: "skipped_linked",
            },
        )
        self.assertEqual(plan.report[7]["sameAs"], 2)
        self.assertEqual([r.row for r in plan_rows(rows, {"7"}, skip_linked=False).send], [2, 12])


class BulkLinkTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.store = DataEntryStore(Path(self.temp.name) / "data_entry.sqlite3")
        self.store.initialize()
        self.server = FakeIdentityServer(allowed_groups={None})
        self.server.admin = True
        runtime = SimpleNamespace(secrets_store=FakeSecrets(), app_config={})
        self.project = SimpleNamespace(api_url="https://redcap.example/api/", project_id="17", username="admin")
        self.identity = PatientIdentity(runtime, self.store, lambda _project: "secret", client_factory=self.server.factory)
        self.bulk = BulkIdentityLink(self.identity, self.project, workers=4)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_links_records_and_reports_rows_without_numbers(self) -> None:
        for record in ("1", "2", "3", "4"):
            self.server.add_record(record, group="9")  # groups do not limit an administrator
        self.server.add_patient("5", TC[4])
        self.server.add_patient("6", TC[5])
        self.server.add_patient("8", TC[7])
        rows = [
            SheetRow(2, "1", TC[0]),
            SheetRow(3, "2", TC[1]),
            SheetRow(4, "5", TC[4]),  # already this patient's record
            SheetRow(5, "6", TC[6]),  # bound to someone else
            SheetRow(6, "3", TC[7]),  # this patient already has record 8
            SheetRow(7, "99", TC[8]),  # no such record
            SheetRow(8, "4", "12345678901"),
        ]
        progress = []
        report = self.bulk.run(rows, skip_linked=False, progress=lambda *v: progress.append(v))

        outcomes = {entry["row"]: entry["outcome"] for entry in report["rows"]}
        self.assertEqual(
            outcomes,
            {
                2: "attached",
                3: "attached",
                4: "unchanged",
                5: "record_has_other_identity",
                6: "duplicate_identity",
                7: "record_not_found",
                8: "invalid_tc",
            },
        )
        self.assertEqual(report["rows"][4]["otherRecord"], "8")
        self.assertEqual((report["linked"], report["problems"], report["sent"], report["stopped"]), (3, 4, 6, None))
        self.assertEqual(progress[0], (0, 6))
        self.assertEqual(progress[-1], (6, 6))
        self.assertEqual(self.server.record_of(TC[0]), "1")
        self.assertEqual(self.server.record_of(TC[1]), "2")
        self.assertEqual(self.server.record_of(TC[6]), None)
        self.assertEqual(self.store.records_with_identity("17"), {"1", "2", "5"})

        for text in (json.dumps(report), report_csv(report), json.dumps(page_report(report))):
            for number in TC:
                self.assertNotIn(number, text)
        self.assertEqual([entry["row"] for entry in page_report(report)["rows"]], [5, 6, 7, 8])
        self.assertIn("Hastanın kaydı: 8", report_csv(report))

        # Sending the file again skips what is already linked here.
        again = self.bulk.run(rows, skip_linked=True)
        self.assertEqual(again["counts"].get("skipped_linked"), 3)
        self.assertEqual(again["sent"], 3)

    def test_only_an_administrator_may_link_in_bulk(self) -> None:
        self.server.admin = False
        self.server.add_record("1")
        with self.assertRaises(ServiceError) as caught:
            self.bulk.run([SheetRow(2, "1", TC[0])])
        self.assertEqual(caught.exception.code, "admin_only")
        self.assertNotIn("bulk-link-identity", self.server.calls)

    def test_stopping_keeps_what_was_done(self) -> None:
        for n in range(6):
            self.server.add_record(str(n + 1))
        rows = [SheetRow(n + 2, str(n + 1), TC[n]) for n in range(6)]
        checks = iter([False, True])
        with patch.object(identity_bulk, "BATCH_SIZE", 2):
            report = self.bulk.run(rows, cancelled=lambda: next(checks, True))
        self.assertEqual(report["stopped"], "cancelled")
        self.assertEqual(report["counts"], {"attached": 2, "not_sent": 4})
        self.assertEqual((report["problems"], page_report(report)["rows"]), (0, []))
        self.assertEqual(self.store.records_with_identity("17"), {"1", "2"})

    def test_losing_the_server_midway_stops_with_a_message(self) -> None:
        for n in range(6):
            self.server.add_record(str(n + 1))
        rows = [SheetRow(n + 2, str(n + 1), TC[n]) for n in range(6)]
        self.server.offline_after = 1
        with patch.object(identity_bulk, "BATCH_SIZE", 2):
            report = self.bulk.run(rows)
        self.assertIn("ulaşılamadı", report["stopped"])
        self.assertEqual(report["counts"], {"attached": 2, "not_sent": 4})


if __name__ == "__main__":
    unittest.main()

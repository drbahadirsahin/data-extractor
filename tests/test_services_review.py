"""Excel import and review for the web interface, with synthetic data only."""

import json
import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook

from services.errors import ServiceError
from services.review import ReviewService, evidence_text, mask_tcs_in_text
from services.spreadsheet_import import SpreadsheetImportService
from tests.test_services_data_entry import TC_HIDDEN, TC_KNOWN, TC_NEW, FakeRedcapClient, ServiceFixture

HEADERS = ["Hasta No", "T.C. Kimlik No", "Adı", "Kilo", "Sigara", "Eşlik", "Tanı tarihi", "Açıklama"]
ROWS = [
    ["P1", TC_NEW, "Ahmet", 70, "Evet", "DM", "2024-03-20", "kontrol"],
    ["P2", TC_KNOWN, "Mehmet", "yetmiş", "Belki", "", "", ""],
    ["P3", None, "Ali", 80, "Hayır", "HT", "05.02.2024", ""],
]
MAPPINGS = [
    {"col": "T.C. Kimlik No", "field": "tc_kimlik_no", "tf": "direct"},
    {"col": "Adı", "field": "hasta_ad", "tf": "first_2"},
    {"col": "Kilo", "field": "kilo", "tf": "direct"},
    {"col": "Sigara", "field": "sigara", "tf": "direct"},
    {"col": "Eşlik", "field": "eslik", "tf": "direct"},
    {"col": "Tanı tarihi", "field": "tani_tarihi", "tf": "direct"},
    {"col": "Açıklama", "field": "", "tf": "direct"},
]


def write_workbook(folder: Path, rows=ROWS, name="hastalar.xlsx") -> Path:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Hastalar"
    sheet.append(HEADERS)
    for row in rows:
        sheet.append(row)
    workbook.create_sheet("Notlar").append(["Not"])
    path = folder / name
    workbook.save(path)
    return path


class ExcelReviewFixture(ServiceFixture):
    def setUp(self) -> None:
        super().setUp()
        # The workbook holds T.C. numbers; it lives outside the app's data folder.
        self.files = tempfile.TemporaryDirectory()
        self.workbook = write_workbook(Path(self.files.name))
        self.review = ReviewService(
            self.runtime,
            projects=self.service.projects,
            identity=self.service.identity,
            redcap_client_factory=FakeRedcapClient,
        )
        self.sheets = SpreadsheetImportService(self.runtime, projects=self.service.projects, data=self.service, review=self.review)
        self.identity.add_patient("2", TC_KNOWN)

    def tearDown(self) -> None:
        self.files.cleanup()
        super().tearDown()

    def run_import(self, mappings=MAPPINGS) -> dict:
        return self.sheets.run(str(self.workbook), "Hastalar", "Hasta No", mappings)

    def patient(self, payload: dict, label: str) -> dict:
        return next(p for p in payload["patients"] if p["label"].endswith(label))

    def field(self, patient: dict, name: str) -> dict:
        return next(f for f in patient["fields"] if f["field"] == name)


class SpreadsheetOpenTests(ExcelReviewFixture):
    def test_columns_samples_and_suggestions(self) -> None:
        info = self.sheets.open(str(self.workbook))
        self.assertEqual((info["sheet"], info["sheets"], info["rows"]), ("Hastalar", ["Hastalar", "Notlar"], 3))
        self.assertEqual(info["patientColumn"], "T.C. Kimlik No")
        self.assertEqual([c["name"] for c in info["columns"]], HEADERS)
        suggested = {(m["col"], m["field"]) for m in info["mappings"] if m["field"]}
        self.assertIn(("Adı", "hasta_ad"), suggested)
        self.assertIn(("Kilo", "kilo"), suggested)
        self.assertNotIn("T.C. Kimlik No", {m["col"] for m in info["mappings"]})
        self.assertIn("tc_kimlik_no", {f["code"] for f in info["fields"]})
        self.assertIn("Adın ilk 2 harfi", {t["label"] for t in info["transforms"]})
        # The page never receives a full T.C. number, not even as a sample value.
        text = json.dumps(info, ensure_ascii=False)
        for tc in (TC_NEW, TC_KNOWN):
            self.assertNotIn(tc, text)
        self.assertIn("•••••••" + TC_NEW[-4:], text)

    def test_other_sheet_and_unreadable_files(self) -> None:
        with self.assertRaises(ServiceError) as caught:
            self.sheets.open(str(self.workbook), "Notlar")
        self.assertEqual(str(caught.exception), "Bu sayfada başlıktan sonra veri satırı yok.")
        csv_file = Path(self.files.name) / "liste.csv"
        csv_file.write_text("a,b\n1,2\n", encoding="utf-8")
        with self.assertRaises(ServiceError) as caught:
            self.sheets.open(str(csv_file))
        self.assertEqual(caught.exception.code, "excel_format")
        with self.assertRaises(ServiceError) as caught:
            self.sheets.open(str(Path(self.files.name) / "yok.xlsx"))
        self.assertEqual(caught.exception.code, "excel_missing")


class SpreadsheetImportTests(ExcelReviewFixture):
    def test_import_builds_review_without_full_numbers(self) -> None:
        out = self.run_import()
        self.assertEqual(out["summary"]["patients"], 3)
        self.assertEqual(out["summary"]["mapped"], 6)
        review = out["review"]
        self.assertEqual(review["source"], "excel")
        text = json.dumps(out, ensure_ascii=False)
        for tc in (TC_NEW, TC_KNOWN):
            self.assertNotIn(tc, text)

        p1, p2, p3 = (self.patient(review, label) for label in ("P1", "P2", "P3"))
        self.assertEqual((p1["mode"], p1["idType"], p1["identifier"], p1["needsTc"]), ("auto", "tc", "•••••••" + TC_NEW[-4:], False))
        self.assertEqual((p3["idType"], p3["needsTc"]), (None, True))
        self.assertNotIn("tc_kimlik_no", {f["field"] for f in p1["fields"]})
        self.assertEqual(self.field(p1, "hasta_ad")["value"], "Ah")
        self.assertEqual(self.field(p1, "sigara")["value"], "1")
        self.assertEqual(self.field(p1, "eslik")["value"], ["1"])
        self.assertEqual(self.field(p1, "tani_tarihi")["value"], "2024-03-20")
        self.assertEqual(self.field(p3, "tani_tarihi")["value"], "2024-02-05")
        self.assertIn("“Sigara” sütunu", self.field(p1, "sigara")["evidence"])
        self.assertEqual((self.field(p2, "eslik")["status"], self.field(p2, "eslik")["value"]), ("not_found", []))
        self.assertTrue(self.field(p2, "kilo")["needsReview"])
        self.assertTrue(self.field(p2, "sigara")["needsReview"])
        self.assertEqual(self.field(p2, "sigara")["reasons"], ["Değer, alanın seçeneklerinden biriyle eşleşmedi."])

        defs = review["defs"]
        self.assertEqual(defs["sigara"]["choices"], [{"code": "1", "label": "Evet"}, {"code": "0", "label": "Hayır"}])
        self.assertEqual((defs["eslik"]["type"], defs["tani_tarihi"]["type"], defs["kilo"]["type"]), ("checkbox", "date", "number"))
        self.assertEqual(defs["hasta_ad"]["formLabel"], "Hasta bilgileri")
        self.assertIsNotNone(self.review.payload())

    def test_mapping_must_be_usable(self) -> None:
        with self.assertRaises(ServiceError) as caught:
            self.run_import([{"col": "Adı", "field": "", "tf": "direct"}])
        self.assertEqual(caught.exception.code, "excel_no_mapping")
        with self.assertRaises(ServiceError) as caught:
            self.run_import([{"col": "Adı", "field": "hasta_ad"}, {"col": "Açıklama", "field": "hasta_ad"}])
        self.assertEqual(caught.exception.code, "excel_duplicate_field")
        with self.assertRaises(ServiceError) as caught:
            self.run_import([{"col": "Adı", "field": "yok_boyle_alan"}])
        self.assertEqual(caught.exception.code, "excel_unknown_field")
        with self.assertRaises(ServiceError) as caught:
            self.sheets.run(str(self.workbook), "Hastalar", "Olmayan", MAPPINGS)
        self.assertEqual(caught.exception.code, "excel_patient_column")


class ReviewEditTests(ExcelReviewFixture):
    def setUp(self) -> None:
        super().setUp()
        self.payload = self.run_import()["review"]
        self.p2 = self.patient(self.payload, "P2")

    def test_corrections_change_the_value_sent(self) -> None:
        after = self.review.set_value(self.p2["id"], "kilo", "72")
        kilo = self.field(after, "kilo")
        self.assertEqual((kilo["value"], kilo["status"], kilo["needsReview"], kilo["edited"]), ("72", "found", False, True))
        after = self.review.set_value(self.p2["id"], "sigara", "0")
        self.assertEqual(self.field(after, "sigara")["value"], "0")
        after = self.review.set_value(self.p2["id"], "eslik", ["1", "2"])
        self.assertEqual(self.field(after, "eslik")["value"], ["1", "2"])
        after = self.review.set_value(self.p2["id"], "hasta_ad", "")
        self.assertEqual((self.field(after, "hasta_ad")["status"], self.field(after, "hasta_ad")["value"]), ("not_found", ""))
        with self.assertRaises(ServiceError) as caught:
            self.review.set_value(self.p2["id"], "sigara", "9")
        self.assertEqual(caught.exception.code, "review_bad_choice")
        with self.assertRaises(ServiceError):
            self.review.set_value(self.p2["id"], "tc_kimlik_no", "1")

    def test_approved_patient_is_locked(self) -> None:
        self.assertTrue(self.review.set_approved(self.p2["id"], True)["approved"])
        with self.assertRaises(ServiceError) as caught:
            self.review.set_value(self.p2["id"], "kilo", "72")
        self.assertEqual(caught.exception.code, "review_locked")
        self.assertFalse(self.review.set_approved(self.p2["id"], False)["approved"])
        self.review.set_value(self.p2["id"], "kilo", "72")

    def test_stale_patient_and_other_project(self) -> None:
        with self.assertRaises(ServiceError) as caught:
            self.review.set_approved("eski-0", True)
        self.assertEqual(caught.exception.code, "review_stale")
        self.review.clear_if_other_project("17")
        self.assertIsNotNone(self.review.payload())
        self.review.clear_if_other_project("99")
        self.assertIsNone(self.review.payload())


class ReviewSubmitTests(ExcelReviewFixture):
    def setUp(self) -> None:
        super().setUp()
        self.payload = self.run_import()["review"]
        self.ids = {label: self.patient(self.payload, label)["id"] for label in ("P1", "P2", "P3")}

    def approve_all(self) -> None:
        for pid in self.ids.values():
            self.review.set_approved(pid, True)

    def assert_number_not_stored(self, tc: str) -> None:
        for path in self.app_home.rglob("*"):
            if path.is_file():
                self.assertNotIn(tc.encode(), path.read_bytes(), path.name)

    def test_nothing_approved(self) -> None:
        with self.assertRaises(ServiceError) as caught:
            self.review.prepare()
        self.assertEqual(caught.exception.code, "review_nothing_approved")

    def test_prepare_reports_unsendable_fields_and_missing_numbers(self) -> None:
        self.approve_all()
        prepared = self.review.prepare()
        self.assertEqual([item["id"] for item in prepared["needTc"]], [self.ids["P3"]])
        issues = {(item["id"], item["field"]) for item in prepared["issues"]}
        self.assertIn((self.ids["P2"], "sigara"), issues)
        self.assertIn((self.ids["P2"], "kilo"), issues)
        self.assertNotIn(TC_KNOWN, json.dumps(prepared, ensure_ascii=False))

    def test_submit_creates_updates_and_skips_unsendable_fields(self) -> None:
        self.approve_all()
        out = self.review.submit({self.ids["P3"]: TC_HIDDEN})
        self.assertEqual(out["failed"], [])
        done = {item["label"].split(": ")[-1]: item for item in out["done"]}
        self.assertEqual(done["P2"]["record"], "2")
        self.assertFalse(done["P2"]["created"])
        self.assertTrue(done["P1"]["created"])
        self.assertTrue(done["P3"]["created"])
        self.assertEqual(self.identity.record_of(TC_NEW), done["P1"]["record"])
        self.assertEqual(self.identity.record_of(TC_HIDDEN), done["P3"]["record"])

        rows = [row for call in FakeRedcapClient.calls for row in call]
        self.assertTrue(rows)
        for row in rows:
            self.assertNotIn("tc_kimlik_no", row)
        p2_rows = [row for row in rows if row.get("record_id") == "2"]
        self.assertEqual({key for row in p2_rows for key in row} & {"sigara", "kilo"}, set())
        self.assertEqual(p2_rows[0]["hasta_ad"], "Me")
        p1_row = next(row for row in rows if row.get("record_id") == done["P1"]["record"] and "sigara" in row)
        self.assertEqual((p1_row["sigara"], p1_row["eslik___1"], p1_row["tani_tarihi"]), ("1", "1", "2024-03-20"))
        self.assertTrue(any("Sigara gönderilmedi" in w for w in out["warnings"]))
        self.assertIsNone(out["review"])
        self.assertIsNone(self.review.payload())
        for tc in (TC_NEW, TC_KNOWN, TC_HIDDEN):
            self.assert_number_not_stored(tc)

    def test_a_patient_without_number_stays_for_later(self) -> None:
        self.approve_all()
        out = self.review.submit({})
        self.assertEqual([item["id"] for item in out["failed"]], [self.ids["P3"]])
        self.assertEqual(out["failed"][0]["error"], "T.C. kimlik numarası gerekli.")
        self.assertEqual(len(out["done"]), 2)
        left = out["review"]["patients"]
        self.assertEqual([p["id"] for p in left], [self.ids["P3"]])
        self.assertTrue(left[0]["approved"])

    def test_server_refusal_is_reported_per_patient(self) -> None:
        self.approve_all()
        self.identity.offline = True
        out = self.review.submit({self.ids["P3"]: TC_HIDDEN})
        self.assertEqual(out["done"], [])
        self.assertEqual(len(out["failed"]), 3)
        self.assertEqual(len(out["review"]["patients"]), 3)

    def test_results_of_another_project_are_not_sent(self) -> None:
        self.approve_all()
        self.review._project_id = "99"
        with self.assertRaises(ServiceError) as caught:
            self.review.submit({})
        self.assertEqual(caught.exception.code, "review_other_project")
        self.assertEqual(FakeRedcapClient.calls, [])

    def test_export_writes_a_workbook(self) -> None:
        target = Path(self.files.name) / "sonuc.xlsx"
        self.assertEqual(Path(self.review.export(target)), target.resolve())
        self.assertTrue(target.exists())

    def test_busy_review_refuses_changes(self) -> None:
        self.review._begin()
        try:
            with self.assertRaises(ServiceError) as caught:
                self.review.set_approved(self.ids["P1"], True)
            self.assertEqual(caught.exception.code, "review_busy")
            self.review.clear_if_other_project("99")
            self.assertIsNotNone(self.review.payload())
        finally:
            self.review._end()
        self.assertIsNone(self.review.payload())


class ReviewTextTests(unittest.TestCase):
    def test_evidence_and_masking(self) -> None:
        self.assertEqual(evidence_text("Excel row 1, column Kilo"), "Excel'de “Kilo” sütunu")
        self.assertEqual(
            evidence_text("Excel row 2, column Ad Soyad, transform name_given_first_2"),
            "Excel'de “Ad Soyad” sütunu, hastanın 2. satırı · adın ilk 2 harfi alındı",
        )
        self.assertEqual(evidence_text("Patoloji raporu: Gleason 3+4"), "Patoloji raporu: Gleason 3+4")
        self.assertEqual(mask_tcs_in_text(f"T.C. Kimlik No: {TC_NEW}"), "T.C. Kimlik No: •••••••" + TC_NEW[-4:])
        self.assertEqual(mask_tcs_in_text("2024-0412"), "2024-0412")


if __name__ == "__main__":
    unittest.main()

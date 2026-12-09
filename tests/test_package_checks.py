import json
import tempfile
import unittest
from pathlib import Path

from identity_crypto import is_valid_tc
from webshell import package_checks, self_test
from webshell.package_checks import CHECKS, PASSED, minimal_pdf, run_all, synthetic_tc
from webshell.self_test import SelfTest


def probe_passing(callback) -> None:
    callback(json.dumps({"booted": True, "text": 635, "error": ""}))


class PackageCheckTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name) / "özellik sınamaları"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_every_check_passes_from_source(self) -> None:
        results = run_all(self.work)
        self.assertEqual(results, {name: PASSED for name in CHECKS})

    def test_a_failing_check_is_reported_and_the_others_still_run(self) -> None:
        def broken(_work: Path) -> None:
            raise ImportError("No module named '_cffi_backend'")

        ran: list[Path] = []
        results = run_all(self.work, {"identity": broken, "excel": ran.append})
        self.assertEqual(results, {"identity": "ImportError: No module named '_cffi_backend'", "excel": PASSED})
        self.assertEqual(ran, [self.work / "excel"])

    def test_the_identity_check_uses_a_made_up_valid_number(self) -> None:
        self.assertTrue(is_valid_tc(synthetic_tc(package_checks.IDENTITY_NINE_DIGITS)))

    def test_the_identity_check_catches_a_different_argon2id(self) -> None:
        original = package_checks.IDENTITY_X
        package_checks.IDENTITY_X = "00" * 32
        try:
            results = run_all(self.work, {"identity": package_checks.check_identity})
        finally:
            package_checks.IDENTITY_X = original
        self.assertIn("different identity key", results["identity"])

    def test_the_sample_pdf_is_a_valid_pdf(self) -> None:
        from pypdf import PdfReader

        path = self.work / "a.pdf"
        path.parent.mkdir(parents=True)
        path.write_bytes(minimal_pdf("Hello"))
        reader = PdfReader(str(path), strict=True)
        self.assertEqual(len(reader.pages), 1)
        self.assertIn("Hello", reader.pages[0].extract_text())


class SelfTestVerdictTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.output = Path(self.tmp.name) / "result.json"
        self.exits: list[int] = []

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_self_test(self, checks: dict[str, str]) -> dict:
        test = SelfTest(
            self.output,
            version="9.9.9",
            schedule=lambda ms, fn: None,
            probe_page=probe_passing,
            save_screenshot=lambda path: False,
            finish=self.exits.append,
            checks=checks,
        )
        test.page_ready()
        return json.loads(self.output.read_text(encoding="utf-8"))

    def test_the_interface_and_every_check_passing_passes(self) -> None:
        result = self.run_self_test({"identity": PASSED, "excel": PASSED})
        self.assertEqual((result["ok"], result["stage"], self.exits), (True, "rendered", [0]))
        self.assertEqual(result["checks"], {"identity": PASSED, "excel": PASSED})

    def test_a_failed_check_fails_even_when_the_interface_comes_up(self) -> None:
        result = self.run_self_test({"identity": "ImportError: No module named '_cffi_backend'", "excel": PASSED})
        self.assertEqual((result["ok"], result["stage"], self.exits), (False, "features", [1]))
        self.assertEqual(result["reason"], "identity: ImportError: No module named '_cffi_backend'")
        self.assertEqual(result["page_text_length"], 635)

    def test_an_earlier_failure_keeps_its_stage_and_still_lists_the_checks(self) -> None:
        self.assertEqual(self_test.report_failure(self.output, "1.0", "window", "boom", {"https": "FileNotFoundError: x"}), 1)
        result = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual((result["stage"], result["reason"]), ("window", "boom"))
        self.assertEqual(result["checks"], {"https": "FileNotFoundError: x"})


if __name__ == "__main__":
    unittest.main()

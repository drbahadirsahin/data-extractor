import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from webshell import self_test
from webshell.self_test import HARD_TIMEOUT_MS, RENDER_POLL_MS, SelfTest


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.pending: list[tuple[int, object]] = []

    def __call__(self) -> float:
        return self.now

    def schedule(self, ms: int, fn) -> None:
        self.pending.append((ms, fn))

    def run(self, ms: int) -> None:
        for delay, fn in list(self.pending):
            if delay == ms:
                self.pending.remove((delay, fn))
                self.now += ms / 1000
                fn()


def probe(booted: bool, text: int = 0, error: str = "") -> str:
    return json.dumps({"booted": booted, "text": text, "error": error})


class SelfTestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.output = Path(self.tmp.name) / "result.json"
        self.clock = FakeClock()
        self.answers: list[str] = []
        self.exits: list[int] = []
        self.test = SelfTest(
            self.output,
            version="9.9.9",
            schedule=self.clock.schedule,
            probe_page=lambda callback: callback(self.answers.pop(0) if self.answers else probe(False)),
            save_screenshot=lambda path: path.write_bytes(b"png") is not None,
            finish=self.exits.append,
            clock=self.clock,
        )
        self.test.start()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def result(self) -> dict:
        return json.loads(self.output.read_text(encoding="utf-8"))

    def test_passes_once_the_first_screen_is_drawn(self) -> None:
        self.answers = [probe(False, 11), probe(True, 635)]
        self.test.page_ready()
        self.assertEqual(self.exits, [])  # still on the loading text
        self.clock.run(RENDER_POLL_MS)
        self.assertEqual(self.exits, [0])
        result = self.result()
        self.assertEqual((result["ok"], result["stage"], result["page_text_length"], result["version"]), (True, "rendered", 635, "9.9.9"))
        self.assertTrue(Path(result["screenshot"]).exists())

    def test_a_start_error_shown_by_the_app_fails(self) -> None:
        self.answers = [probe(False, 40, "Uygulama başlatılamadı. Masaüstü bağlantısı bulunamadı.")]
        self.test.page_ready()
        self.assertEqual(self.exits, [1])
        self.assertIn("Masaüstü bağlantısı", self.result()["reason"])

    def test_staying_on_the_loading_text_fails(self) -> None:
        self.test.page_ready()
        for _ in range(200):
            if self.exits:
                break
            self.clock.run(RENDER_POLL_MS)
        self.assertEqual(self.exits, [1])
        self.assertEqual(self.result()["stage"], "render")

    def test_a_page_that_never_comes_up(self) -> None:
        self.test.page_failed("the page could not be loaded")
        self.assertEqual(self.exits, [1])
        self.assertEqual((self.result()["stage"], self.result()["reason"]), ("page", "the page could not be loaded"))

    def test_hard_timeout(self) -> None:
        self.clock.run(HARD_TIMEOUT_MS)
        self.assertEqual(self.exits, [1])
        self.assertEqual(self.result()["stage"], "timeout")

    def test_only_the_first_verdict_counts(self) -> None:
        self.answers = [probe(True, 10)]
        self.test.page_ready()
        self.test.page_failed("late")
        self.clock.run(HARD_TIMEOUT_MS)
        self.assertEqual(self.exits, [0])
        self.assertTrue(self.result()["ok"])


class SelfTestSetupTests(unittest.TestCase):
    def test_result_path(self) -> None:
        self.assertEqual(self_test.result_path(["main.py", "--self-test", "out/r.json"]), Path("out/r.json").resolve())
        self.assertEqual(self_test.result_path(["main.py", "--self-test"]).name, "llm_extractor_self_test.json")
        self.assertEqual(self_test.result_path(["main.py", "--self-test", "--web-ui"]).name, "llm_extractor_self_test.json")
        self.assertTrue(self_test.requested(["main.py", "--self-test"]))
        self.assertFalse(self_test.requested(["main.py"]))

    def test_failure_before_a_window(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "r.json"
            self.assertEqual(self_test.report_failure(output, "1.0", "engine", "ImportError: no QtWebEngine"), 1)
            result = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual((result["ok"], result["stage"], result["screenshot"]), (False, "engine", None))

    def test_throwaway_home_is_used_then_removed_and_its_log_kept(self) -> None:
        previous = os.environ.get(self_test.HOME_ENV)
        try:
            home = self_test.use_throwaway_home()
            self.assertEqual(os.environ[self_test.HOME_ENV], str(home))
            (home / "llm_extractor.log").write_text("log line\n", encoding="utf-8")
            with tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / "r.json"
                self_test.keep_log_and_clean_up(home, output)
                self.assertEqual(output.with_suffix(".log").read_text(encoding="utf-8"), "log line\n")
            self.assertFalse(home.exists())
        finally:
            if previous is None:
                os.environ.pop(self_test.HOME_ENV, None)
            else:
                os.environ[self_test.HOME_ENV] = previous


REPO = Path(__file__).resolve().parents[1]
FAKE_APP = """#!/bin/sh
# Stands in for the packaged app: $1 is --self-test, $2 the result file.
{body}
"""


@unittest.skipIf(os.name == "nt", "the fake package is a shell script")
class PackageSelfTestScriptTests(unittest.TestCase):
    def run_script(self, body: str) -> subprocess.CompletedProcess:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        dist = Path(tmp.name) / "dist"
        dist.mkdir()
        name = "LLMExtractor-9.9.9-test"
        inner = (
            f"{name}/LLMExtractor.app/Contents/MacOS/LLMExtractor" if sys.platform == "darwin" else f"{name}/LLMExtractor"
        )
        with zipfile.ZipFile(dist / f"{name}.zip", "w") as bundle:
            info = zipfile.ZipInfo(inner)
            info.create_system = 3
            info.external_attr = 0o100755 << 16
            bundle.writestr(info, FAKE_APP.format(body=body))
        return subprocess.run(
            [sys.executable, str(REPO / "scripts" / "self_test_package.py"), "--dist-dir", str(dist), "--out", str(Path(tmp.name) / "out")],
            capture_output=True,
            text=True,
        )

    def test_a_package_that_opens_its_interface_passes(self) -> None:
        done = self.run_script('printf \'{"ok": true, "stage": "rendered"}\' > "$2"')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Self-test passed.", done.stdout)

    def test_a_package_that_aborts_fails(self) -> None:
        done = self.run_script('echo "could not find QtWebEngineProcess" >&2; exit 134')
        self.assertEqual(done.returncode, 1)
        self.assertIn("No result was written", done.stdout)
        self.assertIn("QtWebEngineProcess", done.stdout)

    def test_a_package_that_reports_a_failure_fails(self) -> None:
        done = self.run_script('printf \'{"ok": false, "stage": "page"}\' > "$2"; exit 1')
        self.assertEqual(done.returncode, 1)
        self.assertIn("FAILED", done.stdout)


if __name__ == "__main__":
    unittest.main()

import json
import os
import re
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from services.errors import ServiceError
from webshell.bridge import ApiError, Bridge, expose, exposed_methods
from webshell.launch import chromium_flags
from webshell.scheme import mime_type_for, resolve_request_path, webui_root

REPO = Path(__file__).resolve().parents[1]


def get_qcoreapplication():
    from PySide6.QtCore import QCoreApplication

    return QCoreApplication.instance() or QCoreApplication([])


class SchemeTests(unittest.TestCase):
    def test_paths_stay_inside_the_web_folder(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "js").mkdir()
            (root / "index.html").write_text("x")
            (root / "js" / "main.js").write_text("x")
            self.assertEqual(resolve_request_path(root, "/"), (root / "index.html").resolve())
            self.assertEqual(resolve_request_path(root, "/js/main.js"), (root / "js" / "main.js").resolve())
            self.assertIsNone(resolve_request_path(root, "/../secret.txt"))
            self.assertIsNone(resolve_request_path(root, "/js/../../secret.txt"))
            self.assertIsNone(resolve_request_path(root, "/missing.js"))

    def test_mime_types_for_module_scripts_and_fonts(self) -> None:
        self.assertTrue(mime_type_for(Path("a.js")).startswith("text/javascript"))
        self.assertEqual(mime_type_for(Path("a.woff2")), "font/woff2")
        self.assertTrue(mime_type_for(Path("a.css")).startswith("text/css"))

    def test_web_folder_is_found_from_source_checkout(self) -> None:
        self.assertTrue((webui_root() / "index.html").exists())


class ChromiumFlagTests(unittest.TestCase):
    def test_gpu_off_by_environment_or_config(self) -> None:
        self.assertEqual(chromium_flags({}, {}, "win32"), [])
        self.assertIn("--disable-gpu", chromium_flags({}, {"LLM_EXTRACTOR_DISABLE_GPU": "1"}, "win32"))
        self.assertIn("--disable-gpu", chromium_flags({"ui": {"disable_gpu": True}}, {}, "win32"))

    def test_gpu_off_after_failed_starts(self) -> None:
        self.assertEqual(chromium_flags({}, {}, "win32", software_rendering=True), ["--disable-gpu"])
        both = chromium_flags({"ui": {"disable_gpu": True}}, {}, "win32", software_rendering=True)
        self.assertEqual(both.count("--disable-gpu"), 1)

    def test_devtools_port_only_when_numeric(self) -> None:
        self.assertIn("--remote-debugging-port=9222", chromium_flags({}, {"LLM_EXTRACTOR_DEVTOOLS_PORT": "9222"}, "win32"))
        self.assertEqual(chromium_flags({}, {"LLM_EXTRACTOR_DEVTOOLS_PORT": "x; rm"}, "win32"), [])

    def test_page_accessibility_off_on_macos_unless_requested(self) -> None:
        flag = "--disable-renderer-accessibility"
        self.assertIn(flag, chromium_flags({}, {}, "darwin"))
        self.assertNotIn(flag, chromium_flags({}, {}, "win32"))
        self.assertNotIn(flag, chromium_flags({}, {"LLM_EXTRACTOR_WEB_ACCESSIBILITY": "1"}, "darwin"))
        self.assertNotIn(flag, chromium_flags({"ui": {"web_accessibility": True}}, {}, "darwin"))


class FakeApi:
    def __init__(self) -> None:
        self.push = None

    def attach_events(self, push) -> None:
        self.push = push

    @expose()
    def add(self, a, b):
        return a + b

    @expose("failNicely")
    def fail_nicely(self):
        raise ServiceError("Kullanıcıya gösterilecek mesaj", code="nice")

    @expose("failBadly")
    def fail_badly(self):
        # Built at run time: tracebacks show source lines, and the point is that the
        # runtime message (which can hold patient data) never reaches the log.
        raise ValueError("hasta: " + "".join(["Ah", "met"]))

    @expose(kind="job")
    def work(self, steps, progress=None, cancelled=None):
        for step in range(steps):
            progress(step, steps)
        return "done"

    @expose(kind="job")
    def wait_for_stop(self, progress=None, cancelled=None):
        deadline = time.monotonic() + 5
        while not cancelled():
            if time.monotonic() > deadline:
                return "never stopped"
            time.sleep(0.01)
        return "stopped"


class BridgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = get_qcoreapplication()
        self.bridge = Bridge(FakeApi())
        self.replies: dict[str, dict] = {}
        self.events: list = []
        self.bridge.reply.connect(lambda rid, payload: self.replies.__setitem__(rid, json.loads(payload)))
        self.bridge.event.connect(lambda name, payload: self.events.append((name, json.loads(payload))))

    def tearDown(self) -> None:
        self.bridge.shutdown()

    def wait_for(self, request_id: str) -> dict:
        deadline = time.monotonic() + 5
        while request_id not in self.replies and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.01)
        self.app.processEvents()
        return self.replies[request_id]

    def test_service_errors_are_the_bridge_errors(self) -> None:
        self.assertIs(ApiError, ServiceError)

    def test_call_returns_result(self) -> None:
        self.bridge.call("r1", "add", "[2, 3]")
        self.assertEqual(self.wait_for("r1"), {"ok": True, "result": 5})

    def test_first_call_reports_the_page_connected_once(self) -> None:
        connected: list[bool] = []
        self.bridge.connected.connect(lambda: connected.append(True))
        self.bridge.call("c1", "add", "[1, 1]")
        self.bridge.call("c2", "nope", "[]")
        self.wait_for("c1")
        self.wait_for("c2")
        self.assertEqual(connected, [True])

    def test_user_errors_keep_message_and_code(self) -> None:
        self.bridge.call("r2", "failNicely", "[]")
        reply = self.wait_for("r2")
        self.assertFalse(reply["ok"])
        self.assertEqual(reply["error"], {"message": "Kullanıcıya gösterilecek mesaj", "code": "nice"})

    def test_unexpected_errors_are_not_logged_with_their_message(self) -> None:
        with self.assertLogs(level="ERROR") as logs:
            self.bridge.call("r3", "failBadly", "[]")
            reply = self.wait_for("r3")
        self.assertFalse(reply["ok"])
        self.assertNotIn("Ahmet", "\n".join(logs.output))

    def test_unknown_method_and_bad_arguments(self) -> None:
        self.bridge.call("r4", "nope", "[]")
        self.assertEqual(self.wait_for("r4")["error"]["code"], "unknown_method")
        self.bridge.call("r5", "add", "{}")
        self.assertEqual(self.wait_for("r5")["error"]["code"], "bad_request")

    def test_jobs_report_progress_before_the_answer(self) -> None:
        self.bridge.call("r6", "work", "[3]")
        self.assertEqual(self.wait_for("r6")["result"], "done")
        progress = [payload for name, payload in self.events if name == "progress"]
        self.assertEqual([item["values"] for item in progress], [[0, 3], [1, 3], [2, 3]])
        self.assertTrue(all(item["id"] == "r6" for item in progress))

    def test_a_job_sees_the_page_cancel_it(self) -> None:
        self.bridge.call("r7", "wait_for_stop", "[]")
        time.sleep(0.05)
        self.bridge.cancel("r7")
        self.assertEqual(self.wait_for("r7")["result"], "stopped")


class ContractTests(unittest.TestCase):
    def test_every_desktop_call_in_api_js_exists_in_python(self) -> None:
        from webshell.api import WebApi

        source = (REPO / "webui" / "js" / "api.js").read_text(encoding="utf-8")
        called = set(re.findall(r'call\("([A-Za-z]+)"', source))
        exposed = set(exposed_methods(WebApi.__new__(WebApi)))
        self.assertTrue(called)
        self.assertEqual(called - exposed, set())


if __name__ == "__main__":
    unittest.main()

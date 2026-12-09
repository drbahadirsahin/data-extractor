import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from gui.app import fallback_message, plan_web_start
from webshell.health import CLASSIC_AFTER_FAILURES, STATE_FILE, StartupWatchdog, WebUiHealth


class WebUiHealthTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def health(self, version: str = "1.0") -> WebUiHealth:
        return WebUiHealth(self.home, version)

    def crash_during_start(self, version: str = "1.0") -> None:
        """A start that took the whole app down: marked, never cleared."""
        health = self.health(version)
        health.plan()
        health.starting()

    def test_first_start_uses_the_web_interface_with_gpu(self) -> None:
        plan = self.health().plan()
        self.assertTrue(plan.use_web)
        self.assertFalse(plan.software_rendering)

    def test_a_start_that_reached_the_page_leaves_nothing_behind(self) -> None:
        health = self.health()
        health.plan()
        health.starting()
        health.ready()
        state = json.loads((self.home / STATE_FILE).read_text(encoding="utf-8"))
        self.assertFalse(state["starting"])
        self.assertEqual(state["failures"], 0)
        self.assertTrue(self.health().plan().use_web)

    def test_a_crash_during_start_turns_gpu_off_next_time(self) -> None:
        self.crash_during_start()
        plan = self.health().plan()
        self.assertTrue(plan.use_web)
        self.assertTrue(plan.software_rendering)

    def test_second_failure_opens_the_classic_window_directly(self) -> None:
        self.crash_during_start()
        self.crash_during_start()
        plan = self.health().plan()
        self.assertFalse(plan.use_web)
        self.assertIn("did not finish", plan.reason)
        # It stays that way on later starts of the same version.
        self.assertFalse(self.health().plan().use_web)

    def test_reported_failures_count_like_crashes(self) -> None:
        health = self.health()
        health.plan()
        health.starting()
        health.failed("the page could not be loaded")
        self.assertTrue(health.will_retry_web())
        health = self.health()
        self.assertTrue(health.plan().software_rendering)
        health.starting()
        health.failed("the page could not be loaded")
        self.assertFalse(health.will_retry_web())
        self.assertEqual(self.health().plan().reason, "the page could not be loaded")

    def test_an_update_tries_the_web_interface_again_without_gpu(self) -> None:
        for _ in range(CLASSIC_AFTER_FAILURES):
            self.crash_during_start("1.0")
        plan = self.health("1.1").plan()
        self.assertTrue(plan.use_web)
        self.assertTrue(plan.software_rendering)

    def test_working_without_gpu_keeps_gpu_off(self) -> None:
        self.crash_during_start()
        health = self.health()
        health.plan()
        health.starting()
        health.ready()
        plan = self.health().plan()
        self.assertTrue(plan.use_web)
        self.assertTrue(plan.software_rendering)

    def test_quitting_while_the_page_loads_is_not_a_failure(self) -> None:
        health = self.health()
        health.plan()
        health.starting()
        health.closed()
        plan = self.health().plan()
        self.assertTrue(plan.use_web)
        self.assertFalse(plan.software_rendering)

    def test_unreadable_state_is_ignored(self) -> None:
        (self.home / STATE_FILE).write_text("{not json", encoding="utf-8")
        self.assertTrue(self.health().plan().use_web)
        (self.home / STATE_FILE).write_text("[1, 2]", encoding="utf-8")
        self.assertTrue(self.health().plan().use_web)

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), "needs POSIX permissions")
    def test_a_read_only_data_folder_does_not_stop_the_app(self) -> None:
        os.chmod(self.home, 0o500)
        try:
            health = self.health()
            self.assertTrue(health.plan().use_web)
            health.starting()
            health.failed("x")
        finally:
            os.chmod(self.home, 0o700)


class PlanWebStartTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        for _ in range(CLASSIC_AFTER_FAILURES):
            health = WebUiHealth(self.home, "1.0")
            health.plan()
            health.starting()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_repeated_failures_open_the_classic_window(self) -> None:
        self.assertEqual(plan_web_start(WebUiHealth(self.home, "1.0"), ["main.py"]), ("clinical", True))

    def test_web_ui_switch_still_tries_the_web_interface(self) -> None:
        self.assertEqual(plan_web_start(WebUiHealth(self.home, "1.0"), ["main.py", "--web-ui"]), ("web", True))

    def test_message_says_what_happens_next(self) -> None:
        title, body = fallback_message("tr", will_retry=True)
        self.assertEqual(title, "Klasik arayüz açıldı")
        self.assertIn("yeniden denenecek", body)
        self.assertIn("güncellenene kadar", fallback_message("tr", will_retry=False)[1])
        self.assertIn("tried again", fallback_message("en", will_retry=True)[1])
        self.assertEqual(fallback_message("de", will_retry=True)[0], "Klasik arayüz açıldı")


class FakeClock:
    def __init__(self) -> None:
        self.pending: list[tuple[int, object]] = []

    def schedule(self, ms: int, fn) -> None:
        self.pending.append((ms, fn))

    def run(self, ms: int) -> None:
        """Fire every timer scheduled for ``ms``."""
        for delay, fn in list(self.pending):
            if delay == ms:
                self.pending.remove((delay, fn))
                fn()


class StartupWatchdogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = FakeClock()
        self.events: list = []
        self.watchdog = StartupWatchdog(
            self.clock.schedule,
            on_ready=lambda: self.events.append("ready"),
            on_failure=lambda reason: self.events.append(("failed", reason)),
            on_reload=lambda: self.events.append("reload"),
            load_timeout_ms=100,
            scripts_timeout_ms=10,
        )
        self.watchdog.start()

    def failures(self) -> list:
        return [event for event in self.events if isinstance(event, tuple)]

    def test_page_that_loads_and_connects_is_ready(self) -> None:
        self.watchdog.load_finished(True)
        self.watchdog.page_connected()
        self.clock.run(10)
        self.clock.run(100)
        self.assertEqual(self.events, ["ready"])

    def test_page_may_connect_before_its_load_finishes(self) -> None:
        self.watchdog.page_connected()
        self.watchdog.load_finished(True)
        self.clock.run(10)
        self.clock.run(100)
        self.assertEqual(self.events, ["ready"])

    def test_page_that_does_not_load(self) -> None:
        self.watchdog.load_finished(False)
        self.assertEqual(self.failures(), [("failed", "the page could not be loaded")])

    def test_page_that_never_loads(self) -> None:
        self.clock.run(100)
        self.assertEqual(len(self.failures()), 1)
        self.assertIn("did not load", self.failures()[0][1])

    def test_page_whose_scripts_never_start(self) -> None:
        self.watchdog.load_finished(True)
        self.clock.run(10)
        self.assertEqual(len(self.failures()), 1)
        self.assertIn("scripts did not start", self.failures()[0][1])
        # The load timeout firing later does not report it again.
        self.clock.run(100)
        self.assertEqual(len(self.failures()), 1)

    def test_web_process_dying_during_start(self) -> None:
        self.watchdog.process_terminated(False, "CrashedTerminationStatus, exit code 11")
        self.assertEqual(len(self.failures()), 1)
        self.assertIn("exit code 11", self.failures()[0][1])

    def test_web_process_dying_later_reloads_then_gives_up(self) -> None:
        self.watchdog.load_finished(True)
        self.watchdog.page_connected()
        self.watchdog.process_terminated(False, "killed")
        self.watchdog.process_terminated(False, "killed")
        self.assertEqual(self.events, ["ready", "reload", "reload"])
        self.watchdog.process_terminated(False, "killed")
        self.assertEqual(self.failures(), [("failed", "the web process stopped 3 times (killed)")])

    def test_normal_ends_and_closing_are_not_failures(self) -> None:
        self.watchdog.process_terminated(True, "NormalTerminationStatus, exit code 0")
        self.watchdog.stop()
        self.watchdog.process_terminated(False, "killed")
        self.watchdog.load_finished(False)
        self.clock.run(100)
        self.assertEqual(self.events, [])


if __name__ == "__main__":
    unittest.main()

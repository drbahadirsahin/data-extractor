"""Self-update works when the app sits in a folder with Turkish letters or an apostrophe.

Windows user folders are named after the account (C:\\Users\\Gülşen\\...). Windows PowerShell
5.1 reads a script without a byte order mark in the system code page, and cmd.exe reads a
batch file in the console code page, so a path written into them as UTF-8 comes out garbled
and the update cannot find the app. The last test applies a real update on Windows (CI runs
it on the Windows build) in such a folder.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path, PureWindowsPath
from unittest.mock import patch

from updater import (
    WINDOWS_APP_ROOT_ENV,
    build_windows_update_launcher_script,
    powershell_literal,
    windows_update_environment,
    windows_update_launcher_command,
    write_windows_update_files,
)

TURKISH_FOLDER = "Kullanıcı Gülşen O'Brien İĞÜŞÖÇ ığüşöç"


class UpdateScriptTextTests(unittest.TestCase):
    def test_the_launcher_holds_no_paths_and_only_ascii(self) -> None:
        script = build_windows_update_launcher_script()
        script.encode("ascii")
        self.assertIn('set "PS_SCRIPT=%~dp0apply_update.ps1"', script)
        self.assertIn(f'set "APP_ROOT=%{WINDOWS_APP_ROOT_ENV}%"', script)
        self.assertNotIn(":\\", script.replace("%SystemRoot%\\", ""))

    def test_powershell_strings_are_taken_as_written(self) -> None:
        self.assertEqual(powershell_literal("C:\\Users\\Gülşen\\O'Brien $HOME `n"), "'C:\\Users\\Gülşen\\O''Brien $HOME `n'")

    def test_the_script_is_utf8_with_a_byte_order_mark_and_keeps_the_path(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            downloads = Path(temp) / "İndirilenler"
            downloads.mkdir()
            app_root = PureWindowsPath("C:/Users") / TURKISH_FOLDER / "LLMExtractor-1.0-windows-x64"
            script, launcher = write_windows_update_files(
                archive_path=downloads / "update.zip",
                app_root=app_root,
                executable=app_root / "LLMExtractor.exe",
                parent_pid=1,
            )
            raw = script.read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            self.assertIn(powershell_literal(str(app_root)), raw.decode("utf-8-sig"))
            launcher.read_bytes().decode("ascii")
            self.assertEqual((script.parent, launcher.parent), (downloads, downloads))

    def test_the_app_folder_reaches_the_launcher_through_the_environment(self) -> None:
        env = windows_update_environment(PureWindowsPath("C:/Users") / TURKISH_FOLDER)
        self.assertEqual(env[WINDOWS_APP_ROOT_ENV], str(PureWindowsPath("C:/Users") / TURKISH_FOLDER))
        self.assertIn("PATH", {key.upper() for key in env})

    def test_powershell_7s_module_path_is_not_handed_on(self) -> None:
        with patch.dict(os.environ, {"PSModulePath": r"C:\Program Files\PowerShell\7\Modules"}):
            env = windows_update_environment(PureWindowsPath("C:/App"))
        self.assertNotIn("PSMODULEPATH", {key.upper() for key in env})

    def test_the_exit_code_is_logged(self) -> None:
        # "... %EXIT_CODE%>> log" would take a one-digit code as a handle number.
        self.assertIn('>> "%LOG%" echo %DATE% %TIME% PowerShell exited with %EXIT_CODE%', build_windows_update_launcher_script())


@unittest.skipUnless(os.name == "nt", "applies a real update with cmd.exe and Windows PowerShell")
class WindowsUpdateInTurkishFolderTests(unittest.TestCase):
    """The real update script, run as the app runs it; the user's temp folder is the test's own."""

    DATA = ".llm_extractor_data"

    def setUp(self) -> None:
        self.temp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.temp, True)
        self.tool = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "hostname.exe"
        self.app_root = self.temp / TURKISH_FOLDER / "LLMExtractor-1.0-windows-x64"
        self.backup = self.app_root.with_name(self.app_root.name + ".old")
        (self.app_root / self.DATA).mkdir(parents=True)
        shutil.copy2(self.tool, self.app_root / "LLMExtractor.exe")
        (self.app_root / ".llm_extractor_portable").write_text("portable\n", encoding="utf-8")
        (self.app_root / "old.txt").write_text("eski", encoding="utf-8")
        (self.app_root / self.DATA / "keep.txt").write_text("hasta verisi ığüşöç", encoding="utf-8")
        self.downloads = self.temp / "İndirilenler ğüş"
        self.downloads.mkdir()
        self.archive = self.downloads / "update.zip"
        self.user_temp = self.temp / "Geçici ğüş"
        self.user_temp.mkdir()

    def make_update(self, *, with_app: bool = True) -> None:
        with zipfile.ZipFile(self.archive, "w") as bundle:
            if with_app:
                bundle.write(self.tool, "LLMExtractor-1.1-windows-x64/LLMExtractor.exe")
            bundle.writestr("LLMExtractor-1.1-windows-x64/.llm_extractor_portable", "portable\n")
            bundle.writestr("LLMExtractor-1.1-windows-x64/new.txt", "yeni")

    def run_update(self) -> subprocess.CompletedProcess:
        finished = subprocess.Popen(["cmd.exe", "/d", "/c", "exit 0"])
        finished.wait()  # stands in for the app, which has quit by the time the update applies
        _script, launcher = write_windows_update_files(
            archive_path=self.archive,
            app_root=self.app_root,
            executable=self.app_root / "LLMExtractor.exe",
            parent_pid=finished.pid,
        )
        env = windows_update_environment(self.app_root)
        env["TEMP"] = env["TMP"] = str(self.user_temp)
        return subprocess.run(
            windows_update_launcher_command(launcher),
            env=env,
            cwd=tempfile.gettempdir(),
            capture_output=True,
            timeout=300,
        )

    def logs(self) -> str:
        return "\n".join(
            f"--- {path.name}\n{path.read_text(encoding='utf-8', errors='replace')}"
            for path in (self.downloads / "apply_update_launcher.log", self.downloads / "apply_update.log")
            if path.exists()
        )

    def assert_data_intact(self) -> None:
        self.assertEqual((self.app_root / self.DATA / "keep.txt").read_text(encoding="utf-8"), "hasta verisi ığüşöç", self.logs())

    def assert_no_copies_left_in_temp(self) -> None:
        left = [str(path.relative_to(self.user_temp)) for path in self.user_temp.rglob("*") if path.name in ("keep.txt", "LLMExtractor.exe", self.DATA)]
        self.assertEqual(left, [], self.logs())

    def assert_previous_version_in_place(self) -> None:
        self.assertTrue((self.app_root / "old.txt").exists(), self.logs())
        self.assertFalse((self.app_root / "new.txt").exists(), self.logs())
        self.assert_data_intact()
        self.assert_no_copies_left_in_temp()

    def test_an_update_replaces_the_app_and_keeps_its_data(self) -> None:
        self.make_update()
        done = self.run_update()
        logs = self.logs()
        self.assertEqual(done.returncode, 0, logs)
        self.assertEqual((self.app_root / "new.txt").read_text(encoding="utf-8"), "yeni", logs)
        self.assertFalse((self.app_root / "old.txt").exists(), logs)
        self.assert_data_intact()
        self.assertTrue((self.app_root / self.DATA / "apply_update_launcher.log").exists(), logs)
        self.assertFalse(self.backup.exists(), logs)
        self.assert_no_copies_left_in_temp()

    def test_an_update_without_the_app_is_refused(self) -> None:
        self.make_update(with_app=False)
        done = self.run_update()
        self.assertNotEqual(done.returncode, 0, self.logs())
        self.assert_previous_version_in_place()
        self.assertFalse(self.backup.exists(), self.logs())

    def test_a_failure_before_anything_moved_leaves_an_earlier_backup_alone(self) -> None:
        (self.backup / self.DATA).mkdir(parents=True)
        (self.backup / self.DATA / "keep.txt").write_text("önceki", encoding="utf-8")
        self.archive.write_bytes(b"not a zip")
        done = self.run_update()
        self.assertNotEqual(done.returncode, 0, self.logs())
        self.assert_previous_version_in_place()
        self.assertEqual((self.backup / self.DATA / "keep.txt").read_text(encoding="utf-8"), "önceki", self.logs())

    def test_an_earlier_backup_holding_data_is_kept_not_deleted(self) -> None:
        (self.backup / self.DATA).mkdir(parents=True)
        (self.backup / self.DATA / "keep.txt").write_text("önceki", encoding="utf-8")
        self.make_update()
        done = self.run_update()
        self.assertEqual(done.returncode, 0, self.logs())
        self.assert_data_intact()
        kept = [path for path in self.app_root.parent.iterdir() if path.name.startswith(self.backup.name + "-")]
        self.assertEqual(len(kept), 1, self.logs())
        self.assertEqual((kept[0] / self.DATA / "keep.txt").read_text(encoding="utf-8"), "önceki")


if __name__ == "__main__":
    unittest.main()

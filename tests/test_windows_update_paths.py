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
    def test_an_update_replaces_the_app_and_keeps_its_data(self) -> None:
        temp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, temp, True)
        tool = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "hostname.exe"

        app_root = temp / TURKISH_FOLDER / "LLMExtractor-1.0-windows-x64"
        (app_root / ".llm_extractor_data").mkdir(parents=True)
        shutil.copy2(tool, app_root / "LLMExtractor.exe")
        (app_root / ".llm_extractor_portable").write_text("portable\n", encoding="utf-8")
        (app_root / "old.txt").write_text("eski", encoding="utf-8")
        (app_root / ".llm_extractor_data" / "keep.txt").write_text("hasta verisi ığüşöç", encoding="utf-8")

        downloads = temp / "İndirilenler ğüş"
        downloads.mkdir()
        archive = downloads / "update.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.write(tool, "LLMExtractor-1.1-windows-x64/LLMExtractor.exe")
            bundle.writestr("LLMExtractor-1.1-windows-x64/.llm_extractor_portable", "portable\n")
            bundle.writestr("LLMExtractor-1.1-windows-x64/new.txt", "yeni")

        finished = subprocess.Popen(["cmd.exe", "/d", "/c", "exit 0"])
        finished.wait()  # stands in for the app, which has quit by the time the update applies
        _script, launcher = write_windows_update_files(
            archive_path=archive,
            app_root=app_root,
            executable=app_root / "LLMExtractor.exe",
            parent_pid=finished.pid,
        )
        done = subprocess.run(
            windows_update_launcher_command(launcher),
            env=windows_update_environment(app_root),
            cwd=tempfile.gettempdir(),
            capture_output=True,
            timeout=300,
        )

        logs = "\n".join(
            f"--- {path.name}\n{path.read_text(encoding='utf-8', errors='replace')}"
            for path in (downloads / "apply_update_launcher.log", downloads / "apply_update.log")
            if path.exists()
        )
        self.assertEqual(done.returncode, 0, logs)
        self.assertEqual((app_root / "new.txt").read_text(encoding="utf-8"), "yeni", logs)
        self.assertFalse((app_root / "old.txt").exists(), logs)
        self.assertEqual((app_root / ".llm_extractor_data" / "keep.txt").read_text(encoding="utf-8"), "hasta verisi ığüşöç")
        self.assertTrue((app_root / ".llm_extractor_data" / "apply_update_launcher.log").exists(), logs)
        self.assertFalse(app_root.with_name(app_root.name + ".old").exists(), logs)


if __name__ == "__main__":
    unittest.main()

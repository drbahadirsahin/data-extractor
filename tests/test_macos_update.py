"""A real macOS (posix) self-update: the app is replaced, its data never leaves the app's folder.

The portable data folder (records, unsent changes, the REDCap token) sits inside the app
folder, so the update has to carry it from the old version to the new one. These tests run
the update script the app writes, in a folder with Turkish letters and an apostrophe, and
break it at each step to check the previous version comes back with its data. ``open`` is
replaced by a stand-in that only notes what it was asked to open, and ``mv`` by one that
notes every move and can be told to fail.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

from updater import write_posix_update_script

FOLDER = "Kullanıcı Gülşen O'Brien ığüşöç"
DATA = ".llm_extractor_data"
BUNDLE_EXE = "LLMExtractor.app/Contents/MacOS/LLMExtractor"

FAKE_OPEN = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_LOG_DIR/open.txt"
"""
# Notes each move; fails one whose source path contains $FAIL_MOVE_FROM.
FAKE_MV = """#!/bin/sh
printf '%s -> %s\\n' "$1" "$2" >> "$FAKE_LOG_DIR/mv.txt"
if [ -n "${FAIL_MOVE_FROM:-}" ]; then
  case "$1" in
    *"$FAIL_MOVE_FROM"*) echo "mv: refusing (test)" >&2; exit 1 ;;
  esac
fi
exec /bin/mv "$@"
"""


@unittest.skipUnless(os.name == "posix" and shutil.which("unzip"), "runs the posix update script")
class PosixUpdateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.temp, True)
        self.parent = self.temp / FOLDER
        self.app_root = self.parent / "LLMExtractor-1.0-macos-arm64"
        self.backup = self.parent / "LLMExtractor-1.0-macos-arm64.old"
        self.fakes = self.temp / "fake bin"
        self.fakes.mkdir()
        for name, body in (("open", FAKE_OPEN), ("mv", FAKE_MV)):
            path = self.fakes / name
            path.write_text(body, encoding="utf-8")
            path.chmod(0o755)

        executable = self.app_root / BUNDLE_EXE
        executable.parent.mkdir(parents=True)
        executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        executable.chmod(0o755)
        (self.app_root / ".llm_extractor_portable").write_text("portable\n", encoding="utf-8")
        (self.app_root / "old.txt").write_text("eski", encoding="utf-8")
        project = self.app_root / DATA / "projects" / "900"
        project.mkdir(parents=True)
        (self.app_root / DATA / "secrets.json").write_text('{"token": "test"}', encoding="utf-8")
        (project / "data_entry.sqlite3").write_bytes(b"gonderilmemis degisiklikler")

        self.downloads = self.temp / "İndirilenler ğüş"
        self.downloads.mkdir()
        self.archive = self.downloads / "update.zip"

    def make_update(self, *, with_app: bool = True) -> None:
        with zipfile.ZipFile(self.archive, "w") as bundle:
            if with_app:
                info = zipfile.ZipInfo(f"LLMExtractor-1.1-macos-arm64/{BUNDLE_EXE}")
                info.external_attr = (stat.S_IFREG | 0o755) << 16
                bundle.writestr(info, "#!/bin/sh\nexit 0\n")
            bundle.writestr("LLMExtractor-1.1-macos-arm64/.llm_extractor_portable", "portable\n")
            bundle.writestr("LLMExtractor-1.1-macos-arm64/new.txt", "yeni")

    def run_update(self, **env_extra: str) -> subprocess.CompletedProcess:
        finished = subprocess.Popen(["/bin/sh", "-c", "exit 0"])
        finished.wait()  # stands in for the app, which has quit by the time the update applies
        script = write_posix_update_script(
            archive_path=self.archive,
            app_root=self.app_root,
            executable=self.app_root / BUNDLE_EXE,
            parent_pid=finished.pid,
        )
        env = {
            "PATH": f"{self.fakes}:/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": str(self.temp),
            "TMPDIR": str(self.temp),
            "FAKE_LOG_DIR": str(self.temp),
            **env_extra,
        }
        return subprocess.run(["/bin/sh", str(script)], env=env, capture_output=True, timeout=120)

    def log(self) -> str:
        path = self.downloads / "apply_update.log"
        return path.read_text(encoding="utf-8", errors="replace") if path.exists() else "(no log)"

    def opened(self) -> list[str]:
        path = self.temp / "open.txt"
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def moves(self) -> list[str]:
        path = self.temp / "mv.txt"
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def assert_data_intact(self) -> None:
        log = self.log()
        self.assertEqual((self.app_root / DATA / "secrets.json").read_text(encoding="utf-8"), '{"token": "test"}', log)
        self.assertEqual((self.app_root / DATA / "projects" / "900" / "data_entry.sqlite3").read_bytes(), b"gonderilmemis degisiklikler", log)

    def assert_data_stayed_beside_the_app(self) -> None:
        for move in self.moves():
            source, _, target = move.partition(" -> ")
            if DATA in source or DATA in target:
                self.assertTrue(source.startswith(str(self.parent)) and target.startswith(str(self.parent)), move)

    def assert_previous_version_back(self) -> None:
        log = self.log()
        self.assertTrue((self.app_root / "old.txt").exists(), log)
        self.assertFalse((self.app_root / "new.txt").exists(), log)
        self.assertFalse(self.backup.exists(), log)
        self.assert_data_intact()
        self.assertEqual(self.opened(), [f"-n {self.app_root / 'LLMExtractor.app'}"], log)

    def test_an_update_replaces_the_app_and_keeps_its_data(self) -> None:
        self.make_update()
        done = self.run_update()
        log = self.log()
        self.assertEqual(done.returncode, 0, log)
        self.assertEqual((self.app_root / "new.txt").read_text(encoding="utf-8"), "yeni", log)
        self.assertFalse((self.app_root / "old.txt").exists(), log)
        self.assertFalse(self.backup.exists(), log)
        self.assert_data_intact()
        self.assert_data_stayed_beside_the_app()
        self.assertEqual(self.opened(), [f"-n {self.app_root / 'LLMExtractor.app'}"], log)
        self.assertIn("Update installed", (self.app_root / DATA / "apply_update.log").read_text(encoding="utf-8"))
        self.assertEqual([p.name for p in self.temp.glob("llm_extractor_update.*")], [], "unpacked copy left behind")

    def test_a_failed_install_brings_the_previous_version_back(self) -> None:
        self.make_update()
        done = self.run_update(FAIL_MOVE_FROM="llm_extractor_update.")
        self.assertNotEqual(done.returncode, 0, self.log())
        self.assert_previous_version_back()
        self.assertIn("restored", (self.app_root / DATA / "apply_update.log").read_text(encoding="utf-8"))

    def test_a_failed_data_move_brings_the_previous_version_back(self) -> None:
        self.make_update()
        done = self.run_update(FAIL_MOVE_FROM=f".old/{DATA}")
        self.assertNotEqual(done.returncode, 0, self.log())
        self.assert_previous_version_back()

    def test_a_broken_download_changes_nothing(self) -> None:
        self.archive.write_bytes(b"not a zip")
        done = self.run_update()
        self.assertNotEqual(done.returncode, 0, self.log())
        self.assert_previous_version_back()
        self.assertEqual(self.moves(), [])

    def test_an_update_without_the_app_is_refused(self) -> None:
        self.make_update(with_app=False)
        done = self.run_update()
        self.assertNotEqual(done.returncode, 0, self.log())
        self.assert_previous_version_back()
        self.assertEqual(self.moves(), [])

    def test_a_failure_before_anything_moved_leaves_an_earlier_backup_alone(self) -> None:
        # An earlier backup is not this update's: a failure must not swap it in over the app.
        (self.backup / DATA).mkdir(parents=True)
        (self.backup / DATA / "secrets.json").write_text('{"token": "earlier"}', encoding="utf-8")
        self.archive.write_bytes(b"not a zip")
        done = self.run_update()
        self.assertNotEqual(done.returncode, 0, self.log())
        self.assertTrue((self.app_root / "old.txt").exists(), self.log())
        self.assert_data_intact()
        self.assertEqual((self.backup / DATA / "secrets.json").read_text(encoding="utf-8"), '{"token": "earlier"}')
        self.assertEqual(self.moves(), [])

    def test_an_earlier_backup_holding_data_is_kept_not_deleted(self) -> None:
        # Left by an update that was cut off (power loss) after moving the old version aside.
        (self.backup / DATA).mkdir(parents=True)
        (self.backup / DATA / "secrets.json").write_text('{"token": "earlier"}', encoding="utf-8")
        self.make_update()
        done = self.run_update()
        self.assertEqual(done.returncode, 0, self.log())
        kept = [path for path in self.parent.iterdir() if path.name.startswith(self.backup.name + "-")]
        self.assertEqual(len(kept), 1, self.log())
        self.assertEqual((kept[0] / DATA / "secrets.json").read_text(encoding="utf-8"), '{"token": "earlier"}')
        self.assert_data_intact()


if __name__ == "__main__":
    unittest.main()

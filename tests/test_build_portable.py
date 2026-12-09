"""The portable package keeps symlinks, as macOS Qt frameworks (QtWebEngine) need them."""

import importlib.util
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "build_portable.py"
spec = importlib.util.spec_from_file_location("build_portable", SCRIPT)
build_portable = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build_portable)


@unittest.skipIf(os.name == "nt", "symlinks need extra rights on Windows; the Windows build has none")
class PackageSymlinkTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        app = self.root / "src" / "Demo.app" / "Contents"
        versions = app / "Frameworks" / "Core.framework" / "Versions"
        (versions / "A" / "Helpers").mkdir(parents=True)
        (versions / "A" / "Core").write_bytes(b"binary")
        helper = versions / "A" / "Helpers" / "helper"
        helper.write_text("#!/bin/sh\n", encoding="utf-8")
        helper.chmod(0o755)
        (versions / "Current").symlink_to("A")
        (versions.parent / "Helpers").symlink_to("Versions/Current/Helpers")
        (app / "Frameworks" / "Core").symlink_to("Core.framework/Versions/A/Core")
        self.app = app.parent

    def test_copies_and_archives_keep_symlinks(self) -> None:
        package = self.root / "package"
        package.mkdir()
        shutil.copytree(self.app, package / self.app.name, symlinks=True)
        build_portable.copy_directory_contents(self.root / "src", self.root / "flat")
        for copied in (package / self.app.name, self.root / "flat" / self.app.name):
            framework = copied / "Contents" / "Frameworks" / "Core.framework"
            self.assertTrue((framework / "Helpers").is_symlink(), copied)
            self.assertEqual(os.readlink(framework / "Versions" / "Current"), "A")

        archive = self.root / "package.zip"
        build_portable.zip_directory(package, archive)
        with zipfile.ZipFile(archive) as opened:
            entries = {info.filename: info for info in opened.infolist()}
            link = entries["package/Demo.app/Contents/Frameworks/Core.framework/Helpers"]
            self.assertTrue(stat.S_ISLNK(link.external_attr >> 16))
            self.assertEqual(opened.read(link), b"Versions/Current/Helpers")
            # Nothing is stored twice through a linked folder.
            self.assertFalse([name for name in entries if "/Core.framework/Helpers/" in name or "/Versions/Current/" in name])
            helper = entries["package/Demo.app/Contents/Frameworks/Core.framework/Versions/A/Helpers/helper"]
            self.assertTrue((helper.external_attr >> 16) & stat.S_IXUSR)

        if shutil.which("unzip"):
            out = self.root / "out"
            subprocess.run(["unzip", "-q", str(archive), "-d", str(out)], check=True)
            framework = out / "package" / "Demo.app" / "Contents" / "Frameworks" / "Core.framework"
            self.assertTrue((framework / "Helpers").is_symlink())
            self.assertTrue(os.access(framework / "Helpers" / "helper", os.X_OK))


if __name__ == "__main__":
    unittest.main()

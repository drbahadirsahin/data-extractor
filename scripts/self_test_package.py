"""Unpack a built portable package the way the updater does and run its ``--self-test``.

The release workflow runs this on every platform right after packaging, so a package whose
new interface cannot open (missing web engine helper, broken framework links, a page that
does not start) fails the build instead of reaching users. By hand:

    python scripts/self_test_package.py --dist-dir dist --out self-test

Writes ``result.json``, ``result.png`` (what the window showed), ``result.log`` and
``output.txt`` to ``--out`` and exits non-zero when the packaged app did not pass.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

TIMEOUT_SECONDS = 240
# Unpacked under a folder named like a Turkish user's (C:\\Users\\Gülşen\\...), so a package
# that cannot start from such a path fails here rather than on users' computers.
UNPACK_FOLDER = "Kullanıcı Gülşen İĞÜŞÖÇ ığüşöç"


def powershell_literal(value: object) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def find_archive(dist_dir: Path) -> Path:
    archives = sorted(dist_dir.glob("LLMExtractor-*.zip"))
    if len(archives) != 1:
        raise SystemExit(f"Expected one LLMExtractor-*.zip in {dist_dir}, found {len(archives)}")
    return archives[0]


def unpack(archive: Path, target: Path) -> None:
    """As updater.py does on each platform (macOS: unzip, which keeps framework symlinks)."""
    if sys.platform == "darwin":
        subprocess.run(["unzip", "-q", str(archive), "-d", str(target)], check=True)
    elif os.name == "nt":
        # Windows PowerShell, as the updater's launcher uses. Started from PowerShell 7 (as
        # in CI), it would inherit PowerShell 7's module path and load an Expand-Archive that
        # does not work on Windows PowerShell; users' updates start from the app, not from
        # PowerShell 7, so the variable is dropped here only.
        powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        env = {key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"}
        subprocess.run(
            [
                str(powershell),
                "-NoProfile",
                "-Command",
                f"Expand-Archive -LiteralPath {powershell_literal(archive)} -DestinationPath {powershell_literal(target)} -Force",
            ],
            check=True,
            env=env,
        )
    else:
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(target)


def find_executable(root: Path) -> Path:
    if sys.platform == "darwin":
        pattern = "*/LLMExtractor.app/Contents/MacOS/LLMExtractor"
    elif os.name == "nt":
        pattern = "*/LLMExtractor.exe"
    else:
        pattern = "*/LLMExtractor"
    found = sorted(root.glob(pattern))
    if not found:
        raise SystemExit(f"No packaged executable matching {pattern} in {root}")
    return found[0]


def run_self_test(executable: Path, out_dir: Path) -> tuple[int | None, dict | None]:
    result_file = out_dir / "result.json"
    result_file.unlink(missing_ok=True)
    env = dict(os.environ)
    env.pop("LLM_EXTRACTOR_HOME", None)  # the self-test makes its own throwaway data folder
    try:
        completed = subprocess.run(
            [str(executable), "--self-test", str(result_file)],
            env=env,
            timeout=TIMEOUT_SECONDS,
            capture_output=True,
            text=True,
            errors="replace",
        )
        exit_code: int | None = completed.returncode
        output = (completed.stdout or "") + (completed.stderr or "")
    except subprocess.TimeoutExpired as exc:
        exit_code = None
        output = f"Timed out after {TIMEOUT_SECONDS} s\n{exc.stdout or ''}{exc.stderr or ''}"
    (out_dir / "output.txt").write_text(output if isinstance(output, str) else str(output), encoding="utf-8")
    try:
        result = json.loads(result_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        result = None
    return exit_code, result


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        # Windows CI pipes are cp1252; the paths printed here have Turkish letters.
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dist-dir", default="dist")
    parser.add_argument("--out", default="self-test")
    args = parser.parse_args()

    archive = find_archive(Path(args.dist_dir).resolve())
    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="llm_extractor_package_", ignore_cleanup_errors=True) as temp:
        target = Path(temp) / UNPACK_FOLDER
        target.mkdir()
        unpack(archive, target)
        executable = find_executable(target)
        print(f"Self-testing {archive.name}: {executable.relative_to(temp)}")
        exit_code, result = run_self_test(executable, out_dir)

    print(f"Exit code: {exit_code if exit_code is not None else 'timeout'}")
    print(json.dumps(result, ensure_ascii=False, indent=2) if result else "No result was written (the app ended before it could report).")
    if exit_code == 0 and result and result.get("ok") is True:
        print("Self-test passed.")
        return 0
    output_tail = (out_dir / "output.txt").read_text(encoding="utf-8")[-3000:]
    if output_tail.strip():
        print("--- app output (last lines) ---")
        print(output_tail)
    print("Self-test FAILED: the packaged app could not open its new interface.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Build the desktop directory and, on request, release assets from a clean Git checkout."""

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import sysconfig
import tomllib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from notices import collect_notices

ROOT = Path(__file__).resolve().parents[1]
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


def run(*args, **kwargs):
    subprocess.run(args, cwd=ROOT, check=True, **kwargs)


def build_application(output):
    bundle = output / "DMM Monitor"
    # PyInstaller would otherwise clear an existing directory, including any user files.
    if bundle.exists():
        raise SystemExit(f"{bundle} already exists. Choose a fresh -OutputDirectory.")
    windows = Path(os.environ["SystemRoot"])
    python = Path(sys.base_prefix)
    paths = (Path(sys.executable).parent, python, python / "DLLs", windows / "System32", windows)
    run(
        sys.executable,
        "-m",
        "PyInstaller",
        "--clean",
        "--workpath",
        ROOT / "build/pyinstaller",
        "--distpath",
        output,
        ROOT / "tools/windows.spec",
        env={
            **os.environ,
            "PYTHONPATH": str(ROOT / "src"),
            "PATH": os.pathsep.join(map(str, paths)),
            "PYINSTALLER_CONFIG_DIR": str(ROOT / "build/pyinstaller-cache"),
        },
    )
    shutil.copyfile(ROOT / "LICENSE", bundle / "LICENSE")
    collect_notices(bundle)
    app = bundle / "DMM Monitor.exe"
    run(app, "--check-install", timeout=60)
    print(f"Verified {app}")
    return bundle


def make_assets(bundle):
    output = bundle.parent
    prefix = f"DMM-Monitor-{VERSION}"
    windows = output / f"{prefix}-windows-x64.zip"
    source = output / f"{prefix}-source.zip"
    wheel = output / f"dmm_monitor-{VERSION}-py3-none-any.whl"
    with ZipFile(windows, "x", ZIP_DEFLATED, compresslevel=9) as archive:
        for path in sorted(bundle.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(output))
    run("git", "archive", "--format=zip", f"--prefix={prefix}/", "-o", source, "HEAD")
    run(sys.executable, "-m", "pip", "wheel", ".", "--no-deps", "--wheel-dir", output)
    with (output / "SHA256SUMS.txt").open("x", encoding="ascii", newline="\n") as checksums:
        for path in (windows, source, wheel):
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            print(digest, path.name, sep="  ", file=checksums)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--release", action="store_true")
    args = parser.parse_args()
    output = (ROOT / args.output).resolve()
    if sysconfig.get_platform() != "win-amd64":
        raise SystemExit("Use 64-bit x86 Python on Windows.")
    if args.release:
        if output.exists() and any(output.iterdir()):
            raise SystemExit("Choose an empty release directory.")
        if subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT):
            raise SystemExit("Release builds require a clean Git checkout.")
    bundle = build_application(output)
    if args.release:
        make_assets(bundle)


if __name__ == "__main__":
    main()

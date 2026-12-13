"""Collect notices from this build's interpreter, wheels and verified upstream texts."""

import hashlib
import sys
from importlib.metadata import distribution
from pathlib import Path
from shutil import copyfile

_TOOLS = Path(__file__).resolve().parent
_QT = "6.11.2"
_VENDORED = {
    "GPL-3.0.txt": "8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903",
    "LGPL-3.0.txt": "da7eabb7bafdf7d3ae5e9f223aa5bdc1eece45ac569dc21b3b037520b4464768",
    "pyserial-3.5.txt": "f91cb9813de6a5b142b8f7f2dede630b5134160aedaeaf55f4d6a7e2593ca3f3",
    "Qt-6.11.2-attributions.txt": "634e03708ceb109233c3082e8beb32d945bcc098faab4d17d6a7f5b35b8ccfa2",
    "CPython-Windows-3.14.6.txt": "939d8e9fa591cbaff0d51e777edb4c1002045d2600ce43a1ae28530cecfc5b88",
}


def _copy_verified(name: str, target: Path) -> None:
    data = (_TOOLS / "licenses" / name).read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(data).hexdigest() != _VENDORED[name]:
        raise ValueError(f"Check the upstream notice and its SHA-256 digest for {name}")
    target.write_bytes(data)


def collect_notices(bundle: Path) -> None:
    """Include versioned notices in the Windows folder without accessing the network."""
    dest = bundle / "licenses"
    dest.mkdir(parents=True, exist_ok=True)
    versions = [f"CPython {sys.version.split()[0]}"]
    for package, expected in (("PySide6-Essentials", _QT), ("shiboken6", _QT), ("pyserial", "3.5")):
        version = distribution(package).version
        if version != expected:
            raise ValueError(f"Update the notices for {package} {version} before packaging")
        versions.append(f"{package} {version}")
    for name in ("GPL-3.0.txt", "LGPL-3.0.txt", "Qt-6.11.2-attributions.txt", "pyserial-3.5.txt"):
        _copy_verified(name, dest / name)

    python_license = Path(sys.base_prefix) / "LICENSE.txt"
    if python_license.is_file():
        copyfile(python_license, dest / "CPython.txt")
    else:
        # Some Windows CI installations omit the interpreter's license file.
        _copy_verified("CPython-Windows-3.14.6.txt", dest / "CPython.txt")
        versions.append("CPython notices from the Windows 3.14.6 distribution")

    for name, files in (
        ("PyVISA", {"LICENSE": "PyVISA.txt", "AUTHORS": "PyVISA-AUTHORS.txt"}),
        ("typing_extensions", {"LICENSE": "typing_extensions.txt"}),
        ("PyInstaller", {"COPYING.txt": "PyInstaller.txt"}),
    ):
        dist = distribution(name)
        versions.append(f"{name} {dist.version}")
        for source, output in files.items():
            path = next(
                (p for p in dist.files or () if str(p).endswith(f".dist-info/licenses/{source}")), None
            )
            if path is None:
                raise FileNotFoundError(f"Missing {source} in {name} {dist.version}")
            copyfile(dist.locate_file(path), dest / output)

    (dest / "versions.txt").write_text("\n".join(versions) + "\n", encoding="utf-8")
    copyfile(_TOOLS.parent / "THIRD_PARTY.md", bundle / "THIRD_PARTY.md")

"""Build the Windows desktop bundle using only the Qt components used by DMM Monitor."""

import os
import sys
import tomllib
from pathlib import Path

from PyInstaller.utils.hooks import copy_metadata
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
)

root = Path(SPECPATH).parent
package = root / "src" / "dmm_monitor"
icon = str(package / "assets" / "dmm.ico")
project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
version = project["version"]
numbers = (*map(int, version.split(".")), 0)
strings = {
    "FileDescription": project["description"],
    "FileVersion": version,
    "OriginalFilename": "DMM Monitor.exe",
    "ProductName": "DMM Monitor",
    "ProductVersion": version,
}
version_info = VSVersionInfo(
    ffi=FixedFileInfo(filevers=numbers, prodvers=numbers, OS=0x40004, fileType=1),
    kids=[
        StringFileInfo([StringTable("040904B0", [StringStruct(k, v) for k, v in strings.items()])]),
        VarFileInfo([VarStruct("Translation", [1033, 1200])]),
    ],
)

analysis = Analysis(
    [str(package / "__main__.py")],
    pathex=[str(root / "src")],
    datas=[(icon, "dmm_monitor/assets"), *copy_metadata("pyvisa")],
    hiddenimports=["pyvisa.ctwrapper.highlevel", "serial.tools.list_ports_windows"],
    excludes=["numpy"],
)

# Qt's general-purpose image and input plugins can pull in PDF, QML, OpenGL
# and the virtual keyboard even in a plain QWidget application.
qt_files = {
    "qt6core.dll", "qt6gui.dll", "qt6widgets.dll", "qt6network.dll",
    "pyside6.abi3.dll", "qtcore.pyd", "qtgui.pyd", "qtwidgets.pyd", "qtnetwork.pyd",
    "plugins/platforms/qwindows.dll", "plugins/platforms/qoffscreen.dll",
    "plugins/styles/qmodernwindowsstyle.dll", "plugins/imageformats/qico.dll",
}


def keep_binary(entry):
    target, source, kind = entry
    path = Path(target)
    if path.parts[0].lower() == "pyside6":
        if path.name.lower().startswith(("msvcp", "vcruntime")):
            return True
        return path.relative_to(path.parts[0]).as_posix().lower() in qt_files
    return True


binaries = [entry for entry in analysis.binaries if keep_binary(entry)]
# Avoid silently redistributing DLLs supplied by unrelated applications on PATH.
trusted = [Path(p).resolve() for p in (sys.prefix, sys.base_prefix, os.environ["SystemRoot"])]
for target, source, kind in binaries:
    if kind in {"BINARY", "EXTENSION"} and not any(Path(source).resolve().is_relative_to(p) for p in trusted):
        raise SystemExit(f"Unexpected binary source for {target}: {source}")

data = [item for item in analysis.datas if not item[0].endswith(".qm")]
pyz = PYZ(analysis.pure)
exe = EXE(
    pyz, analysis.scripts, [], exclude_binaries=True, name="DMM Monitor",
    console=False, upx=False, icon=icon, version=version_info,
)
COLLECT(exe, binaries, data, upx=False, name="DMM Monitor")

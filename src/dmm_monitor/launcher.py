"""Claim the Windows desktop before loading Qt or any instrument code."""

import argparse
import sys
from contextlib import contextmanager

from dmm_monitor import APP_NAME, __version__

# Stable across installation paths, upgrades and python -m dmm_monitor.
# Local scopes the object to the interactive Windows session.
_EVENT_NAME = r"Local\DMMMonitor.Desktop.Activate"
_ERROR_ALREADY_EXISTS = 183


@contextmanager
def desktop_activation():
    """Yield a nonblocking activation check, or None after signalling the owner."""
    if sys.platform != "win32":
        # The desktop's file lock and local API also work on other platforms.
        yield lambda: False
        return

    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateEventW
    create.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)
    create.restype = wintypes.HANDLE
    signal = kernel.SetEvent
    signal.argtypes = (wintypes.HANDLE,)
    signal.restype = wintypes.BOOL
    wait = kernel.WaitForSingleObject
    wait.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    wait.restype = wintypes.DWORD
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL

    # Atomic create-or-open. An auto-reset event coalesces bursts of launches
    # and retains a pending activation even while the owner is still starting.
    ctypes.set_last_error(0)
    handle = create(None, False, False, _EVENT_NAME)
    error = ctypes.get_last_error()
    if not handle:
        raise ctypes.WinError(error)
    try:
        if error == _ERROR_ALREADY_EXISTS:
            if not signal(handle):
                raise ctypes.WinError(ctypes.get_last_error())
            yield None
        else:
            yield lambda: wait(handle, 0) == 0
    finally:
        close(handle)


def check_install():
    """Load the desktop, icon and transport libraries without opening a device or profile."""
    import os
    from importlib import import_module
    from pathlib import Path

    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    for module in ("dmm_monitor.app", "pyvisa.ctwrapper.highlevel", "serial.tools.list_ports"):
        import_module(module)
    app = QApplication([APP_NAME])
    icon = QIcon(str(Path(__file__).parent / "assets" / "dmm.ico"))
    if icon.pixmap(32, 32).isNull() or app.platformName() != "offscreen":
        return 1
    return 0


def main():
    parser = argparse.ArgumentParser(prog="dmm-monitor", description=f"{APP_NAME} desktop application")
    parser.add_argument("csv", nargs="?", help="Open a measurement CSV at startup")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--check-install", action="store_true", help="Check libraries without connecting")
    args = parser.parse_args()
    if args.check_install:
        return check_install()
    with desktop_activation() as activation:
        if activation is None:
            return 0
        from dmm_monitor.app import run_desktop

        return run_desktop(args.csv, activation)

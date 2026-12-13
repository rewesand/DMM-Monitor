"""Run one desktop process owning the window, tray, acquisition and local API."""

import sys
import time
from pathlib import Path

from PySide6.QtCore import QLocale, QLockFile, Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from dmm_monitor import APP_NAME, ORGANIZATION, __version__, api_directory
from dmm_monitor.desktop_settings import desktop_settings
from dmm_monitor.engine_client import EngineClient, EngineClientError
from dmm_monitor.engine_gui import EngineMonitor
from dmm_monitor.launcher import main
from dmm_monitor.local_api import ApiError, LocalApi
from dmm_monitor.registry import EngineHub
from dmm_monitor.theme import apply_theme
from dmm_monitor.tray import TrayController


class DesktopSession:
    """The Qt event loop serializes UI actions, API requests and device events."""

    def __init__(self, app, directory, settings, csv=None, activation=None):
        self.app = app
        self.closed = False
        self.hub = EngineHub(settings)
        self.window = EngineMonitor(csv, settings, hub=self.hub)
        self.api = LocalApi(self.dispatch, self.hub, directory=directory)
        self.tray = TrayController(self.window, self.begin_exit)
        self.activation = activation
        if activation is not None:
            # The GUI timer runs even while the main window is in the tray.
            self.window.timer.timeout.connect(self._check_activation)
        self.hub.shutdown_complete.connect(self._all_disconnected)
        app.aboutToQuit.connect(self.close)

    def start(self):
        self.api.start()
        self.window.showMaximized()

    def _check_activation(self):
        if not self.closed and not self.tray.exiting and self.activation():
            self.tray.restore()

    def dispatch(self, method, path, data):
        if method == "POST" and path == "/v1/show":
            if self.hub.want_close or self.tray.confirming:
                raise ApiError(409, "Exit is in progress.")
            if data:
                raise ApiError(400, "The show command takes no arguments.")
            self.tray.restore()
            return {"visible": True}
        return self.hub.dispatch(method, path, data)

    def begin_exit(self):
        self.window.dispose()
        self.api.close()
        self.hub.close()

    def _all_disconnected(self):
        if self.tray.exiting and not self.closed:
            # Leave the device timer callback before the event loop stops.
            QTimer.singleShot(0, self.app.quit)

    def close(self):
        """Also called if Windows ends the session during an acquisition."""
        if self.closed:
            return
        self.closed = True
        self.tray.dispose()
        self.window.dispose()
        self.api.close()
        self.hub.finish_shutdown()
        self.window.close()


def show_existing(directory):
    # A second launch can race the first desktop's startup.
    for _ in range(25):
        client = EngineClient.discover(directory)
        if client:
            try:
                return client.request("POST", "/v1/show").get("visible", False)
            except EngineClientError:
                return False
        time.sleep(0.1)
    return False


def run_desktop(csv, activation):
    QLocale.setDefault(QLocale("en_US"))
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
    app = QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(ORGANIZATION)
    app.setApplicationVersion(__version__)
    app.setWindowIcon(QIcon(str(Path(__file__).parent / "assets" / "dmm.ico")))
    apply_theme(app)
    directory = api_directory()
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as exc:
        QMessageBox.critical(None, APP_NAME, str(exc))
        return 1
    lock = QLockFile(str(directory / "desktop.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        if lock.error() == QLockFile.LockError.LockFailedError and show_existing(directory):
            return 0
        QMessageBox.warning(
            None, APP_NAME, "Could not open the desktop. Check the tray for a running instance."
        )
        return 1
    try:
        session = DesktopSession(app, directory, desktop_settings(), csv, activation)
        try:
            session.start()
            return app.exec()
        finally:
            session.close()
    except OSError as exc:
        QMessageBox.critical(None, APP_NAME, str(exc))
        return 1
    finally:
        lock.unlock()


if __name__ == "__main__":
    sys.exit(main())

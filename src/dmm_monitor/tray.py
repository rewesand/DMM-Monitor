"""Keep the desktop alive while hidden. The tray owns the only normal exit action."""

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon

from dmm_monitor import APP_NAME


class TrayController(QObject):
    def __init__(self, window, on_exit):
        super().__init__(window)
        self.window = window
        self.on_exit = on_exit
        self.exiting = False
        self.confirming = False
        self.icon = QSystemTrayIcon(window.windowIcon(), self)
        self.menu = QMenu(window)
        self.open_action = self.menu.addAction(f"Open {APP_NAME}")
        self.open_action.triggered.connect(self.restore)
        self.menu.setDefaultAction(self.open_action)
        self.menu.addSeparator()
        self.exit_action = self.menu.addAction(f"Exit {APP_NAME}…")
        self.exit_action.triggered.connect(self.confirm_exit)
        self.icon.setContextMenu(self.menu)
        self.icon.activated.connect(self._activate)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_tooltip)
        self.timer.start(1000)
        self.update_tooltip()
        self.icon.show()
        window.tray = self

    def update_tooltip(self):
        active = [node for node in self.window.hub.devices.values() if node.phase == "running"]
        measuring = sum(not node.held for node in active)
        recording = sum(node.source is not None for node in active)
        self.icon.setToolTip(
            f"{APP_NAME}\nMeasuring {measuring}  ·  Paused {len(active) - measuring}  ·  CSV {recording}"
        )

    def _activate(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.restore()

    def hide_window(self):
        if self.exiting:
            return
        self.window.panel.close_choices()
        if not QSystemTrayIcon.isSystemTrayAvailable():
            # Never hide the last reachable window if the notification area is unavailable.
            self.menu.popup(QCursor.pos())
            return
        self.update_tooltip()
        self.window.hide()

    def restore(self):
        if self.exiting:
            return
        if self.confirming:
            dialog = QApplication.activeModalWidget()
            if dialog:
                dialog.raise_()
                dialog.activateWindow()
            return
        if self.window.isMinimized():
            self.window.setWindowState(self.window.windowState() & ~Qt.WindowState.WindowMinimized)
        self.window.show()
        self.window.tick()
        self.window.raise_()
        self.window.activateWindow()
        modal = QApplication.activeModalWidget()
        if modal:
            modal.raise_()
            modal.activateWindow()

    def confirm_exit(self):
        if self.exiting or self.confirming:
            return
        self.confirming = True
        try:
            dialog = QMessageBox(self.window if self.window.isVisible() else None)
            dialog.setWindowTitle(APP_NAME)
            dialog.setIcon(QMessageBox.Icon.Question)
            dialog.setText(f"Exit {APP_NAME}?")
            dialog.setInformativeText(
                "All measurements and recordings will stop. The application will close the files "
                "and disconnect all instruments. Unsaved readings will be lost."
            )
            exit_button = dialog.addButton("Exit", QMessageBox.ButtonRole.AcceptRole)
            cancel = dialog.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
            dialog.setDefaultButton(cancel)
            dialog.setEscapeButton(cancel)
            dialog.exec()
            confirmed = dialog.clickedButton() is exit_button
            dialog.deleteLater()
        finally:
            self.confirming = False
        if not confirmed:
            return
        self.exiting = True
        self.timer.stop()
        self.open_action.setEnabled(False)
        self.exit_action.setEnabled(False)
        self.icon.setToolTip("Stopping measurements…")
        self.window.setEnabled(False)
        self.window.statusBar().showMessage(self.icon.toolTip())
        self.on_exit()

    def dispose(self):
        self.timer.stop()
        self.icon.hide()
        self.menu.close()

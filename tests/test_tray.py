"""Exercise the desktop lifetime and real worker cleanup without a system tray or hardware."""

import os
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from fake_instruments import fake_connections, fake_resource
from PySide6.QtCore import QLocale, QSettings, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon

from dmm_monitor import launcher
from dmm_monitor.app import DesktopSession, show_existing
from dmm_monitor.engine_client import EngineClient
from dmm_monitor.local_api import ApiError
from dmm_monitor.session_data import load_session


class TrayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.settings = QSettings(str(self.root / "settings.ini"), QSettings.Format.IniFormat)
        self.settings.setValue("directory", str(self.root / "records"))
        self.settings.setValue("recordCsv", False)
        self.enterContext(fake_connections())
        # A non-English Windows locale must not change the tray or its confirmation dialog.
        self.enterContext(patch.object(QLocale, "system", return_value=QLocale("ru_RU")))
        self.available = self.enterContext(
            patch.object(QSystemTrayIcon, "isSystemTrayAvailable", return_value=True)
        )
        self.enterContext(patch.object(QSystemTrayIcon, "show"))
        self.quit = self.enterContext(patch.object(self.app, "quit"))
        self.event_name = "Local\\DMMMonitor.Test." + uuid.uuid4().hex
        with patch.object(launcher, "_EVENT_NAME", self.event_name):
            activation = self.enterContext(launcher.desktop_activation())
        self.session = DesktopSession(self.app, self.root, self.settings, activation=activation)
        self.addCleanup(self.session.close)
        self.window = self.session.window
        self.tray = self.session.tray
        self.session.start()
        self.until(self.window.isVisible)

    def until(self, condition, timeout=7):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.app.processEvents()
            if condition():
                return
            time.sleep(0.01)
        self.fail(f"Timeout waiting for {condition}")

    def choose_exit(self, confirm):
        details = {}

        def respond():
            dialog = self.app.activeModalWidget()
            if isinstance(dialog, QMessageBox):
                buttons = {dialog.buttonRole(b): b for b in dialog.buttons()}
                accept = buttons.get(QMessageBox.ButtonRole.AcceptRole)
                cancel = buttons.get(QMessageBox.ButtonRole.RejectRole)
                details.update(
                    title=dialog.windowTitle(),
                    question=dialog.text(),
                    warning=dialog.informativeText(),
                    accept=accept.text() if accept else None,
                    cancel=cancel.text() if cancel else None,
                    safe_default=dialog.defaultButton() == dialog.escapeButton() == cancel,
                )
                if confirm and accept:
                    accept.click()
                    return
                QTest.keyClick(dialog, Qt.Key.Key_Escape)

        QTimer.singleShot(0, respond)
        self.tray.exit_action.trigger()
        self.assertEqual(details["title"], "DMM Monitor")
        self.assertEqual(details["question"], "Exit DMM Monitor?")
        self.assertEqual(
            details["warning"],
            "All measurements and recordings will stop. The application will close the files "
            "and disconnect all instruments. Unsaved readings will be lost.",
        )
        self.assertEqual(details["accept"], "Exit")
        self.assertEqual(details["cancel"], "Cancel")
        self.assertTrue(details["safe_default"])

    def test_close_hides_cancel_keeps_recording_confirm_flushes_both_files(self):
        for model in ("34410A", "34401A"):
            self.window.add_selection({"model": model, "resource": fake_resource(model)})
            self.until(lambda: self.window.phase == "running")
            self.window.apply_configuration(dict(self.window.current, record_csv=True))
            self.until(lambda: self.window.source and len(self.window.session.samples) >= 2)
        nodes = [n for n in self.session.hub.devices.values() if n.link]
        self.assertEqual(len(nodes), 2)
        workers = [node.link for node in nodes]
        self.assertFalse(self.window.close())
        self.assertFalse(self.window.isVisible())
        self.assertEqual(self.tray.icon.toolTip(), "DMM Monitor\nMeasuring 2  ·  Paused 0  ·  CSV 2")
        self.assertFalse(self.window._disposed)
        self.assertTrue(self.window.timer.isActive())
        self.assertTrue((self.root / "api.json").exists())
        self.choose_exit(False)
        counts = [len(node.session.samples) for node in nodes]
        self.until(lambda: all(len(n.session.samples) > c for n, c in zip(nodes, counts)))
        self.quit.assert_not_called()
        self.assertFalse(self.tray.exiting)
        self.tray.icon.activated.emit(QSystemTrayIcon.ActivationReason.Trigger)
        self.assertTrue(self.window.isVisible())
        self.assertTrue(self.window.isMaximized())
        self.window.close()
        self.tray.open_action.trigger()
        self.assertTrue(self.window.isVisible())
        self.window.close()
        self.choose_exit(True)
        self.assertEqual(self.tray.icon.toolTip(), "Stopping measurements…")
        self.until(lambda: self.quit.called)
        self.session.close()
        self.assertFalse((self.root / "api.json").exists())
        self.assertFalse(self.window.timer.isActive())
        self.assertFalse(self.tray.icon.isVisible())
        for node, worker in zip(nodes, workers):
            self.assertIsNone(node.link)
            self.assertFalse(worker.is_alive())
            self.assertEqual(len(load_session(node.source).samples), len(node.session.samples))
            self.assertTrue(node.source.with_suffix(".json").exists())

    def test_second_launch_raises_same_window_without_an_independent_process(self):
        self.window.close()
        with ThreadPoolExecutor(max_workers=1) as pool:
            lookup = pool.submit(EngineClient.discover, self.root)
            self.until(lookup.done)
            self.assertEqual(lookup.result().pid, os.getpid())
            shown = pool.submit(show_existing, self.root)
            self.until(shown.done)
            self.assertTrue(shown.result())
        self.assertTrue(self.window.isVisible())
        with self.assertRaises(ApiError) as error:
            self.session.dispatch("POST", "/v1/shutdown", {})
        self.assertEqual(error.exception.status, 404)
        self.assertFalse(self.tray.exiting)

    @unittest.skipUnless(sys.platform == "win32", "Windows desktop activation")
    def test_launch_from_another_directory_restores_same_live_session(self):
        self.window.add_selection({"model": "34410A", "resource": fake_resource("34410A")})
        self.until(lambda: self.window.phase == "running" and len(self.window.session.samples) >= 2)
        session = self.window.session
        worker = self.session.hub.devices[self.window.active_id].link
        self.window.close()
        self.assertFalse(self.window.isVisible())
        # Exercise the actual __main__ without sharing any desktop profile or
        # giving the second process access to the first process's API files.
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                "import runpy, sys; from dmm_monitor import launcher; "
                "launcher._EVENT_NAME = sys.argv.pop(); "
                "sys.modules['PySide6'] = None; runpy.run_module('dmm_monitor', run_name='__main__')",
                self.event_name,
            ],
            cwd=self.root,
            env={**os.environ, "LOCALAPPDATA": str(self.root / "other")},
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0)
        self.until(self.window.isVisible)
        self.assertIs(self.window.session, session)
        self.assertIs(self.session.hub.devices[self.window.active_id].link, worker)
        before = len(session.samples)
        self.until(lambda: len(session.samples) > before)
        self.assertFalse((self.root / "other" / "DMMMonitor").exists())

    def test_unavailable_tray_keeps_its_menu_accessible(self):
        self.assertEqual(self.tray.open_action.text(), "Open DMM Monitor")
        self.assertEqual(self.tray.exit_action.text(), "Exit DMM Monitor…")
        self.assertEqual(self.tray.icon.toolTip(), "DMM Monitor\nMeasuring 0  ·  Paused 0  ·  CSV 0")
        self.available.return_value = False
        with patch.object(self.tray.menu, "popup") as popup:
            self.window.close()
            popup.assert_called_once()
        self.assertTrue(self.window.isVisible())
        self.assertFalse(self.tray.exiting)

    def test_forced_app_shutdown_joins_worker_and_removes_api(self):
        self.window.add_selection({"model": "34970A", "resource": fake_resource("34970A")})
        self.until(lambda: len(self.window.session.samples) >= 2)
        worker = self.session.hub.devices[self.window.active_id].link
        self.session.close()
        self.session.close()
        self.assertFalse(worker.is_alive())
        self.assertFalse((self.root / "api.json").exists())

    def test_standalone_engine_argument_is_rejected(self):
        process = subprocess.run(
            [sys.executable, "-m", "dmm_monitor", "--engine"],
            capture_output=True,
            timeout=10,
            env={**os.environ, "LOCALAPPDATA": str(self.root / "separate")},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.assertEqual(process.returncode, 2)
        self.assertIn(b"--engine", process.stderr)
        self.assertFalse((self.root / "separate" / "DMMMonitor" / "Desktop" / "api.json").exists())

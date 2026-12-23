"""Exercise the actual desktop launch path with two isolated acquisition workers."""

import os
import subprocess
import sys
import threading
import time
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fake_instruments import FakeInstrument, fake_connections, fake_resource
from PySide6.QtCore import QSettings, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QLabel, QProgressBar, QPushButton

from dmm_monitor import app, launcher
from dmm_monitor.scpi import ScpiSession

FIRMWARE = {"A": "2.43-2.35-0.09-46-09", "B": "2.43-2.40-0.09-46-09"}


def test_information_follows_selected_meter(tmp_path):
    _run_desktop(tmp_path, "information")


def test_self_test_requires_confirmation_and_targets_only_the_ready_meter(tmp_path):
    _run_desktop(tmp_path, "self_test")


def _run_desktop(tmp_path, scenario):
    # launcher.main owns QApplication and the event loop, so use a separate process.
    subprocess.run(
        [sys.executable, "-c", f"from test_information_desktop import _launch; _launch({scenario!r})"],
        cwd=Path(__file__).parent,
        env={
            **os.environ,
            "LOCALAPPDATA": str(tmp_path),
            "QT_QPA_PLATFORM": "offscreen",
            "PYTHONPATH": str(Path(launcher.__file__).resolve().parents[1]),
        },
        check=True,
        timeout=35,
    )


def _wait_for(predicate, description):
    deadline = time.monotonic() + 5
    while not predicate():
        assert time.monotonic() < deadline, description
        QTest.qWait(20)


def _add_meters(window):
    keys = {}
    for serial in ("A", "B"):
        window.add_selection({"model": "34410A", "resource": fake_resource("34410A", serial)})
        _wait_for(lambda: window.phase == "running" and window.visible_series, "first reading")
        keys[serial] = window.active_id
    return keys


def _information(window, keys, queries):
    rack = window.rack

    def information(serial):
        rack.cards[keys[serial]].heading.click()
        action = rack.actions["information"]
        assert action in rack.buttons["more"].menu().actions() and action.isEnabled()
        action.trigger()
        dialog = QApplication.activeModalWidget()
        assert dialog.objectName() == "instrumentInformation"
        assert dialog.findChild(QLabel, "info_manufacturer").text() == "Keysight Technologies"
        assert dialog.findChild(QLabel, "info_serial").text() == f"TEST-{serial}"
        assert dialog.findChild(QLabel, "info_firmware").text() == FIRMWARE[serial]
        return dialog

    before = queries.copy()
    for serial in keys:
        dialog = information(serial)
        assert not dialog.findChild(QPushButton, "info_refresh").isEnabled()
        count = len(window.session.samples)
        _wait_for(lambda: len(window.session.samples) > count, "readings during Information")
        dialog.close()
    assert queries == before

    for serial, count, hours in (("A", "21", "1234.56"), ("B", "42", "23456.7")):
        rack.cards[keys[serial]].heading.click()
        rack.buttons["stop"].click()
        _wait_for(lambda: window.phase == "ready", "idle worker")
        dialog = information(serial)
        _wait_for(lambda: dialog.findChild(QLabel, "info_count").text() == count, "calibration count")
        assert dialog.findChild(QLabel, "info_security").text() == "Secured"
        assert dialog.findChild(QLabel, "info_message").text() == "Lab"
        assert dialog.findChild(QLabel, "info_terminals").text() == "Front"
        assert dialog.findChild(QLabel, "info_line_reference").text() == "50 Hz"
        assert dialog.findChild(QLabel, "info_hours").text() == hours
        for field in ("info_date", "info_certificate", "info_temperature"):
            assert dialog.findChild(QLabel, field).text() == "Unavailable"
        dialog.close()
    common = ("CAL:COUN?", "CAL:STR?", "CAL:SEC:STAT?", "ROUT:TERM?", "SYST:LFR?", "DIAG:PEEK:FIRM? 24,0,0")
    assert queries == [(serial, command) for serial in ("A", "B") for command in common]


def _self_test(window, keys, queries, reply):
    rack = window.rack
    rack.cards[keys["A"]].heading.click()
    action = rack.actions["self_test"]
    assert action in rack.buttons["more"].menu().actions()
    assert action.isVisible() and not action.isEnabled()
    rack.buttons["stop"].click()
    _wait_for(lambda: window.phase == "ready" and action.isEnabled(), "self-test available")

    action.trigger()
    dialog = QApplication.activeModalWidget()
    assert dialog.objectName() == "selfTestDialog"
    assert "TEST-A" in dialog.findChild(QLabel, "target").text()
    confirm = dialog.findChild(QCheckBox, "self_test_confirm")
    start = dialog.findChild(QPushButton, "self_test_start")
    status = dialog.findChild(QLabel, "self_test_status")
    assert not confirm.isChecked() and not start.isEnabled()
    start.click()
    assert not queries
    confirm.click()
    assert start.isEnabled() and not queries
    confirm.click()
    assert not start.isEnabled()
    confirm.click()
    start.click()
    expected = [("A", "*IDN?"), ("A", "*TST?")]
    _wait_for(lambda: len(queries) >= len(expected), "worker to send *TST?")
    assert queries == expected
    assert not start.isEnabled()
    _wait_for(
        lambda: dialog.findChild(QProgressBar).isVisible() and "in progress" in status.text(),
        "self-test progress",
    )
    assert "PASS" not in status.text()
    other = window.devices[keys["B"]]
    count = len(other.session.samples)
    _wait_for(lambda: len(other.session.samples) > count, "other instrument to keep measuring")
    reply.set()
    _wait_for(lambda: "PASS" in status.text(), "self-test result")
    assert not dialog.findChild(QProgressBar).isVisible()
    assert queries == expected
    dialog.close()
    rack.cards[keys["B"]].heading.click()
    rack.actions["link"].trigger()
    _wait_for(lambda: window.phase == "offline", "second meter offline")
    assert action.isVisible() and not action.isEnabled()


def _launch(scenario):
    root = Path(os.environ["LOCALAPPDATA"])
    settings = QSettings(str(root / "test.ini"), QSettings.Format.IniFormat)
    settings.setValue("directory", str(root / "recordings"))
    settings.setValue("recordCsv", False)
    queries = []
    reply = threading.Event()

    class Meter(FakeInstrument):
        def __init__(self, resource, expected_model):
            super().__init__(resource, expected_model)
            self.owner = threading.current_thread()
            self.tag = resource.split("::")[-1]
            self.identity = f"Keysight Technologies,34410A,TEST-{self.tag},{FIRMWARE[self.tag]}"
            self._link = self

        def _number(self, command, timeout=2.5):
            if command == "SYST:LFR?":
                return ScpiSession._number(self, command, timeout)
            return super()._number(command, timeout)

        def query(self, command, timeout):
            assert threading.current_thread() is self.owner and self.owner is not threading.main_thread()
            queries.append((self.tag, command))
            if command == "*TST?":
                assert reply.wait(timeout=10)
                return "+0"
            return {
                "*IDN?": self.identity,
                "CAL:COUN?": "+21" if self.tag == "A" else "+42",
                "CAL:STR?": '"Lab"',
                "CAL:SEC:STAT?": "1",
                "ROUT:TERM?": "FRON",
                "SYST:LFR?": "+50",
                "DIAG:PEEK:FIRM? 24,0,0": "Elapsed Time Hours: "
                + ("1234.56" if self.tag == "A" else "23456.7"),
            }[command]

    result = Future()
    start = app.DesktopSession.start

    def launch(session):
        start(session)

        def exercise():
            try:
                keys = _add_meters(session.window)
                if scenario == "self_test":
                    _self_test(session.window, keys, queries, reply)
                else:
                    _information(session.window, keys, queries)
                result.set_result(None)
            except Exception as exc:
                result.set_exception(exc)
            finally:
                reply.set()
                session.app.exit(0)

        QTimer.singleShot(0, exercise)

    with (
        patch.object(launcher, "_EVENT_NAME", "Local\\DMMMonitor.Test." + uuid4().hex),
        patch.object(app, "desktop_settings", return_value=settings),
        patch.object(app.DesktopSession, "start", launch),
        patch("fake_instruments.FakeInstrument", Meter),
        fake_connections(),
    ):
        assert launcher.main() == 0
        result.result(timeout=0)

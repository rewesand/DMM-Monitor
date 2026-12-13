"""Exercise the desktop startup and connection workflow without a VISA device."""

import tempfile
import unittest
from pathlib import Path
from queue import Queue
from threading import Event
from unittest.mock import Mock, patch

from gui_support import RECORDS, Monitor
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QDialog

from dmm_monitor.instruments import MeasurementSettings
from dmm_monitor.session_data import Sample


class StartupPreferencesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.ini = str(Path(temp.name, "settings.ini"))
        self.preferences = QSettings(self.ini, QSettings.Format.IniFormat)
        self.archive = RECORDS / "noise_34410a.csv"
        self.selection = {"model": "34410A", "resource": "USB0::TEST::INSTR", "profile": "VISA"}
        self.preferences.setValue("lastFile", str(self.archive))
        self.preferences.setValue("directory", str(Path(temp.name, "records")))
        for key, value in self.selection.items():
            self.preferences.setValue("link/" + key, value)
        self.connection = self.enterContext(patch("dmm_monitor.engine_gui.ConnectionDialog"))
        self.connection.return_value.exec.return_value = QDialog.DialogCode.Accepted
        self.connection.return_value.result_config.return_value = self.selection
        self.measurement = self.enterContext(patch("dmm_monitor.measurement_window.MeasurementDialog"))
        self.measurement.return_value.exec.return_value = QDialog.DialogCode.Rejected
        self.link_class = Mock()
        self.link_class.side_effect = lambda *args: Mock(
            events=Queue(), cancel=Event(), pause_requested=Event()
        )

    def window(self, path=None):
        self.preferences.sync()
        settings = QSettings(self.ini, QSettings.Format.IniFormat)
        monitor = Monitor(path, preferences=settings, link_factory=self.link_class)
        monitor.timer.stop()

        def cleanup():
            monitor.hub.devices["main"].link = None
            monitor.close()

        self.addCleanup(cleanup)
        return monitor

    def assert_empty_display(self, monitor):
        panel = monitor.panel
        for widget in (panel._reading, *panel._stat_values):
            self.assertEqual(widget.text(), "--.--- --- -")
        self.assertEqual(panel._extra.text(), "")
        self.assertFalse(panel._plot.has_measurements)

    def choose_control(self, monitor, key, label):
        tile = monitor.rack.control_widget(key)
        self.assertTrue(tile.isEnabled())
        tile.click()
        sheet = monitor.panel._choice_menu
        self.assertIsNotNone(sheet)
        buttons = {button.text(): button for button in sheet.actions()}
        self.assertIn(label, buttons)
        buttons[label].trigger()
        sheet.close()
        monitor.tick()

    @staticmethod
    def connect_button(monitor):
        return monitor.panel._buttons["connect"]

    def connect_and_check_request(self, monitor):
        self.connect_button(monitor).click()
        saved = self.connection.call_args.args[1]
        self.assertEqual(saved["model"], self.selection["model"])
        self.assertEqual(saved["resource"], self.selection["resource"])
        monitor.tick()
        link = monitor.hub.devices["main"].link
        link.start.assert_called_once()
        self.assertEqual(monitor.phase, "connecting")
        self.assert_empty_display(monitor)
        factory = dict(function="VOLT:DC", range_value=10.0, nplc=100, autozero=True)
        link.events.put(("connected", ("Agilent,34410A,test", "34410A", {}, factory)))
        monitor.tick()
        self.qt.processEvents()  # Also catch an unwanted deferred measurement dialog.
        self.assertEqual(monitor.phase, "starting")
        self.assert_empty_display(monitor)
        link.begin.assert_called_once()
        config = link.begin.call_args.args[0]
        for key, value in self.expected.items():
            self.assertEqual(config[key], value, key)
        self.measurement.assert_not_called()
        return config

    def test_normal_start_ignores_recent_file_and_explicit_archive_opens(self):
        self.preferences.remove("link")
        normal = self.window()
        self.assert_empty_display(normal)
        self.assertFalse(normal.session.samples)
        self.assertIsNone(normal.series)
        self.assertIsNone(normal.source)
        self.choose_control(normal, "range", "100 mV")
        self.assert_empty_display(normal)
        archive = self.window(self.archive)
        self.assertEqual(archive.source, self.archive)
        self.assertTrue(archive.session.samples)
        self.assertNotEqual(archive.panel._reading.text(), "--.--- --- -")
        self.link_class.assert_not_called()
        self.connection.assert_not_called()

    def test_offline_edits_persist_and_connect_restarts_with_same_request(self):
        draft = self.window()
        self.choose_control(draft, "range", "100 mV")
        self.choose_control(draft, "nplc", "0.02 PLC")
        self.choose_control(draft, "autozero", "Off")

        # Set the recording options via the Settings menu before connecting.
        self.measurement.return_value.exec.return_value = QDialog.DialogCode.Accepted

        def dialog_result():
            current = self.measurement.call_args.args[1]
            return dict(current, count=13, pause=0.125, record_csv=False)

        self.measurement.return_value.result_config.side_effect = dialog_result
        with patch.object(draft, "menu") as menu:
            draft.panel._buttons["settings"].click()
            dict(menu.call_args.args[0])["Measurement settings…"]()
        self.measurement.assert_called_once()
        self.connection.assert_not_called()
        self.link_class.assert_not_called()
        self.assert_empty_display(draft)
        draft.preferences.sync()
        draft.close()

        self.expected = dict(
            function="VOLT:DC",
            range_value=0.1,
            nplc=0.02,
            autozero=False,
            count=13,
            pause=0.125,
            record_csv=False,
        )
        monitor = self.window()
        self.assert_empty_display(monitor)
        self.measurement.reset_mock()
        config = self.connect_and_check_request(monitor)
        first = monitor.hub.devices["main"].link
        state = MeasurementSettings("VOLT:DC", 0.1, 0.02, False)
        first.events.put(("started", (None, "run", {None: state}, config)))
        monitor.tick()
        self.assert_empty_display(monitor)
        first.events.put(
            (
                "samples",
                [
                    Sample(
                        None,
                        0.012345,
                        "34410A",
                        "VOLT:DC",
                        "0.1 V",
                        "V",
                        elapsed_s=0,
                        nplc=0.02,
                        autozero=False,
                    )
                ],
            )
        )
        monitor.tick()
        self.assertEqual(monitor.panel._unit.text(), "mV")
        self.assertEqual(monitor.panel._reading.text(), "012.345 000")

        with patch.object(monitor, "menu") as menu:
            self.connect_button(monitor).click()
            dict(menu.call_args.args[0])["Disconnect this instrument"]()
        first.disconnect.assert_called_once()
        first.events.put(("disconnected", None))
        monitor.tick()
        self.qt.processEvents()
        self.assertIsNone(monitor.link)
        self.link_class.assert_called_once()

        self.connect_and_check_request(monitor)
        self.assertEqual(self.link_class.call_count, 2)

    def test_cancel_connection_preserves_displayed_archive(self):
        monitor = self.window(self.archive)
        previous = monitor.session, monitor.source, monitor.panel._reading.text()
        self.connection.return_value.exec.return_value = QDialog.DialogCode.Rejected
        self.connect_button(monitor).click()
        self.assertEqual((monitor.session, monitor.source, monitor.panel._reading.text()), previous)
        self.link_class.assert_not_called()
        self.measurement.assert_not_called()

    def test_scanner_with_missing_channel_stays_blank_until_channel_selected(self):
        self.preferences.remove("link")
        setup = self.window()
        with patch.object(setup, "choose", return_value="34970A"), patch.object(setup, "menu") as menu:
            setup.settings()
            dict(menu.call_args.args[0])["Instrument model…"]()
        setup.tick()
        self.assertEqual(setup.model, "34970A")
        self.assertEqual(setup.preferences.value("link/model"), "34970A")
        setup.apply_configuration(dict(setup.current, channels=[101], record_csv=False))
        setup.tick()
        setup.open_file(self.archive)
        self.assertTrue(setup.panel._plot.has_measurements)
        self.selection["model"] = "34970A"
        self.connect_button(setup).click()
        setup.tick()
        link = setup.hub.devices["main"].link
        link.events.put(("connected", ("HP,34970A,test", "34970A", {"VOLT:DC": [201]}, {})))
        setup.tick()
        self.assertEqual(setup.phase, "ready")
        self.assert_empty_display(setup)
        link.begin.assert_not_called()
        self.choose_control(setup, "channel", "201")
        self.assertEqual(link.begin.call_args.args[0]["channels"], [201])
        self.measurement.assert_not_called()

    def test_live_edit_keeps_requested_auto_zero_once_and_instrument_range(self):
        monitor = self.window()
        monitor.apply_configuration(
            dict(monitor.current, autozero="ONCE", nplc=10, range_value=None, record_csv=False)
        )
        self.expected = dict(autozero="ONCE", nplc=10, range_value=None)
        config = self.connect_and_check_request(monitor)
        state = MeasurementSettings("VOLT:DC", 10, 10, False)
        monitor.hub.devices["main"].link.events.put(("started", (None, "run", {None: state}, config)))
        monitor.tick()
        self.choose_control(monitor, "nplc", "100 PLC")
        self.assertEqual(monitor.hub.devices["main"].pending_config["autozero"], "ONCE")
        self.assertIsNone(monitor.hub.devices["main"].pending_config["range_value"])


if __name__ == "__main__":
    unittest.main()

"""Exercise multi-meter Spectrum resets in the desktop controller without hardware."""

import math
import tempfile
import unittest
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import patch

from gui_support import Monitor
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QMessageBox

from dmm_monitor.device_view import DeviceView
from dmm_monitor.session_data import Sample, Session
from dmm_monitor.spectrum import MIN_SAMPLES


class SpectrumResetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        settings = QSettings(str(Path(tmp.name, "settings.ini")), QSettings.Format.IniFormat)
        self.win = Monitor(preferences=settings)
        self.addCleanup(self.win.close)
        self.win.set_chart("spectrum")
        self.win.board.follow_active = False
        self.win.spectrum_span = 0
        self.main = self.win.selected_device
        self.other = self.win.devices["second"] = DeviceView(current=self.main.current.copy())
        self.plot = self.win.panel._plot
        for view, model in ((self.main, "34401A"), (self.other, "34410A")):
            view.model = model
            view.session = Session(model)
            view.is_live_series = True
            view.phase = "running"
            self.append(view, 128)
            self.calculate(view)
        self.win.render()
        self.plot.grab()
        self.assertIsNotNone(self.plot._spectrum_hover)
        self.assertEqual(len(self.plot.traces), 1)

    @staticmethod
    def append(view, count, hz=8):
        offset = len(view.session.samples)
        for i in range(offset, offset + count):
            t = i / (128 if view.model == "34401A" else 256)
            row = Sample(None, math.sin(math.tau * hz * t), view.model, "VOLT:DC", "10 V", "V", elapsed_s=t)
            view.series = view.session.append(row).key

    def calculate(self, view):
        view.spectrum_next_update = 0
        args = self.win.spectrum_span, self.win.spectrum_pool, self.fail
        view.calculate_spectrum(*args)
        view.spectrum_pending[-1].result(timeout=5)
        view.calculate_spectrum(*args)

    def reset(self, command):
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            if command == "reset":
                self.win.panel._buttons["reset"].click()
            else:
                self.win.handle(command)
        self.assertIsNone(self.plot._spectrum_hover)
        self.plot.grab()
        self.assertIsNone(self.plot.spectrum)
        self.assertFalse(self.plot.traces)
        self.assertIsNone(self.plot._spectrum_hover)
        self.assertEqual(self.main.session.stats().count, 0)
        self.assertEqual(self.other.session.stats().count, 128)
        self.assertEqual(len(self.main.session.samples), 128)
        self.assertEqual(len(self.other.session.samples), 128)

    def test_stats_reset_discards_inflight_result_and_waits_for_selected_meter(self):
        old = self.main.spectrum_result
        late = Future()
        late.set_running_or_notify_cancel()
        self.main.spectrum_pending = self.main.spectrum_view, 128, 128, late
        self.reset("reset_stats")
        self.assertFalse(self.main.resets)
        self.assertFalse(self.other.resets)
        late.set_result(old)
        self.append(self.other, 64)
        self.calculate(self.other)
        self.append(self.main, MIN_SAMPLES - 1, hz=16)
        self.calculate(self.main)
        self.win.render()
        self.plot.grab()
        self.assertFalse(self.plot.spectrum.frequencies)
        self.assertNotIn("Previous", self.plot.spectrum.message)
        self.assertFalse(self.plot.traces)
        self.assertIsNone(self.plot._spectrum_hover)
        self.append(self.main, 1, hz=16)
        self.calculate(self.main)
        self.win.render()
        self.assertEqual(self.main.session.stats().count, MIN_SAMPLES)
        self.assertTrue(self.plot.spectrum.frequencies)
        spectrum = self.plot.spectrum
        self.assertAlmostEqual(spectrum.frequencies[spectrum.asd.index(max(spectrum.asd))], 16)
        self.assertEqual(len(self.plot.traces), 1)

    def test_new_comparison_during_confirmation_is_not_reset(self):
        self.other.phase = "ready"
        self.win.render()

        def confirm(*_):
            self.other.phase = "running"
            return QMessageBox.StandardButton.Yes

        with patch.object(QMessageBox, "question", side_effect=confirm):
            self.win.handle("reset_stats")
        self.assertEqual(self.main.session.stats().count, 0)
        self.assertFalse(self.other.spectrum_starts)
        self.assertFalse(self.plot.traces)

    def test_old_spectrum_after_peer_pause_is_not_overlaid_without_a_warning(self):
        self.other.session.append(
            Sample(None, 0.1, "34410A", "VOLT:DC", "10 V", "V", elapsed_s=2, scan_epoch_s=2)
        )
        self.calculate(self.other)
        self.win.render()
        self.assertIn("Previous spectrum", self.other.spectrum_result.message)
        self.assertFalse(self.plot.traces)

    def test_stopped_meter_is_never_an_implicit_comparison_or_fallback(self):
        self.other.phase = "ready"
        self.win.render()
        self.assertFalse(self.plot.traces)
        previous = self.other.spectrum_result
        self.reset("reset")
        self.assertEqual(self.main.resets[self.main.series], 128)
        self.assertIs(self.other.spectrum_result, previous)
        self.assertFalse(self.other.spectrum_starts)
        self.main.phase = "ready"
        self.win.select_device("second")
        self.win.render()
        self.assertIs(self.plot.spectrum, previous)
        self.assertFalse(self.plot.traces)

    def test_active_only_and_hidden_channels_exclude_live_peers(self):
        self.win.board.follow_active = True
        self.win.render()
        self.assertFalse(self.plot.traces)
        self.win.board.follow_active = False
        self.win.board.hidden.add(("second", self.other.series.channel))
        self.win.render()
        self.assertFalse(self.plot.traces)
        self.reset("reset_stats")
        self.assertFalse(self.other.spectrum_starts)

    def test_window_change_drops_curve_and_tooltip_before_next_poll(self):
        self.win.spectrum_span = 5
        self.win.render()
        self.assertIsNone(self.plot.spectrum)
        self.assertFalse(self.plot.traces)
        self.assertIsNone(self.plot._spectrum_hover)

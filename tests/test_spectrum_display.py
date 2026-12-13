"""Regression checks for interrupted live spectra. No instrument connection is used."""

import math
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from gui_support import RECORDS, Monitor
from PySide6.QtCore import QEvent, QPoint, QSettings
from PySide6.QtGui import QHelpEvent
from PySide6.QtWidgets import QApplication

from dmm_monitor.session_data import CsvRecorder, Sample, Session, load_session
from dmm_monitor.spectrum import MAX_FFT_WINDOW


class SpectrumDisplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        settings = QSettings(str(Path(self.tmp.name, "settings.ini")), QSettings.Format.IniFormat)
        self.monitor = Monitor(RECORDS / "noise_34410a.csv", preferences=settings)
        self.addCleanup(self.monitor.close)
        self.monitor.timer.stop()
        self.monitor.reset_view()
        self.monitor.session = Session("usb-test")
        self.monitor.set_chart("spectrum")

    def add_readings(self, start, count, rate, epoch=0):
        for i in range(count):
            t = start + i / rate
            sample = Sample(
                None,
                math.sin(math.tau * 2.5 * t),
                "34410A",
                "VOLT:DC",
                "10 V",
                "V",
                elapsed_s=t,
                scan_epoch_s=epoch,
            )
            self.monitor.series = self.monitor.session.append(sample).key

    def frame(self):
        self.monitor.spectrum_next_update = 0.0
        self.monitor.update_spectrum()
        self.monitor.spectrum_pending[-1].result(timeout=5)
        self.monitor.update_spectrum()
        self.monitor.render()
        return self.monitor.panel._plot.spectrum

    def add_timed(self, first, count, rate, nplc=0.02, az=False, epoch=0):
        for i in range(first, first + count):
            row = Sample(
                None,
                math.sin(math.tau * 50 * i / rate),
                "34410A",
                "VOLT:DC",
                "100 mV",
                "V",
                instrument_time=i / rate,
                scan_epoch_s=epoch,
                nplc=nplc,
                autozero=az,
            )
            self.monitor.series = self.monitor.session.append(row).key

    def grid_signature(self):
        plot = self.monitor.panel._plot
        plot.grab()
        graph, low, high, *_ = plot._spectrum_hover
        ticks = plot._log_ticks(low, high, max(3, int(graph.width()) // 60))
        mains_x = graph.left() + graph.width() * (math.log10(50) - low) / (high - low)
        return graph, ticks, mains_x

    def test_timer_axis_from_two_samples_survives_fft_growth_pause_and_short_window(self):
        plot = self.monitor.panel._plot
        self.add_timed(0, 2, 1024)
        self.monitor.render()
        expected = 1024 / MAX_FFT_WINDOW, 512
        self.assertEqual(plot.spectrum_limits, expected)
        self.add_timed(2, 62, 1024)
        initial = self.frame()
        limits = self.grid_signature()
        self.assertGreater(initial.frequencies[0], expected[0])

        # A cursor in the blank, unresolved part of the fixed scale must not
        # report the amplitude of the first real Fourier bin.
        graph = limits[0]
        pos = QPoint(round(graph.left() + 2), round(graph.center().y()))
        with patch("PySide6.QtWidgets.QToolTip.showText") as tooltip:
            plot.event(QHelpEvent(QEvent.Type.ToolTip, pos, plot.mapToGlobal(pos)))
            tooltip.assert_not_called()
            pos.setX(round(limits[-1]))
            plot.event(QHelpEvent(QEvent.Type.ToolTip, pos, plot.mapToGlobal(pos)))
            tooltip.assert_called_once()

        self.add_timed(64, 8192 - 64, 1024)
        mature = self.frame()
        self.assertEqual(mature.frequencies[0], expected[0])
        self.assertEqual(self.grid_signature(), limits)
        self.add_timed(0, 64, 1024, epoch=10)
        self.assertEqual(self.frame().frequencies, initial.frequencies)
        self.assertEqual(self.grid_signature(), limits)
        self.monitor.spectrum_span = 0.008
        self.assertFalse(self.frame().frequencies)
        with patch.object(plot, "_log_ticks", wraps=plot._log_ticks) as ticks:
            plot.grab()
        x_low, x_high, budget = ticks.call_args.args
        self.assertEqual(plot._log_ticks(x_low, x_high, budget), limits[1])

    def test_grid_follows_nplc_autozero_and_returns_to_the_same_mode(self):
        plot = self.monitor.panel._plot
        for nplc, az, rate in (
            (0.006, False, 10_023.58),
            (0.02, False, 3341.19),
            (0.02, True, 1002.36),
            (0.006, False, 10_023.58),
        ):
            self.monitor.session = Session()
            self.monitor.reset_view()
            self.add_timed(0, 128, rate, nplc, az)
            self.frame()
            self.assertAlmostEqual(plot.spectrum_limits[0], rate / MAX_FFT_WINDOW)
            self.assertAlmostEqual(plot.spectrum_limits[1], rate / 2)

    def test_host_rate_jitter_limits_data_band_without_rescaling_grid(self):
        self.add_readings(0, 256, 200)
        uniform = self.frame()
        initial = self.grid_signature()
        t = 2.0
        for i in range(256):
            t += (1.20 if i % 2 else 0.80) / 205
            row = Sample(
                None,
                math.sin(math.tau * 8 * t),
                "34410A",
                "VOLT:DC",
                "10 V",
                "V",
                elapsed_s=t,
                scan_epoch_s=2.0,
            )
            self.monitor.series = self.monitor.session.append(row).key
        irregular = self.frame()
        self.assertNotEqual(irregular.sample_rate, uniform.sample_rate)
        self.assertLess(irregular.frequencies[-1], 0.45 * irregular.sample_rate)
        self.assertEqual(self.grid_signature(), initial)
        self.add_readings(5, 256, 80, epoch=5)
        self.frame()
        self.assertNotEqual(self.grid_signature()[1:], initial[1:])

    def test_graph_survives_pause_then_updates_at_new_rate(self):
        self.add_readings(0, 128, 40)
        first = self.frame()
        self.assertAlmostEqual(first.sample_rate, 40)
        self.add_readings(3.2, 1, 20, epoch=3.2)
        paused = self.frame()
        self.assertEqual(paused.asd, first.asd)
        self.assertIn("Previous spectrum", paused.message)
        plot = self.monitor.panel._plot
        plot.grab()
        self.assertIsNotNone(plot._spectrum_hover)

        self.add_readings(3.25, 127, 20, epoch=3.2)
        recovered = self.frame()
        self.assertAlmostEqual(recovered.sample_rate, 20)
        peak = recovered.frequencies[recovered.asd.index(max(recovered.asd))]
        self.assertAlmostEqual(peak, 2.5)
        self.assertFalse(recovered.message)

    def test_changing_window_discards_previous_graph(self):
        self.add_readings(0, 128, 1)
        self.assertTrue(self.frame().frequencies)
        self.monitor.spectrum_span = 5
        short = self.frame()
        self.assertFalse(short.frequencies)
        self.assertIn("Select a longer", short.message)

    def test_instrument_rate_and_average_across_bursts(self):
        for epoch in (0, 10):
            for i in range(128):
                row = Sample(
                    None,
                    math.sin(math.tau * i / 16),
                    "34410A",
                    "VOLT:DC",
                    "0.1 V",
                    "V",
                    instrument_time=i / 40,
                    scan_epoch_s=epoch,
                    nplc=0.02,
                )
                self.monitor.series = self.monitor.session.append(row).key
        result = self.frame()
        self.assertAlmostEqual(result.sample_rate, 40)
        self.assertAlmostEqual(self.monitor.panel._plot.spectrum_series_rate, 255 / (10 + 127 / 40))

    def test_spectrum_grid_stays_in_place_when_labels_change(self):
        self.add_readings(0, 128, 40)
        spectrum = self.frame()
        plot = self.monitor.panel._plot
        for width, height in ((320, 165), (520, 230), (1000, 400)):
            with self.subTest(width=width):
                plot.resize(width, height)
                plot.spectrum = spectrum
                plot.grab()
                before = plot._spectrum_hover[0]
                for message in ("", "Previous spectrum · After pause · 12 of 32 samples"):
                    plot.spectrum = replace(
                        spectrum,
                        sample_rate=2.345,
                        notice="Limited bandwidth",
                        message=message,
                        frequencies=(0.000123, 0.032, 0.184),
                        asd=(2e-6, 8e-9, 3e-7),
                    )
                    plot.grab()
                    self.assertEqual(plot._spectrum_hover[0], before)

    def test_bench_pause_boundary_survives_csv_export(self):
        self.add_readings(0, 2, 40)
        self.add_readings(0.06, 1, 40, epoch=0.06)
        csv = Path(self.tmp.name, "paused.csv")
        with CsvRecorder(csv) as recorder:
            for sample in self.monitor.session.samples:
                recorder.append(sample)
        samples = load_session(csv).samples
        self.assertEqual([s.scan_epoch_s for s in samples], [0, 0, 0.06])
        self.assertEqual([s.time_seconds for s in samples], [0, 0.025, 0.06])


if __name__ == "__main__":
    unittest.main()

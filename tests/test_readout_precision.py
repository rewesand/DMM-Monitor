import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from gui_support import RECORDS, Monitor
from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from dmm_monitor.readout import (
    format_display_number,
    format_upper_reading,
    measurement_readout,
    parse_range_limit,
    range_display_unit,
    voltage_display_quantum,
)
from dmm_monitor.session_data import Sample, Session


class VoltageDisplayTests(unittest.TestCase):
    def test_voltage_rounding_in_each_display_unit(self):
        examples = [
            ("nV", 1, 123.7894, "124"),
            ("µV", 0.001, -0.1237894, "-0.124"),
            ("mV", 1e-6, 0.0001237894, "0.000 124"),
            ("V", 1e-9, -0.0000001237894, "-0.000 000 124"),
        ]
        for unit, quantum, value, expected in examples:
            with self.subTest(unit=unit):
                self.assertEqual(voltage_display_quantum(unit), quantum)
                self.assertEqual(format_display_number(value, unit), expected)
                self.assertEqual(format_display_number(-0.49 * quantum, unit), "0")
                self.assertEqual(format_display_number(-0.5 * quantum, unit), "0")

    def test_significant_digit_preference_and_other_units(self):
        self.assertEqual(format_display_number(12345.679, "µV", 3), "12 300")
        self.assertEqual(format_display_number(0.25369, "µV", 3), "0.254")
        self.assertEqual(format_display_number(1.005643, "nA"), "1.005 643")
        self.assertIsNone(voltage_display_quantum("Hz"))

    def test_voltage_columns_hold_decimal_precision_through_zero(self):
        labels = [
            format_display_number(value, "µV", precision_reference=2.4)
            for value in (-0.435, -0.0001, 0, 0.430, 0.400)
        ]
        self.assertEqual(labels, ["-0.435", "0.000", "0.000", "0.430", "0.400"])
        self.assertEqual(format_display_number(0.43, "µV"), "0.43")
        self.assertEqual(format_display_number(0.430, "µV", 3, precision_reference=2.4), "0.43")
        self.assertEqual(format_display_number(0.4, "nV", precision_reference=24), "0")
        self.assertEqual(format_display_number(10e-9, "V", precision_reference=10e-9), "0.000 000 010")

    def test_small_positive_noise_and_zero_are_distinct(self):
        self.assertEqual(format_display_number(0.4, "nV", positive_limit=True), "<1")
        self.assertEqual(format_display_number(4e-10, "V", positive_limit=True), "<0.000 000 001")
        self.assertEqual(format_display_number(0, "nV", positive_limit=True), "0")
        self.assertEqual(format_display_number(None, "V"), "—")

    def test_main_reading_and_hardware_keep_native_range_format(self):
        self.assertEqual(measurement_readout(-5e-14, "V", 10), ("00.000 000 0", "V"))
        self.assertEqual(measurement_readout(-142.3e-9, "V", 10), ("-00.000 000 1", "V"))
        self.assertEqual(measurement_readout(-142.3e-9, "V", 0.1), ("-000.000 142", "mV"))
        self.assertEqual(format_upper_reading(-142.3e-9, "V", 10), "-00.000,000,1 V")
        self.assertEqual(format_upper_reading(-5e-14, "V", 10), "-00.000,000,0 V")

    def test_si_archive_ranges_are_returned_in_base_units(self):
        examples = [
            ("0.1 V", "V", 0.1),
            ("100mV", "V", 0.1),
            (10, "V", 10),
            ("1.0E-07 F", "F", 1e-7),
            ("10 μF", "F", 1e-5),
            ("1uA", "A", 1e-6),
            ("1 000 kOhm", "Ω", 1e6),
            ("10 MΩ", "Ω", 1e7),
            ("AUTO", "V", None),
            ("20 mV", "A", None),
            ("1E999 V", "V", None),
        ]
        for label, unit, expected in examples:
            with self.subTest(label=label):
                if expected is None:
                    self.assertIsNone(parse_range_limit(label, unit))
                else:
                    self.assertAlmostEqual(parse_range_limit(label, unit), expected)
        self.assertEqual(range_display_unit(1000, "V"), (1, "V"))

    def test_new_vfd_units_are_ascii_and_fit_the_hardware(self):
        examples = [
            (25.15, "°C", None, "C"),
            (-1.23e-6, "F", 1e-5, "uF"),
            (9.3e-9, "F", 1e-8, "nF"),
            (-1e-14, "A", None, "uA"),
        ]
        for value, unit, full_scale, suffix in examples:
            with self.subTest(unit=unit):
                text = format_upper_reading(value, unit, full_scale)
                self.assertTrue(text.isascii() and text.endswith(suffix))
                self.assertLessEqual(len(text.replace(",", "").replace(".", "")), 12)


class TemperatureDisplayTests(unittest.TestCase):
    def test_scanner_temperature_always_uses_three_decimal_places(self):
        for raw, text in (
            (24.852, "24.852"),
            (24.85, "24.850"),
            (100, "100.000"),
            (-0.1239, "-0.124"),
            (-0.0002, "0.000"),
            (0, "0.000"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(measurement_readout(raw, "°C", model="34970A"), (text, "°C"))
                self.assertEqual(format_display_number(raw, "°C", 3, model="34970A"), text)
        self.assertEqual(measurement_readout(None, "°C", model="34970A"), ("OL", "°C"))
        self.assertEqual(format_display_number(None, "°C", model="34970A"), "—")
        self.assertEqual(format_display_number(0.0002, "°C", positive_limit=True, model="34970A"), "<0.001")
        self.assertEqual(measurement_readout(1.23, "V", 10, model="34970A"), ("01.230 000 0", "V"))


class RangeDisplayIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def test_overview_statistics_use_the_same_series_reset_and_relative_reference(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = QSettings(str(Path(tmp, "prefs.ini")), QSettings.Format.IniFormat)
            win = Monitor(preferences=settings)
            self.addCleanup(win.close)
            win.session = Session("dc")
            win.base_units = True
            win.show()
            panel, table = win.panel, win.panel.overview_stats
            interval = panel.trend_controls.interval
            interval.setCurrentIndex(interval.findData(0.5))

            def read(t, value):
                win.series = win.session.append(Sample(t, value, "34401A", "VOLT:DC", "10 V", "V")).key
                win.render()
                self.qt.processEvents()

            def numbers():
                return [
                    None if c.value.text() == "—" else float(c.value.text().replace(" ", ""))
                    for c in table.cells.values()
                ]

            read(0, 3.0)
            self.assertEqual(numbers(), [3, 3, 3, None, 0, None, None, None])
            self.assertFalse(panel._extra.isVisible())
            self.assertTrue(table.isVisible())
            self.assertFalse(any(c.isChecked() for c in table.cells.values()))
            average = table.cells["average"]
            self.assertEqual(average.accessibleName(), "Avg")
            tile = next(iter(panel.workspace.overview.tiles.values()))
            self.assertIsNone(tile.trace.guide)
            QTest.keyClick(average, Qt.Key.Key_Return)
            self.assertEqual(tile.trace.guide[2:], (3.0,) * 4)
            read(0.25, 4.0)
            self.assertEqual(numbers(), [3, 3.5, 4, 0, 1, 0, 0.5, None])
            read(0.5, 5.0)
            self.assertEqual(numbers()[:6], [3, 4, 5, 1, 2, 1])
            self.assertAlmostEqual(numbers()[6], (0.5 / 3) ** 0.5)
            self.assertTrue(table.cells["trend_delta"].value.text().startswith("+"))
            self.assertIn("500 ms", table.duration.text())
            self.assertEqual(tile.trace.guide[2:], (4.0,) * 4)
            QTest.keyClick(table.cells["peak_to_peak"], Qt.Key.Key_Space)
            self.assertFalse(average.isChecked())
            self.assertEqual(tile.trace.guide[2:], (3, 3, 5, 5))
            QTest.mouseClick(average, Qt.MouseButton.LeftButton)
            win.span = 0.25
            win.rel = 3
            win.render()
            self.assertEqual(numbers(), [1, 1.5, 2, 0, 1, 0, 0.5, None])
            self.assertEqual(tile.trace.guide[2:], (1.5,) * 4)
            self.assertEqual(table.count.text(), "N   2")
            win.session.reset_stats(win.series)
            win.render()
            self.assertIsNone(tile.trace.guide)
            self.assertEqual(numbers(), [None] * 8)
            self.assertEqual(len(win.session.samples), 3)
            read(1, 6.0)
            self.assertEqual(tile.trace.guide[2:], (3.0,) * 4)
            average.click()
            self.assertIsNone(tile.trace.guide)
            average.click()
            expected = numbers()
            for mode in ("lanes", "overlay", "overview"):
                panel.layout_buttons[mode].click()
                self.assertTrue(table.isVisible())
                self.assertTrue(panel.trend_controls.isVisible())
                self.assertFalse(panel.standard_stats.isVisible())
                self.assertFalse(panel._extra.isVisible())
                self.assertEqual(table.active, "average")
                self.assertEqual(numbers(), expected)
                self.assertEqual(panel.workspace.selected[0].guide[2:], (3.0,) * 4)
                self.assertEqual(interval.currentData(), 0.5)
            win.set_chart("shared")
            win.render()
            self.assertFalse(panel.standard_stats.isVisible())
            self.assertTrue(table.isVisible())
            self.assertFalse(average.isChecked())
            self.assertEqual(numbers(), expected)
            self.assertFalse(panel.trend_controls.isVisible())
            win.set_chart("chart")
            win.render()
            self.assertTrue(average.isChecked())

    def test_overview_ns_uses_the_same_estimator_unit_and_wait_state_as_the_toolbar(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = QSettings(str(Path(tmp, "prefs.ini")), QSettings.Format.IniFormat)
            win = Monitor(preferences=settings)
            self.addCleanup(win.close)
            win.session = Session("dc")
            win.show()
            table = win.panel.overview_stats
            ns = table.cells["ns"]

            def read(i):
                row = win.session.append(
                    Sample(i / 10, 0.005 + (i % 23) * 1e-8, "34401A", "VOLT:DC", "1 V", "V")
                )
                win.series = row.key
                win.feed_noise(row)

            def legacy():
                return win.measurement_frame("chart", win.span, 800, win.base_units, win.stat_digits, "NS")

            read(0)
            win.render()
            estimator = win.band_noise[win.series]
            self.assertFalse(estimator.ready)
            self.assertEqual(f"{ns.name.text()}  {ns.value.text()}", legacy()["extra_label"])
            ns.click()
            tile = next(iter(win.panel.workspace.overview.tiles.values()))
            self.assertIn("Waiting", tile.trace.annotation)
            self.assertIsNone(tile.trace.guide)
            self.assertFalse(tile.trace.smoothed)
            for i in range(1, 350):
                read(i)
            self.assertTrue(estimator.ready)
            value = estimator.value
            for win.span in (5, 300, 86400):
                for win.base_units in (True, False):
                    win.render()
                    reference = legacy()
                    self.assertEqual(ns.name.text(), reference["extra_label"])
                    self.assertEqual(ns.value.text(), reference["extra"])
                    self.assertEqual(ns.unit.text(), reference["extra_unit"])
                    self.assertIn(estimator.band_label, tile.trace.annotation)
                    self.assertIn(reference["extra"] + " " + reference["extra_unit"], tile.trace.annotation)
                    self.assertIs(win.band_noise[win.series], estimator)
                    self.assertEqual(estimator.value, value)
                    self.assertIsNone(tile.trace.guide)
            win.span = 5
            win.render()
            for mode in ("lanes", "overlay", "overview"):
                win.panel.layout_buttons[mode].click()
                trace = win.panel.workspace.selected[0]
                self.assertTrue(table.isVisible())
                self.assertEqual(table.active, "ns")
                self.assertIn(estimator.band_label, trace.annotation)
                self.assertEqual(trace.band_radius, value)
                self.assertTrue(trace.smoothed)
                self.assertEqual(table.count.text(), "N   51")
                table.cells["residual_rms"].click()
                residual = win.panel.workspace.selected[0]
                self.assertEqual(residual.smoothed, trace.smoothed)
                self.assertGreater(residual.band_radius, 0)
                self.assertFalse(residual.annotation)
                ns.click()
            ns.click()
            self.assertFalse(tile.trace.annotation)
            self.assertIsNone(tile.trace.band_radius)

    def test_microvolt_noise_has_its_own_display_unit_on_a_ten_volt_signal(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = QSettings(str(Path(tmp, "prefs.ini")), QSettings.Format.IniFormat)
            win = Monitor(preferences=settings)
            self.addCleanup(win.close)
            win.session = Session("dc")
            for i in range(10):
                win.series = win.session.append(Sample(i, 10.0, "34401A", "VOLT:DC", "10 V", "V")).key
            estimator = SimpleNamespace(ready=True, band_label="0.1–1 Hz", value=1.2344e-6)
            win.band_noise[win.series] = estimator
            table = win.panel.overview_stats
            ns = table.cells["ns"]
            ns.click()
            for base_units in (False, True):
                win.base_units = base_units
                for mode in ("chart", "shared", "spectrum", "xy", "histogram"):
                    win.set_chart(mode)
                    win.render()
                    self.assertEqual(win.panel._unit.text(), "V")
                    self.assertEqual(table.cells["average"].unit.text(), "V")
                    self.assertEqual((ns.value.text(), ns.unit.text()), ("1.234", "µV"))
                    self.assertIn("1.234 µV", ns.toolTip())
                    if mode == "chart":
                        trace = win.panel.workspace.selected[0]
                        self.assertEqual(trace.band_radius, estimator.value)
                        self.assertIn("1.234 µV", trace.annotation)
            for value, expected in ((75e-9, ("75", "nV")), (0.25e-9, ("<1", "nV")), (0.0025, ("2.5", "mV"))):
                estimator.value = value
                win.render()
                self.assertEqual((ns.value.text(), ns.unit.text()), expected)
                self.assertEqual(estimator.value, value)

    def test_temperature_uses_series_model_on_card_stats_and_plot(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = QSettings(str(Path(tmp, "prefs.ini")), QSettings.Format.IniFormat)
            monitor = Monitor(preferences=settings)
            self.addCleanup(monitor.close)
            monitor.session = Session("temperature")
            values = [24.8481, 24.8504]
            for i, raw in enumerate(values):
                monitor.series = monitor.session.append(
                    Sample(i, raw, "34970A", "TEMP", "AUTO", "°C", channel="101")
                ).key
            monitor.is_live_series = False
            monitor.render()
            card = monitor.rack.cards["main"].item
            self.assertEqual((card.title, card.reading, card.unit), ("34970A", "24.850", "°C"))
            self.assertEqual(monitor.panel._reading.text(), "24.850")
            self.assertEqual(
                [cell.value.text() for cell in monitor.panel.overview_stats.cells.values()],
                ["24.848", "24.849", "24.850", "0.002", "0.002", "+0.002", "0.000", "—"],
            )
            messages = []
            monitor.message = messages.append
            monitor.show_stats()
            self.assertIn("AVG   24.849 °C", messages[0])
            plot = monitor.panel._plot
            for divisions in (4, 6):
                low, high = plot._value_limits(values, "auto", divisions)
                self.assertLessEqual(low, min(values))
                self.assertGreaterEqual(high, max(values))
                fmt = plot._value_formatter(low, high, divisions)
                ticks = [low + (high - low) * i / divisions for i in range(divisions + 1)]
                self.assertEqual(len(set(map(fmt, ticks))), len(ticks))
                for tick in ticks:
                    self.assertEqual(fmt(tick), f"{tick:.3f}")
                    self.assertAlmostEqual(float(fmt(tick)), tick)
            monitor.is_live_series = True
            monitor.rel = 24.8505
            monitor.render()
            self.assertEqual(monitor.panel._reading.text(), "0.000")
            self.assertEqual([s.value for s in monitor.session.samples], values)

    def test_range_reaches_both_pages_for_live_and_archived_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = QSettings(str(Path(tmp, "prefs.ini")), QSettings.Format.IniFormat)
            monitor = Monitor(RECORDS / "noise_34410a.csv", preferences=settings)
            self.addCleanup(monitor.close)
            monitor.timer.stop()
            monitor.config = {}
            monitor.actual = {}
            cases = [
                ("DCV", "V", 0.012345, "100 mV", "012.345 000", "mV"),
                ("VOLT:AC", "V", 0.012345, "1 V", "0.012 345 00", "V"),
                ("VOLT:DC", "V", 0.012345, "AUTO", "012.345 000", "mV"),
                ("CURR:DC", "A", 1e-5, "100 µA", "010.000 000", "µA"),
                ("CURR:AC", "A", 0.000123456, "10 mA", "00.123 456 0", "mA"),
                ("RES", "Ω", 1234, "1e4 Ω", "01.234 000 0", "kΩ"),
                ("FRES", "Ω", 1e6, "10 MΩ", "01.000 000 0", "MΩ"),
                ("CAP", "F", 3.456e-9, "10 nF", "03.456 000 0", "nF"),
                ("CAP", "F", 3.456e-6, "1e-5 F", "03.456 000 0", "µF"),
                ("FREQ", "Hz", 1234.5, "100 mV", "1 234.500 00", "Hz"),
                ("PER", "s", 0.0005, "10 V", "500.000 000", "µs"),
                ("TEMP", "°C", 20.25, "100 Ω", "20.250 000 0", "°C"),
            ]
            for mode, unit, raw, label, expected_text, expected_unit in cases:
                with self.subTest(mode=mode, label=label):
                    monitor.session = Session("ranges")
                    monitor.series = monitor.session.append(
                        Sample(None, raw, "34410A", mode, label, unit, elapsed_s=0.1)
                    ).key
                    monitor.render()
                    self.assertEqual(monitor.panel._reading.text(), expected_text)
                    self.assertEqual(monitor.panel._unit.text(), expected_unit)
                    self.assertEqual(monitor.session.samples[0].value, raw)


if __name__ == "__main__":
    unittest.main()

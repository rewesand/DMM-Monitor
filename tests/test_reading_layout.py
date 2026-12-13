"""Verify fixed readout columns in a real Qt layout, including actual painted digits."""

import math
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFontDatabase, QFontMetrics
from PySide6.QtWidgets import QApplication

from dmm_monitor.frontpanel import DEVICE_COLORS, Panel
from dmm_monitor.spectrum import Spectrum


class ReadingLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])
        if not QFontDatabase.families() and "WINDIR" in os.environ:
            # The Windows offscreen plugin starts without the system fonts.
            fonts = Path(os.environ["WINDIR"], "Fonts")
            for name in ("bahnschrift.ttf", "segoeui.ttf"):
                QFontDatabase.addApplicationFont(str(fonts / name))

    def test_clear_removes_held_readings_and_plots_until_the_next_sample(self):
        panel = Panel()
        panel.show()
        self.addCleanup(panel.close)
        plot = panel._plot
        empty = "--.--- --- -"

        def verify_blank():
            fields = (panel._reading, *panel._stat_values)
            self.assertEqual([field.text() for field in fields], [empty] * len(fields))
            self.assertEqual(panel._extra.text(), "")
            self.assertEqual(panel._unit.text(), "")
            self.assertIsNone(plot.frozen_points)
            self.assertIsNone(plot._spectrum_hover)
            self.assertFalse(plot.has_measurements)
            image = plot.grab().toImage()
            black = image.copy()
            black.fill(Qt.GlobalColor.black)
            self.assertEqual(image, black)

        verify_blank()
        self.assertLess(panel.toolbar.y(), panel._plot.parentWidget().y())
        self.assertTrue(panel._tiles["type"].isVisible())
        self.assertFalse(panel.xy.isVisible())
        for mode in ("chart", "histogram", "spectrum"):
            with self.subTest(mode=mode):
                panel.set_plot_options(mode=mode)
                verify_blank()
                panel.set_measurements(
                    [(0, 0), (1, 1)],
                    reading="01.000 000 0",
                    unit="V",
                    minimum=0,
                    maximum=1,
                    average=0.5,
                    extra=0.5,
                    spectrum=Spectrum(
                        frequencies=(50.0, 100.0), asd=(2e-6, 3e-6), sample_rate=200.0, resolution=50.0
                    ),
                )
                self.assertEqual(panel._reading.text(), "01.000 000 0")
                self.assertTrue(plot.has_measurements)
                plot.grab()
                if mode == "spectrum":
                    self.assertIsNotNone(plot._spectrum_hover)
                panel.set_plot_options(held=True)
                self.assertTrue(plot.frozen_points)
                panel.clear_measurements(extra_label="RMS")
                self.assertFalse(panel._extra.isEnabled())
                verify_blank()

    def test_sign_does_not_move_digits_units_or_neighbours(self):
        panel = Panel()
        panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        panel.show()
        self.addCleanup(panel.close)
        panel.set_plot_options(mode="spectrum")
        for width, height in ((630, 400), (1180, 720), (1666, 900)):
            panel.resize(width, height)
            with self.subTest(width=width):
                reading, unit, stats = panel._reading, panel._unit, panel._stat_values
                widgets = (reading, unit, *stats, panel._top, panel.toolbar, panel._plot)
                geometry = images = None
                for text in ("00.000 000 1", "-00.000 000 1", "08.888 888 8", "OL"):
                    panel.set_measurements(
                        [],
                        reading=text,
                        reading_unit="V",
                        unit="nV",
                        minimum=text,
                        average=text,
                        maximum=text,
                    )
                    self.qt.processEvents()
                    self.qt.processEvents()
                    layout = [(w.geometry(), w.font().pixelSize()) for w in widgets]
                    if geometry is None:
                        geometry = layout
                        images = [w.grab().toImage() for w in (reading, *stats)]
                    else:
                        self.assertEqual(layout, geometry)
                    if text.startswith("-"):
                        for w, unsigned in zip((reading, *stats), images):
                            signed = w.grab().toImage()
                            self.assertNotEqual(signed, unsigned)
                            # At wide resolutions the sign can be right of the midpoint.
                            x = signed.width() - QFontMetrics(w.font()).horizontalAdvance("000 1")
                            self.assertEqual(
                                signed.copy(x, 0, x, signed.height()),
                                unsigned.copy(x, 0, x, unsigned.height()),
                            )

    def test_single_readout_preserves_active_id_and_plot_only_mode(self):
        panel = Panel()
        panel.resize(680, 440)
        panel.show()
        self.addCleanup(panel.close)
        panel.set_devices([{"id": str(i), "model": "34410A"} for i in range(7)], "1")
        self.qt.processEvents()
        self.assertEqual(tuple(panel._colors[str(i)] for i in range(4)), DEVICE_COLORS)
        self.assertGreater(panel._plot.height(), 150)
        colors = []
        panel.device_color_changed.connect(lambda key, color: colors.append((key, color)))
        with patch("dmm_monitor.frontpanel.QColorDialog.getColor", return_value=QColor("#fa47b2")):
            panel.swatch.click()
        self.assertEqual(colors, [("1", "#fa47b2")])
        panel.set_measurements([(0, 7), (1, 8)], reading="7.5", unit="V", plot_only=True)
        self.assertEqual(panel._reading.text(), "--.--- --- -")
        panel.set_traces([], omitted=2)
        self.assertIn("V", panel._axis_note.text())
        self.assertIn("2", panel._axis_note.text())
        self.assertTrue(panel._axis_note.isVisible())
        panel.set_plot_options(mode="xy")
        self.assertTrue(panel.xy.isVisible())
        self.assertFalse(panel._plot.isVisible())
        self.assertFalse(panel._axis_note.isVisible())
        panel.set_plot_options(mode="chart")
        self.assertTrue(panel._plot.isVisible())

    def test_colors_and_axes_across_chart_histogram_and_spectrum(self):
        panel = Panel()
        panel.resize(1050, 610)
        panel.show()
        self.addCleanup(panel.close)
        first = Spectrum(frequencies=(1.0, 2.0, 3.0), asd=(2e-6, 3e-6, 2e-6), sample_rate=6.0)
        second = Spectrum(frequencies=(5.0, 10.0, 15.0), asd=(2e-4, 3e-4, 2e-4), sample_rate=30.0)
        panel.set_plot_options(span=0, trace_color=DEVICE_COLORS[0])
        panel.set_measurements([(0.0, 0.0), (1.0, 0.1), (2.0, 0.0)], unit="V", spectrum=first)
        panel.set_traces(
            [
                {
                    "id": "second",
                    "color": DEVICE_COLORS[1],
                    "points": [(4.0, 1.0), (5.0, 1.2)],
                    "spectrum": second,
                }
            ],
            active_offset=2.0,
        )
        traces, start, end = panel._plot._visible_traces()
        self.assertEqual((start, end), (2.0, 5.0))
        self.assertEqual(traces[0][1][0], (2.0, 0.0))
        self.assertEqual(traces[1][1][0], (4.0, 1.0))
        for mode in ("chart", "histogram", "spectrum"):
            with self.subTest(mode=mode):
                panel.set_plot_options(mode=mode)
                self.qt.processEvents()
                image = panel._plot.grab().toImage()
                # The colored paths/bars must be inside the actual rendered plot.
                rgb = image.convertToFormat(image.Format.Format_RGB888)
                data = bytes(rgb.constBits())
                for color in DEVICE_COLORS[:2]:
                    self.assertIn(bytes.fromhex(color[1:]), data)
        self.assertGreaterEqual(panel._plot._spectrum_scale.limits[1], -3.53)
        self.assertAlmostEqual(panel._plot._spectrum_hover[2], math.log10(15))


if __name__ == "__main__":
    unittest.main()

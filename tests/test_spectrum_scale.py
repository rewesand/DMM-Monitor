import math
import unittest
from dataclasses import replace

from PySide6.QtWidgets import QApplication

from dmm_monitor.frontpanel import Panel
from dmm_monitor.spectrum import Spectrum


class SpectrumDensityScaleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.panel = Panel()
        self.addCleanup(self.panel.close)
        self.panel.set_plot_options(mode="spectrum")

    def spectrum(self, low=0.98e-9, high=0.95e-6):
        return Spectrum(
            frequencies=(1.0, 50.0, 100.0), asd=(low, high, low * 1.1), sample_rate=200, resolution=1
        )

    def draw(self, result, *, view="100 mV", base=False, unit="V"):
        self.panel.set_measurements(
            [],
            spectrum=result,
            spectrum_unit=unit,
            spectrum_base_units=base,
            spectrum_limits=(0.1, 100),
            spectrum_live_view=view,
        )
        plot = self.panel._plot
        plot.grab()
        scale = plot._spectrum_scale
        return scale.limits, scale.unit

    def test_decade_and_prefix_crossings_keep_grid_and_peak_position(self):
        initial = self.draw(self.spectrum())
        self.assertEqual(initial[1], "µV")
        for i in range(24):
            low, high = (0.94e-9, 0.96e-6) if i % 2 else (1.05e-9, 1.04e-6)
            self.assertEqual(self.draw(self.spectrum(low, high)), initial)
            lower, upper = initial[0]
            self.assertLessEqual(lower, math.log10(low))
            self.assertGreaterEqual(upper, math.log10(high))

    def test_spike_visible_immediately_and_repaints_do_not_age_it_out(self):
        initial = self.draw(self.spectrum())
        spike = self.draw(self.spectrum(1e-14, 1.1e-3))
        self.assertLessEqual(spike[0][0], -14)
        self.assertGreaterEqual(spike[0][1], math.log10(1.1e-3))
        self.assertEqual(spike[1], "mV")
        latest = self.spectrum()
        for _ in range(16):
            self.assertEqual(self.draw(latest), spike)
            self.assertEqual(self.draw(replace(latest, message="Previous spectrum")), spike)
        self.assertEqual(self.draw(Spectrum(message="Collecting samples")), spike)
        self.assertEqual(self.draw(self.spectrum(0, 0)), spike)
        for _ in range(6):
            self.assertEqual(self.draw(self.spectrum()), spike)
        self.assertEqual(self.draw(self.spectrum()), initial)

    def test_new_mode_or_units_recovers_immediately_and_archive_is_stateless(self):
        normal = self.spectrum()
        initial = self.draw(normal)
        self.draw(self.spectrum(1e-20, 2))
        self.assertEqual(self.draw(normal, view="1 V"), initial)
        self.assertEqual(self.draw(normal, view="1 V", base=True), (initial[0], "V"))
        self.assertEqual(self.draw(normal, unit="A")[1], "µA")
        archive = self.draw(normal, view=None)
        self.draw(self.spectrum(1e-20, 2), view=None)
        self.assertEqual(self.draw(normal, view=None), archive)
        self.assertEqual(self.draw(self.spectrum(0, 0), view=None), (None, "V"))


if __name__ == "__main__":
    unittest.main()

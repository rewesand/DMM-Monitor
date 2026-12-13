"""GUI regression tests for dense traces and instrument burst gaps."""

from unittest.mock import patch

import pytest
from gui_support import Monitor
from PySide6.QtCore import QSettings
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import QApplication

from dmm_monitor.device_view import DeviceView
from dmm_monitor.plots import MeasurementPlot
from dmm_monitor.session_data import Sample, Session


@pytest.fixture(scope="module")
def application():
    return QApplication.instance() or QApplication([])


def test_dense_trace_uses_cosmetic_lines_keeps_extrema_and_restores_pen(application):
    plot = MeasurementPlot()
    image = QImage(512, 120, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QColor("black"))
    points = [(i / 100, 54 + 10 * (i % 2)) for i in range(50000)]
    points[20020] = (200.2, 10)
    points[20030] = (200.3, 110)
    pen = QPen(QColor("lime"), 1.5)

    class Probe(QPainter):
        def drawPolyline(self, polyline):
            self.vertex_count = len(polyline)
            self.fast = self.pen().isCosmetic() and not self.testRenderHint(self.RenderHint.Antialiasing)
            super().drawPolyline(polyline)

    painter = Probe(image)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(pen)
        plot._draw_trace(painter, points, 0, 512, 512, float, float)
        assert painter.fast and painter.vertex_count <= 512 * 4
        assert painter.pen() == pen
        assert painter.testRenderHint(QPainter.RenderHint.Antialiasing)
    finally:
        painter.end()
    for y in (11, 109):
        assert image.pixelColor(200, y).green() > 0


@pytest.mark.parametrize("sweep", [True, False])
def test_no_stroke_across_rearm_or_sweep_boundary(application, sweep):
    session = Session()
    for i, t in enumerate((0.0, 0.01, 0.02, 0.03, 0.8, 0.81, 1.01, 1.02, 1.3, 1.31)):
        session.append(
            Sample(
                None,
                10 + i * 0.001,
                "34410A",
                "VOLT:DC",
                "10 V",
                "V",
                instrument_time=t,
                auto_rearm=True if i in (4, 8) else None,
            )
        )
    view = DeviceView(session=session, series=session.latest_key)
    span = 1 if sweep else 0
    frame = view.measurement_frame("chart", span, 800, False, 9, "RMS")
    runs = []

    class SweepProbe(MeasurementPlot):
        @staticmethod
        def _draw_run(painter, visible, x_pixel, y_pixel):
            runs.append([round(x, 3) for x, _ in visible])
            MeasurementPlot._draw_run(painter, visible, x_pixel, y_pixel)

    plot = SweepProbe()
    plot.resize(800, 360)
    plot.has_measurements = True
    plot.live_sweep = sweep
    plot.span = span
    plot.set_points(frame["points"], breaks=frame["breaks"])
    image = QImage(plot.size(), QImage.Format.Format_ARGB32_Premultiplied)
    plot.render(image)
    if sweep:
        assert runs == [[0.01, 0.02], [0.3, 0.31], [0.8, 0.81]]
    else:
        assert runs == [[0, 0.01, 0.02, 0.03], [0.8, 0.81, 1.01, 1.02], [1.3, 1.31]]


def test_incompatible_meter_keeps_readout_without_scanning_hidden_history(application, tmp_path):
    prefs = QSettings(str(tmp_path / "test.ini"), QSettings.Format.IniFormat)
    monitor = Monitor(preferences=prefs)
    try:
        monitor.series = monitor.session.append(Sample(0, 23.45, "34970A", "TEMP", "AUTO", "°C")).key
        v = DeviceView(model="34410A", measurements=monitor.measurements)
        v.series = v.session.append(Sample(0, 10.1, "34410A", "VOLT:DC", "10 V", "V")).key
        monitor.devices["voltage"] = v
        monitor.set_chart("shared")
        with patch.object(v.session, "series_window", wraps=v.session.series_window) as history:
            monitor.render()
            history.assert_not_called()
            card = monitor.rack.cards["voltage"].item
            assert float(card.reading.replace(" ", "")) == 10.1
            monitor.select_device("voltage")
            history.assert_called_once()
            assert monitor.panel._plot.points == ((0, 10.1),)
    finally:
        monitor.close()


def test_noise_backlog_is_processed_in_order_across_ticks(application, tmp_path):
    prefs = QSettings(str(tmp_path / "test.ini"), QSettings.Format.IniFormat)
    monitor = Monitor(preferences=prefs)
    try:
        device = monitor.hub.devices["main"]
        view = monitor.devices["main"]
        device.session = Session()
        device.is_live_series = True
        for i in range(5000):
            device.series = device.session.append(Sample(i, 10.0, "34410A", "VOLT:DC", "10 V", "V")).key
        times = []
        with patch.object(view, "feed_noise", side_effect=lambda s: times.append(s.timestamp)):
            assert view.sync(device)
            assert 0 < view.noise_offset < len(device.session.samples)
            for _ in range(10):
                if not view.sync(device):
                    break
        assert times == list(range(5000))
    finally:
        monitor.close()

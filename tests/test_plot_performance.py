"""GUI regression tests for dense traces and instrument burst gaps."""

from unittest.mock import patch

import pytest
from gui_support import Monitor
from PySide6.QtCore import QPointF, QSettings
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QApplication

from dmm_monitor.device_view import DeviceView
from dmm_monitor.plots import MeasurementPlot
from dmm_monitor.session_data import Sample, Session
from dmm_monitor.trace_renderer import TraceRenderer, _live_speed, _segments


@pytest.fixture(scope="module")
def application():
    return QApplication.instance() or QApplication([])


def _running(plc, period, channel=""):
    view = DeviceView(phase="running", is_live_series=True)
    for i in range(40):
        sample = Sample(
            0,
            10.0,
            "34410A",
            "VOLT:DC",
            "10 V",
            "V",
            channel,
            nplc=plc,
            instrument_time=i * period + (30 if i >= 35 else 0),
        )
        view.series = view.session.append(sample).key
    return view


def test_speed_uses_running_channels_only_and_bounded_raw_timestamps():
    slow = _running(100, 4)
    scanner = _running(10, 0.3, "101")
    for sample in _running(None, 0.01, "102").session.samples:
        scanner.session.append(sample)
    before_first_reading = DeviceView(phase="running", is_live_series=True, actual={"": {"nplc": 0.2}})
    excluded = [_running(0.02, 0.001) for _ in range(5)]
    excluded[0].phase = "ready"
    excluded[1].held = True
    excluded[2].is_live_series = False
    excluded[3].phase = "offline"
    excluded[4].awaiting_new_series = True
    with patch.object(scanner.session, "series", wraps=scanner.session.series) as series:
        assert _live_speed([slow, scanner, before_first_reading, *excluded]) == pytest.approx((0.2, 100))
        assert series.call_count == 2
        assert all(call.kwargs == {"limit": 17} for call in series.call_args_list)
    assert _live_speed([slow, *excluded]) == (100, 0.25)


@pytest.mark.parametrize("plc,period", [(0.02, 0.25), (None, 0.001)])
def test_compaction_requires_paint_pressure_and_recovers_without_flicker(application, plc, period):
    renderer = TraceRenderer()
    slow, fast = _running(100, 4), _running(plc, period)
    image = QImage(40, 40, QImage.Format.Format_ARGB32_Premultiplied)
    line = QPolygonF([QPointF(0, 7), QPointF(0.2, 2), QPointF(15, 3)])

    def frame(seconds, views):
        # Two tiles share the same frame budget. A cursor-only paint spends nothing.
        with (
            QPainter(image) as painter,
            patch(
                "dmm_monitor.trace_renderer.perf_counter", side_effect=(0, seconds / 2, 1, 1 + seconds / 2)
            ),
        ):
            renderer.draw(painter, line)
            renderer.draw(painter, line)
        renderer.begin_frame(views)
        return renderer.compact

    assert not frame(0.1, [slow])
    assert not frame(0.001, [slow, fast])
    assert frame(0.032, [slow, fast])
    assert frame(0.014, [slow, fast])
    for _ in range(4):
        assert frame(0.001, [slow, fast])
        renderer.begin_frame([slow, fast])
    assert not frame(0.001, [slow, fast])
    assert frame(0.032, [slow, fast])
    fast.held = True
    assert not frame(0.032, [slow, fast])


@pytest.mark.parametrize("scale", [1.0, 1.25, 1.5, 2.0])
@pytest.mark.parametrize("compact", [False, True])
def test_two_logical_pixels_before_and_after_old_cutoff(application, scale, compact):
    renderer = TraceRenderer()
    renderer.compact = compact
    for count in (95, 96, 97, 4096):
        image = QImage(round(480 * scale), round(20 * scale), QImage.Format.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(scale)
        image.fill(QColor("black"))
        with QPainter(image) as painter:
            painter.setPen(QPen(QColor("lime"), 0))
            line = QPolygonF([QPointF(i * 480 / (count - 1), 10.25) for i in range(count)])
            renderer.draw(painter, line)
        # Sample between joins and integrate fractional edge coverage.
        x = round(102.5 * scale)
        column = [image.pixelColor(x, y).greenF() for y in range(image.height())]
        assert any(0 < value < 1 for value in column)
        assert sum(column) / scale == pytest.approx(2, abs=0.25)


def test_busy_geometry_keeps_column_extrema_and_actual_inter_column_endpoints():
    points = [
        QPointF(x, y)
        for x, y in (
            (0.1, 3),
            (0.2, 8),
            (0.4, -2),
            (0.6, 4),
            (1.1, 6),
            (1.2, 6),
            (3.4, -8),
        )
    ]
    segments = _segments(points, True)
    assert segments == [points[i] for i in (2, 1, 3, 4, 4, 5, 5, 6)]


def test_clip_neighbours_do_not_replace_visible_extrema():
    history = Session()
    for i in range(2048):
        value = {64: 100, 66: 50, 70: -60, 2046: 48}.get(i, 0)
        history.append(Sample(i, value, "34410A", "VOLT:DC", "10 V", "V"))
    window = history.series_window(span=2047 - 65, plot_width=10)
    assert window[0].time_seconds == 64
    points = [(row.time_seconds, row.value) for row in window] + [(2048, 200)]
    visible = MeasurementPlot._envelope(points, 65, 2047, 4)
    assert {(64, 100), (66, 50), (70, -60), (2046, 48), (2048, 200)} <= set(visible)


@pytest.mark.parametrize("compact", [False, True])
def test_dense_trace_batches_segments_keeps_extrema_and_restores_pen(application, compact):
    plot = MeasurementPlot()
    plot.renderer.compact = compact
    image = QImage(512, 120, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QColor("black"))
    points = [(i / 100, 54 + 10 * (i % 2)) for i in range(50000)]
    points[20020] = (200.2, 10)
    points[20030] = (200.3, 110)
    pen = QPen(QColor("lime"), 1.5)

    class Probe(QPainter):
        def drawLines(self, lines):
            self.segments = len(lines) // 2
            assert not self.pen().isCosmetic() and self.pen().widthF() == 2
            assert self.testRenderHint(self.RenderHint.Antialiasing)
            super().drawLines(lines)

    painter = Probe(image)
    try:
        painter.setPen(pen)
        plot._draw_trace(painter, points, 0, 512, 512, float, float)
        assert 0 < painter.segments <= 512 * (2 if compact else 4)
        assert painter.pen() == pen
        assert not painter.testRenderHint(QPainter.RenderHint.Antialiasing)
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

    class SweepProbe(TraceRenderer):
        def draw_run(self, painter, visible, x_pixel, y_pixel):
            runs.append([round(x, 3) for x, _ in visible])
            super().draw_run(painter, visible, x_pixel, y_pixel)

    plot = MeasurementPlot(renderer=SweepProbe())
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

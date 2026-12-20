"""Offscreen checks for shared statistics on the independently scaled comparison chart."""

import os
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from dmm_monitor import trace_canvas
from dmm_monitor.trace_canvas import TraceCanvas


@pytest.fixture
def canvas():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    widget = TraceCanvas()
    widget.resize(640, 376)
    yield widget
    widget.close()
    app.processEvents()


def _trace(index=0, center=0.0, per_div=1.0, offset=0.0, **extra):
    return SimpleNamespace(
        key=("meter", str(101 + index)),
        label=f"Channel {101 + index}",
        function="DCV",
        value=f"{center:g} V",
        color="#ff8040" if index == 0 else "#75fabb",
        focused=index == 0,
        points=((0, center), (10, center)),
        breaks=(),
        center=center,
        per_div=per_div,
        offset=offset,
        format_value=lambda v: f"{v:g} V",
        point_at=lambda x: (x, center),
        value_at=lambda x: f"{center:g} V",
        **extra,
    )


def _pixel(image, x, y):
    ratio = image.devicePixelRatio()
    return image.pixelColor(round(x * ratio), round(y * ratio)).name()


@pytest.mark.parametrize(("mode", "count"), [("lanes", 2), ("lanes", 6), ("overlay", 2)])
def test_focusing_a_channel_leaves_the_background_and_left_margin_black(canvas, mode, count):
    traces = [_trace(i) for i in range(count)]
    for selected in (0, count - 1):
        for i, trace in enumerate(traces):
            trace.focused = i == selected
        canvas.set_traces(traces, mode, (0, 10))
        image = canvas.grab().toImage()
        band = canvas._band(selected)
        assert _pixel(image, 1, band.top() + 6) == "#000000"
        assert _pixel(image, band.left() + 9, band.top() + 6) == "#000000"


@pytest.mark.parametrize("mode", ["lanes", "overlay"])
@pytest.mark.parametrize("count", [2, 6])
def test_focus_does_not_change_traces_cursor_markers_or_annotations(canvas, mode, count):
    traces = [_trace(i, offset=(i - count / 2) / count) for i in range(count)]
    # Crossing lines also expose changes in Overlay drawing order.
    traces[-1].points = ((0, -1.5), (10, 0.5))
    traces[0].smoothed = (((0, -0.75), (10, 0.75)),)
    traces[0].band_radius = 0.12
    traces[0].annotation = "NS · 0.1–1 Hz"
    traces[-1].marker_points = ((4, 0.5),)
    canvas.set_traces(traces, mode, (0, 10))
    canvas.set_cursor(6)
    before = canvas.grab().toImage()
    layer = canvas._layer
    traces[0].focused, traces[-1].focused = False, True
    canvas.set_traces(traces, mode, (0, 10))
    assert canvas.grab().toImage() == before
    assert canvas._layer is layer
    assert traces[0].annotation in canvas.toolTip()
    # Verify a fresh render too, independently of the cached curves.
    canvas.set_traces((), mode, (0, 10))
    canvas.set_traces(traces, mode, (0, 10))
    canvas.set_cursor(6)
    assert canvas.grab().toImage() == before


@pytest.mark.parametrize("mode", ["lanes", "overlay"])
def test_markers_are_projected_with_each_channels_own_scale_and_offset(canvas, mode):
    first = _trace(0, 12, 0.125, 0.25, marker_points=((2.5, 12.125),))
    second = _trace(1, 0.5, 0.01, -0.5, marker_points=((7.5, 0.49),))
    canvas.set_traces((first, second), mode, (0, 10))
    image = canvas.grab().toImage()
    for index, (trace, fraction, divisions) in enumerate(((first, 0.25, 1.25), (second, 0.75, -1.5))):
        band = canvas._band(index)
        x = band.left() + fraction * band.width()
        y = band.center().y() - divisions * band.height() / 4
        assert _pixel(image, x, y) == trace.color


@pytest.mark.parametrize("mode", ["lanes", "overlay"])
def test_changing_only_a_guide_refreshes_the_layer_and_leaves_the_cursor_alone(canvas, mode):
    trace = _trace(guide=None, marker_points=None, smoothed=None, band_radius=None, annotation=None)
    canvas.set_traces((trace,), mode, (0, 10))
    box = canvas.plot_rect()
    canvas.set_cursor(8)
    original = canvas.grab().toImage()
    changes = []
    canvas.cursor_changed.connect(changes.append)

    def redraw():
        old_layer = canvas._layer
        canvas.set_traces((trace,), mode, (0, 10))
        image = canvas.grab().toImage()
        assert canvas._layer is not old_layer
        assert canvas.plot_rect() == box
        assert canvas.cursor_time == 8 and not changes
        return image

    trace.guide = (1, 9, 0.6, 0.6, 0.6, 0.6)
    assert redraw() != original
    trace.guide = None
    assert redraw() == original
    trace.marker_points = ((4, 1.2),)
    assert redraw() != original
    trace.marker_points = ()
    assert redraw() == original
    trace.smoothed = (((0, -0.8), (4, -0.7)), ((6, 0.7), (10, 0.9)))
    trend = redraw()
    assert trend != original
    trace.band_radius = 0.3
    assert redraw() != trend
    trace.band_radius = None
    assert redraw() == trend
    trace.smoothed = ()
    assert redraw() == original
    trace.annotation = "NS · 0.005–0.05 Hz\nBand-limited RMS   0.123 µV"
    assert redraw() != original
    assert trace.annotation in canvas.toolTip()
    trace.annotation = ""
    assert redraw() == original
    assert not canvas.toolTip()
    layer = canvas._layer
    canvas.set_cursor(4)
    canvas.grab()
    assert canvas._layer is layer


def test_residual_bands_keep_tiny_offsets_at_large_dc_levels_and_do_not_cross_lanes(canvas):
    level = 1e12
    trace = _trace(center=level, per_div=1e-6, smoothed=(((0, level), (4, level)), ((6, level), (10, level))))
    traces = (trace, _trace(1))
    canvas.set_traces(traces, "lanes", (0, 10))
    original = canvas.grab().toImage()
    first = canvas._band(0)
    trace.band_radius = 1e-6
    canvas.set_traces(traces, "lanes", (0, 10))
    band = canvas.grab().toImage()
    y = first.center().y() + 0.16 * first.height()
    x = first.left() + 0.15 * first.width()
    assert _pixel(band, x, y) != _pixel(original, x, y)
    assert _pixel(band, first.center().x(), y) == _pixel(original, first.center().x(), y)
    trace.band_radius = 5e-6
    canvas.set_traces(traces, "lanes", (0, 10))
    wide = canvas.grab().toImage()
    assert _pixel(wide, x, first.bottom() + 8) == _pixel(original, x, first.bottom() + 8)


@pytest.mark.parametrize("mode", ["lanes", "overlay"])
def test_click_on_a_guide_only_places_the_cursor(canvas, mode):
    trace = _trace(marker_points=((5, 1),))
    canvas.set_traces((trace,), mode, (0, 10))
    box = canvas.plot_rect()
    pos = QPoint(round(box.center().x()), round(box.center().y() - box.height() / 4))
    focused = []
    canvas.focus_requested.connect(focused.append)
    QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=pos)
    assert not focused
    assert canvas.cursor_time == 5


def test_overlay_all_bands_precede_all_curves_and_markers_follow_them(canvas, monkeypatch):
    traces = (_trace(marker_points=((5, 0),)), _trace(1, smoothed=(((0, 0), (10, 0)),)))
    order, projections = [], {}

    def background(painter, area, limits, project, trace):
        order.append("band")
        projections[trace.key] = (project, object())
        return projections[trace.key][1]

    def foreground(painter, area, project, trace, trend):
        order.append("markers")
        assert projections[trace.key] == (project, trend)

    monkeypatch.setattr(trace_canvas, "draw_background", background)
    monkeypatch.setattr(trace_canvas, "draw_foreground", foreground)
    monkeypatch.setattr(trace_canvas.MeasurementPlot, "_draw_run", lambda *args: order.append("curve"))
    canvas.set_traces(traces, "overlay", (0, 10))
    canvas.grab()
    assert order == ["band", "band", "curve", "curve", "markers", "markers"]

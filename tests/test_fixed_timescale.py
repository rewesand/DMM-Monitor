"""Verify fixed time spans on the actual Qt charts, using a synthetic live series."""

import os

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from dmm_monitor.device_view import DeviceView
from dmm_monitor.session_data import Sample
from dmm_monitor.trace_signals import TraceBoard
from dmm_monitor.trace_workspace import TraceWorkspace


@pytest.fixture
def chart():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    workspace = TraceWorkspace()
    workspace.resize(800, 500)
    workspace.show()
    board = TraceBoard()
    view = DeviceView(phase="running", is_live_series=True, color="#00ff00")

    def draw(mode, span, *times):
        for t in times:
            sample = Sample(1_700_000_000 + t, 1.0, view.model, "VOLT:DC", "10 V", "V", elapsed_s=t)
            view.series = view.session.append(sample).key
        board.mode = mode
        traces = board.update({"m": view}, {"m": "Meter"}, {"m": view.color}, "m", lambda _: "", span, 800)
        workspace.set_traces(traces, mode, board.limits)
        app.processEvents()
        return board.limits

    yield workspace, draw
    workspace.close()
    app.processEvents()


def test_overview_fills_from_first_sample_then_scrolls_and_can_change_span(chart):
    workspace, draw = chart

    def positions(span, limits, *times):
        assert draw("overview", span, *times) == limits
        (tile,) = workspace.overview.tiles.values()
        tile.grab()
        (line,) = tile._lines
        area = tile._geometry
        return [(point.x() - area.left()) / area.width() for point in line]

    assert positions(3600, (0, 3600), 0) == [0]
    assert positions(3600, (0, 3600), 900) == pytest.approx([0, 0.25])
    assert positions(1800, (0, 1800)) == pytest.approx([0, 0.5])
    assert positions(0, (0, 900)) == pytest.approx([0, 1])
    assert positions(3600, (0, 3600), 1800, 3600) == pytest.approx([0, 0.25, 0.5, 1])
    assert positions(3600, (900, 4500), 4500) == pytest.approx([0, 0.25, 0.75, 1])


@pytest.mark.parametrize("mode", ["lanes", "overlay"])
def test_quarter_hour_pixels_and_cursor_in_unfilled_hour(chart, mode):
    workspace, draw = chart
    draw(mode, 3600, 0, 900)
    canvas = workspace.canvas
    area = canvas.plot_rect()
    image = canvas.grab().toImage()
    ratio = image.devicePixelRatio()
    # Find the rightmost pixel of the flat green trace, excluding the label gutter.
    middle = round(area.center().y() * ratio)
    end = max(
        x
        for x in range(round(area.left() * ratio), round(area.right() * ratio))
        for y in range(middle - 2, middle + 3)
        if image.pixelColor(x, y).green() > 160
    )
    assert end / ratio == pytest.approx(area.left() + area.width() / 4, abs=2)

    QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=area.center().toPoint())
    assert canvas.cursor_time == pytest.approx(1800, abs=3600 / area.width())
    assert workspace.rows[0].reading.text() == "—"
    draw(mode, 3600, 1800, 3600)
    assert workspace.rows[0].reading.text() == workspace.selected[0].value
    assert draw(mode, 3600, 4500) == (900, 4500)
    assert canvas._x_pixel()(canvas.cursor_time) == pytest.approx(area.left() + area.width() / 4, abs=1)
    draw(mode, 3600, 6300)
    assert canvas.cursor_time is None

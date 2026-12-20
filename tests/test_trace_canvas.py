import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from dmm_monitor.panel_controls import device_color
from dmm_monitor.trace_canvas import TraceCanvas, _clock, _tick_labels


def trace(i=0, points=((0, 0), (10, 0)), *, breaks=(), center=0, per_div=1, offset=0):
    return SimpleNamespace(
        key=("meter", str(101 + i)),
        label=f"Channel {101 + i}",
        color=device_color(i),
        function="TEMP",
        unit="°C",
        value="20.000 °C",
        focused=i == 0,
        points=points,
        breaks=breaks,
        center=center,
        per_div=per_div,
        offset=offset,
        format_value=Mock(side_effect=lambda value: f"{value:.3f} °C"),
        point_at=Mock(return_value=None),
        value_at=Mock(return_value="—"),
    )


@pytest.fixture
def canvas():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    widget = TraceCanvas()
    widget.resize(600, 360)
    yield widget
    widget.close()
    app.processEvents()


def green_near(image, x, y):
    ratio = image.devicePixelRatio()
    px, py = round(x * ratio), round(y * ratio)
    return any(
        color.green() > 160 and color.red() < 60 and color.blue() < 60
        for color in (image.pixelColor(px + dx, py + dy) for dx in range(-2, 3) for dy in range(-2, 3))
    )


def test_lane_units_and_offset_use_four_divisions(canvas):
    temp = trace(points=((0, 20.001), (10, 20.001)), center=20, per_div=0.001, offset=0.5)
    volts = trace(1, points=((0, 7), (10, 7)), center=7, per_div=0.1, offset=-0.5)
    canvas.set_traces((temp, volts), "lanes", (0, 10))
    image = canvas.grab().toImage()
    pitch = canvas.plot_rect().height() / 8
    assert green_near(image, canvas.plot_rect().center().x(), canvas.lane_center(temp.key) - 1.5 * pitch)
    assert [c.args[0] for c in temp.format_value.call_args_list] == pytest.approx([19.9985, 19.9995, 20.0005])
    assert [c.args[0] for c in volts.format_value.call_args_list] == pytest.approx([6.95, 7.05, 7.15])


def test_half_step_temperature_offset_never_repeats_a_tick():
    line = trace(center=0, per_div=0.001, offset=0.5)
    line.format_value = Mock(return_value="20.000 °C")
    labels = _tick_labels(line)
    assert labels[0] == "20.000 °C"
    assert len(set(labels.values())) == 3


def test_lane_click_drag_and_shared_cursor_keys(canvas):
    traces = trace(), trace(1)
    canvas.set_traces(traces, "lanes", (2, 8))
    focus, positions = [], []
    canvas.focus_requested.connect(focus.append)
    canvas.cursor_changed.connect(positions.append)
    mid = canvas.plot_rect().center().toPoint()
    start = QPoint(mid.x(), round(canvas.lane_center(traces[1].key)))
    QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=start)
    assert positions == [5]
    assert not focus
    QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=QPoint(canvas.width() - 1, mid.y()))
    assert positions[-1] == 8
    assert not focus
    QTest.keyClick(canvas, Qt.Key.Key_Left)
    assert 5 < positions[-1] < 8
    QTest.keyClick(canvas, Qt.Key.Key_Home)
    assert positions[-1] == 2
    QTest.keyClick(canvas, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
    assert positions[-1] == pytest.approx(2 + 60 / canvas.plot_rect().width())
    QTest.keyClick(canvas, Qt.Key.Key_End)
    assert positions[-1] == 8
    QTest.keyClick(canvas, Qt.Key.Key_Escape)
    assert positions[-1] is canvas.cursor_time is None


@pytest.mark.parametrize("count", [2, 8])
def test_left_lane_label_selects_a_channel_without_moving_the_cursor(canvas, count):
    channels = [trace(i) for i in range(count)]
    canvas.set_traces(channels, "lanes", (0, 10))
    canvas.set_cursor(4)
    focus, positions = [], []
    canvas.focus_requested.connect(focus.append)
    canvas.cursor_changed.connect(positions.append)
    band = canvas._band(count - 1)
    label = QPoint(round(band.left() / 2), round(band.top() + 10))
    QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=label)
    assert focus == [channels[-1].key]
    assert not positions and canvas.cursor_time == 4
    QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=QPoint(canvas.width() - 2, label.y()))
    assert focus == [channels[-1].key]
    assert not positions


def test_overlay_click_on_a_visible_segment_only_moves_the_cursor(canvas):
    slope = trace(1, points=((1, 21), (9, 17)), center=20, per_div=2, offset=0.5)
    flat = trace(points=((0, 0.6), (10, 0.6)))
    canvas.set_traces((flat, slope), "overlay", (0, 10))
    focus = []
    canvas.focus_requested.connect(focus.append)
    mid = canvas.plot_rect().center().toPoint()
    QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=mid)
    assert not focus
    assert canvas.cursor_time == 5
    QTest.mouseClick(canvas, Qt.MouseButton.RightButton, pos=mid)
    assert canvas.cursor_time is None


@pytest.mark.parametrize("mode", ["lanes", "overlay"])
def test_click_inside_a_gap_only_moves_the_cursor(canvas, mode):
    paused = trace(points=((0, 0), (2, 0), (8, 0), (10, 0)), breaks=(8,))
    canvas.set_traces((paused,), mode, (1, 9))
    box = canvas.plot_rect()
    image = canvas.grab().toImage()
    assert green_near(image, box.left() + 8, box.center().y())
    assert green_near(image, box.right() - 8, box.center().y())
    assert not green_near(image, box.center().x(), box.center().y())
    focus = []
    canvas.focus_requested.connect(focus.append)
    QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=box.center().toPoint())
    assert not focus
    assert canvas.cursor_time == 5
    canvas.grab()
    paused.point_at.assert_called_with(5)


def test_cursor_survives_view_changes_and_expires_as_the_time_window_advances(canvas):
    channel = trace()
    canvas.set_traces((channel,), "lanes", (0, 10))
    canvas.set_cursor(6.5)
    notifications = []
    canvas.cursor_changed.connect(notifications.append)
    canvas.set_traces((channel,), "overlay", (5, 15))
    assert canvas.cursor_time == 6.5
    canvas.set_traces((channel,), "overlay", (7, 17))
    assert canvas.cursor_time is None
    assert notifications == [None]


def test_dense_readings_follow_cursor_and_unfocused_lines_keep_their_color(canvas):
    channels = tuple(trace(i, offset=1.5 - i * 3 / 19) for i in range(20))
    channels[0].focused = False
    channels[-1].focused = True
    canvas.set_traces(channels, "lanes", (0, 10))
    assert canvas.minimumHeight() >= 20 * 28
    assert canvas.lane_center(channels[-1].key) > canvas.lane_center(channels[0].key)
    assert canvas.lane_center(("missing", "")) is None
    canvas.set_cursor(4)
    canvas.grab()
    for channel in channels:
        channel.value_at.assert_called_with(4)
    canvas.set_traces(channels, "overlay", (0, 10))
    assert canvas.lane_center(channels[0].key) is None
    assert canvas.minimumHeight() < 200
    box = canvas.plot_rect()
    assert green_near(canvas.grab().toImage(), box.center().x(), box.center().y() - 1.5 * box.height() / 4)


def test_large_trace_cursor_uses_original_sample_and_reuses_cached_curve(canvas):
    line = trace(points=tuple((i * 0.001, (-1) ** i) for i in range(10_001)))
    line.point_at.return_value = (4.997, 0.5)
    canvas.set_traces((line,), "overlay", (0, 10))
    canvas.grab()
    layer = canvas._layer
    canvas.set_traces((SimpleNamespace(**vars(line)),), "overlay", (0, 10))
    canvas.set_cursor(5)
    image = canvas.grab().toImage()
    line.point_at.assert_called_with(5)
    assert canvas._layer is layer
    box = canvas.plot_rect()
    assert green_near(image, box.center().x(), box.center().y() - box.height() / 8)
    canvas.resize(420, 230)
    canvas.grab()
    assert canvas._layer is not layer
    layer = canvas._layer
    line.offset = 0.3
    canvas.set_traces((line,), "overlay", (0, 10))
    canvas.grab()
    assert canvas._layer is not layer


@pytest.mark.parametrize("mode", ["lanes", "overlay"])
def test_empty_channels_and_zero_duration(canvas, mode):
    canvas.resize(250, 174)
    channel = trace(points=())
    canvas.set_traces((channel,), mode, (0, 0))
    canvas.set_cursor(0)
    assert not canvas.grab().isNull()
    channel.point_at.assert_not_called()
    canvas.set_traces((), mode, (0, 1))
    assert canvas.cursor_time is None
    assert not canvas.grab().isNull()


def test_elapsed_axis_handles_fine_measurements_and_clock_rollover():
    assert _clock(0.0001234, "s", 6) == "0.000123"
    assert _clock(59.9998, "mm:ss", 3) == "01:00"
    assert _clock(3661.25, "h:mm:ss", 3) == "1:01:01.25"

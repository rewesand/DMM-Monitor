"""Integration checks for multiple inputs on one instrument and independent meters."""

from unittest.mock import patch

from gui_harness import MeterGuiTestCase
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from dmm_monitor.device_view import DeviceView
from dmm_monitor.session_data import Sample
from dmm_monitor.trace_signals import TraceBoard


def scanner():
    return DeviceView(model="34970A", color="#6fffd4")


def insert(view, wall, value, channel, elapsed, **extra):
    row = view.session.append(
        Sample(wall, value, view.model, "TEMP", "AUTO", "°C", str(channel), elapsed_s=elapsed, **extra)
    )
    if not view.series:
        view.series = row.key


def frames(board, devices, span=0, width=350):
    names = {k: v.model for k, v in devices.items()}
    colors = {k: v.color for k, v in devices.items()}
    return board.update(devices, names, colors, next(iter(devices)), lambda k: "", span, width)


def test_one_scan_clock_multiple_channels_packed_cursor_and_no_interpolation_in_pauses():
    view = scanner()
    board = TraceBoard()
    # The host received both readings at once, the instrument clock distinguishes them.
    insert(view, 1005, 23.5674, 101, 5, instrument_time=1)
    insert(view, 1005, 24.101, 102, 5, instrument_time=2)
    insert(view, 1005, 23.569, 101, 5, instrument_time=3)
    insert(view, 1005, 24.201, 102, 5, instrument_time=4)
    other = scanner()
    insert(other, 1004, 29.0, 101, 0)
    a, b, c = frames(board, {"scan": view, "other": other})
    assert a.key != c.key
    assert a.points == ((0.0, 23.5674), (2.0, 23.569))
    assert b.points == ((1.0, 24.101), (3.0, 24.201))
    assert c.points == ((3.0, 29.0),)
    assert a.value_at(0.2) == "23.567 °C"
    assert a.value_at(3.0) == b.value_at(0.5) == "—"
    assert a.value == "23.569 °C"
    assert board.limits == (0.0, 3.0)
    view.resets[view.series] = 1
    view.rel = 23.569
    a, b, c = frames(board, {"scan": view, "other": other})
    assert a.points == ((1.0, 0.0),)
    assert a.value_at(1.0) == "0.000 °C"
    assert b.value == "24.201 °C"


def test_dense_trace_uses_actual_readings_at_cursor_and_skips_acquisition_gaps():
    v = DeviceView()
    for i in range(5000):
        v.series = v.session.append(
            Sample(0, i * 1e-6, "34410A", "VOLT:DC", "10 V", "V", instrument_time=i / 1000)
        ).key
    v.session.append(Sample(0, 0.1, "34410A", "VOLT:DC", "10 V", "V", instrument_time=15.0, auto_rearm=True))
    board = TraceBoard()
    (trace,) = frames(board, {"meter": v}, width=140)
    assert len(trace.points) < 1000
    assert trace.point_at(0.012) == (0.012, 12 * 1e-6)
    assert trace.point_at(0.012) not in trace.points
    assert trace.point_at(7.0) is None
    assert trace.point_at(15.0) == (15.0, 0.1)
    assert trace.breaks == (15.0,)
    assert frames(board, {"meter": v}, width=140)[0].points is trace.points
    assert v.session.series_len(v.series) == 5001


def test_visibility_filter_skips_work_and_resets_after_replacing_history():
    board = TraceBoard()
    a, b = scanner(), scanner()
    insert(a, 1000, 25.25, 101, 0)
    insert(b, 1010, 21.5, 102, 0)
    devices = {"a": a, "b": b}
    board.mode = "overlay"
    left, right = frames(board, devices, span=5)
    assert not left.points and right.points
    board.toggle(left.key)
    board.toggle(right.key)
    with patch.object(a.session, "series_window", side_effect=AssertionError):
        left, right = frames(board, devices)
        assert not left.selected and right.selected
    board.toggle(left.key)
    board.set_scale(right.key, 0.1)
    board.set_offset(right.key, 0.4)
    left, right = frames(board, devices)
    assert not right.auto and right.center == 21.5 and right.per_div == 0.1
    assert right.origin_label == "21.460 °C"
    assert left.offset == 0 and left.auto
    assert right.value == "21.500 °C"
    insert(b, 1011, 22.0, 102, 1)
    assert frames(board, devices)[1].center == 21.5
    b2 = scanner()
    insert(b2, 1020, 39.7, 102, 0)
    left, right = frames(board, {"a": a, "b": b2})
    assert right.auto and right.center == 39.7 and right.offset == 0


class ChannelMonitorTests(MeterGuiTestCase):
    def test_english_layout_names_and_user_labels_are_independent(self):
        win = self.window = self.open_monitor()
        self.assertEqual(
            [b.text() for b in win.panel.layout_buttons.values()], ["Overview", "Lanes", "Overlay"]
        )
        meter = self.add_meter(1, "34970A")
        key = (meter, win.series.channel)
        custom = "\u0421\u0442\u043e\u0439\u043a\u0430 1"
        with patch("dmm_monitor.engine_gui.QInputDialog.getText", return_value=(custom, True)) as dialog:
            win.rack.channel_rename_requested.emit(key)
        self.assertEqual(dialog.call_args.args[1:3], (f"Channel {key[1]}", "Channel name"))
        win.panel.layout_buttons["lanes"].click()
        self.assertIn(custom, win.board.traces[key].label)
        self.assertIn("Ctrl+click", win.rack.cards[meter].signal_buttons[key].toolTip())

    def test_select_and_compare_twenty_without_reconfiguring_instruments(self):
        win = self.window = self.open_monitor()
        meter = self.add_meter(1, "34410A")
        scan = self.add_meter(
            2,
            "34970A",
            function="TEMP",
            channels=list(range(101, 121)),
            extra={"temperature_sensor": "NTC 10000"},
        )
        self.wait_for(lambda: len(win.session.keys) == 20, "one scan of twenty inputs")
        win.tick()
        win.render()
        board, workspace = win.board, win.panel.workspace
        self.assertEqual(len(board.traces), 21)
        self.assertTrue(all(t.points for t in board.traces.values()))
        self.assertEqual({k for k, node in self.hub.devices.items() if node.link}, {meter, scan})
        keys = (meter, scan)
        before = {k: self.status(k) for k in keys}
        rack = win.rack
        ch = (scan, "102")
        workspace.overview.tiles[ch].click()
        self.assertFalse(rack.cards[scan].signal_buttons[ch].isChecked())
        rack.cards[scan].signal_buttons[ch].click()
        self.assertTrue(workspace.overview.tiles[ch].isChecked())
        QTest.mouseClick(
            workspace.overview.tiles[ch], Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier
        )
        self.assertEqual([t.key for t in workspace.selected], [ch])
        with patch("dmm_monitor.engine_gui.QInputDialog.getText", return_value=("Rack", True)):
            QTest.mouseClick(rack.cards[scan].signal_buttons[ch], Qt.MouseButton.RightButton)
        self.assertIn("Rack", board.traces[ch].label)
        self.assertEqual(win._channel_name(ch), "Rack")
        rack.signal_bar.presets["active"].click()
        self.assertEqual(len(workspace.selected), 20)
        rack.signal_bar.presets["first10"].click()
        self.assertEqual(len(workspace.selected), 10)
        rack.signal_bar.presets["all"].click()
        rack.signal_bar.compare.click()
        self.assertEqual(workspace.mode, "lanes")
        self.assertEqual(len(workspace.canvas.traces), 21)
        self.assertEqual({trace.unit for trace in workspace.selected}, {"V", "°C"})
        self.assertFalse(win.panel._axis_note.isVisible())
        workspace.focus_combo.setCurrentIndex(4)
        self.assertEqual(win.series.channel, "104")
        self.assertEqual(win.active_id, scan)
        row = workspace.rows[0]
        row.scale.setCurrentIndex(row.scale.findData(0.1))
        row.offset.setValue(-3)
        win.panel.layout_buttons["overlay"].click()
        self.assertEqual(workspace.mode, "overlay")
        self.assertEqual(board.traces[scan, "104"].offset, -0.3)
        self.assertEqual(board.traces[scan, "104"].per_div, 0.1)
        self.assertEqual(board.traces[scan, "103"].offset, 0.0)
        win.panel.layout_buttons["overview"].click()
        self.assertEqual(len(workspace.overview.tiles), 21)
        self.wait_for(
            lambda: all(self.status(k)["total"] > before[k]["total"] for k in keys), "more readings"
        )
        for key in keys:
            now = self.status(key)
            self.assertEqual(now["session_id"], before[key]["session_id"])
            self.assertEqual(now["session_config"], before[key]["session_config"])
            self.assertEqual(now["phase"], "running")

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


def test_common_window_keeps_first_visible_peak_when_another_meter_advances():
    board = TraceBoard()
    a, b = scanner(), scanner()
    for i in range(4096):
        insert(a, 1000 + i, {64: 100, 66: 50, 70: -60}.get(i, 0), 101, i)
    insert(b, 1000, 0, 102, 0)
    before = a.session.stats()
    for t, expected_left, peak in ((4095, 55, 100), (4105, 65, 50)):
        insert(b, 1000 + t, 0, 102, t)
        first, _ = frames(board, {"a": a, "b": b}, span=4040, width=140)
        left = board.limits[0]
        assert left == expected_left
        visible = [value for time, value in first.points if time >= left]
        assert min(visible) == -60
        assert max(visible) == peak
        assert first.points[0][0] == left - 1
        assert a.session.stats() == before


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


def test_lane_reset_returns_drifted_scanner_to_latest_valid_reading_at_five_microvolts_per_division():
    board = TraceBoard()
    board.mode = "lanes"
    scan = scanner()
    devices = {"scan": scan}

    def append(t, value):
        row = Sample(1000 + t, value, scan.model, "VOLT:DC", "10 V", "V", "101", elapsed_s=t)
        scan.series = scan.session.append(row).key
        return frames(board, devices, span=1800)[0]

    first = append(0, 10.000400)
    board.set_scale(first.key, 5e-6)
    append(10, 10.000460)
    drifted = append(20, 10.000465)
    assert drifted.center == first.center
    append(21, None)
    board.recenter_lanes(board.lane_targets())
    centered = frames(board, devices, span=1800)[0]
    assert centered.center == 10.000465
    assert centered.per_div == 5e-6
    assert not centered.auto
    assert append(22, 10.000467).center == centered.center


def test_lane_reset_keeps_auto_and_skips_a_replacement_session_during_confirmation():
    board = TraceBoard()
    board.mode = "lanes"
    devices = {"one": scanner(), "two": scanner()}
    for view in devices.values():
        insert(view, 1000, 23.0, 101, 0)
    a, b = frames(board, devices)
    board.set_offset(a.key, 0.4)
    targets = board.lane_targets()
    devices["two"] = scanner()
    insert(devices["two"], 1000, 24.0, 101, 0)
    frames(board, devices)
    board.set_offset(b.key, -0.5)
    board.recenter_lanes(targets)
    insert(devices["one"], 1001, 25.0, 101, 1)
    a, b = frames(board, devices)
    assert a.auto and a.center == 24.0 and a.offset == 0
    assert b.offset == -0.5


def test_offline_history_does_not_shift_overview_but_open_archives_still_plot():
    board = TraceBoard()
    old, live, archive = scanner(), scanner(), scanner()
    old.is_live_series = live.is_live_series = True
    live.phase = "running"
    insert(old, 1000, 20, 101, 0)
    insert(live, 2000, 21, 101, 0)
    insert(archive, 2001, 22, 101, 0)
    devices = {"old": old, "live": live, "archive": archive}
    previous, current, opened = frames(board, devices)
    assert previous.offline and previous.value == "20.000 °C" and not previous.points
    assert current.points == ((0.0, 21.0),)
    assert not opened.offline and opened.points == ((1.0, 22.0),)
    assert board.limits == (0.0, 1.0)
    for board.mode in ("lanes", "overlay"):
        assert all(t.points for t in frames(board, devices))
        assert board.limits == (0.0, 1001.0)


def test_hidden_signal_never_sets_the_overview_time_window_or_erases_history():
    board = TraceBoard()
    near, distant = scanner(), scanner()
    insert(near, 1000, 20.0, 101, 0)
    insert(near, 1001, 21.0, 101, 1)
    insert(distant, 2000, 30.0, 102, 0)
    devices = {"one": near, "two": distant}
    first, second = frames(board, devices, span=5)
    assert not first.points and second.points
    board.select("active", "one")
    with patch.object(distant.session, "series_window", side_effect=AssertionError):
        first, second = frames(board, devices, span=5)
    assert board.limits == (0.0, 5.0)
    assert first.points == ((0.0, 20.0), (1.0, 21.0))
    assert not second.points and not second.selected
    board.select("all", "one")
    assert frames(board, devices)[1].points == ((1000.0, 30.0),)


def test_overview_first_ten_skips_offline_channels_and_keeps_channel_colours():
    old, active = scanner(), scanner()
    old.is_live_series = True
    for channel in range(101, 113):
        insert(old, 0, 20, channel, 0)
        insert(active, 0, 30, channel, 0)
    devices = {"old": old, "active": active}
    board = TraceBoard()
    initial = {trace.key: trace.color for trace in frames(board, devices)}
    board.select("first10", "active")
    traces = frames(board, devices)
    assert [t.key for t in traces if t.selected] == [("active", str(i)) for i in range(101, 111)]
    assert all(t.color == initial[t.key] for t in traces)
    board.focus = "active", "106"
    assert all(t.color == initial[t.key] for t in frames(board, devices))


def test_active_only_tracks_changing_scan_list_and_never_substitutes_a_different_meter():
    board = TraceBoard()
    scan, other = scanner(), scanner()
    insert(other, 3000, 24.0, 101, 0)
    devices = {"scan": scan, "other": other}
    frames(board, devices)
    board.select("active", "scan")
    assert not any(t.selected for t in frames(board, devices))
    for ch in (101, 102, 103):
        insert(scan, 1000, 22.0, ch, 0)
        traces = frames(board, devices, span=3600)
        assert [t.key for t in traces if t.selected] == [("scan", str(i)) for i in range(101, ch + 1)]
        assert board.limits == (0.0, 3600.0)
    board.clear_history()
    assert len([t for t in frames(board, devices) if t.selected]) == 3
    assert [t.key for t in frames(board, dict(reversed(devices.items()))) if t.selected] == [("other", "101")]
    board.toggle(("scan", "102"), solo=True)
    assert not board.follow_active
    assert [t.key for t in frames(board, devices) if t.selected] == [("scan", "102")]


class ChannelMonitorTests(MeterGuiTestCase):
    def test_time_chosen_before_connecting_survives_start_and_uses_actual_duration_for_stats(self):
        win = self.window = self.open_monitor()
        win.panel._tiles["time"].click()
        menu = win.panel._choice_menu
        next(action for action in menu.actions() if action.text() == "1 h").trigger()
        menu.close()
        self.assertEqual(win.span, 3600)
        self.add_meter(1, "34410A")
        self.wait_for(lambda: len(win.session.samples) >= 3, "readings in the first hour")
        win.render()
        self.assertEqual(win.board.limits, (0.0, 3600.0))
        self.assertNotIn("1 h", win.panel.overview_stats.duration.text())
        self.assertLess(win.panel.workspace.selected[0].last_x, 60)

    def test_guides_are_exclusive_and_never_hold_or_restart_a_running_meter(self):
        win = self.window = self.open_monitor()
        other = self.add_meter(1, "34410A")
        live = self.add_meter(2, "34401A")
        self.wait_for(lambda: len(win.session.samples) > 5, "samples for trend")
        panel = win.panel
        panel.layout_buttons["overview"].click()
        table, controls = panel.overview_stats, panel.trend_controls
        before = self.status(live)
        self.assertIsNone(table.active)
        win.span = 86400
        for i, (name, button) in enumerate(table.cells.items()):
            button.setFocus()
            QTest.keyClick(button, (Qt.Key.Key_Space, Qt.Key.Key_Return)[i % 2])
            self.assertEqual(table.active, name)
            self.assertEqual(sum(b.isChecked() for b in table.cells.values()), 1)
            current = win.board.traces[live, ""]
            self.assertIsNone(win.board.traces[other, ""].guide)
            self.assertFalse(win.board.traces[other, ""].smoothed)
            self.assertTrue(controls.isVisible())
            if name in ("drift_span", "trend_delta", "residual_rms"):
                self.assertIsNone(current.guide)
                self.assertTrue(current.smoothed)
                if name == "drift_span":
                    controls.interval.setCurrentIndex(controls.interval.findData(60))
                    self.assertEqual(controls.interval.currentText(), "1 min")
                self.assertEqual(len(current.marker_points), 2 if name == "trend_delta" else 0)
                self.assertEqual(current.band_radius is not None, name == "residual_rms")
            elif name == "ns":
                self.assertTrue(current.annotation.startswith("NS "))
                self.assertIn("RMS", current.annotation)
                self.assertFalse(current.smoothed)
                self.assertIsNone(current.guide)
                self.assertFalse(current.marker_points)
            else:
                self.assertFalse(current.smoothed)
                self.assertIsNotNone(current.guide)
                self.assertEqual(len(current.marker_points), int(name in ("minimum", "maximum")))
        button.click()
        self.assertIsNone(table.active)
        self.assertIsNone(win.board.traces[live, ""].guide)
        self.wait_for(lambda: self.status(live)["total"] > before["total"], "continued measurement")
        after = self.status(live)
        for key in ("session_id", "phase", "held", "pause_requested", "csv_path", "session_config"):
            self.assertEqual(after[key], before[key])

    def test_overview_follows_connections_without_changing_comparison_or_history(self):
        win = self.window = self.open_monitor()
        meter = self.add_meter(1, "34410A")
        scan = self.add_meter(2, "34970A")
        live = self.add_meter(3, "34401A")
        workspace, rack = win.panel.workspace, win.rack
        win.panel.layout_buttons["overview"].click()
        rack.signal_bar.presets["all"].click()
        self.assertEqual(len(workspace.overview.tiles), 3)
        rack.signal_bar.presets["active"].click()
        self.assertEqual(list(workspace.overview.tiles), [(live, "")])
        self.assertEqual(rack.signal_bar.count.text(), "1 of 3")
        self.assertEqual([t.key for t in workspace.selected], [(live, "")])
        self.assertFalse(rack.cards[meter].signal_buttons[meter, ""].isChecked())
        self.assertTrue(rack.cards[live].signal_buttons[live, ""].isChecked())
        for mode in ("lanes", "overlay", "overview"):
            win.panel.layout_buttons[mode].click()
            self.assertEqual([t.key for t in workspace.selected], [(live, "")])
        rack.signal_bar.presets["all"].click()
        self.assertEqual(len(workspace.overview.tiles), 3)
        series_id = self.status(live)["session_id"]
        for key in (meter, scan):
            win.select_device(key)
            rack.actions["link"].trigger()
            self.wait_for(lambda: win.phase == "offline", "disconnect")
        self.assertEqual(list(workspace.overview.tiles), [(live, "")])
        self.assertEqual(set(rack.cards), {meter, scan, live})
        history = win.devices[meter].session
        self.assertGreater(len(history.samples), 0)
        rack.signal_bar.presets["all"].click()
        for mode in ("lanes", "overlay"):
            win.panel.layout_buttons[mode].click()
            self.assertEqual(len(workspace.canvas.traces), 3)
        win.panel.layout_buttons["overview"].click()
        self.assertEqual(list(workspace.overview.tiles), [(live, "")])
        self.assertIs(win.devices[meter].session, history)
        rack.buttons["link"].click()
        self.wait_for(lambda: win.phase == "running" and win.visible_series, "scanner reconnect")
        self.assertEqual({k[0] for k in workspace.overview.tiles}, {live, scan})
        self.assertEqual(self.status(live)["session_id"], series_id)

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
        button = rack.cards[scan].signal_buttons[ch]
        for modifier in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ControlModifier):
            QTest.mouseClick(workspace.overview.tiles[ch], Qt.MouseButton.LeftButton, modifier)
            self.assertTrue(button.isChecked())
            self.assertEqual(len(workspace.overview.tiles), 21)
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.assertFalse(button.isChecked())
        self.assertNotIn(ch, workspace.overview.tiles)
        self.assertEqual(len(workspace.overview.tiles), 20)
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.assertIn(ch, workspace.overview.tiles)
        QTest.mouseClick(button, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(list(workspace.overview.tiles), [ch])
        self.assertEqual([t.key for t in workspace.selected], [ch])
        with patch("dmm_monitor.engine_gui.QInputDialog.getText", return_value=("Rack", True)):
            QTest.mouseClick(rack.cards[scan].signal_buttons[ch], Qt.MouseButton.RightButton)
        self.assertIn("Rack", board.traces[ch].label)
        self.assertEqual(win._channel_name(ch), "Rack")
        rack.signal_bar.presets["active"].click()
        self.assertEqual(len(workspace.selected), 20)
        self.assertEqual({key[0] for key in workspace.overview.tiles}, {scan})
        rack.signal_bar.presets["first10"].click()
        self.assertEqual(len(workspace.selected), 10)
        self.assertEqual(len(workspace.overview.tiles), 10)
        rack.signal_bar.presets["all"].click()
        self.assertEqual(len(workspace.overview.tiles), 21)
        win.panel.layout_buttons["lanes"].click()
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

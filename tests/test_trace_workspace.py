"""Comparison controls, responsive overview and shared cursor without hardware."""

import gc
import os
import unittest
import weakref
from dataclasses import dataclass, replace

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QFontMetricsF
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from dmm_monitor.session_data import Session
from dmm_monitor.trace_workspace import TraceWorkspace, _fit_number, _spark_lines


@dataclass
class _Trace:
    key: tuple[str, str]
    label: str
    session: Session
    selected: bool = True
    offline: bool = False
    focused: bool = False
    function: str = "TEMP"
    unit: str = "°C"
    color: str = "#64befe"
    value: str = "23.450 °C"
    points: tuple = ((0, 23.45), (1, 23.46), (2, 23.44))
    breaks: tuple = ()
    center: float = 23.45
    per_div: float = 0.05
    offset: float = 0
    scale_label: str = "0.05 °C/div"
    origin_label: str = "23.450 °C"
    scales: tuple = ((0.01, "0.01 °C/div"), (0.05, "0.05 °C/div"))
    auto: bool = True

    def format_value(self, value):
        return f"{value:.3f} °C"

    def point_at(self, x):
        return next((point for point in self.points if point[0] == x), None)

    def value_at(self, x):
        point = self.point_at(x)
        return self.format_value(point[1]) if point else "—"


def _signals(count):
    session = Session()
    return tuple(
        _Trace(("meter", str(i)), f"{i} · Rack · 34970A", session, focused=i == 101)
        for i in range(101, 101 + count)
    )


class TraceWorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.workspace = TraceWorkspace()
        self.workspace.resize(750, 510)
        self.workspace.show()
        self.addCleanup(self.workspace.close)

    def show(self, traces, mode):
        self.workspace.set_traces(traces, mode, (0, 2))
        self.qt.processEvents()
        self.qt.processEvents()

    def test_overview_reuses_buttons_preserves_scroll_and_emits_channel_key(self):
        board = self.workspace
        traces = _signals(20)
        self.show(traces, "overview")
        tiles = dict(board.overview.tiles)
        self.assertEqual(len(tiles), 20)
        bar = board.grid_scroll.verticalScrollBar()
        self.assertEqual(bar.maximum(), 0)
        self.assertEqual(len({tile.x() for tile in tiles.values()}), 4)
        board.resize(410, 290)
        self.qt.processEvents()
        self.assertGreater(bar.maximum(), 0)
        bar.setValue(110)
        updated = tuple(replace(t, value="22.000 °C", selected=i != 2) for i, t in enumerate(traces))
        self.show(updated, "overview")
        self.assertEqual(board.overview.tiles, tiles)
        self.assertEqual(bar.value(), 110)
        toggled = []
        board.signal_toggled.connect(toggled.append)
        tile = tiles[updated[2].key]
        self.assertFalse(tile.isChecked())
        self.assertEqual(tile.accessibleDescription(), updated[2].value)
        tile.click()
        self.assertEqual(toggled, [("meter", "103")])

    def test_one_and_two_overview_signals_use_available_space(self):
        signals = _signals(2)
        self.show(signals[:1], "overview")
        first = self.workspace.overview.tiles[signals[0].key]
        self.assertGreater(first.width(), 700)
        self.show(signals, "overview")
        second = self.workspace.overview.tiles[signals[1].key]
        self.assertEqual(first.y(), second.y())
        self.assertLess(first.geometry().right(), second.x())
        self.assertLessEqual(abs(first.width() - second.width()), 1)

    def test_voltage_digits_and_units_remain_visible_at_five_columns(self):
        board = self.workspace
        board.resize(837, 505)
        traces = _signals(22)
        numbers = ("10.001 018 1 V", "07.000 860 3 V", "-10.000 000 0 mV")
        self.show(tuple(replace(t, value=numbers[i % 3]) for i, t in enumerate(traces)), "overview")
        tiles = board.overview.tiles.values()
        self.assertEqual(len({t.x() for t in tiles}), 5)
        for tile in tiles:
            width = tile.width() - 20
            font, label, stretch = _fit_number(tile.trace.value, 20, width, tile)
            self.assertEqual(label.replace(" ", ""), tile.trace.value.replace(" ", ""))
            self.assertLessEqual(QFontMetricsF(font, tile).horizontalAdvance(label) * stretch, width)

    def test_selected_order_cursor_and_focus(self):
        w = self.workspace
        a, b, c = _signals(3)
        self.show((c, replace(b, selected=False), a), "lanes")
        self.assertEqual(w.canvas.traces, (c, a))
        self.assertEqual([h.text() for h in w.headers], ["Signal", "Reading", "Y scale", "Y offset (div)"])
        self.assertEqual(w.rows[0].scale.currentText(), "Auto · 0.05 °C/div")
        self.assertEqual(w.canvas.accessibleName(), "Channel chart")
        self.assertFalse(w.focus_combo.isVisible())
        self.assertTrue(w.rows[1].scale.isVisible())
        self.assertFalse(w.rows[2].scale.isVisible())
        self.assertEqual(w.rows[0].reading.text(), c.value)
        w.canvas.set_cursor(1.0)
        self.assertEqual(w.headers[1].text(), "At cursor")
        self.assertEqual(w.rows[1].reading.text(), "23.460 °C")
        w.canvas.set_cursor(None)
        self.assertEqual(w.rows[1].reading.text(), a.value)
        focused = []
        w.focus_requested.connect(focused.append)
        w.rows[0].name.click()
        w.canvas.focus_requested.emit(a.key)
        self.assertEqual(focused, [c.key, a.key])

    def test_scale_and_offset_emit_only_user_changes_and_survive_live_refresh(self):
        w = self.workspace
        scales, offsets = [], []
        w.scale_requested.connect(lambda *args: scales.append(args))
        w.offset_requested.connect(lambda *args: offsets.append(args))
        traces = _signals(3)
        self.show(traces, "overlay")
        row = w.rows[1]
        self.assertEqual(row.origin.text(), "0 = 23.450 °C")
        row.scale.setCurrentIndex(1)
        row.offset.setValue(-3)
        updated = replace(traces[1], offset=-0.3, per_div=0.01, auto=False, origin_label="23.453 °C")
        row.offset.setFocus()
        self.show((traces[0], updated, traces[2]), "overlay")
        self.assertTrue(row.offset.hasFocus())
        self.assertEqual(row.number.text(), "-0.3")
        self.assertLess(row.number.geometry().right(), row.adjust.width())
        self.assertEqual(row.origin.text(), "0 = 23.453 °C")
        self.assertEqual(scales, [(updated.key, 0.01)])
        self.assertEqual(offsets, [(updated.key, -0.3)])
        row.scale.setCurrentIndex(0)
        QTest.mouseDClick(row.offset, Qt.MouseButton.LeftButton)
        self.assertEqual(scales[-1], (updated.key, None))
        self.assertEqual(offsets[-1], (updated.key, 0))

    def test_dense_view_scrolls_to_focused_lane_without_rebuilding_controls(self):
        board = self.workspace
        traces = _signals(20)
        self.show(traces, "lanes")
        chooser = board.focus_combo
        self.assertTrue(chooser.isVisible())
        self.assertEqual(chooser.accessibleName(), "Focus signal")
        self.assertEqual(chooser.count(), 20)
        targets = []
        board.focus_requested.connect(targets.append)
        chooser.setCurrentIndex(19)
        self.assertEqual(targets, [traces[19].key])
        bar = board.scroll.verticalScrollBar()
        self.assertGreater(bar.value(), 0)
        selected = tuple(replace(t, focused=i == 19) for i, t in enumerate(traces))
        before = bar.value()
        self.show(selected, "lanes")
        self.assertEqual(board.rows[0].trace.key, traces[19].key)
        self.assertEqual(chooser.currentIndex(), 19)
        self.assertEqual(bar.value(), before)
        self.assertFalse(board.rows[1].scale.isVisible())
        self.assertEqual(targets, [traces[19].key])

    def test_narrow_selection_and_empty_hint(self):
        board = self.workspace
        board.resize(350, 295)
        self.show(_signals(2), "overlay")
        self.assertTrue(board.focus_combo.isVisible())
        row = board.rows[0]
        self.assertLess(row.reading.y(), row.scale.y())
        self.assertEqual(row.scale.y(), row.adjust.y())
        self.assertGreater(row.scale.width(), 100)
        self.show((), "lanes")
        self.assertIn("Ctrl+O", board.empty.text())
        self.assertTrue(board.empty.isVisible())
        self.assertFalse(board.editor.isVisible())

    def test_hidden_pages_and_replaced_rows_release_previous_recording(self):
        for mode, next_mode, count in (
            ("overview", "lanes", 3),
            ("lanes", "overview", 3),
            ("overlay", "lanes", 1),
            ("overview", "overview", 0),
            ("overlay", "overlay", 0),
        ):
            with self.subTest(mode=mode, next_mode=next_mode, count=count):
                traces = _signals(4)
                previous = weakref.ref(traces[0].session)
                self.show(traces, mode)
                del traces
                self.show(_signals(count), next_mode)
                gc.collect()
                self.assertIsNone(previous())

    def test_sparkline_keeps_peaks_and_pause_gaps_and_clips_to_time_window(self):
        points = tuple((i, 7.0 if i != 300 else 7.1) for i in range(1000))
        box = QRectF(10, 10, 90, 35)
        left, right = _spark_lines(points, (500,), (100, 900), box)
        self.assertAlmostEqual(left.first().x(), box.left())
        self.assertAlmostEqual(right.last().x(), box.right())
        self.assertLess(left.last().x(), right.first().x())
        self.assertAlmostEqual(min(p.y() for p in left), box.top())
        self.assertAlmostEqual(max(p.y() for p in right), box.bottom())
        (isolated,) = _spark_lines(((3, 1),), (), (1, 5), box)
        self.assertEqual(isolated.first(), box.center())
        self.assertEqual(_spark_lines(points, (), (1001, 1002), box), ())

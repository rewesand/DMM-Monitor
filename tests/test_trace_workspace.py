"""Comparison controls, responsive overview and shared cursor without hardware."""

import gc
import os
import unittest
import weakref
from dataclasses import dataclass, replace

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFontMetricsF, QImage, QPainter, QTextDocumentFragment
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractButton, QApplication

from dmm_monitor.session_data import Session
from dmm_monitor.trace_guides import (
    _draw_annotation,
    _draw_band,
    _draw_guide,
    _draw_markers,
    _draw_smoothed,
    _plot_runs,
)
from dmm_monitor.trace_workspace import (
    TraceWorkspace,
    _fit_number,
    _spark_lines,
)


@dataclass
class _Trace:
    key: tuple[str, str]
    label: str
    session: Session
    selected: bool = True
    offline: bool = False
    guide: tuple[float, float, float, float, float, float] | None = None
    smoothed: tuple[tuple[tuple[float, float], ...], ...] = ()
    marker_points: tuple[tuple[float, float], ...] = ()
    band_radius: float | None = None
    annotation: str = ""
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

    def test_overview_reuses_tiles_and_preserves_scroll_and_accessibility(self):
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
        updated = tuple(replace(t, value="22.000 °C") for t in traces)
        self.show(updated, "overview")
        self.assertEqual(board.overview.tiles, tiles)
        self.assertEqual(bar.value(), 110)
        tile = tiles[updated[2].key]
        self.assertEqual(tile.accessibleName(), updated[2].label)
        self.assertEqual(tile.accessibleDescription(), updated[2].value)
        tooltip = QTextDocumentFragment.fromHtml(tile.toolTip()).toPlainText()
        self.assertEqual(tooltip, f"{updated[2].label} · {updated[2].value}")
        self.assertIn("Bahnschrift", tile.toolTip())

    def test_overview_is_read_only_even_on_ctrl_click_and_keeps_a_black_unframed_plot(self):
        a, b = _signals(2)
        self.show((a, b), "overview")
        tile = self.workspace.overview.tiles[a.key]
        self.assertNotIsInstance(tile, QAbstractButton)
        self.assertEqual(tile.focusPolicy(), Qt.FocusPolicy.NoFocus)
        self.assertEqual(tile.cursor().shape(), Qt.CursorShape.ArrowCursor)
        focused = []
        self.workspace.focus_requested.connect(focused.append)
        black = QColor("#000000")
        initial = tile.grab().toImage()
        QTest.mouseClick(tile, Qt.MouseButton.LeftButton)
        QTest.mouseClick(tile, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier)
        self.assertFalse(tile.hasFocus())
        self.assertFalse(focused)
        self.assertEqual(self.workspace.selected, (a, b))
        self.assertEqual(tuple(self.workspace.overview.tiles), (a.key, b.key))
        tile.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, True)
        self.show((replace(a, focused=False), replace(b, focused=True)), "overview")
        changed = tile.grab().toImage()
        self.assertEqual(initial, changed)
        for image in (initial, changed):
            for x, y in (
                (1, 1),
                (2, 43),
                (image.width() - 3, 5),
                (image.width() // 3, image.height() - 2),
                (image.width() // 3, int(image.height() * 0.83)),
            ):
                self.assertEqual(image.pixelColor(x, y), black)

    def test_only_selected_online_tiles_are_kept_and_hidden_recordings_are_released(self):
        a, b, c = _signals(3)
        a, c = replace(a, session=Session()), replace(c, session=Session())
        previous = weakref.ref(a.session), weakref.ref(c.session)
        self.show((a, b, c), "overview")
        first, middle, last = self.workspace.overview.tiles.values()
        self.show((replace(a, selected=False), b, replace(c, offline=True)), "overview")
        self.assertEqual(self.workspace.overview.tiles, {b.key: middle})
        self.assertEqual(self.workspace.selected, (b,))
        for tile in (first, last):
            self.assertIsNone(tile.trace)
            self.assertFalse(tile._lines)
            self.assertIsNone(tile._project)
        del a, c
        gc.collect()
        self.assertTrue(all(ref() is None for ref in previous))

    def test_empty_filter_explains_instruments_and_comparison_keeps_selected_offline_traces(self):
        a, b = _signals(2)
        hidden = replace(a, selected=False)
        offline = replace(b, offline=True)
        self.show((hidden, offline), "overview")
        self.assertTrue(self.workspace.empty.isVisible())
        self.assertIn("Instruments", self.workspace.empty.text())
        self.assertIn("All", self.workspace.empty.text())
        self.assertFalse(self.workspace.overview.tiles)
        self.show((offline,), "overview")
        self.assertIn("Reconnect", self.workspace.empty.text())
        for mode in ("lanes", "overlay"):
            self.show((hidden, offline), mode)
            self.assertEqual(self.workspace.canvas.traces, (offline,))
            self.show((hidden,), mode)
            self.assertFalse(self.workspace.canvas.traces)
            self.assertIn("Instruments", self.workspace.empty.text())
        self.show((a, b), "overview")
        self.assertEqual(tuple(self.workspace.overview.tiles), (a.key, b.key))

    def test_flat_noise_band_and_peak_to_peak_have_identical_fill_and_dashed_edges(self):
        area = QRectF(10, 10, 120, 80)
        _, project = _spark_lines(((0, 0), (2, 2)), (), (0, 2), area)
        color = QColor("#64befe")
        images = []
        for noise in (True, False):
            image = QImage(140, 100, QImage.Format.Format_ARGB32)
            image.fill(Qt.GlobalColor.transparent)
            with QPainter(image) as painter:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                if noise:
                    _draw_band(painter, area, project, (((0, 1), (2, 1)),), 0.5, color)
                else:
                    _draw_guide(painter, area, (0, 2), project, (0, 2, 0.5, 0.5, 1.5, 1.5), color)
            images.append(image)
        self.assertEqual(*images)
        self.assertEqual(images[0].pixelColor(70, 50).alpha(), 48)
        for y in (30, 70):
            alphas = [images[0].pixelColor(x, y).alpha() for x in range(10, 130)]
            self.assertGreater(max(alphas), 150)
            self.assertLessEqual(min(alphas), 48)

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

    def test_overview_never_draws_a_connector_over_an_unmarked_hour_long_gap(self):
        readings = tuple((i * 60, i % 7) for i in range(1441) if not 1050 < i < 1110)
        lines, project = _spark_lines(readings, (), (0, 86400), QRectF(0, 0, 1440, 300))
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0].last().x(), 1050)
        self.assertEqual(lines[1].first().x(), 1110)

    def test_sparkline_keeps_peaks_and_pause_gaps_and_clips_to_time_window(self):
        points = tuple((i, 7.0 if i != 300 else 7.1) for i in range(1000))
        box = QRectF(10, 10, 90, 35)
        (left, right), project = _spark_lines(points, (500,), (100, 900), box)
        self.assertAlmostEqual(project(200, 7.025).y(), box.top() + box.height() * 0.75)
        self.assertAlmostEqual(left.first().x(), box.left())
        self.assertAlmostEqual(right.last().x(), box.right())
        self.assertLess(left.last().x(), right.first().x())
        self.assertAlmostEqual(min(p.y() for p in left), box.top())
        self.assertAlmostEqual(max(p.y() for p in right), box.bottom())
        (isolated,), project = _spark_lines(((3, 1),), (), (1, 5), box)
        self.assertEqual(project(3, 1), box.center())
        self.assertEqual(isolated.first(), box.center())
        self.assertEqual(_spark_lines(points, (), (1001, 1002), box), ((), None))

    def test_guide_clips_slopes_bands_extrema_and_single_points(self):
        area = QRectF(10, 10, 120, 80)
        _, project = _spark_lines(((0, 0), (2, 2)), (), (0, 2), area)
        ink = QColor("#ff996a")

        def render(guide):
            image = QImage(140, 100, QImage.Format.Format_ARGB32)
            image.fill(Qt.GlobalColor.transparent)
            with QPainter(image) as painter:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                _draw_guide(painter, area, (0, 2), project, guide, ink)
            return image

        for value, y in ((0, 89), (2, 10)):
            edge = render((0, 2, value, value, value, value))
            pixels = [edge.pixelColor(x, y).alpha() for x in range(10, 130)]
            self.assertEqual(max(pixels), 255)
            self.assertEqual(min(pixels), 0)
        slope = render((-1, 3, -1, 3, -1, 3))
        self.assertTrue(any(slope.pixelColor(x, 70).alpha() for x in range(36, 44)))
        self.assertEqual(slope.pixelColor(40, 30).alpha(), 0)
        band = render((0.5, 1.5, -1, 0.5, 1.5, 3))
        # Premultiplication of the translucent brush can round individual channels.
        for actual, expected in zip(band.pixelColor(70, 50).getRgb()[:3], ink.getRgb()[:3]):
            self.assertLessEqual(abs(actual - expected), 3)
        self.assertTrue(0 < band.pixelColor(70, 50).alpha() < 255)
        for x, y in ((39, 50), (100, 50), (85, 9), (50, 90), (42, 15), (98, 85)):
            self.assertEqual(band.pixelColor(x, y).alpha(), 0)
        single = render((1, 1, 1, 1, 1, 1))
        self.assertGreater(single.pixelColor(63, 50).alpha(), 0)
        self.assertEqual(single.pixelColor(55, 50).alpha(), 0)
        outside = render((3, 4, 1, 1, 1, 1))
        self.assertFalse(any(outside.pixelColor(x, 50).alpha() for x in range(140)))

    def test_smoothed_segments_are_dashed_and_do_not_bridge_pauses(self):
        area = QRectF(10, 10, 120, 80)
        _, project = _spark_lines(((0, 0), (2, 2)), (), (0, 2), area)
        segments = (((-1, 1), (0.5, 1)), (), ((1.5, 1), (3, 1)), ((1, 1.5),))
        ink = QColor("#64befe")
        image = QImage(140, 100, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        with QPainter(image) as painter:
            _draw_smoothed(painter, area, project, segments, ink)
        for start in (10, 100):
            pixels = [image.pixelColor(x, 50) for x in range(start, start + 30)]
            self.assertIn(ink, pixels)
            self.assertTrue(any(c.alpha() == 0 for c in pixels))
        for x in (*range(10), *range(40, 100), *range(130, 140)):
            self.assertEqual(image.pixelColor(x, 50).alpha(), 0)
        self.assertEqual(image.pixelColor(70, 30), ink)

    def test_residual_band_follows_each_run_and_clips_at_the_plot_edges(self):
        area = QRectF(10, 10, 120, 80)
        _, project = _spark_lines(((0, 0), (12, 2)), (), (0, 12), area)
        points = ((0, 0.1), (0.5, 0.5), (1, 0.9), (10, 1.6), (10.5, 1.9), (11, 0.7))
        runs = _plot_runs(points, (11,), (0, 12), area)
        self.assertEqual([len(run) for run in runs], [3, 2, 1])
        image = QImage(140, 100, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        with QPainter(image) as painter:
            _draw_band(painter, area, project, runs, 0.25, QColor("#64befe"))
        for x, y in ((11, 89), (15, 65), (15, 74), (19, 57), (114, 11), (120, 62)):
            self.assertTrue(0 < image.pixelColor(x, y).alpha() < 255, (x, y))
        for x, y in ((11, 90), (15, 48), (15, 85), (60, 50), (114, 9), (117, 41), (124, 62)):
            self.assertEqual(image.pixelColor(x, y).alpha(), 0, (x, y))

    def test_extrema_and_endpoints_have_independent_markers_in_the_series_colour(self):
        area = QRectF(10, 10, 120, 80)
        _, project = _spark_lines(((0, 0), (2, 2)), (), (0, 2), area)
        color = QColor("#ff996a")
        for markers in (((1, 1),), ((0, 0), (2, 2))):
            image = QImage(140, 100, QImage.Format.Format_ARGB32)
            image.fill(Qt.GlobalColor.transparent)
            with QPainter(image) as painter:
                _draw_markers(painter, area, project, (*markers, (-0.01, 1)), color)
            for point in markers:
                pos = project(*point)
                self.assertEqual(image.pixelColor(min(int(pos.x()), 129), min(int(pos.y()), 89)), color)
            self.assertEqual(image.pixelColor(10, 50).alpha(), 0)
            self.assertEqual(image.pixelColor(9, 89).alpha(), 0)
            self.assertEqual(image.pixelColor(130, 10).alpha(), 0)
            if len(markers) > 1:
                self.assertEqual(image.pixelColor(70, 50).alpha(), 0)

    def test_annotation_fits_the_tile_and_keeps_both_lines_at_normal_height(self):
        text = "NS · 0.005–0.05 Hz\nBand-limited RMS   0.123 µV"
        for width, height in ((320, 100), (135, 44), (135, 17)):
            area = QRectF(10, 10, width, height)
            image = QImage(width + 20, height + 20, QImage.Format.Format_ARGB32)
            image.fill(Qt.GlobalColor.transparent)
            with QPainter(image) as painter:
                _draw_annotation(painter, area, text, QColor("#ff996a"))
            pixels = [image.pixelColor(x, y) for y in range(height + 20) for x in range(width + 20)]
            self.assertTrue(any(c.red() > 200 and c.blue() < 150 for c in pixels))
            if height > 30:
                self.assertTrue(any(c.blue() > 215 and c.red() > 200 for c in pixels))
            self.assertFalse(any(image.pixelColor(x, 10 + height).alpha() for x in range(width + 20)))
            self.assertFalse(any(image.pixelColor(10 + width, y).alpha() for y in range(height + 20)))

    def test_tile_guides_preserve_trace_geometry_and_clear_without_residue(self):
        a, b = _signals(2)
        self.show((a, b), "overview")
        tile, other = self.workspace.overview.tiles.values()
        original, neighbour = tile.grab().toImage(), other.grab().toImage()
        lines = tile._lines
        guides = (
            (0, 2, 23.45, 23.45, 23.45, 23.45),
            (0, 2, 23.44, 23.46, 23.44, 23.46),
            (0, 2, 23.43, 23.44, 23.46, 23.47),
        )
        for guide in guides:
            self.show((replace(a, guide=guide), b), "overview")
            self.assertNotEqual(tile.grab().toImage(), original)
            self.assertEqual(other.grab().toImage(), neighbour)
            self.assertIs(tile._lines, lines)
        smooth = replace(a, smoothed=(((0, 23.45), (0.5, 23.46)), ((1.5, 23.45), (2, 23.44))))
        self.show((smooth, b), "overview")
        dashed = tile.grab().toImage()
        self.assertNotEqual(dashed, original)
        self.show((replace(smooth, band_radius=0.005), b), "overview")
        self.assertNotEqual(tile.grab().toImage(), dashed)
        self.show((replace(smooth, marker_points=((0, 23.45), (2, 23.44))), b), "overview")
        self.assertNotEqual(tile.grab().toImage(), dashed)
        note = "NS · 0.005–0.05 Hz\nBand-limited RMS   0.123 µV"
        self.show((replace(smooth, annotation=note), b), "overview")
        annotated = tile.grab().toImage()
        self.assertNotEqual(annotated, original)
        self.assertIn(note, tile.toolTip())
        self.show((replace(a, annotation=note), b), "overview")
        self.assertEqual(tile.grab().toImage(), annotated)
        self.assertIs(tile._lines, lines)
        self.show((a, b), "overview")
        self.assertNotIn(note, tile.toolTip())
        self.assertEqual(tile.grab().toImage(), original)

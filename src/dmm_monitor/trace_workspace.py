"""Selectable signal overview and the common time-axis comparison workspace."""

import math
import re
from bisect import bisect_left, bisect_right
from operator import itemgetter

from PySide6.QtCore import QPointF, QRectF, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QFontMetricsF, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QAbstractButton,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QStackedLayout,
    QVBoxLayout,
    QWidget,
)

from dmm_monitor.panel_controls import _font
from dmm_monitor.plots import MeasurementPlot
from dmm_monitor.trace_canvas import TraceCanvas

_STYLE = """
QWidget#traceWorkspace, QWidget#traceTiles, QScrollArea { background: #0b1421; }
QWidget#traceEditor { background: #101c2a; border-top: 1px solid #2d4155; }
QLabel { color: #a7bed1; background: transparent; }
QComboBox {
    color: #edf5ff; background: #0d1928; border: 1px solid #37516a;
    border-radius: 4px; padding: 3px 6px;
}
QComboBox:focus, QComboBox:hover { border-color: #65cfbf; }
QComboBox QAbstractItemView { background: #142438; color: #edf5ff; }
"""
_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
_RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter


def _fit_number(text, size, width, device):
    """Keep every digit and the unit, sacrificing grouping first on narrow cells."""
    font = _font(size, family="Consolas")
    available = max(1, width - 2)
    while (advance := QFontMetricsF(font, device).horizontalAdvance(text)) > available:
        if font.pixelSize() == 14:
            compact = re.sub(r"(?<=\d)\s+(?=\d)", "", text)
            if text != compact:
                text = compact
                continue
        if font.pixelSize() <= 11:
            # Some fallback fonts ignore QFont.stretch. Fit their glyphs explicitly.
            return font, text, available / advance
        font.setPixelSize(
            max(14 if font.pixelSize() > 14 else 11, int(font.pixelSize() * available / advance))
        )
    return font, text, 1


def _text(painter, rect, text, size, color, *, number=False):
    painter.save()
    if number:
        font, text, stretch = _fit_number(text, size, rect.width(), painter.device())
        if stretch < 1:
            painter.translate(rect.topLeft())
            painter.scale(stretch, 1)
            rect = QRectF(0, 0, rect.width() / stretch, rect.height())
    else:
        font = _font(size)
        text = QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideRight, int(rect.width()))
    painter.setFont(font)
    painter.setPen(QColor(color))
    painter.drawText(rect, _LEFT, text)
    painter.restore()


def _spark_lines(points, breaks, limits, area):
    """Keep extrema in each column and leave acquisition pauses unconnected."""
    left, right = limits
    if not points or right <= left:
        return ()
    start = bisect_left(points, left, key=itemgetter(0))
    stop = bisect_right(points, right, key=itemgetter(0))
    if start >= stop:
        return ()
    visible = points[start:stop] if start or stop < len(points) else points
    runs = [
        MeasurementPlot._envelope(run, left, right, max(1, int(area.width())))
        for run in MeasurementPlot._trace_runs(visible, breaks)
    ]
    low = min(y for run in runs for _, y in run)
    high = max(y for run in runs for _, y in run)
    sx = area.width() / (right - left)
    sy = area.height() / (high - low) if high > low else 0
    middle = low + (high - low) / 2
    cx, cy = area.left(), area.center().y()
    return tuple(
        QPolygonF([QPointF(cx + (x - left) * sx, cy - (y - middle) * sy) for x, y in run]) for run in runs
    )


class _Tile(QAbstractButton):
    def __init__(self, parent):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._geometry = None
        self.trace = None

    def release(self):
        self.trace = self._geometry = None
        self._lines = ()

    def set_trace(self, trace, limits):
        old = self.trace
        if (
            old is None
            or old.points is not trace.points
            or old.breaks != trace.breaks
            or self.limits != limits
        ):
            self._geometry = None
        if old is None or old.label != trace.label or old.value != trace.value:
            self.setAccessibleName(trace.label)
            self.setAccessibleDescription(trace.value)
            self.setToolTip(f"{trace.label} · {trace.value}\nCtrl+click to select only this signal")
        self.trace, self.limits = trace, limits
        self.setChecked(trace.selected)
        self.update()

    def paintEvent(self, event):
        trace = self.trace
        if trace is None:
            return
        ink = QColor(trace.color)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        edge = ink if trace.selected else QColor("#294055")
        if self.hasFocus() or self.underMouse():
            edge = QColor("#b3e8ec")
        painter.setPen(QPen(edge, 2 if self.hasFocus() else 1))
        painter.setBrush(QColor("#193149" if self.underMouse() else "#111f2e"))
        painter.drawRoundedRect(rect, 6, 6)
        if trace.selected:
            tint = QColor(ink)
            tint.setAlpha(23)
            painter.setBrush(tint)
            painter.drawRoundedRect(rect, 6, 6)

        contents = rect.adjusted(9, 6, -9, -6)
        size = min(32, max(16, int(contents.height() * 0.26)))
        line = min(22, max(16, size))
        title = QRectF(contents.left(), contents.top(), contents.width(), line)
        mark = QRectF(title.left(), title.center().y() - 5, 10, 10)
        painter.setPen(QPen(ink, 1.4))
        painter.setBrush(ink if trace.selected else Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(mark, 2, 2)
        title = title.adjusted(17, 0, 0, 0)
        name = trace.label
        font_size = min(15, line - 4)
        if title.width() > 225 and trace.function:
            badge = QRectF(title.right() - 69, title.top(), 69, title.height())
            painter.setFont(_font(12, True))
            painter.setPen(ink if trace.selected else QColor("#9db2c5"))
            painter.drawText(badge, _RIGHT, trace.function)
            title.adjust(0, 0, -76, 0)
        if (
            trace.key[1]
            and name.count(" · ") > 1
            and QFontMetrics(_font(font_size)).horizontalAdvance(name) > title.width()
        ):
            name = name.rsplit(" · ", 1)[0]
        _text(painter, title, name, font_size, "#d8e7f6")
        value = QRectF(contents.left(), title.bottom() + 1, contents.width(), size + 7)
        _text(painter, value, trace.value, size, "#edf5ff", number=True)
        area = contents.adjusted(0, value.bottom() - contents.top() + 5, 0, -3)
        if not trace.selected:
            ink = QColor("#72acc5")
        if not trace.points:
            if area.height() > 26:
                painter.setFont(_font(14))
                painter.setPen(QColor("#9ebacd"))
                hint = "Disconnected" if trace.offline else "No data"
                painter.drawText(area, Qt.AlignmentFlag.AlignCenter, hint)
                if trace.offline and area.height() > 95 and area.width() > 290:
                    painter.setFont(_font(12))
                    painter.drawText(
                        area.translated(0, 24),
                        Qt.AlignmentFlag.AlignCenter,
                        "Connect a meter or open a CSV file (Ctrl+O)",
                    )
            return
        if area.height() > 100:
            area.adjust(0, 9, 0, -9)
            painter.setPen(QColor("#263b4d"))
            for i in range(5):
                y = area.top() + area.height() * i / 4
                x = area.left() + area.width() * i / 4
                painter.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
                painter.drawLine(QPointF(x, area.top()), QPointF(x, area.bottom()))
        painter.setPen(QPen(QColor("#294057"), 1))
        painter.drawLine(QPointF(area.left(), area.center().y()), QPointF(area.right(), area.center().y()))
        if area != self._geometry:
            self._lines = _spark_lines(trace.points, trace.breaks, self.limits, area)
            self._geometry = area
        for vertices in self._lines:
            if len(vertices) == 1:
                painter.setBrush(ink)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(vertices[0], 2.2, 2.2)
            else:
                if len(vertices) <= 96:
                    fill = QPolygonF(vertices)
                    fill.append(QPointF(vertices.last().x(), area.bottom() + 2))
                    fill.append(QPointF(vertices.first().x(), area.bottom() + 2))
                    tint = QColor(ink)
                    tint.setAlpha(24)
                    painter.setBrush(tint)
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.drawPolygon(fill)
                painter.setPen(QPen(ink, 1.4 if len(vertices) <= 96 else 0))
                painter.setRenderHint(QPainter.RenderHint.Antialiasing, len(vertices) <= 96)
                painter.drawPolyline(vertices)


class _Overview(QWidget):
    signal_toggled = Signal(object)

    def __init__(self):
        super().__init__()
        self.setObjectName("traceTiles")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.tiles = {}

    def set_traces(self, traces, limits):
        keys = tuple(trace.key for trace in traces)
        if tuple(self.tiles) != keys:
            previous, self.tiles = self.tiles, {}
            for key in keys:
                tile = previous.pop(key, None)
                if tile is None:
                    tile = _Tile(self)
                    tile.clicked.connect(lambda checked=False, k=key: self.signal_toggled.emit(k))
                    tile.show()
                self.tiles[key] = tile
            for tile in previous.values():
                tile.hide()
                tile.release()
                tile.deleteLater()
            self._arrange()
        for trace in traces:
            self.tiles[trace.key].set_trace(trace, limits)

    def _arrange(self):
        count = len(self.tiles)
        if not count:
            self.setMinimumHeight(0)
            return
        gap = 7
        columns = min(count, max(1, (self.width() - gap) // 160))
        rows = math.ceil(count / columns)
        columns = math.ceil(count / rows)
        self.setMinimumHeight(rows * (80 + gap) + gap)
        dx = (self.width() - gap) / columns
        dy = (max(self.minimumHeight(), self.height()) - gap) / rows
        for i, tile in enumerate(self.tiles.values()):
            row, col = divmod(i, columns)
            x, y = round(col * dx) + gap, round(row * dy) + gap
            tile.setGeometry(x, y, round((col + 1) * dx) - x, round((row + 1) * dy) - y)

    def resizeEvent(self, event):
        self._arrange()


class _SignalName(QAbstractButton):
    def paintEvent(self, event):
        if self.trace is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.hasFocus() or self.underMouse():
            painter.fillRect(self.rect(), QColor("#20374b"))
        painter.setBrush(QColor(self.trace.color))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QPointF(7, self.height() / 2), 4.5, 4.5)
        rect = QRectF(self.rect()).adjusted(18, 0, 0, 0)
        _text(painter, rect, self.trace.label, 13, "#edf5ff" if self.trace.focused else "#becfdf")


class _Reading(QLabel):
    def paintEvent(self, event):
        painter = QPainter(self)
        _text(painter, QRectF(self.rect()), self.text(), 16, self.color, number=True)


class _Offset(QSlider):
    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setValue(0)
        else:
            super().mouseDoubleClickEvent(event)


def _combo(parent):
    field = QComboBox(parent)
    field.setFont(_font(12))
    field.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
    field.setFixedHeight(27)
    return field


def _label(parent):
    label = QLabel(parent)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setFont(_font(12))
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
    return label


class _Row:
    """One reusable set of controls, also used to edit a focused trace in a large selection."""

    def __init__(self, workspace, parent):
        self.trace = None
        self.name = _SignalName(parent)
        self.name.setCursor(Qt.CursorShape.PointingHandCursor)
        self.name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.name.clicked.connect(lambda: workspace.focus_requested.emit(self.trace.key))
        self.origin = _label(parent)
        self.origin.setFixedHeight(16)
        self.reading = _Reading(parent)
        self.reading.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.reading.setTextFormat(Qt.TextFormat.PlainText)
        self.scale = _combo(parent)
        self.scale.currentIndexChanged.connect(
            lambda: workspace.scale_requested.emit(self.trace.key, self.scale.currentData())
        )
        self.offset = _Offset(Qt.Orientation.Horizontal, parent)
        self.offset.setRange(-5, 5)
        self.offset.setPageStep(1)
        self.offset.setToolTip("Offset in divisions. Double-click to reset to zero.")
        self.offset.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.offset.valueChanged.connect(
            lambda value: workspace.offset_requested.emit(self.trace.key, value / 10)
        )
        self.number = _label(parent)
        self.number.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.number.setFixedWidth(35)
        self.number.setAlignment(_RIGHT)
        self.number.setFont(_font(13, family="Consolas"))
        self.adjust = QWidget(parent)
        layout = QHBoxLayout(self.adjust)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        layout.addWidget(self.offset, 1)
        layout.addWidget(self.number)
        self.adjust.setFixedHeight(27)
        self.controls = (self.name, self.reading, self.scale, self.adjust)
        self._choices = None

    def update_value(self, cursor):
        value = self.trace.value if cursor is None else self.trace.value_at(cursor)
        if value != self.reading.text():
            self.reading.setText(value)
            self.reading.setToolTip(value)

    def refresh(self, trace):
        old, self.trace = self.trace, trace
        self.name.trace = trace
        if old is None or old.label != trace.label:
            self.name.setAccessibleName(trace.label)
            self.name.setToolTip(trace.label)
            self.scale.setAccessibleName("Y scale · " + trace.label)
            self.offset.setAccessibleName("Y offset · " + trace.label)
        if old is None or old.color != trace.color:
            self.reading.color = trace.color
            self.reading.update()
            self.offset.setStyleSheet(
                "QSlider::groove:horizontal { height:4px; background:#3a5066; border-radius:2px; }"
                "QSlider::handle:horizontal { width:14px; margin:-5px 0; border-radius:7px; "
                f"background:{trace.color}; }}"
                "QSlider::handle:horizontal:focus { border:1px solid white; }"
            )
        self.name.update()
        self.origin.setText("0 = " + trace.origin_label)
        self.origin.setToolTip(self.origin.text())
        changed = old is None or old.key != trace.key
        if changed:
            self.scale.hidePopup()
        if not self.scale.view().isVisible():
            options = ((None, f"Auto · {trace.scale_label}"), *trace.scales)
            selected = None if trace.auto else trace.per_div
            if not any(step == selected for step, _ in options):
                options += ((selected, trace.scale_label),)
            with QSignalBlocker(self.scale):
                if self._choices != options:
                    self._choices = options
                    self.scale.clear()
                    for step, label in options:
                        self.scale.addItem(label, step)
                self.scale.setCurrentIndex(next(i for i, pair in enumerate(options) if pair[0] == selected))
                self.scale.setToolTip(self.scale.currentText())
        if changed or not self.offset.isSliderDown():
            with QSignalBlocker(self.offset):
                self.offset.setValue(round(trace.offset * 10))
        offset = self.offset.value() / 10
        self.number.setText(f"{offset:+.1f}" if offset else "0.0")


def _scroll(widget):
    scroll = QScrollArea()
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setWidget(widget)
    return scroll


class TraceWorkspace(QWidget):
    signal_toggled = Signal(object)
    focus_requested = Signal(object)
    scale_requested = Signal(object, object)
    offset_requested = Signal(object, float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("traceWorkspace")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setStyleSheet(_STYLE)
        self.setMinimumSize(270, 165)
        self.mode = "overview"
        self.selected = ()
        self._layout_key = self._focus_items = None
        self._cursor = None
        self.stack = QStackedLayout(self)
        self.empty = QLabel("Add an instrument or open a CSV file (Ctrl+O).")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setFont(_font(14))
        self.empty.setWordWrap(True)
        self.stack.addWidget(self.empty)
        self.overview = _Overview()
        self.overview.signal_toggled.connect(self.signal_toggled)
        self.grid_scroll = _scroll(self.overview)
        self.stack.addWidget(self.grid_scroll)

        self.details = QWidget()
        self.stack.addWidget(self.details)
        body = QVBoxLayout(self.details)
        body.setSpacing(0)
        body.setContentsMargins(0, 0, 0, 0)
        self.canvas = TraceCanvas()
        self.canvas.focus_requested.connect(self.focus_requested)
        self.canvas.cursor_changed.connect(self._set_cursor)
        self.scroll = _scroll(self.canvas)
        body.addWidget(self.scroll, 1)
        self.editor = QWidget()
        self.editor.setObjectName("traceEditor")
        self.editor.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        body.addWidget(self.editor)
        self.table = QGridLayout(self.editor)
        self.table.setContentsMargins(10, 5, 10, 6)
        self.table.setHorizontalSpacing(10)
        self.table.setVerticalSpacing(3)
        self.headers = [_label(self.editor) for _ in range(4)]
        self.headers[2].setText("Y scale")
        self.headers[3].setText("Y offset (div)")
        self.focus_combo = _combo(self.editor)
        self.focus_combo.setAccessibleName("Focus signal")
        self.focus_combo.currentIndexChanged.connect(self._focus)
        self.rows = [_Row(self, self.editor) for _ in range(4)]
        self._visible_rows = ()
        self._layout_rows(0, False, False)

    def _layout_rows(self, count, narrow, dense):
        overlay = self.mode == "overlay"
        key = count, narrow, dense, overlay
        if key == self._layout_key:
            return
        self._layout_key = key
        while self.table.count():
            self.table.takeAt(0).widget().hide()
        for col, stretch in enumerate((10, 12, 0, 0) if narrow else (12, 12, 12, 11)):
            self.table.setColumnStretch(col, stretch)
        self._visible_rows = self.rows[:count]
        self.focus_combo.hide()
        for i, row in enumerate(self.rows):
            for field in (*row.controls, row.origin):
                field.hide()
            if i >= count:
                row.trace = row.name.trace = None
                continue
            for col, field in enumerate(row.controls):
                field = self.focus_combo if col == 0 and dense else field
                y, x = (1 if col < 2 else 4, col % 2) if narrow else (1 + i * 2, col)
                self.table.addWidget(field, y, x)
                field.show()
                if i == 0:
                    self.table.addWidget(self.headers[col], y - 1, x)
                    self.headers[col].show()
                if col == 0 and overlay:
                    self.table.addWidget(row.origin, y + 1, x, 1, 2 if narrow else 1)
                    row.origin.show()
        self.headers[0].setText("Focus signal" if dense else "Signal")

    def _refresh_rows(self):
        if not self.selected or self.mode == "overview":
            return
        narrow = self.width() < 510
        count = len(self.selected)
        editor_height = 27 + count * (49 if self.mode == "overlay" else 30)
        dense = count > 1 and (
            narrow or count > 4 or self.height() < self.canvas.minimumHeight() + editor_height
        )
        self._layout_rows(1 if dense else count, narrow, dense)
        if dense:
            items = tuple((trace.key, trace.label) for trace in self.selected)
            index = next((i for i, t in enumerate(self.selected) if t.focused), 0)
            with QSignalBlocker(self.focus_combo):
                if items != self._focus_items:
                    self._focus_items = items
                    self.focus_combo.clear()
                    for key, label in items:
                        self.focus_combo.addItem(label, key)
                self.focus_combo.setCurrentIndex(index)
                self.focus_combo.setToolTip(items[index][1])
            displayed = (self.selected[index],)
        else:
            displayed = self.selected
        for row, trace in zip(self._visible_rows, displayed):
            row.refresh(trace)
        self._set_cursor(self._cursor)

    def _focus(self, index):
        if index >= 0:
            key = self._focus_items[index][0]
            self.focus_requested.emit(key)
            if self.mode == "lanes":
                y = self.canvas.lane_center(key)
                if y is not None:
                    self.scroll.ensureVisible(0, round(y), 0, 24)

    def _set_cursor(self, cursor):
        self._cursor = cursor
        self.headers[1].setText("Reading" if cursor is None else "At cursor")
        for row in self._visible_rows:
            row.update_value(cursor)

    def set_traces(self, traces, mode, limits):
        # Hidden pages keep their widgets, never the old recording object.
        if self.mode == "overview" and mode != "overview":
            for tile in self.overview.tiles.values():
                tile.release()
        self.mode = mode
        self.selected = tuple(t for t in traces if t.selected)
        if (mode == "overview" or not self.selected) and self._visible_rows:
            self._layout_rows(0, False, False)
            self.canvas.set_traces((), "lanes", (0, 1))
        if not traces or (mode != "overview" and not self.selected):
            self.overview.set_traces((), limits)
            self.empty.setText(
                "Select signals in Overview to compare them."
                if traces
                else "Add an instrument or open a CSV file (Ctrl+O)."
            )
            self.stack.setCurrentWidget(self.empty)
        elif mode == "overview":
            self.overview.set_traces(traces, limits)
            self.stack.setCurrentWidget(self.grid_scroll)
        else:
            self.stack.setCurrentWidget(self.details)
            self.canvas.set_traces(self.selected, mode, limits)
            self._cursor = self.canvas.cursor_time
            self._refresh_rows()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._refresh_rows()

"""Independent four-division traces with a shared elapsed-time cursor."""

import math
from bisect import bisect_left, bisect_right

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QWidget

from dmm_monitor.panel_controls import _font
from dmm_monitor.plots import MeasurementPlot

_BACKGROUND = QColor("#0b1421")
_MUTED = QColor("#a7bed1")
_GRID = QColor("#253b50")
_MINOR = QColor("#152535")
_MIDDLE = QColor("#3b556c")
_CURSOR = QColor("#cfe4f6")
_RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter


def _clock(seconds, unit, decimals):
    """Round once before splitting a reading at minute and hour boundaries."""
    scale = 10**decimals
    ticks = round(seconds * scale)
    whole, fraction = divmod(abs(ticks), scale)
    text = str(whole)
    if unit != "s":
        minutes, seconds = divmod(whole, 60)
        text = f"{minutes:02d}:{seconds:02d}"
        if unit == "h:mm:ss":
            text = f"{minutes // 60}:{minutes % 60:02d}:{seconds:02d}"
    if decimals:
        text += f".{fraction:0{decimals}d}".rstrip("0").rstrip(".")
    return ("−" if ticks < 0 else "") + text


def _runs(trace, left, right):
    """Retain the neighbours at the clip edges, respecting breaks even for hit testing."""
    points = trace.points
    start = max(0, bisect_left(points, (left, -math.inf)) - 1)
    end = bisect_right(points, (right, math.inf)) + 1
    yield from MeasurementPlot._trace_runs(points[start:end], trace.breaks)


def _tick_labels(trace):
    divs = (-1, 0, 1)
    if trace is None:
        return {-1: "−1", 0: "0", 1: "+1"}
    if not trace.points:
        return {}
    labels = {div: trace.format_value(trace.center + (div - trace.offset) * trace.per_div) for div in divs}
    if len(set(labels.values())) < 3:
        # A half-step offset can put an axis tick exactly between two display readings.
        labels[-1], labels[1] = "−1 div", "+1 div"
    return labels


def _draw_number(painter, rect, align, text):
    # Keep both the sign and the exponent on narrow panels.
    width = painter.fontMetrics().horizontalAdvance(text) + 1
    if width <= rect.width():
        painter.drawText(rect, align, text)
        return
    painter.save()
    painter.translate(rect.topLeft())
    painter.scale(rect.width() / width, 1)
    painter.drawText(QRectF(0, 0, width, rect.height()), align, text)
    painter.restore()


def _distance(pos, run, x_pixel, y_pixel):
    """Squared distance to a polyline, including steep segments and isolated points."""
    x0, y0 = x_pixel(run[0][0]), y_pixel(run[0][1])
    best = (pos.x() - x0) ** 2 + (pos.y() - y0) ** 2
    for t, value in run[1:]:
        x1, y1 = x_pixel(t), y_pixel(value)
        dx, dy = x1 - x0, y1 - y0
        if dx or dy:
            u = ((pos.x() - x0) * dx + (pos.y() - y0) * dy) / (dx * dx + dy * dy)
            u = max(0, min(1, u))
            best = min(best, (x0 + u * dx - pos.x()) ** 2 + (y0 + u * dy - pos.y()) ** 2)
        x0, y0 = x1, y1
    return best


class TraceCanvas(QWidget):
    """Display aligned, already decimated traces without changing their physical units."""

    focus_requested = Signal(object)
    cursor_changed = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(250, 174)
        self.setAccessibleName("Channel chart")
        self.setAccessibleDescription(
            "Drag the cursor or use the arrow keys. Press Home or End to move to either edge. "
            "Press Esc or right-click to clear the cursor."
        )
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.cursor_time: float | None = None
        self._dragging = False
        self._signature = None
        self.set_traces((), "lanes", (0, 1))

    def set_traces(self, traces, mode, limits):
        traces = tuple(traces)
        # TraceBoard reuses immutable point tuples between readings, including for archives.
        # Compare identities while the previous tuples are still held by self.traces.
        signature = tuple(
            (
                id(t.points),
                t.breaks,
                t.color,
                t.focused,
                t.center,
                t.per_div,
                t.offset,
                t.label,
                t.function,
                getattr(t, "unit", None),
                getattr(t, "model", None),
                getattr(t, "nominal", None),
            )
            for t in traces
        )
        if self._signature != (mode, limits, signature):
            self._signature = (mode, limits, signature)
            self._layer = None
        self.traces = traces
        self.mode = mode
        left, right = limits
        self.limits = (left, right if right > left else left + 1)
        self._count = max(1, len(self.traces)) if mode == "lanes" else 1
        self._dense = self._count > 4
        self.setMinimumHeight(max(174, 56 + self._count * (36 if self._dense else 88)))
        if self.cursor_time is not None and (not self.traces or not left <= self.cursor_time <= right):
            self.set_cursor(None)
        self.update()

    def set_cursor(self, seconds: float | None):
        if seconds is not None:
            seconds = min(self.limits[1], max(self.limits[0], float(seconds))) if self.traces else None
        if self.cursor_time != seconds:
            self.cursor_time = seconds
            self.update()
            self.cursor_changed.emit(seconds)

    def plot_rect(self) -> QRectF:
        gutter = 64 if self.mode == "overlay" else min(self.width() // 2, 172 if self._dense else 144)
        return QRectF(gutter, 30, self.width() - gutter - 16, self.height() - 56)

    def lane_center(self, key) -> float | None:
        if self.mode == "lanes":
            for index, trace in enumerate(self.traces):
                if trace.key == key:
                    return self._band(index).center().y()
        return None

    def _band(self, index):
        box = self.plot_rect()
        if self.mode == "lanes":
            box.setHeight(box.height() / self._count)
            box.translate(0, box.height() * index)
        return box

    def _x_pixel(self):
        box = self.plot_rect()
        start, end = self.limits
        x0, scale = box.left(), box.width() / (end - start)
        return lambda t: x0 + (t - start) * scale

    def _seconds(self, x):
        box = self.plot_rect()
        start, end = self.limits
        return start + (x - box.left()) / box.width() * (end - start)

    @staticmethod
    def _y_pixel(trace, band):
        pitch = band.height() / 4
        baseline = band.center().y() - trace.offset * pitch
        scale, center = pitch / trace.per_div, trace.center
        return lambda value: baseline - (value - center) * scale

    def _selected(self, pos):
        box = self.plot_rect()
        if self.mode == "lanes":
            index = int((pos.y() - box.top()) / box.height() * self._count)
            return self.traces[min(index, self._count - 1)]
        radius = 12
        left, right = self._seconds(pos.x() - radius), self._seconds(pos.x() + radius)
        best, selected = radius**2, None
        x_pixel = self._x_pixel()
        for trace in self.traces:
            if not trace.points:
                continue
            y_pixel = self._y_pixel(trace, box)
            for run in _runs(trace, left, right):
                distance = _distance(pos, run, x_pixel, y_pixel)
                if distance < best or (distance == best and trace.focused):
                    best, selected = distance, trace
        return selected

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            self._dragging = False
            self.set_cursor(None)
            return
        if event.button() != Qt.MouseButton.LeftButton or not self.traces:
            return super().mousePressEvent(event)
        pos = event.position()
        box = self.plot_rect()
        self._dragging = box.left() <= pos.x() <= box.right()
        if box.top() <= pos.y() <= box.bottom() and (self._dragging or self.mode == "lanes"):
            trace = self._selected(pos)
            if trace is not None:
                self.focus_requested.emit(trace.key)
        if self._dragging:
            self.set_cursor(self._seconds(pos.x()))

    def mouseMoveEvent(self, event):
        if self._dragging and event.buttons() & Qt.MouseButton.LeftButton:
            self.set_cursor(self._seconds(event.position().x()))

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            self.set_cursor(self._seconds(event.position().x()))

    def keyPressEvent(self, event):
        key = event.key()
        left, right = self.limits
        if key == Qt.Key.Key_Escape:
            self._dragging = False
            self.set_cursor(None)
        elif key in (Qt.Key.Key_Home, Qt.Key.Key_End):
            self.set_cursor(left if key == Qt.Key.Key_Home else right)
        elif key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            step = (right - left) / self.plot_rect().width()
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                step *= 10
            current = self.cursor_time
            self.set_cursor(
                (left + right) / 2
                if current is None
                else current + (step if key == Qt.Key.Key_Right else -step)
            )
        else:
            super().keyPressEvent(event)

    def _unit(self):
        last = max(map(abs, self.limits))
        return "h:mm:ss" if last >= 3600 else "mm:ss" if last >= 60 else "s"

    def _time_grid(self, painter, box):
        left, right = self.limits
        unit = self._unit()
        y = box.bottom() + 4
        painter.setPen(_MUTED)
        painter.drawText(QRectF(0, y, box.left() - 8, 18), _RIGHT, unit)
        for count in (8, 4, 2, 1):
            step = (right - left) / count
            decimals = min(9, max(0, 1 - math.floor(math.log10(step))))
            labels = [_clock(left + i * step, unit, decimals) for i in range(count + 1)]
            width = max(painter.fontMetrics().horizontalAdvance(label) for label in labels) + 8
            if count * 1.5 * width <= box.width():
                break
        for i in range(2 * count + 1):
            x = box.left() + box.width() * i / (2 * count)
            painter.setPen(_MINOR if i % 2 else _GRID)
            painter.drawLine(QPointF(x, box.top()), QPointF(x, box.bottom()))
            if i % 2 == 0:
                width = min(width, box.width() / 2)
                start = max(box.left(), min(x - width / 2, box.right() - width))
                align = _LEFT if i == 0 else _RIGHT if i == 2 * count else Qt.AlignmentFlag.AlignCenter
                painter.setPen(_MUTED)
                _draw_number(painter, QRectF(start, y, width, 18), align, labels[i // 2])

    def _grid(self, painter, band, trace):
        x, right, mid = band.left(), band.right(), band.center().y()
        if trace and trace.focused and self._count > 1:
            tint = QColor(trace.color)
            tint.setAlpha(23)
            painter.fillRect(QRectF(0, band.top(), right, band.height()), tint)
            painter.fillRect(QRectF(0, band.top(), 3, band.height()), QColor(trace.color))
        if self._dense:
            painter.setPen(_GRID)
            painter.drawLine(QPointF(x, mid), QPointF(right, mid))
        else:
            painter.setPen(QColor(trace.color) if trace else _MUTED)
            title = " · ".join(filter(None, (trace.label, trace.function))) if trace else "div"
            text = painter.fontMetrics().elidedText(title, Qt.TextElideMode.ElideMiddle, int(x - 15))
            painter.drawText(QRectF(6, band.top() + 1, x - 14, 15), _RIGHT, text)
            labels = _tick_labels(trace)
            for i in range(-3, 4):
                y = mid - i * band.height() / 8
                painter.setPen(_MIDDLE if not i else _MINOR if i % 2 else _GRID)
                painter.drawLine(QPointF(x, y), QPointF(right, y))
                if i % 2 or not labels:
                    continue
                painter.setPen(QColor(trace.color) if trace and not i else _MUTED)
                _draw_number(painter, QRectF(3, y - 9, x - 11, 18), _RIGHT, labels[i // 2])
        painter.setPen(_MIDDLE)
        painter.drawLine(QPointF(0 if self._dense else x, band.top()), band.topRight())

    def _ordered(self):
        rows = list(enumerate(self.traces))
        if self.mode == "overlay":
            # Keep slower, sparse channels legible over a dense high-rate noise band.
            if len(rows) <= 4:
                width = self.plot_rect().width()
                rows.sort(key=lambda row: (len(row[1].points) <= width, row[1].focused))
            else:
                rows.sort(key=lambda row: row[1].focused)
        return rows

    def _draw_layer(self, painter):
        box = self.plot_rect()
        self._time_grid(painter, box)
        if not self.traces:
            painter.setPen(_MUTED)
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, "Select a channel")
            return
        if self.mode == "overlay":
            self._grid(painter, box, None)
        else:
            for index, trace in enumerate(self.traces):
                self._grid(painter, self._band(index), trace)
        painter.setPen(_MIDDLE)
        painter.drawLine(box.bottomLeft(), box.bottomRight())
        x_pixel = self._x_pixel()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        dim = (
            self.mode == "overlay"
            and len(self.traces) > 4
            and any(t.focused and t.points for t in self.traces)
        )
        for index, trace in self._ordered():
            band = self._band(index)
            if not trace.points:
                if self.mode == "lanes" or not any(t.points for t in self.traces):
                    painter.setPen(_MUTED)
                    painter.drawText(band, Qt.AlignmentFlag.AlignCenter, "No data")
                    if self.mode == "overlay":
                        break
                continue
            painter.setClipRect(band)
            color = QColor(trace.color)
            if dim and not trace.focused:
                color.setAlpha(65)
            painter.setPen(QPen(color, 1.8 if trace.focused else 1.4))
            y_pixel = self._y_pixel(trace, band)
            for run in _runs(trace, *self.limits):
                visible = MeasurementPlot._envelope(run, *self.limits, max(1, round(box.width())))
                MeasurementPlot._draw_run(painter, visible, x_pixel, y_pixel)
            painter.setClipping(False)

    def _readings(self, painter):
        for index, trace in enumerate(self.traces):
            band = self._band(index)
            y = band.center().y()
            width = int(band.left()) - 16
            value = trace.value if self.cursor_time is None else trace.value_at(self.cursor_time)
            metrics = painter.fontMetrics()
            single = metrics.horizontalAdvance(trace.label + "  " + value) <= width
            dy = 0 if single else 8
            name = metrics.elidedText(trace.label, Qt.TextElideMode.ElideMiddle, width)
            painter.setPen(QColor(trace.color))
            painter.drawText(QRectF(8, y - dy - 8, width, 16), _LEFT, name)
            if not trace.focused:
                painter.setPen(_MUTED)
            _draw_number(painter, QRectF(8, y + dy - 8, width, 16), _RIGHT, value)

    def _cursor(self, painter):
        seconds = self.cursor_time
        box = self.plot_rect()
        x_pixel = self._x_pixel()
        x = x_pixel(seconds)
        painter.setPen(_CURSOR)
        painter.drawLine(QPointF(x, 26), QPointF(x, box.bottom()))
        step = (self.limits[1] - self.limits[0]) / box.width()
        decimals = min(9, max(3, 1 - math.floor(math.log10(step))))
        text = _clock(seconds, self._unit(), decimals)
        width = painter.fontMetrics().horizontalAdvance(text) + 16
        stamp = QRectF(max(0, min(x - width / 2, self.width() - width)), 5, width, 21)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(_CURSOR)
        painter.drawRoundedRect(stamp, 4, 4)
        painter.setPen(QPen(_BACKGROUND, 1.5))
        painter.drawText(stamp, Qt.AlignmentFlag.AlignCenter, text)
        for index, trace in self._ordered():
            point = trace.point_at(seconds) if trace.points else None
            if point is None:
                continue
            band = self._band(index)
            pos = QPointF(x_pixel(point[0]), self._y_pixel(trace, band)(point[1]))
            if band.contains(pos):
                painter.setBrush(QColor(trace.color))
                radius = 4.5 if trace.focused else 3.5
                painter.drawEllipse(pos, radius, radius)

    def paintEvent(self, event):
        # Cursor drags only repaint the markers and readings over the cached curves.
        ratio = self.devicePixelRatioF()
        if (
            self._layer is None
            or self._layer.devicePixelRatio() != ratio
            or self._layer.size() != self.size() * ratio
        ):
            self._layer = QPixmap(self.size() * ratio)
            self._layer.setDevicePixelRatio(ratio)
            self._layer.fill(_BACKGROUND)
            with QPainter(self._layer) as painter:
                painter.setFont(_font(12))
                self._draw_layer(painter)
        with QPainter(self) as painter:
            painter.drawPixmap(0, 0, self._layer)
            painter.setFont(_font(12))
            if self._dense:
                self._readings(painter)
            if self.cursor_time is not None:
                self._cursor(painter)

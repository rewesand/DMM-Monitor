"""Time-matched, independent X and Y instrument axes."""

import math

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QScrollBar, QToolTip, QWidget

from dmm_monitor.panel_controls import _MUTED, _font, _reading_font, _reading_html
from dmm_monitor.plots import _FRAME, _GRID
from dmm_monitor.readout import (
    format_display_number,
    group_digits,
    temperature_bounds,
    temperature_decimals,
    voltage_display_quantum,
)
from dmm_monitor.xy import MAX_SAMPLES, linear_fit, pair_series, pair_sources
from dmm_monitor.xy_export import export_pairs


def _duration(seconds):
    if seconds == 0:
        return "0 ms"
    if abs(seconds) < 0.001:
        return f"{seconds * 1e6:.4g} µs"
    if abs(seconds) < 1:
        return f"{seconds * 1e3:.4g} ms"
    return f"{seconds:.4g} s"


def _ticks(values, unit, divisions, models=()):
    low, high = min(values), max(values)
    for model in models:
        decimals = temperature_decimals(model, unit)
        if decimals is not None:
            origin, end = temperature_bounds(low, high, decimals, divisions)
            step = (end - origin) / divisions
            labels = [
                format_display_number(origin + i * step, unit, model=model) for i in range(divisions + 1)
            ]
            return origin, end - origin, labels
    magnitude = max(abs(low), abs(high))
    width = max((high - low) * 1.16, magnitude * 1e-10, 8 * (voltage_display_quantum(unit) or 1e-15))
    step = width / divisions
    origin = (high + low - width) / 2
    digits = min(15, max(3, 2 + math.ceil(math.log10(max(magnitude, step) / step))))
    labels = [format_display_number(origin + i * step, unit, digits) for i in range(divisions + 1)]
    return origin, width, labels


def _signature(view):
    if view is None:
        return None
    key = view.visible_series
    return (
        id(view.session),
        view.source,
        key,
        view.session.series_len(key),
        view.resets.get(key, 0),
        view.rel,
        view.divisor,
        view.color,
        view.held,
    )


def _series_model(view):
    # A recording can be displayed on a card configured for a different meter.
    key = view.visible_series if view else None
    return key.model if key else None


def _count(number):
    return f"{group_digits(str(number))} {'pair' if number == 1 else 'pairs'}"


def _caption(axes):
    functions = dict.fromkeys(axis.function for axis in axes if axis.function)
    return "  ·  ".join(filter(None, (" / ".join(functions), axes[0].unit)))


def _source_name(label, axis, view):
    fields = [label]
    if axis.function != label:
        fields.append(axis.function)
    if axis.channel:
        fields.append(f"CH {axis.channel}")
    if axis.reference is not None:
        fields.append("REL")
    if view and view.held:
        fields.append("Paused")
    return "  ·  ".join(filter(None, fields))


class XYPlot(QWidget):
    """One shared horizontal scale, with a separate plot area for each Y unit."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(270, 165)
        self.setAccessibleName("X–Y scatter plot")
        self.tolerance = None
        self.fit_enabled = False
        self._signature = None
        self._scroll = QScrollBar(Qt.Orientation.Vertical, self)
        self._scroll.valueChanged.connect(self._invalidate)
        self.set_series(None, [], "", 0)

    @property
    def pairs(self):
        return self.result.pairs

    @property
    def pair_count(self):
        return sum(len(result.pairs) for result in self.results)

    @property
    def has_measurements(self):
        return any(result.pairs for result in self.results)

    @property
    def status_text(self):
        if not self.results:
            return self.result.message
        if len(self.results) == 1:
            fields = [self._series_status(0)]
        else:
            fields = [f"{len(self.results)} series", _count(self.pair_count)]
        if any(result.truncated for result in self.results):
            fields.append(f"Last {group_digits(str(MAX_SAMPLES))} readings per axis")
        return "   ·   ".join(fields)

    def _series_status(self, index):
        result = self.results[index]
        if result.message and not self._empty_message:
            return result.message
        if result.message and not result.tolerance_s and self.tolerance is None:
            return _count(0)
        mode = "Auto" if self.tolerance is None else "Manual"
        return f"{_count(len(result.pairs))}   ·   |Δt| ≤ {_duration(result.tolerance_s)} ({mode})"

    def set_tolerance(self, seconds=None):
        """None uses half the faster sample period for each pair of sources, up to 250 ms."""
        if seconds is not None and (not math.isfinite(seconds) or seconds < 0):
            raise ValueError("The maximum time difference must be finite and nonnegative.")
        self.tolerance = seconds
        self.set_series(*self._sources)

    def set_sources(self, x_view, y_view, x_label, y_label, span):
        self.set_series(x_view, [(y_view, y_label)], x_label, span)

    def set_series(self, x_view, ys, x_label, span):
        """Select ordered (view, label) Y sources. Results and fits retain that order."""
        ys = tuple(ys)
        labels = tuple(label for _, label in ys)
        if self._signature and (x_label, labels) != (self._sources[2], self._y_labels):
            self._scroll.setValue(0)
        self._sources = (x_view, ys, x_label, span)
        signature = (
            _signature(x_view),
            tuple((_signature(y), label) for y, label in ys),
            x_label,
            span,
            self.tolerance,
        )
        if signature == self._signature:
            return
        self.results = pair_series(x_view, (y for y, _ in ys), span, self.tolerance)
        self.result = self.results[0] if self.results else pair_sources(x_view, None, span, self.tolerance)
        self._signature = signature
        self._x_model = _series_model(x_view)
        self._y_models = tuple(_series_model(y) for y, _ in ys)
        self._x_color = QColor(x_view.color if x_view else _MUTED)
        self._colors = tuple(QColor(y.color if y else _MUTED) for y, _ in ys)
        self._y_labels = labels
        self._x_name = _source_name(x_label, self.result.x_axis, x_view)
        self._y_names = tuple(
            _source_name(label, result.y_axis, view)
            for (view, label), result in zip(ys, self.results, strict=True)
        )
        units = {}
        for index, result in enumerate(self.results):
            units.setdefault(result.y_axis.base_unit, []).append(index)
        self.groups = tuple(tuple(indices) for indices in units.values())
        self._y_titles = {group: _caption([self.results[i].y_axis for i in group]) for group in self.groups}
        self._empty_message = (
            self.result.message if all(r.message == self.result.message for r in self.results) else ""
        )
        self._refresh_fit()

    def set_fit(self, enabled: bool):
        if self.fit_enabled != enabled:
            self.fit_enabled = enabled
            self._refresh_fit()

    def _refresh_fit(self):
        self.fits = tuple(linear_fit(r.pairs) if self.fit_enabled else None for r in self.results)
        self.fit = self.fits[0] if self.fits else None
        description = [f"X   {self._x_name}", self.status_text]
        if self._empty_message:
            description.append(self._empty_message)
        for i, name in enumerate(self._y_names):
            description.append(f"Y   {name}   {self._series_status(i)}")
            if self.fit_enabled and self.results[i].pairs:
                description.append(self._fit_label(i))
        self.setAccessibleDescription("\n".join(description))
        self._layout()

    def _fit_label(self, index, digits=7):
        fit = self.fits[index]
        if fit is None:
            return "Fit needs two distinct X values"
        result = self.results[index]
        x, y = result.x_axis.unit, result.y_axis.unit
        r2 = "—" if fit.r_squared is None else f"{fit.r_squared:.{digits}g}"
        return f"a {fit.slope:.{digits}g} {y}/{x}   ·   b {fit.intercept:.{digits}g} {y}   ·   R² {r2}"

    def save_csv(self, path):
        return export_pairs(path, self._sources[2], self._y_labels, self.results)

    @property
    def _pixels(self):
        return self._series_pixels[0] if self._series_pixels else QPolygonF()

    def _invalidate(self):
        self._series_pixels = [QPolygonF() for _ in self.results]
        self._legend_tips = []
        self.update()

    def event(self, event):
        if event.type() == QEvent.Type.ToolTip:
            tip = self._tooltip(event.pos())
            if tip:
                QToolTip.showText(event.globalPos(), _reading_html(tip), self)
            else:
                QToolTip.hideText()
            return True
        return super().event(event)

    def _tooltip(self, pos):
        for rect, text in self._legend_tips:
            if rect.contains(pos):
                return text
        if not self._viewport.contains(pos):
            return ""
        best, distance = None, 100
        for series, points in enumerate(self._series_pixels):
            for index, point in enumerate(points):
                d = (point.x() - pos.x()) ** 2 + (point.y() - pos.y()) ** 2
                if d <= distance and self._viewport.contains(point):
                    best, distance = (series, index), d
        if best is None:
            return ""
        series, index = best
        result = self.results[series]
        pair = result.pairs[index]
        ux, uy = result.x_axis.unit, result.y_axis.unit
        x = format_display_number(pair.x, ux, 12, model=self._x_model)
        y = format_display_number(pair.y, uy, 12, model=self._y_models[series])
        return (
            f"X   {x} {ux}   ·   {self._x_name}\n"
            f"Y   {y} {uy}   ·   {self._y_names[series]}\n"
            f"Y − X time   {_duration(pair.delta_s)}   ·   |Δt| ≤ {_duration(result.tolerance_s)}"
        )

    def wheelEvent(self, event):
        if self._scroll.maximum():
            self._scroll.wheelEvent(event)
        else:
            super().wheelEvent(event)

    def resizeEvent(self, event):
        self._layout()
        super().resizeEvent(event)

    def _layout(self):
        """Keep the X legend and tick labels visible while scrolling Y groups."""
        self._font = _reading_font(max(10, min(16, self.width() // 60, self.height() // 17)))
        metrics = QFontMetrics(self._font)
        self._line = line = metrics.height() + 2
        header = line + 4
        footer = 2 * line + 8 if self.has_measurements else 0
        available = self.height() - header - footer
        self._fit_row = self.fit_enabled and (len(self.results) > 1 or self.width() < 660)
        labels_height = line * (
            len(self.results) + (sum(bool(r.pairs) for r in self.results) if self._fit_row else 0)
        )
        populated = [group for group in self.groups if any(self.results[i].pairs for i in group)]
        # Keep enough room for at least three Y ticks and the vertical caption.
        title_width = max(
            (metrics.horizontalAdvance(self._y_titles[group]) for group in populated), default=0
        )
        min_height = max(min(title_width + 6, 10 * line), (4 if len(populated) > 1 else 3) * line)
        self._gap = line + 4
        band = max(min_height + self._gap, (available - labels_height) / max(1, len(populated)))
        self._graph_height = band - self._gap
        content = labels_height + len(populated) * band
        if self._empty_message:
            content += 4 * line
        limit = max(0, round(content - available))
        self._scroll.setRange(0, limit)
        self._scroll.setSingleStep(line)
        self._scroll.setPageStep(available)
        self._scroll.setVisible(bool(limit))
        bar = self._scroll.sizeHint().width() if limit else 0
        width = self.width() - bar
        self._scroll.setGeometry(width, header, bar, available)
        self._viewport = QRectF(0, header, width, available)
        self._invalidate()
        if not populated:
            return

        nx = 6 if width >= 980 else 4
        ny = 4 if self._graph_height >= 4 * line else 2
        self._x_ticks = _ticks(
            [p.x for result in self.results for p in result.pairs],
            self.result.x_axis.unit,
            nx,
            (self._x_model,),
        )
        self._y_ticks = {
            group: _ticks(
                [p.y for i in group for p in self.results[i].pairs],
                self.results[group[0]].y_axis.unit,
                ny,
                (self._y_models[i] for i in group if self.results[i].pairs),
            )
            for group in populated
        }
        widest_y = max(
            metrics.horizontalAdvance(s) for _, _, labels in self._y_ticks.values() for s in labels
        )
        self._left = min(widest_y + line + 14, width * 0.42)
        self._right = width - min(metrics.horizontalAdvance(self._x_ticks[2][-1]) / 2 + 8, width * 0.2)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), Qt.GlobalColor.black)
        painter.setFont(self._font)
        self._legend_tips = []
        self._legend(painter, 2, "X", self._x_name, self._x_color, self.status_text if self.results else "")
        if self.has_measurements:
            self._draw_x_axis(painter)
        painter.setClipRect(self._viewport)
        top = self._viewport.top() - self._scroll.value()
        for group in self.groups:
            for index in group:
                top = self._draw_series_legend(painter, top, index)
            if not any(self.results[i].pairs for i in group):
                continue
            graph = QRectF(self._left, top + self._gap / 2, self._right - self._left, self._graph_height)
            if graph.intersects(self._viewport):
                self._draw_graph(painter, graph, group)
            top += self._gap + graph.height()
        if self._empty_message:
            painter.setPen(QColor(_MUTED))
            painter.drawText(
                QRectF(
                    8, top, self._viewport.width() - 16, max(4 * self._line, self._viewport.bottom() - top)
                ),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                self._empty_message,
            )

    def _legend(self, painter, top, letter, name, color, status, status_color=None):
        width, line = self._viewport.width(), self._line
        metrics = painter.fontMetrics()
        status_width = min(width * 0.64, metrics.horizontalAdvance(status) + 6) if status else 0
        left = QRectF(8, top, width - status_width - 24, line)
        right = QRectF(width - status_width - 8, top, status_width, line)
        label = f"{letter}   {name}"
        painter.save()
        painter.setFont(_font(self._font.pixelSize()))
        painter.setPen(color)
        painter.drawText(
            left,
            Qt.AlignmentFlag.AlignVCenter,
            painter.fontMetrics().elidedText(label, Qt.TextElideMode.ElideRight, int(left.width())),
        )
        painter.restore()
        if status:
            painter.setPen(status_color or QColor(_MUTED))
            painter.drawText(
                right,
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                metrics.elidedText(status, Qt.TextElideMode.ElideRight, int(status_width)),
            )
        rect = QRectF(0, top, width, line)
        if letter == "Y":
            rect = rect.intersected(self._viewport)
        self._legend_tips.append((rect, f"{label}\n{status}".strip()))

    def _fit_color(self, index):
        if len(self.results) > 1:
            return self._colors[index].lighter(130)
        return QColor("#ffba76" if self._colors[index].blue() > 195 else "#8ae4ff")

    def _draw_series_legend(self, painter, top, index):
        result = self.results[index]
        status = self._series_status(index) if len(self.results) > 1 else ""
        show_fit = self.fit_enabled and result.pairs
        color = None
        if show_fit and not self._fit_row:
            status = self._fit_label(index)
            color = self._fit_color(index)
        self._legend(painter, top, "Y", self._y_names[index], self._colors[index], status, color)
        top += self._line
        if show_fit and self._fit_row:
            rect = QRectF(8, top, self._viewport.width() - 16, self._line)
            for digits in (7, 5, 3):
                label = self._fit_label(index, digits)
                if painter.fontMetrics().horizontalAdvance(label) <= rect.width():
                    break
            painter.setPen(self._fit_color(index))
            painter.drawText(
                rect,
                Qt.AlignmentFlag.AlignVCenter,
                painter.fontMetrics().elidedText(label, Qt.TextElideMode.ElideRight, int(rect.width())),
            )
            self._legend_tips.append((rect.intersected(self._viewport), self._fit_label(index)))
            top += self._line
        return top

    def _draw_x_axis(self, painter):
        metrics = painter.fontMetrics()
        bottom, width = self._viewport.bottom(), self._viewport.width()
        labels = self._x_ticks[2]
        nx = len(labels) - 1
        spacing = (self._right - self._left) / nx
        longest = max(metrics.horizontalAdvance(label) for label in labels) + 10
        stride = next((n for n in range(1, nx + 1) if nx % n == 0 and spacing * n >= longest), nx)
        painter.setPen(Qt.GlobalColor.white)
        for i in range(0, nx + 1, stride):
            px = self._left + i * spacing
            size = min(metrics.horizontalAdvance(labels[i]) + 6, width / 2)
            pos = max(0, min(px - size / 2, width - size))
            painter.drawText(QRectF(pos, bottom, size, self._line), Qt.AlignmentFlag.AlignCenter, labels[i])
        painter.setPen(self._x_color)
        painter.drawText(
            QRectF(self._left, bottom + self._line + 2, self._right - self._left, self._line),
            Qt.AlignmentFlag.AlignCenter,
            _caption([self.result.x_axis]),
        )

    def _draw_graph(self, painter, graph, group):
        x0, dx, xt = self._x_ticks
        y0, dy, yt = self._y_ticks[group]
        line = self._line
        painter.save()
        painter.translate(2, graph.bottom())
        painter.rotate(-90)
        painter.setPen(self._colors[group[0]] if len(group) == 1 else QColor("white"))
        title = painter.fontMetrics().elidedText(
            self._y_titles[group], Qt.TextElideMode.ElideMiddle, int(graph.height())
        )
        painter.drawText(QRectF(0, 0, graph.height(), line), Qt.AlignmentFlag.AlignCenter, title)
        painter.restore()
        grid = QPen(QColor(_GRID), 1)
        for i, label in enumerate(yt):
            py = graph.bottom() - i * graph.height() / (len(yt) - 1)
            painter.setPen(grid)
            painter.drawLine(QPointF(graph.left(), py), QPointF(graph.right(), py))
            painter.setPen(Qt.GlobalColor.white)
            painter.drawText(
                QRectF(line + 6, py - line / 2, graph.left() - line - 12, line),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                label,
            )
        painter.setPen(grid)
        for i in range(len(xt)):
            px = graph.left() + i * graph.width() / (len(xt) - 1)
            painter.drawLine(QPointF(px, graph.top()), QPointF(px, graph.bottom()))
        painter.setPen(QPen(QColor(_FRAME), 1))
        painter.drawRect(graph)
        painter.save()
        painter.setClipRect(graph, Qt.ClipOperation.IntersectClip)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        sx, sy = graph.width() / dx, graph.height() / dy
        left, bottom = graph.left(), graph.bottom()
        for index in group:
            pairs = self.results[index].pairs
            if not pairs:
                continue
            pen = QPen(self._colors[index], 3 if len(pairs) >= 300 else 4)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            if not self._series_pixels[index]:
                self._series_pixels[index] = QPolygonF(
                    [QPointF(left + (p.x - x0) * sx, bottom - (p.y - y0) * sy) for p in pairs]
                )
            painter.drawPoints(self._series_pixels[index])
            fit = self.fits[index]
            if fit is not None:
                painter.setPen(QPen(self._fit_color(index), 1.4, Qt.PenStyle.DashLine))
                painter.drawLine(
                    *(QPointF(left + (xv - x0) * sx, bottom - (yv - y0) * sy) for xv, yv in fit.endpoints)
                )
        painter.restore()

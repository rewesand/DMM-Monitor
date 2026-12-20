"""Statistic guides shared by Overview, Lanes and Overlay in the trace's own scale."""

import math
from itertools import pairwise
from statistics import median_low

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPen, QPolygonF

from dmm_monitor.panel_controls import _reading_font
from dmm_monitor.plots import MeasurementPlot

_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter


def _plot_runs(visible, breaks, limits, area):
    """Split at pauses before reducing either the readings or the smoothed trend."""
    left, right = limits
    # Older recordings can have a long acquisition pause without a restart flag.
    # Account for the first/min/max/last reduction of dense plots before splitting.
    if len(visible) > 2:
        steps = [b[0] - a[0] for a, b in pairwise(visible) if b[0] > a[0]]
        if steps:
            limit = max(0.1, 8 * median_low(steps))
            if len(steps) >= 64:
                limit = max(limit, 4 * (visible[-1][0] - visible[0][0]) / len(steps))
            if max(steps) > limit:
                gaps = [b[0] for a, b in pairwise(visible) if b[0] - a[0] > limit]
                breaks = sorted(set(breaks).union(gaps))
    return [
        MeasurementPlot._envelope(run, left, right, max(1, int(area.width())))
        for run in MeasurementPlot._trace_runs(visible, breaks)
    ]


def _draw_strip(painter, area, lower, upper, color):
    """Use one fill and the same dashed boundaries for flat and varying bands."""
    painter.setBrush(Qt.BrushStyle.NoBrush)
    if lower != upper:
        tint = QColor(color)
        tint.setAlpha(48)
        painter.setBrush(tint)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawPolygon(QPolygonF([*lower, *reversed(upper)]))
    for boundary in (lower, upper) if lower != upper else (lower,):
        # A horizontal extremum loses half the stroke to the plot's clip rectangle.
        a, b = boundary[0], boundary[-1]
        edge = len(boundary) == 2 and a.y() == b.y() and min(a.y() - area.top(), area.bottom() - a.y()) < 1
        painter.setPen(QPen(color, 2.6 if edge else 1.7, Qt.PenStyle.DashLine, Qt.PenCapStyle.FlatCap))
        painter.drawPolyline(QPolygonF(boundary))


def _draw_guide(painter, area, limits, project, guide, color):
    """Draw a statistic in the measured curve's coordinates without affecting its scale."""
    x0, x1, low0, low1, high0, high1 = guide
    left, right = max(limits[0], x0), min(limits[1], x1)
    if right < left:
        return

    def segment(y0, y1):
        if x0 == x1:
            point = project(x0, y0)
            return point - QPointF(10, 0), point + QPointF(10, 0)
        if left > x0 or right < x1:
            slope = (y1 - y0) / (x1 - x0)
            y0, y1 = y0 + slope * (left - x0), y1 - slope * (x1 - right)
        return project(left, y0), project(right, y1)

    painter.save()
    painter.setClipRect(area, Qt.ClipOperation.IntersectClip)
    _draw_strip(painter, area, segment(low0, low1), segment(high0, high1), color)
    painter.restore()


def _draw_band(painter, area, project, segments, radius, color):
    """Follow the moving median without joining either edge across a pause."""
    if not 0 <= radius < math.inf:
        return
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setClipRect(area, Qt.ClipOperation.IntersectClip)
    for points in segments:
        if not points:
            continue

        def boundary(delta):
            line = [project(x, y, delta) for x, y in points]
            if len(line) == 1:
                return [line[0] - QPointF(1.5, 0), line[0] + QPointF(1.5, 0)]
            return line

        _draw_strip(painter, area, boundary(-radius), boundary(radius), color)
    painter.restore()


def _draw_smoothed(painter, area, project, segments, color):
    """Keep moving-median segments separate across pauses and invalid readings."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setClipRect(area, Qt.ClipOperation.IntersectClip)
    # Give each dash an outline so it remains visible on a dense trace of the same colour.
    outline = QColor("#000000")
    pens = []
    for ink, width in ((outline, 5.5), (color, 2.7)):
        pen = QPen(ink, width, Qt.PenStyle.CustomDashLine, Qt.PenCapStyle.FlatCap)
        pen.setDashPattern([10 / width, 4 / width])
        pens.append(pen)
    for points in segments:
        if len(points) == 1:
            painter.setBrush(color)
            painter.setPen(QPen(outline, 1))
            painter.drawEllipse(project(*points[0]), 2.2, 2.2)
            continue
        vertices = QPolygonF([project(x, y) for x, y in points])
        for pen in pens:
            painter.setPen(pen)
            painter.drawPolyline(vertices)
    painter.restore()


def _draw_markers(painter, area, project, points, color):
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setClipRect(area, Qt.ClipOperation.IntersectClip)
    painter.setPen(QPen(color, 2))
    painter.setBrush(QColor("#091522"))
    for x, y in points:
        center = project(x, y)
        if area.adjusted(-1e-6, -1e-6, 1e-6, 1e-6).contains(center):
            painter.drawEllipse(center, 5, 5)
            painter.drawEllipse(center, 1, 1)
    painter.restore()


def _draw_annotation(painter, area, text, color):
    """Keep the explanation inside the plot. The tooltip also carries the full text."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setClipRect(area, Qt.ClipOperation.IntersectClip)
    available = area.adjusted(6, 6, -6, -6) if area.height() > 60 else area.adjusted(1, 1, -1, -1)
    lines = text.splitlines()
    for size in range(15, 10, -1):
        font = _reading_font(size)
        metrics = QFontMetricsF(font, painter.device())
        width = max(metrics.horizontalAdvance(line) for line in lines)
        if width + 18 <= available.width() and metrics.height() * len(lines) + 8 <= available.height():
            break
    if metrics.height() * len(lines) > available.height():
        compact = "    ".join(lines)
        lines = [compact if metrics.horizontalAdvance(compact) + 18 <= available.width() else lines[0]]
        width = metrics.horizontalAdvance(lines[0])
    height = min(available.height(), metrics.height() * len(lines) + 8)
    panel = QRectF(available.topLeft(), available.size())
    panel.setWidth(min(width + 18, available.width()))
    panel.setHeight(height)
    painter.setBrush(QColor(8, 20, 32, 235))
    edge = QColor(color)
    edge.setAlpha(160)
    painter.setPen(QPen(edge, 1))
    painter.drawRoundedRect(panel, 4, 4)
    painter.setFont(font)
    line_height = min(metrics.height(), height / len(lines))
    top = panel.top() + (height - len(lines) * line_height) / 2
    for i, line in enumerate(lines):
        painter.save()
        painter.setPen(color if i == 0 else QColor("#edf5ff"))
        painter.translate(panel.left() + 9, top + i * line_height)
        span = max(1, metrics.horizontalAdvance(line) + 1)
        painter.scale(min(1, (panel.width() - 17) / span), 1)
        painter.drawText(QRectF(0, 0, span, line_height), _LEFT, line)
        painter.restore()
    painter.restore()


def draw_background(painter, area, limits, project, trace):
    """Draw fills and guides below the measured readings. Return any foreground curve."""
    if project is None:
        return ()
    annotation = getattr(trace, "annotation", "")
    guide = getattr(trace, "guide", None)
    if guide is not None and not annotation:
        _draw_guide(painter, area, limits, project, guide, QColor(trace.color))
    radius = getattr(trace, "band_radius", None)
    if annotation and radius is None:
        return ()
    runs = []
    for segment in getattr(trace, "smoothed", ()) or ():
        if segment and segment[-1][0] >= limits[0] and segment[0][0] <= limits[1]:
            runs.extend(_plot_runs(segment, trace.breaks, limits, area))
    if runs and radius is not None:
        _draw_band(painter, area, project, runs, radius, QColor(trace.color))
        return ()
    return runs


def draw_foreground(painter, area, project, trace, trend):
    """Only standalone trends, markers and captions go above the readings."""
    if trend:
        _draw_smoothed(painter, area, project, trend, QColor(trace.color))
    annotation = getattr(trace, "annotation", "")
    markers = getattr(trace, "marker_points", ())
    if annotation:
        _draw_annotation(painter, area, annotation, QColor(trace.color))
    elif markers and project is not None:
        _draw_markers(painter, area, project, markers, QColor(trace.color))

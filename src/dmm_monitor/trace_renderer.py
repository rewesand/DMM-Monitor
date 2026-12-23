"""Screen-space drawing for measurement traces. No acquisition or analysis state."""

import math
from itertools import pairwise
from statistics import median
from time import perf_counter

from PySide6.QtCore import QPointF
from PySide6.QtGui import QPainter


def _live_speed(views):
    """Use the fastest running input, including other cards and scanner channels."""
    shortest, fastest = math.inf, 0.0
    for view in views:
        if view.phase != "running" or not view.is_live_series or view.held or view.awaiting_new_series:
            continue
        for state in view.actual.values():
            plc = state.get("nplc")
            if plc and plc > 0:
                shortest = min(shortest, plc)
        for key in view.session.keys:
            if key.nplc and key.nplc > 0:
                shortest = min(shortest, key.nplc)
            # Raw instrument timestamps (or host elapsed time), never the display
            # envelope. A single rearm gap must not disguise a rapid burst.
            times = [s.time_seconds for s in view.session.series(key, limit=17)]
            steps = [
                b - a
                for a, b in pairwise(times)
                if a is not None and b is not None and b > a and math.isfinite(b - a)
            ]
            if steps:
                fastest = max(fastest, 1 / median(steps))
    return shortest, fastest


def _plateau_edges(vertices):
    """Keep both ends of a flat stretch so overlapping caps don't thicken its edges."""
    points = iter(vertices)
    first = previous = next(points)
    yield first
    for point in points:
        if point.y() != previous.y():
            if previous is not first:
                yield previous
            yield point
            first = point
        previous = point
    if previous is not first:
        yield previous


def _segments(vertices, compact):
    """Keep inter-column connections, even for irregularly spaced samples."""
    points = _plateau_edges(vertices)
    if not compact or len(vertices) < 3:
        return [point for pair in pairwise(points) for point in pair]

    # A two-unit stroke already covers the full range of a single logical
    # column. Draw its actual extrema once instead of retracing that range.
    lines = []
    first = low = high = previous = next(points)
    column = math.floor(first.x())
    for point in points:
        current = math.floor(point.x())
        if current != column:
            if first is not previous:
                lines.extend((low, high) if low is not high else (first, previous))
            lines.extend((previous, point))
            first = low = high = point
            column = current
        elif point.y() < low.y():
            low = point
        elif point.y() > high.y():
            high = point
        previous = point
    if first is not previous:
        lines.extend((low, high) if low is not high else (first, previous))
    return lines


class TraceRenderer:
    """Share one paint budget across all tiles, traces and runs in a desktop frame."""

    def __init__(self):
        self.compact = False
        self._paint_seconds = 0.0
        self._light_frames = 0

    def begin_frame(self, views):
        shortest, fastest = _live_speed(views)
        elapsed, self._paint_seconds = self._paint_seconds, 0.0
        # The GUI polls every 120 ms. Leave most of that time for input and
        # analysis at high rates. Slow measurements and archives get full detail.
        if shortest > 10 and fastest < 5:
            self.compact = False
            self._light_frames = 0
            return
        budget = 0.020 if shortest <= 1 or fastest >= 50 else 0.045
        if elapsed > budget:
            self.compact = True
            self._light_frames = 0
        elif self.compact and elapsed:
            # Hysteresis prevents alternating between geometries on every tick.
            self._light_frames = self._light_frames + 1 if elapsed < budget / 3 else 0
            if self._light_frames >= 5:
                self.compact = False

    def draw_run(self, painter, visible, x_pixel, y_pixel):
        vertices = [QPointF(x_pixel(x), y_pixel(y)) for x, y in visible]
        if len(vertices) == 1:
            painter.drawEllipse(vertices[0], 2.5, 2.5)
        elif vertices:
            self.draw(painter, vertices)

    def draw(self, painter, vertices):
        start = perf_counter()
        painter.save()
        try:
            pen = painter.pen()
            pen.setWidthF(2.0)
            pen.setCosmetic(False)
            painter.setPen(pen)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            # Qt's joined AA path can stall for seconds on tall, overlapping
            # edges. Batch independent square-capped segments without joins.
            painter.drawLines(_segments(vertices, self.compact))
        finally:
            painter.restore()
            self._paint_seconds += perf_counter() - start

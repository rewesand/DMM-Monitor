"""Centered moving medians at observed timestamps in a fixed Overview window."""

from __future__ import annotations

import math
from array import array
from bisect import bisect_left, bisect_right, insort
from dataclasses import dataclass
from itertools import pairwise
from statistics import median_low
from threading import Event

_MAX_CENTERS = 512
_CHUNK = 1024
_LOAD = 512


@dataclass(frozen=True, slots=True)
class TrendResult:
    segments: tuple[tuple[tuple[float, float], ...], ...] = ()
    span: float | None = None
    delta: float | None = None
    residual_rms: float | None = None


def _observations(session, series, stats, cancelled):
    """Use packed numeric columns, inspecting metadata only around interruptions."""
    times, values = array("d"), array("d")
    cuts = {0}
    epoch = None
    period = None
    for start in range(stats.start_index, stats.stop_index, _CHUNK):
        if cancelled and cancelled.is_set():
            return None
        stop = min(start + _CHUNK, stats.stop_index)
        points = list(session.window_points(series, start, stop))
        if not points:
            cuts.add(len(times))
            continue
        last_epoch = session.series_first(series, stop - 1).scan_epoch_s
        if epoch is None:
            epoch = session.series_first(series, start).scan_epoch_s
        if len(points) != stop - start or last_epoch != epoch or stats.count <= _CHUNK:
            # Missing values disappear from window_points. Preserve their location
            # and short manual pauses even when adjacent readings are close in time.
            for i in range(start, stop):
                row = session.series_first(series, i)
                if row.overload or row.value is None:
                    cuts.add(len(times))
                else:
                    if row.auto_rearm is False or (row.scan_epoch_s != epoch and row.auto_rearm is not True):
                        cuts.add(len(times))
                    times.append(row.time_seconds)
                    values.append(row.value)
                epoch = row.scan_epoch_s
        else:
            for stamp, value in points:
                times.append(stamp)
                values.append(value)
        # Detect unmarked gaps using a local sampling period. A long pause
        # must not stretch the median or connect two unrelated runs.
        first = max(1, len(times) - len(points))
        steps = [times[i] - times[i - 1] for i in range(first, len(times))]
        positive = [dt for dt in steps if dt > 0]
        if positive and (len(positive) > 2 or period is None):
            period = median_low(positive)
        if period:
            limit = max(0.1, 8 * period)
            cuts.update(i for i, dt in enumerate(steps, first) if dt > limit)
    cuts.update(bisect_left(times, t) for t in session.series_breaks(series, stats.start_index))
    cuts.add(len(times))
    return times, values, sorted(cuts)


class _MedianWindow:
    """Sorted blocks with a cursor at the median, avoiding shifts of the entire window."""

    def __init__(self):
        self.blocks = []
        self.maxima = []
        self.middle = 0
        self.before = 0  # Number of readings strictly before the middle block.

    def add(self, value):
        i = bisect_left(self.maxima, value)
        if i == len(self.blocks):
            if not i:
                self.blocks.append([value])
                self.maxima.append(value)
                return
            i -= 1
            self.maxima[i] = value
            block = self.blocks[i]
            block.append(value)
        else:
            block = self.blocks[i]
            insort(block, value)
        if i < self.middle:
            self.before += 1
        if len(block) > 2 * _LOAD:
            self.blocks.insert(i + 1, block[_LOAD:])
            del block[_LOAD:]
            self.maxima.insert(i, block[-1])
            if i < self.middle:
                self.middle += 1

    def remove(self, value):
        i = bisect_left(self.maxima, value)
        block = self.blocks[i]
        del block[bisect_left(block, value)]
        if i < self.middle:
            self.before -= 1
        if block:
            self.maxima[i] = block[-1]
        else:
            del self.blocks[i]
            del self.maxima[i]
            if i < self.middle:
                self.middle -= 1

    def median(self, count):
        rank = (count - 1) // 2
        # The previous middle changes only by the ranks of entering/leaving points.
        while rank < self.before:
            self.middle -= 1
            self.before -= len(self.blocks[self.middle])
        while rank >= self.before + len(self.blocks[self.middle]):
            self.before += len(self.blocks[self.middle])
            self.middle += 1
        block = self.blocks[self.middle]
        j = rank - self.before
        lower = block[j]
        if count % 2:
            return lower
        upper = block[j + 1] if j + 1 < len(block) else self.blocks[self.middle + 1][0]
        return (lower + upper) * 0.5


def _running_medians(times, values, cuts, radius, cancelled):
    """Both edges advance monotonically. Each reading enters and leaves at most once."""
    levels = array("d")
    for start, stop in pairwise(cuts):
        window = _MedianWindow()
        left = right = start
        previous = None
        for i in range(start, stop):
            if i % _CHUNK == 0 and cancelled and cancelled.is_set():
                return None
            t = times[i]
            if t != previous:
                begin, end = t - radius, t + radius
                while left < right and times[left] < begin:
                    if left % _CHUNK == 0 and cancelled and cancelled.is_set():
                        return None
                    window.remove(values[left])
                    left += 1
                while right < stop and times[right] <= end:
                    if right % _CHUNK == 0 and cancelled and cancelled.is_set():
                        return None
                    window.add(values[right])
                    right += 1
                level = window.median(right - left)
                previous = t
            levels.append(level)
    return levels


def _segments(times, levels, cuts, cancelled):
    """Retain local extrema and real run endpoints without drawing across gaps."""
    count = len(times)
    if count <= _MAX_CENTERS:
        selected = range(count)
    else:
        # Very fragmented data can have more individual runs than screen pixels.
        # Keep the outer endpoints and the envelope even then, never bridge runs.
        indices = {0, count - 1}
        if len(cuts) - 1 <= _MAX_CENTERS // 4:
            for i in cuts[1:-1]:
                indices.update((i - 1, i))
        buckets = (_MAX_CENTERS - len(indices)) // 2
        for j in range(buckets):
            if cancelled and cancelled.is_set():
                return ()
            group = range(j * count // buckets, (j + 1) * count // buckets)
            indices.add(min(group, key=levels.__getitem__))
            indices.add(max(group, key=levels.__getitem__))
        selected = sorted(indices)

    segments = []
    stop = 0
    for i in selected:
        if i >= stop:
            segments.append([])
            stop = cuts[bisect_right(cuts, i)]
        if not segments[-1] or times[i] != segments[-1][-1][0]:
            segments[-1].append((times[i], levels[i]))
    return tuple(tuple(run) for run in segments)


def trend_statistics(session, series, stats, window_s: float, cancelled: Event | None = None) -> TrendResult:
    """Measure all points against their centered median before reducing the plotted curve."""
    if not stats.count or stats.first_time is None or not 0 < window_s < math.inf:
        return TrendResult()
    data = _observations(session, series, stats, cancelled)
    if not data:
        return TrendResult()
    times, values, cuts = data
    levels = _running_medians(times, values, cuts, window_s / 2, cancelled)
    if not levels or (cancelled and cancelled.is_set()):
        return TrendResult()
    if times[0] == times[-1]:
        return TrendResult(_segments(times, levels, cuts, cancelled))
    low, high = math.inf, -math.inf
    squares = []
    for start in range(0, len(values), _CHUNK):
        if cancelled and cancelled.is_set():
            return TrendResult()
        stop = start + _CHUNK
        centers = levels[start:stop]
        low, high = min(low, min(centers)), max(high, max(centers))
        errors = [value - level for value, level in zip(values[start:stop], centers)]
        squares.append(math.sumprod(errors, errors))
    segments = _segments(times, levels, cuts, cancelled)
    if cancelled and cancelled.is_set():
        return TrendResult()
    return TrendResult(
        segments=segments,
        span=high - low,
        delta=levels[-1] - levels[0],
        residual_rms=math.sqrt(math.fsum(squares) / len(values)),
    )

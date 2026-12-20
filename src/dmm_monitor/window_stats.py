"""Exact statistics of time windows, independent of plot decimation."""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from operator import attrgetter
from typing import TYPE_CHECKING

from dmm_monitor.sample_store import valid_points

if TYPE_CHECKING:
    from collections.abc import Sequence

    from dmm_monitor.session_data import Sample


@dataclass(frozen=True, slots=True)
class WindowStatistics:
    """Raw row indices are half-open. Only valid measurements contribute to count."""

    start_index: int = 0
    stop_index: int = 0
    count: int = 0
    minimum: float | None = None
    average: float | None = None
    maximum: float | None = None
    peak_to_peak: float | None = None
    duration_s: float | None = None
    first_time: float | None = None
    last_time: float | None = None
    minimum_point: tuple[float, float] | None = None
    maximum_point: tuple[float, float] | None = None


@dataclass(slots=True)
class _Block:
    """Summarize consecutive readings, retaining the first occurrence of each extreme."""

    count: int = 0
    total: float = 0.0
    correction: float = 0.0
    low: float = math.inf
    high: float = -math.inf
    low_time: float = 0.0
    high_time: float = 0.0
    first_time: float = 0.0
    last_time: float = 0.0

    @classmethod
    def from_rows(cls, rows: Sequence[Sample], start: int, stop: int, aligned: bool) -> _Block:
        block = cls()
        values = []
        if aligned:
            for time, value in valid_points(rows, start, stop):
                if not values:
                    block.first_time = time
                block.last_time = time
                if value < block.low:
                    block.low, block.low_time = value, time
                if value > block.high:
                    block.high, block.high_time = value, time
                values.append(value)
        else:
            values = [row.value for row in rows[start:stop] if row.value is not None and not row.overload]
            if values:
                block.low, block.high = min(values), max(values)
        block.count = len(values)
        block.total = math.fsum(values)
        # Preserve small readings when large opposite offsets cancel across blocks.
        values.append(-block.total)
        block.correction = math.fsum(values)
        return block

    def merge(self, other: _Block) -> _Block:
        if not self.count:
            return other
        if not other.count:
            return self
        low = self if self.low <= other.low else other
        high = self if self.high >= other.high else other
        parts = (self.total, self.correction, other.total, other.correction)
        total = math.fsum(parts)
        return _Block(
            count=self.count + other.count,
            total=total,
            correction=math.fsum((*parts, -total)),
            low=low.low,
            high=high.high,
            low_time=low.low_time,
            high_time=high.high_time,
            first_time=self.first_time,
            last_time=other.last_time,
        )

    def result(self, start: int, stop: int, aligned: bool) -> WindowStatistics:
        if not self.count:
            return WindowStatistics(start, stop)
        return WindowStatistics(
            start_index=start,
            stop_index=stop,
            count=self.count,
            minimum=self.low,
            average=self.total / self.count,
            maximum=self.high,
            peak_to_peak=self.high - self.low,
            first_time=self.first_time if aligned else None,
            last_time=self.last_time if aligned else None,
            duration_s=self.last_time - self.first_time if aligned else None,
            minimum_point=(self.low_time, self.low) if aligned else None,
            maximum_point=(self.high_time, self.high) if aligned else None,
        )


_time = attrgetter("time_seconds")


class WindowIndex:
    """An append-only tree. Only the two partial edge blocks need raw readings."""

    block_size = 128

    def __init__(self):
        self.start = 0
        self._levels = []
        self._last_request = None
        self._last_result = None

    def append_block(self, rows: Sequence[Sample], aligned: bool) -> None:
        block = _Block.from_rows(rows, len(rows) - self.block_size, len(rows), aligned)
        level = 0
        while True:
            if len(self._levels) == level:
                self._levels.append([])
            blocks = self._levels[level]
            blocks.append(block)
            if len(blocks) % 2:
                break
            block = blocks[-2].merge(block)
            level += 1

    def _range(self, rows: Sequence[Sample], start: int, stop: int, aligned: bool) -> _Block:
        size = self.block_size
        left = (start + size - 1) // size
        right = stop // size
        if left >= right:
            return _Block.from_rows(rows, start, stop, aligned)
        total = _Block.from_rows(rows, start, left * size, aligned) if start % size else _Block()
        while left < right:
            # At each position take the largest aligned subtree that still fits.
            depth = (right - left).bit_length() - 1
            if left:
                depth = min(depth, (left & -left).bit_length() - 1)
            total = total.merge(self._levels[depth][left >> depth])
            left += 1 << depth
        if stop % size:
            total = total.merge(_Block.from_rows(rows, right * size, stop, aligned))
        return total

    def query(
        self,
        rows: Sequence[Sample],
        aligned: bool,
        span: float,
        start_index: int,
        left_time: float | None,
        end_time: float | None,
    ) -> WindowStatistics:
        stop = len(rows)
        start = min(stop, max(start_index, self.start))
        request = start, stop, span, left_time, end_time, aligned
        if request == self._last_request:
            return self._last_result
        bounded = span > 0 or left_time is not None or end_time is not None
        if start == stop or (bounded and not aligned):
            return WindowStatistics(start, start)
        if any(t is not None and not math.isfinite(t) for t in (left_time, end_time)):
            return WindowStatistics(start, start)
        if bounded:
            end = rows[-1].time_seconds if end_time is None else end_time
            if end_time is not None and end < rows[-1].time_seconds:
                stop = bisect_right(rows, end, lo=start, key=_time)
            if span > 0:
                left_time = max(left_time, end - span) if left_time is not None else end - span
            if left_time is not None:
                start = bisect_left(rows, left_time, lo=start, hi=stop, key=_time)
        result = self._range(rows, start, stop, aligned).result(start, stop, aligned)
        self._last_request, self._last_result = request, result
        return result

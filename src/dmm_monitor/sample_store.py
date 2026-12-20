"""Compact reading storage and an incremental index for time-series plots."""

from __future__ import annotations

from array import array
from bisect import bisect_right
from collections import deque
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime
from math import copysign, isfinite
from operator import index as integer_index

_BLOCK = 1024
_RECENT_BLOCKS = 33  # At least 32,768 original samples for the live spectrum.


class TrendIndex:
    """Keep first, minimum, maximum and last indices for complete blocks.

    Every pair of adjacent blocks completes one block at the next scale.
    Historical samples can therefore stay packed when a plot changes width.
    """

    block_size = 32

    def __init__(self):
        self._levels = []
        self._visible = {}
        # Bound annotation work even for recordings with frequent manual restarts.
        # At 50,000 samples per burst this covers over 100 million readings.
        self.breaks = deque(maxlen=2048)

    def append_block(self, readings):
        start = len(readings) - self.block_size
        first = lo = hi = last = -1
        low, high = float("inf"), -float("inf")
        for i, sample in enumerate(readings[start:], start):
            if sample.value is None or sample.overload:
                continue
            if first == -1:
                first = i
            if sample.value < low:
                low, lo = sample.value, i
            if sample.value > high:
                high, hi = sample.value, i
            last = i

        level = 0
        while True:
            if level == len(self._levels):
                self._levels.append(array("q"))
            indices = self._levels[level]
            indices.extend((first, lo, hi, last))
            if len(indices) % 8:
                return
            # Merge the preceding block into this one. Ties use the first
            # reading, just like min() and max() on the uncompressed series.
            a, b, c, d = indices[-8:-4]
            if first == -1:
                first, lo, hi, last = a, b, c, d
            elif a != -1:
                first = a
                if readings[b].value <= readings[lo].value:
                    lo = b
                if readings[c].value >= readings[hi].value:
                    hi = c
            level += 1

    def window(self, readings, start, samples_per_pixel):
        """Cover the window with aligned blocks, using smaller ones at both edges."""
        size = self.block_size
        level = (samples_per_pixel // size).bit_length() - 1
        pos = (start + size - 1) // size
        stop = len(readings) // size
        visible = readings[start : pos * size]
        indices = []
        while pos < stop:
            depth = min(level, (stop - pos).bit_length() - 1)
            if pos:
                # The low set bit gives the largest aligned block at this position.
                depth = min(depth, (pos & -pos).bit_length() - 1)
            offset = 4 * (pos >> depth)
            block = self._levels[depth][offset : offset + 4]
            if block[0] >= 0:
                indices.extend(sorted(set(block)))
            pos += 1 << depth
        if self.breaks:
            # Keep the actual readings on either side of a pause even if they
            # are not extrema. The partial blocks at both edges are already raw.
            left = start + len(visible)
            for index, _ in self.breaks:
                if left <= index - 1 < stop * size:
                    indices.append(index - 1)
                if left <= index < stop * size:
                    indices.append(index)
            indices.sort()
        # Reuse points across zoom levels, retaining only this frame's samples.
        current = dict.fromkeys(indices)
        for i in current:
            current[i] = self._visible.get(i) or readings[i]
        self._visible = current
        visible.extend(current.values())
        visible.extend(readings[stop * size :])
        return visible


def _same_field(a, b):
    if a is b:
        return True
    if type(a) is not type(b) or a != b:
        return False
    if isinstance(a, datetime):
        return a.fold == b.fold and a.tzinfo == b.tzinfo and a.tzname() == b.tzname()
    if isinstance(a, float) and a == 0:
        return copysign(1, a) == copysign(1, b)
    return True


class _PackedBlock:
    def __init__(self, rows):
        self.prototype = rows[0]
        self.values = array("d")
        self.times = array("d")
        self.flags = bytearray()
        self.exceptions = {}
        # All readings in one USB packet share the host time and acquisition epoch.
        self.starts = array("H")
        self.stamps = []
        self.elapsed = []
        self.epochs = []
        self.channels = []
        previous = None
        for i, row in enumerate(rows):
            if (
                previous is None
                or not _same_field(row.timestamp, previous.timestamp)
                or not _same_field(row.elapsed_s, previous.elapsed_s)
                or not _same_field(row.scan_epoch_s, previous.scan_epoch_s)
                or row.channel != previous.channel
            ):
                self.starts.append(i)
                self.stamps.append(row.timestamp)
                self.elapsed.append(row.elapsed_s)
                self.epochs.append(row.scan_epoch_s)
                self.channels.append(row.channel)
            if (
                (row.value is not None and type(row.value) is not float)
                or (row.instrument_time is not None and type(row.instrument_time) is not float)
                or not _same_field(row.nplc, self.prototype.nplc)
                or not _same_field(row.autozero, self.prototype.autozero)
            ):
                self.exceptions[i] = row
            self.values.append(row.value if type(row.value) is float else 0.0)
            self.times.append(row.instrument_time if type(row.instrument_time) is float else 0.0)
            flags = (
                (row.value is None)
                | ((row.instrument_time is None) << 1)
                | (row.overload << 2)
                | (row.overload_latched << 3)
            )
            if row.auto_rearm is not None:
                flags |= 32 if row.auto_rearm else 16
            self.flags.append(flags)
            previous = row

    def _sample(self, i, packet):
        if self.exceptions and i in self.exceptions:
            return self.exceptions[i]
        flags = self.flags[i]
        return replace(
            self.prototype,
            timestamp=self.stamps[packet],
            channel=self.channels[packet],
            elapsed_s=self.elapsed[packet],
            scan_epoch_s=self.epochs[packet],
            value=None if flags & 1 else self.values[i],
            overload=bool(flags & 4),
            instrument_time=None if flags & 2 else self.times[i],
            overload_latched=bool(flags & 8),
            auto_rearm=bool(flags & 32) if flags & 48 else None,
        )

    def __getitem__(self, i):
        return self._sample(i, bisect_right(self.starts, i) - 1)

    def iter_range(self, start, stop):
        packet = bisect_right(self.starts, start) - 1
        while start < stop:
            end = min(stop, self.starts[packet + 1]) if packet + 1 < len(self.starts) else stop
            for i in range(start, end):
                yield self._sample(i, packet)
            start = end
            packet += 1

    def valid_points(self, start, stop):
        """Read the two numeric columns directly, following Sample.time_seconds clock priority."""
        starts = self.starts
        packet = bisect_right(starts, start) - 1
        for i in range(start, stop):
            if packet + 1 < len(starts) and starts[packet + 1] == i:
                packet += 1
            flags = self.flags[i]
            if flags & (1 | 4):  # Missing or overloaded. A latched warning alone is valid.
                continue
            if self.exceptions and i in self.exceptions:
                row = self.exceptions[i]
                time, value = row.time_seconds, row.value
            else:
                value = self.values[i]
                if flags & 2:
                    time = self.elapsed[packet]
                    if time is None:
                        stamp = self.stamps[packet]
                        time = stamp.timestamp() if isinstance(stamp, datetime) else stamp
                else:
                    time = self.epochs[packet] + self.times[i]
            if time is not None and isfinite(time):
                yield time, value


class PackedSeries(Sequence):
    """Keep the live tail as samples and seal older blocks into binary64 columns."""

    def __init__(self):
        self.blocks = []
        self.count = 0

    def append(self, sample):
        if self.count % _BLOCK == 0:
            if len(self.blocks) >= _RECENT_BLOCKS:
                old = len(self.blocks) - _RECENT_BLOCKS
                self.blocks[old] = _PackedBlock(self.blocks[old])
            self.blocks.append([])
        self.blocks[-1].append(sample)
        self.count += 1

    def __len__(self):
        return self.count

    def __iter__(self):
        return self.iter_range(0, self.count)

    def __getitem__(self, item):
        if isinstance(item, slice):
            start, stop, step = item.indices(self.count)
            if step == 1:
                return list(self.iter_range(start, stop))
            return [self[i] for i in range(start, stop, step)]
        i = integer_index(item)
        if i < 0:
            i += self.count
        if not 0 <= i < self.count:
            raise IndexError("sample index out of range")
        block, offset = divmod(i, _BLOCK)
        return self.blocks[block][offset]

    def _block_ranges(self, start, stop):
        while start < stop:
            block_number, offset = divmod(start, _BLOCK)
            # Keep this block alive even if the writer seals it during iteration.
            block = self.blocks[block_number]
            take = min(stop - start, _BLOCK - offset)
            yield block, offset, offset + take
            start += take

    def iter_range(self, start, stop):
        for block, offset, end in self._block_ranges(start, stop):
            if isinstance(block, list):
                yield from block[offset:end]
            else:
                yield from block.iter_range(offset, end)


def valid_points(readings, start, stop):
    """Yield finite-time, valid (time_seconds, value) pairs in the fixed index range [start, stop)."""
    start, stop = max(start, 0), min(stop, len(readings))
    ranges = (
        readings._block_ranges(start, stop)
        if isinstance(readings, PackedSeries)
        else ((readings, start, stop),)
    )
    for block, offset, end in ranges:
        if isinstance(block, _PackedBlock):
            yield from block.valid_points(offset, end)
        else:
            for i in range(offset, end):
                row = block[i]
                if not row.overload and row.value is not None:
                    time = row.time_seconds
                    if time is not None and isfinite(time):
                        yield time, row.value


class SampleOrder(Sequence):
    """Preserve global acquisition order without duplicating one reference per reading."""

    def __init__(self, existing):
        self.count = len(existing)
        self.starts = [0] if existing else []
        self.sources = [(existing, 0)] if existing else []

    def appended_to(self, series):
        offset = len(series) - 1
        if not self.sources or self.sources[-1][0] is not series:
            self.starts.append(self.count)
            self.sources.append((series, offset))
        self.count += 1

    def __len__(self):
        return self.count

    def __getitem__(self, item):
        if isinstance(item, slice):
            return [self[i] for i in range(*item.indices(self.count))]
        i = integer_index(item)
        if i < 0:
            i += self.count
        if not 0 <= i < self.count:
            raise IndexError("sample index out of range")
        run = bisect_right(self.starts, i) - 1
        series, start = self.sources[run]
        return series[start + i - self.starts[run]]

    def __iter__(self):
        for run, (series, start) in enumerate(self.sources):
            next_start = self.starts[run + 1] if run + 1 < len(self.starts) else self.count
            stop = start + next_start - self.starts[run]
            if isinstance(series, PackedSeries):
                yield from series.iter_range(start, stop)
            else:
                for i in range(start, stop):
                    yield series[i]

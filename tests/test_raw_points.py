"""Regression input uses all valid readings, including those in sealed history."""

import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from threading import Event

import pytest

from dmm_monitor import sample_store
from dmm_monitor.sample_store import PackedSeries, valid_points
from dmm_monitor.session_data import Sample


def _no_unpack(*args):
    pytest.fail("Reading a pair must not reconstruct a Sample")


@pytest.mark.parametrize("packed", [False, True])
def test_clocks_flags_exceptions_and_partial_packets(monkeypatch, packed):
    stamp = datetime(2026, 12, 1, 13, 30, 12, tzinfo=timezone(timedelta(hours=2)))
    base = Sample(stamp, 1.0, "34410A", "VOLT:DC", "10 V", "V", elapsed_s=80.0, scan_epoch_s=10.0)
    rows = [
        replace(base, instrument_time=0.0),
        replace(base, instrument_time=0.25, overload_latched=True, auto_rearm=False),
        replace(base, instrument_time=1, value=2),  # Both fields live in the exceptions table.
        replace(base, instrument_time=2.0, value=None),
        replace(base, instrument_time=3.0, overload=True),
        replace(base, instrument_time=math.inf),
        replace(base, instrument_time=0.5, scan_epoch_s=50.0, auto_rearm=True),
        base,
        replace(base, elapsed_s=None),
        replace(base, elapsed_s=None, timestamp=97.5),
        replace(base, elapsed_s=None, timestamp=None),
        replace(base, elapsed_s=math.nan),
        replace(base, elapsed_s=98.0, value=math.inf),
        replace(base, elapsed_s=98.0, value=3),
        replace(base, elapsed_s=99.0, overload_latched=True),
        replace(base, elapsed_s=100.0, value=-0.0),
        replace(base, elapsed_s=101.0),
        replace(base, elapsed_s=102.0, overload=True),
    ]
    readings = rows
    if packed:
        monkeypatch.setattr(sample_store, "_BLOCK", 8)
        monkeypatch.setattr(sample_store, "_RECENT_BLOCKS", 1)
        readings = PackedSeries()
        for row in rows:
            readings.append(row)
        assert isinstance(readings.blocks[1], sample_store._PackedBlock)
        monkeypatch.setattr(sample_store._PackedBlock, "_sample", _no_unpack)

    for start, stop in [(0, 18), (1, 8), (2, 17), (8, 16), (11, 14), (16, 16), (17, 15)]:
        expected = [
            (row.time_seconds, row.value)
            for row in rows[start:stop]
            if not row.overload
            and row.value is not None
            and row.time_seconds is not None
            and math.isfinite(row.time_seconds)
        ]
        assert list(valid_points(readings, start, stop)) == expected


@pytest.mark.parametrize("packed", [False, True])
def test_fixed_range_survives_appends_and_block_replacement(monkeypatch, packed):
    monkeypatch.setattr(sample_store, "_RECENT_BLOCKS", 2)
    monkeypatch.setattr(sample_store._PackedBlock, "_sample", _no_unpack)
    readings = PackedSeries() if packed else []
    size = sample_store._BLOCK
    stop = size * 2
    start = size - 3

    def append(i):
        readings.append(Sample(None, float(i), "34401A", "VOLT:DC", "10 V", "V", elapsed_s=i / 410))

    for i in range(stop):
        append(i)
    started, resume = Event(), Event()

    def read():
        points = valid_points(readings, start, stop)
        first = next(points)
        started.set()
        assert resume.wait(5)
        return [first, *points]

    with ThreadPoolExecutor(max_workers=1) as worker:
        result = worker.submit(read)
        try:
            assert started.wait(5)
            # Seal both the block being read and the next one before resuming.
            for i in range(stop, stop + size + 1):
                append(i)
            if packed:
                assert all(isinstance(b, sample_store._PackedBlock) for b in readings.blocks[:2])
        finally:
            resume.set()
        assert result.result(timeout=5) == [(i / 410, float(i)) for i in range(start, stop)]

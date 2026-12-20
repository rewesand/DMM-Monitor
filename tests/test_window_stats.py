"""Exact chart-window statistics on raw and packed samples."""

import math
from dataclasses import replace

import pytest

from dmm_monitor import sample_store
from dmm_monitor.session_data import Sample, Session
from dmm_monitor.window_stats import WindowIndex


def reading(t, value, **options):
    return Sample(t, value, "34401A", "VOLT:DC", "10 V", "V", **options)


def check_stats(stats, points):
    """Compare the index with a single pass over all original points in the window."""
    times, values = zip(*points)
    assert stats.count == len(points)
    assert (stats.minimum, stats.maximum) == (min(values), max(values))
    assert stats.minimum_point == min(points, key=lambda point: point[1])
    assert stats.maximum_point == max(points, key=lambda point: point[1])
    assert stats.peak_to_peak == max(values) - min(values)
    assert (stats.first_time, stats.last_time) == (times[0], times[-1])
    assert stats.duration_s == pytest.approx(times[-1] - times[0])
    assert stats.average == pytest.approx(math.fsum(values) / len(points), rel=1e-15)


def test_irregular_time_window_leaves_session_statistics_intact():
    session = Session()
    assert session.window_stats().count == 0
    data = [(0.0, -2.0), (0.25, 2.0), (1.0, 5.0)]
    for t, value in data:
        session.append(reading(t, value))

    original = session.stats()
    stats = session.window_stats()
    check_stats(stats, data)
    assert stats.peak_to_peak == 7
    assert original.rms == pytest.approx(math.sqrt(74 / 9))
    assert original.sample_deviation == pytest.approx(math.sqrt(37 / 3))
    assert session.stats() == original


def test_constant_value_single_point_and_zero_time_spread():
    session = Session()
    session.append(reading(0, -4.0))
    single = session.window_stats()
    assert single.average == -4 and single.peak_to_peak == 0
    assert single.duration_s == 0
    assert single.minimum_point == single.maximum_point == (0, -4.0)
    for _ in range(2):
        session.append(reading(0, -4.0))
    same_time = session.window_stats()
    assert same_time.count == 3 and same_time.duration_s == 0
    session.append(reading(1, -4.0))
    assert session.window_stats().duration_s == 1
    two = session.window_stats(start_index=2)
    assert two.minimum_point == two.maximum_point == (0, -4.0)


def test_window_includes_both_bounds_and_excludes_the_plot_lookbehind_point():
    session = Session()
    for i, t in enumerate([0, 1, 1, 2, 4, 4, 5, 6]):
        session.append(reading(t, i))
    assert session.series_window(span=2)[0].time_seconds == 2
    latest = session.window_stats(span=2)
    assert (latest.start_index, latest.stop_index, latest.minimum, latest.maximum) == (4, 8, 4, 7)
    assert (latest.minimum_point, latest.maximum_point) == ((4, 4), (6, 7))
    assert session.window_stats(left_time=4) == latest
    middle = session.window_stats(span=3, end_time=4)
    assert (middle.start_index, middle.stop_index) == (1, 6)
    assert (middle.minimum_point, middle.maximum_point) == ((1, 1), (4, 5))
    assert session.window_stats(left_time=1, end_time=4) == middle
    assert session.window_stats(left_time=2, end_time=4, span=3).count == 3
    assert session.window_stats(start_index=5, left_time=2, end_time=4, span=3).count == 1
    assert session.window_stats(end_time=1).count == 3
    assert session.window_stats(span=1, end_time=9).count == 0
    assert session.window_stats(left_time=4, end_time=2).count == 0
    assert session.window_stats(end_time=-1).count == 0
    assert session.window_stats(start_index=99).count == 0


def test_per_channel_reset_discards_only_prior_statistics():
    session = Session()
    a = Sample(None, 0.0, "34970A", "TEMP", "AUTO", "°C", "101", instrument_time=0)
    b = replace(a, channel="102", value=20.0)
    for i in range(150):
        key = session.append(replace(a, instrument_time=i, value=i)).key
        second = session.append(replace(b, instrument_time=i)).key
    assert session.window_stats(key).count == 150
    session.reset_stats(key)
    assert session.window_stats(key).count == 0
    for i in range(150, 400):
        session.append(replace(a, instrument_time=i, value=i))
    assert session.series_len(key) == 400
    assert session.window_stats(second).count == 150
    stats = session.window_stats(key, start_index=1)
    assert (stats.start_index, stats.stop_index, stats.count) == (150, 400, 250)
    assert stats.minimum == 150 and stats.maximum == 399
    assert stats.minimum_point == (150, 150)
    assert stats.maximum_point == (399, 399)
    assert session.window_stats(key, start_index=200).count == 200
    assert session.window_stats(key, end_time=100).count == 0


def test_invalid_readings_do_not_change_duration_extrema_or_raw_indices():
    session = Session()
    for i, value in enumerate([None, 1, math.nan, 3, 5, 7, 9.9e37, 100]):
        key = session.append(reading(i, value, overload=i == 4)).key
    stats = session.window_stats(key, end_time=6)
    assert (stats.start_index, stats.stop_index) == (0, 7)
    points = list(session.window_points(key, stats.start_index, stats.stop_index))
    assert points == [(1, 1), (3, 3), (5, 7)]
    check_stats(stats, points)
    empty = session.window_stats(key, end_time=0)
    assert empty.average is empty.duration_s is None
    assert empty.first_time is empty.last_time is None
    assert empty.minimum_point is empty.maximum_point is None
    single = session.window_stats(key, span=1)
    assert single.count == 1
    assert single.first_time == single.last_time == 7


@pytest.mark.parametrize("bad_time", [None, -1.0, math.nan, math.inf, -math.inf])
def test_bad_timeline_still_allows_full_value_statistics(bad_time):
    session = Session()
    for t, value in [(0, -1), (bad_time, 4), (5, 1), (6, 2)]:
        session.append(reading(t, value))
    stats = session.window_stats()
    assert (stats.count, stats.minimum, stats.average, stats.maximum) == (4, -1, 1.5, 4)
    assert stats.peak_to_peak == 5
    assert stats.first_time is stats.last_time is None
    assert stats.duration_s is stats.minimum_point is stats.maximum_point is None
    assert session.window_stats(span=1).count == 0


def test_tiny_fluctuations_on_dc_and_large_epoch_keep_precision():
    session = Session()
    origin = 1_700_000_000.0
    dc = 10.0
    points = []
    for i in range(2011):
        t = origin + i / 1024
        value = dc + i * 2**-38 + (i % 7 - 3) * math.ulp(dc)
        session.append(reading(t, value))
        points.append((t, value))
    stats = session.window_stats(start_index=31, end_time=points[1980][0])
    data = points[31:1981]
    check_stats(stats, data)


def test_equal_extrema_choose_first_valid_occurrence_inside_each_window():
    size = WindowIndex.block_size
    session = Session()
    pattern = {0: -10, 1: 20, size - 1: -10}
    for i in range(4 * size + 8):
        session.append(reading(i / 2, pattern.get(i % size, 0), overload=i == 1))

    full = session.window_stats()
    assert full.minimum_point == (0, -10)
    assert full.maximum_point == ((size + 1) / 2, 20)
    partial = session.window_stats(start_index=2, end_time=2 * size)
    assert partial.minimum_point == ((size - 1) / 2, -10)
    assert partial.maximum_point == ((size + 1) / 2, 20)
    trimmed = session.window_stats(start_index=size + 2, end_time=size)
    assert trimmed.minimum_point == ((2 * size - 1) / 2, -10)
    assert trimmed.maximum_point == ((size + 2) / 2, 0)


def test_opposite_offsets_in_different_blocks_preserve_small_readings():
    session = Session()
    size = WindowIndex.block_size
    values = {0: 1e16, 1: 1, size: 2, 2 * size: -1e16}
    for i in range(4 * size):
        session.append(reading(i, values.get(i, 0)))
    assert session.window_stats().average == 3 / (4 * size)


@pytest.mark.parametrize("model", ["34410A", "34401A"])
def test_packed_history_and_clock_restart_match_raw_points_across_blocks(monkeypatch, model):
    monkeypatch.setattr(sample_store, "_RECENT_BLOCKS", 1)
    session = Session("run")
    points = []
    for i in range(2100):
        resumed = i >= 1024
        row = Sample(
            None,
            float(i % 7 + 100 * resumed),
            model,
            "VOLT:DC",
            "10 V",
            "V",
            nplc=0.02,
            elapsed_s=i / 1000 + 5 * resumed,
            instrument_time=(i - 1024 * resumed) / 1000 if model == "34410A" else None,
            scan_epoch_s=6.024 if resumed else 0.0,
            auto_rearm=True if model == "34410A" and i == 1024 else None,
        )
        key = session.append(row).key
        points.append((row.time_seconds, row.value))
    assert isinstance(session.samples, sample_store.SampleOrder)
    stats = session.window_stats(key, left_time=points[109][0], end_time=points[1950][0])
    check_stats(stats, points[109:1951])
    assert list(session.window_points(key, stats.start_index, stats.stop_index)) == points[109:1951]


def test_empty_blocks_do_not_contribute_to_duration_or_extrema():
    session = Session()
    for i in range(1024):
        value = None if 128 <= i < 512 or i >= 768 else 2 * i + 10
        session.append(reading(i / 2, value))
    stats = session.window_stats()
    assert stats.count == 384
    assert stats.duration_s == 767 / 2
    assert stats.minimum_point == (0, 10)
    assert stats.maximum_point == (767 / 2, 2 * 767 + 10)


def test_long_queries_reuse_complete_blocks_and_ignore_decimation(monkeypatch):
    monkeypatch.setattr(sample_store, "_RECENT_BLOCKS", 1)
    session = Session()
    n = 65_536
    for i in range(n):
        row = Sample(None, float(i % 11), "34410A", "VOLT:DC", "10 V", "V", instrument_time=i / 1000)
        session.append(row)
    assert len(session.series_window(plot_width=10)) < 100
    unpacked = 0
    original = sample_store._PackedBlock._sample

    def unpack(*args):
        nonlocal unpacked
        unpacked += 1
        return original(*args)

    monkeypatch.setattr(sample_store._PackedBlock, "_sample", unpack)
    full = session.window_stats()
    assert full.count == n
    assert full.minimum_point == (0, 0)
    assert full.maximum_point == (0.01, 10)
    assert unpacked == 0
    stats = session.window_stats(left_time=0.003, end_time=60.049)
    assert stats.count == 60047
    assert stats.minimum_point == (0.011, 0)
    assert stats.maximum_point == (0.01, 10)
    assert unpacked < 2 * WindowIndex.block_size + 2 * n.bit_length()
    assert session.window_stats(left_time=0.003, end_time=60.049) is stats
    session.append(replace(row, instrument_time=66, value=20))
    assert session.window_stats().maximum == 20
    assert session.window_stats().maximum_point == (66, 20)
    assert session.window_stats().count == n + 1

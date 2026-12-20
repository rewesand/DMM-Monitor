"""Moving medians on raw timestamps, independently of chart decimation."""

import math
from bisect import bisect_left, bisect_right
from random import Random
from statistics import median
from threading import Event

import pytest

from dmm_monitor import sample_store
from dmm_monitor.session_data import Sample, Session
from dmm_monitor.smoothed_trend import TrendResult, trend_statistics


def add(session, t, value, **kwargs):
    row = Sample(None, value, "34410A", "VOLT:DC", "10 V", "V", instrument_time=t, **kwargs)
    return session.append(row).key


def check_stats(result, raw, levels):
    assert result.span == pytest.approx(max(levels) - min(levels))
    assert result.delta == pytest.approx(levels[-1] - levels[0])
    errors = math.fsum((v - m) ** 2 for v, m in zip(raw, levels, strict=True))
    assert result.residual_rms == pytest.approx(math.sqrt(errors / len(raw)))


def test_daily_rise_and_fall_has_nonzero_span_despite_zero_net_change():
    session = Session()
    times = list(range(0, 86401, 60))
    values = [10.0 + min(t, 86400 - t) / 43200 for t in times]
    values[len(values) // 2] = 100.0  # Isolated spike, not the height of the drift.
    for t, value in zip(times, values):
        key = add(session, t, value)
    stats = session.window_stats(key)
    result = trend_statistics(session, key, stats, 3600)
    levels = [median(values[max(0, i - 30) : i + 31]) for i in range(len(values))]
    check_stats(result, values, levels)
    assert result.delta == 0 and result.span > 0.9
    (curve,) = result.segments
    assert 2 < len(curve) <= 512
    assert curve[0][0] == 0 and curve[-1][0] == 86400
    assert curve[0][1] == curve[-1][1] < 10.05
    assert 10.95 < max(v for _, v in curve) < 11
    for t, level in curve:
        assert t in times
        i = int(t / 60)
        assert level == median(values[max(0, i - 30) : i + 31])


def test_irregular_inclusive_time_bounds_use_actual_samples_only():
    session = Session()
    times = [500, 501, 501.5, 502, 504, 505, 507, 508]
    values = [999, 10, 4, 8, 20, 12, 14, 999]
    for t, value in zip(times, values):
        key = add(session, t, value)
    stats = session.window_stats(key, left_time=501, end_time=507)
    add(session, 509, -999)  # A newer live sample must not change this snapshot.
    result = trend_statistics(session, key, stats, 4)
    check_stats(result, values[1:-1], [8, 8, 9, 12, 14, 13])
    (curve,) = result.segments
    assert curve == ((501, 8), (501.5, 8), (502, 9), (504, 12), (505, 14), (507, 13))


def test_no_median_or_line_crosses_automatic_manual_or_unmarked_pauses():
    session = Session()
    for t, value, epoch, marker in [
        (0.0, 1, 0.0, False),
        (0.02, 3, 0.0, None),
        (0.12, 9, 0.0, True),  # Explicit five-period gap, below the heuristic limit.
        (0.14, 11, 0.0, None),
        (0.0, 20, 0.16, None),  # New acquisition epoch after a manual pause.
        (0.02, 22, 0.16, None),
        (200, 30, 0.16, None),
        (200.02, 32, 0.16, None),
    ]:
        key = add(session, t, value, scan_epoch_s=epoch, auto_rearm=marker)
    result = trend_statistics(session, key, session.window_stats(key), 600)
    segments = result.segments
    assert (result.span, result.delta, result.residual_rms) == (29, 29, 1)
    assert [[v for _, v in segment] for segment in segments] == [[2, 2], [10, 10], [21, 21], [31, 31]]
    assert segments[2][0][0] == 0.16
    assert segments[3][0][0] == 200.16


def test_duplicate_times_retain_all_values_and_overload_separates_runs():
    session = Session()
    for t, value in [(0, 2), (0, 3), (0, 10), (1, 11), (2, 9.9e37), (3, 5), (4, None), (5, 8)]:
        key = add(session, t, value)
    result = trend_statistics(session, key, session.window_stats(), 10)
    check_stats(result, [2, 3, 10, 11, 5, 8], [6.5, 6.5, 6.5, 6.5, 5, 8])
    assert result.segments == (
        ((0, 6.5), (1, 6.5)),
        ((3, 5),),
        ((5, 8),),
    )


def test_packed_history_includes_non_displayed_samples_and_detects_a_gap_in_the_final_chunk(monkeypatch):
    monkeypatch.setattr(sample_store, "_RECENT_BLOCKS", 1)
    session = Session()
    values = [float((i * 7) % 29) for i in range(65_536)]
    for i, value in enumerate(values):
        key = add(session, i / 1024, value)
    add(session, 200, -2.0)
    stats = session.window_stats()
    assert len(session.series_window(key, plot_width=10)) < 100
    raw_reads = 0
    original = sample_store._PackedBlock._sample

    def unpack(*args):
        nonlocal raw_reads
        raw_reads += 1
        return original(*args)

    monkeypatch.setattr(sample_store._PackedBlock, "_sample", unpack)
    result = trend_statistics(session, key, stats, 8)
    curve, tail = result.segments
    assert result.span == 16 and result.delta == -16
    assert raw_reads < 256
    assert len(curve) + len(tail) <= 512
    assert tail == ((200, -2),)
    assert curve[0][0] == 0 and curve[-1][0] == (len(values) - 1) / 1024
    for t, level in curve[::17]:
        i = int(t * 1024)
        assert level == median(values[max(0, i - 4096) : i + 4097])


def test_absent_or_unusable_clock_and_invalid_interval_give_no_curve():
    session = Session()
    assert trend_statistics(session, None, session.window_stats(), 5) == TrendResult()
    key = add(session, 0, 7)
    for window in (0, -1, math.inf, math.nan):
        assert trend_statistics(session, key, session.window_stats(), window) == TrendResult()
    add(session, None, 2)
    assert trend_statistics(session, key, session.window_stats(), 5) == TrendResult()


def test_cancellation_before_and_during_reading_discards_partial_results(monkeypatch):
    session = Session()
    for i in range(8192):
        key = add(session, i, i)
    stats = session.window_stats()
    cancelled = Event()
    requests = []
    original = session.window_points

    def interrupt(series, start, stop):
        requests.append((start, stop))
        yield from original(series, start, stop)
        cancelled.set()

    monkeypatch.setattr(session, "window_points", interrupt)
    cancelled.set()
    assert trend_statistics(session, key, stats, 60, cancelled) == TrendResult()
    assert not requests
    cancelled.clear()
    assert trend_statistics(session, key, stats, 60, cancelled) == TrendResult()
    assert len(requests) == 1 and requests[0][1] < stats.stop_index


def test_single_time_has_no_comparison_and_individual_readings_are_preserved():
    session = Session()
    key = add(session, 100, 4)
    assert trend_statistics(session, key, session.window_stats(), 2) == TrendResult((((100.0, 4.0),),))
    add(session, 101, 2)
    result = trend_statistics(session, key, session.window_stats(), 0.1)
    assert result.segments == (((100, 4), (101, 2)),)
    assert (result.span, result.delta, result.residual_rms) == (2, -2, 0)
    together = trend_statistics(session, key, session.window_stats(), 2)
    assert (together.span, together.delta, together.residual_rms) == (0, 0, 1)


def test_irregular_large_moving_window_matches_reference_at_every_measurement():
    session = Session()
    rng = Random(501)
    times, values = [], []
    t = 0.0
    for i in range(5000):
        t += rng.choice((0.5, 0.75, 1.0, 1.25, 2.0))
        v = float((i if i < 2500 else 5000 - i) + rng.randrange(-500, 500))
        times.append(t)
        values.append(v)
        key = add(session, t, v)
    width = 1620
    levels = [
        median(values[bisect_left(times, t - width / 2) : bisect_right(times, t + width / 2)]) for t in times
    ]
    result = trend_statistics(session, key, session.window_stats(), width)
    check_stats(result, values, levels)
    (curve,) = result.segments
    assert len(curve) <= 512
    assert all(v == levels[bisect_left(times, t)] for t, v in curve)
    assert (min(v for _, v in curve), max(v for _, v in curve)) == (min(levels), max(levels))


def test_display_decimation_keeps_local_extrema_and_both_endpoints():
    session = Session()
    spikes = {53: 8.0, 58: -7.0, 2073: 2.0, 2074: -3.0}
    for i in range(4096):
        key = add(session, i, spikes.get(i, 0.0))
    result = trend_statistics(session, key, session.window_stats(), 0.5)
    assert (result.span, result.delta, result.residual_rms) == (15, 0, 0)
    (curve,) = result.segments
    assert {**spikes, 0: 0.0, 4095: 0.0}.items() <= dict(curve).items()
    assert len(curve) <= 512

"""Overview statistics and guides share raw time windows, independent of plot decimation."""

import math
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from dmm_monitor.residuals import OverviewAnalysis, apply_guide
from dmm_monitor.session_data import Sample, Session
from dmm_monitor.smoothed_trend import trend_statistics


def test_extrema_and_all_three_trend_guides_use_the_same_raw_levels_and_reference():
    data = Session()
    trace = SimpleNamespace(time_zero=4, reference=7)
    for i, v in enumerate([8.0, 9.0, 20.0, 10.0, 7.5]):
        key = data.append(Sample(10 + i, v, "34401A", "VOLT:DC", "100 V", "V")).key
    stats = data.window_stats(key)
    trend = trend_statistics(data, key, stats, 2)
    assert trend.span == 1.5
    assert trend.delta == 0.25
    assert trend.residual_rms == pytest.approx(math.sqrt((0.25 + 100 + 1.25**2) / 5))
    for mode, level, point in (("minimum", 7.5, (10, 0.5)), ("maximum", 20, (8, 13))):
        apply_guide(trace, mode, stats, trend, "")
        assert trace.guide == (6, 10) + (level - 7,) * 4
        assert trace.marker_points == (point,)
    apply_guide(trace, "peak_to_peak", stats, trend, "")
    assert trace.guide == (6, 10, 0.5, 0.5, 13, 13)
    for mode in ("drift_span", "trend_delta", "residual_rms"):
        trace = SimpleNamespace(time_zero=4, reference=7, marker_points=(), band_radius=None)
        apply_guide(trace, mode, stats, trend, "")
        assert trace.smoothed == (((6, 1.5), (7, 2), (8, 3), (9, 3), (10, 1.75)),)
        assert trace.marker_points == (((6, 1.5), (10, 1.75)) if mode == "trend_delta" else ())
        assert trace.band_radius == (trend.residual_rms if mode == "residual_rms" else None)


def test_packed_history_and_refresh_after_the_last_sample():
    session = Session()
    for i in range(40011):
        value = (i % 41) * 0.1 if i % 32 else 44.0
        key = session.append(Sample(0, value, "34410A", "VOLT:DC", "100 V", "V", instrument_time=i)).key
    trace = SimpleNamespace(session=session, series=key, start=0, time_zero=10, points=())
    analysis = OverviewAnalysis()
    with ThreadPoolExecutor(max_workers=1) as pool, patch("dmm_monitor.residuals.monotonic") as clock:

        def update(left):
            return analysis.update(
                trace, session.window_stats(key, left_time=left + trace.time_zero), 50000, 20, pool
            )

        clock.return_value = 1
        update(100)
        pool.submit(lambda: None).result()
        assert analysis.needs_refresh
        stats, trend = update(100)
        assert stats.count == 40011 - 110
        assert trend == trend_statistics(session, key, stats, 20)
        assert len(trend.segments[0]) < stats.count
        update(200)
        clock.return_value = 2
        assert analysis.needs_refresh
        update(200)
        pool.submit(lambda: None).result()
        stats, trend = update(200)
        assert stats.count == 40011 - 210
        assert trend == trend_statistics(session, key, stats, 20)
        assert not analysis.needs_refresh
        stats, trend = update(40001)
        assert not stats.count and not trend.segments
        analysis.clear()

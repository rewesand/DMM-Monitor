"""Overview NS guide uses the streaming voltage estimator in raw units."""

import math
from types import SimpleNamespace

import pytest

from dmm_monitor.noise_band import BandNoise
from dmm_monitor.residuals import apply_guide
from dmm_monitor.session_data import Sample, Session
from dmm_monitor.smoothed_trend import TrendResult, trend_statistics


def trace():
    return SimpleNamespace(time_zero=4, reference=7, smoothed=(), band_radius=None, annotation="")


def measurements():
    session = Session()
    for i, value in enumerate((8.0, 9.0, 20.0, None, 7.0, 7.5)):
        key = session.append(Sample(10 + i, value, "34401A", "VOLT:DC", "100 V", "V")).key
    stats = session.window_stats(key)
    return stats, trend_statistics(session, key, stats, 2)


def test_noise_band_matches_residual_centerline_and_preserves_raw_width_through_rel():
    stats, trend = measurements()
    ns, residual = trace(), trace()
    estimator = BandNoise(nplc=1)
    for i in range(401):
        estimator.add(7 + math.sin(i / 5) * 1.234567e-6, i / 10)
    radius = estimator.value
    assert 0 < radius < 2e-6
    note = f"NS {estimator.band_label}\nBand-limited RMS   {radius * 1e6:.2f} µV"
    apply_guide(ns, "ns", stats, trend, note, radius)
    apply_guide(residual, "residual_rms", stats, trend, "", radius)
    assert ns.annotation == note
    assert ns.smoothed == residual.smoothed == (((6, 1.5), (7, 2), (8, 7.5)), ((10, 0.25), (11, 0.25)))
    assert ns.band_radius == radius
    assert residual.band_radius == trend.residual_rms
    assert trend.segments[0][0] == (10, 8.5)


def test_zero_noise_is_ready_and_reset_clears_the_band_during_warmup():
    stats, trend = measurements()
    ns = trace()
    estimator = BandNoise()
    for i in range(401):
        estimator.add(7.0, i / 10)
    assert estimator.value == 0
    apply_guide(ns, "ns", stats, trend, "Zero noise", estimator.value)
    assert ns.smoothed and ns.band_radius == 0
    estimator.reset()
    assert estimator.value is None
    apply_guide(ns, "ns", stats, trend, "Waiting", estimator.value)
    assert ns.annotation == "Waiting"
    assert not ns.smoothed and ns.band_radius is None


@pytest.mark.parametrize("invalid", [None, -1.0, math.nan, math.inf, -math.inf])
def test_unavailable_noise_keeps_only_the_annotation(invalid):
    stats, trend = measurements()
    ns = trace()
    apply_guide(ns, "ns", stats, trend, "Unavailable", invalid)
    assert ns.annotation == "Unavailable"
    assert not ns.smoothed and ns.band_radius is None


def test_missing_estimator_or_pending_trend_keeps_the_annotation():
    stats, trend = measurements()
    ns = trace()
    apply_guide(ns, "ns", stats, TrendResult(), "Calculating", 1e-6)
    assert ns.annotation == "Calculating"
    assert not ns.smoothed and ns.band_radius is None
    apply_guide(ns, "ns", stats, trend, "No estimator")
    assert ns.annotation == "No estimator"
    assert not ns.smoothed and ns.band_radius is None


@pytest.mark.parametrize("count", [0, 1])
def test_empty_or_single_reading_cannot_show_a_stale_noise_band(count):
    _, trend = measurements()
    session = Session()
    for i in range(count):
        session.append(Sample(i, 7, "34401A", "VOLT:DC", "10 V", "V"))
    ns = trace()
    apply_guide(ns, "ns", session.window_stats(), trend, "Not enough data", 1e-6)
    assert ns.annotation == "Not enough data"
    assert not ns.smoothed and ns.band_radius is None

"""Time-series decimation must keep exact extrema and avoid unpacking full runs."""

import math

import pytest

from dmm_monitor import sample_store
from dmm_monitor.session_data import Sample, Session


def reading(t, value, *, epoch=0.0, marker=None, overload=False):
    return Sample(
        None,
        value,
        "34410A",
        "VOLT:DC",
        "10 V",
        "V",
        session_id="run",
        instrument_time=t,
        scan_epoch_s=epoch,
        auto_rearm=marker,
        overload=overload,
    )


def test_extrema_keep_first_ties_order_and_skip_empty_blocks():
    history = Session("run")
    rows = []
    for i in range(256):
        value = None if 32 <= i < 128 or i % 32 == 0 else float((i + 2) % 7)
        rows.append(history.append(reading(i / 1000, value, overload=i % 32 == 31)))
    rows_before = history.stats()
    for width in (8, 4, 2, 1):
        expected = []
        size = len(rows) // width
        for start in range(0, len(rows), size):
            valid = [s for s in rows[start : start + size] if s.value is not None and not s.overload]
            if valid:
                first = min(valid, key=lambda s: s.value)
                last = max(valid, key=lambda s: s.value)
                expected.extend(sorted({valid[0], first, last, valid[-1]}, key=lambda s: s.time_seconds))
        assert history.series_window(plot_width=width) == expected
    assert history.series_window() == rows
    assert history.stats() == rows_before


def test_sliding_and_reset_windows_keep_edges_and_spikes_while_growing():
    history = Session("run")
    for i in range(4100):
        value = {503: 75.0, 504: -26.0, 4045: 83.0}.get(i, 0.0)
        history.append(reading(i / 1000, value))
        if i not in (2047, 2048, 2081, 3964, 4099):
            continue
        for start, span in ((0, 0), (504, 0), (35, 1.314)):
            raw = history.series_window(start_index=start, span=span)
            visible = history.series_window(start_index=start, span=span, plot_width=17)
            assert visible[0] == raw[0] and visible[-1] == raw[-1]
            assert [s for s in visible if s.value] == [s for s in raw if s.value]
            assert all(a.time_seconds < b.time_seconds for a, b in zip(visible, visible[1:]))
    assert history.series_window(start_index=4100, plot_width=17) == []


def test_resizing_and_zooming_only_unpacks_points_needed_for_the_frame(monkeypatch):
    monkeypatch.setattr(sample_store, "_RECENT_BLOCKS", 1)
    history = Session("run")
    for i in range(65_536):
        history.append(reading(i / 10_000, math.sin(i)))
    unpacked = 0
    original = sample_store._PackedBlock._sample

    def unpack(*args):
        nonlocal unpacked
        unpacked += 1
        return original(*args)

    monkeypatch.setattr(sample_store._PackedBlock, "_sample", unpack)
    first = history.series_window(plot_width=65)
    assert 0 < unpacked <= len(first) <= 8 * 65
    unpacked = 0
    # Coarsening retains a subset of the previous extrema.
    coarse = history.series_window(plot_width=31)
    assert len(coarse) < len(first)
    assert unpacked == 0
    cropped = history.series_window(span=3.2571, plot_width=1)
    assert len(cropped) < 128
    # The binary search also reads a logarithmic number of timestamp probes.
    assert unpacked <= len(cropped) + 18


def test_only_significant_marked_restarts_break_a_trace():
    history = Session("run")
    for stamp, marker in [
        (0.0, False),
        (0.02, None),
        (0.12, True),  # Exactly five periods and 100 ms.
        (0.13, None),
        (0.22, True),  # Below the 100 ms floor.
        (1.22, None),  # Long but no restart marker.
        (1.27, None),
        (1.47, True),  # Four periods.
        (1.52, None),
        (1.77, False),  # Manual resume after five periods.
    ]:
        history.append(reading(0.0, 1.0, epoch=stamp, marker=marker))
    assert history.series_breaks() == (0.12, 1.77)
    assert history.series_breaks(start_index=2) == (1.77,)
    assert history.series_breaks(span=1.0) == (1.77,)
    assert history.series_breaks(start_index=9) == ()


def test_breaks_retain_both_endpoints_inside_and_between_blocks():
    history = Session("run")
    origin = 0
    epoch = 0.0
    pauses = (719, 1024, 2019)
    for i in range(2048):
        if i in pauses:
            origin = i
            epoch = i / 1000 + pauses.index(i) + 1
        history.append(
            reading((i - origin) / 1000, float(i), epoch=epoch, marker=True if i in pauses else None)
        )
    assert history.series_breaks() == pytest.approx((1.719, 3.024, 5.019))
    assert [s.value for s in history.series_window(plot_width=1)] == [
        0,
        718,
        719,
        1023,
        1024,
        2018,
        2019,
        2047,
    ]
    assert history.series_window(start_index=2019, plot_width=1)[0].value == 2019


def test_backward_time_still_returns_full_history():
    history = Session("run")
    for i in range(100):
        history.append(reading(i / 1000, 1.0))
    history.append(reading(0.0, 2.0))
    assert history.series_window(span=0.001, plot_width=1) == list(history.samples)
    assert not history.series_breaks()

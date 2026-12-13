import csv
import os
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QHelpEvent, QWheelEvent
from PySide6.QtWidgets import QApplication

from dmm_monitor.device_view import DeviceView
from dmm_monitor.session_data import CsvRecorder, Sample, Session, load_session
from dmm_monitor.xy import MAX_SAMPLES, pair_series, pair_sources
from dmm_monitor.xy_plot import XYPlot


def source(times, values=None, unit="V", mode="VOLT:DC", model="34401A", **kwargs):
    view = DeviceView(model=model, **kwargs)
    if values is None:
        values = range(len(times))
    for stamp, value in zip(times, values, strict=True):
        row = view.session.append(Sample(stamp, value, model, mode, "10 V", unit))
        view.series = row.key
    return view


def test_different_rates_and_start_times_match_once_in_both_directions():
    x = source([10, 11, 12, 13, 14, 15, 16])
    y = source([11.1, 13.2, 15.1])
    xy = pair_sources(x, y)
    yx = pair_sources(y, x)
    assert xy.tolerance_s == 0.25
    assert [(p.x, p.y) for p in xy.pairs] == [(1, 0), (3, 1), (5, 2)]
    assert [(p.y, p.x) for p in yx.pairs] == [(1, 0), (3, 1), (5, 2)]
    assert [p.delta_s for p in xy.pairs] == pytest.approx([0.1, 0.2, 0.1])
    assert len(pair_sources(x, y, tolerance_s=0.15).pairs) == 2
    assert not pair_sources(x, y, tolerance_s=0).pairs
    assert pair_sources(source([0, 0.01, 0.02]), y).tolerance_s == pytest.approx(0.005)


def test_timed_packet_and_restart_survive_csv_round_trip(tmp_path):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    path = tmp_path / "packet.csv"
    with CsvRecorder(path) as output:
        for epoch in (0, 7):
            for i in range(3):
                output.append(
                    Sample(
                        start + timedelta(seconds=epoch + 0.6),
                        i,
                        "34410A",
                        "VOLT:DC",
                        "10 V",
                        "V",
                        elapsed_s=epoch + 0.6,
                        instrument_time=i * 0.1,
                        scan_epoch_s=epoch,
                    )
                )
    session = load_session(path)
    x = DeviceView(session=session, series=session.latest_key)
    y = source([start + timedelta(seconds=t) for t in (0.01, 0.11, 0.2, 4, 7, 7.1, 7.2)])
    result = pair_sources(x, y)
    assert result.clock == "unix"
    assert [p.x for p in result.pairs] == [0, 1, 2, 0, 1, 2]
    assert [p.y for p in result.pairs] == [0, 1, 2, 4, 5, 6]
    assert [p.delta_s for p in result.pairs] == pytest.approx([0.01, 0.01, 0, 0, 0, 0], abs=1e-6)


def test_no_alignment_by_relative_time_across_unrelated_sessions():
    views = []
    for channel in ("101", "102"):
        view = DeviceView()
        for i in range(3):
            row = view.session.append(
                Sample(None, i, "34970A", "RES", "100", "Ω", channel, instrument_time=i)
            )
            view.series = row.key
        views.append(view)
    result = pair_sources(*views)
    assert "timestamps" in result.message and not result.pairs
    shared = Session()
    for view in views:
        for row in view.session.samples:
            merged = shared.append(
                Sample(
                    None,
                    row.value,
                    row.model,
                    row.mode,
                    row.range_label,
                    row.unit,
                    row.channel,
                    instrument_time=row.instrument_time,
                )
            )
            view.series = merged.key
        view.session = shared
    result = pair_sources(*views)
    assert result.clock == "session"
    assert len(result.pairs) == 3


def test_shared_window_reset_relative_values_and_independent_units():
    x = source([1, 2, 3, 4, 5], [0.001, 0.002, 0.003, 0.004, 0.005], rel=0.001, divisor=0.001)
    y = source([2, 3, 4, 5, 6], [21, 22, 23, 24, 25], unit="°C", rel=20)
    x.resets[x.series] = 2
    result = pair_sources(x, y, span=2)
    assert (result.x_axis.unit, result.y_axis.unit) == ("mV", "°C")
    assert [(p.x, p.y) for p in result.pairs] == [(3, 3), (4, 4)]
    y.resets[y.series] = 3
    assert [p.x_raw for p in pair_sources(x, y).pairs] == [0.005]
    assert not pair_sources(x, y, span=0.25).pairs
    x.resets[x.series] = 5
    assert not pair_sources(x, y).pairs


def test_channels_of_one_clockless_recording_opened_in_two_views(tmp_path):
    path = tmp_path / "scan.csv"
    with CsvRecorder(path) as output:
        for i in range(3):
            for channel, lag in (("101", 0), ("102", 0.02)):
                output.append(Sample(None, i, "34970A", "RES", "100", "Ω", channel, instrument_time=i + lag))
    x = DeviceView(source=path, session=load_session(path))
    y = DeviceView(source=path, session=load_session(path))
    x.series, y.series = x.session.keys[0], y.session.keys[1]
    assert len(pair_sources(x, y).pairs) == 3
    y.series = y.session.keys[0]
    assert "different sources" in pair_sources(x, y).message
    y.series = y.session.keys[1]
    y.source = tmp_path / "other.csv"
    assert not pair_sources(x, y).pairs


def test_never_join_across_overload_missing_samples_or_pauses():
    x = source([0, 1, 2, 3, 4, 5], [1, float("nan"), 3, None, 1e38, 6])
    y = source([0, 1, 2, 3, 4, 5])
    assert [p.x for p in pair_sources(x, y, tolerance_s=10).pairs] == [1, 3, 6]
    paused = source([0, 1, 50, 51])
    assert not pair_sources(paused, source([2, 49]), tolerance_s=5).pairs
    timed = DeviceView()
    for epoch in (0, 1):
        timed.series = timed.session.append(
            Sample(
                epoch,
                1,
                "34410A",
                "VOLT:DC",
                "10 V",
                "V",
                elapsed_s=epoch,
                instrument_time=0,
                scan_epoch_s=epoch,
            )
        ).key
    assert not pair_sources(timed, source([0.02, 0.98]), tolerance_s=0.1).pairs
    assert "overlap" in pair_sources(x, source([50, 51]), tolerance_s=100).message


def test_repeated_timestamps_and_backwards_clocks_cannot_fabricate_pairs():
    y = source([0, 1, 2])
    ambiguous = source([0, 1, 1, 2])
    assert [p.y for p in pair_sources(ambiguous, y).pairs] == [0, 2]
    assert "backwards" in pair_sources(source([0, 2, 1]), y).message
    assert not pair_sources(None, y).pairs
    assert not pair_sources(y, y).pairs
    assert not pair_sources(source([0, 1], phase="starting"), y).pairs
    with pytest.raises(ValueError):
        pair_sources(source([1]), y, tolerance_s=float("nan"))


def test_long_runs_request_only_a_bounded_tail():
    x = source(range(MAX_SAMPLES + 15))
    y = source(range(MAX_SAMPLES + 15))
    with patch.object(x.session, "series", wraps=x.session.series) as read:
        result = pair_sources(x, y)
        read.assert_called_once_with(x.series, limit=MAX_SAMPLES)
    assert result.truncated and len(result.pairs) == MAX_SAMPLES
    assert result.pairs[0].x == 15
    assert not pair_sources(x, y, span=10).truncated


@pytest.fixture
def plot():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    widget = XYPlot()
    yield widget
    widget.close()
    app.processEvents()


def test_xy_plot_export_cache_and_settings(plot, tmp_path):
    output = tmp_path / "pairs.csv"
    with pytest.raises(ValueError):
        plot.save_csv(output)
    x = source([1, 2, 3], [0.001, 0.002, 0.003], rel=0.001, divisor=0.001)
    y = source([1.01, 2.01, 3.01], [0.002, 0.005, 0.008], unit="A", divisor=0.001)
    plot.set_sources(x, y, "=label", "Bias", 0)
    assert plot.has_measurements and "3 pairs" in plot.status_text
    snapshot = plot.result
    plot.set_sources(x, y, "=label", "Bias", 0)
    assert plot.result is snapshot
    assert plot.save_csv(output) == 3
    with pytest.raises(FileExistsError):
        plot.save_csv(output)
    with output.open(encoding="utf-8-sig", newline="") as stream:
        row = next(csv.DictReader(stream))
    assert (row["x_unit"], row["y_unit"], row["x_label"]) == ("mV", "mA", "'=label")
    assert (row["x_base_unit"], row["y_base_unit"]) == ("V", "A")
    assert float(row["x"]) == 0 and float(row["x_raw"]) == 0.001
    assert float(row["y_minus_x_s"]) == pytest.approx(0.01)
    plot.set_tolerance(0.001)
    assert not plot.has_measurements
    plot.set_tolerance()
    x.divisor = 1
    x.rel = None
    plot.set_sources(x, y, "Voltage", "Bias", 0)
    assert plot.result.x_axis.unit == "V" and plot.pairs[0].x == 0.001
    x.awaiting_new_series = True
    plot.set_sources(x, y, "Voltage", "Bias", 0)
    assert not plot.pairs


def test_xy_plot_draws_points_in_y_color_and_shows_values(plot):
    x = source([1, 2, 3], [0, 1, 2])
    y = source([1, 2, 3], [3, 3, 3], color="#ff76ae")
    plot.resize(720, 340)
    plot.set_sources(x, y, "Reference", "Bench", 0)
    image = plot.grab().toImage()
    assert image.pixelColor(0, 0) == Qt.GlobalColor.black
    assert len(plot._pixels) == 3
    position = plot._pixels[1].toPoint()
    pixel = (plot._pixels[1] * image.devicePixelRatio()).toPoint()
    assert image.pixelColor(pixel).name() == y.color
    with patch("dmm_monitor.xy_plot.QToolTip.showText") as show:
        event = QHelpEvent(QEvent.Type.ToolTip, position, QPoint(10, 10))
        QApplication.sendEvent(plot, event)
        assert "X   1 V" in show.call_args.args[1] and "Y   3 V" in show.call_args.args[1]


@pytest.mark.parametrize("width", [470, 1100])
def test_34970a_temperature_ticks_tooltips_and_raw_export(plot, tmp_path, width):
    x = source(range(3), [23.0] * 3, "°C", "TEMP", "34970A")
    y = source(range(3), [20.1197, 20.1201, 20.1204], "°C", "TEMP", "34970A")
    x.model = "34410A"  # A recording from a scanner on a different instrument's card.
    plot.resize(width, 350)
    plot.set_sources(x, y, "Probe A", "Probe B", 0)
    plot.grab()
    for origin, span, labels in (plot._x_ticks, plot._y_ticks[(0,)]):
        assert 0 < span < 0.01
        assert len(labels) == len(set(labels))
        for i, label in enumerate(labels):
            assert label == f"{origin + span * i / (len(labels) - 1):.3f}"
    tip = plot._tooltip(plot._pixels[1].toPoint())
    assert "X   23.000 °C" in tip and "Y   20.120 °C" in tip
    path = tmp_path / "temperature.csv"
    plot.save_csv(path)
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    for field in ("y", "y_raw"):
        assert [float(row[field]) for row in rows] == [20.1197, 20.1201, 20.1204]


def test_shared_temperature_scale_preserves_each_meters_tooltip_precision(plot):
    x = source(range(3), [1, 2, 3], model="34970A")
    bench = source(range(3), [20.12345] * 3, "°C", "TEMP", "34410A")
    scanner = source(range(3), [21.0] * 3, "°C", "TEMP", "34970A", rel=21.0)
    plot.resize(770, 360)
    plot.set_series(x, [(bench, "Bench"), (scanner, "Scanner")], "Input", 0)
    plot.grab()
    assert all(len(label.split(".")[1]) == 3 for label in plot._y_ticks[(0, 1)][2])
    assert "Y   20.123 45 °C" in plot._tooltip(plot._series_pixels[0][1].toPoint())
    tip = plot._tooltip(plot._series_pixels[1][1].toPoint())
    assert "X   2 V" in tip and "Y   0.000 °C" in tip
    plot.set_sources(x, bench, "Input", "Bench", 0)
    assert plot._y_ticks[(0,)][1] < 0.001


def test_fit_uses_only_visible_pairs_after_relative_and_unit_conversion(plot):
    x = source(range(4), [0.001, 0.002, 0.003, 0.004], rel=0.001, divisor=0.001)
    y = source(range(4), [0, 10, 13, 16], unit="Ω", rel=4)
    plot.set_sources(x, y, "Input", "Sensor", 2)
    assert plot.fit is None and not plot.fit_enabled
    plot.set_fit(True)
    assert plot.fit.slope == pytest.approx(3)
    assert plot.fit.intercept == pytest.approx(3)
    assert plot.fit.r_squared == pytest.approx(1)
    assert "Ω/mV" in plot.accessibleDescription()
    assert [point[0] for point in plot.fit.endpoints] == [1, 3]
    plot.resize(270, 165)
    assert not plot.grab().isNull()
    plot.set_sources(x, y, "Input", "Sensor", 0)
    assert 0 < plot.fit.r_squared < 1
    plot.set_fit(False)
    assert plot.fit is None and "R²" not in plot.accessibleDescription()


def test_fit_handles_constant_axes_and_large_dc_offset(plot):
    plot.set_fit(True)
    x = source(range(3), [1e9 + i * 0.125 for i in range(3)])
    y = source(range(3), [1, 0.75, 0.5])
    plot.set_sources(x, y, "X", "Y", 0)
    assert plot.fit.slope == -2
    assert plot.fit.intercept == 2e9 + 1
    constant = source(range(3), [5, 5, 5])
    plot.set_sources(x, constant, "X", "Y", 0)
    assert plot.fit.slope == 0 and plot.fit.intercept == 5 and plot.fit.r_squared is None
    plot.set_sources(constant, y, "X", "Y", 0)
    assert plot.fit is None and "distinct" in plot.accessibleDescription()
    plot.set_sources(x, y, "X", "Y", 0.5)
    assert len(plot.pairs) == 1 and plot.fit is None


def test_multi_y_reads_x_once_and_matches_at_independent_rates():
    x = source([0, 0.4, 0.8, 1.2])
    fine = source([0.01 * i for i in range(121)])
    coarse = source([0.025, 0.425, 0.825])
    with patch.object(x.session, "series", wraps=x.session.series) as read:
        results = pair_series(x, [fine, coarse, x, None])
        read.assert_called_once_with(x.series, limit=4)
    assert results[0].tolerance_s == pytest.approx(0.005)
    assert results[1].tolerance_s == pytest.approx(0.2)
    assert [len(r.pairs) for r in results] == [4, 3, 0, 0]
    assert results[0] == pair_sources(x, fine)
    assert results[1] == pair_sources(x, coarse)
    assert "different sources" in results[2].message
    assert "Select" in results[3].message


def test_multi_y_grouping_normalizes_units_fit_and_export_in_selection_order(plot, tmp_path):
    x = source(range(4), [21, 22, 23, 24], unit="°C", mode="TEMP", rel=20)
    small = source(range(4), [0.002, 0.003, 0.004, 0.005], divisor=0.001, rel=0.001)
    other = source(range(4), [1, 2, 3, 4], mode="CURR:DC", unit="A")
    large = source(range(4), [7, 5, 3, 1], mode="VOLT:AC")
    ys = [(small, "Sensor"), (other, "Current"), (large, "=Guard")]
    plot.set_series(x, ys, "Reference", 0)
    assert plot.groups == ((0, 2), (1,))
    assert plot.pair_count == 12
    assert [r.y_axis.unit for r in plot.results] == ["V", "A", "V"]
    assert [p.y for p in plot.pairs] == pytest.approx([0.001, 0.002, 0.003, 0.004])
    assert small.divisor == 0.001
    plot.set_fit(True)
    assert plot.fit is plot.fits[0]
    assert [f.slope for f in plot.fits] == pytest.approx([0.001, 1, -2])
    assert plot.accessibleDescription().count("R²") == 3
    path = tmp_path / "multiple.csv"
    assert plot.save_csv(path) == 12
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [(r["y_function"], r["y_mode"], r["y_unit"], r["y_label"]) for r in rows[::4]] == [
        ("DCV", "VOLT:DC", "V", "Sensor"),
        ("DCI", "CURR:DC", "A", "Current"),
        ("ACV", "VOLT:AC", "V", "'=Guard"),
    ]
    assert all(r["x_function"] == "Temperature" and r["x_label"] == "Reference" for r in rows)
    assert float(rows[0]["y_raw"]) == 0.002 and float(rows[0]["y_rel_base"]) == 0.001
    assert float(rows[0]["y"]) == 0.001 and float(rows[0]["x"]) == 1
    plot.set_series(x, list(reversed(ys[:2])), "Reference", 0)
    assert plot.groups == ((0,), (1,))
    assert plot.results[1].y_axis.unit == "mV"
    assert plot.fits[1].slope == pytest.approx(1)


def test_multi_y_one_pending_source_does_not_hide_others(plot, tmp_path):
    x = source(range(4))
    slow = source([0.05, 1.05, 2.05], phase="starting")
    ready = source([0.01, 1.01, 2.01], [2, 4, 6], held=True)
    ys = [(slow, "Waiting"), (ready, "Ready")]
    plot.set_series(x, ys, "X", 0)
    plot.set_fit(True)
    assert plot.has_measurements and not plot.pairs and plot.fit is None
    assert plot.fits[1].slope == 2 and "Paused" in plot.accessibleDescription()
    assert plot.save_csv(tmp_path / "only-ready.csv") == 3
    slow.phase = "ready"
    ready.held = False
    plot.set_series(x, ys, "X", 0)
    assert plot.pair_count == 6 and "Paused" not in plot.accessibleDescription()
    plot.set_tolerance(0.025)
    assert [len(r.pairs) for r in plot.results] == [0, 3]
    ready.resets[ready.series] = 2
    plot.set_series(x, ys, "X", 0)
    assert plot.pair_count == 1 and plot.fits == (None, None)
    plot.set_tolerance()
    assert plot.pair_count == 4
    plot.set_series(x, [], "X", 0)
    assert plot.results == () and plot.fits == () and not plot.has_measurements
    assert not plot.pairs and not plot.grab().isNull()
    with pytest.raises(ValueError):
        plot.save_csv(tmp_path / "nothing.csv")


def test_live_mode_change_moves_series_to_new_scale_without_stale_pixels(plot):
    x = source(range(5))
    a = source(range(3))
    b = source(range(3), divisor=0.001)
    ys = [(a, "A"), (b, "B")]
    plot.set_series(x, ys, "Ref", 0)
    plot.set_fit(True)
    plot.grab()
    assert plot.groups == ((0, 1),) and plot.results[1].y_axis.unit == "V"
    assert len(plot._series_pixels[1]) == 3
    before = plot.results
    plot.set_series(x, ys, "Ref", 0)
    assert plot.results is before
    b.series = b.session.append(Sample(3, 0.01, "34401A", "CURR:DC", "100 mA", "A")).key
    plot.set_series(x, ys, "Ref", 0)
    assert plot.groups == ((0,), (1,)) and plot.results[1].y_axis.unit == "mA"
    assert plot.fits[1] is None
    assert not plot._series_pixels[1]
    plot.grab()
    assert len(plot._series_pixels[1]) == 1
    b.session.append(Sample(4, 0.02, "34401A", "CURR:DC", "100 mA", "A"))
    plot.set_series(x, ys, "Ref", 0)
    assert plot.fits[1].slope == pytest.approx(10)
    assert [pair.y for pair in plot.results[1].pairs] == [10, 20]


def test_multi_y_draws_common_x_independent_scales_and_source_tooltips(plot):
    x = source(range(5), unit="°C", mode="TEMP")
    first = source([0, 1, 2], [1, 2, 3], color="#ff76ae")
    second = source([1, 2, 3], [3, 4, 5], mode="VOLT:AC", color="#ffe34a")
    third = source([1, 2, 3, 4], [100, 110, 125, 140], unit="Ω", mode="RES", color="#83ceff")
    plot.resize(880, 560)
    plot.set_series(x, [(first, "DC meter"), (second, "AC meter"), (third, "Resistance")], "Input", 0)
    image = plot.grab().toImage()
    a, b, c = plot._series_pixels
    assert a[1].x() == pytest.approx(b[0].x()) == c[0].x()
    assert a[2].y() == pytest.approx(b[0].y())
    assert min(p.y() for p in c) > max(p.y() for p in a)
    for point, view in [(a[1], first), (b[0], second), (c[0], third)]:
        pixel = (point * image.devicePixelRatio()).toPoint()
        assert image.pixelColor(pixel).name() == view.color
    assert list(plot._y_titles.values()) == ["DCV / ACV  ·  V", "Ω 2W  ·  Ω"]
    with patch("dmm_monitor.xy_plot.QToolTip.showText") as show:
        position = c[0].toPoint()
        QApplication.sendEvent(plot, QHelpEvent(QEvent.Type.ToolTip, position, position))
        label = show.call_args.args[1]
    assert "Input" in label and "Temperature" in label and "Resistance" in label
    assert "Y   100 Ω" in label and "Ω 2W" in label and "Δt" in label


def test_many_y_units_scroll_and_retain_shared_x_axis(plot):
    x = source(range(3))
    ys = [
        (source(range(3), unit=u, mode=m), m)
        for u, m in [("°C", "TEMP"), ("Ω", "RES"), ("A", "CURR:DC"), ("Hz", "FREQ"), ("F", "CAP")]
    ]
    plot.resize(450, 220)
    plot.set_series(x, ys, "X", 0)
    plot.set_fit(True)
    plot.grab()
    assert plot._scroll.maximum() > 0 and not plot._scroll.isHidden()
    x_pixel = plot._series_pixels[0][1].x()
    assert not plot._series_pixels[-1]
    event = QWheelEvent(
        QPointF(20, 20),
        QPointF(20, 20),
        QPoint(),
        QPoint(0, -120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(plot, event)
    assert plot._scroll.value() > 0
    plot._scroll.setValue(plot._scroll.maximum())
    plot.grab()
    assert not plot._series_pixels[0] and plot._series_pixels[-1][1].x() == pytest.approx(x_pixel)
    assert plot.pair_count == 15
    plot.set_series(x, ys[:1], "X", 0)
    plot.grab()
    assert plot._scroll.isHidden() and plot._scroll.value() == 0

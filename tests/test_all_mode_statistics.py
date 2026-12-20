"""The selected meter's statistics remain available across all plot types."""

from dataclasses import replace

import pytest
from gui_support import Monitor
from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from dmm_monitor.session_data import Sample, Session


@pytest.fixture
def monitor(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    settings = QSettings(str(tmp_path / "test.ini"), QSettings.Format.IniFormat)
    settings.setValue("directory", str(tmp_path))
    win = Monitor(preferences=settings)
    try:
        win.resize(1350, 760)
        win.base_units = True
        win.span, win.spectrum_span = 10, 5
        win.board.follow_active = False
        win.hub.dispatch("POST", "/v1/devices", {"id": "other", "model": "34410A"})
        win.tick()
        # Two synchronized, opposing voltage ramps. Both remain available to X–Y and Shared Y.
        for key, model in (("main", "34401A"), ("other", "34410A")):
            view = win.devices[key]
            view.model = model
            view.session = Session(key)
            for i in range(161):
                t = i / 8
                voltage = 1 + t / 4 if key == "main" else 10 - t / 8
                sample = Sample(t, voltage, model, "VOLT:DC", "10 V", "V", elapsed_s=t)
                view.series = view.session.append(sample).key
        win.select_device("main")
        win.show()
        win.render()
        app.processEvents()
        yield win
    finally:
        win.close()
        win.hub.finish_shutdown()
        app.processEvents()


def _show(monitor, mode):
    monitor.set_chart(mode)
    monitor.render()
    QApplication.processEvents()
    assert monitor.panel.mode == ("hist" if mode == "histogram" else mode)
    assert monitor.panel.workspace.isVisible() == (mode == "chart")
    table = monitor.panel.overview_stats
    assert table.isVisible()
    assert not monitor.panel.standard_stats.isVisible()
    assert len(table.cells) == 8
    assert all(cell.isVisible() for cell in table.cells.values())
    assert all(cell.isEnabled() == (mode == "chart") for cell in table.cells.values())
    return table


def _check_ramp(monitor, key, seconds):
    assert monitor.active_id == key
    table = monitor.panel.overview_stats
    assert table.count.text().split() == ["N", str(seconds * 8 + 1)]
    assert table.duration.text().split() == ["Duration", str(seconds), "s"]
    low, high = (6 - seconds / 4, 6) if key == "main" else (7.5, 7.5 + seconds / 8)
    for field, expected in (
        ("minimum", low),
        ("average", (low + high) / 2),
        ("maximum", high),
        ("peak_to_peak", high - low),
    ):
        cell = table.cells[field]
        assert cell.unit.text() == "V"
        assert float(cell.value.text().replace(" ", "")) == pytest.approx(expected)
    delta = float(table.cells["trend_delta"].value.text().replace(" ", ""))
    assert delta > 0 if key == "main" else delta < 0
    assert float(table.cells["drift_span"].value.text().replace(" ", "")) == pytest.approx(abs(delta))
    assert table.cells["residual_rms"].value.text() != "—"


def test_statistics_follow_card_and_time_window_through_plot_switches(monitor):
    win = monitor
    table = _show(win, "chart")
    _check_ramp(win, "main", 10)
    QTest.mouseClick(table.cells["average"], Qt.MouseButton.LeftButton)
    assert win.board.traces["main", ""].guide is not None
    for mode in ("shared", "xy", "histogram", "spectrum", "chart"):
        _show(win, mode)
        seconds = 5 if mode == "spectrum" else 10
        _check_ramp(win, win.active_id, seconds)
        other = "other" if win.active_id == "main" else "main"
        QTest.mouseClick(win.rack.cards[other].heading, Qt.MouseButton.LeftButton)
        _check_ramp(win, other, seconds)
        if mode != "chart":
            assert not any(cell.isChecked() for cell in table.cells.values())
            assert not win.panel.workspace.selected
            assert not any(t.guide or t.marker_points or t.smoothed for t in win.board.traces.values())
    assert table.cells["average"].isChecked()
    assert win.board.traces[win.active_id, ""].guide is not None
    assert (win.span, win.spectrum_span) == (10, 5)


@pytest.mark.parametrize("mode", ["shared", "histogram"])
def test_common_window_excludes_an_older_meter_but_includes_the_exact_left_edge(monitor, mode):
    win = monitor
    table = _show(win, mode)
    _check_ramp(win, "main", 10)
    other = win.devices["other"]
    original = other.session

    def shift_other(seconds):
        # Both meters still use 0..20 elapsed seconds. Only the wall-clock origin differs.
        other.session = Session(original.session_id)
        for sample in original.samples:
            other.series = other.session.append(replace(sample, timestamp=sample.timestamp + seconds)).key
        win.render()

    shift_other(11)
    assert table.count.text().split() == ["N", "0"]
    assert all(cell.value.text() == "—" for cell in table.cells.values())
    QTest.mouseClick(win.rack.cards["other"].heading, Qt.MouseButton.LeftButton)
    _check_ramp(win, "other", 10)
    QTest.mouseClick(win.rack.cards["main"].heading, Qt.MouseButton.LeftButton)
    assert table.count.text().split() == ["N", "0"]
    shift_other(10)
    assert table.count.text().split() == ["N", "1"]
    assert float(table.cells["average"].value.text().replace(" ", "")) == 6


@pytest.mark.parametrize("mode", ["shared", "xy", "histogram", "spectrum", "chart"])
def test_missing_input_clears_the_table_even_when_another_meter_has_readings(monitor, mode):
    win = monitor
    table = _show(win, mode)
    _check_ramp(win, "main", 5 if mode == "spectrum" else 10)
    win.awaiting_new_series = True
    win.render()
    assert table.count.text().split() == ["N", "0"]
    assert all(cell.value.text() == "—" for cell in table.cells.values())
    win.awaiting_new_series = False
    win.session.reset_stats(win.series)
    win.session.append(Sample(20.125, 3.25, "34401A", "VOLT:DC", "10 V", "V", elapsed_s=20.125))
    win.render()
    assert table.count.text().split() == ["N", "1"]
    assert float(table.cells["average"].value.text().replace(" ", "")) == 3.25
    assert table.cells["residual_rms"].value.text() == "—"

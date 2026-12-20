"""Reset recenters visible lanes while retaining manual volts per division."""

from unittest.mock import patch

import pytest
from gui_support import Monitor
from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from dmm_monitor.device_view import DeviceView
from dmm_monitor.session_data import Sample, Session

MAIN = ("main", "")
PEER = ("second", "")


def _append(view, *voltages):
    for v in voltages:
        t = float(len(view.session.samples))
        sample = Sample(t, v, view.model, "VOLT:DC", "10 V", "V", elapsed_s=t, overload=v is None)
        view.series = view.session.append(sample).key


@pytest.fixture
def lanes(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    settings = QSettings(str(tmp_path / "test.ini"), QSettings.Format.IniFormat)
    settings.setValue("directory", str(tmp_path))
    win = Monitor(preferences=settings)
    try:
        win.resize(1350, 760)
        win.span = 5
        win.board.follow_active = False
        main = win.selected_device
        peer = win.devices["second"] = DeviceView(current=main.current.copy())
        for view, model, initial in ((main, "34401A", 8.0), (peer, "34410A", 1.0)):
            view.model = model
            view.session = Session(model)
            view.is_live_series = True
            view.phase = "running"
            _append(view, initial)
        win.show()
        win.set_layout_mode("lanes")
        workspace = win.panel.workspace
        for key, step, offset in ((MAIN, 0.2, 0.5), (PEER, 0.5, -0.25)):
            workspace.scale_requested.emit(key, step)
            workspace.offset_requested.emit(key, offset)
        # The original centers are now outside the window. Their samples still
        # exist as predecessor points and must not affect the new centers.
        _append(main, 1.0, 1.1, 1.5, 1.1, 1.1, 1.2)
        _append(peer, 5.0, 6.5, 5.5, 5.0, 5.0, 6.0)
        win.render()
        app.processEvents()
        assert win.board.limits == (1, 6)
        assert _positions(win) == [(8.0, 0.2, 0.5), (1.0, 0.5, -0.25)]
        yield win
    finally:
        win.close()
        win.hub.finish_shutdown()
        app.processEvents()


def _positions(win):
    return [(t.center, t.per_div, t.offset) for t in (win.board.traces[MAIN], win.board.traces[PEER])]


def _reset(win, *, stats_only=False, answer=QMessageBox.StandardButton.Yes):
    with patch.object(QMessageBox, "question", return_value=answer) as confirm:
        if stats_only:
            win.handle("reset_stats")
        else:
            button = win.panel._buttons["reset"]
            assert button.isVisible() and button.isEnabled()
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        confirm.assert_called_once()
    win.render()
    QApplication.processEvents()


def _check_center(win, key, center, step):
    canvas = win.panel.workspace.canvas
    index = next(i for i, t in enumerate(canvas.traces) if t.key == key)
    trace = canvas.traces[index]
    assert not trace.auto
    assert trace.per_div == step
    assert trace.offset == 0
    assert trace.center == pytest.approx(center)
    project = canvas._y_pixel(trace, canvas._band(index))
    assert project(center) == pytest.approx(canvas.lane_center(key))


def test_reset_centers_peer_immediately_and_waits_for_new_valid_active_points(lanes):
    main, peer = lanes.selected_device, lanes.devices["second"]
    history = peer.session.series()
    _reset(lanes)
    assert main.resets[main.series] == 7
    assert len(main.session.samples) == 7
    assert main.session.stats().count == 0
    assert not lanes.board.traces[MAIN].points
    _check_center(lanes, PEER, 5.75, 0.5)

    _append(main, None)
    lanes.render()
    assert not lanes.board.traces[MAIN].points
    _append(main, 3.2, 3.6, 3.3)
    lanes.render()
    assert [v for _, v in lanes.board.traces[MAIN].points] == [3.2, 3.6, 3.3]
    _check_center(lanes, MAIN, 3.4, 0.2)
    _append(main, 3.7)
    lanes.render()
    _check_center(lanes, MAIN, 3.4, 0.2)
    _check_center(lanes, PEER, 5.75, 0.5)
    assert not peer.resets
    assert peer.session.series() == history
    assert peer.session.stats().count == len(history)


def test_statistics_reset_centers_both_without_cutting_the_chart(lanes):
    before = [t.points for t in lanes.panel.workspace.canvas.traces]
    _reset(lanes, stats_only=True)
    assert lanes.session.stats().count == 0
    assert lanes.devices["second"].session.stats().count == 7
    assert not lanes.resets
    assert [t.points for t in lanes.panel.workspace.canvas.traces] == before
    _check_center(lanes, MAIN, 1.25, 0.2)
    _check_center(lanes, PEER, 5.75, 0.5)


def test_cancel_keeps_both_adjustments_and_statistics(lanes):
    before = _positions(lanes)
    _reset(lanes, answer=QMessageBox.StandardButton.Cancel)
    assert _positions(lanes) == before
    assert not lanes.resets
    assert lanes.session.stats().count == 7


def test_hidden_peer_keeps_its_position(lanes):
    lanes._signal_preset("active")
    _reset(lanes, stats_only=True)
    lanes._signal_preset("all")
    _check_center(lanes, MAIN, 1.25, 0.2)
    assert _positions(lanes)[1] == (1.0, 0.5, -0.25)


@pytest.mark.parametrize("layout", ["overview", "overlay"])
def test_reset_outside_lanes_keeps_manual_positions(lanes, layout):
    before = _positions(lanes)
    lanes.set_layout_mode(layout)
    _reset(lanes)
    _append(lanes.selected_device, 3.2)
    lanes.set_layout_mode("lanes")
    assert _positions(lanes) == before

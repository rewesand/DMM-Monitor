"""Verify the complete SCPI transcript, including failures and blocked operations."""

import threading
from unittest.mock import Mock, call, patch

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from dmm_monitor.device_engine import Engine
from dmm_monitor.device_profiles import save_connection
from dmm_monitor.instrument_info import can_probe_usb, probe_information, read_information
from dmm_monitor.local_api import ApiError
from dmm_monitor.scpi import ScpiSession

USB = "USB0::0x0957::0x0607::TEST123::0::INSTR"
IDN = "Agilent Technologies,34410A,TEST123,2.40-2.40-0.09-46-09"
SAVED = dict(resource=USB, identity=IDN, model="34410A")
CAL = [call.query(command, 2.5) for command in ("CAL:COUN?", "CAL:STR?", "CAL:SEC:STAT?")]


@pytest.mark.parametrize(
    "model,reply,expected",
    [
        ("34410A", "11 APR 2020   21.5C", "11 APR 2020   21.5C"),
        ("34410A", "", ""),
        ("34401A", '"Lab ""One"""', 'Lab "One"'),
        ("34970A", '""', ""),
    ],
)
def test_read_only_queries(model, reply, expected):
    link = Mock()
    link.query.side_effect = ["+123", reply, "1"]
    result = read_information(ScpiSession(link, IDN.replace("34410A", model), model))
    assert link.method_calls == CAL
    assert (result.count, result.message, result.secured, result.error) == (123, expected, True, "")


@pytest.mark.parametrize("reply", ["-113,Undefined header", "N/A", "1.5", "-1"])
def test_unknown_response_never_probes_another_query(reply):
    link = Mock()
    link.query.return_value = reply
    result = read_information(ScpiSession(link, IDN, "34410A"))
    assert link.method_calls == CAL[:1]
    assert "Unsupported" in result.error and result.count is None


def test_timeout_stops_queries_and_preserves_partial_data():
    link = Mock()
    link.query.side_effect = ["+0", TimeoutError()]
    meter = ScpiSession(link, IDN, "34410A")
    result = read_information(meter)
    assert link.method_calls == CAL[:2]
    assert "timed out" in result.error and result.reconnect
    assert result.count == 0 and result.secured is None


@pytest.mark.parametrize(
    "override",
    [
        {"model": "34970A"},
        {"identity": ""},
        {"identity": "Agilent Technologies,34410A,0,1.0"},
        {"resource": "GPIB0::22::INSTR"},
        {"resource": "COM9"},
        {"resource": "USB0::0x303A::0x4022::PANEL::1::INSTR"},
    ],
)
def test_no_standalone_probe_on_unverified_meter_or_bridge(override):
    with patch("dmm_monitor.instrument_info.VisaLink") as visa:
        selection = {**SAVED, **override}
        assert not can_probe_usb(selection)
        assert probe_information(selection).error
        visa.assert_not_called()


@pytest.mark.parametrize("other_serial", [True, False])
def test_offline_probe_checks_identity_and_busy_state_before_calibration(other_serial):
    with patch("dmm_monitor.instrument_info.VisaLink") as visa:
        link = visa.return_value
        link.query.side_effect = [IDN.replace("123", "999") if other_serial else IDN, "+32"]
        result = probe_information(SAVED)
        expected = [call.query("*IDN?", 3)]
        if not other_serial:
            expected.append(call.query("STAT:OPER:COND?", 2.5))
        assert link.method_calls == [*expected, call.close()]
        assert result.error and result.count is None
        assert result.identity == IDN


@pytest.fixture
def node(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    prefs = QSettings(str(tmp_path / "test.ini"), QSettings.Format.IniFormat)
    save_connection(prefs, SAVED)
    engine = Engine(prefs)
    yield engine
    engine.finish_shutdown()
    app.processEvents()


def test_offline_refresh_uses_worker_and_preserves_session_and_cache(node):
    session = node.session
    with patch("dmm_monitor.instrument_info.VisaLink") as visa:
        link = visa.return_value
        replies = iter([IDN, "0", "7", "Lab", "0"])

        def query(*args):
            assert threading.current_thread() is not threading.main_thread()
            return next(replies)

        link.query.side_effect = query
        assert node.request_information()
        assert node.information_pending and not node.request_information()
        with pytest.raises(ApiError):
            node.connect_selection(SAVED)
        node.worker.join(2)
        node.tick()
        assert node.worker is None and not node.information_pending
        assert node.phase == "offline" and node.session is session
        assert node.information.count == 7 and node.information.secured is False
        assert link.method_calls == [
            call.query("*IDN?", 3),
            call.query("STAT:OPER:COND?", 2.5),
            *CAL,
            call.close(),
        ]
        visa.side_effect = OSError("VI_ERROR_RSRC_NFOUND")
        assert node.request_information()
        node.worker.join(2)
        node.tick()
        assert node.information.count == 7 and "not found" in node.information.error
        assert node.session is session


def test_no_request_during_measurement_pause_or_transition(node):
    node.link = Mock()
    try:
        for phase in ("starting", "running", "stopping", "connecting", "disconnecting"):
            node.phase = phase
            for node.held in (False, True):
                assert not node.request_information()
        node.link.request_information.assert_not_called()
        node.phase = "ready"
        assert node.request_information()
        assert not node.request_information()
        with pytest.raises(ApiError):
            node.start()
        node.link.request_information.assert_called_once_with()
        node.link.begin.assert_not_called()
    finally:
        node.link = None


def test_refused_connection_does_not_replace_saved_instrument(node):
    node.selection = SAVED
    node.link = Mock()
    try:
        node.phase = "connecting"
        node.receive("connected", (IDN.replace("123", "456"), "34410A", {}, {}))
        assert node.phase == "disconnecting"
        assert not node.identity
        assert node.saved_connection()["identity"] == IDN
    finally:
        node.link = None


REVISION = "2.43-2.40-0.09-46-09"
VERIFIED = IDN.replace("2.40-2.40-0.09-46-09", REVISION)
TERMINALS = call.query("ROUT:TERM?", 2.5)
REFERENCE = call.query("SYST:LFR?", 2.5)
HOURS = call.query("DIAG:PEEK:FIRM? 24,0,0", 2.5)


@pytest.mark.parametrize(
    "model,replies,commands,terminals,reference",
    [
        ("34401A", ["REAR"], [TERMINALS], "Rear", ""),
        ("34970A", ["+60"], [REFERENCE], "", "60 Hz"),
        ("34410A", ["FRON", "+50"], [TERMINALS, REFERENCE], "Front", "50 Hz"),
    ],
)
def test_operating_details_allowlist(model, replies, commands, terminals, reference):
    transport = Mock()
    transport.query.side_effect = ["+123", '"11 APR 2020   21.5C"', "1", *replies]
    identity = IDN.replace("34410A", model)
    info = read_information(ScpiSession(transport, identity, model), ready=True)
    assert transport.method_calls == CAL + commands
    assert (info.terminals, info.line_reference, info.hours) == (terminals, reference, "")
    assert not info.error


@pytest.mark.parametrize(
    "revision,reply",
    [("2.43-2.35-0.09-46-09", "1234.56"), (REVISION, "23456.7"), (REVISION, "9012.34"), (REVISION, "0")],
)
def test_verified_hours_only_on_ready(revision, reply):
    identity = VERIFIED.replace(REVISION, revision)
    transport = Mock()
    transport.query.side_effect = ["1", "", "1", "FRON", "50", f"Elapsed Time Hours: {reply}"]
    info = read_information(ScpiSession(transport, identity, "34410A"), ready=True)
    assert transport.method_calls == [*CAL, TERMINALS, REFERENCE, HOURS]
    assert info.hours == reply
    assert info.terminals == "Front" and info.line_reference == "50 Hz"
    assert not info.error
    with patch("dmm_monitor.instrument_info.VisaLink") as visa:
        visa.return_value.query.side_effect = [identity, "0", "1", "", "1"]
        offline = probe_information(dict(SAVED, identity=identity))
        assert not offline.hours and not offline.error
        assert visa.return_value.method_calls == [
            call.query("*IDN?", 3),
            call.query("STAT:OPER:COND?", 2.5),
            *CAL,
            call.close(),
        ]


@pytest.mark.parametrize(
    "revision", ["2.43", "2.43-2.35-0.09-46-08", "2.43-2.36-0.09-46-09", REVISION + "0", "3.00"]
)
def test_other_firmware_never_uses_undocumented_command(revision):
    transport = Mock()
    transport.query.side_effect = ["1", "", "1", "REAR", "+60"]
    meter = ScpiSession(transport, VERIFIED.replace(REVISION, revision), "34410A")
    assert not read_information(meter, ready=True).hours
    assert transport.method_calls == [*CAL, TERMINALS, REFERENCE]


@pytest.mark.parametrize(
    "reply",
    ["0", "Elapsed Time Hours: -3", "Elapsed Time Hours: NaN", "Elapsed Time Hours: 2 min", TimeoutError()],
)
def test_missing_or_malformed_hours_preserve_previous_fields(reply):
    transport = Mock()
    transport.query.side_effect = ["12", "21.5C", "1", "FRON", "50", reply]
    info = read_information(ScpiSession(transport, VERIFIED, "34410A"), ready=True)
    assert info.error and not info.hours
    assert info.reconnect is isinstance(reply, TimeoutError)
    assert (info.terminals, info.line_reference, info.count, info.message) == ("Front", "50 Hz", 12, "21.5C")
    assert transport.method_calls == [*CAL, TERMINALS, REFERENCE, HOURS]

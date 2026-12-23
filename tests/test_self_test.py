"""Use in-memory SCPI transcripts. Never open a serial port or VISA session."""

from unittest.mock import Mock, call

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from dmm_monitor.device_engine import Engine
from dmm_monitor.local_api import ApiError
from dmm_monitor.scpi import ScpiSession
from dmm_monitor.self_test import SelfTestResult, run_self_test
from dmm_monitor.session_data import Session


def _session(model="34410A"):
    link = Mock()
    return ScpiSession(link, f"Agilent Technologies,{model},UNIT2,2.43", model)


@pytest.mark.parametrize("model,timeout", [("34410A", 45), ("34401A", 45), ("34970A", 75)])
@pytest.mark.parametrize("response", ["0", "+0", "+1", "1"])
def test_full_transcript_by_model(model, timeout, response):
    meter = _session(model)
    checks = [call.query("*IDN?", 2.5)]
    replies = [meter.identity]
    if model != "34401A":
        checks.append(call.query("STAT:OPER:COND?", 2.5))
        replies.append("+0")
    checks.extend([call.query("DATA:POIN?", 2.5), call.query("*TST?", timeout)])
    replies.extend(["+0", response])
    failed = response in ("1", "+1")
    if failed:
        checks.append(call.query("*STB?", 2.5))
        replies.append("+32")
    meter._link.query.side_effect = replies
    result = run_self_test(meter, meter.identity)
    assert result.status == ("FAIL" if failed else "PASS")
    assert not result.reconnect
    if failed:
        assert "0x20" in result.detail
    assert meter._link.method_calls == checks


@pytest.mark.parametrize("model", ["34410A", "34401A", "34970A"])
def test_reading_memory_is_never_cleared_or_consumed(model):
    meter = _session(model)
    meter._link.query.side_effect = [meter.identity, *(["0"] if model != "34401A" else []), "+12"]
    result = run_self_test(meter, meter.identity)
    assert result.status == "Not started" and "12 readings" in result.detail
    assert meter._link.method_calls[-1] == call.query("DATA:POIN?", 2.5)
    assert all(c.args[0] in ("*IDN?", "STAT:OPER:COND?", "DATA:POIN?") for c in meter._link.method_calls)


@pytest.mark.parametrize("model,mask", [("34410A", 1), ("34410A", 32), ("34970A", 16)])
def test_busy_meter_never_receives_test(model, mask):
    meter = _session(model)
    meter._link.query.side_effect = [meter.identity, str(mask)]
    assert run_self_test(meter, meter.identity).status == "Not started"
    assert meter._link.method_calls == [call.query("*IDN?", 2.5), call.query("STAT:OPER:COND?", 2.5)]


def test_changed_device_and_unknown_model_fail_closed():
    meter = _session()
    meter._link.query.return_value = meter.identity.replace("UNIT2", "UNIT1")
    result = run_self_test(meter, meter.identity)
    assert result.status == "Not started" and result.reconnect
    assert meter._link.method_calls == [call.query("*IDN?", 2.5)]
    meter.model = "34411A"
    assert run_self_test(meter, meter.identity).status == "Not started"
    assert len(meter._link.method_calls) == 1


@pytest.mark.parametrize("reply", [TimeoutError(), "0,1", "-1", "FAIL", ""])
def test_timeout_or_invalid_reply_never_retries_or_reports_a_fault(reply):
    meter = _session()
    meter._link.query.side_effect = [meter.identity, "0", "0", reply]
    result = run_self_test(meter, meter.identity)
    assert "unknown" in result.status.lower() and result.reconnect
    assert len(meter._link.method_calls) == 4
    assert meter._link.method_calls[-1] == call.query("*TST?", 45)


def test_failure_survives_status_byte_timeout():
    meter = _session()
    meter._link.query.side_effect = [meter.identity, "0", "0", "+1", TimeoutError()]
    result = run_self_test(meter, meter.identity)
    assert result.status == "FAIL" and result.reconnect
    assert meter._link.method_calls[-1] == call.query("*STB?", 2.5)


def test_consent_is_bound_to_the_same_idle_connection_and_session(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    node = Engine(QSettings(str(tmp_path / "test.ini"), QSettings.Format.IniFormat))
    node.identity = _session().identity
    link = node.link = Mock()
    session = node.session
    for phase in ("offline", "connecting", "starting", "running", "stopping", "disconnecting"):
        node.phase = phase
        assert not node.request_self_test(link, session, confirmed=True)
    node.phase = "ready"
    assert not node.request_self_test(link, session)
    assert not node.request_self_test(Mock(), session, confirmed=True)
    assert not node.request_self_test(link, Session(), confirmed=True)
    node.information_pending = True
    assert not node.request_self_test(link, session, confirmed=True)
    node.information_pending = False
    link.request_self_test.assert_not_called()
    assert node.request_self_test(link, session, confirmed=True)
    assert node.phase == "testing" and not node.request_information()
    assert not node.request_self_test(link, session, confirmed=True)
    with pytest.raises(ApiError):
        node.start()
    node.receive("self_test", SelfTestResult("Timeout", "No result", reconnect=True))
    assert node.session is session
    assert not node.can_self_test() and not node.can_read_information()
    with pytest.raises(ApiError):
        node.start()
    link.request_self_test.assert_called_once_with(node.identity)
    node.link = None
    app.processEvents()

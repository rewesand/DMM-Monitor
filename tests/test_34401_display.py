"""The 34401A display belongs to the connection, not to an individual series."""

from unittest.mock import call, patch

import pytest
from pyvisa.constants import RENLineOperation

from dmm_monitor.instruments import InstrumentError, connect, probe

IDN = "HEWLETT-PACKARD,34401A,0,11-5-3"
GPIB = "GPIB0::22::INSTR"


@pytest.mark.parametrize("enabled", [False, True])
def test_custom_message_is_cleared_and_restored_after_stopping(enabled):
    with patch("dmm_monitor.instruments._SerialLink") as serial:
        link = serial.return_value
        flag = str(int(enabled))
        text = '"Bench ""A"""'
        link.query.side_effect = [IDN, flag, text, "0", flag]
        meter = connect("COM3", "34401A")
        changes = [call("SYST:REM"), call("DISP:TEXT:CLE")]
        if enabled:
            changes.append(call("DISP OFF"))
        meter.stop()
        assert link.write.call_args_list == changes
        meter.close()
        if enabled:
            changes.append(call("DISP ON"))
        assert link.write.call_args_list == [*changes, call("DISP:TEXT " + text), call("SYST:LOC")]
        link.close.assert_called_once()


def test_already_dark_display_stays_dark():
    with patch("dmm_monitor.transport._visa_manager") as manager:
        session = manager.return_value.open_resource.return_value
        session.query.side_effect = [IDN, "0", '""']
        connect(GPIB).close()
        session.write.assert_not_called()
        session.close.assert_called_once()


def test_setup_failure_unwinds_display_before_serial_local():
    with patch("dmm_monitor.instruments._SerialLink") as serial:
        link = serial.return_value
        link.query.side_effect = [IDN, "1", '""', "1", "1"]
        with pytest.raises(InstrumentError, match="did not turn off"):
            connect("COM3", "34401A")
        assert link.write.call_args_list == [
            call("SYST:REM"),
            call("DISP OFF"),
            call("DISP ON"),
            call("SYST:LOC"),
        ]
        link.close.assert_called_once()


@pytest.mark.parametrize("reply", ['"abc";*RST', '"abc\n"', "unquoted"])
def test_invalid_text_is_never_replayed(reply):
    with patch("dmm_monitor.transport._visa_manager") as manager:
        session = manager.return_value.open_resource.return_value
        session.query.side_effect = [IDN, "1", reply]
        with pytest.raises(InstrumentError, match="display configuration"):
            connect(GPIB)
        session.write.assert_not_called()
        session.close.assert_called_once()


def test_failed_measurement_restore_still_restores_display():
    with patch("dmm_monitor.transport._visa_manager") as manager:
        session = manager.return_value.open_resource.return_value
        session.query.side_effect = [IDN, "1", '""', "0", "1"]
        meter = connect(GPIB)
        with patch.object(meter, "stop", side_effect=InstrumentError("stop failed")):
            with pytest.raises(InstrumentError, match="stop failed"):
                meter.close()
        assert session.write.call_args_list == [call("DISP OFF"), call("DISP ON")]
        assert session.method_calls[-2:] == [call.control_ren(RENLineOperation.address_gtl), call.close()]


def test_timeout_never_sends_more_scpi_and_releases_the_gpib_address():
    with patch("dmm_monitor.transport._visa_manager") as manager:
        session = manager.return_value.open_resource.return_value
        session.query.side_effect = [IDN, "1", '""', "0", TimeoutError("timed out")]
        meter = connect(GPIB)
        with pytest.raises(InstrumentError, match="timed out"):
            meter.settings()
        with pytest.raises(InstrumentError, match="SYS MENU"):
            meter.close()
        assert session.write.call_args_list == [call("DISP OFF")]
        assert session.method_calls[-2:] == [call.control_ren(RENLineOperation.address_gtl), call.close()]


def test_test_button_other_models_and_other_transports_do_not_change_display():
    with patch("dmm_monitor.transport._visa_manager") as manager:
        session = manager.return_value.open_resource.return_value
        session.query.side_effect = [
            IDN,
            IDN,
            IDN.replace("34401A", "34410A"),
            IDN.replace("34401A", "34970A"),
        ]
        probe(GPIB)
        connect("TCPIP0::bridge::INSTR").close()
        connect(GPIB).close()
        connect(GPIB).close()
        assert session.query.call_args_list == [call("*IDN?")] * 4
        session.write.assert_not_called()

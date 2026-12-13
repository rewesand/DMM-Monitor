"""34970XE USBTMC handover, thermal readback and memory preservation."""

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import pytest

from dmm_monitor.acquisition import Link
from dmm_monitor.connection_dialog import _identify
from dmm_monitor.instruments import (
    ExistingBufferError,
    Instrument,
    InstrumentError,
    MeasurementSettings,
    connect,
    probe,
)
from dmm_monitor.transport import VisaLink, is_xe_usb

COMPOSITE = "USB0::0x303A::0x4022::TEST-01::1::INSTR"
TMC = "USB0::0x303A::0x4020::TEST-01::0::INSTR"
IDN = "HEWLETT-PACKARD,34970A,0,6-1-2"


@pytest.mark.parametrize("address", [TMC, COMPOSITE, COMPOSITE.lower(), "USB::12346::16416::A::INSTR"])
def test_usb_panel_probe_stays_local_and_disconnect_returns_control(address):
    assert is_xe_usb(address)
    with patch("dmm_monitor.instruments._VisaLink") as factory:
        link = factory.return_value
        link.query.return_value = IDN
        assert probe(address) == (IDN, "34970A")
        assert link.method_calls == [call.query("*IDN?", 3), call.close()]
        link.reset_mock()
        meter = connect(address)
        link.query.return_value = "HEWLETT-PACKARD,34901A,0,1.1"
        assert 101 in meter.channels("TEMP")
        meter.close()
        meter.close()
        assert link.method_calls[-2:] == [call.write("SYST:LOC"), call.close()]
        link.write.assert_called_once()


def test_identity_distinguishes_panel_from_hp_firmware():
    with patch("dmm_monitor.connection_dialog.probe", return_value=(IDN, "34970A")):
        result, description = _identify(dict(resource=COMPOSITE, profile=None, serial_settings=None))
    assert result["model"] == "34970A"
    assert "34970XE" in description and "TEST-01" in description and "HP firmware  6-1-2" in description


@pytest.mark.parametrize(
    "address",
    [
        "GPIB::9::INSTR",
        "USB0::0x303A::0x4002::X::0::INSTR",
        "USB0::1::2::A::INSTR",
        COMPOSITE.replace("::1::", "::0::"),
    ],
)
def test_other_visa_devices_do_not_receive_panel_commands(address):
    assert not is_xe_usb(address)
    link = Mock()
    Instrument(link, IDN, "34970A", address).close()
    link.write.assert_not_called()


def test_handover_allows_long_local_conversion_then_normal_timeouts():
    with patch("dmm_monitor.transport._visa_manager") as rm:
        link = VisaLink(COMPOSITE)
        session = rm.return_value.open_resource.return_value
        observed = []

        def answer():
            observed.append(session.timeout)
            return IDN if session.write.call_args.args[0] == "*IDN?" else "0"

        session.read.side_effect = answer
        link.query("*IDN?", 3)
        link.query("SYST:CTYP? 100", 2.5)
        link.query("DATA:POIN?", 2.5)
        assert observed == [15000, 15000, 2500]
        assert session.timeout == 2500
        link.close()


def slow_scanner(address, link):
    meter = Instrument(link, IDN, "34970A", address)
    state = MeasurementSettings("TEMP", nplc=100, autozero=True, channel=101, temperature_sensor="NTC 10000")
    meter._scan_channels = (101,)
    meter._line_hz = 50
    meter._scan_poll_s = meter._poll_delay({101: state})
    meter._timeout = meter._reading_timeout(state)
    meter._scan_deadline = float("inf")
    return meter


@pytest.mark.parametrize(
    "address, delay, count_timeout, data_timeout",
    [(COMPOSITE, 0.2, 12, 12), (TMC, 0.2, 12, 12), ("GPIB0::9::INSTR", 0.02, 2.5, 5)],
)
def test_slow_scanner_waits_for_one_reply_per_request(address, delay, count_timeout, data_timeout):
    link = Mock()
    meter = slow_scanner(address, link)
    cancel = Mock()
    cancel.is_set.return_value = False
    link.query.side_effect = ["+0", "+1", "+2.50000000E+01,00000003.950,101", "+0", "+0"]
    assert meter.read_batch(cancel) == []
    cancel.wait.assert_called_once_with(delay)
    assert meter.read_batch(cancel) == [(101, 25.0, 3.95)]
    assert meter.pause_scan() == []
    assert link.query.call_args_list == [
        call("DATA:POIN?", count_timeout),
        call("DATA:POIN?", count_timeout),
        call("R? 1", data_timeout),
        call("STAT:OPER:COND?", count_timeout),
        call("DATA:POIN?", count_timeout),
    ]


def test_xe_fast_channel_keeps_polling_responsive():
    meter = slow_scanner(COMPOSITE, Mock())
    slow = MeasurementSettings("TEMP", nplc=100)
    fast = MeasurementSettings("TEMP", nplc=1)
    assert meter._poll_delay({101: fast, 102: slow}) == 0.02
    meter._line_hz = 60
    assert meter._poll_delay({101: slow}) == pytest.approx(1 / 6)


def test_slow_xe_counter_reply_keeps_the_same_scan_and_sample_order():
    # Emulate a counter reply delayed for one whole integration + autozero.
    # The backend aborts the transaction if the VISA timeout is too short.
    with patch("dmm_monitor.transport._visa_manager") as rm:
        link = VisaLink(COMPOSITE)
        session = rm.return_value.open_resource.return_value
        session.read.return_value = "0"
        link.query("STAT:OPER:COND?", 2.5)
        meter = slow_scanner(COMPOSITE, link)
        meter._scan_sample_budget = 12
        clock = SimpleNamespace(now=0.0)
        rows = []

        def wait(seconds):
            clock.now += seconds

        def reply():
            command = session.write.call_args.args[0]
            due = (len(rows) + 1) * 4
            if command == "DATA:POIN?":
                if len(rows) == 83 and clock.now < due:
                    if session.timeout < 4000:
                        raise TimeoutError("VI_ERROR_TMO")
                    wait(4)
                return "+1" if clock.now >= due else "+0"
            assert command == "R? 1" and clock.now >= due
            return f"+2.50000000E+01,{due:.3f},101"

        session.read.side_effect = reply
        with patch("dmm_monitor.instrument_driver.time") as timer:
            timer.monotonic.side_effect = lambda: clock.now
            timer.sleep.side_effect = wait
            for _ in range(2300):
                rows.extend(meter.read_batch())
                if len(rows) == 100:
                    break
        assert [row[2] for row in rows] == list(range(4, 401, 4))
        assert session.write.call_args_list.count(call("R? 1")) == 100
        assert session.timeout == 2500
        link.close()


@pytest.mark.parametrize("stage", ["read", "write"])
def test_xe_ambiguous_transaction_is_not_replayed(stage):
    with patch("dmm_monitor.transport._visa_manager") as rm:
        link = VisaLink(COMPOSITE)
        session = rm.return_value.open_resource.return_value
        session.read.return_value = "0"
        link.query("STAT:OPER:COND?", 2.5)
        session.reset_mock()
        meter = slow_scanner(COMPOSITE, link)
        getattr(session, stage).side_effect = TimeoutError("VI_ERROR_TMO")
        with pytest.raises(InstrumentError, match=rf"R\? 1: 34970XE USB {stage} failed.*12 s.*VI_ERROR_TMO"):
            meter._read_scan_rows(1)
        assert session.timeout == 2500
        with pytest.raises(InstrumentError, match="reopened"):
            meter.read_batch()
        with pytest.raises(InstrumentError, match="pending scan readings"):
            meter.close()
        session.write.assert_called_once_with("R? 1")
        assert session.read.call_count == int(stage == "read")
        session.clear.assert_not_called()
        session.close.assert_called_once()


def test_wrong_temperature_unit_stops_before_scan():
    link = Mock()
    link.query.return_value = "F"
    meter = Instrument(link, IDN, "34970A", COMPOSITE)
    with pytest.raises(InstrumentError, match="Celsius"):
        meter._temperature("(@101)", "NTC 10000")
    link.query.assert_called_once_with("UNIT:TEMP? (@101)", 2.5)
    assert call.write("TEMP:TRAN:THER:TYPE 10000,(@101)") in link.method_calls


@pytest.mark.parametrize("address", [COMPOSITE, "GPIB0::22::INSTR"])
def test_display_only_backups_apply_to_xe_panel_only(tmp_path, address):
    meter = Instrument(Mock(), IDN, "34970A", address)
    meter._buffer_count = Mock(return_value=1)
    meter._save = Mock(return_value=["FORM:READ:TIME 0"])
    meter._query = Mock(side_effect=["2026,12,13,12,00,00.000", "+2.45000000E+01"])

    class Finished(Exception):
        pass

    def configure(**options):
        meter._save_preexisting_buffer(options["backup_path"], "(@101)")
        raise Finished

    meter.configure_scan = configure
    link = Link(dict(model="34970A", resource=address), tmp_path / "new")
    with pytest.raises(Finished if address == COMPOSITE else ExistingBufferError):
        link._record(meter, dict(function="TEMP", channels=[101], record_csv=False))
    files = list(tmp_path.rglob("*.before-scan.txt"))
    assert not list(tmp_path.rglob("*.csv"))
    if address == COMPOSITE:
        assert len(files) == 1
        assert "+2.45000000E+01" in files[0].read_text(encoding="utf-8")
    else:
        assert not files


def test_blocking_read_is_timestamped_before_integration(tmp_path):
    meter = Mock(model="34410A", identity="Agilent Technologies,34410A,TEST,A")
    meter._number.return_value = 0
    meter._buffer_count.return_value = 0
    meter.configure.return_value = MeasurementSettings("VOLT:DC", 10, 100, True)
    now = 100.0

    def read(cancel):
        nonlocal now
        now += 4.0
        return 10.1

    meter.read.side_effect = read
    link = Link(dict(model="34410A", resource="USB::TEST"), tmp_path)
    clock = SimpleNamespace(monotonic=lambda: now)
    dates = SimpleNamespace(now=lambda: datetime.fromtimestamp(now, tz=timezone.utc))
    with patch("dmm_monitor.acquisition.time", clock), patch("dmm_monitor.acquisition.datetime", dates):
        link._record(meter, dict(function="VOLT:DC", range_value=10, nplc=100, autozero=True, count=2))
    readings = [sample for name, rows in link.events.queue if name == "samples" for sample in rows]
    assert [r.timestamp.timestamp() for r in readings] == [100.0, 104.0]
    assert [r.elapsed_s for r in readings] == [0, 4]
    assert json.loads(next(tmp_path.glob("*.json")).read_text())["timestamp_source"] == "read_requested"

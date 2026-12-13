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

        def answer(command):
            observed.append(session.timeout)
            return IDN if command == "*IDN?" else "0"

        session.query.side_effect = answer
        link.query("*IDN?", 3)
        link.query("SYST:CTYP? 100", 2.5)
        link.query("DATA:POIN?", 2.5)
        assert observed == [15000, 15000, 2500]
        assert session.timeout == 2500
        link.close()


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

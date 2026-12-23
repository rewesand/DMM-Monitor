"""Read-only identification and calibration queries for the three supported meters."""

import re
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime

from dmm_monitor.device_profiles import serial_number
from dmm_monitor.instruments import InstrumentError, parse_identity
from dmm_monitor.scpi import ScpiSession
from dmm_monitor.transport import VisaLink, is_xe_usb

# These models document the same three queries. Never probe for extra commands:
# even a query such as CAL? can perform an adjustment.
SUPPORTED = {"34410A", "34401A", "34970A"}

# Undocumented. Only these complete IDN revisions were verified on the bench.
# Do not probe adjacent revisions, other models or other diagnostic addresses.
_HOURS_REVISIONS = {
    ("34410A", "2.43-2.35-0.09-46-09"),
    ("34410A", "2.43-2.40-0.09-46-09"),
}


@dataclass
class InstrumentInfo:
    resource: str
    identity: str
    count: int | None = None
    message: str = ""
    secured: bool | None = None
    hours: str = ""
    terminals: str = ""
    line_reference: str = ""
    error: str = ""
    reconnect: bool = False
    timestamp: str = field(default_factory=lambda: datetime.now().strftime("%Y-%m-%d %H:%M:%S"))

    def matches(self, resource, identity):
        return self.resource == resource and self.identity == identity


def _failure(exc):
    detail = str(exc) or type(exc).__name__
    if "VI_ERROR_RSRC_NFOUND" in detail or "VI_ERROR_CONN_LOST" in detail:
        return "Instrument not found. Check power and the connection."
    if "VI_ERROR_RSRC_LOCKED" in detail:
        return "Another application is using this instrument."
    if isinstance(exc, TimeoutError) or any(
        word in detail.lower() for word in ("timeout", "timed out", "vi_error_tmo", "no complete response")
    ):
        return "Read timed out. The instrument may be busy or the query unsupported."
    return detail


def _read_operating_details(meter, info):
    """Additional queries are reserved for Ready, including the optional last query."""
    if meter.model in ("34410A", "34401A"):
        response = meter._query("ROUT:TERM?").strip().upper()
        info.terminals = {"FRON": "Front", "FRONT": "Front", "REAR": "Rear"}.get(response, "")
        if not info.terminals:
            raise InstrumentError("Unrecognized terminal selection.")
    if meter.model in ("34410A", "34970A"):
        # LFRequency is the integration reference. Its SCPI short form is LFR.
        reference = meter._number("SYST:LFR?")
        if reference not in (50, 60):
            raise InstrumentError("Unrecognized ADC line reference.")
        info.line_reference = f"{reference:g} Hz"
    if meter.model == "34410A":
        _, model, _, firmware = parse_identity(meter.identity)
        if (model, firmware) not in _HOURS_REVISIONS:
            return
        response = meter._query("DIAG:PEEK:FIRM? 24,0,0")
        match = re.fullmatch(r"Elapsed Time Hours:\s*([0-9]{1,9}(?:\.[0-9]{1,9})?)", response.strip())
        if match:
            info.hours = match[1]
        else:
            info.error = "Elapsed time unavailable. The instrument returned an unexpected response."


def read_information(meter, *, ready=False):
    """Run on the idle connection owner. Stop on failure, keeping completed fields."""
    info = InstrumentInfo(meter.resource, meter.identity)
    if meter.model not in SUPPORTED:
        info.error = "Calibration information is unavailable for this model."
        return info
    try:
        count = meter._query("CAL:COUN?").strip()
        if not re.fullmatch(r"[+]?[0-9]{1,10}", count):
            raise InstrumentError("Unsupported or invalid response to CAL:COUN?.")
        info.count = int(count)
        # 34410A returns bare text (possibly just LF). Older HP models quote it.
        text = meter._query("CAL:STR?", allow_empty=meter.model == "34410A").strip()
        if re.fullmatch(r'"(?:[^"]|"")*"', text):
            text = text[1:-1].replace('""', '"').strip()
        elif meter.model != "34410A" or re.match(r"-\d+,", text):
            raise InstrumentError("Unsupported or invalid response to CAL:STR?.")
        if not text.isprintable() or len(text) > 40:
            raise InstrumentError("Invalid calibration message.")
        info.message = text
        state = meter._query("CAL:SEC:STAT?").strip()
        if state not in ("0", "1", "+0", "+1"):
            raise InstrumentError("Unsupported or invalid response to CAL:SEC:STAT?.")
        info.secured = bool(int(state))
        if ready:
            _read_operating_details(meter, info)
    except InstrumentError as exc:
        info.error = _failure(exc.__cause__ if isinstance(exc.__cause__, TimeoutError) else exc)
        info.reconnect = meter._unsynchronized
    return info


def can_probe_usb(selection):
    """Only direct USB 34410A supports an offline read with a verified serial number."""
    resource = selection.get("resource", "")
    return (
        selection.get("model") == "34410A"
        and bool(serial_number(selection.get("identity", "")))
        and bool(re.fullmatch(r"USB\d*::[^:]+::[^:]+::[^:]+(?:::\d+)?::INSTR", resource, re.I))
        and not is_xe_usb(resource)
    )


def probe_information(selection):
    """One exclusive USB transaction, without the normal remote/display/measurement setup."""
    resource = selection.get("resource", "")
    expected = selection.get("identity", "")
    try:
        if not can_probe_usb(selection):
            raise InstrumentError("Connect the instrument before refreshing.")
        with closing(VisaLink(resource)) as link:
            identity = link.query("*IDN?", 3)
            _, model, _, _ = parse_identity(identity)
            if model != selection["model"] or serial_number(identity) != serial_number(expected):
                raise InstrumentError("The instrument has changed. Test the connection again.")
            meter = ScpiSession(link, identity, model, resource)
            if int(meter._number("STAT:OPER:COND?")) & (1 | 16 | 32):
                raise InstrumentError("Instrument busy. Try again when it is idle.")
            info = read_information(meter)
            info.reconnect = False  # The temporary session is always released.
            return info
    except Exception as exc:
        return InstrumentInfo(resource, expected, error=_failure(exc))

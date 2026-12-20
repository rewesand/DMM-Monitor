"""Serial and VISA connections, discovery and framed I/O.

Discovery enumerates resource names without opening instruments. Hardware libraries
are loaded only when a transport is used.
"""

import os
import re
import struct
import threading
import time
from contextlib import suppress
from pathlib import Path

from dmm_monitor.capabilities import SerialSettings
from dmm_monitor.instrument_errors import InstrumentError

_COM = re.compile(r"(?:COM([1-9][0-9]*)|ASRL([1-9][0-9]*)::INSTR)", re.IGNORECASE)
_GPIB = re.compile(r"GPIB([0-9]*)::0*([0-9]{1,2})(?:::0*([0-9]{1,2}))?(?:::INSTR)?", re.IGNORECASE)
_VISA_MANAGER = None
_VISA_MANAGER_LOCK = threading.Lock()


def is_xe_usb(resource: str) -> bool:
    """Recognize the 34970XE panel in standalone and composite USBTMC modes."""
    fields = resource.strip().upper().split("::")
    if len(fields) not in (5, 6) or not re.fullmatch(r"USB\d*", fields[0]) or fields[-1] != "INSTR":
        return False
    try:
        vid, pid = (int(field, 16 if field.startswith("0X") else 10) for field in fields[1:3])
        interface = int(fields[4]) if len(fields) == 6 else 0
    except ValueError:
        return False
    return vid == 0x303A and (pid, interface) in {(0x4020, 0), (0x4022, 1)}


def serial_port(resource: str) -> str | None:
    match = _COM.fullmatch(resource)
    if match:
        return "COM" + (match.group(1) or match.group(2))
    return None


def gpib_instrument(resource: str) -> str | None:
    """Canonical VISA instrument address, excluding the controller's INTFC resource."""
    match = _GPIB.fullmatch(resource)
    if not match:
        return None
    board, primary, secondary = match.groups()
    if int(primary) > 30 or (secondary is not None and int(secondary) > 30):
        return None
    address = f"GPIB{board.lstrip('0') or '0'}::{int(primary)}"
    if secondary is not None:
        address += f"::{int(secondary)}"
    return address + "::INSTR"


def _visa_manager():
    global _VISA_MANAGER
    with _VISA_MANAGER_LOCK:
        if _VISA_MANAGER is None:
            import pyvisa

            dll = "visa64.dll" if struct.calcsize("P") == 8 else "visa32.dll"
            windows = os.environ.get("SystemRoot")
            native = Path(windows) / "System32" / dll if windows else None
            if native and native.is_file():
                _VISA_MANAGER = pyvisa.ResourceManager(str(native))
            else:
                _VISA_MANAGER = pyvisa.ResourceManager()
        return _VISA_MANAGER


def discover_resources(*, include_gpib_interfaces=False) -> list[str]:
    """List visible VISA resources and COM names without opening an instrument."""
    resources = []
    failures = []
    try:
        manager = _visa_manager()
        resources.extend(serial_port(name) or name for name in manager.list_resources())
        if include_gpib_interfaces:
            # Some VISA providers only enumerate INSTR handles. A failed
            # controller lookup must not discard the discovered meters.
            with suppress(Exception):
                resources.extend(manager.list_resources("GPIB?*::INTFC"))
    except Exception as exc:
        failures.append(f"VISA: {exc}")
    try:
        from serial.tools import list_ports

        resources.extend(port.device for port in list_ports.comports())
    except Exception as exc:
        failures.append(f"serial: {exc}")
    if not resources and len(failures) == 2:
        raise InstrumentError("; ".join(failures))
    return sorted(set(resources), key=str.casefold)


def serial_port_warning(resource: str, *, cdc: bool = False) -> str | None:
    """Distinguish a panel's CH340 debug bridge from its CDC port."""
    name = serial_port(resource.strip())
    if not name or not cdc:
        return None
    from serial.tools import list_ports

    for port in list_ports.comports():
        if port.device.upper() != name:
            continue
        details = f"{port.description} {port.hwid} {getattr(port, 'interface', '')}".upper()
        if "CH340" in details:
            return (
                f"{name} is a CH340 bridge. Select the panel's USB CDC port "
                "or choose the RS-232 profile for a serial adapter."
            )
    return None


class SerialLink:
    """Newline-delimited ASCII commands on a COM port."""

    def __init__(self, port: str, settings: SerialSettings):
        import serial

        self.port = serial.Serial(
            baudrate=settings.baudrate,
            bytesize=settings.data_bits,
            parity=settings.parity,
            stopbits=settings.stop_bits,
            timeout=0.075,
            write_timeout=2,
            xonxoff=settings.flow == "XON/XOFF",
            rtscts=settings.flow == "RTS/CTS",
            dsrdtr=settings.flow == "DSR/DTR",
        )
        self.port.port = port
        self.port.dtr = settings.dtr
        self.port.rts = settings.rts
        try:
            self.port.open()
        except Exception:
            # The caller only takes ownership after construction succeeds.
            with suppress(Exception):
                self.port.close()
            raise

    def write(self, command):
        self.port.write((command + "\n").encode("ascii"))

    def query(self, command, timeout, reply_limit=8192):
        if self.port.in_waiting:
            raise InstrumentError("Unexpected pending serial data. Reconnect before sending another command.")
        self.write(command)
        deadline = time.monotonic() + timeout
        reply = bytearray()
        while time.monotonic() < deadline:
            part = self.port.read(max(1, min(self.port.in_waiting, 32768)))
            before, separator, after = part.partition(b"\n")
            reply.extend(before)
            if len(reply) > reply_limit:
                raise InstrumentError(f"Response to {command} exceeded {reply_limit} bytes.")
            if separator:
                if after.strip():
                    raise InstrumentError(f"Unexpected data after response to {command}.")
                return reply.decode("ascii").strip()
        raise InstrumentError(
            f"No complete response to {command} within {timeout:g} s ({len(reply)} bytes received)."
        )

    def close(self):
        self.port.close()


class VisaLink:
    """Exclusive VISA resource supporting both ASCII and binary responses."""

    def __init__(self, resource: str):
        from pyvisa.constants import AccessModes

        self._gpib = gpib_instrument(resource) is not None
        self._xe_usb = is_xe_usb(resource)
        self._xe_handover = self._xe_usb
        self.session = _visa_manager().open_resource(
            resource,
            access_mode=AccessModes.exclusive_lock,
            open_timeout=2000,
            read_termination="\n",
            write_termination="\n",
            timeout=2500,
        )

    def enable_remote(self):
        if self._gpib:
            from pyvisa.constants import RENLineOperation

            # The 82357B can open with REN low. The 34401A answers *IDN?
            # in local mode but READ? then times out. Do not lock out LOCAL.
            self.session.control_ren(RENLineOperation.asrt_address)

    def write(self, command):
        self.session.write(command)

    def query(self, command, timeout, reply_limit=8192):
        if self._gpib and command == "*IDN?":
            # The local 100 PLC conversion with autozero can take over 4 s.
            timeout = max(timeout, 6)
        # The panel may be finishing a slow local conversion. Its IDN-only
        # discovery transaction does not transfer control to the USB host.
        if self._xe_handover:
            timeout = max(15, timeout)
            if command != "*IDN?":
                self._xe_handover = False
        self.session.timeout = int(1000 * timeout)
        try:
            if self._xe_usb:
                # The XE bridge has separate USB OUT and IN transactions.
                # Never resend a query after a timeout, especially R?.
                step = "write"
                started = time.monotonic()
                try:
                    self.session.write(command)
                    step = "read"
                    started = time.monotonic()
                    reply = self.session.read().strip()
                except Exception as exc:
                    elapsed = time.monotonic() - started
                    raise InstrumentError(
                        f"34970XE USB {step} failed after {elapsed:.2f} s (timeout {timeout:g} s). {exc}"
                    ) from exc
            else:
                reply = self.session.query(command).strip()
            if len(reply) > reply_limit:
                raise InstrumentError(f"Response to {command} exceeded {reply_limit} bytes.")
            return reply
        finally:
            self.session.timeout = 2500

    def close(self):
        if self._gpib:
            from pyvisa.constants import RENLineOperation

            # Even *IDN? can put a GPIB instrument in remote mode. Send GTL
            # only to this address, never deassert REN for the entire bus.
            with suppress(Exception):
                self.session.control_ren(RENLineOperation.address_gtl)
        self.session.close()

    def remove_doubles(self, count, byte_order):
        """Read a 34410A R? definite-length binary block, including its terminator."""
        session = self.session
        termination = session.read_termination
        session.read_termination = None  # LF bytes can occur inside an IEEE double.
        try:
            session.write(f"R? {count}")
            header = session.read_bytes(2)
            if len(header) != 2 or header[:1] != b"#" or not 49 <= header[1] <= 57:
                raise InstrumentError("The 34410A returned an invalid binary block header.")
            size = int(session.read_bytes(int(header[1:])))
            if size != count * 8:
                raise InstrumentError(f"Expected {count * 8} binary data bytes, received {size}.")
            # Some 34410A USBTMC endpoints stall on larger host transfer requests.
            chunk_size = 120 if session.resource_name.upper().startswith("USB") else 20480
            data = session.read_bytes(size, chunk_size=chunk_size)
            if session.read_bytes(1) != b"\n":
                raise InstrumentError("The 34410A returned an invalid binary block ending.")
            return struct.unpack(f"{byte_order}{count}d", data)
        except Exception as exc:
            # Cancel the partial USBTMC message before sending ABOR/restoration commands.
            with suppress(Exception):
                session.clear()
            raise InstrumentError(f"Could not read the 34410A buffer: {exc}") from exc
        finally:
            session.read_termination = termination

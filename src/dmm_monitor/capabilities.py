"""Supported instrument models, measurement functions and serial settings."""

import re
from dataclasses import dataclass

from dmm_monitor.instrument_errors import InstrumentError


@dataclass(frozen=True)
class SerialSettings:
    baudrate: int = 9600
    data_bits: int = 8
    parity: str = "N"
    stop_bits: int = 1
    flow: str = "NONE"
    dtr: bool = True
    rts: bool = True


def validate_serial_settings(value: SerialSettings | dict) -> SerialSettings:
    """Normalize API dictionaries and validate serial settings before opening any port."""
    if isinstance(value, dict):
        try:
            value = SerialSettings(**value)
        except TypeError as exc:
            raise ValueError("Invalid serial settings.") from exc
    if not (
        isinstance(value, SerialSettings)
        and type(value.baudrate) is int
        and 300 <= value.baudrate <= 921600
        and type(value.data_bits) is int
        and value.data_bits in (7, 8)
        and type(value.stop_bits) is int
        and value.stop_bits in (1, 2)
        and value.parity in ("N", "E", "O")
        and value.flow in ("NONE", "XON/XOFF", "RTS/CTS", "DSR/DTR")
        and type(value.dtr) is bool
        and type(value.rts) is bool
    ):
        raise ValueError("Invalid serial settings.")
    return value


SERIAL_PROFILES = {
    "34970A CDC": SerialSettings(baudrate=115200),
    "34970A RS-232": SerialSettings(),
    "34401A RS-232": SerialSettings(stop_bits=2, flow="DSR/DTR"),
}


@dataclass(frozen=True)
class Function:
    label: str
    unit: str
    integration: bool = False


FUNCTIONS = {
    "VOLT:DC": Function("DC voltage", "V", True),
    "VOLT:AC": Function("AC voltage", "V"),
    "CURR:DC": Function("DC current", "A", True),
    "CURR:AC": Function("AC current", "A"),
    "RES": Function("Resistance, 2-wire", "Ω", True),
    "FRES": Function("Resistance, 4-wire", "Ω", True),
    "FREQ": Function("Frequency", "Hz"),
    "PER": Function("Period", "s"),
    "CONT": Function("Continuity", "Ω"),
    "DIOD": Function("Diode test", "V"),
    "TEMP": Function("Temperature", "°C", True),
    "CAP": Function("Capacitance", "F"),
}

AC_BANDS = (3, 20, 200)
FREQUENCY_GATES = {
    "34410A": (0.001, 0.01, 0.1, 1),
    "34401A": (0.01, 0.1, 1),
    "34970A": (0.01, 0.1, 1),
}
TEMPERATURE_SENSORS = (
    "TC B",
    "TC E",
    "TC J",
    "TC K",
    "TC N",
    "TC R",
    "TC S",
    "TC T",
    "PT100",
    "PT1000",
    "NTC 2252",
    "NTC 5000",
    "NTC 10000",
)


def temperature_sensors(model: str) -> tuple[str, ...]:
    if model == "34410A":
        probes = ("PT100", "PT500", "PT1000", "NTC 2252", "NTC 5000", "NTC 10000")
        return probes + tuple("4W " + probe for probe in probes)
    return TEMPERATURE_SENSORS if model == "34970A" else ()


def bench_probe(sensor: str) -> tuple[str, str, float]:
    """Translate a 34410A probe label into its native SCPI type and parameter."""
    four_wire = sensor.startswith("4W ")
    probe = sensor.removeprefix("4W ")
    if re.fullmatch(r"PT[0-9]+(?:\.[0-9]+)?", probe) and 49 <= float(probe[2:]) <= 2100:
        return ("FRTD" if four_wire else "RTD"), "RES", float(probe[2:])
    if probe in ("NTC 2252", "NTC 5000", "NTC 10000"):
        return ("FTH" if four_wire else "THER"), "TYPE", int(probe[4:])
    raise InstrumentError(f"Unsupported 34410A temperature sensor {sensor!r}.")


@dataclass(frozen=True)
class Model:
    nplc: tuple[float, ...]
    ranges: dict[str, tuple[float, ...]]
    serial_profile: str | None = None
    has_channels: bool = False


_RESISTANCE = (100, 1e3, 10e3, 100e3, 1e6, 10e6, 100e6)
_VOLTAGE = (0.1, 1, 10, 100, 1000)
_DAQ_VOLTAGE = (0.1, 1, 10, 100, 300)
_AC_VOLTAGE = (0.1, 1, 10, 100, 750)
_MODERN_CURRENT = (0.0001, 0.001, 0.01, 0.1, 1, 3)
_LEGACY_CURRENT = (0.01, 0.1, 1, 3)
_DAQ_CURRENT = (0.01, 0.1, 1)

MODELS = {
    "34410A": Model(
        (0.006, 0.02, 0.06, 0.2, 1, 2, 10, 100),
        {
            "VOLT:DC": _VOLTAGE,
            "VOLT:AC": _AC_VOLTAGE,
            "CURR:DC": _MODERN_CURRENT,
            "CURR:AC": _MODERN_CURRENT,
            "RES": _RESISTANCE + (1e9,),
            "FRES": _RESISTANCE + (1e9,),
            "CAP": (1e-9, 1e-8, 1e-7, 1e-6, 1e-5),
            "TEMP": (),
            "FREQ": _VOLTAGE,
            "PER": _VOLTAGE,
            "CONT": (),
            "DIOD": (),
        },
    ),
    "34401A": Model(
        (0.02, 0.2, 1, 10, 100),
        {
            "VOLT:DC": _VOLTAGE,
            "VOLT:AC": _AC_VOLTAGE,
            "CURR:DC": _LEGACY_CURRENT,
            "CURR:AC": (1, 3),
            "RES": _RESISTANCE,
            "FRES": _RESISTANCE,
            "FREQ": _AC_VOLTAGE,
            "PER": _AC_VOLTAGE,
            "CONT": (),
            "DIOD": (),
        },
        "34401A RS-232",
    ),
    "34970A": Model(
        (0.02, 0.1, 0.2, 1, 2, 10, 20, 50, 100, 200),
        {
            "VOLT:DC": _DAQ_VOLTAGE,
            "VOLT:AC": _DAQ_VOLTAGE,
            "CURR:DC": _DAQ_CURRENT,
            "CURR:AC": _DAQ_CURRENT,
            "RES": _RESISTANCE,
            "FRES": _RESISTANCE,
            "FREQ": _DAQ_VOLTAGE,
            "PER": _DAQ_VOLTAGE,
            "TEMP": (),
            "CONT": (),
        },
        "34970A CDC",
        True,
    ),
}


@dataclass(frozen=True)
class MeasurementSettings:
    function: str
    range_value: float | None = None
    nplc: float | None = None
    autozero: bool | None = None
    high_impedance: bool | None = None
    channel: int | None = None
    ac_band: float | None = None
    gate: float | None = None
    temperature_sensor: str | None = None
    aperture_seconds: float | None = None


def supports_autozero(model: str, function: str, temperature_sensor: str | None = None) -> bool:
    if function == "TEMP" and model == "34410A":
        return not (temperature_sensor or "").startswith("4W ")
    return function in {"VOLT:DC", "CURR:DC", "RES"} or (function == "TEMP" and model == "34970A")


def normalize_function(function: str) -> str:
    name = function.strip().strip('"').upper()
    return {"VOLT": "VOLT:DC", "CURR": "CURR:DC"}.get(name, name)


DAQ_MUX_INPUTS = {"34901A": 20, "34902A": 16, "34908A": 40}

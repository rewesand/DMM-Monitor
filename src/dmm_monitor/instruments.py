"""Public instrument API and connection handshake for DMM Monitor."""

from contextlib import ExitStack

from dmm_monitor.capabilities import (
    AC_BANDS,
    FREQUENCY_GATES,
    FUNCTIONS,
    MODELS,
    SERIAL_PROFILES,
    TEMPERATURE_SENSORS,
    Function,
    MeasurementSettings,
    Model,
    SerialSettings,
    bench_probe,
    normalize_function,
    supports_autozero,
    temperature_sensors,
    validate_serial_settings,
)
from dmm_monitor.instrument_driver import Instrument
from dmm_monitor.instrument_errors import (
    ExistingBufferError,
    InstrumentError,
    OverloadError,
    ReadCancelled,
    ScanCleanupError,
)
from dmm_monitor.transport import SerialLink as _SerialLink
from dmm_monitor.transport import VisaLink as _VisaLink
from dmm_monitor.transport import (
    discover_resources,
    serial_port_warning,
)
from dmm_monitor.transport import serial_port as _serial_port

__all__ = [
    "AC_BANDS",
    "FREQUENCY_GATES",
    "FUNCTIONS",
    "MODELS",
    "SERIAL_PROFILES",
    "TEMPERATURE_SENSORS",
    "ExistingBufferError",
    "Function",
    "Instrument",
    "InstrumentError",
    "MeasurementSettings",
    "Model",
    "OverloadError",
    "ReadCancelled",
    "ScanCleanupError",
    "SerialSettings",
    "connect",
    "discover_resources",
    "normalize_function",
    "parse_identity",
    "probe",
    "serial_port_warning",
    "supports_autozero",
    "temperature_sensors",
]

# Earlier preference and dialog code imports this helper from the facade.
_bench_probe = bench_probe


def parse_identity(identity: str) -> tuple[str, str, str, str]:
    """Validate an identification reply, retaining serial and firmware spelling."""
    fields = [part.strip() for part in identity.split(",")] if isinstance(identity, str) else []
    manufacturers = {"HEWLETT-PACKARD", "AGILENT TECHNOLOGIES", "KEYSIGHT TECHNOLOGIES"}
    if (
        len(fields) != 4
        or not all(field and field.isprintable() for field in fields)
        or fields[0].upper() not in manufacturers
        or fields[1].upper() not in MODELS
    ):
        raise InstrumentError(f"Unsupported or incomplete instrument identification: {identity!r}")
    return fields[0].upper(), fields[1].upper(), fields[2], fields[3]


def _open_serial(port, model, settings, *, probe_only):
    profile = MODELS[model].serial_profile if model else None
    if profile is None and not (probe_only and model is None and settings is not None):
        raise InstrumentError("Select 34401A or 34970A explicitly for a COM port.")
    if settings is None:
        settings = SERIAL_PROFILES[profile]
    settings = validate_serial_settings(settings)
    cdc = model == "34970A" and settings == SERIAL_PROFILES["34970A CDC"]
    if warning := serial_port_warning(port, cdc=cdc):
        raise InstrumentError(warning)
    return _SerialLink(port, settings)


def _handshake(resource, expected_model, serial_settings, *, probe_only):
    if not isinstance(resource, str) or not resource.strip() or not resource.isprintable():
        raise InstrumentError("Enter a valid instrument address.")
    resource = resource.strip()
    if resource.upper().startswith(("DEMO", "TEST::")):
        raise InstrumentError("Enter a hardware address or COM port.")
    if expected_model is not None and not isinstance(expected_model, str):
        raise InstrumentError("Invalid instrument model.")
    expected_model = expected_model.strip().upper() if expected_model else None
    if expected_model and expected_model not in MODELS:
        raise InstrumentError(f"Unsupported model {expected_model}.")
    try:
        with ExitStack() as cleanup:
            port = _serial_port(resource)
            if port:
                link = _open_serial(port, expected_model, serial_settings, probe_only=probe_only)
            else:
                link = _VisaLink(resource)
            cleanup.callback(link.close)
            identity = link.query("*IDN?", 3)
            _, model, _, _ = parse_identity(identity)
            if expected_model and expected_model != model:
                raise InstrumentError(f"Instrument answered as {model}, expected {expected_model}.")
            if port and MODELS[model].serial_profile is None:
                raise InstrumentError(f"Use a VISA resource to connect the {model}.")
            if probe_only:
                # Close the raw transport. Instrument.close() would also issue SYST:LOC.
                return identity, model
            if port:
                link.write("SYST:REM")
            else:
                link.enable_remote()
            meter = Instrument(link, identity, model, resource, bool(port))
            cleanup.pop_all()  # The meter now owns the transport, including failed setup.
            cleanup.callback(meter.close)
            meter.prepare_display()
            cleanup.pop_all()
            return meter
    except Exception as exc:
        raise InstrumentError(f"{resource}: {exc}") from exc


def probe(
    resource: str,
    expected_model: str | None = None,
    serial_settings: SerialSettings | dict | None = None,
) -> tuple[str, str]:
    """Return (identity, model) after a single *IDN? query and release the transport.

    Serial auto-detection requires explicit settings. A probe never switches remote
    mode, reads a measurement or enters the acquisition loop.
    """
    return _handshake(resource, expected_model, serial_settings, probe_only=True)


def connect(
    resource: str,
    expected_model: str | None = None,
    serial_settings: SerialSettings | None = None,
) -> Instrument:
    """Identify a meter before enabling remote mode or starting acquisition."""
    return _handshake(resource, expected_model, serial_settings, probe_only=False)

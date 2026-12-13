"""Test-only instruments and a scoped transport override for acquisition workers."""

import math
import random
import re
import time
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import patch

from dmm_monitor import acquisition
from dmm_monitor.capabilities import (
    FUNCTIONS,
    MODELS,
    TEMPERATURE_SENSORS,
    MeasurementSettings,
    bench_probe,
    supports_autozero,
)
from dmm_monitor.instrument_driver import Instrument
from dmm_monitor.instrument_errors import InstrumentError, ReadCancelled

_FIXED_INPUTS = {"FREQ": 1000.0, "PER": 0.001, "TEMP": 23.5, "CONT": 0.28, "DIOD": 0.668}
_AUTO_INPUTS = {
    "VOLT:DC": 5.0,
    "VOLT:AC": 3.5,
    "CURR:DC": 0.005,
    "CURR:AC": 0.0035,
    "RES": 500.0,
    "FRES": 500.0,
    "CAP": 50e-9,
}


def fake_resource(model: str, instance: str | int = 1) -> str:
    """Return a canonical address. Each instance has its own signal and identity."""
    if model.upper() not in MODELS or not re.fullmatch(r"[a-zA-Z0-9_-]{1,32}", str(instance)):
        raise InstrumentError("Use TEST::<model>::<instance>, for example TEST::34410A::1.")
    return f"TEST::{model}::{instance}".upper()


class FakeInstrument(Instrument):
    """Share the real instrument's capabilities and validation, without opening a port.

    The scanner represents one 34901A module. Timing is illustrative and bounded
    for interactive use. No instrument accuracy or calibration is implied.
    """

    def __init__(self, resource, expected_model=None):
        parts = resource.upper().split("::")
        if len(parts) != 3 or parts[0] != "TEST":
            raise InstrumentError("Use TEST::<model>::<instance>, for example TEST::34410A::1.")
        _, model, instance = parts
        resource = fake_resource(model, instance)
        if expected_model and model != expected_model:
            raise InstrumentError(f"{resource} represents {model}, expected {expected_model}.")
        super().__init__(None, f"Agilent Technologies,{model},TEST-{instance},1.0", model, resource)
        self._channels = {100: "34901A"}
        self._default = MeasurementSettings("VOLT:DC", 10, 1, True, False)

    def _number(self, command, timeout=2.5):
        if self.model == "34410A" and command in ("STAT:OPER:COND?", "DATA:POIN?"):
            return 0.0
        raise AssertionError(f"Unexpected numeric query {command!r}")

    def settings(self):
        return self._settings or self._default

    def _options(
        self,
        function="VOLT:DC",
        range_value=None,
        nplc=None,
        autozero=None,
        high_impedance=None,
        ac_band=None,
        gate=None,
        temperature_sensor=None,
    ):
        function = self._validate_options(
            function, range_value, nplc, autozero, high_impedance, ac_band, gate
        )
        scanner = self.capabilities.has_channels
        if temperature_sensor is not None and function != "TEMP":
            raise InstrumentError("Select temperature mode to configure a probe.")
        if function == "TEMP":
            if scanner:
                temperature_sensor = temperature_sensor or "TC K"
                if temperature_sensor not in TEMPERATURE_SENSORS or nplc in (0.1, 50):
                    raise InstrumentError("Unsupported 34970A temperature sensor or integration time.")
            else:
                temperature_sensor = temperature_sensor or "PT100"
                bench_probe(temperature_sensor)
                if temperature_sensor.startswith("4W "):
                    if autozero in (False, "ONCE"):
                        raise InstrumentError("Four-wire temperature has continuous autozero.")
                    autozero = True
        if FUNCTIONS[function].integration:
            nplc = nplc or 1
        if supports_autozero(self.model, function, temperature_sensor):
            autozero = autozero in (True, None)
            if scanner and function != "TEMP" and nplc < 1:
                autozero = False
        if function == "VOLT:DC":
            high_impedance = bool(high_impedance)
            if range_value is None:
                range_value = self._default.range_value
        if function in ("VOLT:AC", "CURR:AC"):
            ac_band = ac_band or 20
        if function in ("FREQ", "PER"):
            gate = gate or 0.1
        if scanner and function == "CONT":
            range_value, nplc, autozero = 100, 0.02, False
        aperture = nplc / 50 if scanner and nplc and function != "TEMP" else None
        return MeasurementSettings(
            function,
            None if range_value == "AUTO" else range_value,
            nplc,
            autozero,
            high_impedance,
            ac_band=ac_band,
            gate=gate,
            temperature_sensor=temperature_sensor,
            aperture_seconds=aperture,
        )

    def _prepare(self, settings):
        if self._closed:
            raise InstrumentError("The simulation has been closed.")
        self._settings = settings
        # A fresh seed makes the same address and settings repeatable across launches.
        self._rng = random.Random(self.resource)
        self._phase = self._rng.random() * math.tau
        self._offset = self._rng.uniform(-20, 20)
        self._index = 0
        self._step = min(0.5, settings.gate or (settings.nplc or 1) / 50 * (2 if settings.autozero else 1))

    def configure(self, function="VOLT:DC", **options):
        if self.capabilities.has_channels:
            raise InstrumentError("Select a channel for the simulated 34970A.")
        self._prepare(self._options(function, **options))
        return self._settings

    def _value(self, at, channel=0):
        settings = self._settings
        function = settings.function
        if self.resource.split("::")[-1].startswith("RT-"):
            # Test workers observe the same virtual warming/cooling probe.
            temperature = 30 + 8 * math.sin(time.monotonic() * math.tau / 18)
            if function == "TEMP":
                return temperature + self._rng.gauss(0, 0.015)
            if function in ("RES", "FRES"):
                slope = 0.32 if self.resource.endswith("-B") else 0.385
                return 100 + slope * temperature + self._rng.gauss(0, 0.012)
            if (
                function == "VOLT:DC"
                and self.resource.endswith("-V")
                and (not settings.range_value or settings.range_value >= 1)
            ):
                return 0.8 - 0.0002 * temperature**2 + self._rng.gauss(0, 0.0005)
        if function in _FIXED_INPUTS:
            nominal = _FIXED_INPUTS[function]
        elif settings.range_value:
            nominal = settings.range_value * (0.35 if function.endswith(":AC") else 0.5)
        else:
            nominal = _AUTO_INPUTS[function]
        # Nearby signals remain comparable when several traces share one Y axis.
        phase = self._phase + channel
        ripple = 7 * math.sin(math.tau * 0.19 * at + phase) + 2 * math.sin(math.tau * 1.31 * at - phase)
        noise = self._rng.gauss(0, 0.6 / math.sqrt(max(0.02, settings.nplc or 1)))
        return nominal * (1 + 1e-6 * (self._offset + (channel % 100) * 4 + ripple + noise))

    def read(self, cancel=None):
        interval = max(0.04, self._step)
        if cancel is None:
            time.sleep(interval)
        elif cancel.wait(interval):
            raise ReadCancelled("Acquisition stopped.")
        value = self._value(self._index * interval)
        self._index += 1
        return value

    def configure_scan(self, channels, function="VOLT:DC", interval_s=None, backup_path=None, **options):
        if not self.capabilities.has_channels or not channels:
            raise InstrumentError("Select one or more simulated 34970A channels.")
        settings = self._options(function, **options)
        for channel in channels:
            self._channel(settings.function, channel)
        self._prepare(settings)
        self._scan_channels = tuple(dict.fromkeys(channels))
        self._step = max(self._step, 0.02)
        self.scan_interval_s = max(interval_s or 0, self._step * len(self._scan_channels))
        self._signal_time = 0.0
        self.resume_scan()
        return {ch: replace(settings, channel=ch) for ch in self._scan_channels}

    def resume_scan(self):
        self._scan_paused = False
        self._scan_started = time.monotonic()
        self._scan_index = 0
        self._scan_origin = self._signal_time

    def pause_scan(self):
        self._scan_paused = True
        return []

    def read_batch(self, cancel=None, max_count=128):
        if cancel is not None and cancel.is_set():
            raise ReadCancelled("Acquisition stopped.")
        if self._scan_paused:
            return []
        cycle, position = divmod(self._scan_index, len(self._scan_channels))
        stamp = cycle * self.scan_interval_s + (position + 1) * self._step
        delay = self._scan_started + stamp - time.monotonic()
        # Poll during long scan intervals so a pause remains responsive.
        if delay > 0:
            if cancel is None:
                time.sleep(min(delay, 0.05))
            elif cancel.wait(min(delay, 0.05)):
                raise ReadCancelled("Acquisition stopped.")
            if delay > 0.05:
                return []
        channel = self._scan_channels[position]
        self._scan_index += 1
        self._signal_time = self._scan_origin + stamp
        return [(channel, self._value(self._signal_time, channel), stamp)]

    def stop_scan(self):
        self._scan_channels = ()
        self._settings = None
        return []

    def show_upper_reading(self, text):
        self.display = text

    def close(self):
        self.stop()
        self._closed = True


class FakeTimer:
    """Produce paced 34410A timer blocks with a regular instrument time grid."""

    def __init__(self, meter):
        self.meter = meter
        self.period = max(meter._step, 0.002)
        self.active = False

    def start(self, remaining):
        self.started = time.monotonic()
        self.active = True
        self._index = 0
        self._count = min(remaining or 50_000, 50_000)

    def read_batch(self, cancel):
        size = min(max(1, int(0.05 / self.period)), self._count - self._index)
        end = self._index + size
        if cancel.wait(max(0, self.started + end * self.period - time.monotonic())):
            return []
        rows = []
        for i in range(self._index, end):
            value = self.meter._value(self.meter._index * self.period)
            self.meter._index += 1
            rows.append((None, value, i * self.period))
        self._index = end
        self.active = end < self._count
        return rows

    def stop(self):
        self.active = False
        return []


def fake_connect(resource, expected_model=None, serial_settings=None):
    """Match the real connect signature without delegating to any hardware driver."""
    return FakeInstrument(resource.strip(), expected_model)


@contextmanager
def fake_connections():
    """Keep the overrides active until every acquisition worker is closed."""
    with (
        patch.object(acquisition, "connect", fake_connect),
        patch.object(acquisition, "TimedAcquisition", FakeTimer),
    ):
        yield

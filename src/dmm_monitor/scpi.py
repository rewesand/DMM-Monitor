"""Shared SCPI commands, readback and measurement option validation."""

import math
import re
from dataclasses import replace

from dmm_monitor.capabilities import (
    AC_BANDS,
    DAQ_MUX_INPUTS,
    FREQUENCY_GATES,
    FUNCTIONS,
    MODELS,
    MeasurementSettings,
    normalize_function,
    supports_autozero,
)
from dmm_monitor.instrument_errors import InstrumentError


class ScpiSession:
    """One SCPI command stream owned by the instrument's acquisition thread."""

    def __init__(self, link, identity, model, resource="", serial_link=False):
        self._link = link
        self.identity = identity
        self.model = model
        self.resource = resource
        self.capabilities = MODELS[model]
        self._serial_link = serial_link
        self._closed = False
        self._unsynchronized = False
        self._channels = None
        self._line_hz = None

    def _query(self, command, timeout=2.5, reply_limit=None, *, allow_empty=False):
        if self._closed or self._unsynchronized:
            raise InstrumentError("The instrument session must be reopened.")
        try:
            if reply_limit is None:
                reply = self._link.query(command, timeout)
            else:
                reply = self._link.query(command, timeout, reply_limit)
        except Exception as exc:
            self._unsynchronized = True
            raise InstrumentError(f"{command}: {exc}") from exc
        if not reply and not (allow_empty and reply == ""):
            self._unsynchronized = True
            raise InstrumentError(f"No data returned for {command}.")
        return reply

    def _write(self, command):
        if self._closed or self._unsynchronized:
            raise InstrumentError("The instrument session must be reopened.")
        try:
            self._link.write(command)
        except Exception as exc:
            self._unsynchronized = True
            raise InstrumentError(f"{command}: {exc}") from exc

    def _number(self, command, timeout=2.5):
        reply = self._query(command, timeout)
        try:
            number = float(reply)
        except ValueError as exc:
            raise InstrumentError(f"Unexpected response to {command}: {reply!r}") from exc
        if not math.isfinite(number):
            raise InstrumentError(f"Nonfinite response to {command}: {reply!r}")
        return number

    def _errors(self):
        reply = self._query("SYST:ERR?")
        if not re.fullmatch(r"[+-]?0+", reply.split(",", 1)[0].strip()):
            raise InstrumentError(f"{self.model} reported {reply}")

    def channels(self, function="VOLT:DC"):
        if not self.capabilities.has_channels:
            return []
        function = normalize_function(function)
        if self._channels is None:
            self._channels = {}
            for slot in (100, 200, 300):
                fields = self._query(f"SYST:CTYP? {slot}").split(",")
                if len(fields) >= 2:
                    self._channels[slot] = fields[1].strip().upper()
        channels = []
        for slot, module in self._channels.items():
            count = DAQ_MUX_INPUTS.get(module, 0)
            if function.startswith("CURR"):
                if module == "34901A":
                    channels.extend((slot + 21, slot + 22))
            else:
                if function == "FRES":
                    count = 0 if module == "34908A" else count // 2
                channels.extend(range(slot + 1, slot + count + 1))
        return channels

    def _relay_states(self, slot):
        module = self._channels[slot]
        count = DAQ_MUX_INPUTS[module] + (2 if module == "34901A" else 0)
        first, last = slot + 1, slot + count
        fields = self._query(f"ROUT:OPEN? (@{first}:{last})").split(",")
        if len(fields) != count or any(field.strip() not in ("0", "1") for field in fields):
            raise InstrumentError(f"Unexpected relay states for the {module} in slot {slot // 100}.")
        return {channel: field.strip() == "1" for channel, field in enumerate(fields, first)}

    def _channel(self, function, channel):
        if self.capabilities.has_channels:
            if channel is None or channel not in self.channels(function):
                raise InstrumentError(
                    f"Select a compatible installed channel for {FUNCTIONS[function].label}."
                )
            return f"(@{int(channel)})"
        if channel is not None:
            raise InstrumentError(f"{self.model} measures through its input terminals.")
        return ""

    def _autozero_command(self, function):
        return f"{function}:ZERO:AUTO" if self.model == "34410A" else "ZERO:AUTO"

    def _impedance_command(self):
        return "VOLT:DC:IMP:AUTO" if self.model == "34410A" else "INP:IMP:AUTO"

    def _band_command(self, function):
        return "DET:BAND" if self.model == "34401A" else function + ":BAND"

    def _check_function(self, function):
        function = normalize_function(function)
        if function not in self.capabilities.ranges:
            raise InstrumentError(f"{self.model} does not support monitor mode {function}.")
        return function

    def _active_function(self, channel_ref):
        suffix = f" {channel_ref}" if channel_ref else ""
        return normalize_function(self._query("FUNC?" + suffix))

    @staticmethod
    def _range_command(function):
        return f"{function}:VOLT:RANG" if function in ("FREQ", "PER") else f"{function}:RANG"

    def _bench_sensor(self):
        transducer = self._query("TEMP:TRAN:TYPE?").strip('"').upper()
        if transducer in ("RTD", "FRTD"):
            probe = f"PT{self._number('TEMP:TRAN:' + transducer + ':RES?'):.10g}"
        elif transducer.startswith(("THER", "FTH")):
            transducer = "FTH" if transducer.startswith("FTH") else "THER"
            probe = f"NTC {self._number('TEMP:TRAN:' + transducer + ':TYPE?'):g}"
        else:
            raise InstrumentError(f"Unknown 34410A temperature transducer {transducer!r}.")
        return ("4W " if transducer.startswith("F") else "") + probe

    def settings(self, function=None, channel=None):
        if function is None:
            # The selected 34970A input must be known before its function query.
            if self.capabilities.has_channels and channel not in (
                self.channels("VOLT:DC") + self.channels("CURR:DC")
            ):
                raise InstrumentError("Select an installed measurement channel.")
            ref = f"(@{int(channel)})" if channel is not None else ""
            function = self._active_function(ref)
        function = self._check_function(function)
        if self.model == "34970A" and function == "CONT":
            return replace(self.settings("RES", channel), function="CONT")
        ref = self._channel(function, channel)
        suffix = f" {ref}" if ref else ""
        range_value = nplc = autozero = high_impedance = band = gate = aperture = None
        if self.capabilities.ranges[function]:
            command = self._range_command(function)
            if self._number(command + ":AUTO?" + suffix) == 0:
                range_value = self._number(command + "?" + suffix)
        if FUNCTIONS[function].integration:
            if self.model == "34410A" and self._number(function + ":APER:ENAB?"):
                aperture = self._number(function + ":APER?" + suffix)
            else:
                nplc = self._number(function + ":NPLC?" + suffix)
                if ref and function != "TEMP":
                    aperture = self._number(function + ":APER?" + suffix)
        sensor = self._bench_sensor() if self.model == "34410A" and function == "TEMP" else None
        if supports_autozero(self.model, function, sensor):
            autozero = bool(self._number(self._autozero_command(function) + "?" + suffix))
        elif sensor is not None:
            autozero = True
        if function == "VOLT:DC":
            high_impedance = bool(self._number(self._impedance_command() + "?" + suffix))
        if function in ("VOLT:AC", "CURR:AC"):
            band = self._number(self._band_command(function) + "?" + suffix)
        if function in ("FREQ", "PER"):
            gate = self._number(function + ":APER?" + suffix)
        return MeasurementSettings(
            function,
            range_value,
            nplc,
            autozero,
            high_impedance,
            channel,
            band,
            gate,
            temperature_sensor=sensor,
            aperture_seconds=aperture,
        )

    def _save(self, commands, suffix="", joiner=" "):
        return [
            f"{command} {self._query(command + '?' + suffix)}{joiner}{suffix.strip()}"
            if suffix
            else f"{command} {self._query(command + '?')}"
            for command in commands
        ]

    def _save_measurement(self, function, channel_ref, *, extras=False, temperature_sensor=None):
        suffix = f" {channel_ref}" if channel_ref else ""
        tail = f",{channel_ref}" if channel_ref else ""
        commands = []
        range_command = self._range_command(function)
        if self.capabilities.ranges[function]:
            if self._number(range_command + ":AUTO?" + suffix):
                commands.append(f"{range_command}:AUTO ON{tail}")
            else:
                commands.extend(self._save((range_command,), suffix, ","))
        if FUNCTIONS[function].integration:
            command = function + ":NPLC"
            if self.model == "34410A" and self._number(function + ":APER:ENAB?"):
                command = function + ":APER"
            if self.model == "34970A" and function != "TEMP" and self._line_hz:
                plc = self._number(command + "?" + suffix)
                aperture = self._number(function + ":APER?" + suffix)
                if not math.isclose(aperture, plc / self._line_hz, rel_tol=0.002, abs_tol=0.00005):
                    command = function + ":APER"
            commands.extend(self._save((command,), suffix, ","))
        if supports_autozero(self.model, function, temperature_sensor):
            commands.extend(self._save((self._autozero_command(function),), suffix, ","))
        if function == "VOLT:DC":
            commands.extend(self._save((self._impedance_command(),), suffix, ","))
        if function in ("VOLT:AC", "CURR:AC"):
            commands.extend(self._save((self._band_command(function),), suffix, ","))
        if function in ("FREQ", "PER"):
            commands.extend(self._save((function + ":APER",), suffix, ","))
        if function == "TEMP":
            commands.extend(self._save(("UNIT:TEMP",), suffix, ","))
        if extras and self.capabilities.has_channels:
            if function in ("RES", "FRES"):
                commands.extend(self._save((function + ":OCOM",), suffix, ","))
            if function in ("FREQ", "PER"):
                commands.extend(self._save(("FREQ:RANG:LOW",), suffix, ","))
            if function == "TEMP":
                sensor = self._query("TEMP:TRAN:TYPE?" + suffix).upper()
                commands.extend(self._save(("TEMP:TRAN:TYPE",), suffix, ","))
                if sensor in ("TC", "TCO", "TCOUPLE"):
                    commands.extend(
                        self._save(
                            (
                                "TEMP:TRAN:TC:TYPE",
                                "TEMP:TRAN:TC:CHEC",
                                "TEMP:TRAN:TC:RJUN:TYPE",
                            ),
                            suffix,
                            ",",
                        )
                    )
                    if self._query("TEMP:TRAN:TC:RJUN:TYPE?" + suffix).upper().startswith("FIX"):
                        commands.extend(self._save(("TEMP:TRAN:TC:RJUN",), suffix, ","))
                elif sensor in ("RTD", "FRTD"):
                    commands.extend(
                        self._save(
                            (
                                f"TEMP:TRAN:{sensor}:TYPE",
                                f"TEMP:TRAN:{sensor}:RES",
                            ),
                            suffix,
                            ",",
                        )
                    )
                elif sensor.startswith("THER"):
                    commands.extend(self._save(("TEMP:TRAN:THER:TYPE",), suffix, ","))
        return commands

    def _validate_options(self, function, range_value, nplc, autozero, high_impedance, ac_band, gate):
        function = self._check_function(function)
        ranges = self.capabilities.ranges[function]
        if range_value is not None and (not ranges or range_value not in (*ranges, "AUTO")):
            raise InstrumentError(f"Unsupported range {range_value!r} for {self.model} {function}.")
        if nplc is not None and (not FUNCTIONS[function].integration or nplc not in self.capabilities.nplc):
            raise InstrumentError(f"Unsupported integration time {nplc!r} PLC for {self.model} {function}.")
        if autozero not in (None, False, True, "ONCE"):
            raise InstrumentError("Select autozero on, off, or once.")
        if autozero is not None and not supports_autozero(self.model, function):
            raise InstrumentError(f"Autozero is not configurable for {self.model} {function}.")
        if high_impedance is not None and function != "VOLT:DC":
            raise InstrumentError("Input impedance selection applies to DC voltage.")
        if ac_band is not None and (function not in ("VOLT:AC", "CURR:AC") or ac_band not in AC_BANDS):
            raise InstrumentError("Unsupported AC bandwidth setting.")
        if gate is not None and (function not in ("FREQ", "PER") or gate not in FREQUENCY_GATES[self.model]):
            raise InstrumentError("Unsupported frequency or period gate time.")
        return function

    def _apply_options(
        self,
        function,
        ref,
        range_value,
        nplc,
        autozero,
        high_impedance,
        ac_band,
        gate,
        temperature_sensor=None,
    ):
        suffix = f" {ref}" if ref else ""
        tail = f",{ref}" if ref else ""
        if range_value == "AUTO":
            self._write(f"{self._range_command(function)}:AUTO ON{tail}")
        elif range_value is not None:
            self._write(f"{self._range_command(function)} {range_value:g}{tail}")
        is_aperture = self.model == "34970A" and nplc in (0.1, 50)
        if nplc is not None:
            if autozero is None and supports_autozero(self.model, function, temperature_sensor):
                autozero = bool(self._number(self._autozero_command(function) + "?" + suffix))
            if is_aperture:
                self._write(f"{function}:APER {nplc / self._line_hz:.9g}{tail}")
            else:
                self._write(f"{function}:NPLC {nplc:g}{tail}")
        if high_impedance is not None:
            self._write(f"{self._impedance_command()} {int(high_impedance)}{tail}")
        if ac_band is not None:
            self._write(f"{self._band_command(function)} {ac_band:g}{tail}")
        if gate is not None:
            self._write(f"{function}:APER {gate:g}{tail}")
        if autozero is not None:
            mode = "ONCE" if autozero == "ONCE" else str(int(autozero))
            self._write(f"{self._autozero_command(function)} {mode}{tail}")
            if mode == "ONCE" and self._query("*OPC?", timeout=15).lstrip("+") != "1":
                raise InstrumentError("The instrument did not confirm the one-time autozero.")

    def _verify_options(self, actual, range_value, nplc, autozero, high_impedance, ac_band, gate):
        if range_value is not None:
            if range_value == "AUTO":
                if actual.range_value is not None:
                    raise InstrumentError("The instrument did not enable autorange.")
            elif actual.range_value is None or not math.isclose(
                actual.range_value, range_value, rel_tol=1e-6
            ):
                raise InstrumentError("The instrument did not select the requested range.")
        if nplc is not None:
            if self.model == "34970A" and nplc in (0.1, 50):
                if actual.aperture_seconds is None or not math.isclose(
                    actual.aperture_seconds, nplc / self._line_hz, rel_tol=0.002, abs_tol=1e-6
                ):
                    raise InstrumentError("The instrument did not select the requested aperture duration.")
                actual = replace(actual, nplc=nplc)
            elif actual.nplc is None or not math.isclose(actual.nplc, nplc, rel_tol=0.002):
                raise InstrumentError("The instrument did not select the requested integration time.")
        # ONCE takes a zero reading and leaves the continuous autozero mode off.
        continuous_zero = False if autozero == "ONCE" else autozero
        requests = (
            (actual.autozero, continuous_zero, "autozero"),
            (actual.high_impedance, high_impedance, "input impedance"),
            (actual.ac_band, ac_band, "AC bandwidth"),
            (actual.gate, gate, "frequency gate time"),
        )
        for observed, requested, label in requests:
            if requested is not None and (
                observed is None or not math.isclose(observed, requested, rel_tol=0.002)
            ):
                raise InstrumentError(f"The instrument did not select the requested {label}.")
        return actual

    @staticmethod
    def _block(reply):
        if not reply.startswith("#"):
            return reply
        if len(reply) < 3 or reply[1] not in "123456789":
            raise InstrumentError(f"Invalid SCPI block header {reply[:14]!r}.")
        start = 2 + int(reply[1])
        length = reply[2:start]
        data = reply[start:]
        if not length.isdecimal() or len(data) != int(length):
            raise InstrumentError("The SCPI block length does not match the data received.")
        return data

    def _buffer_count(self, timeout=2.5):
        count = self._number("DATA:POIN?", timeout)
        if not count.is_integer() or not 0 <= count <= 50000:
            raise InstrumentError(f"Invalid {self.model} buffer count: {count}.")
        return int(count)

    @staticmethod
    def _reading_timeout(settings):
        if settings.ac_band == 3:
            return 12
        if settings.function == "CAP":
            return 15
        if settings.function in ("RES", "FRES", "TEMP"):
            return max(4, 3 + 0.09 * (settings.nplc or 0))
        return max(4, 3 + 0.05 * (settings.nplc or 0))

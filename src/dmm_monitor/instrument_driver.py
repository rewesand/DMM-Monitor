"""Instrument measurement lifecycle, 34970A scans and state restoration."""

import math
import re
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from dmm_monitor.capabilities import TEMPERATURE_SENSORS, bench_probe, supports_autozero
from dmm_monitor.instrument_errors import (
    ExistingBufferError,
    InstrumentError,
    OverloadError,
    ReadCancelled,
    ScanCleanupError,
)
from dmm_monitor.scpi import ScpiSession
from dmm_monitor.transport import SerialLink, gpib_instrument, is_xe_usb

_DAQ_FORMAT = ("FORM:READ:ALAR", "FORM:READ:CHAN", "FORM:READ:TIME", "FORM:READ:UNIT")


class Instrument(ScpiSession):
    """Use one worker per connection. Stop restores the saved hardware state."""

    def __init__(self, link, identity, model, resource="", serial_link=False):
        super().__init__(link, identity, model, resource, serial_link)
        self.via_xe_usb = model == "34970A" and is_xe_usb(resource)
        self._restore = []
        self._upper_display_state = None
        self._connection_display = None
        self._timeout = 3
        self._settings = None
        self._last_single_reading = None
        self._scan_channels = ()
        self._scan_paused = False
        self._last_scan_time = -1.0
        self._scan_deadline = 0.0
        self._scan_sample_budget = 0.0
        self._scan_poll_s = 0.02
        self.scan_interval_s = None
        self.scan_started = None
        self._scan_relays = {}

    def _saved_trigger_count(self):
        # An infinite count reads back as 9.9E37, outside the writable range.
        count = self._number("TRIG:COUN?")
        return "TRIG:COUN INF" if count >= 9e36 else f"TRIG:COUN {count:.0f}"

    def configure(
        self,
        function="VOLT:DC",
        range_value=None,
        nplc=None,
        channel=None,
        autozero=None,
        high_impedance=None,
        ac_band=None,
        gate=None,
        temperature_sensor=None,
        backup_path=None,
    ):
        if self.model == "34970A":
            settings = self._configure_daq(
                (channel,),
                function,
                range_value,
                nplc,
                autozero,
                high_impedance,
                ac_band,
                gate,
                temperature_sensor,
                backup_path,
                streaming=False,
            )
            self._settings = settings[channel]
            return self._settings
        function = self._validate_options(
            function, range_value, nplc, autozero, high_impedance, ac_band, gate
        )
        self._channel(function, channel)
        if temperature_sensor is not None and function != "TEMP":
            raise InstrumentError("Select temperature mode to configure a probe.")
        probe = bench_probe(temperature_sensor) if temperature_sensor is not None else None
        self.stop()
        old_sensor = self._bench_sensor() if function == "TEMP" else None
        selected_sensor = temperature_sensor or old_sensor
        if selected_sensor and not supports_autozero(self.model, function, selected_sensor):
            if autozero in (False, "ONCE"):
                raise InstrumentError("Four-wire temperature has continuous autozero.")
            autozero = None
        previous = self._active_function("")
        change_function = previous != function
        restore = [self._saved_trigger_count(), *self._save(("TRIG:SOUR", "SAMP:COUN"))]
        if self.model == "34401A":
            # Turning Math off on this model clears Null or Min/Max data.
            if self._number("CALC:STAT?"):
                raise InstrumentError(
                    "Save your Math results and turn off Math on the 34401A before measuring."
                )
        else:
            restore.extend(self._save(("CALC:STAT",)))
        if self._number("TRIG:DEL:AUTO?"):
            restore.append("TRIG:DEL:AUTO ON")
        else:
            restore.extend(self._save(("TRIG:DEL",)))
        if self.model == "34410A":
            restore.extend(self._save(("FORM:DATA",)))
        restore_measurement = any(
            value is not None for value in (range_value, nplc, autozero, high_impedance, ac_band, gate)
        )
        if change_function:
            if not re.fullmatch(r"[A-Z:]+", previous):
                raise InstrumentError(f"Unexpected previous function {previous!r}.")
            restore.append(f'FUNC "{previous}"')
        self._restore = restore
        try:
            if change_function:
                self._write(f'FUNC "{function}"')
            if restore_measurement or function == "TEMP":
                self._restore[0:0] = self._save_measurement(function, "", temperature_sensor=old_sensor)
            if function == "TEMP":
                if probe is not None and selected_sensor != old_sensor:
                    kind, parameter, nominal = probe
                    command = f"TEMP:TRAN:{kind}:{parameter}"
                    self._restore[0:0] = self._save((command, "TEMP:TRAN:TYPE"))
                    self._write("TEMP:TRAN:TYPE " + kind)
                    if old_sensor.startswith("4W ") and not selected_sensor.startswith("4W "):
                        # The selectable two-wire zero state is visible after switching wiring.
                        self._restore[0:0] = self._save(("TEMP:ZERO:AUTO",))
                    self._write(f"{command} {nominal:.10g}")
                self._write("UNIT:TEMP C")
            self._apply_options(
                function,
                "",
                range_value,
                nplc,
                autozero,
                high_impedance,
                ac_band,
                gate,
                temperature_sensor=selected_sensor,
            )
            setup = "SAMP:COUN 1;:TRIG:DEL:AUTO ON"
            self._write(setup if self.model == "34401A" else setup + ";:CALC:STAT OFF")
            if self.model == "34410A":
                self._write("FORM:DATA ASC")
            self._write("TRIG:COUN 1;:TRIG:SOUR IMM")
            self._errors()
            if self._active_function("") != function:
                raise InstrumentError("The instrument did not select the requested function.")
            actual = self.settings(function, channel)
            if function == "TEMP":
                if self._query("UNIT:TEMP?").upper() != "C":
                    raise InstrumentError("The instrument did not select Celsius.")
                if probe is not None:
                    observed = bench_probe(actual.temperature_sensor)
                    if observed[:2] != probe[:2] or not math.isclose(observed[2], probe[2], rel_tol=1e-8):
                        raise InstrumentError(
                            f"The instrument reported temperature sensor {actual.temperature_sensor}."
                        )
            actual = self._verify_options(actual, range_value, nplc, autozero, high_impedance, ac_band, gate)
            self._timeout = self._reading_timeout(actual)
            self._settings = actual
            return actual
        except Exception as exc:
            try:
                self.stop()
            except InstrumentError as restore_error:
                raise InstrumentError(f"{exc}. {restore_error}") from exc
            raise

    def _save_preexisting_buffer(self, backup_path, scan):
        count = self._buffer_count()
        if not count:
            return
        if backup_path is None:
            raise ExistingBufferError(count)
        path = Path(backup_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            raise InstrumentError(f"An earlier-buffer backup already exists at {path}.")
        format_commands = (*_DAQ_FORMAT, "FORM:READ:TIME:TYPE")
        header = "\n".join(self._save(format_commands))
        started = self._query("SYST:TIME:SCAN?")
        baud = self._link.port.baudrate if isinstance(self._link, SerialLink) else 115200
        limit = max(8192, count * 120)
        timeout = min(660, 5 + limit * 10 / baud)
        raw = self._query("FETC?", timeout, reply_limit=limit)
        with path.open("x", encoding="utf-8") as file:
            file.write(f"Saved {datetime.now().astimezone().isoformat()}\n")
            file.write(f"Identity {self.identity}\nScan start {started}\nScan list {scan}\n")
            file.write(f"Readings {count}\n{header}\n\n{raw}\n")

    def _temperature(self, ref, sensor):
        suffix = " " + ref
        tail = "," + ref
        if sensor is not None:
            if sensor.startswith("TC "):
                self._write("TEMP:TRAN:TYPE TC" + tail)
                self._write("TEMP:TRAN:TC:TYPE " + sensor.split()[1] + tail)
                self._write("TEMP:TRAN:TC:RJUN:TYPE INT" + tail)
            elif sensor.startswith("PT"):
                self._write("TEMP:TRAN:TYPE RTD" + tail)
                self._write("TEMP:TRAN:RTD:TYPE 85" + tail)
                self._write("TEMP:TRAN:RTD:RES " + sensor[2:] + tail)
            else:
                self._write("TEMP:TRAN:TYPE THER" + tail)
                self._write("TEMP:TRAN:THER:TYPE " + sensor.split()[1] + tail)
        self._write("UNIT:TEMP C" + tail)
        if self._query("UNIT:TEMP?" + suffix).upper() != "C":
            raise InstrumentError(f"The 34970A did not select Celsius for {ref}.")
        current = self._query("TEMP:TRAN:TYPE?" + suffix).upper()
        if current.startswith("TC"):
            return "TC " + self._query("TEMP:TRAN:TC:TYPE?" + suffix).upper()
        if current.startswith("THER"):
            return f"NTC {self._number('TEMP:TRAN:THER:TYPE?' + suffix):g}"
        if current in ("RTD", "FRTD"):
            return f"{'4W ' if current == 'FRTD' else ''}PT{self._number('TEMP:TRAN:' + current + ':RES?' + suffix):g}"
        raise InstrumentError(f"Unknown 34970A temperature sensor {current!r}.")

    def configure_scan(
        self,
        channels,
        function="VOLT:DC",
        range_value=None,
        nplc=None,
        autozero=None,
        high_impedance=None,
        ac_band=None,
        gate=None,
        temperature_sensor=None,
        backup_path=None,
        interval_s=None,
    ):
        """Start repeated 34970A scan with instrument timestamps on the selected inputs."""
        if self.model != "34970A":
            raise InstrumentError("Channel scanning is available on the 34970A.")
        return self._configure_daq(
            channels,
            function,
            range_value,
            nplc,
            autozero,
            high_impedance,
            ac_band,
            gate,
            temperature_sensor,
            backup_path,
            streaming=True,
            interval_s=interval_s,
        )

    def _configure_daq(
        self,
        channels,
        function,
        range_value,
        nplc,
        autozero,
        high_impedance,
        ac_band,
        gate,
        temperature_sensor,
        backup_path,
        *,
        streaming,
        interval_s=None,
    ):
        function = self._check_function(function)
        continuity = function == "CONT"
        requested_function = function
        if continuity:
            function, range_value, nplc, autozero = "RES", 100, 0.02, False
        self._validate_options(function, range_value, nplc, autozero, high_impedance, ac_band, gate)
        if temperature_sensor is not None and (
            function != "TEMP" or temperature_sensor not in TEMPERATURE_SENSORS
        ):
            raise InstrumentError("Select a supported 34970A temperature sensor.")
        if function == "TEMP" and nplc in (0.1, 50):
            raise InstrumentError("Temperature supports native NPLC settings only.")
        if interval_s is not None and not 0 <= interval_s <= 359999:
            raise InstrumentError("The scan interval must be between 0 and 359999 seconds.")
        channels = tuple(dict.fromkeys(channels))
        if not channels or any(type(channel) is not int for channel in channels):
            raise InstrumentError("Select one or more numeric 34970A channels.")
        channel_refs = {channel: self._channel(function, channel) for channel in channels}
        if self._scan_channels:
            raise InstrumentError(
                "Stop the current scan and save its final readings before starting another."
            )
        self.stop()
        if not self._number("INST:DMM:INST?") or not self._number("INST:DMM?"):
            raise InstrumentError("The internal DMM is required and must be enabled.")
        if int(self._number("STAT:OPER:COND?")) & 16:
            raise InstrumentError("The 34970A is already scanning. Finish that scan before starting another.")
        scan = self._block(self._query("ROUT:SCAN?"))
        if not re.fullmatch(r"\(@[0-9,: ]*\)", scan):
            raise InstrumentError(f"Unexpected scan list {scan!r}.")
        self._save_preexisting_buffer(backup_path, scan)
        self._line_hz = self._number("SYST:LFR?")
        if not 45 <= self._line_hz <= 65:
            raise InstrumentError(f"Unexpected 34970A power-line frequency: {self._line_hz:g} Hz.")
        restore = [self._saved_trigger_count()]
        restore.extend(
            self._save((*_DAQ_FORMAT, "FORM:READ:TIME:TYPE", "TRIG:TIM", "TRIG:SOUR", "ROUT:MON:STAT"))
        )
        original_functions = {}
        committed_slots = set()
        for token in scan[2:-1].replace(" ", "").split(","):
            if not token:
                continue
            start, _, stop = token.partition(":")
            committed_slots.update(range(int(start) // 100 * 100, int(stop or start) // 100 * 100 + 1, 100))
        selected_slots = {channel // 100 * 100 for channel in channels}
        # A scan owns the whole slot. Save manual relay positions only for slots
        # that will return to manual operation when the original list is restored.
        relays = {slot: self._relay_states(slot) for slot in sorted(selected_slots - committed_slots)}
        for channel, ref in channel_refs.items():
            previous = self._check_function(self._active_function(ref))
            original_functions[channel] = previous
            suffix, tail = " " + ref, "," + ref
            change_function = previous != function
            if change_function:
                restore.append(f'FUNC "{previous}"{tail}')
            restore.extend(
                self._save_measurement(previous, ref, extras=change_function or function == "TEMP")
            )
            delay = self._number("ROUT:CHAN:DEL:AUTO?" + suffix)
            restore.extend(self._save(("ROUT:CHAN:DEL",), suffix, ","))
            restore.append(f"ROUT:CHAN:DEL:AUTO {int(delay)}{tail}")
            restore.extend(self._save(("CALC:SCAL:STAT",), suffix, ","))
        self._scan_relays = relays
        self._restore = [*restore, "ROUT:SCAN " + scan]
        try:
            self._write("ROUT:MON:STAT OFF")
            actual = {}
            for channel, ref in channel_refs.items():
                change_function = original_functions[channel] != function
                if change_function:
                    self._write(f'FUNC "{function}",{ref}')
                sensor = None
                if function == "TEMP":
                    preset = temperature_sensor or ("TC K" if change_function else None)
                    sensor = self._temperature(ref, preset)
                    if preset is not None and sensor != preset:
                        raise InstrumentError(
                            f"Channel {channel} reported sensor {sensor}, expected {preset}."
                        )
                self._apply_options(function, ref, range_value, nplc, autozero, high_impedance, ac_band, gate)
                self._write(f"CALC:SCAL:STAT OFF,{ref}")
                if function == "VOLT:DC" or continuity:
                    self._write(f"ROUT:CHAN:DEL:AUTO OFF,{ref};:ROUT:CHAN:DEL 0,{ref}")
                else:
                    self._write(f"ROUT:CHAN:DEL:AUTO ON,{ref}")
                settings = self.settings(function, channel)
                settings = self._verify_options(
                    settings, range_value, nplc, autozero, high_impedance, ac_band, gate
                )
                actual[channel] = replace(settings, function=requested_function, temperature_sensor=sensor)
            self._write("ROUT:SCAN (@" + ",".join(map(str, channels)) + ")")
            self._write("FORM:READ:ALAR OFF;:FORM:READ:UNIT OFF")
            if streaming:
                self._write("FORM:READ:TIME ON;:FORM:READ:TIME:TYPE REL;:FORM:READ:CHAN ON")
                depths = (state.aperture_seconds for state in actual.values())
                fast = continuity or any(depth is not None and 0 < depth <= 0.0041 for depth in depths)
                min_interval = 0.016 if fast else 0
                if isinstance(self._link, SerialLink):
                    # Leave headroom for timestamp, channel, command and framing bytes.
                    min_interval = max(min_interval, 600 * len(channels) / self._link.port.baudrate)
                interval = max(interval_s or 0, min_interval)
                self._write(f"TRIG:SOUR TIM;:TRIG:TIM {interval:.3f};:TRIG:COUN INF")
                self.scan_interval_s = self._number("TRIG:TIM?")
            else:
                self._write("FORM:READ:TIME OFF;:FORM:READ:CHAN OFF;:TRIG:SOUR IMM;:TRIG:COUN 1")
            self._errors()
            self._timeout = max(self._reading_timeout(settings) for settings in actual.values())
            if streaming:
                self._scan_channels = channels
                self._scan_poll_s = self._poll_delay(actual)
                self._scan_paused = False
                self._last_scan_time = -1.0
                self._scan_sample_budget = self.scan_interval_s + sum(
                    self._reading_timeout(settings) for settings in actual.values()
                )
                self.scan_started = time.monotonic()
                self._scan_deadline = self.scan_started + self._scan_sample_budget
                self._write("INIT")
            return actual
        except Exception as exc:
            try:
                self.stop()
            except InstrumentError as restore_error:
                raise InstrumentError(f"{exc}. {restore_error}") from exc
            raise

    def _poll_delay(self, actual):
        # TEMP has NPLC but no aperture readback. Avoid flooding the XE's
        # USB-to-UART bridge with empty queries during a slow conversion.
        if not self.via_xe_usb or not self._line_hz:
            return 0.02
        integration = min((state.nplc or 0) / self._line_hz for state in actual.values())
        return min(0.2, max(0.02, integration / 10))

    def _scan_query_timeout(self, default):
        # One outstanding transaction only. Aborting a USBTMC read on the
        # XE can interrupt the underlying HP scan and invalidate its replies.
        return max(default, self._timeout) if self.via_xe_usb else default

    def read_batch(self, cancel=None, max_count=128):
        """Read and remove the oldest available scan rows as (channel, value, seconds)."""
        if not self._scan_channels:
            raise InstrumentError("Start a 34970A scan before requesting a batch.")
        if type(max_count) is not int or not 1 <= max_count <= 128:
            raise InstrumentError("Batch size must be an integer from 1 through 128.")
        if cancel is not None and cancel.is_set():
            raise ReadCancelled("Acquisition stopped.")
        if self._scan_paused:
            return []
        available = self._buffer_count(self._scan_query_timeout(2.5))
        if not available:
            if time.monotonic() > self._scan_deadline:
                raise InstrumentError("The 34970A produced no new reading within the scan interval.")
            if cancel is not None:
                cancel.wait(self._scan_poll_s)
            else:
                time.sleep(self._scan_poll_s)
            return []
        if available >= 48000:
            raise InstrumentError(
                "The 34970A buffer is nearing capacity. Stop and save the remaining readings."
            )
        rows = self._read_scan_rows(min(available, max_count))
        if rows:
            self._scan_deadline = time.monotonic() + self._scan_sample_budget
        return rows

    def _read_scan_rows(self, count):
        reply = self._block(self._query(f"R? {count}", timeout=self._scan_query_timeout(5)))
        fields = reply.split(",") if reply else []
        if len(fields) % 3 or len(fields) > count * 3:
            raise InstrumentError("The instrument returned an invalid scan record.")
        rows = []
        for index in range(0, len(fields), 3):
            try:
                value, stamp, channel = map(float, fields[index : index + 3])
            except ValueError as exc:
                raise InstrumentError("The instrument returned a non-numeric scan field.") from exc
            if (
                not math.isfinite(value)
                or not math.isfinite(stamp)
                or stamp < 0
                or stamp < self._last_scan_time
                or channel not in self._scan_channels
            ):
                raise InstrumentError("Invalid channel, measurement or nonmonotonic timestamp in the scan.")
            rows.append((int(channel), value, stamp))
            self._last_scan_time = stamp
        return rows

    def read(self, cancel=None):
        """Return one value in its base unit. Finish an in-flight reply before stopping."""
        if self._settings is None:
            raise InstrumentError("Configure a measurement before starting acquisition.")
        if cancel is not None and cancel.is_set():
            raise ReadCancelled("Acquisition stopped.")
        reply = self._query("READ?", self._timeout)
        try:
            value = float(reply)
        except ValueError as exc:
            raise InstrumentError(f"Expected a single numeric reading, received {reply!r}.") from exc
        if not math.isfinite(value):
            raise InstrumentError(f"Nonfinite reading {reply!r}.")
        if self.model == "34410A":
            self._last_single_reading = value
        if cancel is not None and cancel.is_set():
            raise ReadCancelled("Acquisition stopped.")
        if abs(value) >= 9e36:
            raise OverloadError("Instrument overload.")
        return value

    def release_single_copy(self):
        """Remove only the volatile duplicate of our own last completed READ?."""
        value, self._last_single_reading = self._last_single_reading, None
        if value is None or self._unsynchronized or self._buffer_count() != 1:
            return
        if self._number("FETC?") == value:
            self._query("R? 1")

    def pause_scan(self):
        """Stop the current sweep sequence and drain its data, keeping the scan configured."""
        if not self._scan_channels:
            raise InstrumentError("Start a 34970A scan before pausing it.")
        if self._scan_paused:
            return []
        if self._unsynchronized:
            if self.via_xe_usb:
                raise InstrumentError(
                    "Could not retrieve pending scan readings. The 34970XE may still show USBTMC. "
                    "Save this series before reconnecting."
                )
            raise InstrumentError(
                "The instrument disconnected before pending scan readings could be retrieved."
            )
        rows = []
        try:
            self._write("ABOR")
            deadline = time.monotonic() + self._timeout
            timeout = self._scan_query_timeout(2.5)
            while int(self._number("STAT:OPER:COND?", timeout)) & 16:
                if time.monotonic() >= deadline:
                    raise InstrumentError("The 34970A scan did not stop in time.")
                time.sleep(0.05)
            remaining = self._buffer_count(timeout)
            while remaining:
                batch = self._read_scan_rows(min(remaining, 128))
                if not batch:
                    raise InstrumentError(
                        "The 34970A reported buffered readings but returned an empty batch."
                    )
                rows.extend(batch)
                remaining -= len(batch)
        except InstrumentError as exc:
            if rows:
                raise ScanCleanupError(str(exc), rows) from exc
            raise
        self._scan_paused = True
        return rows

    def resume_scan(self):
        """Begin a new sweep sequence using the retained scan settings."""
        if not self._scan_channels:
            raise InstrumentError("Start a 34970A scan before resuming it.")
        if not self._scan_paused:
            return
        self.scan_started = time.monotonic()
        self._write("INIT")
        # The instrument gives each INIT its own timestamp origin.
        self._last_scan_time = -1.0
        self._scan_deadline = time.monotonic() + self._scan_sample_budget
        self._scan_paused = False

    def stop_scan(self):
        """Stop the scan, return its final buffered readings, and restore settings."""
        rows = []
        try:
            if self._scan_channels:
                try:
                    rows = self.pause_scan()
                except InstrumentError:
                    if self._unsynchronized:
                        self._scan_channels = ()
                        self._scan_paused = False
                    raise
                self._scan_channels = ()
                self._scan_paused = False
            self._restore_settings()
        except InstrumentError as exc:
            if rows:
                raise ScanCleanupError(str(exc), rows) from exc
            raise
        return rows

    def stop(self):
        """Restore the settings saved before acquisition and return any scan tail."""
        try:
            return self.stop_scan()
        finally:
            if self._upper_display_state is not None:
                self._restore_upper_display()

    def prepare_display(self):
        """Blank the 34401A for the connection, across pauses and reconfiguration."""
        if self.model != "34401A" or not (self._serial_link or gpib_instrument(self.resource)):
            return
        enabled = self._number("DISP?", timeout=6)
        text = self._query("DISP:TEXT?", timeout=6)
        if (
            enabled not in (0, 1)
            or not text.isascii()
            or not text.isprintable()
            or not re.fullmatch(r'"(?:[^"]|"")*"', text)
        ):
            raise InstrumentError("Unexpected 34401A display configuration.")
        if not enabled and text == '""':
            return
        self._connection_display = bool(enabled), text
        # A custom message overrides DISP OFF on this model.
        if text != '""':
            self._write("DISP:TEXT:CLE")
        if enabled:
            self._write("DISP OFF")
        if self._number("DISP?", timeout=6) != 0:
            raise InstrumentError("The 34401A did not turn off its display.")

    def _restore_connection_display(self):
        if self._connection_display is None:
            return
        if self._unsynchronized:
            raise InstrumentError(
                "Lost communication. To enable the 34401A display, use Local, then SYS MENU > DISPLAY > ON."
            )
        enabled, text = self._connection_display
        if enabled:
            self._write("DISP ON")
        if text != '""':
            self._write("DISP:TEXT " + text)
        if self._number("DISP?", timeout=6) != enabled:
            raise InstrumentError("Could not restore the 34401A display.")
        self._connection_display = None

    def show_upper_reading(self, text):
        """Display a formatted reading on the first line of the 34410A."""
        if self.model != "34410A":
            return
        if not text or not text.isascii() or not text.isprintable():
            raise InstrumentError("The 34410A readout requires printable ASCII text.")
        if self._upper_display_state is None:
            old_text = self._query("DISP:TEXT?")
            enabled = self._number("DISP:WIND1:STAT?")
            if enabled not in (0, 1) or not re.fullmatch(r'"(?:[^"\r\n]|"")*"', old_text):
                raise InstrumentError("Unexpected 34410A upper display configuration.")
            self._errors()
            self._upper_display_state = old_text, bool(enabled)
            if not enabled:
                self._write("DISP:WIND1:STAT ON")
        self._write('DISP:TEXT "' + text.replace('"', '""') + '"')
        self._errors()

    def _restore_upper_display(self):
        old_text, was_enabled = self._upper_display_state
        command = "DISP:TEXT:CLE" if old_text == '""' else "DISP:TEXT " + old_text
        for attempt in range(2):
            try:
                self._write(command)
                if not was_enabled:
                    self._write("DISP:WIND1:STAT OFF")
                self._errors()
            except InstrumentError as exc:
                if attempt or self._unsynchronized:
                    raise InstrumentError(f"Unable to restore the 34410A upper display: {exc}") from exc
            else:
                self._upper_display_state = None
                return

    def _restore_settings(self):
        self._settings = None
        if not self._restore:
            return
        commands, self._restore = self._restore, []
        if self._unsynchronized:
            raise InstrumentError("The connection lost synchronization before settings could be restored.")
        try:
            for command in commands:
                self._write(command)
            for slot, previous in self._scan_relays.items():
                actual = self._relay_states(slot)
                for was_open in (True, False):
                    changed = [
                        str(channel)
                        for channel, opened in previous.items()
                        if opened == was_open and actual[channel] != opened
                    ]
                    if changed:
                        action = "OPEN" if was_open else "CLOS"
                        self._write(f"ROUT:{action} (@{','.join(changed)})")
            self._scan_relays = {}
            self._errors()
        except InstrumentError as exc:
            raise InstrumentError(f"Original settings could not be fully restored: {exc}") from exc

    def close(self):
        if self._closed:
            return
        try:
            try:
                self.stop()
            finally:
                self._restore_connection_display()
        finally:
            try:
                # Closing a VISA handle alone leaves the XE panel in remote mode.
                if (self._serial_link or self.via_xe_usb) and not self._unsynchronized:
                    self._write("SYST:LOC")
            finally:
                self._closed = True
                self._link.close()

"""Own the instrument and its CSV on one thread. UI exchanges plain events."""

import json
import time
from contextlib import nullcontext
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from queue import Queue
from threading import Event, Thread
from uuid import uuid4

from dmm_monitor.gpib_batch import GpibBatch
from dmm_monitor.instrument_info import probe_information, read_information
from dmm_monitor.instruments import (
    FUNCTIONS,
    MODELS,
    InstrumentError,
    OverloadError,
    ReadCancelled,
    ScanCleanupError,
    connect,
)
from dmm_monitor.readout import format_upper_reading
from dmm_monitor.self_test import run_self_test
from dmm_monitor.session_data import CsvRecorder, Sample, recording_path
from dmm_monitor.timed_acquisition import TimedAcquisition

_INFORMATION = object()
_SELF_TEST = object()


def _failure_messages(error):
    """Keep the original SCPI error when nested restoration also fails."""
    messages = []
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        message = str(error) or type(error).__name__
        if not any(message in existing for existing in messages):
            messages.append(message)
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    return list(reversed(messages))


class Link(Thread):
    def __init__(self, selection, directory):
        super().__init__(name="DMM acquisition", daemon=False)
        self.selection = selection
        self.directory = Path(directory)
        self.requests = Queue()
        self.events = Queue()
        self.cancel = Event()
        self.closing = Event()
        self.pause_requested = Event()
        self._probe_only = False

    def request_information(self):
        self.requests.put(_INFORMATION)

    def request_self_test(self, identity):
        self.requests.put((_SELF_TEST, identity))

    def start_probe(self):
        self._probe_only = True
        self.start()

    def begin(self, config, *, paused=False):
        self.cancel.clear()
        if paused:
            self.pause_requested.set()
        else:
            self.pause_requested.clear()
        self.requests.put(config)

    def disconnect(self):
        self.closing.set()
        self.cancel.set()
        self.requests.put(None)

    def run(self):
        if self._probe_only:
            self.events.put(("information", probe_information(self.selection)))
            return
        meter = None
        failures = []
        try:
            meter = connect(
                self.selection["resource"], self.selection.get("model"), self.selection.get("serial_settings")
            )
            channels = {}
            if MODELS[meter.model].has_channels:
                for function in MODELS[meter.model].ranges:
                    channels[function] = list(meter.channels(function))
            initial = {}
            if not channels:
                initial = asdict(meter.settings())
            self.events.put(("connected", (meter.identity, meter.model, channels, initial)))
            while not self.closing.is_set():
                config = self.requests.get()
                if config is None or self.closing.is_set():
                    break
                if config is _INFORMATION:
                    self.events.put(("information", read_information(meter, ready=True)))
                    continue
                if isinstance(config, tuple) and config[0] is _SELF_TEST:
                    self.events.put(("self_test", run_self_test(meter, config[1])))
                    continue
                self.acquire(meter, config)
        except Exception as error:
            failures = _failure_messages(error)
            self.events.put(("error", " | ".join(failures)))
        finally:
            if meter is not None:
                try:
                    meter.close()
                except Exception as error:
                    for message in _failure_messages(error):
                        if message not in failures:
                            failures.append(message)
                    self.events.put(("error", " | ".join(failures)))
            self.events.put(("disconnected", None))

    def acquire(self, meter, config):
        try:
            self._record(meter, config)
        finally:
            try:
                if meter.model == "34410A":
                    meter.release_single_copy()
            finally:
                meter.stop()
        self.events.put(("stopped", None))

    def _record(self, meter, config):
        options = {
            k: config.get(k) for k in ("function", "range_value", "nplc", "autozero", "high_impedance")
        }
        options.update(config.get("extra", {}))
        function = options["function"]
        channels = config.get("channels", [])
        limit = int(config.get("count", 0))
        pause = float(config.get("pause", 0))
        scanner = MODELS[meter.model].has_channels
        hardware_timed = (
            meter.model == "34410A"
            and function == "VOLT:DC"
            and not pause
            and options["nplc"] is not None
            and options["nplc"] <= 1
            and limit != 1
        )
        if meter.model == "34410A":
            if int(meter._number("STAT:OPER:COND?")) & (1 | 16 | 32):
                raise InstrumentError(
                    "The 34410A is busy. Finish the current operation before starting another run."
                )
            stored = meter._buffer_count()
            if stored:
                raise InstrumentError(
                    f"Readings in 34410A memory: {stored}. "
                    "Save the readings and clear instrument memory before starting."
                )
        session_id = uuid4().hex
        destination = recording_path(self.directory, meter.model, datetime.now().astimezone(), session_id)
        path = destination if config.get("record_csv", True) else None
        if path:
            self.directory.mkdir(parents=True, exist_ok=True)
        if scanner:
            # The XE panel continuously leaves local readings in HP memory.
            # Preserve them before INIT even if the new run is display-only.
            backup = destination.with_suffix(".before-scan.txt") if path or meter.via_xe_usb else None
            settings = meter.configure_scan(
                channels=channels,
                interval_s=pause or None,
                backup_path=backup,
                **options,
            )
        else:
            settings = {None: meter.configure(**options)}
        timer = TimedAcquisition(meter) if hardware_timed else None
        batch = None if scanner else GpibBatch.prepare(meter, settings[None], limit, pause)
        timing = {}
        if batch:
            timing = dict(timestamp_source="read_batch_estimated", batch_size=batch.size, trigger_delay_s=0.0)
        with CsvRecorder(path, session_id=session_id) if path else nullcontext() as output:
            if output:
                details = {
                    "session_id": session_id,
                    "identity": meter.identity,
                    "resource": self.selection["resource"],
                    "requested": config,
                    "settings": {str(ch or ""): asdict(st) for ch, st in settings.items()},
                    "timestamp_source": "packet_received" if scanner or timer else "read_requested",
                }
                if scanner:
                    details["scan_interval_s"] = meter.scan_interval_s
                if timer:
                    details["sample_timer_s"] = timer.period
                details.update(timing)
                with path.with_suffix(".json").open("x", encoding="utf-8") as meta:
                    json.dump(details, meta, indent=2, ensure_ascii=False)
            event = (path, session_id, settings, dict(config))
            self.events.put(("started", (*event, timing) if timing else event))
            received = 0
            # Anchor scanner timestamps to INIT, before opening the CSV and metadata.
            started = (meter.scan_started if scanner else None) or time.monotonic()
            scan_epoch = 0.0
            auto_rearm = False
            paused = False
            unit = FUNCTIONS[function].unit
            upper_sample = None
            next_display_at = 0.0

            def update_upper(force=False):
                nonlocal upper_sample, next_display_at
                if upper_sample is None or (not force and time.monotonic() < next_display_at):
                    return
                reading = None if upper_sample.overload else upper_sample.value
                nominal_range = None if function in ("FREQ", "PER") else settings[None].range_value
                meter.show_upper_reading(format_upper_reading(reading, unit, nominal_range))
                upper_sample = None
                next_display_at = time.monotonic() + 0.2

            def save(chunk, request_time=None, step=0.0):
                nonlocal upper_sample
                if not chunk:
                    return 0
                new = []
                at, stamp = request_time or (time.monotonic(), datetime.now().astimezone())
                for index, (channel, value, instrument_time) in enumerate(chunk):
                    offset = index * step
                    state = settings[channel]
                    current_range = state.range_value
                    range_unit = "V" if function in ("FREQ", "PER") else unit
                    label = "AUTO" if current_range is None else f"{current_range:g} {range_unit}"
                    sample = Sample(
                        stamp + timedelta(seconds=offset) if offset else stamp,
                        value,
                        meter.model,
                        function,
                        label,
                        unit,
                        str(channel) if channel is not None else "",
                        session_id,
                        overload=value is None,
                        instrument_time=instrument_time,
                        elapsed_s=at - started + offset,
                        scan_epoch_s=scan_epoch,
                        nplc=state.nplc,
                        autozero=state.autozero,
                        auto_rearm=auto_rearm if timer and instrument_time == 0 else None,
                    )
                    new.append(sample)
                if new:
                    if output:
                        output.append_many(new)
                    self.events.put(("samples", new))
                    if meter.model == "34410A":
                        upper_sample = new[-1]
                        update_upper()
                return len(new)

            try:
                while not self.cancel.is_set() and (not limit or received < limit):
                    if self.pause_requested.is_set():
                        if not paused:
                            update_upper(force=True)
                            if scanner:
                                remaining = max(0, limit - received) if limit else None
                                try:
                                    tail = meter.pause_scan()
                                except ScanCleanupError as error:
                                    received += save(error.readings[:remaining])
                                    raise
                                received += save(tail[:remaining])
                            if timer:
                                for chunk in timer.stop():
                                    received += save(chunk)
                            paused = True
                            self.events.put(("acquisition_hold", True))
                        self.cancel.wait(0.05)
                        continue
                    resumed = paused
                    if paused:
                        now = time.monotonic()
                        if scanner:
                            meter.resume_scan()
                            scan_epoch = (meter.scan_started or now) - started
                        else:
                            scan_epoch = now - started
                        paused = False
                        self.events.put(("acquisition_hold", False))
                    request_time = None
                    step = 0.0
                    if scanner:
                        chunk = meter.read_batch(
                            cancel=self.cancel, max_count=min(64, limit - received) if limit else 64
                        )
                    elif timer:
                        if not timer.active:
                            timer.start(limit - received if limit else None)
                            scan_epoch = timer.started - started
                            auto_rearm = received > 0 and not resumed
                        chunk = timer.read_batch(self.cancel)
                    elif batch:
                        if limit:
                            batch.set_size(min(batch.size, limit - received))
                        if self.cancel.is_set() or self.pause_requested.is_set():
                            continue
                        request_time = time.monotonic(), datetime.now().astimezone()
                        chunk = batch.read()
                        # The 34401A has no per-reading clock. Distribute this
                        # reply over its host request interval, excluding gaps
                        # between requests. Finish an in-flight batch on stop.
                        step = (time.monotonic() - request_time[0]) / len(chunk)
                    else:
                        # READ? blocks for the integration and autozero. Use its
                        # start to match the scanner's start-of-conversion times.
                        request_time = time.monotonic(), datetime.now().astimezone()
                        try:
                            value = meter.read(self.cancel)
                        except OverloadError:
                            value = None
                        chunk = [(None, value, None)]
                    received += save(chunk, request_time, step)
                    if limit and received >= limit:
                        update_upper(force=True)
                        break
                    if pause and not scanner:
                        end = time.monotonic() + pause
                        while not self.cancel.is_set() and not self.pause_requested.is_set():
                            remaining = end - time.monotonic()
                            if remaining <= 0:
                                break
                            self.cancel.wait(min(remaining, 0.1))
                            update_upper()
            except ReadCancelled:
                pass
            finally:
                if timer:
                    for chunk in timer.stop():
                        save(chunk)
                if scanner:
                    remaining = max(0, limit - received) if limit else None
                    try:
                        tail = meter.stop_scan()
                    except ScanCleanupError as error:
                        save(error.readings[:remaining])
                        raise
                    save(tail[:remaining])

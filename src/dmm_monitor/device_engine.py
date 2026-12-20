"""Per-instrument state machine. Only the acquisition worker touches the instrument."""

import time
from dataclasses import asdict
from pathlib import Path
from queue import Empty

from PySide6.QtCore import QObject, QTimer, Signal

from dmm_monitor.acquisition import Link
from dmm_monitor.desktop_settings import desktop_settings, recordings_directory
from dmm_monitor.device_profiles import (
    MAIN_DEVICE,
    connection_options,
    load_connection,
    save_connection,
    serial_number,
)
from dmm_monitor.instruments import MODELS
from dmm_monitor.local_api import ApiError
from dmm_monitor.measurement_preferences import MeasurementPreferences
from dmm_monitor.session_data import Session


class Engine(QObject):
    shutdown_complete = Signal()

    def __init__(self, preferences=None, *, link_factory=None, hub=None, device_id=MAIN_DEVICE):
        super().__init__()
        self.hub = hub
        self.device_id = device_id
        self.preferences = preferences if preferences is not None else desktop_settings()
        self.measurements = MeasurementPreferences(self.preferences)
        self.directory = Path(self.preferences.value("directory", str(recordings_directory())))
        self.link_factory = link_factory or Link
        self.link = None
        self.phase = "offline"
        self.identity = ""
        self.last_link_error = None
        self.model = self.measurements.last_model() or "34410A"
        self.ports = self.measurements.known_ports(self.model)
        self.current = self.measurements.restore(self.model, ports=self.ports)
        self.selection = {}
        self.session = Session()
        self.series = None
        self.is_live_series = False
        self.awaiting_new_series = False
        self.source = None
        self.config = {}
        self.actual = {}
        self.pending_config = None
        self.held = False
        self.want_close = False
        self.timer = QTimer(self)
        self.timer.setInterval(30)
        self.timer.timeout.connect(self.tick)

    @property
    def visible_series(self):
        return None if self.awaiting_new_series or self.phase in ("connecting", "starting") else self.series

    def saved_connection(self):
        return load_connection(self.preferences)

    def connect_selection(self, selection):
        if self.link is not None or self.want_close:
            raise ApiError(409, "The engine is already connected or is closing.")
        selection = connection_options(selection)
        if self.hub:
            self.hub.check_resource(self.device_id, selection["resource"])
            owner = self.hub.identity_owner(selection["model"], selection.get("identity", ""), self.device_id)
            if owner:
                raise ApiError(
                    409, f"This instrument is already connected as {self.hub.summary(owner)['label']}."
                )
        try:
            worker = self.link_factory(selection, self.directory)
            worker.start()
        except Exception as exc:
            self.last_link_error = str(exc)
            raise ApiError(503, "The acquisition worker could not start.") from exc
        self.link = worker
        self.selection = selection
        save_connection(self.preferences, selection)
        if selection["model"] is not None:
            self.model = selection["model"]
            self.ports = self.measurements.known_ports(self.model)
            self.current = self.measurements.restore(self.model, ports=self.ports)
        self.identity = ""
        self.last_link_error = None
        self.phase = "connecting"
        self.awaiting_new_series = True
        self.timer.start()

    def apply_configuration(self, config, *, model=None):
        model = model or self.model
        if model not in MODELS or (self.link and model != self.model):
            raise ApiError(400, "Invalid model for this configuration.")
        if self.phase == "offline":
            if model != self.model:
                save_connection(
                    self.preferences,
                    {"model": model, "resource": self.preferences.value("link/resource", "")},
                )
            self.model = model
            self.ports = self.measurements.known_ports(model)
            self.measurements.remember(model, config)
            self.current = self.measurements.restore(model, ports=self.ports)
            return
        if MODELS[model].has_channels:
            channels = config.get("channels")
            available = (self.ports or {}).get(config.get("function"), ())
            if not channels or any(ch not in available for ch in channels):
                raise ApiError(409, "Select a channel that supports this function on the installed module.")
        if self.phase == "running":
            self.pending_config = dict(config)
            self._cancel_run()
        elif self.phase == "ready":
            self.start_series(config)
        else:
            raise ApiError(409, "The instrument is busy.")

    def start(self):
        self._require_ready()
        self.apply_configuration(self.current)

    def _require_ready(self):
        if self.phase != "ready" or self.link is None or self.want_close:
            raise ApiError(409, "The instrument is not ready.")

    def start_series(self, config, *, paused=False):
        self._require_ready()
        self.preferences.sync()
        self.directory = Path(self.preferences.value("directory", str(self.directory)))
        self.link.directory = self.directory
        # Commit the request only on "started", after configuration and opening
        # any output file succeeded. Keep the previous series available on failure.
        try:
            self.link.begin(dict(config), paused=paused)
        except (OSError, RuntimeError) as exc:
            self.last_link_error = str(exc)
            self.disconnect()
            return
        self.pending_config = dict(config)
        self.last_link_error = None
        self.phase = "starting"
        self.awaiting_new_series = True

    def _cancel_run(self):
        self.phase = "stopping"
        self.link.cancel.set()

    def stop(self):
        if self.link and self.phase in ("starting", "running", "stopping"):
            self.pending_config = None
            self._cancel_run()

    def hold(self, enabled):
        if self.link is None or self.phase not in ("starting", "running"):
            raise ApiError(409, "There is no active acquisition.")
        if enabled:
            self.link.pause_requested.set()
        else:
            self.link.pause_requested.clear()

    def disconnect(self):
        if self.link is not None and self.phase != "disconnecting":
            self.pending_config = None
            self.phase = "disconnecting"
            self.link.disconnect()

    def tick(self):
        link = self.link
        deadline = time.monotonic() + 0.02
        while link is not None and self.link is link and time.monotonic() < deadline:
            try:
                name, data = link.events.get_nowait()
            except Empty:
                break
            self.receive(name, data)

    def receive(self, name, data):
        if name == "connected":
            if self.phase != "connecting" or self.want_close:
                return
            self.identity, self.model, self.ports, initial = data
            expected = serial_number(self.selection.get("identity", ""))
            if expected and expected != serial_number(self.identity):
                self.last_link_error = (
                    "The instrument serial number changed. Edit the connection and test it again."
                )
                self.disconnect()
                return
            if self.hub:
                other = self.hub.identity_owner(self.model, self.identity, self.device_id)
                if other is not None:
                    self.last_link_error = f"This physical instrument is already connected as {other}."
                    self.disconnect()
                    return
            self.measurements.set_last_model(self.model, self.ports)
            self.current = self.measurements.restore(self.model, initial, self.ports)
            self.phase = "ready"
            if not MODELS[self.model].has_channels or self.current.get("channels"):
                self.start_series(self.current)
            else:
                self.awaiting_new_series = False
        elif name == "started":
            self.source, sid, actual, config, *timing = data
            self.session = Session(sid, metadata=timing[0] if timing else None)
            self.is_live_series = True
            self.awaiting_new_series = False
            self.series = None
            self.held = False
            self.pending_config = None
            self.config = dict(config)
            self.current = dict(config)
            self.actual = {str(ch or ""): asdict(state) for ch, state in actual.items()}
            self.measurements.remember(self.model, config, self.ports)
            if self.source is not None:
                self.preferences.setValue("lastFile", str(self.source))
                self.preferences.sync()
            if self.phase != "disconnecting":
                self.phase = "stopping" if self.link.cancel.is_set() else "running"
        elif name == "samples":
            for row in data:
                sample = self.session.append(row)
                if self.series is None:
                    self.series = sample.key
        elif name == "acquisition_hold":
            self.held = data
        elif name == "stopped":
            self.held = False
            if self.phase != "disconnecting":
                self.awaiting_new_series = False
                restart = self.phase == "stopping" and self.pending_config is not None and not self.want_close
                config, self.pending_config = self.pending_config, None
                self.phase = "ready"
                if restart:
                    self.start_series(config, paused=self.link.pause_requested.is_set())
                else:
                    self.link.pause_requested.clear()
        elif name == "error":
            self.last_link_error = str(data)
            self.pending_config = None
            # The worker is closing the instrument. Reject further changes
            # until it has released the transport and reported "disconnected".
            if self.link is not None:
                self.phase = "disconnecting"
        elif name == "disconnected":
            self.timer.stop()
            self.phase = "offline"
            self.link = None
            self.held = False
            self.awaiting_new_series = False
            self.pending_config = None
            self.ports = self.measurements.known_ports(self.model)
            self.current = self.measurements.restore(self.model, ports=self.ports)
            if self.want_close:
                self.shutdown_complete.emit()

    def close(self):
        if self.want_close:
            return
        self.want_close = True
        if self.link is not None:
            self.disconnect()
        else:
            QTimer.singleShot(0, self.shutdown_complete.emit)

    def finish_shutdown(self):
        """Restore the instrument even if Qt quits before the worker's final event."""
        self.want_close = True
        self.timer.stop()
        if self.link is not None:
            self.disconnect()
            self.link.join()
            while self.link is not None:
                try:
                    name, data = self.link.events.get_nowait()
                except Empty:
                    break
                self.receive(name, data)

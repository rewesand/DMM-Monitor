"""Desktop controller. All device state is owned by this application."""

from dataclasses import asdict, is_dataclass
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QInputDialog,
    QMainWindow,
    QMessageBox,
)

from dmm_monitor.axis_controls import AxisControls
from dmm_monitor.device_profiles import MAIN_DEVICE, DevicePreferences
from dmm_monitor.device_view import DeviceView, use_selected_device
from dmm_monitor.dialogs import ConnectionDialog
from dmm_monitor.information_dialog import InformationDialog
from dmm_monitor.instrument_dock import InstrumentDock, InstrumentItem
from dmm_monitor.local_api import ApiError
from dmm_monitor.measurement_controls import control_values
from dmm_monitor.measurement_preferences import MeasurementPreferences
from dmm_monitor.measurement_window import CONTROL_KEYS, MODES, MeasurementWindow, compact_mode
from dmm_monitor.panel_controls import DEVICE_COLORS, device_color
from dmm_monitor.registry import EngineHub
from dmm_monitor.residuals import OverviewAnalysis, StatisticsSource, apply_guide
from dmm_monitor.self_test_dialog import SelfTestDialog
from dmm_monitor.trace_signals import LAYOUTS, TraceBoard
from dmm_monitor.trace_workspace import TraceWorkspace


@use_selected_device
class EngineMonitor(AxisControls, MeasurementWindow):
    def __init__(self, path=None, preferences=None, *, hub: EngineHub):
        self.active_id = MAIN_DEVICE
        self.selected_device = DeviceView()
        self.devices = {MAIN_DEVICE: self.selected_device}
        self.hub = hub
        self.axes = None
        self._roster_key = None
        self._disposed = False
        self.tray = None
        self._show_empty_primary = False
        self._color_preferences = {}
        self._visible_colors = {}
        self._labels = {}
        self.rack = None
        self._restore_selection = None
        self.board = TraceBoard()
        self.overview_analysis = OverviewAnalysis()
        self._channel_names = {}
        super().__init__(path, preferences)
        self.color = self.preferences.value(
            "deviceColors/main", self.preferences.value("trace", DEVICE_COLORS[0])
        )
        self._color_preferences[MAIN_DEVICE] = self.preferences.value(
            "deviceColors/main", self.preferences.value("trace")
        )
        self.panel.device_color_changed.connect(self.set_device_color)
        add = QAction("Add instrument…", self)
        add.setShortcut(QKeySequence("Ctrl+Shift+L"))
        add.triggered.connect(self.add_instrument)
        self.addAction(add)
        self.rack = InstrumentDock(self)
        self.panel.rack = self.rack
        workspace = TraceWorkspace(renderer=self.panel.trace_renderer)
        self.panel.install_workspace(workspace)
        self.panel.overview_stats.guide_changed.connect(self.render)
        self.panel.trend_controls.interval.currentIndexChanged.connect(self.render)
        layout = self.preferences.value("channelLayout", "overview")
        self.board.mode = layout if layout in LAYOUTS else "overview"
        self.panel.layout_requested.connect(self.set_layout_mode)
        self.rack.signal_preset.connect(self._signal_preset)
        self.rack.channel_rename_requested.connect(self._rename_channel)
        self.rack.signal_toggled.connect(self._toggle_signal)
        workspace.focus_requested.connect(self._focus_signal)
        workspace.scale_requested.connect(self._signal_scale)
        workspace.offset_requested.connect(self._signal_offset)
        self.rack.color_requested.connect(self.panel.choose_device_color)
        self.rack.selected.connect(self.select_device)
        self.rack.action.connect(self._rack_action)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.rack)
        self.resizeDocks([self.rack], [385], Qt.Orientation.Horizontal)
        self.panel.setFocus()
        self.rack.visibilityChanged.connect(self.panel.set_instruments_open)
        self.rack.setVisible(self.preferences.value("showInstruments", True, type=bool))
        self._restore_selection = None if path else self.preferences.value("selectedDevice", MAIN_DEVICE)
        for shortcut, callback in (("Ctrl+I", self.toggle_instruments), ("Ctrl+M", self.configure)):
            action = QAction(self)
            action.setShortcut(QKeySequence(shortcut))
            action.triggered.connect(callback)
            self.addAction(action)
        self.dirty = True
        self.tick()

    def set_layout_mode(self, mode):
        if mode not in LAYOUTS:
            return
        self.board.mode = mode
        self.preferences.setValue("channelLayout", mode)
        self.set_chart("chart")
        self.render()

    def _channel_name(self, key):
        if key not in self._channel_names:
            device, channel = key
            pref = DevicePreferences(self.preferences, device)
            self._channel_names[key] = pref.value(f"channelLabels/{channel}", "")
        return self._channel_names[key]

    def _rename_channel(self, key):
        device, channel = key
        if key not in self.board.traces or not channel:
            return
        name, ok = QInputDialog.getText(
            self, f"Channel {channel}", "Channel name", text=self._channel_name(key)
        )
        if ok and key in self.board.traces:
            name = name.strip()[:48]
            self._channel_names[key] = name
            DevicePreferences(self.preferences, device).setValue(f"channelLabels/{channel}", name)
            self.render()

    def _toggle_signal(self, key):
        solo = bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ControlModifier)
        self.board.toggle(key, solo=solo)
        self.render()

    def _signal_preset(self, preset):
        self.board.select(preset, self.active_id)
        self.render()

    def _signal_scale(self, key, step):
        self.board.set_scale(key, step)
        self.render()

    def _signal_offset(self, key, offset):
        self.board.set_offset(key, offset)
        self.render()

    def _focus_signal(self, key):
        trace = self.board.traces.get(key)
        if trace is None or not trace.selected or key[0] not in self.devices:
            return
        self.board.focus = key
        view = self.devices[key[0]]
        if trace.series and trace.series in view.session.keys:
            view.series = trace.series
            view.rel = view.bases.get(trace.series)
        self.select_device(key[0])

    def show_series(self, key):
        super().show_series(key)
        self.board.focus = self.active_id, key.channel

    def toggle_instruments(self):
        self.rack.setVisible(self.rack.isHidden())
        self.panel.set_instruments_open(not self.rack.isHidden())
        self.dirty = True

    def _instrument_names(self, exclude=None):
        return [
            self._labels.get(key) or view.model
            for key, view in self.devices.items()
            if key != exclude and (view.selection.get("resource") or view.series or key != MAIN_DEVICE)
        ]

    def _edit_roster(self, key, session, action, **data):
        if not session or not self.instrument_commands_available:
            return
        self._dispatch(f"/v1/devices/{key}/{action}", {"session_id": session, **data})

    def _rack_action(self, action):
        key, session = self.active_id, self.engine_session
        if action in (*CONTROL_KEYS, "rel"):
            self.open_control(action)
        elif action == "record":
            if self.phase in ("ready", "running") and not self.configuring:
                self.apply_configuration(
                    dict(self.current, record_csv=self.phase == "ready" or self.source is None)
                )
        elif action == "close":
            self.toggle_instruments()
        elif action == "add":
            self.add_instrument()
        elif action == "information":
            node = self.hub.devices.get(key)
            if node and self.instrument_commands_available:
                dialog = InformationDialog(node, self._labels.get(key) or node.model, self)
                dialog.open()
        elif action == "self_test":
            node = self.hub.devices.get(key)
            if node and self.instrument_commands_available and node.can_self_test():
                dialog = SelfTestDialog(node, self._labels.get(key) or node.model, self)
                dialog.open()
        elif action == "rename":
            alias = self._labels.get(key, "")
            label, ok = QInputDialog.getText(
                self,
                "Rename instrument",
                "Display name (blank restores the model)",
                text=alias if alias != self.model else "",
            )
            if ok:
                self._edit_roster(key, session, "rename", label=label.strip())
        elif action in ("up", "down"):
            self._edit_roster(key, session, "move", direction=action)
        elif action == "remove":
            self._remove_instrument()
        elif action == "configure":
            self.configure()
        elif action == "hold":
            self.handle("hold")
        elif action == "start":
            if self.phase == "ready" and not self.configuring:
                self.apply_configuration(self.current)
        elif action == "stop":
            if self.phase == "running":
                self.stop()
        elif action == "edit":
            self._connection_dialog()
        elif action == "link":
            if self.link:
                self.disconnect_instrument()
            elif self.selection.get("resource"):
                self._command("connect")
            else:
                self._connection_dialog()

    def _refresh_rack(self, ids, frames):
        if not self.rack:
            return
        items = []
        for key in ids:
            view = self.devices[key]
            resource = view.selection.get("resource") or ""
            alias = self._labels.get(key, "")
            paused = view.connection_view.pause_requested.is_set()
            pending = view.configuring
            state = {
                "offline": "Offline",
                "ready": "Ready",
                "testing": "Self-Test in progress…",
                "connecting": "Connecting…",
                "starting": "Configuring…",
                "disconnecting": "Disconnecting…",
                "stopping": "Stopping…",
                "running": "Recording" if view.source else "Live",
            }[view.phase]
            if view.phase == "running" and (view.held or paused):
                state = "Paused" if view.held else "Pausing…"
            if pending:
                state = "Applying…"
            if view.last_link_error:
                state = "Error"
            frame = frames.get(key) or {}
            series = view.visible_series
            archive = series and not view.is_live_series
            if archive:
                state = "Archive"
                summary = "   ·   ".join(
                    filter(None, (compact_mode(MODES.get(series.mode, series.mode)), series.range_label))
                )
            else:
                config = view.current
                if view.actual and view.phase == "running":
                    actual = view.actual.get(series.channel if series else "") or next(
                        iter(view.actual.values())
                    )
                    config = {**actual, **{k: v for k, v in config.items() if v is not None}}
                values = control_values(view.model, config, view.ports)
                summary = "   ·   ".join(
                    filter(
                        lambda v: v and v != "—",
                        (compact_mode(values["function"]), values["range"], values["nplc"]),
                    )
                )
            if series and series.channel:
                summary += f"   ·   CH {series.channel}"
            items.append(
                InstrumentItem(
                    key,
                    alias if alias != view.model else "",
                    series.model if archive else view.model,
                    resource,
                    view.color,
                    state,
                    view.last_link_error or "",
                    view.phase,
                    paused,
                    key != MAIN_DEVICE or bool(resource),
                    view.phase in ("ready", "offline", "running"),
                    pending or not view.engine_session,
                    reading=frame.get("reading") or "",
                    unit=frame.get("reading_unit") or "",
                    summary=summary,
                    recording=view.phase == "running" and view.source is not None,
                    has_data=bool(series),
                    can_self_test=view.self_test_available,
                )
            )
        config = self.current
        mode = config.get("function", "")
        count = len(self.session.samples)
        csv = "CSV on" if config.get("record_csv") else "CSV off"
        detail = f"{MODES.get(mode, mode)}   ·   {csv}   ·   {count:,} readings".replace(",", " ")
        self.rack.refresh(
            tuple(items), self.active_id, online=self.instrument_commands_available, detail=detail
        )

    def start_connection(self):
        if not self.instrument_commands_available:
            return
        if not self.link and len(self.devices) == 1:
            self._connection_dialog()
            return
        entries = (
            [
                ("Measurement settings…", self.configure),
                ("Disconnect this instrument", self.disconnect_instrument),
            ]
            if self.link
            else [("Connect this instrument…", self._connection_dialog)]
        )
        entries.append(("Add instrument…   Ctrl+Shift+L", self.add_instrument))
        if MAIN_DEVICE not in self._row_ids():
            entries.append(("Connect primary instrument…", self._connect_primary))
        if not self.link and (self.active_id != MAIN_DEVICE or self.selection.get("resource")):
            entries.append(("Remove this instrument…", self._remove_instrument))
        self.menu(entries, self.model)

    def _connect_primary(self):
        self._show_empty_primary = True
        self.select_device(MAIN_DEVICE)
        self._connection_dialog()
        self._show_empty_primary = False
        self.dirty = True

    def _row_ids(self):
        main = self.devices[MAIN_DEVICE]
        if (
            len(self.devices) > 1
            and not self._show_empty_primary
            and main.phase == "offline"
            and not main.series
            and not main.selection.get("resource")
        ):
            return [key for key in self.devices if key != MAIN_DEVICE]
        return list(self.devices)

    def _connection_dialog(self):
        target = self.active_id, self.engine_session
        used = [v.selection.get("resource") for key, v in self.devices.items() if key != target[0]]
        editing = bool(self.selection.get("resource"))
        alias = self._labels.get(target[0], "")
        dialog = ConnectionDialog(
            [],
            self.selection or {"model": self.model},
            self,
            in_use=used,
            editing=editing,
            label=alias if editing and alias != self.model else "",
            existing_names=self._instrument_names(exclude=target[0]),
        )
        if dialog.exec() == QDialog.DialogCode.Accepted and target == (self.active_id, self.engine_session):
            self.connect_selection(dialog.result_config())

    def add_instrument(self):
        if not self.instrument_commands_available:
            return
        if len(self.devices) == 1 and not self.link and not self.selection.get("resource"):
            self._connection_dialog()
            return
        used = [v.selection.get("resource") for v in self.devices.values()]
        dialog = ConnectionDialog([], {}, self, in_use=used, existing_names=self._instrument_names())
        dialog.setWindowTitle("Add instrument")
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self.add_selection(dialog.result_config())

    def add_selection(self, selection):
        result = self._dispatch("/v1/devices", self._connection_data(selection))
        if result:
            self.select_device(result["device"]["id"])
            self._command("connect")

    def _remove_instrument(self):
        key, session = self.active_id, self.engine_session
        if self.link or not self.instrument_commands_available:
            return
        if (
            QMessageBox.question(
                self,
                "Remove instrument",
                "Remove this instrument and its in-memory readings? Files on disk will be kept.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        self._edit_roster(key, session, "clear" if key == MAIN_DEVICE else "remove")

    def select_device(self, key):
        if key not in self.devices:
            return
        self.panel.close_choices()
        self.active_id = key
        self.selected_device = self.devices[key]
        if self.visible_series:
            self.board.focus = key, self.visible_series.channel
        self._restore_selection = None
        self.render()

    def set_recording_directory(self, directory):
        self.directory = directory
        self.profile.setValue("directory", str(directory))
        self.profile.sync()

    def set_device_color(self, key, color):
        if key in self.devices:
            self.devices[key].color = color
            self._color_preferences[key] = color
            self.preferences.setValue(f"deviceColors/{key}", color)
            self.dirty = True

    def set_trace_color(self, color):
        self.set_device_color(self.active_id, color)

    def _roster(self, entries):
        keys = {item["id"] for item in entries}
        for key in list(self.devices):
            if key != MAIN_DEVICE and key not in keys:
                if key == self.active_id:
                    self.panel.close_choices()
                    self.active_id = MAIN_DEVICE
                    self.selected_device = self.devices[MAIN_DEVICE]
                self.devices.pop(key)
                self._labels.pop(key, None)
        for index, item in enumerate(entries):
            key = item["id"]
            self._labels[key] = item.get("label") or ""
            if key not in self.devices:
                pref = MeasurementPreferences(DevicePreferences(self.preferences, key))
                model = item.get("model") or "34410A"
                ports = pref.known_ports(model)
                view = DeviceView(
                    model=model,
                    measurements=pref,
                    ports=ports,
                    current=pref.restore(model, ports=ports),
                    color=self.preferences.value(f"deviceColors/{key}", device_color(index)),
                )
                self.devices[key] = view
                self._color_preferences[key] = self.preferences.value(f"deviceColors/{key}", None)
        self.devices = {entry["id"]: self.devices[entry["id"]] for entry in entries}
        if self._restore_selection in self.devices:
            self.active_id = self._restore_selection
            self.selected_device = self.devices[self.active_id]
        self._restore_selection = None
        self.dirty = True

    @property
    def instrument_commands_available(self):
        return not self._disposed and not self.hub.want_close

    @property
    def engine_available(self):
        return self.instrument_commands_available and self.engine_session is not None

    def _dispatch(self, path, data):
        if not self.instrument_commands_available:
            return None
        try:
            result = self.hub.dispatch("POST", path, data)
        except ApiError as exc:
            self.statusBar().showMessage(str(exc), 8000)
            return None
        self.tick()
        return result

    def _command(self, path, **data):
        if not self.engine_available:
            return None
        data["session_id"] = self.engine_session
        return self._dispatch(f"/v1/devices/{self.active_id}/{path}", data)

    @staticmethod
    def _connection_data(selection):
        config = dict(selection)
        if is_dataclass(config.get("serial_settings")):
            config["serial_settings"] = asdict(config["serial_settings"])
        return config

    def connect_selection(self, selection):
        self._command("connect", **self._connection_data(selection))

    def disconnect_instrument(self):
        self._command("disconnect")

    def control_context(self):
        if self.is_live_series or (
            self.series and self.phase == "offline" and self.selection.get("resource")
        ):
            return self.model, self.current, self.ports
        return super().control_context()

    def stop(self):
        self._command("stop")

    def configuration_editor(self, model):
        # A menu or modal dialog may remain open across many state polls. Bind
        # the edit to the session and configuration that the user actually saw.
        expected = {"model": self.model, "config": self.current}
        session = self.engine_session
        target = self.active_id

        def apply(config):
            if target != self.active_id:
                self.statusBar().showMessage("The selected instrument changed. Reopen its settings.")
                return
            self._submit_settings(model, config, expected, session)

        return apply

    def _submit_settings(self, model, config, expected, session):
        if session != self.engine_session:
            self.statusBar().showMessage("The measurement series changed. Reopen the settings and try again.")
            return
        if self._command("settings", model=model, config=config, expected=expected):
            if self.phase == "offline" and self.series and not self.is_live_series:
                self.offline_settings[self.model] = self.current
                self.render_controls()

    def apply_configuration(self, new, *, model=None):
        self.configuration_editor(model or self.model)(new)

    def choose_instrument_model(self, model):
        ports = self.measurements.known_ports(model)
        self.apply_configuration(self.measurements.restore(model, ports=ports), model=model)

    def handle(self, name):
        if name == "configure":
            self.configure()
            return
        if name == "instruments":
            self.toggle_instruments()
            return
        if name == "swap" and self.axes:
            self._swap_axes()
            return
        if name in ("x", "y") and self.axes:
            self._axis_menu(name)
            return
        if name == "save_xy":
            self._export_pairs()
            return
        if name == "tolerance":
            self._tolerance_menu()
            return
        if name == "hold":
            if self.phase == "running":
                self._command("hold", enabled=not self.connection_view.pause_requested.is_set())
            return
        super().handle(name)

    def _chart_base(self, ids):
        """Use the selected meter's units, or the first populated row when it is empty."""
        for key in (self.active_id, *ids):
            view = self.devices[key]
            if view.visible_series and view.session.series_len(view.visible_series):
                return key
        return None

    def _spectrum_sources(self):
        """Pin the primary FFT to its card. Include only eligible live comparisons."""
        base = self.selected_device
        series = base.visible_series
        if not series:
            return []
        ids = [self.active_id]
        if self.board.follow_active or base.phase != "running" or not base.is_live_series:
            return ids
        for key, view in self.devices.items():
            other = view.visible_series
            if (
                key != self.active_id
                and view.phase == "running"
                and view.is_live_series
                and other
                and other.unit == series.unit
                and (key, other.channel) not in self.board.hidden
            ):
                ids.append(key)
        return ids

    def spectrum_targets(self):
        return {
            key: (self.devices[key].session, self.devices[key].visible_series)
            for key in self._spectrum_sources()
        }

    def reset_displayed_spectra(self, targets):
        # Workers keep running while the confirmation dialog is open.
        for key, series in self.spectrum_targets().items():
            if targets.get(key) == series:
                self.devices[key].reset_spectrum()
        self.render()

    def tick(self):
        if self._disposed:
            return
        # The hub updates on the Qt thread. Share its session directly and keep
        # selection, scale, REL and spectrum independent for each display row.
        entries = self.hub.dispatch("GET", "/v1/devices", {})["devices"]
        signature = tuple((item["id"], item["label"], item["model"], item["resource"]) for item in entries)
        if signature != self._roster_key:
            if self.panel._choice_key in ("x", "y", "swap"):
                self.panel.close_choices()
            self._roster_key = signature
            self._roster(entries)
        for key, node in self.hub.devices.items():
            view = self.devices[key]
            if view.engine_session != node.session.session_id:
                if key == self.active_id:
                    self.panel.close_choices()
                if (
                    node.is_live_series
                    and not self.time_window_chosen
                    and not any(v is not view and v.visible_series for v in self.devices.values())
                ):
                    self.span = 60
            if node.last_link_error and node.last_link_error != view.last_link_error:
                self.statusBar().showMessage(f"{node.model} · {node.last_link_error}", 10000)
            if view.sync(node):
                self.dirty = True
                if key == self.active_id and view.phase == "ready" and view.awaiting_new_series:
                    self.statusBar().showMessage("Select an available channel to start measuring.", 10000)
        if self.tray and not self.isVisible():
            return
        if self.chart == "spectrum":
            for key in self._spectrum_sources():
                if self.devices[key].calculate_spectrum(
                    self.spectrum_span,
                    self.spectrum_pool,
                    lambda text: self.statusBar().showMessage(text, 5000),
                ):
                    self.dirty = True
        if self.dirty or self.overview_analysis.needs_refresh:
            self.render()

    def _render_statistics(self, frame, *, shared_left=None):
        """Use raw readings from the selected card, independently of plot coordinates."""
        series = self.visible_series
        channels = self.panel.showing_channels
        trace = self.board.traces.get((self.active_id, series.channel)) if channels and series else None
        table = self.panel.overview_stats
        controls = self.panel.trend_controls
        if (
            not series
            or not frame
            or (
                channels
                and (
                    trace is None
                    or trace.series != series
                    or (self.board.mode == "overview" and trace.offline)
                )
            )
        ):
            self.overview_analysis.clear()
            table.display(None)
            controls.hide()
            return
        controls.setVisible(channels)
        spectral = self.chart == "spectrum"
        span = self.spectrum_span if spectral else self.span
        if trace is not None:
            source = trace
        else:
            start = self.spectrum_start(series) if spectral else self.resets.get(series, 0)
            source = StatisticsSource(self.session, series, start, self.rel or 0, self.color)
        if trace is not None and trace.selected:
            left = self.board.limits[0]
            cutoff = left + trace.time_zero if left > 0 else None
            stats = source.session.window_stats(series, start_index=source.start, left_time=cutoff)
        elif shared_left is not None:
            stats = source.session.window_stats(series, start_index=source.start, left_time=shared_left)
        else:
            # Hidden signals, X–Y and Spectrum have no common time origin on screen.
            stats = source.session.window_stats(series, start_index=source.start, span=span)
        interval = controls.seconds(span, stats)
        stats, trend = self.overview_analysis.update(source, stats, span, interval, self.spectrum_pool)
        table.display(stats, source, trend, self.base_units, self.stat_digits, frame)
        if trace is None:
            return
        if not trace.selected:
            controls.status.setText("Signal hidden in Instruments")
            return
        noise = self.band_noise.get(series) if table.active == "ns" else None
        apply_guide(trace, table.active, stats, trend, table.noise_note, noise.value if noise else None)
        waiting = stats.count >= 2 and stats.duration_s and not trend.segments
        controls.status.setText("Calculating…" if waiting else "")

    def set_chart(self, mode):
        if mode != self.chart:
            self.overview_analysis.clear()
        super().set_chart(mode)

    def render(self):
        self.panel.trace_renderer.begin_frame(self.devices.values())
        rows, frames = [], {}
        ids = self._row_ids()
        if self.active_id not in ids:
            self.panel.close_choices()
            self.active_id = ids[0]
            self.selected_device = self.devices[self.active_id]
        if getattr(self, "_directory_device", None) != self.active_id:
            if not hasattr(self, "_initial_directory"):
                self._initial_directory = self.directory
            pref = DevicePreferences(self.preferences, self.active_id)
            self.directory = Path(pref.value("directory", str(self._initial_directory)))
            self._directory_device = self.active_id
        colors = {key: self._color_preferences.get(key) for key in ids}
        for key in ids:
            previous = self._visible_colors.get(key)
            if not colors[key] and previous and previous not in colors.values():
                colors[key] = previous
        for key in ids:
            if not colors[key]:
                index = 0
                while device_color(index) in colors.values():
                    index += 1
                colors[key] = device_color(index)
        # Keep trace identity across reorder, disconnect and the next launch.
        for key in ids:
            if not self._color_preferences.get(key) and self.devices[key].selection.get("resource"):
                self.set_device_color(key, colors[key])
        self._visible_colors = colors
        channels = self.chart == "chart" and self.panel.workspace is not None
        spectral = self.chart == "spectrum"
        base_id = self.active_id if spectral else self._chart_base(ids)
        base_series = self.devices[base_id].visible_series if base_id else None
        base_unit = base_series.unit if base_series else None
        for key in ids:
            view = self.devices[key]
            view.color = colors[key]
            frame = view.measurement_frame(
                "chart" if self.chart == "shared" else self.chart,
                self.spectrum_span if spectral else self.span,
                self.panel.width(),
                self.base_units,
                self.stat_digits,
                "NS" if key == self.active_id else self.statistic_name,
                include_points=not channels
                and bool(view.visible_series and view.visible_series.unit == base_unit),
            )
            if frame:
                frames[key] = frame
            identity = (view.identity or "").split(",")
            serial = identity[2].strip() if len(identity) > 2 else ""
            address = view.selection.get("resource") or ""
            label = serial if serial not in ("", "0") else address
            alias = self._labels.get(key, "")
            title = alias or view.model
            if alias and alias != view.model:
                label = " · ".join(filter(None, (view.model, label)))
            if view.visible_series and not view.is_live_series:
                if view.model != view.visible_series.model:
                    title = view.visible_series.model
                label = "Synthetic archive" if view.session.metadata.get("simulated") else "Archive"
            if view.visible_series and view.visible_series.channel:
                channel = view.visible_series.channel
                label = f"{label} · CH {channel}".strip(" ·")
                title = " · ".join(filter(None, (title, channel, self._channel_name((key, channel)))))
            phase = {
                "offline": "Disconnected",
                "ready": "Ready",
                "testing": "Self-Test in progress…",
                "connecting": "Connecting…",
                "starting": "Configuring…",
                "disconnecting": "Disconnecting…",
                "stopping": "Stopping…",
            }.get(view.phase)
            if phase or view.held:
                label = " · ".join(filter(None, (label, phase or "Paused")))
            row = {
                name: (frame or {}).get(name)
                for name in ("reading", "reading_unit", "minimum", "average", "maximum", "unit")
            }
            mode = view.visible_series.mode if view.visible_series else view.current.get("function", "")
            if key == MAIN_DEVICE and not address and not view.visible_series and not view.link:
                title, mode = "No instrument", ""
            rows.append(
                dict(
                    row,
                    id=key,
                    model=title,
                    identity=label,
                    color=view.color,
                    function=compact_mode(MODES.get(mode, mode)),
                )
            )
        if channels:
            titles = self._axis_names(ids)
            for key in ids:
                view = self.devices[key]
                if (
                    view.visible_series
                    and not view.is_live_series
                    and view.model != view.visible_series.model
                ):
                    titles[key] = view.visible_series.model
            traces = self.board.update(
                {k: self.devices[k] for k in ids},
                titles,
                colors,
                self.active_id,
                self._channel_name,
                self.span,
                self.panel.width(),
            )
        self._refresh_rack(ids, frames)
        self.panel.set_devices(rows, self.active_id)
        super().render(frame=frames.get(self.active_id))
        if channels:
            self._render_statistics(frames.get(self.active_id))
            self.panel.layout_buttons[self.board.mode].setChecked(True)
            self.rack.set_signals(traces, self.board.mode, follow_active=self.board.follow_active)
            self.panel.workspace.set_traces(
                traces, self.board.mode, self.board.limits, follow_active=self.board.follow_active
            )
            self.panel.set_traces([])
            return
        shared_left = self._render_comparison(ids, frames, base_id, colors)
        self._render_statistics(frames.get(self.active_id), shared_left=shared_left)

    def _render_comparison(self, ids, frames, base_id, colors):
        if self.rack and self.board.traces:
            self.board.clear_history()
            self.panel.workspace.set_traces((), self.board.mode, (0, 1))
        if self.rack:
            self.rack.set_signals((), None)
        if self.chart == "xy":
            self.panel.set_traces([])
            self._render_xy(ids)
            return
        if base_id not in frames:
            self.panel.set_traces([])
            return
        if self.chart == "spectrum":
            # Never substitute a second meter's curve, frequency or tooltip while
            # the selected meter is accumulating its first new FFT window.
            primary = frames[base_id]["spectrum"]
            peers = self._spectrum_sources()[1:] if primary and primary.frequencies else ()
            comparisons = []
            for key in peers:
                result = frames.get(key, {}).get("spectrum")
                # Only the primary has a caption explaining a previous FFT after a pause.
                if result and result.frequencies and not result.message:
                    comparisons.append(
                        dict(
                            id=key,
                            color=colors[key],
                            spectrum=result,
                            spectrum_limits=frames[key]["spectrum_limits"],
                        )
                    )
            self.panel.set_traces(comparisons)
            return
        base = self.devices[base_id]
        if base_id != self.active_id:
            self.panel.set_plot_options(
                trace_color=base.color, scale="auto", live_sweep=base.phase in ("running", "stopping")
            )
            self.panel.set_measurements(**frames[base_id], plot_only=True)
        compatible = [
            key for key in frames if self.devices[key].visible_series.unit == base.visible_series.unit
        ]
        origins = {key: self.devices[key].chart_origin() for key in compatible}
        epochs = [epoch for epoch in origins.values() if epoch is not None]
        start = min(epochs) if epochs else 0
        traces = []
        for key in compatible:
            if key == base_id:
                continue
            view, frame = self.devices[key], frames[key]
            offset = (origins[key] if origins[key] is not None else start) - start
            factor = view.divisor / base.divisor
            points = [(x + offset, y * factor) for x, y in frame["points"]]
            traces.append(
                dict(
                    id=key,
                    color=view.color,
                    points=points,
                    breaks=tuple(t + offset for t in frame["breaks"]),
                )
            )
        base_offset = (origins[base_id] if origins[base_id] is not None else start) - start
        self.panel.set_traces(traces, active_offset=base_offset, omitted=len(frames) - len(compatible))
        # Histogram and Shared Y end at the latest reading on the common time axis.
        # Convert the left edge back to the selected instrument's own timestamps.
        if self.span and base_id == self.active_id:
            first = base.session.series_first(base.series, base.resets.get(base.series, 0))
            if first and first.time_seconds is not None:
                points = frames[base_id]["points"]
                end = points[-1][0] + base_offset if points else 0
                end = max([end] + [t["points"][-1][0] for t in traces if t["points"]])
                return first.time_seconds + (max(0, end - self.span) - base_offset)
        return None

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.dirty = True
        if self.rack and self.rack.isVisible() and event.oldSize().width() != self.width():
            self.resizeDocks([self.rack], [round(self.width() * 0.30)], Qt.Orientation.Horizontal)

    def closeEvent(self, event):
        if self.tray is not None and not self._disposed:
            event.ignore()
            self.tray.hide_window()
            return
        self.dispose()
        QMainWindow.closeEvent(self, event)

    def dispose(self):
        if self._disposed:
            return
        self._disposed = True
        self.overview_analysis.clear()
        self._cancel_archive()
        self.preferences.setValue("selectedDevice", self.active_id)
        self.preferences.setValue("showInstruments", not self.rack.isHidden())
        self.preferences.sync()
        self.timer.stop()
        self.spectrum_pool.shutdown(wait=False, cancel_futures=True)

"""Windows desktop measurement panel for the 34410A, 34970A/XE and 34401A."""

import csv
import math
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QAction, QColor, QDesktopServices, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QColorDialog,
    QDialog,
    QFileDialog,
    QInputDialog,
    QMainWindow,
    QMenu,
    QMessageBox,
)

from dmm_monitor.archive_loader import Archive, ArchiveReader
from dmm_monitor.desktop_settings import desktop_settings, recordings_directory
from dmm_monitor.dialogs import MeasurementDialog
from dmm_monitor.frontpanel import Panel
from dmm_monitor.instruments import MODELS
from dmm_monitor.measurement_controls import (
    change_setting,
    control_labels,
    control_options,
    control_values,
)
from dmm_monitor.measurement_preferences import MeasurementPreferences
from dmm_monitor.panel_controls import _reading_html
from dmm_monitor.readout import (
    DISPLAY_POSITIONS,
    engineering,
    format_display_number,
    group_digits,
    parse_range_limit,
    temperature_bounds,
    temperature_decimals,
    voltage_display_quantum,
)
from dmm_monitor.series_presentation import SeriesPresentation
from dmm_monitor.session_data import CsvRecorder

MODES = {
    "VOLT:DC": "DC V",
    "DCV": "DC V",
    "VOLT:AC": "AC V",
    "CURR:DC": "DC A",
    "CURR:AC": "AC A",
    "FRES": "Ω 4W",
    "RES": "Ω 2W",
    "FREQ": "Hz",
    "PER": "Period",
    "CONT": "Continuity",
    "DIOD": "Diode",
    "TEMP": "Temperature",
    "CAP": "Capacitance",
}
WINDOWS = {
    "All data": 0,
    "5 s": 5,
    "10 s": 10,
    "30 s": 30,
    "1 min": 60,
    "5 min": 300,
    "10 min": 600,
    "30 min": 1800,
    "1 h": 3600,
    "3 h": 10800,
    "6 h": 21600,
    "12 h": 43200,
    "24 h": 86400,
}
SCALES = {"Auto": "auto", "Include zero": "zero", "Instrument range": "range", "Set limits…": "fixed"}
CHART_TYPES = {
    "Chart": "chart",
    "Shared Y": "shared",
    "X–Y": "xy",
    "Histogram": "histogram",
    "Spectrum": "spectrum",
}
CONTROL_KEYS = ("function", "channel", "range", "nplc", "impedance", "autozero")
_ASYNC_ARCHIVE_BYTES = 1024 * 1024


def compact_mode(label):
    return {"DC V": "DCV", "AC V": "ACV", "DC A": "DCI", "AC A": "ACI"}.get(label, label)


class MeasurementWindow(QMainWindow, SeriesPresentation):
    """Selected-device presentation and analysis shared by the desktop views."""

    @property
    def profile(self):
        return self.measurements.settings

    def __init__(self, path=None, preferences=None):
        super().__init__()
        self.preferences = preferences if preferences is not None else desktop_settings()
        self.measurements = MeasurementPreferences(self.preferences)
        default_directory = recordings_directory()
        self.directory = Path(self.preferences.value("directory", str(default_directory)))
        self.panel = Panel()
        self.setCentralWidget(self.panel)
        self.setMenuWidget(self.panel.header)
        self.panel.action.connect(self.handle)
        self.resize(1200, 715)
        self.model = self.measurements.last_model() or "34410A"
        self.ports = self.measurements.known_ports(self.model)
        self.current = self.measurements.restore(self.model, ports=self.ports)
        self.statistic_name = "RMS"
        self.span = 0
        self.time_window_chosen = False
        self.scale = "auto"
        self.chart = "chart"
        self.spectrum_span = 0
        # A long moving-median calculation must not block live FFT updates.
        self.spectrum_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="DMM analysis")
        self._archive_reader = None
        self._archive_timer = QTimer(self)
        self._archive_timer.timeout.connect(self._poll_archive)
        QApplication.instance().aboutToQuit.connect(self._cancel_archive)
        self.base_units = self.preferences.value("baseUnits", False, type=bool)
        self.color = self.preferences.value("trace", "#00ff00")
        self.stat_digits = int(self.preferences.value("statDigits", DISPLAY_POSITIONS))
        self.dirty = True
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(120)
        for key, command in [
            ("Ctrl+O", "open"),
            ("Ctrl+L", "connect"),
            ("F5", "scan"),
            ("Space", "hold"),
            ("F11", "fullscreen"),
            ("Ctrl+S", "save"),
        ]:
            action = QAction(self)
            action.setShortcut(QKeySequence(key))
            action.triggered.connect(lambda checked=False, cmd=command: self.handle(cmd))
            self.addAction(action)
        self.render()
        if path is not None:
            self.open_file(Path(path))

    def message(self, text):
        QMessageBox.information(self, "DMM Monitor", text)

    def open_file(self, path):
        self._cancel_archive()
        if not self.instrument_commands_available:
            return
        if self.phase not in ("offline", "ready"):
            self.message("Stop the current measurement before opening another recording.")
            return
        path = Path(path)
        try:
            if path.stat().st_size > _ASYNC_ARCHIVE_BYTES:
                self._start_archive(path)
                return
            archive = Archive.read(path)
        except (ValueError, KeyError, OSError, ArithmeticError, csv.Error, RuntimeError) as exc:
            self.message(str(exc))
            return
        self._show_archive(path, archive)

    def _archive_context(self):
        # A local archive can differ from the hub session. Check both since the
        # engine may have started measuring before the next desktop refresh.
        node = self.hub.devices.get(self.active_id)
        if (
            not self.instrument_commands_available
            or node is None
            or node.phase != self.phase
            or self.phase not in ("offline", "ready")
            or self.engine_session not in (None, node.session.session_id)
        ):
            return None
        return self.active_id, self.session, node.session, node.phase, node.link

    def _start_archive(self, path):
        target = self._archive_context()
        if target is None:
            self.message("The instrument state changed. Reopen the recording when it is idle.")
            return
        reader = ArchiveReader(path)
        reader.start()
        self._archive_reader = reader
        self._archive_target = target
        # A command-line file opens before the first roster sync. Keep the
        # unassigned primary row selected while its archive is being read.
        self._archive_startup = self.engine_session is None
        if self._archive_startup:
            self._show_empty_primary = True
        self._archive_status = f"Opening {path.name}…"
        self.statusBar().showMessage(self._archive_status)
        self._archive_timer.start(60)

    def _cancel_archive(self):
        if self._archive_reader is None:
            return
        self._archive_timer.stop()
        self._archive_reader.cancelled.set()
        self._archive_reader = self._archive_target = None
        if self._archive_startup:
            self._show_empty_primary = False
            self.dirty = True
        if self.statusBar().currentMessage() == self._archive_status:
            self.statusBar().clearMessage()

    def _poll_archive(self):
        reader = self._archive_reader
        if reader is None:
            return
        if self._archive_target != self._archive_context():
            self._cancel_archive()
            return
        if reader.is_alive():
            return
        self._cancel_archive()
        if reader.error is not None:
            error = reader.error
            self.message(error if reader.path.name in error else f"{reader.path.name}: {error}")
        elif reader.result is not None:
            self._show_archive(reader.path, reader.result)

    def _show_archive(self, path, archive):
        session = archive.session
        self.source = path
        self.panel.close_choices()
        self.session = session
        self.awaiting_new_series = False
        self.is_live_series = False
        self.series = session.latest_key
        self.offline_settings.pop(self.series.model, None)
        self.config = session.metadata.get("requested", {})
        self.actual = session.metadata.get("settings", {})
        self.band_noise = archive.band_noise
        self.profile.setValue("lastFile", str(self.source))
        self.reset_view()
        self.render()

    def reset_view(self):
        self.resets.clear()
        self.spectrum_starts.clear()
        self.spectrum_view = None
        self.spectrum_result = None
        self.rel = None
        self.bases.clear()
        self.held = False
        self.fixed = None
        self.scale = "auto"
        self.panel.set_plot_options(held=False)
        self.dirty = True

    def menu(self, entries, title=""):
        from PySide6.QtGui import QCursor

        menu = QMenu(self)
        if title:
            menu.addSection(title)
        for name, callback in entries:
            action = menu.addAction(name)
            action.triggered.connect(callback)
        menu.exec(QCursor.pos())
        menu.deleteLater()

    def choose(self, title, items, selected=0):
        if not items:
            return None
        value, ok = QInputDialog.getItem(self, title, title, list(items), max(0, selected), False)
        return value if ok else None

    def configure(self):
        if not self.instrument_commands_available or self.phase not in ("offline", "ready", "running"):
            return
        model, config, ports = self.control_context()
        if not model:
            return
        apply = self.configuration_editor(model)
        measurements = self.measurements
        dialog = MeasurementDialog(
            model,
            config,
            ports,
            self,
            saved_for_function=lambda function: measurements.restore(model, ports=ports, function=function),
        )
        label = self._labels.get(self.active_id) or model
        if label == model and self.selection.get("resource"):
            label = f"{label} · {self.selection['resource']}"
        dialog.setWindowTitle(f"Measurement settings · {label}")
        if self.phase == "running":
            dialog.apply_button.setText("Apply changes")
            dialog.apply_button.setToolTip(
                "Changes start a new series on this instrument. Export unsaved readings before applying."
            )
        elif self.phase == "ready":
            dialog.apply_button.setText("Start measurement")
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        result = dialog.result_config()
        if self.phase == "running" and result == config and result.get("autozero") != "ONCE":
            return
        apply(result)

    def control_context(self):
        if self.link and self.model in MODELS:
            return self.model, self.current, self.ports
        key = self.series
        if not key:
            return self.model, self.current, self.ports
        if key.model not in MODELS:
            return None, {}, {}
        ports = {}
        for series in self.session.keys:
            if series.model == key.model and series.channel.isdigit():
                function = "VOLT:DC" if series.mode == "DCV" else series.mode
                available = ports.setdefault(function, [])
                if int(series.channel) not in available:
                    available.append(int(series.channel))
        if key.model in self.offline_settings:
            return key.model, self.offline_settings[key.model], ports
        function = "VOLT:DC" if key.mode == "DCV" else key.mode
        if function not in MODELS[key.model].ranges:
            return None, {}, {}
        config = {
            **self.config,
            **self.actual.get(key.channel, {}),
            "function": function,
            "autozero": key.autozero,
            "nplc": key.nplc,
        }
        config["record_csv"] = self.profile.value("recordCsv", True, type=bool)
        if "range_value" not in config:
            config["range_value"] = (
                parse_range_limit(key.range_label, "V") if function in ("FREQ", "PER") else self.range_limit()
            )
        if key.range_label == "AUTO":
            config["range_value"] = "AUTO"
        if not config.get("channels") and key.channel.isdigit():
            config["channels"] = [int(key.channel)]
        return key.model, config, ports

    def render_controls(self):
        model, config, ports = self.control_context()
        if not model:
            self.panel.set_card_controls({})
            return
        editable = (
            self.phase in ("offline", "ready", "running") and self.engine_available and not self.configuring
        )
        function = config["function"]
        visible = dict(
            channel=MODELS[model].has_channels,
            impedance=function == "VOLT:DC" or (model == "34970A" and function == "VOLT:AC"),
            nplc=function != "CAP",
            autozero=function != "CAP",
        )
        labels = {**control_labels(function), "impedance": "Input Z", "autozero": "AZ", "rel": "REL"}
        display_config = config
        if self.phase == "running" and self.actual:
            channel = self.series.channel if self.series else ""
            observed = self.actual.get(channel) or next(iter(self.actual.values()))
            display_config = {**observed, **{k: v for k, v in config.items() if v is not None}}
            display_config["extra"] = {
                **{
                    k: observed[k]
                    for k in ("gate", "ac_band", "temperature_sensor")
                    if observed.get(k) is not None
                },
                **config.get("extra", {}),
            }
        values = control_values(model, display_config, ports)
        if self.phase == "running" and self.series and len(config.get("channels") or []) > 1:
            values["channel"] = self.series.channel
        values["function"] = compact_mode(values["function"])
        values["rel"] = "On" if self.rel is not None else "Off"
        enabled = {k: editable and bool(control_options(model, config, ports, k)[1]) for k in CONTROL_KEYS}
        enabled["rel"] = editable and not self.awaiting_new_series and self.series is not None
        keys = ("function", "range", "nplc", "autozero", "impedance", "rel", "channel")
        self.panel.set_card_controls(
            {k: (labels[k], values.get(k, "—"), visible.get(k, True), enabled[k]) for k in keys}
        )

    def open_control(self, key):
        model, config, ports = self.control_context()
        if not model or self.phase not in ("offline", "ready", "running"):
            return
        if key == "channel" and not MODELS[model].has_channels:
            return
        if key == "rel":
            latest = self.session.series(self.series, limit=1)
            choices = [("Off", False, self.rel is None)]
            if latest and not latest[0].overload and latest[0].value is not None:
                choices.append(("Use current reading as zero", True, self.rel is not None))
            self.panel.show_choices(key, "Relative measurement", choices, self.set_relative)
            return
        title, choices = control_options(model, config, ports, key)
        if key == "channel":
            series = [s for s in self.session.keys if s.model == model and s.channel]
            if len(series) > 1:
                choices = [(f"Measure channel {name}", val, checked) for name, val, checked in choices]
                choices += [
                    (f"View channel {s.channel} · {s.nplc or '—'} PLC", ("view", s), s == self.series)
                    for s in series
                ]
        if key == "function" and self.phase == "running":
            choices.append(("Off · Stop measurement", "OFF", False))
        if self.phase == "offline" and key != "channel":
            title += " · next measurement"

        apply = self.configuration_editor(model)

        def picked(value):
            if key == "channel" and isinstance(value, tuple):
                self.show_series(value[1])
                return
            if key == "function" and value == "OFF":
                self.stop()
                return
            if key == "channel" and value is None:
                return
            same = any(checked and option == value for _, option, checked in choices)
            if (
                self.phase == "running"
                and same
                and value != "ONCE"
                and not (key == "channel" and len(config.get("channels") or []) > 1)
            ):
                return
            base = config
            if key == "function":
                function = "TEMP" if value.startswith("TEMP:") else value
                if function != config["function"]:
                    base = self.measurements.restore(model, ports=ports, function=function)
            new = change_setting(model, base, ports, key, value)
            apply(new)

        self.panel.show_choices(key, title, choices, picked)

    def set_relative(self, enabled):
        latest = self.session.series(self.series, limit=1)
        if enabled:
            if not latest or latest[0].overload or latest[0].value is None:
                return
            self.rel = latest[0].value
            self.bases[self.series] = self.rel
        else:
            self.rel = None
            self.bases.pop(self.series, None)
        self.dirty = True

    def update_spectrum(self):
        if self.calculate_spectrum(
            self.spectrum_span, self.spectrum_pool, lambda text: self.statusBar().showMessage(text, 5000)
        ):
            self.dirty = True

    @property
    def visible_series(self):
        return self.selected_device.visible_series

    def render(self, *, frame=None):
        if self._archive_reader is not None and self._archive_target != self._archive_context():
            self._cancel_archive()
        self.dirty = False
        key = self.visible_series
        label = self.model if self.link or not key else key.model
        caption = {
            "offline": "Archive" if key else "Disconnected",
            "ready": "Ready",
            "testing": "Self-Test in progress…",
            "running": "Recording",
            "starting": "Configuring",
            "connecting": "Connecting…",
            "disconnecting": "Disconnecting…",
            "stopping": "Stopping…",
        }[self.phase]
        if self.phase == "running" and self.source is None:
            caption = "Live monitoring (CSV off)"
        elif self.phase == "offline" and self.source is None and key:
            caption = "Last measurement"
        if self.phase == "running" and self.link:
            if self.held:
                caption = "Paused"
            elif self.link.pause_requested.is_set():
                caption = "Pausing after the current reading…"
        if not self.is_live_series and self.session.metadata.get("simulated"):
            label = f"Synthetic archive · {label}"
        detail = f"{caption} · {label}"
        if self.session.metadata.get("timestamp_source") == "read_batch_estimated":
            samples = self.session.samples
            if len(samples) >= 64 and self.phase == "running" and not self.held:
                # Count complete returns across recent batches. Never average across a hold.
                span = min(1024, len(samples) - 1)
                first, last = samples[-span - 1], samples[-1]
                if last.scan_epoch_s == first.scan_epoch_s and last.elapsed_s > first.elapsed_s:
                    detail += f" · {span / (last.elapsed_s - first.elapsed_s):.0f} readings/s"
            detail += " · GPIB batch · estimated timing"
        if key:
            count = len(self.session.samples)
            detail += f" · {group_digits(str(count))} {'reading' if count == 1 else 'readings'}"
        self.setWindowTitle("DMM Monitor")
        if self.phase == "offline" and key and key.model in self.offline_settings:
            detail += " · settings for the next measurement"
        self.panel.set_connection(self.phase in ("ready", "starting", "running", "stopping"), detail)
        self.render_controls()
        span = self.spectrum_span if self.chart == "spectrum" else self.span
        self.panel.set_plot_options(
            held=self.held,
            mode=self.chart,
            span=span,
            trace_color=self.color,
            live_sweep=self.phase in ("running", "stopping"),
        )
        if not key:
            self.panel.clear_measurements(extra_label=self.statistic_name)
            return
        frame = (
            frame
            if frame is not None
            else self.measurement_frame(
                self.chart,
                span,
                self.panel.width(),
                self.base_units,
                self.stat_digits,
                self.statistic_name,
            )
        )
        if frame is None:
            self.panel.clear_measurements(extra_label=self.statistic_name)
            return
        self.panel.set_measurements(**frame)
        reference = self.rel or 0
        limit = self.range_limit()
        bounds = (
            None
            if limit is None
            else ((-limit - reference) / self.divisor, (limit - reference) / self.divisor)
        )
        fixed = tuple(v / self.divisor for v in self.fixed) if self.fixed else None
        self.panel.set_plot_options(scale=self.scale, y_limits=fixed, range_limits=bounds)

    def show_stats(self):
        key = self.visible_series
        if key is None:
            self.message("No readings yet.")
            return
        st = self.session.stats(key)
        unit = key.unit

        def fmt(v, *, positive_limit=False):
            if v is None:
                return "—"
            scale, u = engineering(abs(v), unit)
            return (
                format_display_number(
                    v / scale, u, self.stat_digits, positive_limit=positive_limit, model=key.model
                )
                + f" {u}"
            )

        self.message(
            _reading_html(
                f"Readings: {group_digits(str(st.count))}    Overloads: {group_digits(str(st.overload_count))}\n\n"
                f"MIN   {fmt(st.minimum)}\nAVG   {fmt(st.average)}\nMAX   {fmt(st.maximum)}\n"
                f"P-P   {fmt(st.peak_to_peak, positive_limit=True)}\n"
                f"RMS noise about the mean   {fmt(st.rms, positive_limit=True)}\n"
                f"DEV (sample standard deviation)   {fmt(st.sample_deviation, positive_limit=True)}"
            )
        )

    def select_series(self):
        keys = self.session.keys
        if len(keys) < 2:
            self.configure() if self.phase == "ready" else self.show_stats()
            return
        labels = [
            f"{i + 1}. {k.model}   {MODES.get(k.mode, k.mode)}   "
            f"{'Channel ' + k.channel + '   ' if k.channel else ''}"
            f"{k.range_label}   {k.nplc or '—'} PLC"
            for i, k in enumerate(keys)
        ]
        name = self.choose("Channel / series", labels, keys.index(self.series) if self.series in keys else 0)
        if name:
            self.show_series(keys[labels.index(name)])

    def show_series(self, key):
        if self.phase == "offline":
            self.offline_settings.pop(key.model, None)
        self.series = key
        self.rel = self.bases.get(key)
        self.scale = "auto"
        self.dirty = True

    def choose_scale(self):
        choices = [(label, value, value == self.scale) for label, value in SCALES.items()]
        self.panel.show_choices("scale", "Vertical scale", choices, self.apply_scale)

    def apply_scale(self, scale):
        if scale == "range" and self.range_limit() is None:
            self.message("The instrument range is unknown for this series. Set the limits manually.")
            return
        if scale == "fixed":
            current = self.session.stats(self.series)
            unit = self.series.unit if self.series else "V"
            minimum, maximum = (
                (bound or 0) - (self.rel or 0) for bound in (current.minimum, current.maximum)
            )
            model = self.series.model if self.series else None
            decimals = temperature_decimals(model, unit)
            if decimals is not None:
                minimum, maximum = temperature_bounds(minimum, maximum, decimals, 4)
            defaults = [format_display_number(bound, unit, 10, model=model) for bound in (minimum, maximum)]
            quantum = voltage_display_quantum(unit)
            if quantum is not None and defaults[0] == defaults[1]:
                margin = max(quantum, abs(minimum) * 1e-9)
                defaults = [
                    format_display_number(bound, unit, 10) for bound in (minimum - margin, maximum + margin)
                ]
            default = "\n".join(defaults)
            text, ok = QInputDialog.getMultiLineText(
                self, "Chart limits", f"Lower and upper limits ({unit}), one per line", text=default
            )
            if not ok:
                return
            try:
                lines = text.strip().replace(",", ".").splitlines()
                bounds = (
                    ("".join(line.split()) for line in lines)
                    if len(lines) == 2
                    else text.replace(",", ".").split()
                )
                a, b = map(float, bounds)
                if not (math.isfinite(a) and math.isfinite(b) and a < b):
                    raise ValueError()
            except ValueError:
                self.message(
                    "Enter two finite numbers. The upper limit must be greater than the lower limit."
                )
                return
            self.fixed = (a, b)
        self.scale = scale
        self.dirty = True

    def choose_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Open recording",
            str(self.directory if self.directory.is_dir() else Path.home()),
            "Measurement files (*.csv)",
        )
        if path:
            self.open_file(path)

    def save_copy(self):
        if not self.session.samples:
            return
        session = self.session
        path, _ = QFileDialog.getSaveFileName(
            self, "Save readings", str(self.directory / "readings.csv"), "CSV (*.csv)"
        )
        if path:
            try:
                if Path(path).with_suffix(".json").exists() or any(
                    view.source and Path(path).resolve() == view.source.resolve()
                    for view in self.devices.values()
                ):
                    self.message("This file belongs to a recording. Choose a new name for the CSV copy.")
                    return
                with tempfile.TemporaryDirectory(dir=Path(path).parent) as work:
                    temp = Path(work) / "export.csv"
                    with CsvRecorder(temp) as writer:
                        writer.append_many(session.samples)
                    os.replace(temp, path)
            except OSError as exc:
                self.message(str(exc))

    def tools(self):
        entries = [
            ("Open CSV…   Ctrl+O", self.choose_file),
            ("Save a CSV copy…", self.save_copy),
            ("Series statistics…", self.show_stats),
            ("Reset statistics…", lambda: self.handle("reset_stats")),
            ("Channel / series…", self.select_series),
        ]
        if self.source:
            entries.append(
                (
                    "Open recording folder",
                    lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.source.parent))),
                )
            )
        self.menu(entries)

    def recordings(self):
        acquiring = self.phase in ("starting", "running", "stopping")
        stop_label = "Stop measurement" if self.source is None else "Stop recording"
        entries = (
            [(stop_label, self.stop)]
            if acquiring
            else [
                ("Start measurement…", self.start_connection if self.phase == "offline" else self.configure)
            ]
        )
        if not self.instrument_commands_available:
            entries.clear()
        if self.phase == "running" and self.instrument_commands_available:
            entries.append(("Change measurement settings…", self.configure))
        if not acquiring:
            entries.append(("Open CSV…", self.choose_file))
            last_file = self.profile.value("lastFile", "")
            if last_file and Path(last_file).is_file():
                entries.append(("Open last recording", lambda: self.open_file(Path(last_file))))
        self.menu(entries)

    def settings(self):
        def instrument_model():
            models = list(MODELS)
            model = self.choose("Instrument model", models, models.index(self.model))
            if model:
                self.choose_instrument_model(model)

        def directory():
            value = QFileDialog.getExistingDirectory(self, "Folder for new recordings", str(self.directory))
            if value:
                self.set_recording_directory(Path(value))

        def color():
            selected = QColorDialog.getColor(QColor(self.color), self, "Trace color")
            if selected.isValid():
                self.set_trace_color(selected.name())

        def units():
            self.base_units = not self.base_units
            self.preferences.setValue("baseUnits", self.base_units)
            self.dirty = True

        def digits():
            digits, ok = QInputDialog.getInt(
                self, "Statistics precision", "Significant digits in statistics", self.stat_digits, 3, 10
            )
            if ok:
                self.stat_digits = digits
                self.preferences.setValue("statDigits", digits)
                self.dirty = True

        entries = [("Measurement settings…", self.configure)] if self.instrument_commands_available else []
        if (
            self.instrument_commands_available
            and self.phase == "offline"
            and self.series is None
            and not self.selection.get("resource")
        ):
            entries.append(("Instrument model…", instrument_model))
        self.menu(
            [
                *entries,
                ("Recording folder…", directory),
                ("Trace color…", color),
                ("Statistics precision…", digits),
                ("Chart units: " + ("base units" if self.base_units else "automatic"), units),
                ("Full screen   F11", lambda: self.handle("fullscreen")),
            ]
        )

    def handle(self, name):
        if name in ("connect", "open", "save", "tools", "settings", "scale", "scan"):
            {
                "connect": self.start_connection,
                "open": self.choose_file,
                "save": self.save_copy,
                "tools": self.tools,
                "settings": self.settings,
                "scale": self.choose_scale,
                "scan": self.recordings,
            }[name]()
        elif name in (*CONTROL_KEYS, "rel"):
            self.open_control(name)
        elif name == "type":
            choices = [(label, mode, mode == self.chart) for label, mode in CHART_TYPES.items()]
            self.panel.show_choices("type", "Chart type", choices, self.set_chart)
        elif name == "stat":
            options = ["DEV", "PP", "RMS"]
            if self.series and self.series.mode in ("DCV", "VOLT:DC"):
                options.append("NS")
            self.statistic_name = (
                options[(options.index(self.statistic_name) + 1) % len(options)]
                if self.statistic_name in options
                else "DEV"
            )
        elif name == "time":
            spectral = self.chart == "spectrum"
            window = self.spectrum_span if spectral else self.span
            title = "Spectrum time window" if spectral else "Chart time window"

            def set_time(value):
                if spectral:
                    self.spectrum_span = value
                else:
                    self.span = value
                    self.time_window_chosen = True
                self.dirty = True

            self.panel.show_choices(
                "time", title, [(label, value, value == window) for label, value in WINDOWS.items()], set_time
            )
        elif name in ("reset", "reset_stats") and self.series:
            spectrum = self.chart == "spectrum"
            if self.phase not in ("running", "stopping") and not (spectrum and self.is_live_series):
                if self.source and self.source.exists():
                    self.open_file(self.source)
            else:
                target = self.session, self.series
                spectra = self.spectrum_targets() if spectrum else {}
                lanes = self.board.lane_targets() if self.chart == "chart" else {}
                subject = "the chart and statistics" if name == "reset" else "statistics"
                if lanes:
                    subject = f"{subject} for the selected channel and recenter all visible lanes"
                if spectrum:
                    subject = "the displayed spectra and the selected channel’s statistics"
                    if name == "reset":
                        subject = "the chart, " + subject
                answer = QMessageBox.question(
                    self, "Reset", f"Reset {subject}? All recorded samples will be kept."
                )
                if answer == QMessageBox.StandardButton.Yes and target == (self.session, self.series):
                    if name == "reset":
                        self.resets[self.series] = self.session.series_len(self.series)
                    self.session.reset_stats(self.series)
                    if self.series in self.band_noise:
                        self.band_noise[self.series].reset()
                    if spectrum:
                        self.reset_displayed_spectra(spectra)
                    elif lanes and self.chart == "chart":
                        self.board.recenter_lanes(lanes)
                        self.render()
        elif name == "fullscreen":
            self.showNormal() if self.isFullScreen() else self.showFullScreen()
        self.dirty = True

    def set_chart(self, mode):
        self.chart = mode
        self.dirty = True

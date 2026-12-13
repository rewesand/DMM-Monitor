"""Connection and acquisition controls for DMM Monitor."""

from dataclasses import asdict

from PySide6.QtCore import (
    QSignalBlocker,
    Qt,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from dmm_monitor.connection_dialog import ConnectionDialog as ConnectionDialog
from dmm_monitor.instruments import (
    AC_BANDS,
    FREQUENCY_GATES,
    FUNCTIONS,
    MODELS,
    normalize_function,
    supports_autozero,
    temperature_sensors,
)
from dmm_monitor.measurement_preferences import autozero_forced_off
from dmm_monitor.readout import range_display_unit

_FUNCTION_LABELS = {
    "VOLT:DC": "DC voltage",
    "VOLT:AC": "AC voltage",
    "CURR:DC": "DC current",
    "CURR:AC": "AC current",
    "RES": "2-wire resistance",
    "FRES": "4-wire resistance",
    "FREQ": "Frequency",
    "PER": "Period",
    "CONT": "Continuity",
    "DIOD": "Diode",
    "TEMP": "Temperature",
    "CAP": "Capacitance",
}

_TEMPERATURE_MODES = (
    ("Thermocouple", "TC"),
    ("Platinum RTD", "PT"),
    ("Thermistor", "NTC"),
)
_BENCH_TEMPERATURE_MODES = (
    ("2-wire platinum RTD", "PT"),
    ("4-wire platinum RTD", "4W PT"),
    ("2-wire thermistor", "NTC"),
    ("4-wire thermistor", "4W NTC"),
)
_THERMISTOR_LABELS = {
    "NTC 2252": "2.252 kΩ",
    "NTC 5000": "5 kΩ",
    "NTC 10000": "10 kΩ",
}

_STYLE = """
QDialog { background: #101725; color: #edf6fc; }
QLabel, QCheckBox, QGroupBox { color: #edf6fc; }
QLabel[stateLabel="true"] { color: #9ec3d0; }
QGroupBox { border: 1px solid #364666; border-radius: 6px; margin-top: 12px; padding-top: 10px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; }
QComboBox, QSpinBox, QDoubleSpinBox, QListWidget {
    background: #19243a; color: #edf6fc; selection-background-color: #3a5887;
    border: 1px solid #415473; border-radius: 4px; padding: 4px 8px; min-height: 23px;
}
QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QListWidget:focus {
    border: 1px solid #91c2d5;
}
QComboBox QAbstractItemView { background: #19243a; color: #edf6fc; }
QComboBox QLineEdit { background: transparent; color: #edf6fc; }
QPushButton {
    background: #233454; color: #edf6fc; border: 1px solid #425877;
    border-radius: 4px; padding: 7px 12px;
}
QPushButton:default { background: #315681; border-color: #6ea3bb; }
QPushButton:hover { background: #375579; }
QPushButton:disabled { background: #19243a; color: #76899b; border-color: #364666; }
"""


def _combo(entries=()):
    field = QComboBox()
    for label, value in entries:
        field.addItem(label, value)
    return field


def _select(field, value):
    for index in range(field.count()):
        if field.itemData(index) == value:
            field.setCurrentIndex(index)
            return
    if field.count():
        field.setCurrentIndex(0)


def _state_label(text=""):
    label = QLabel(text)
    label.setProperty("stateLabel", True)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


def _configuration(data):
    if data is None:
        return {}
    return dict(data) if isinstance(data, dict) else asdict(data)


class MeasurementDialog(QDialog):
    def __init__(
        self, model, current_dict=None, channels_by_function=None, parent=None, *, saved_for_function=None
    ):
        super().__init__(parent)
        self.model_name = model
        self.capabilities = MODELS[model]
        self._current = _configuration(current_dict)
        self._saved_for_function = saved_for_function
        self._channels_known = channels_by_function is not None
        self._draft_channels = None
        self._channels_by_function = channels_by_function or {}
        self._selections = {}
        self._autozero_before_fast = {}
        self._shown_function = None
        self._result = {}
        self.setWindowTitle(f"Measurement settings · {model}")
        self.setMinimumWidth(510)
        self.setStyleSheet(_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(12)
        form = QFormLayout()
        self.function = _combo(
            (_FUNCTION_LABELS[function], function) for function in self.capabilities.ranges
        )
        self.range = _combo()
        self.nplc = _combo()
        self.autozero = _combo(
            (
                ("Use instrument setting", None),
                ("On", True),
                ("Off", False),
                ("Once", "ONCE"),
            )
        )
        self.autozero.setToolTip("Select Once to measure the internal zero before acquisition starts.")
        self.impedance = _combo(
            (
                ("Use instrument setting", None),
                ("Auto (high impedance on low ranges)", True),
                ("Fixed (10 MΩ)", False),
            )
        )
        self.bandwidth = _combo(
            [("Use instrument setting", None), *((f"{value} Hz", value) for value in AC_BANDS)]
        )
        self.gate = _combo(
            [("Use instrument setting", None), *((f"{value:g} s", value) for value in FREQUENCY_GATES[model])]
        )
        self._temperature_modes = _BENCH_TEMPERATURE_MODES if model == "34410A" else _TEMPERATURE_MODES
        self.temperature_mode = _combo([("Use instrument setting", None), *self._temperature_modes])
        self.temperature_sensor = _combo()
        self.rtd_resistance = QDoubleSpinBox()
        self.rtd_resistance.setRange(49, 2100)
        self.rtd_resistance.setDecimals(6)
        self.rtd_resistance.setValue(100)
        self.rtd_resistance.setSuffix(" Ω")
        self.threshold = _combo((f"{value} Ω", value) for value in (1, 5, 10, 50, 100))
        self.threshold.setToolTip("Resistance below which the readout shows a closed circuit.")
        self.count = QSpinBox()
        self.count.setRange(0, 1_000_000_000)
        self.count.setSpecialValueText("Continuous")
        self.count.setValue(int(self._current.get("count") or 0))
        self.record_csv = QCheckBox("Record to CSV")
        self.record_csv.setChecked(bool(self._current.get("record_csv", True)))
        self.pause = QDoubleSpinBox()
        self.pause.setRange(0, 3600)
        self.pause.setDecimals(3)
        self.pause.setSingleStep(0.1)
        self.pause.setSuffix(" s")
        self.pause.setSpecialValueText("Automatic" if self.capabilities.has_channels else "No delay")
        if self.capabilities.has_channels:
            self.pause.setToolTip("Time between the starts of successive scans of all selected channels.")
        self.pause.setValue(float(self._current.get("pause") or 0))
        form.addRow("Function", self.function)
        form.addRow("Range", self.range)
        form.addRow("Integration time (NPLC)", self.nplc)
        form.addRow("Auto zero", self.autozero)
        form.addRow("Input impedance", self.impedance)
        form.addRow("AC filter bandwidth", self.bandwidth)
        form.addRow("Gate time", self.gate)
        form.addRow("Temperature sensor", self.temperature_mode)
        form.addRow("Sensor type", self.temperature_sensor)
        form.addRow("Resistance at 0 °C", self.rtd_resistance)
        form.addRow("Continuity threshold", self.threshold)
        form.addRow("Reading limit", self.count)
        cadence_label = "Scan interval" if self.capabilities.has_channels else "Delay between readings"
        form.addRow(cadence_label, self.pause)
        form.addRow(self.record_csv)
        root.addLayout(form)

        self.channel_group = QGroupBox("Installed module channels")
        channel_layout = QVBoxLayout(self.channel_group)
        self.channels = QListWidget()
        self.channels.setMaximumHeight(155)
        channel_layout.addWidget(self.channels)
        actions = QHBoxLayout()
        select_all = QPushButton("Select all")
        select_all.setAutoDefault(False)
        select_all.clicked.connect(lambda: self._check_channels(Qt.CheckState.Checked))
        clear = QPushButton("Clear selection")
        clear.setAutoDefault(False)
        clear.clicked.connect(lambda: self._check_channels(Qt.CheckState.Unchecked))
        actions.addWidget(select_all)
        actions.addWidget(clear)
        actions.addStretch()
        if self.capabilities.has_channels and not self._channels_known:
            for widget in (self.channels, select_all, clear):
                widget.hide()
        channel_layout.addLayout(actions)
        self.channel_status = _state_label()
        channel_layout.addWidget(self.channel_status)
        root.addWidget(self.channel_group)
        self.channel_group.setVisible(self.capabilities.has_channels)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.apply_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.apply_button.setText("Apply")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancel")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        function = normalize_function(self._current.get("function") or "VOLT:DC")
        _select(self.function, function)
        self._form = form
        self.function.currentIndexChanged.connect(self._update_function)
        self.nplc.currentIndexChanged.connect(self._update_scan_autozero)
        self.channels.itemChanged.connect(self._update_apply)
        self.temperature_mode.currentIndexChanged.connect(self._temperature_mode_changed)
        self._update_function()

    def _checked_channels(self):
        return [
            self.channels.item(index).data(Qt.ItemDataRole.UserRole)
            for index in range(self.channels.count())
            if self.channels.item(index).checkState() == Qt.CheckState.Checked
        ]

    def _check_channels(self, state):
        for index in range(self.channels.count()):
            self.channels.item(index).setCheckState(state)

    def _update_apply(self):
        self.apply_button.setEnabled(
            not self.capabilities.has_channels or not self._channels_known or bool(self._checked_channels())
        )

    def _update_scan_autozero(self):
        if self.model_name != "34970A":
            return
        function = self.function.currentData()
        forced = autozero_forced_off(self.model_name, function, self.nplc.currentData())
        if forced:
            self._autozero_before_fast.setdefault(function, self.autozero.currentData())
            _select(self.autozero, False)
        elif function in self._autozero_before_fast:
            _select(self.autozero, self._autozero_before_fast.pop(function))
        self.autozero.setEnabled(supports_autozero(self.model_name, function) and not forced)
        self.autozero.setToolTip(
            "Auto zero is fixed to Off below 1 PLC for this function."
            if forced
            else "Select Once to measure the internal zero before acquisition starts."
        )

    def _measurement_selection(self, function=None):
        extra = {}
        function = function or self.function.currentData()
        if function in ("VOLT:AC", "CURR:AC") and self.bandwidth.currentData() is not None:
            extra["ac_band"] = self.bandwidth.currentData()
        if function in ("FREQ", "PER") and self.gate.currentData() is not None:
            extra["gate"] = self.gate.currentData()
        if function == "TEMP":
            kind = self.temperature_mode.currentData()
            if self.model_name == "34410A" and kind in ("PT", "4W PT"):
                extra["temperature_sensor"] = f"{kind}{self.rtd_resistance.value():.10g}"
            elif self.temperature_sensor.currentData() is not None:
                extra["temperature_sensor"] = self.temperature_sensor.currentData()
        autozero = self.autozero.currentData() if self.autozero.isEnabled() else None
        if autozero_forced_off(self.model_name, function, self.nplc.currentData()):
            autozero = False
        result = {
            "range_value": self.range.currentData(),
            "nplc": self.nplc.currentData(),
            "autozero": autozero,
            "high_impedance": self.impedance.currentData(),
            "extra": extra,
            "threshold": self.threshold.currentData() if function == "CONT" else None,
        }
        if not self.capabilities.has_channels or self._channels_known:
            result["channels"] = self._checked_channels()
        elif self._draft_channels is not None:
            result["channels"] = list(self._draft_channels)
        return result

    def _temperature_mode_changed(self, index=-1, *, sensor=None):
        kind = self.temperature_mode.currentData()
        self.temperature_sensor.clear()
        custom_rtd = self.model_name == "34410A" and kind in ("PT", "4W PT")
        if custom_rtd:
            if sensor and sensor.startswith(kind):
                self.rtd_resistance.setValue(float(sensor[len(kind) :]))
        elif kind:
            for value in temperature_sensors(self.model_name):
                if value.startswith(kind):
                    display = value.removeprefix("4W ")
                    self.temperature_sensor.addItem(_THERMISTOR_LABELS.get(display, display), value)
        _select(self.temperature_sensor, sensor)
        self.temperature_sensor.setEnabled(bool(kind))
        temperature = self.function.currentData() == "TEMP"
        self._form.setRowVisible(self.rtd_resistance, temperature and custom_rtd)
        self._form.setRowVisible(self.temperature_sensor, temperature and not custom_rtd)
        if temperature and self.model_name == "34410A":
            adjustable = bool(kind) and supports_autozero(self.model_name, "TEMP", kind)
            self.autozero.setEnabled(adjustable)
            if not adjustable:
                _select(self.autozero, True if kind else None)

    def _update_function(self):
        if self._shown_function:
            self._selections[self._shown_function] = self._measurement_selection(self._shown_function)
        function = self.function.currentData()
        self._shown_function = function
        original_function = normalize_function(self._current.get("function") or "VOLT:DC")
        current = self._selections.get(function)
        if current is None:
            if function == original_function:
                current = self._current
            else:
                current = self._saved_for_function(function) if self._saved_for_function else {}

        ranges = self.capabilities.ranges[function]
        self.range.clear()
        continuity_34970 = self.model_name == "34970A" and function == "CONT"
        self.range.addItem("100 Ω (fixed)" if continuity_34970 else "Use instrument setting", None)
        if ranges:
            if not (self.capabilities.has_channels and function in ("FREQ", "PER")):
                self.range.addItem("Auto", "AUTO")
            unit = "V" if function in ("FREQ", "PER") else FUNCTIONS[function].unit
            for value in ranges:
                divisor, suffix = range_display_unit(value, unit)
                self.range.addItem(f"{value / divisor:g} {suffix}", value)
        _select(self.range, current.get("range_value"))
        self.range.setEnabled(bool(ranges))

        integration = FUNCTIONS[function].integration
        with QSignalBlocker(self.nplc):
            self.nplc.clear()
            self.nplc.addItem("0.02 (fixed)" if continuity_34970 else "Use instrument setting", None)
            if integration:
                for value in self.capabilities.nplc:
                    if self.model_name == "34970A" and function == "TEMP" and value in (0.1, 50):
                        continue
                    self.nplc.addItem(f"{value:g}", value)
            _select(self.nplc, current.get("nplc"))
        self.nplc.setEnabled(integration)

        autozero = supports_autozero(self.model_name, function)
        _select(self.autozero, current.get("autozero") if autozero else None)
        self.autozero.setEnabled(autozero)
        self._update_scan_autozero()
        high_z = function == "VOLT:DC"
        _select(self.impedance, current.get("high_impedance") if high_z else None)
        self.impedance.setEnabled(high_z)

        extra = current.get("extra") or {}
        _select(self.bandwidth, extra.get("ac_band", current.get("ac_band")))
        _select(self.gate, extra.get("gate", current.get("gate")))
        sensor = extra.get("temperature_sensor", current.get("temperature_sensor"))
        kind = next((kind for _, kind in self._temperature_modes if sensor and sensor.startswith(kind)), None)
        _select(self.temperature_mode, kind)
        self._temperature_mode_changed(sensor=sensor)
        _select(self.threshold, current.get("threshold") or 10)
        self._form.setRowVisible(self.bandwidth, function in ("VOLT:AC", "CURR:AC"))
        self._form.setRowVisible(self.gate, function in ("FREQ", "PER"))
        self._form.setRowVisible(self.temperature_mode, function == "TEMP")
        self._form.setRowVisible(self.threshold, function == "CONT")

        if self.capabilities.has_channels:
            supported = sorted(set(self._channels_by_function.get(function, ())))
            chosen = current.get("channels")
            if chosen is None and current.get("channel") is not None:
                chosen = [current["channel"]]
            self._draft_channels = chosen
            if chosen is None:
                chosen = [
                    channel for channel in (self._current.get("channels") or ()) if channel in supported
                ] or supported[:1]
            self.channels.clear()
            for channel in supported:
                item = QListWidgetItem(str(channel), self.channels)
                item.setData(Qt.ItemDataRole.UserRole, channel)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked if channel in chosen else Qt.CheckState.Unchecked)
            if not self._channels_known:
                self.channel_status.setText("Connect the instrument to select channels.")
            else:
                self.channel_status.setText("" if supported else "No channels support this function.")
        self._update_apply()

    def accept(self):
        if self.capabilities.has_channels and self._channels_known and not self._checked_channels():
            return
        self._result = self._measurement_selection() | {
            "function": self.function.currentData(),
            "count": self.count.value(),
            "pause": self.pause.value(),
            "record_csv": self.record_csv.isChecked(),
        }
        super().accept()

    def result_config(self):
        config = self._result.copy()
        if "channels" in config:
            config["channels"] = config["channels"].copy()
        config["extra"] = config["extra"].copy()
        return config

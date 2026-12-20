"""Choose an interface, verify one instrument asynchronously, then name it."""

import re
from functools import partial
from ipaddress import IPv4Address

from PySide6.QtCore import QObject, QRunnable, QSignalBlocker, Qt, QThreadPool, Signal, Slot
from PySide6.QtGui import QIntValidator
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
)

from dmm_monitor.capabilities import MODELS, SERIAL_PROFILES, SerialSettings, validate_serial_settings
from dmm_monitor.device_names import suggested_label
from dmm_monitor.device_profiles import normalized_resource
from dmm_monitor.gpib_diagnostics import gpib_adapter_hint
from dmm_monitor.instruments import discover_resources, parse_identity, probe
from dmm_monitor.transport import gpib_instrument, is_xe_usb, serial_port

_INTERFACES = {
    "serial": ("Serial · RS-232 / USB CDC", "COM port", "COM3"),
    "gpib": ("GPIB · VISA / USB–GPIB adapter", "GPIB address", "22 or GPIB0::22::INSTR"),
    "usb": ("USB · VISA", "Resource", "USB0::0x0957::0x0607::MY12345678::INSTR"),
    "lan": ("LAN · TCP/IP", "Host or VISA", "192.168.1.10 or TCPIP0::dmm.local::inst0::INSTR"),
}

_STYLE = """
QDialog { background: #101927; }
QLabel, QCheckBox { color: #c4d7e7; }
QLabel#status { background: #0b1521; border-radius: 4px; padding: 0 12px; }
QFrame#serial { background: #142334; border: 1px solid #33495e; border-radius: 6px; }
QFrame#divider { background: #34495c; }
QComboBox, QLineEdit#name {
    color: #edf5ff; background: #0c1623; border: 1px solid #486079;
    border-radius: 4px; padding: 5px 8px; min-height: 22px;
}
QComboBox:focus, QLineEdit#name:focus { border-color: #65e9ce; }
QComboBox QLineEdit { color: #edf5ff; background: transparent; }
QComboBox QAbstractItemView { background: #192a3a; color: #edf5ff; }
QLineEdit#name:disabled { background: #141f2f; border-color: #31465b; }
QPushButton {
    background: #1d3146; color: #edf5ff; border: 1px solid #476078;
    border-radius: 4px; padding: 5px 14px; min-height: 22px; min-width: 62px;
}
QPushButton:hover { background: #284660; }
QPushButton:focus { border-color: #65e9ce; }
QPushButton#primary { background: #65e9ce; border-color: #65e9ce; color: #0b2230; font-weight: 600; }
QPushButton#primary:hover { background: #8bf3de; }
QPushButton:pressed { background: #39687c; }
QPushButton:disabled, QPushButton#primary:disabled {
    color: #8196a8; background: #182638; border-color: #33475b;
}
"""
_COMPACT_STYLE = """
QComboBox, QLineEdit#name, QPushButton { min-height: 18px; padding: 3px 8px; }
"""


def _interface(resource):
    if serial_port(resource):
        return "serial"
    prefix = resource.partition("::")[0].upper().rstrip("0123456789")
    if prefix == "GPIB":
        return "gpib" if gpib_instrument(resource) else None
    return {"USB": "usb", "TCPIP": "lan"}.get(prefix)


def _lan_resource(text):
    match = re.fullmatch(
        r"TCPIP[0-9]*::([^:\s]+)(?:(?:::[^:\s]+)?::INSTR|::([0-9]{1,5})::SOCKET|::inst[0-9]+)?",
        text,
        re.I,
    )
    host = match[1] if match else text
    if match and match[2] and not 1 <= int(match[2]) <= 65535:
        raise ValueError("Enter a TCP port from 1 to 65535.")
    if re.fullmatch(r"[0-9.]+", host):
        try:
            IPv4Address(host)
        except ValueError as exc:
            raise ValueError("Enter a valid IPv4 address.") from exc
    elif not all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part, re.I)
        for part in host.removesuffix(".").split(".")
    ):
        raise ValueError("Enter a hostname, IPv4 address or TCPIP resource.")
    return text if match else f"TCPIP0::{host}::inst0::INSTR"


def _address(interface, text, boards=()):
    """Expand common shortcuts to the same addresses used by the registry."""
    if not text.isprintable():
        raise ValueError("Use a single-line address.")
    if interface == "serial" and (port := serial_port(text)):
        return port
    if interface == "gpib":
        if re.fullmatch(r"[0-9]{1,2}", text):
            if len(boards) > 1:
                raise ValueError(
                    f"Choose a bus by entering a full address, such as {boards[0]}::{text}::INSTR."
                )
            board = boards[0] if boards else "GPIB0"
            text = f"{board}::{text}::INSTR"
        if address := gpib_instrument(text):
            return address
        raise ValueError("Enter a GPIB address from 0 to 30 or a full GPIB resource.")
    if interface == "usb" and re.fullmatch(r"USB\d*(?:::[^:\s]+)+::INSTR", text, re.I):
        return text
    if interface == "lan":
        return _lan_resource(text)
    raise ValueError(f"Enter a valid address, for example {_INTERFACES[interface][2]}.")


def _discover_connections():
    resources = discover_resources(include_gpib_interfaces=True)
    if any(name.upper().startswith("GPIB") for name in resources):
        return resources, ""
    return resources, gpib_adapter_hint()


def _identify(selection):
    """Keep the identity tied to the exact settings used on the worker thread."""
    profile = selection["profile"]
    expected = profile.split()[0] if profile else None
    resource = selection["resource"]
    identity, model = probe(resource, expected, selection["serial_settings"])
    maker, _, serial, firmware = parse_identity(identity)
    verified = dict(selection, identity=identity, model=model)
    if model == "34970A" and is_xe_usb(resource):
        return (
            verified,
            f"{maker}  ·  34970A via 34970XE USB\nHP firmware  {firmware}     USB serial  {resource.split('::')[3]}",
        )
    return verified, f"{maker}  ·  {model}\nSerial  {serial}      Firmware  {firmware}"


class _Signals(QObject):
    finished = Signal(int, object, str)


class _Job(QRunnable):
    """A worker owns only the operation and its signal, never the dialog."""

    def __init__(self, revision, operation):
        super().__init__()
        self.revision = revision
        self.operation = operation
        self.signals = _Signals()

    def run(self):
        try:
            result = self.operation()
        except Exception as error:
            self.signals.finished.emit(self.revision, None, str(error) or type(error).__name__)
        else:
            self.signals.finished.emit(self.revision, result, "")


def _combo(entries=(), *, editable=False):
    combo = QComboBox()
    combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
    if editable:
        combo.setEditable(True)
        combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
    for caption, value in entries:
        combo.addItem(caption, value)
    return combo


class ConnectionDialog(QDialog):
    def __init__(
        self, resource_list, saved=None, parent=None, *, in_use=(), label="", editing=False, existing_names=()
    ):
        super().__init__(parent)
        saved = saved or {}
        self.setWindowTitle("Edit connection" if editing else "Add instrument")
        compact = self.screen().availableGeometry().height() < 580
        self.setStyleSheet(_STYLE + (_COMPACT_STYLE if compact else ""))
        self.setFixedWidth(560)
        self._existing_names = tuple(existing_names)
        self._original_label = label.strip() if editing else ""
        self._in_use = {normalized_resource(address) for address in in_use if address}
        self._resources, self._boards = self._available(resource_list)
        self._gpib_hint = ""
        address = (saved.get("resource") or "").strip()
        if not _interface(address):
            address = next(iter(self._resources), "")
        self._kind = _interface(address) or "serial"
        self._drafts = {self._kind: address} if address else {}
        self._revision = 0
        self._tested = None
        self._testing = False
        self._result = {}
        self._closed = False
        self._auto_discover = not resource_list

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 20, 20, 18)
        root.setSpacing(14)
        address_grid = QGridLayout()
        address_grid.setSpacing(10)
        address_grid.setColumnMinimumWidth(0, 94)
        address_grid.setColumnStretch(1, 1)
        self.interface = _combo((value[0], key) for key, value in _INTERFACES.items())
        self.interface.setCurrentIndex(self.interface.findData(self._kind))
        self.resource = _combo(editable=True)
        self.resource.setCompleter(None)
        self.address_caption = QLabel()
        self.refresh = QPushButton("Refresh")
        self.refresh.setAutoDefault(False)
        address_grid.addWidget(QLabel("Interface"), 0, 0)
        address_grid.addWidget(self.interface, 0, 1)
        address_grid.addWidget(self.address_caption, 1, 0)
        address_row = QHBoxLayout()
        address_row.setSpacing(10)
        address_row.addWidget(self.resource, 1)
        address_row.addWidget(self.refresh)
        address_grid.addLayout(address_row, 1, 1)
        root.addLayout(address_grid)
        self.serial_group = self._serial_controls(saved)
        root.addWidget(self.serial_group)

        verify = QVBoxLayout()
        verify.setSpacing(8)
        self.test_button = QPushButton("Test")
        self.test_button.setAutoDefault(False)
        self.status = QLabel()
        self.status.setObjectName("status")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.status.setWordWrap(True)
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.status.setFixedHeight(self.status.fontMetrics().lineSpacing() * 3 + 6)
        verify.addWidget(self.test_button)
        verify.addWidget(self.status)
        root.addLayout(verify)

        name_row = QHBoxLayout()
        name_row.setSpacing(10)
        caption = QLabel("Display name")
        caption.setMinimumWidth(94)
        self.name = QLineEdit()
        self.name.setObjectName("name")
        self.name.setMaxLength(120)
        self.name.setPlaceholderText("Available after a successful test")
        name_row.addWidget(caption)
        name_row.addWidget(self.name, 1)
        root.addLayout(name_row)
        divider = QFrame()
        divider.setObjectName("divider")
        divider.setFixedHeight(1)
        root.addWidget(divider)
        actions = QHBoxLayout()
        actions.addStretch()
        cancel = QPushButton("Cancel")
        cancel.setAutoDefault(False)
        self.connect_button = QPushButton("Save && connect" if editing else "Add")
        self.connect_button.setObjectName("primary")
        actions.addWidget(cancel)
        actions.addWidget(self.connect_button)
        root.addLayout(actions)

        if compact:
            root.setContentsMargins(14, 10, 14, 10)
            root.setSpacing(8)
            address_grid.setVerticalSpacing(6)
            verify.setSpacing(4)
            self.serial_group.layout().setVerticalSpacing(3)
            self.serial_group.layout().setContentsMargins(10, 6, 10, 6)

        cancel.clicked.connect(self.reject)
        self.connect_button.clicked.connect(self.accept)
        self.name.textChanged.connect(self._update_add)
        self.test_button.clicked.connect(self._test)
        self.refresh.clicked.connect(self._discover)
        self.resource.currentTextChanged.connect(self._invalidate)
        self.interface.currentIndexChanged.connect(self._change_interface)
        self._show_interface()

    def _serial_controls(self, saved):
        panel = QFrame()
        panel.setObjectName("serial")
        grid = QGridLayout(panel)
        grid.setContentsMargins(14, 12, 14, 12)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(6)
        self.profile = _combo([(key, key) for key in SERIAL_PROFILES] + [("Custom", None)])
        rates = (300, 600, 1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600)
        self.baud = _combo(((str(rate), rate) for rate in rates), editable=True)
        self.baud.setCompleter(None)
        self.baud.lineEdit().setValidator(QIntValidator(300, 921600, self.baud))
        self.bits = _combo((str(n), n) for n in (7, 8))
        self.parity = _combo((("None", "N"), ("Even", "E"), ("Odd", "O")))
        self.stop_bits = _combo((str(n), n) for n in (1, 2))
        self.flow = _combo(
            (("None", "NONE"), ("XON/XOFF", "XON/XOFF"), ("RTS/CTS", "RTS/CTS"), ("DSR/DTR", "DSR/DTR"))
        )
        self.dtr = QCheckBox("DTR")
        self.rts = QCheckBox("RTS")
        grid.addWidget(QLabel("Preset"), 0, 0, 1, 2)
        grid.addWidget(self.profile, 1, 0, 1, 2)
        grid.addWidget(QLabel("Baud rate"), 0, 2, 1, 2)
        grid.addWidget(self.baud, 1, 2, 1, 2)
        for column, (title, field, stretch) in enumerate(
            (
                ("Data bits", self.bits, 2),
                ("Parity", self.parity, 2),
                ("Stop bits", self.stop_bits, 2),
                ("Flow control", self.flow, 3),
            )
        ):
            grid.setColumnStretch(column, stretch)
            grid.addWidget(QLabel(title), 2, column)
            grid.addWidget(field, 3, column)
        grid.addWidget(self.dtr, 4, 0)
        grid.addWidget(self.rts, 4, 1)
        model = MODELS.get(saved.get("model"))
        default = model.serial_profile if model else None
        profile = saved.get("profile")
        if profile not in SERIAL_PROFILES:
            profile = default or self.profile.currentData()
        settings = SERIAL_PROFILES[profile]
        if saved.get("serial_settings"):
            settings = validate_serial_settings(saved["serial_settings"])
            if not saved.get("profile") or settings != SERIAL_PROFILES.get(profile):
                profile = None
        self.profile.setCurrentIndex(self.profile.findData(profile))
        self._set_serial_fields(settings)
        self.profile.currentIndexChanged.connect(self._preset_changed)
        for field in (self.baud, self.bits, self.parity, self.stop_bits, self.flow):
            field.currentTextChanged.connect(self._custom_settings)
        self.dtr.toggled.connect(self._custom_settings)
        self.rts.toggled.connect(self._custom_settings)
        return panel

    def _set_serial_fields(self, settings):
        with QSignalBlocker(self.baud):
            self.baud.setCurrentIndex(self.baud.findData(settings.baudrate))
            if self.baud.currentIndex() < 0:
                self.baud.setCurrentText(str(settings.baudrate))
        for field, value in (
            (self.bits, settings.data_bits),
            (self.parity, settings.parity),
            (self.stop_bits, settings.stop_bits),
            (self.flow, settings.flow),
        ):
            with QSignalBlocker(field):
                field.setCurrentIndex(field.findData(value))
        for field, checked in ((self.dtr, settings.dtr), (self.rts, settings.rts)):
            with QSignalBlocker(field):
                field.setChecked(checked)

    def _preset_changed(self):
        if profile := self.profile.currentData():
            self._set_serial_fields(SERIAL_PROFILES[profile])
        self._invalidate()

    def _custom_settings(self):
        with QSignalBlocker(self.profile):
            self.profile.setCurrentIndex(self.profile.findData(None))
        self._invalidate()

    def _available(self, resources):
        seen = self._in_use.copy()
        result = []
        boards = set()
        for address in resources or ():
            key = normalized_resource(address)
            kind = _interface(address)
            if kind == "gpib" or re.fullmatch(r"GPIB[0-9]+::INTFC", key):
                boards.add(key.partition("::")[0])
            if key not in seen and kind:
                result.append(serial_port(address) or address)
                seen.add(key)
        return result, sorted(boards)

    def _change_interface(self):
        self._drafts[self._kind] = self.resource.currentText()
        self._kind = self.interface.currentData()
        self._show_interface()

    def _show_interface(self):
        _, title, _ = _INTERFACES[self._kind]
        self.address_caption.setText(title)
        self.serial_group.setVisible(self._kind == "serial")
        self._fill_resources(self._drafts.get(self._kind))
        self._invalidate()
        self.layout().activate()
        self.setFixedHeight(self.sizeHint().height())

    def _fill_resources(self, current):
        example = _INTERFACES[self._kind][2]
        if self._kind == "gpib" and self._boards:
            example = ("22 or " if len(self._boards) == 1 else "") + self._boards[0] + "::22::INSTR"
        self.resource.lineEdit().setPlaceholderText(example)
        addresses = [r for r in self._resources if _interface(r) == self._kind]
        with QSignalBlocker(self.resource):
            self.resource.clear()
            self.resource.addItems(addresses)
            if current is not None:
                self.resource.setCurrentIndex(self.resource.findText(current))
                if self.resource.currentIndex() < 0:
                    self.resource.setCurrentText(current)

    def _selection(self):
        text = self.resource.currentText().strip()
        if not text:
            return None
        if normalized_resource(text) in self._in_use:
            raise ValueError("This address is already assigned to another instrument.")
        resource = _address(self._kind, text, self._boards)
        if normalized_resource(resource) in self._in_use:
            raise ValueError("This address is already assigned to another instrument.")
        profile = serial = None
        if self._kind == "serial":
            baud = self.baud.currentText()
            if not re.fullmatch(r"[0-9]{3,6}", baud) or not 300 <= int(baud) <= 921600:
                raise ValueError("Enter a baud rate from 300 to 921600.")
            serial = SerialSettings(
                int(baud),
                self.bits.currentData(),
                self.parity.currentData(),
                self.stop_bits.currentData(),
                self.flow.currentData(),
                self.dtr.isChecked(),
                self.rts.isChecked(),
            )
            profile = self.profile.currentData()
        return dict(resource=resource, profile=profile, serial_settings=serial)

    def _message(self, text, color="#b5cfe3"):
        self.status.setText(text)
        self.status.setToolTip(text)
        self.status.setStyleSheet(f"color: {color};")

    def _invalidate(self):
        self._revision += 1
        self._tested = None
        self.name.clear()
        self.name.setEnabled(False)
        self._update_add()
        self.test_button.setEnabled(False)
        self.test_button.setDefault(True)
        try:
            selection = self._selection()
        except ValueError as error:
            self._message(str(error), "#ffaf99")
            return
        if self._testing:
            self._message("Waiting for the previous test to finish…")
        elif not selection and self._kind == "gpib" and self._boards:
            self._message(
                f"VISA detected {', '.join(self._boards)}. Enter the meter's address.\n"
                "Check the meter's GPIB interface and SCPI language."
            )
        elif not selection and self._kind == "gpib":
            self._message(
                self._gpib_hint
                or "No GPIB bus listed. Check the adapter driver and VISA.\n"
                "Click Refresh or enter the meter's address manually."
            )
        elif not selection:
            self._message("Select an address or enter one manually.")
        else:
            self.test_button.setEnabled(True)
            if self._kind == "gpib":
                self._message(f"Test sends *IDN? to {selection['resource']}.")
            else:
                self._message("Test sends *IDN? to identify the instrument.")

    def _update_add(self):
        label = self.name.text().strip()
        self.connect_button.setEnabled(bool(self._tested and label and label.isprintable()))

    def showEvent(self, event):
        super().showEvent(event)
        if self._closed:
            self._result = {}
            self._invalidate()
        self._closed = False
        if self._auto_discover:
            self._auto_discover = False
            self._discover()

    def _start(self, operation, callback):
        job = _Job(self._revision, operation)
        job.signals.finished.connect(callback, Qt.ConnectionType.QueuedConnection)
        QThreadPool.globalInstance().start(job)

    def _discover(self):
        self.refresh.setEnabled(False)
        self.refresh.setText("Searching…")
        self._start(_discover_connections, self._discovered)

    @Slot(int, object, str)
    def _discovered(self, revision, discovery, error):
        self.refresh.setText("Refresh")
        self.refresh.setEnabled(True)
        if self._closed:
            return
        current = self.resource.currentText()
        untouched = revision == self._revision and not self._testing and not self._tested
        if not error:
            resources, self._gpib_hint = discovery
            # A late bus discovery must never redirect a typed numeric
            # address or change the target of an identification in flight.
            if self._kind == "gpib" and re.fullmatch(r"[0-9]{1,2}", current.strip()):
                try:
                    current = _address("gpib", current.strip(), self._boards)
                except ValueError:
                    pass
            self._resources, self._boards = self._available(resources)
            self._fill_resources(current if current or not untouched else None)
        if not self._testing and not self._tested and self._kind == "gpib" and not error:
            self._invalidate()
        elif untouched and not current:
            self._invalidate()
            if error:
                self._message(f"Discovery failed. Enter the address manually.\n{error}", "#ffaf99")
            elif not self.resource.count() and self._kind != "gpib":
                self._message("No free addresses found for this interface. Enter an address manually.")

    def _test(self):
        if self._testing or not self.test_button.isEnabled():
            return
        self._invalidate()
        if not self.test_button.isEnabled():
            return
        self._testing = True
        self.test_button.setEnabled(False)
        self._message("Checking instrument identity…")
        self._start(partial(_identify, self._selection()), self._tested_reply)

    @Slot(int, object, str)
    def _tested_reply(self, revision, reply, error):
        self._testing = False
        if self._closed:
            return
        if revision != self._revision:
            self._invalidate()
            return
        self.test_button.setEnabled(True)
        if error:
            self._message(f"Test failed. {error}", "#ffaf99")
            return
        self._tested, message = reply
        self._message(message, "#65e9ce")
        self.name.setEnabled(True)
        self.name.setText(
            self._original_label or suggested_label(self._tested["model"], self._existing_names)
        )
        self.name.setFocus()
        self.name.selectAll()
        self.connect_button.setDefault(True)

    def accept(self):
        if self._tested and self.connect_button.isEnabled():
            self._result = dict(self._tested, label=self.name.text().strip())
            super().accept()

    def done(self, result):
        self._closed = True
        self._revision += 1
        super().done(result)

    def result_config(self):
        return self._result.copy()

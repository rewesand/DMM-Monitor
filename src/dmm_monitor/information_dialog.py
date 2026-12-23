"""Information dialog pinned to one roster entry. All I/O stays on its worker."""

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
)

from dmm_monitor.connection_dialog import _STYLE, _interface
from dmm_monitor.device_profiles import serial_number
from dmm_monitor.instruments import InstrumentError, parse_identity
from dmm_monitor.local_api import ApiError
from dmm_monitor.transport import is_xe_usb

_UNAVAILABLE = "Unavailable"
_FIELDS = (
    ("manufacturer", "Manufacturer"),
    ("model", "Model"),
    ("serial", "Serial number"),
    ("firmware", "Firmware"),
    ("interface", "Interface"),
    ("resource", "VISA address"),
    ("terminals", "Input terminals"),
    ("line_reference", "ADC line reference"),
    ("hours", "Elapsed Time Hours"),
    ("temperature", "Internal temperature"),
    ("count", "Calibration count"),
    ("security", "Calibration protection"),
    ("message", "Stored message"),
    ("date", "Calibration date"),
    ("certificate", "Certificate"),
)


def _connection_type(saved):
    resource = saved.get("resource", "")
    if is_xe_usb(resource):
        return "USB · VISA via 34970XE"
    if _interface(resource) == "serial":
        return saved.get("profile") or "Serial"
    return {"usb": "USB · VISA", "gpib": "GPIB · VISA", "lan": "LAN · TCP/IP"}.get(
        _interface(resource), _UNAVAILABLE
    )


class InformationDialog(QDialog):
    def __init__(self, node, name, parent=None):
        super().__init__(parent)
        self.node = node
        self.setObjectName("instrumentInformation")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(f"Information · {name}")
        self.setStyleSheet(
            _STYLE
            + """
            QLabel[heading="true"] { color: #65e9ce; font-weight: 600; }
            QLabel[field="true"] { color: #edf5ff; }
            QLabel[caption="true"] { color: #a0b7cb; }
            QLabel#status { padding: 8px 12px; }
        """
        )
        self.setFixedWidth(min(570, self.screen().availableGeometry().width() - 24))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(12)
        self.fields = {}
        grid = QGridLayout()
        grid.setHorizontalSpacing(22)
        grid.setVerticalSpacing(4 if self.screen().availableGeometry().height() < 660 else 7)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)
        row = 0
        for key, title in _FIELDS:
            if key in ("manufacturer", "terminals", "count"):
                heading = QLabel(
                    {"manufacturer": "Instrument", "terminals": "Operating details", "count": "Calibration"}[
                        key
                    ]
                )
                heading.setProperty("heading", True)
                if row:
                    heading.setContentsMargins(0, 7, 0, 0)
                grid.addWidget(heading, row, 0, 1, 2)
                row += 1
            caption = QLabel(title)
            caption.setProperty("caption", True)
            grid.addWidget(caption, row, 0, Qt.AlignmentFlag.AlignTop)
            field = QLabel(_UNAVAILABLE)
            field.setProperty("field", True)
            field.setObjectName("info_" + key)
            field.setAccessibleDescription(title)
            field.setTextFormat(Qt.TextFormat.PlainText)
            field.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
            )
            field.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            field.setWordWrap(True)
            grid.addWidget(field, row, 1)
            self.fields[key] = field
            row += 1
        self.fields["count"].setToolTip("Counts individual adjustment points. One service can add many.")
        self.fields["message"].setToolTip("Free text stored in the instrument, shown as reported.")
        self.fields["hours"].setToolTip("Cumulative operating hours on verified firmware. Read when Ready.")
        self.fields["line_reference"].setToolTip("Nominal AC line reference used for ADC integration.")
        self.fields["temperature"].setToolTip("No verified internal temperature query for this model.")
        self.status = QLabel()
        self.status.setObjectName("status")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setFixedHeight(3 * self.status.fontMetrics().lineSpacing() + 16)
        layout.addWidget(self.status)
        buttons = QHBoxLayout()
        buttons.addStretch()
        self.refresh = QPushButton("Refresh")
        self.refresh.setObjectName("info_refresh")
        self.refresh.setAutoDefault(False)
        self.refresh.clicked.connect(self._request)
        buttons.addWidget(self.refresh)
        close = QPushButton("Close")
        close.setObjectName("primary")
        close.setDefault(True)
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        self._error = ""
        self._state = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._sync)
        self.timer.start(150)
        self.finished.connect(self.timer.stop)
        if node.phase == "ready":
            self._request()
        else:
            self._sync()

    def _request(self):
        self._error = ""
        try:
            self.node.request_information()
        except (ApiError, OSError, RuntimeError) as exc:
            self._error = str(exc)
        self._sync()

    def _sync(self):
        node = self.node
        if node.want_close or (node.hub and node.hub.devices.get(node.device_id) is not node):
            self.reject()
            return
        info = node.information
        enabled = node.can_read_information()
        state = (node.phase, node.model, node.identity, node.information_pending, info, enabled, self._error)
        if state == self._state:
            return
        self._state = state
        saved = node.saved_connection()
        resource = saved.get("resource") or ""
        identity = saved.get("identity", "")
        if node.identity and node.selection.get("resource") == resource:
            identity = node.identity
        if info and info.resource == resource and serial_number(info.identity) == serial_number(identity):
            identity = info.identity
        else:
            info = None
        model = saved.get("model", "")
        maker = serial = firmware = ""
        if identity:
            try:
                _, model, serial, firmware = parse_identity(identity)
                maker = identity.partition(",")[0].strip()
                if not serial_number(identity):
                    serial = ""
            except InstrumentError:
                pass
        values = dict(
            manufacturer=maker,
            model=model,
            serial=serial,
            firmware=firmware,
            interface=_connection_type(saved),
            resource=resource,
        )
        if info:
            if info.count is not None:
                values["count"] = str(info.count)
            if info.secured is not None:
                values["security"] = "Secured" if info.secured else "Unsecured"
            values["message"] = info.message
            values["terminals"] = info.terminals
            values["line_reference"] = info.line_reference
            values["hours"] = info.hours
        for key, field in self.fields.items():
            field.setText(values.get(key) or _UNAVAILABLE)
        self.refresh.setEnabled(enabled)
        if node.information_pending:
            status = "Reading instrument information…"
        elif self._error:
            status = self._error
        elif node.phase == "running":
            status = "Acquisition active. Refresh is available when the instrument is Ready."
        elif node.phase not in ("ready", "offline"):
            status = "Instrument busy. Showing saved information."
        elif node.phase == "ready" and node.self_test_result and node.self_test_result.reconnect:
            status = "Check the instrument after the self-test, then reconnect before refreshing."
        elif info and info.error:
            status = info.error
            if info.reconnect and node.link:
                status += " Reconnect before measuring."
        elif node.phase == "offline":
            status = "Offline. " + (
                "Refresh reads USB identity and calibration. Operating details require Ready."
                if enabled
                else "Refresh is available when connected and Ready."
            )
        else:
            status = "Ready." if enabled else "Calibration information unavailable."
        if info and info.count is not None and not node.information_pending:
            status += f"\nLast read {info.timestamp}"
        self.status.setText(status)
        self.status.setToolTip(status)

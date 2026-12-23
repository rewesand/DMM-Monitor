"""Explicit consent and progress for one instrument and one idle session."""

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QCheckBox, QDialog, QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout

from dmm_monitor.connection_dialog import _STYLE
from dmm_monitor.self_test import PROFILES


class SelfTestDialog(QDialog):
    def __init__(self, node, name, parent=None):
        super().__init__(parent)
        self.node = node
        self.link = node.link
        self.session = node.session
        self.started = False
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setObjectName("selfTestDialog")
        self.setWindowTitle(f"Self-Test · {name}")
        self.setStyleSheet(
            _STYLE
            + """
            QLabel#target { color: #65e9ce; font-weight: 600; }
            QLabel#warning { color: #ffce90; }
            QLabel#self_test_status { background: #0b1521; border-radius: 4px; padding: 12px; }
            QProgressBar { background: #263d50; border: 0; }
            QProgressBar::chunk { background: #65e9ce; }
        """
        )
        self.setFixedWidth(min(550, self.screen().availableGeometry().width() - 24))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(14)

        def label(key, text):
            widget = QLabel()
            widget.setObjectName(key)
            widget.setTextFormat(Qt.TextFormat.PlainText)
            widget.setWordWrap(True)
            widget.setText(text)
            layout.addWidget(widget)
            return widget

        profile = PROFILES[node.model]
        label("target", f"{name}   ·   {node.identity}\n{node.selection.get('resource', '')}")
        label(
            "warning", "De-energize the circuit and disconnect all signals before testing. " + profile.warning
        )
        self.confirm = QCheckBox("All connections are safe and I accept the effects described above.")
        self.confirm.setObjectName("self_test_confirm")
        self.confirm.toggled.connect(self._sync)
        layout.addWidget(self.confirm)
        self.status = label("self_test_status", f"Ready. The test can take up to {profile.timeout} seconds.")
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setFixedHeight(5)
        self.progress.setAccessibleName("Self-Test in progress")
        self.progress.hide()
        layout.addWidget(self.progress)
        row = QHBoxLayout()
        row.addStretch()
        self.cancel = QPushButton("Cancel")
        self.cancel.setDefault(True)
        self.cancel.clicked.connect(self.reject)
        row.addWidget(self.cancel)
        self.start = QPushButton("Run Self-Test")
        self.start.setObjectName("self_test_start")
        self.start.setAutoDefault(False)
        self.start.setEnabled(False)
        self.start.clicked.connect(self._run)
        row.addWidget(self.start)
        layout.addLayout(row)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._sync)
        self.timer.start(100)
        self.finished.connect(self.timer.stop)

    def _run(self):
        if self.started or not self.confirm.isChecked():
            return
        if not self.node.request_self_test(self.link, self.session, confirmed=True):
            self._finish("Not started. Reopen Self-Test when the instrument is Ready.")
            return
        self.started = True
        self.confirm.setEnabled(False)
        self.start.setEnabled(False)
        self.cancel.setEnabled(False)
        self.status.setText("Self-Test in progress…\nKeep all signals disconnected until the test finishes.")
        self.progress.show()
        self.adjustSize()

    def _sync(self):
        node = self.node
        if node.want_close or (node.hub and node.hub.devices.get(node.device_id) is not node):
            self.done(QDialog.DialogCode.Rejected)
            return
        if self.started:
            result = node.self_test_result
            if result is not None:
                text = f"{result.status}\n{result.detail}"
                if result.reconnect:
                    text += " Reconnect before using the instrument."
                self._finish(text)
            elif node.phase != "testing":
                self._finish("Result unknown. Check the instrument before reconnecting.")
        elif self.link is not node.link or self.session is not node.session or not node.can_self_test():
            self._finish("Not started. Reopen Self-Test when the instrument is Ready.")
        else:
            self.start.setEnabled(self.confirm.isChecked())

    def _finish(self, message):
        self.timer.stop()
        self.status.setText(message)
        self.progress.hide()
        self.confirm.setEnabled(False)
        self.start.hide()
        self.cancel.setEnabled(True)
        self.cancel.setText("Close")
        self.cancel.setFocus()
        self.adjustSize()

    def reject(self):
        if not self.started or not self.timer.isActive():
            super().reject()

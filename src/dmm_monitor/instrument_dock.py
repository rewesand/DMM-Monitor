"""Non-modal meter roster. The desktop controller owns all instrument state."""

from collections import Counter, defaultdict

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QDockWidget,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from dmm_monitor.meter_card import INK, MINT, MUTED, InstrumentItem, MeterCard, RackButton, Selector
from dmm_monitor.panel_controls import _font

__all__ = ["InstrumentDock", "InstrumentItem"]

_STYLE = """
QWidget#rack {background: #060f19;}
QScrollArea#meters, QWidget#meterCards {border: none; background: #060f19;}
QScrollBar:vertical {width: 8px; background: #060f19;}
QScrollBar::handle:vertical {background: #486375; border-radius: 3px; min-height: 28px;}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {height: 0;}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {background: transparent;}
QWidget#signalBar QPushButton {
    background: #10202f; color: #d3e4f2; border: 1px solid #37516a; border-radius: 5px;
}
QWidget#signalBar QPushButton:hover, QWidget#signalBar QPushButton:focus {
    background: #1b3548; border-color: #65f0d7;
}
QWidget#signalBar QPushButton#compare {background: #65e9ce; border: 1px solid #65e9ce; color: #09171d;}
QWidget#signalBar QPushButton#compare:hover, QWidget#signalBar QPushButton#compare:focus {
    background: #89ffe5; border-color: white;
}
QWidget#signalBar QPushButton:pressed, QWidget#signalBar QPushButton#compare:pressed {
    background: #2c5361; color: white;
}
QWidget#signalBar QPushButton:disabled, QWidget#signalBar QPushButton#compare:disabled {
    background: #0c1926; color: #718ea1; border-color: #294055;
}
"""
_MENU = (
    ("configure", "Measurement settings…"),
    ("stop", "Stop"),
    ("link", "Disconnect"),
    ("edit", "Edit connection…"),
    None,
    ("rename", "Rename…"),
    ("up", "Move up"),
    ("down", "Move down"),
    ("remove", "Remove…"),
    None,
    ("close", "Hide instruments   Ctrl+I"),
)


class _SignalBar(QWidget):
    """Selection shortcuts affect only the plots. The controller owns the selection."""

    preset = Signal(str)
    layout_requested = Signal(str)

    def __init__(self):
        super().__init__()
        self.setObjectName("signalBar")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._state = None
        column = QVBoxLayout(self)
        summary = QHBoxLayout()
        self.caption = QLabel("On chart")
        self.caption.setStyleSheet(f"color: {INK};")
        summary.addWidget(self.caption)
        self.count = QLabel()
        self.count.setStyleSheet(f"color: {MINT};")
        summary.addWidget(self.count)
        summary.addStretch()
        self.compare = self._button("Compare")
        self.compare.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.compare.setObjectName("compare")
        self.compare.clicked.connect(lambda: self.layout_requested.emit(self._target))
        summary.addWidget(self.compare)
        column.addLayout(summary)
        choices = QHBoxLayout()
        self.presets = {}
        for key, text, width in (
            ("all", "All", 2),
            ("active", "Active only", 5),
            ("first10", "First 10", 4),
        ):
            button = self._button(text)
            button.clicked.connect(lambda checked=False, k=key: self.preset.emit(k))
            self.presets[key] = button
            choices.addWidget(button, width)
        self.presets["active"].setToolTip("Show only the active instrument’s channels")
        column.addLayout(choices)
        self.hide()

    @staticmethod
    def _button(text):
        button = QPushButton(text)
        button.setAutoDefault(False)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        return button

    def sync(self, mode, selected, total, has_active):
        state = mode, selected, total, has_active
        if self._state == state:
            return
        self._state = state
        self.setVisible(bool(mode and total))
        self.count.setText(f"{selected} of {total}")
        self.presets["active"].setEnabled(has_active)
        self._target = "lanes" if mode == "overview" else "overview"
        compare = self._target == "lanes"
        self.compare.setText(f"Compare {selected}" if compare else "Overview")
        self.compare.setEnabled(bool(selected) or not compare)

    def rescale(self, px):
        self.layout().setContentsMargins(px(13), 0, px(10), px(12))
        self.layout().setSpacing(px(7))
        self.caption.setFont(_font(px(19), True))
        self.count.setFont(_font(px(19), True))
        self.compare.setFixedWidth(px(162))
        for button in (self.compare, *self.presets.values()):
            button.setFixedHeight(max(27, px(36)))
            button.setFont(_font(max(13, px(17)), button is self.compare))


class InstrumentDock(QDockWidget):
    selected = Signal(str)
    action = Signal(str)
    color_requested = Signal(str)
    signal_toggled = Signal(object)
    channel_rename_requested = Signal(object)
    signal_preset = Signal(str)
    layout_requested = Signal(str)

    def __init__(self, parent):
        super().__init__("Instruments", parent)
        self.setObjectName("instruments")
        self.setTitleBarWidget(QWidget())
        self.setFeatures(QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)
        self.setAllowedAreas(Qt.DockWidgetArea.RightDockWidgetArea)
        self.setMinimumWidth(320)
        self.setMaximumWidth(590)
        self._scale = 0
        self._items = ()
        self._controls = ()
        self._visible = ()
        self._online = False
        self._detail = ""
        self._action_state = None
        self._collapsed = False
        self.active_id = None
        self.cards = {}
        self.buttons = {}
        self.actions = {}
        self._selectors = {}

        rack = QWidget()
        rack.setObjectName("rack")
        rack.setStyleSheet(_STYLE)
        self.setWidget(rack)
        root = QVBoxLayout(rack)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.header = QWidget()
        self.header.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        header = QHBoxLayout(self.header)
        header.setSpacing(0)
        self.title = QLabel("Instruments")
        self.title.setStyleSheet(f"color: {INK};")
        self.count = QLabel("0")
        self.count.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.count.setStyleSheet(f"background: #1d3142; border-radius: 5px; color: {INK};")
        header.addWidget(self.title)
        self._gap = QWidget()
        header.addWidget(self._gap)
        header.addWidget(self.count)
        header.addStretch()
        header.addWidget(self._button("add", "add", "+ Add", "Add instrument (Ctrl+Shift+L)"))
        root.addWidget(self.header)
        self.signal_bar = _SignalBar()
        self.signal_bar.preset.connect(self.signal_preset)
        self.signal_bar.layout_requested.connect(self.layout_requested)
        root.addWidget(self.signal_bar)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("meters")
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setAccessibleName("Instrument list")
        content = QWidget()
        content.setObjectName("meterCards")
        self.stack = QVBoxLayout(content)
        self.stack.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll.setWidget(content)
        root.addWidget(self.scroll, 1)
        self.hint = QLabel(
            "No instruments yet\n\nChoose + Add to test a connection and name your instrument."
        )
        self.hint.setStyleSheet(f"color: {MUTED}; padding: 18px;")
        self.hint.setWordWrap(True)
        self.hint.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        root.addWidget(self.hint, 1)
        self.scroll.hide()

        # Keep a single set of native controls alive as readings stream in.
        self.editor = QWidget(rack)
        self.editor.hide()
        column = QVBoxLayout(self.editor)
        self.error = QLabel()
        self.error.setTextFormat(Qt.TextFormat.PlainText)
        self.error.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.error.setStyleSheet("color: #ffac9a;")
        self.error.hide()
        column.addWidget(self.error)
        self.grid = QGridLayout()
        self.grid.setColumnStretch(0, 1)
        self.grid.setColumnStretch(1, 1)
        column.addLayout(self.grid)
        self.bar = QHBoxLayout()
        self.bar.addWidget(self._button("hold", "pause", "Pause"))
        self.bar.addWidget(self._button("start", "play", "Start"))
        self.bar.addWidget(self._button("link", "link", "Reconnect"))
        self.bar.addWidget(self._button("record", "record", "Record"))
        self.bar.addStretch()
        more = self._button("more", "more", "", "More instrument actions")
        self.bar.addWidget(more)
        column.addLayout(self.bar)
        menu = QMenu(more)
        for option in _MENU:
            if option is None:
                menu.addSeparator()
                continue
            key, text = option
            self.actions[key] = menu.addAction(text, lambda checked=False, k=key: self.action.emit(k))
        more.setMenu(menu)
        self._rescale()

    def _button(self, key, symbol, text="", tip=""):
        button = RackButton(symbol, text, tip)
        self.buttons[key] = button
        if key != "more":
            button.clicked.connect(lambda: self.action.emit("stop" if key == "start" else key))
        return button

    def control_widget(self, key):
        return self._selectors.get(key)

    def set_signals(self, signals, mode):
        """Group chart signals by meter without changing measurement settings or focus."""
        groups = defaultdict(list)
        selected = total = 0
        if mode is not None:
            for signal in signals:
                device, _ = signal.key
                if device in self.cards:
                    groups[device].append(signal)
                    selected += int(signal.selected)
                    total += 1
        was_hidden = self.signal_bar.isHidden()
        self.signal_bar.sync(mode, selected, total, self.active_id in groups)
        if was_hidden != self.signal_bar.isHidden():
            self._rescale()
        for key, card in self.cards.items():
            card.set_signals(groups.get(key, ()))

    def set_controls(self, controls):
        state = tuple(controls.items())
        if self._controls == state:
            return
        self._controls = state
        visible = tuple(key for key, data in controls.items() if data[2])
        for key in visible:
            if key not in self._selectors:
                selector = Selector(key)
                selector.clicked.connect(lambda checked=False, k=key: self.action.emit(k))
                selector.setFixedHeight(round(68 * self._scale))
                self._selectors[key] = selector
            caption, value, _, enabled = controls[key]
            self._selectors[key].set_value(caption, value, enabled)
        if visible == self._visible:
            return
        for key in self._visible:
            self.grid.removeWidget(self._selectors[key])
            self._selectors[key].hide()
        self._visible = visible
        for index, key in enumerate(visible):
            field = self._selectors[key]
            self.grid.addWidget(field, index // 2, index % 2)
            field.show()
        self._rescale()

    def _select(self, key):
        if key != self.active_id:
            self.selected.emit(key)
        else:
            self._collapsed = not self._collapsed
            self._sync_cards(reveal=not self._collapsed)

    def _sync_cards(self, *, reveal=False):
        target = self.cards.get(self.active_id) if not self._collapsed else None
        host = target or self.widget()
        if self.editor.parentWidget() is not host:
            self.buttons["more"].menu().close()
            self.editor.hide()
            self.editor.setParent(host)
            if target:
                target.layout().addWidget(self.editor)
        self.editor.setVisible(target is not None)
        titles = Counter(item.title for item in self._items)
        for item in self._items:
            card = self.cards[item.key]
            card.sync(item, item.key == self.active_id, card is target, self._scale, titles[item.title] > 1)
        if reveal and target:
            QTimer.singleShot(0, self, self._reveal_selected)

    def _reveal_selected(self):
        if active := self.cards.get(self.active_id):
            self.scroll.ensureWidgetVisible(active, 0, 8)

    def refresh(self, items, active, *, online, detail):
        if len(items) == 1 and not (
            items[0].saved or items[0].has_data or items[0].error or items[0].phase != "offline"
        ):
            items = ()
        keys = tuple(item.key for item in items)
        changed = tuple(self.cards) != keys
        switched = self.active_id != active
        self.active_id = active
        self._items = tuple(items)
        self._online, self._detail = online, detail
        if switched or not items:
            self._collapsed = False
        if changed:
            obsolete = [card for key, card in self.cards.items() if key not in keys]
            ordered = {}
            for index, item in enumerate(items):
                card = self.cards.get(item.key)
                if card is None:
                    card = MeterCard(item)
                    card.signal_toggled.connect(self.signal_toggled)
                    card.channel_rename_requested.connect(self.channel_rename_requested)
                    card.heading.clicked.connect(lambda checked=False, k=item.key: self._select(k))
                    card.swatch.clicked.connect(
                        lambda checked=False, k=item.key: self.color_requested.emit(k)
                    )
                if self.stack.indexOf(card) != index:
                    self.stack.insertWidget(index, card)
                    card.show()
                ordered[item.key] = card
            self.cards = ordered
            for card in obsolete:
                self.stack.removeWidget(card)
                card.hide()
                card.deleteLater()
            self.count.setText(str(len(items)))
            self.scroll.setVisible(bool(items))
            self.hint.setVisible(not items)
        self.buttons["add"].setEnabled(online)
        self._sync_cards(reveal=switched or changed)
        if active in self.cards:
            self._sync_actions(self.cards[active].item, keys.index(active))

    def _sync_actions(self, item, index):
        state = (
            item.phase,
            item.paused,
            item.recording,
            item.saved,
            item.busy,
            item.editable,
            item.error,
            self._online,
            self.width(),
            index,
            len(self._items),
        )
        self.buttons["more"].setToolTip(self._detail or "More instrument actions")
        if self._action_state == state:
            return
        self._action_state = state
        running = item.phase == "running"
        ready = item.phase == "ready"
        offline = item.phase == "offline"
        available = self._online and not item.busy
        can_link = self._online and item.phase != "disconnecting"
        hold = self.buttons["hold"]
        hold.symbol = "play" if item.paused else "pause"
        hold.setText("Resume" if item.paused else "Pause")
        hold.setAccessibleName(hold.text())
        hold.setVisible(not (offline or ready))
        hold.setEnabled(available and running)
        self.buttons["start"].setVisible(ready)
        self.buttons["start"].setEnabled(available and ready)
        link = self.buttons["link"]
        link.setText("Reconnect" if item.saved else "Connect…")
        link.setAccessibleName(link.text())
        link.setVisible(offline)
        link.setEnabled(can_link)
        record = self.buttons["record"]
        record.symbol = "stop_record" if item.recording else "record"
        record.setText("Stop REC" if item.recording else "Record")
        record.setAccessibleName("Stop recording" if item.recording else "Record to CSV")
        record.setToolTip(
            record.accessibleName() + ". This starts a new series and replaces unsaved readings. "
            "Save a copy first to keep them."
        )
        record.setVisible(not offline)
        record.setEnabled(available and (running or ready))
        self.error.setVisible(bool(item.error))
        self.error.setToolTip(item.error)
        self.error.setText(
            self.error.fontMetrics().elidedText(
                item.error, Qt.TextElideMode.ElideRight, max(80, self.width() - 64)
            )
        )
        self.actions["link"].setText(link.text() if offline else "Disconnect")
        self.actions["stop"].setText("Start" if ready else "Stop")
        self.actions["edit"].setVisible(item.saved)
        self.actions["stop"].setVisible(not offline)
        enabled = {
            "remove": available and offline and item.saved,
            "rename": available and item.saved,
            "up": available and index > 0,
            "down": available and index < len(self._items) - 1,
            "configure": available and item.editable,
            "link": can_link,
            "edit": available and offline,
            "stop": available and (running or ready),
        }
        for key, flag in enabled.items():
            self.actions[key].setEnabled(flag)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._rescale()

    def _rescale(self):
        # Reserve enough room for the selected meter and two compact peers.
        extra = 77 if len(self._visible) > 6 else 0
        if not self.signal_bar.isHidden():
            extra += 96
        scale = round(max(0.69, min(1.14, self.width() / 510, self.height() / (837 + extra))), 3)
        if self._scale == scale:
            return
        self._scale = scale

        def px(number):
            return round(scale * number)

        self.header.setFixedHeight(px(70))
        self.signal_bar.rescale(px)
        self.header.layout().setContentsMargins(px(20), 0, px(18), 0)
        self._gap.setFixedWidth(px(20))
        font = _font(px(28))
        font.setWeight(QFont.Weight.Bold)
        self.title.setFont(font)
        self.count.setFont(_font(px(23), True))
        self.count.setFixedSize(px(40), px(34))
        self.hint.setFont(_font(px(20)))
        self.error.setFont(_font(px(16)))
        self.stack.setContentsMargins(px(13), 0, px(10), px(8))
        self.stack.setSpacing(px(15))
        self.editor.layout().setContentsMargins(px(21), px(8), px(21), px(19))
        self.editor.layout().setSpacing(px(26))
        self.grid.setVerticalSpacing(px(9))
        self.grid.setHorizontalSpacing(px(27))
        self.bar.setSpacing(px(12))
        for key, width in (
            ("add", 101),
            ("hold", 137),
            ("start", 137),
            ("link", 155),
            ("record", 148),
            ("more", 42),
        ):
            self.buttons[key].setFixedSize(px(width), px(42))
        for field in self._selectors.values():
            field.setFixedHeight(px(68))
        self._sync_cards()

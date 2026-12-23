"""Paint the fixed geometry of meter cards without resizing on every reading."""

from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QContextMenuEvent, QFont, QFontMetrics, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QAbstractButton,
    QCheckBox,
    QGridLayout,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from dmm_monitor.panel_controls import _fit_number, _font, _reading_html

INK = "#f4f8fc"
MUTED = "#bfd6e7"
MINT = "#65f0d7"
LINE = "#718ea1"
DIM = "#7e95a8"
LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
CENTER = Qt.AlignmentFlag.AlignCenter


@dataclass(frozen=True)
class InstrumentItem:
    key: str
    name: str
    model: str
    resource: str
    color: str
    state: str
    error: str
    phase: str
    paused: bool
    saved: bool
    editable: bool
    busy: bool
    reading: str = ""
    unit: str = ""
    summary: str = ""
    recording: bool = False
    has_data: bool = False
    can_self_test: bool = False

    @property
    def title(self):
        return self.name or self.model

    def hint(self, duplicate):
        """Distinguish two meters with the same title without crowding other cards."""
        parts = self.resource.split("::")
        if not duplicate:
            return ""
        if parts[0].upper().startswith("USB") and len(parts) >= 4:
            return parts[3]
        if parts[0].upper().startswith("TCPIP") and len(parts) > 1:
            return parts[1]
        return self.resource.removesuffix("::INSTR")


def _chevron(painter, x, y, width, *, up=False):
    offset = width / 4 * (-1 if up else 1)
    painter.drawPolyline(
        QPolygonF(
            [
                QPointF(x - width / 2, y - offset),
                QPointF(x, y + offset),
                QPointF(x + width / 2, y - offset),
            ]
        )
    )


def _text(painter, rect, text, size, color=INK, bold=False, *, numeric=False, alignment=LEFT):
    if not text or rect.width() < 1:
        return
    if numeric:
        font, text, stretch = _fit_number(text, max(11, round(size)), rect.width(), painter.device())
        painter.save()
        painter.setFont(font)
        painter.setPen(QColor(color))
        painter.translate(rect.topLeft())
        painter.scale(stretch, 1)
        painter.drawText(QRectF(0, 0, rect.width() / stretch, rect.height()), alignment, text)
        painter.restore()
        return
    font = _font(max(11, round(size)))
    if bold:
        font.setWeight(QFont.Weight.Bold)
    painter.setFont(font)
    painter.setPen(QColor(color))
    fitted = painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, int(rect.width()))
    painter.drawText(rect, alignment, fitted)


class RackButton(QPushButton):
    """Native button and menu behavior, with a matching vector icon at each DPI."""

    def __init__(self, symbol, text="", tip=""):
        super().__init__(text)
        self.symbol = symbol
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(tip or text)
        self.setToolTip(tip)
        self.setAutoDefault(False)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        symbol = self.symbol
        scale = self.height() / 42
        box = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        primary = symbol in ("add", "link")
        lit = self.hasFocus() or self.underMouse() or self.isDown()
        color = MINT if primary else INK
        edge = MINT if primary or lit else LINE
        if not self.isEnabled():
            edge, color = "#344b60", DIM
        p.setPen(QPen(QColor(edge), max(1.0, scale * (2 if primary else 1.65))))
        p.setBrush(QColor("#213b4d" if lit and self.isEnabled() else "#0c1a28"))
        p.drawRoundedRect(box, 4, 4)
        x, y = box.center().x(), box.center().y()
        p.setPen(QPen(QColor(color), 2 * scale))
        if symbol == "more":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(color))
            for step in (-1, 0, 1):
                p.drawEllipse(QPointF(x + step * 8 * scale, y), 2.2 * scale, 2.2 * scale)
            return
        if symbol not in ("add", "link"):
            width = QFontMetrics(_font(round(20 * scale))).horizontalAdvance(self.text())
            x = max(15 * scale, x - width / 2 - 9 * scale)
            box.adjust(30 * scale, 0, 0, 0)
            r = 9 * scale
            if symbol == "pause":
                for step in (-1, 1):
                    p.fillRect(QRectF(x + step * r * 0.53 - r / 4, y - r, r / 2, 2 * r), QColor(color))
            elif symbol == "play":
                p.setBrush(QColor(color))
                p.drawPolygon(
                    QPolygonF(
                        [QPointF(x - r * 0.6, y - r), QPointF(x + r * 0.8, y), QPointF(x - r * 0.6, y + r)]
                    )
                )
            elif symbol == "stop":
                p.fillRect(QRectF(x - r * 0.8, y - r * 0.8, r * 1.6, r * 1.6), QColor(color))
            elif symbol == "stop_record":
                ink = QColor("#ff8395" if self.isEnabled() else DIM)
                p.setPen(QPen(ink, 2 * scale))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(QPointF(x, y), r, r)
                p.fillRect(QRectF(x - r * 0.42, y - r * 0.42, r * 0.84, r * 0.84), ink)
            else:
                p.drawEllipse(QPointF(x, y), r, r)
        _text(p, box, self.text(), (23 if primary else 20) * scale, color, alignment=CENTER)


class Selector(QAbstractButton):
    def __init__(self, key):
        super().__init__()
        self.setObjectName(key)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.caption = ""

    def set_value(self, caption, value, enabled):
        if (self.caption, self.text(), self.isEnabled()) == (caption, value, enabled):
            return
        self.caption = caption
        self.setText(value)
        self.setEnabled(enabled)
        self.setAccessibleName(f"{caption} {value}")
        self.setToolTip(f"{caption} · {value}")
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        scale = self.height() / 68
        lit = self.isEnabled() and (self.hasFocus() or self.underMouse() or self.isDown())
        color = INK if self.isEnabled() else DIM
        edge = MINT if lit else LINE if self.isEnabled() else "#3a5062"
        _text(p, QRectF(1, 0, self.width() - 2, 26 * scale), self.caption, 20 * scale, MUTED)
        box = QRectF(self.rect()).adjusted(1, 28 * scale, -1, -1)
        p.setPen(QPen(QColor(edge), max(1, 1.6 * scale)))
        p.setBrush(QColor("#1c3447" if lit else "#0e1e2c"))
        p.drawRoundedRect(box, 4, 4)
        _text(p, box.adjusted(15 * scale, 0, -31 * scale, 0), self.text(), 23 * scale, color)
        p.setPen(QPen(QColor(color), 2 * scale))
        _chevron(p, box.right() - 18 * scale, box.center().y(), 13 * scale)


class _Heading(QAbstractButton):
    def __init__(self):
        super().__init__()
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.swatch = _Swatch(self)

    def paintEvent(self, event):
        card = self.parentWidget()
        item, s = card.item, card.scale
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        width = self.width()
        left = 69 * s
        top = 29 * s
        status = MINT if item.phase == "running" else MUTED
        if item.paused:
            status = "#ffcf69"
        if item.error:
            status = "#ff9889"
        state_width = QFontMetrics(_font(round(22 * s))).horizontalAdvance(item.state)
        arrow = width - 35 * s
        available = arrow - state_width - 45 * s
        title_font = _font(round(27 * s))
        title_font.setWeight(QFont.Weight.Bold)
        title_width = QFontMetrics(title_font).horizontalAdvance(item.title)
        dot = min(max(214 * s, left + title_width + 32 * s), available)
        _text(p, QRectF(left, 6 * s, dot - left - 14 * s, 43 * s), item.title, 27 * s, INK, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(status))
        p.drawEllipse(QPointF(dot, top), 7.4 * s, 7.4 * s)
        _text(p, QRectF(dot + 16 * s, 5 * s, state_width + 5, 45 * s), item.state, 22 * s, status)
        if card.hint:
            end = dot + 25 * s + state_width
            _text(
                p,
                QRectF(end, 7 * s, arrow - 26 * s - end, 42 * s),
                card.hint,
                16 * s,
                MUTED,
                alignment=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            )
        p.setPen(QPen(QColor(MINT if self.hasFocus() or self.underMouse() else INK), 2.8 * s))
        _chevron(p, arrow, top, 18 * s, up=card.expanded)
        reading = " ".join(filter(None, (item.reading or "—", item.unit)))
        reserve = card.inline_signal.width() if card.inline_signal else 0
        _text(
            p,
            QRectF(29 * s, 43 * s, width - 48 * s - reserve, 59 * s),
            reading,
            (41 if card.expanded else 37) * s,
            INK if item.phase != "offline" else MUTED,
            numeric=True,
        )
        if card.expanded:
            p.setPen(QPen(QColor("#5e7d92"), 1.5 * s))
            p.drawLine(QPointF(21 * s, 112 * s), QPointF(width - 21 * s, 112 * s))
        else:
            text = item.error or item.summary or item.resource or item.model
            _text(
                p,
                QRectF(30 * s, 92 * s, width - 48 * s, 40 * s),
                text,
                21 * s,
                "#ffab98" if item.error else MUTED,
            )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.parentWidget().position_inline_signal()


class _Swatch(QAbstractButton):
    def __init__(self, parent):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Change trace color")
        self.setAccessibleName("Change trace color")
        self.color = QColor(MINT)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self.color)
        height = self.height() * (0.32 if self.hasFocus() or self.underMouse() else 0.20)
        p.drawRoundedRect(
            QRectF(0, self.height() / 2 - height / 2, self.width(), height), height / 2, height / 2
        )


class _SignalButton(QCheckBox):
    """A checkable plot signal, with a numbered face for scanner channels."""

    rename_requested = Signal(object)

    def __init__(self, key, parent):
        super().__init__(parent)
        self.key = key
        self.setText(key[1])
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._appearance = None
        self._label = self._value = None

    def sync(self, signal):
        if self._label != signal.label:
            self.setAccessibleName(f"On chart · {signal.label}")
        if self._label != signal.label or self._value != signal.value:
            self._label, self._value = signal.label, signal.value
            hint = "\nRight-click to rename this channel" if self.text() else ""
            self.setToolTip(
                _reading_html(f"{signal.label}\n{signal.value}\nCtrl+click to select only this signal{hint}")
            )
        self.setChecked(signal.selected)
        appearance = signal.color, signal.focused
        if self._appearance != appearance:
            self._appearance = appearance
            self.update()

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def mouseReleaseEvent(self, event):
        if (
            self.text()
            and event.button() == Qt.MouseButton.RightButton
            and self.hitButton(event.position().toPoint())
        ):
            event.accept()
            self.rename_requested.emit(self.key)
            return
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event):
        if self.text() and event.reason() == QContextMenuEvent.Reason.Keyboard:
            self.rename_requested.emit(self.key)
        event.accept()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        color, focused = self._appearance
        checked = self.isChecked()
        accent = QColor(color)
        lit = self.hasFocus() or self.underMouse()
        border = QColor(INK) if lit else accent if checked else QColor("#46637a")
        box = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setPen(QPen(border, 2 if lit or focused else 1))
        if self.text():
            p.setBrush(QColor("#1a3043" if lit else "#0a1927"))
            p.drawRoundedRect(box, 4, 4)
            if checked:
                tint = QColor(accent)
                tint.setAlpha(38 if focused else 24)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(tint)
                p.drawRoundedRect(box, 4, 4)
            _text(
                p,
                box,
                self.text(),
                self.height() * 0.48,
                accent if checked else MUTED,
                checked,
                alignment=CENTER,
            )
            return
        pad = self.height() * 0.20
        box.adjust(pad, pad, -pad, -pad)
        p.setBrush(accent if checked else QColor("#0a1927"))
        p.drawRoundedRect(box, 3, 3)
        if checked:
            p.setPen(QPen(QColor("#09171d"), max(2, box.width() * 0.13)))
            p.drawPolyline(
                QPolygonF(
                    [
                        QPointF(box.left() + box.width() * 0.2, box.center().y()),
                        QPointF(box.left() + box.width() * 0.42, box.top() + box.height() * 0.75),
                        QPointF(box.left() + box.width() * 0.83, box.top() + box.height() * 0.25),
                    ]
                )
            )


class MeterCard(QWidget):
    """The editor moves between cards. Live samples repaint only the affected heading."""

    signal_toggled = Signal(object)
    channel_rename_requested = Signal(object)

    def __init__(self, item):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.item = item
        self.hint = ""
        self.expanded = False
        self.active = False
        self.scale = 1.0
        self.heading = _Heading()
        self.swatch = self.heading.swatch
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.heading)
        self.signal_buttons = {}
        self.inline_signal = None
        self._channels = QWidget()
        self._ports = QGridLayout(self._channels)
        for column in range(5):
            self._ports.setColumnStretch(column, 1)
        layout.addWidget(self._channels)
        self._channels.hide()
        self._geometry = None

    def set_signals(self, signals):
        keys = tuple(signal.key for signal in signals)
        if keys != tuple(self.signal_buttons):
            self._arrange_signals(keys)
        for signal in signals:
            self.signal_buttons[signal.key].sync(signal)

    def _arrange_signals(self, keys):
        """Only change the layout when the set or order of channels changes."""
        for key, button in self.signal_buttons.items():
            self._ports.removeWidget(button)
            if key not in keys:
                button.hide()
                button.deleteLater()
        ordered = {}
        self.inline_signal = None
        for index, key in enumerate(keys):
            host = self.heading if len(keys) == 1 else self._channels
            button = self.signal_buttons.get(key)
            if button is None:
                button = _SignalButton(key, host)
                button.clicked.connect(lambda checked=False, k=key: self.signal_toggled.emit(k))
                button.rename_requested.connect(self.channel_rename_requested)
            elif button.parentWidget() is not host:
                button.setParent(host)
            if len(keys) == 1:
                self.inline_signal = button
            else:
                self._ports.addWidget(button, index // 5, index % 5)
            ordered[key] = button
            button.show()
        self.signal_buttons = ordered
        self._channels.setVisible(len(keys) > 1)
        self._size_signals()
        self.heading.update()

    def _size_signals(self):
        s = self.scale
        self._ports.setContentsMargins(round(21 * s), round(6 * s), round(21 * s), round(14 * s))
        self._ports.setSpacing(round(6 * s))
        for button in self.signal_buttons.values():
            button.setFixedHeight(max(26, round(36 * s)))
        self.position_inline_signal()

    def position_inline_signal(self):
        button = self.inline_signal
        if button:
            width = round(75 * self.scale) if button.text() else button.height()
            button.move(
                self.heading.width() - width - round(17 * self.scale),
                round(72 * self.scale - button.height() / 2),
            )
            button.resize(width, button.height())

    def sync(self, item, active, expanded, scale, duplicate):
        geometry = active, expanded, scale
        hint = item.hint(duplicate)
        if self.item == item and self._geometry == geometry and self.hint == hint:
            return
        self.hint = hint
        if self._geometry != geometry:
            self._geometry = geometry
            self.active, self.expanded, self.scale = geometry
            self.heading.setFixedHeight(round((114 if expanded else 146) * scale))
            self.swatch.setGeometry(
                round(22 * scale), round(11 * scale), round(33 * scale), round(36 * scale)
            )
            self._size_signals()
            self.update()
        self.item = item
        color = QColor(item.color)
        if self.swatch.color != color:
            self.swatch.color = color
            self.swatch.update()
        self.heading.setAccessibleName(f"{item.title} {hint} · {item.state} · {item.reading} {item.unit}")
        self.heading.setToolTip(
            "\n".join(
                filter(
                    None,
                    (item.title, item.model if item.name else "", item.resource, item.summary, item.error),
                )
            )
        )
        self.heading.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        s = self.scale
        pen = (3 if self.active else 1.8) * s
        p.setPen(QPen(QColor(MINT if self.active else "#58758a"), pen))
        p.setBrush(QColor("#112331" if self.active else "#10202f"))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(pen / 2, pen / 2, -pen / 2, -pen / 2), 5 * s, 5 * s)

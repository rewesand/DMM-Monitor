"""Stable, tabular readings and vector controls for the instrument workspace."""

import math
import re
from html import escape
from numbers import Real

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPen
from PySide6.QtWidgets import (
    QLabel,
    QPushButton,
    QSizePolicy,
)

from dmm_monitor.readout import (
    group_digits,
)

_MUTED = "#95b8c5"
_EMPTY_READING = "--.--- --- -"
_READING_FAMILIES = ("Bahnschrift", "Segoe UI", "DejaVu Sans", "sans-serif")
DEVICE_COLORS = ("#00ff00", "#ffe34a", "#ff76ae", "#83ceff")


def device_color(index):
    if index < len(DEVICE_COLORS):
        return DEVICE_COLORS[index]
    return QColor.fromHsv(round(index * 137.508) % 360, 166, 255).name()


def _font(size: int, bold: bool = False, family: str = "Segoe UI") -> QFont:
    font = QFont(family)
    font.setPixelSize(size)
    if bold:
        font.setWeight(QFont.Weight.DemiBold)
    return font


def _reading_font(size: int) -> QFont:
    """Regular Bahnschrift with tabular digits so live readings stay aligned."""
    font = _font(size, family=_READING_FAMILIES[0])
    font.setFamilies(_READING_FAMILIES)
    font.setFeature(QFont.Tag.fromString("tnum"), 1)
    font.setWeight(QFont.Weight.Normal)
    return font


def _reading_html(text: str) -> str:
    """Style measurement tooltips and reports without interpreting user labels as markup."""
    if not text:
        return ""
    families = ", ".join(_READING_FAMILIES)
    return f'<pre style="font-family: {families}; font-weight: normal">{escape(text)}</pre>'


def _fit_number(text, size, width, device):
    """Keep every digit and the unit, sacrificing grouping first on narrow cells."""
    font = _reading_font(size)
    available = max(1, width - 2)
    while (advance := QFontMetricsF(font, device).horizontalAdvance(text)) > available:
        if font.pixelSize() == 14:
            compact = re.sub(r"(?<=\d)\s+(?=\d)", "", text)
            if text != compact:
                text = compact
                continue
        if font.pixelSize() <= 11:
            # Some fallback fonts ignore QFont.stretch. Fit their glyphs explicitly.
            return font, text, available / advance
        font.setPixelSize(
            max(14 if font.pixelSize() > 14 else 11, int(font.pixelSize() * available / advance))
        )
    return font, text, 1


def _label(text: str, role: str = "label") -> QLabel:
    label = QLabel(text)
    label.setProperty("panelRole", role)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    return label


class _NumericLabel(QLabel):
    """Reserve room for a signed reading independently of the current text."""

    def __init__(self, role: str, template: str):
        super().__init__(_EMPTY_READING)
        self.setProperty("panelRole", role)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setIndent(0)
        self._template = template
        self._max_pixels = 20

    def set_max_pixels(self, size: int) -> None:
        if self._max_pixels != size:
            self._max_pixels = size
            self._fit_font()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self._fit_font()

    def _fit_font(self) -> None:
        font = _reading_font(self._max_pixels)
        available = max(1, self.contentsRect().width() - 2)
        while (
            font.pixelSize() > 8 and QFontMetricsF(font, self).horizontalAdvance(self._template) > available
        ):
            font.setPixelSize(font.pixelSize() - 1)
        if self.font() != font:
            self.setFont(font)

    def paintEvent(self, event) -> None:
        # Unusually long strings (e.g. continuity status + reading) may need
        # a smaller font, but must never resize a row or shift its neighbours.
        text = self.text()
        font = self.font()
        sign = text[0] if text and text[0] in "+-" and text != _EMPTY_READING else ""
        digits = text[1:] if sign else text
        template = "-" + digits
        area = QRectF(self.contentsRect())
        available = max(1, area.width() - 2)
        while (
            width := QFontMetricsF(font, self).horizontalAdvance(template)
        ) > available and font.pixelSize() > 10:
            font.setPixelSize(font.pixelSize() - 1)
        painter = QPainter(self)
        if width > available:
            # Even a long signed reading must retain its last digit in a narrow cell.
            scale = available / width
            painter.scale(scale, 1)
            area.setWidth(area.width() / scale)
        painter.setFont(font)
        painter.setPen(self.palette().windowText().color())
        # Draw signs independently so subpixel positioning never moves the digits.
        painter.drawText(area, self.alignment(), digits)
        if sign:
            width = QFontMetricsF(font, self).horizontalAdvance(digits)
            painter.drawText(area.adjusted(0, 0, -width, 0), self.alignment(), sign)
        painter.end()


def _reading_text(value: Real | str | None) -> str:
    if value is None:
        return _EMPTY_READING
    if isinstance(value, str):
        return _EMPTY_READING if value == "—" else value
    if not math.isfinite(value):
        return _EMPTY_READING
    if abs(value) >= 1e5 or (value and abs(value) < 1e-9):
        return group_digits(f"{value:.8g}")
    if value == 0:
        return "0.000 000"
    places = max(0, min(12, 8 - math.floor(math.log10(abs(value)))))
    return group_digits(f"{value:.{places}f}")


class _StatusLabel(QLabel):
    def __init__(self):
        super().__init__()
        self._full_text = ""
        self.setObjectName("connectionStatus")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.setTextFormat(Qt.TextFormat.PlainText)

    def set_full_text(self, text: str) -> None:
        self._full_text = text
        self.setToolTip(text)
        self.fit_text()

    def fit_text(self) -> None:
        self.setText(
            self.fontMetrics().elidedText(
                self._full_text,
                Qt.TextElideMode.ElideRight,
                max(0, self.width() - (16 if self.objectName() == "connectionStatus" else 2)),
            )
        )

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.fit_text()


class Glyph(QPushButton):
    """High-DPI line icons which use the application's existing palette."""

    def __init__(self, symbol, hint):
        super().__init__()
        self.symbol = symbol
        self.setProperty("glyph", True)
        self.setToolTip(hint)
        self.setAccessibleName(hint)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(34, 32)

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate((self.width() - 24) / 2, (self.height() - 24) / 2)
        color = "#6be6d3" if self.isChecked() or self.symbol == "pulse" else "#d7e5f4"
        p.setPen(
            QPen(
                QColor(color if self.isEnabled() else "#506479"),
                1.7,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )

        def line(*points):
            for a, b in zip(points, points[1:]):
                p.drawLine(*a, *b)

        name = self.symbol
        if name == "pulse":
            line((1, 18), (5, 18), (5, 5), (12, 5), (12, 18), (19, 18), (19, 5), (23, 5))
        elif name == "tools":
            line((2, 7), (2, 5), (9, 5), (11, 8), (21, 8), (21, 11))
            line((2, 7), (2, 19), (19, 19), (22, 11), (6, 11), (3, 18))
        elif name == "settings":
            for y, x in ((5, 8), (12, 16), (19, 10)):
                line((3, y), (x - 2, y))
                line((x + 2, y), (21, y))
                p.drawEllipse(QRectF(x - 2, y - 2, 4, 4))
        elif name == "instruments":
            p.drawRoundedRect(QRectF(2.5, 4, 19, 16), 2, 2)
            line((14, 5), (14, 19))
        elif name == "swap":
            line((3, 8), (20, 8), (16, 4))
            line((21, 16), (4, 16), (8, 20))
        elif name == "save_xy":
            line((12, 3), (12, 15))
            line((7, 10), (12, 15), (17, 10))
            line((4, 16), (4, 20), (20, 20), (20, 16))
        elif name == "fullscreen":
            for x, dx in ((4, 5), (20, -5)):
                for y, dy in ((4, 5), (20, -5)):
                    line((x + dx, y), (x, y), (x, y + dy))
        elif name == "reset":
            p.drawArc(QRectF(4, 4, 16, 16), 135 * 16, -296 * 16)
            line((5, 3), (5, 8), (10, 8))
        elif name == "connect":
            line((5, 10), (19, 10), (19, 12), (15, 16), (9, 16), (5, 12), (5, 10))
            line((9, 4), (9, 10))
            line((15, 4), (15, 10))
            line((12, 16), (12, 21))
        p.end()


class DropButton(QPushButton):
    def __init__(self, hint, minimum):
        super().__init__()
        self.setProperty("drop", True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(minimum)
        self.setFixedHeight(34)
        self.setToolTip(hint)
        self.title = hint
        self.value = ""
        self.prefix = ""

    def set_value(self, value, prefix=""):
        self.prefix, self.value = prefix, str(value)
        self.setAccessibleName(f"{self.title} {value}")
        self.fit_text()

    def fit_text(self):
        text = self.prefix + self.value
        if self.prefix and self.fontMetrics().horizontalAdvance(text) > self.width() - 36:
            text = self.value
        self.setText(
            self.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, max(1, self.width() - 36))
        )
        self.setToolTip(f"{self.title} · {self.value}")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_text()

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor("#c8dce8" if self.isEnabled() else "#658097"), 1.6))
        x, y = self.width() - 15, self.height() // 2
        p.drawLine(x - 4, y - 2, x, y + 2)
        p.drawLine(x, y + 2, x + 4, y - 2)
        p.end()

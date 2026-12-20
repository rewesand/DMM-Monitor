"""Statistics for the selected channel in the visible chart interval."""

from PySide6.QtCore import QEvent, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QComboBox, QGridLayout, QHBoxLayout, QPushButton, QSizePolicy, QWidget

from dmm_monitor.panel_controls import _font, _label, _NumericLabel, _reading_font, _reading_html
from dmm_monitor.readout import engineering, format_display_number, group_digits

_FIELDS = {
    "minimum": ("Min", "Minimum and its location in the selected window"),
    "average": ("Avg", "Arithmetic mean"),
    "maximum": ("Max", "Maximum and its location in the selected window"),
    "drift_span": ("Drift span", "Highest minus lowest level of the moving median"),
    "peak_to_peak": ("Peak-to-Peak", "Maximum minus minimum"),
    "trend_delta": ("Trend Δ", "Last minus first level of the moving median"),
    "residual_rms": (
        "Residual RMS",
        "RMS of deviations from the moving median",
    ),
    "ns": ("NS", "Streaming band-limited RMS for DC voltage"),
}
_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
_INTERVALS = (0.1, 0.5, 1, 2, 5, 10, 20, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 21600)


def _interval_label(seconds):
    for divisor, unit in ((3600, "h"), (60, "min"), (1, "s"), (0.001, "ms")):
        if seconds >= divisor:
            return f"{seconds / divisor:g} {unit}"


class TrendControls(QWidget):
    """Keep the smoothing interval separate from the chart's time window."""

    def __init__(self):
        super().__init__()
        self.setObjectName("trendControls")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setStyleSheet("""
            QWidget#trendControls {background:#101b2c;}
            QComboBox {color:#ebf4ff; background:#142336; border:1px solid #536a81;
                       border-radius:4px; padding:2px 6px;}
        """)
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 3, 10, 3)
        caption = _label("Smoothed trend · Moving median")
        caption.setFont(_font(13, True))
        row.addWidget(caption)
        self.interval = QComboBox()
        self.interval.setAccessibleName("Moving median window")
        self.interval.setToolTip("Centered moving median used by Drift span, Trend Δ and Residual RMS")
        self.interval.addItem("Auto", None)
        for seconds in _INTERVALS:
            self.interval.addItem(_interval_label(seconds), seconds)
        self.interval.setMinimumWidth(146)
        row.addWidget(self.interval)
        self.status = _label("")
        row.addWidget(self.status)
        row.addStretch()
        self.hide()

    def seconds(self, span, stats):
        # Use the actual coverage during warm-up. Increase the window more slowly
        # on long recordings to preserve changes within a day.
        covered = stats.duration_s or span or 5
        target = covered / 15 if covered <= 300 else 20 * (covered / 300) ** 0.8
        # Allow at least one neighbour on each side on regularly sampled slow channels.
        floor = 2 * covered / (stats.count - 1) if stats.count >= 3 else 0
        auto = min(
            (s for s in _INTERVALS if s >= floor), key=lambda s: abs(s - target), default=_INTERVALS[-1]
        )
        with QSignalBlocker(self.interval):
            self.interval.setItemText(0, f"Auto ({_interval_label(auto)})")
        return self.interval.currentData() or auto


def _duration(seconds):
    if seconds is None:
        return "—"
    if seconds < 1:
        scale, unit = engineering(seconds, "s")
        return f"{seconds / scale:.4g} {unit}"
    if seconds < 60:
        return f"{seconds:.5g} s"
    minutes, s = divmod(round(seconds, 1), 60)
    hours, m = divmod(int(minutes), 60)
    if not s:
        return " ".join(part for part in (f"{hours} h" if hours else "", f"{m} min" if m else "") if part)
    return (f"{hours} h " if hours else "") + f"{m} min {s:04.1f} s"


def _readings(stats, key, reference, base_units, digits, trend):
    """Keep the three level readings aligned, scale small differences independently."""
    levels = (stats.minimum - reference, stats.average - reference, stats.maximum - reference)
    magnitude = max(abs(levels[0]), abs(levels[2]))

    def scale(value):
        return (1, key.unit) if base_units else engineering(value, key.unit)

    divisor, unit = scale(magnitude)
    for value in levels:
        yield (
            format_display_number(
                value / divisor, unit, digits, precision_reference=magnitude / divisor, model=key.model
            ),
            unit,
        )
    for i, value in enumerate((trend.span, stats.peak_to_peak, trend.delta, trend.residual_rms)):
        if value is None:
            yield "—", ""
            continue
        divisor, unit = scale(abs(value))
        text = format_display_number(abs(value) / divisor, unit, digits, positive_limit=True, model=key.model)
        if value < 0:
            text = (">-" + text[1:]) if text.startswith("<") else "-" + text
        elif i == 2 and value > 0 and not text.startswith("<"):
            text = "+" + text
        yield text, unit


class _Cell(QPushButton):
    def __init__(self, caption, hint):
        super().__init__()
        self.setCheckable(True)
        self.setAutoDefault(False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(caption)
        self.setToolTip(hint)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        row = QHBoxLayout(self)
        row.setContentsMargins(7, 0, 5, 0)
        row.setSpacing(5)
        self.name = _label(caption)
        self.value = _NumericLabel("value", "-0.000 000 000")
        self.unit = _label("", "value")
        for child in (self.name, self.value, self.unit):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            row.addWidget(child, int(child is self.value))

    def event(self, event):
        # A focused statistic owns Space. Do not trigger the window's acquisition hold shortcut.
        if event.type() == QEvent.Type.ShortcutOverride and event.key() == Qt.Key.Key_Space:
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if not event.isAutoRepeat():
                self.click()
            event.accept()
        else:
            super().keyPressEvent(event)


class OverviewTable(QWidget):
    """The selected statistic controls one optional guide on the active trace."""

    guide_changed = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("overviewStats")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setVerticalSpacing(0)
        self.grid.setColumnStretch(0, 42)
        self.grid.setColumnStretch(1, 58)
        self.cells = {}
        self.active = None
        self._guides_enabled = True
        self._color = None
        for i, (key, (caption, hint)) in enumerate(_FIELDS.items()):
            col, row = divmod(i, 4)
            cell = self.cells[key] = _Cell(caption, hint)
            cell.clicked.connect(lambda checked, k=key: self._select(k, checked))
            self.grid.addWidget(cell, row, col)
            self.grid.setRowStretch(row, 10)
        self.count, self.duration = _label(""), _label("")
        for col, field in enumerate((self.count, self.duration)):
            field.setAlignment(_LEFT)
            field.setContentsMargins(7, 0, 0, 0)
            self.grid.addWidget(field, 4, col)
        self.grid.setRowStretch(4, 8)
        self.display(None)

    def set_guides_enabled(self, enabled):
        """Retain the Chart guide, but do not suggest time-domain overlays on other plots."""
        if enabled == self._guides_enabled:
            return
        self._guides_enabled = enabled
        for key, cell in self.cells.items():
            cell.setChecked(enabled and key == self.active)
            cell.setEnabled(enabled)
            cell.setCursor(Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ArrowCursor)

    def _select(self, key, checked):
        if self.active and self.active != key:
            self.cells[self.active].setChecked(False)
        self.active = key if checked else None
        self.guide_changed.emit()

    def _accent(self, color):
        if color == self._color:
            return
        self._color = color
        ink = QColor(color)
        self.setStyleSheet(f"""
            QPushButton {{border: 1px solid transparent; border-radius: 4px; background: transparent;}}
            QPushButton:enabled:hover {{background: #1b2d42;}}
            QPushButton:focus {{border: 1px dashed #95e9dd;}}
            QPushButton:checked {{
                background: rgba({ink.red()}, {ink.green()}, {ink.blue()}, 22);
                border: 1px solid {ink.name()}; border-left-width: 4px;
            }}
            QPushButton:checked:focus {{border-top-style: dashed;}}
        """)

    def display(self, stats, trace=None, trend=None, base_units=False, digits=9, ns_frame=None):
        self._accent(trace.color if trace else "#95e9dd")
        count = stats.count if stats else 0
        self.count.setText(f"N   {group_digits(str(count))}")
        self.duration.setText(f"Duration   {_duration(stats.duration_s if count else None)}")
        fields = (
            list(_readings(stats, trace.series, trace.reference, base_units, digits, trend))
            if count
            else [("—", "")] * (len(_FIELDS) - 1)
        )
        # The existing measurement frame supplies the exact band, countdown,
        # formatted estimator value and unit used by the NS toolbar control.
        ns = self.cells["ns"]
        name, result, detail = "NS", ("—", ""), "Available for DC voltage"
        if ns_frame and ns_frame["extra_label"].startswith("NS "):
            name, _, wait = ns_frame["extra_label"].partition("  ")
            if wait:
                result = (wait, "")
                detail = f"Band-limited RMS · Waiting ({wait})"
            elif ns_frame["extra"] != "—":
                result = ns_frame["extra"], ns_frame["extra_unit"]
                detail = f"Band-limited RMS   {result[0]} {result[1]}"
            else:
                detail = "Band-limited RMS · Waiting for readings"
        ns.name.setText(name)
        ns.setAccessibleName(name)
        self.noise_note = f"{name}\n{detail}"
        band = "\nBand: moving median ± one NS reading" if self._guides_enabled and result[1] else ""
        ns.setToolTip(_reading_html(self.noise_note + band))
        fields.append(result)
        for cell, (text, suffix) in zip(self.cells.values(), fields, strict=True):
            cell.value.setText(text)
            cell.unit.setText(suffix)
            cell.setAccessibleDescription(f"{text} {suffix}".strip())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        size = max(13, min(23, self.width() // 32, self.height() // 7))
        small = _font(max(11, round(size * 0.78)), True, "Bahnschrift")
        self.grid.setHorizontalSpacing(max(4, size // 3))
        number = _reading_font(small.pixelSize())
        self.count.setFont(number)
        self.duration.setFont(number)
        for cell in self.cells.values():
            cell.name.setFont(small)
            cell.unit.setFont(number)
            cell.value.set_max_pixels(size)

"""One measurement workspace: a large readout, plot controls and one graph."""

import math
from collections.abc import Iterable
from numbers import Real

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QBoxLayout,
    QButtonGroup,
    QColorDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from dmm_monitor.overview_table import OverviewTable, TrendControls
from dmm_monitor.panel_controls import (
    _EMPTY_READING,
    DEVICE_COLORS,
    DropButton,
    Glyph,
    _font,
    _label,
    _NumericLabel,
    _reading_font,
    _reading_text,
    _StatusLabel,
    device_color,
)
from dmm_monitor.plots import MeasurementPlot, SpectrumScale
from dmm_monitor.spectrum import Spectrum
from dmm_monitor.trace_renderer import TraceRenderer
from dmm_monitor.trace_signals import LAYOUTS
from dmm_monitor.xy_plot import XYPlot


class _MultiSelectMenu(QMenu):
    """Apply each check immediately and keep the list open for further picks."""

    @staticmethod
    def _toggle(action):
        if action and action.isEnabled() and action.isCheckable():
            action.trigger()
            return True
        return False

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._toggle(
            self.actionAt(event.position().toPoint())
        ):
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self._toggle(self.activeAction()):
                return
        super().keyPressEvent(event)


_STYLE = """
QWidget#instrumentPanel {background: black; color: #edf6fc;}
QWidget#appBar {background: #101b2c; border-bottom: 1px solid #33475b;}
QWidget#readout {background: #080f1b;}
QLabel {color:#ebf4ff; background: transparent;}
QLabel[panelRole="label"] {color:#a7bfce;}
QLabel#connectionStatus {color:#a6becb;}
QLabel#divider {background:#294055;}
QWidget#plotToolbar {background:#141f30; border-top: 1px solid #2e4357; border-bottom: 1px solid #2e4357;}
QPushButton {color:#eaf3fc; background:transparent; border:none; border-radius:4px;}
QPushButton[drop="true"] {text-align:left; padding-left:10px; padding-right:21px; background:#142336;
    border:1px solid #536a81;}
QPushButton:hover {background:#233b51;}
QPushButton:pressed, QPushButton:checked {background:#1d3c48;}
QPushButton:focus {border:1px solid #65cdb8;}
QPushButton:disabled {color:#738ba3; border-color:#354557;}
QPushButton#noise {color:#9cb7ca; font: 13px "Segoe UI"; text-align:right; padding: 2px 6px;}
QPushButton#noise:hover {color:#fff;}
QWidget#layoutSwitch {background:#09121f; border-radius:7px;}
QWidget#layoutSwitch QPushButton {color:#a7bfd2; padding:0 6px; border-radius:5px;}
QWidget#layoutSwitch QPushButton:hover {background:#1b3249; color:#f1fbff;}
QWidget#layoutSwitch QPushButton:checked {background:#28465e; color:#f1fbff;}
"""
_SCALE_LABELS = {"auto": "Auto", "range": "Range", "zero": "From zero", "fixed": "Fixed"}
_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
_MODE = {"chart": "Chart", "shared": "Shared Y", "hist": "Histogram", "spectrum": "Spectrum", "xy": "X–Y"}


class Panel(QWidget):
    action = Signal(str)
    device_color_changed = Signal(str, str)
    layout_requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("instrumentPanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setStyleSheet(_STYLE)
        self._buttons = {}
        self._tiles = {}
        self._choice_menu = None
        self._choice_key = None
        self._active_id = None
        self._colors = {}
        self.rack = None
        self.controls = {}
        self.trace_renderer = TraceRenderer()
        self._plot = MeasurementPlot(renderer=self.trace_renderer)
        self.workspace = None
        self.xy = XYPlot()
        self.xy.hide()
        self.mode = "chart"
        body = QVBoxLayout(self)
        body.setSpacing(0)
        body.setContentsMargins(0, 0, 0, 0)
        self._make_header()
        self._make_readout(body)
        self._make_toolbar(body)
        self.trend_controls = TrendControls()
        body.addWidget(self.trend_controls)
        self._axis_note = _label("")
        self._axis_note.setAlignment(_LEFT)
        self._axis_note.setContentsMargins(14, 3, 0, 0)
        self._axis_note.hide()
        body.addWidget(self._axis_note)
        surface = self.surface = QWidget()
        layout = QVBoxLayout(surface)
        layout.setContentsMargins(9, 8, 11, 7)
        layout.addWidget(self._plot)
        layout.addWidget(self.xy)
        body.addWidget(surface, 1)
        self.clear_measurements()
        self.set_plot_options(mode="chart", span=0)
        self.setMinimumSize(480, 380)
        self._update_fonts(950, 560)

    def install_workspace(self, workspace):
        self.workspace = workspace
        self.layout().addWidget(workspace, 1)
        self._refresh_readout()

    def _layout_switch(self):
        self.layout_switch = QWidget()
        self.layout_switch.setObjectName("layoutSwitch")
        self.layout_switch.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.layout_switch.setFixedHeight(36)
        self.layout_buttons = {}
        group = QButtonGroup(self.layout_switch)
        row = QHBoxLayout(self.layout_switch)
        row.setContentsMargins(3, 3, 3, 3)
        row.setSpacing(2)
        tips = (
            "Show connected instruments and open CSV files",
            "Show each signal in a separate lane on the same time axis",
            "Overlay signals with an independent Y scale for each one",
        )
        for (key, caption), hint in zip(LAYOUTS.items(), tips):
            button = QPushButton(caption)
            button.setToolTip(hint)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setCheckable(True)
            button.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
            button.clicked.connect(lambda checked=False, name=key: self.layout_requested.emit(name))
            group.addButton(button)
            row.addWidget(button)
            self.layout_buttons[key] = button
        return self.layout_switch

    def _bind(self, name, button):
        self._buttons[name] = button
        button.clicked.connect(lambda checked=False: self.action.emit(name))
        return button

    def _make_header(self):
        self.header = QWidget(self)
        self.header.setObjectName("appBar")
        self.header.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.header.setStyleSheet(_STYLE)
        self.header.setFixedHeight(39)
        bar = QHBoxLayout(self.header)
        bar.setContentsMargins(10, 0, 10, 0)
        bar.setSpacing(5)
        logo = Glyph("pulse", "DMM Monitor")
        logo.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        logo.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        bar.addWidget(logo)
        title = QLabel("DMM Monitor")
        title.setFont(_font(17, True))
        bar.addWidget(title)
        bar.addSpacing(14)
        self._status = _StatusLabel()
        self._status.setFont(_font(13))
        bar.addWidget(self._status, 1)
        bar.addSpacing(12)
        for key, hint in [
            ("connect", "Connections  ·  Ctrl+L"),
            ("tools", "Recordings and analysis"),
            ("settings", "Settings"),
            ("instruments", "Show or hide instruments  ·  Ctrl+I"),
        ]:
            bar.addWidget(self._bind(key, Glyph(key, hint)))
        self._buttons["instruments"].setCheckable(True)

    def _make_readout(self, body):
        self._top = QWidget()
        self._top.setObjectName("readout")
        self._top.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        body.addWidget(self._top)
        self.top_layout = QHBoxLayout(self._top)
        self.top_layout.setSpacing(0)
        main = self.readout_layout = QVBoxLayout()
        main.setSpacing(0)
        caption = QHBoxLayout()
        caption.setSpacing(11)
        self.swatch = QPushButton()
        self.swatch.setToolTip("Change trace color")
        self.swatch.setAccessibleName("Change trace color")
        self.swatch.setCursor(Qt.CursorShape.PointingHandCursor)
        self.swatch.setFixedSize(26, 7)
        self.swatch.clicked.connect(lambda: self.choose_device_color(self._active_id))
        caption.addWidget(self.swatch)
        self.instrument = _label("DMM Monitor", "value")
        self.instrument.setAlignment(_LEFT)
        self.instrument.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self.instrument.setMinimumWidth(15)
        caption.addWidget(self.instrument)
        self.function = _label("")
        caption.addWidget(self.function)
        caption.addStretch()
        main.addLayout(caption)
        digits = QHBoxLayout()
        digits.setSpacing(7)
        self._reading = _NumericLabel("reading", "-00.000 000 0")
        self._unit = _label("", "value")
        self._unit.setAlignment(_LEFT)
        digits.addWidget(self._reading, 1)
        digits.addWidget(self._unit)
        main.addLayout(digits, 2)
        self.top_layout.addLayout(main, 60)
        divider = self.divider = QLabel()
        divider.setObjectName("divider")
        divider.setFixedWidth(1)
        self.top_layout.addWidget(divider)
        self.standard_stats = QWidget()
        self.stats_grid = QGridLayout(self.standard_stats)
        self.stats_grid.setContentsMargins(0, 0, 0, 0)
        self.stats_grid.setVerticalSpacing(0)
        self.stats_grid.setColumnStretch(1, 1)
        self._stat_values = []
        self.stat_names = []
        self.stat_units = []
        for i, name in enumerate(("MIN", "AVG", "MAX")):
            label = _label(name)
            label.setAlignment(_LEFT)
            value = _NumericLabel("value", "-0.000 000 000")
            unit = _label("", "value")
            unit.setAlignment(_LEFT)
            self._stat_values.append(value)
            self.stat_names.append(label)
            self.stat_units.append(unit)
            self.stats_grid.addWidget(label, i, 0)
            self.stats_grid.addWidget(value, i, 1)
            self.stats_grid.addWidget(unit, i, 2)
        self.top_layout.addWidget(self.standard_stats, 39)
        self.overview_stats = OverviewTable()
        self.top_layout.addWidget(self.overview_stats, 56)
        self._top.mouseDoubleClickEvent = lambda e: self.action.emit("configure")

    def _make_toolbar(self, body):
        self.toolbar = QWidget()
        self.toolbar.setObjectName("plotToolbar")
        self.toolbar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        body.addWidget(self.toolbar)
        row = QHBoxLayout(self.toolbar)
        row.setContentsMargins(12, 7, 10, 7)
        row.setSpacing(8)

        def drop(key, hint, minimum, maximum):
            button = self._bind(key, DropButton(hint, minimum))
            self._tiles[key] = button
            button.setMaximumWidth(maximum)
            row.addWidget(button, 1)

        drop("type", "Plot type", 83, 141)
        row.addWidget(self._layout_switch())
        drop("x", "Horizontal axis", 69, 260)
        row.addWidget(self._bind("swap", Glyph("swap", "Swap X and Y")))
        drop("y", "Vertical axis", 69, 260)
        drop("time", "Time window", 72, 156)
        drop("scale", "Vertical scale", 105, 161)
        drop("tolerance", "Maximum time difference between paired readings", 73, 169)
        self.fit_button = QPushButton("Fit")
        self.fit_button.setFixedSize(47, 34)
        self.fit_button.setCheckable(True)
        self.fit_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.fit_button.setAccessibleName("Linear fit")
        self.fit_button.setToolTip("Y = aX + b · least-squares slope, intercept and R²")
        self.fit_button.setStyleSheet(
            "QPushButton{border:1px solid #536a81; font: 600 14px 'Segoe UI';} QPushButton:checked {color:#81ffec; border-color:#68e0ca;}"
        )
        self.fit_button.toggled.connect(lambda checked: self.xy.set_fit(checked))
        row.addWidget(self.fit_button)
        row.addWidget(self._bind("save_xy", Glyph("save_xy", "Export paired X–Y samples to CSV")))
        self._extra = self._bind("stat", QPushButton())
        self._extra.setObjectName("noise")
        self._extra.setToolTip("Cycle RMS noise, deviation and peak-to-peak")
        self._extra.setCursor(Qt.CursorShape.PointingHandCursor)
        self._extra.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        row.addWidget(self._extra, 2)
        # Keep the plot and time selectors together when the table replaces
        # the single statistic in the toolbar.
        self._toolbar_space = QWidget()
        row.addWidget(self._toolbar_space, 2)
        row.addWidget(self._bind("reset", Glyph("reset", "Reset chart and statistics")))
        row.addWidget(self._bind("fullscreen", Glyph("fullscreen", "Full screen  ·  F11")))

    def set_instruments_open(self, visible):
        self._buttons["instruments"].setChecked(visible)

    def set_devices(self, rows, active_id):
        self._active_id = active_id
        self._colors = {r["id"]: r.get("color") or device_color(i) for i, r in enumerate(rows)}
        self._plot.multi_device = len(rows) > 1
        active = next((r for r in rows if r["id"] == active_id), {})
        self.instrument.setText(active.get("model", ""))
        self.swatch.setVisible(bool(active.get("function")))
        self.instrument.setToolTip(active.get("identity", ""))
        self.function.setText(active.get("function", ""))
        color = self._colors.get(active_id, DEVICE_COLORS[0])
        if self.swatch.property("color") != color:
            self.swatch.setProperty("color", color)
            self.swatch.setStyleSheet(f"QPushButton {{background:{color}; border-radius:3px;}}")

    def choose_device_color(self, key):
        if key not in self._colors:
            return
        color = QColorDialog.getColor(
            QColor(self._colors[key]),
            self,
            "Instrument trace color",
            QColorDialog.ColorDialogOption.DontUseNativeDialog,
        )
        if color.isValid() and key in self._colors and color.name() != self._colors[key]:
            self.device_color_changed.emit(key, color.name())

    def set_traces(self, traces, *, active_offset=0.0, omitted=0):
        self._plot.set_traces(traces, active_offset)
        self._axis_note.setVisible(bool(omitted) and self.mode != "xy" and not self.showing_channels)
        if omitted:
            self._axis_note.setText(
                f"Showing {self._plot.unit or '—'}   ·   {omitted} {'instrument uses' if omitted == 1 else 'instruments use'} a different unit. Choose Chart to compare."
            )

    def set_connection(self, connected, detail=""):
        if self.instrument.text() == "No instrument":
            detail = "No connections"
        self._status.set_full_text(detail or ("Connected" if connected else "Disconnected"))

    def set_card_controls(self, controls):
        self.controls = controls
        if self.rack:
            self.rack.set_controls(controls)
        if self._choice_key in controls and not all(controls[self._choice_key][2:]):
            self.close_choices()

    def show_choices(self, key, title, choices, on_pick, *, multiple=False, disabled=()):
        self.close_choices()
        anchor = self._buttons.get(key)
        if anchor is None and self.rack is not None:
            anchor = self.rack.control_widget(key)
        if anchor is None:
            return
        menu = _MultiSelectMenu(self) if multiple else QMenu(self)
        self._choice_menu = menu
        self._choice_key = key
        if title:
            menu.addSection(title)
        for label, value, checked in choices:
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(checked)
            action.setEnabled(value not in disabled)
            action.triggered.connect(lambda _, v=value: on_pick(v))
        if multiple:
            menu.addSeparator()
            menu.addAction("Done", menu.close)

        def dismissed():
            if self._choice_menu is menu:
                self._choice_menu = self._choice_key = None
            menu.deleteLater()

        menu.aboutToHide.connect(dismissed)
        menu.setMinimumWidth(anchor.width())
        menu.popup(anchor.mapToGlobal(QPoint(0, anchor.height() + 3)))

    def close_choices(self):
        if self._choice_menu:
            self._choice_menu.close()

    def clear_measurements(self, extra_label: str = "DEV") -> None:
        """Clear the selected readout, frozen trace and spectrum cursor."""
        self.set_plot_options(held=False)
        self.set_traces(())
        self.set_measurements((), unit="", extra_label=extra_label)
        plot = self._plot
        if plot._spectrum_hover and plot.underMouse():
            QToolTip.hideText()
        plot.has_measurements = False
        plot._spectrum_hover = None
        plot.range_limits = None
        plot.y_limits = None
        plot.update()

    def set_measurements(
        self,
        points: Iterable[tuple[float, float]],
        *,
        reading: Real | str | None = None,
        minimum: Real | str | None = None,
        average: Real | str | None = None,
        maximum: Real | str | None = None,
        unit: str = "V",
        reading_unit: str | None = None,
        extra: Real | str | None = None,
        extra_label: str = "DEV",
        extra_unit: str | None = None,
        spectrum: Spectrum | None = None,
        spectrum_unit: str | None = None,
        spectrum_base_units: bool = False,
        spectrum_series_rate: float | None = None,
        spectrum_limits: tuple[float, float] | None = None,
        spectrum_live_view=None,
        breaks: tuple[float, ...] = (),
        plot_model: str | None = None,
        plot_only: bool = False,
    ) -> None:
        """Replace the plot's data and update the live reading and statistics."""
        self._plot.has_measurements = True
        reading_unit = unit if reading_unit is None else reading_unit
        if not plot_only:
            self._reading.setText(_reading_text(reading))
            self._unit.setText(reading_unit)
            for label, unit_label, v in zip(self._stat_values, self.stat_units, (minimum, average, maximum)):
                label.setText(_reading_text(v))
                unit_label.setText(unit)
        extra_text = _reading_text(extra)
        if not plot_only:
            self._extra.setText(
                f"{extra_label}   {extra_text} {extra_unit or unit}".strip()
                if extra_text != _EMPTY_READING
                else ""
            )
            self._extra.setEnabled(extra_text != _EMPTY_READING)
        self._plot.model = plot_model
        self._plot.unit = unit
        if self._plot.spectrum is not spectrum and self._plot._spectrum_hover:
            self._plot._spectrum_hover = None
            if self._plot.underMouse():
                QToolTip.hideText()
        self._plot.spectrum = spectrum
        self._plot.spectrum_series_rate = spectrum_series_rate
        self._plot.spectrum_limits = spectrum_limits
        density_unit = spectrum_unit or unit
        context = (
            spectrum_live_view,
            density_unit,
            spectrum_base_units,
            spectrum_limits if spectrum_live_view is not None else None,
        )
        if context != self._plot._spectrum_scale_context:
            self._plot._spectrum_scale_context = context
            self._plot._spectrum_scale = SpectrumScale(
                density_unit, spectrum_base_units, spectrum_live_view is not None
            )
        self._plot.set_points(points, breaks=breaks)

    def set_plot_options(
        self,
        *,
        mode: str | None = None,
        span: float | None = None,
        scale: str | None = None,
        y_limits: tuple[float, float] | None = None,
        range_limits: tuple[float, float] | None = None,
        held: bool | None = None,
        trace_color: str | QColor | None = None,
        live_sweep: bool | None = None,
    ) -> None:
        """Set plot options. Live charts with a fixed time window can use a cyclic sweep."""
        if mode is not None:
            name = {"histogram": "hist", "gist": "hist"}.get(mode.casefold(), mode.casefold())
            if name in _MODE and (self.mode != name or not self._tiles["type"].value):
                self.mode = name
                xy = name == "xy"
                self.xy.setVisible(xy)
                self._plot.setVisible(not xy)
                if not xy:
                    self._plot.mode = "chart" if name == "shared" else name
                self._tiles["type"].set_value(_MODE[name])
                self._plot.setAccessibleName(_MODE[name])
                self._axis_note.hide()
                self._refresh_readout()
        if span is not None and math.isfinite(span) and span >= 0:
            self._plot.span = span
            if span == 0:
                span_label = "All data"
            elif span >= 3600:
                span_label = f"{span / 3600:g} h"
            elif span >= 60:
                span_label = f"{span / 60:g} min"
            else:
                span_label = f"{span:g} s"
            self._tiles["time"].set_value(span_label, "Time   " if self.width() > 665 else "")
        if scale is not None and scale in _SCALE_LABELS:
            self._plot.scale = scale
        chart = self._plot.mode == "chart"
        self._tiles["scale"].setEnabled(chart)
        self._tiles["scale"].set_value(
            _SCALE_LABELS[self._plot.scale], "Scale   " if self.width() > 665 else ""
        )
        if live_sweep is not None:
            self._plot.live_sweep = live_sweep
        if y_limits is not None and self._valid_limits(y_limits):
            self._plot.y_limits = y_limits
        if range_limits is not None and self._valid_limits(range_limits):
            self._plot.range_limits = range_limits
        if held is not None:
            self._plot.set_held(held)

        if trace_color is not None:
            color = QColor(trace_color)
            if color.isValid():
                self._plot.trace_color = color
        self._plot.update()

    @staticmethod
    def _valid_limits(limits: tuple[float, float]) -> bool:
        low, high = limits
        return math.isfinite(low) and math.isfinite(high) and low < high

    @property
    def showing_channels(self):
        return self.mode == "chart" and self.workspace is not None

    def _refresh_readout(self):
        self._update_fonts(self.width(), self.height())

    def _update_visibility(self):
        xy = self.mode == "xy"
        channels = self.showing_channels
        if self.workspace is not None:
            self.surface.setVisible(not channels)
            self.workspace.setVisible(channels)
        self.layout_switch.setVisible(channels)
        for key in ("x", "y", "swap", "tolerance", "save_xy"):
            self._buttons[key].setVisible(xy)
        self.fit_button.setVisible(xy)
        self._tiles["type"].setMaximumWidth(89 if xy else 141)
        self._tiles["time"].setMaximumWidth(136 if xy else 156)
        self._tiles["tolerance"].setMaximumWidth(139)
        self._buttons["scale"].setVisible(self.mode == "shared" or (self.mode == "chart" and not channels))
        table = self.workspace is not None
        self._toolbar_space.setVisible(table and not channels and not xy)
        self._extra.setVisible(not xy and not table)
        self.standard_stats.setVisible(not table)
        self.overview_stats.setVisible(table)
        self.overview_stats.set_guides_enabled(channels)
        self._buttons["reset"].setVisible(not xy)
        self._buttons["time"].setVisible(not xy or self.width() > 725)
        self._buttons["fullscreen"].setVisible(not (xy or channels) or self.width() > 600)
        self.toolbar.layout().setSpacing(8 if self.width() >= 700 else 4)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_fonts(self.width(), self.height())

    def _update_fonts(self, width, height):
        self._update_visibility()
        for button in self.layout_buttons.values():
            button.setFont(_font(12 if width < 600 else 14, True))
        pad = max(10, min(30, width // 39))
        size = max(16, min(32, width // 36, height // 25))
        table = self.workspace is not None
        stacked = table and width < 820
        direction = QBoxLayout.Direction
        self.top_layout.setDirection(direction.TopToBottom if stacked else direction.LeftToRight)
        self.readout_layout.setDirection(direction.LeftToRight if stacked else direction.TopToBottom)
        self.divider.setVisible(not stacked)
        margin = 4 if stacked else size // 2
        self.top_layout.setContentsMargins(pad, margin, pad, margin)
        self.top_layout.setSpacing(4 if stacked else pad)
        self.top_layout.setStretch(0, 22 if stacked else (44 if table else 60))
        self.stats_grid.setHorizontalSpacing(max(4, pad // 2))
        top_height = round(size * 5.25)
        if table:
            top_height = min(196, max(152, width // 4)) if stacked else max(132, round(size * 5.8))
        self._top.setFixedHeight(top_height)
        self._reading.set_max_pixels(round(size * 2.66))
        self._unit.setFont(_reading_font(round(size * 1.35)))
        self.instrument.setFont(_font(size, True))
        self.function.setFont(_font(round(size * 0.8), True))
        for value, stat, unit in zip(self._stat_values, self.stat_names, self.stat_units):
            value.set_max_pixels(size)
            stat.setFont(_font(max(10, round(size * 0.75)), True, "Bahnschrift"))
            unit.setFont(_reading_font(max(10, round(size * 0.8))))
        for key, button in self._tiles.items():
            button.setFont(_font(max(12, min(17, width // 57)), True))
            if key in ("time", "scale"):
                button.prefix = ("Time   " if key == "time" else "Scale   ") if width > 665 else ""
            button.fit_text()
        self._axis_note.setFont(_font(max(10, min(14, width // 66))))

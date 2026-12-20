"""Shared-axis trend, histogram and spectral density plots."""

import math
from bisect import bisect_left
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QToolTip,
    QWidget,
)

from dmm_monitor.panel_controls import _MUTED, DEVICE_COLORS, _reading_font, _reading_html
from dmm_monitor.readout import (
    engineering,
    format_display_number,
    group_digits,
    temperature_bounds,
    temperature_decimals,
    voltage_display_quantum,
)
from dmm_monitor.spectrum import MAX_FFT_WINDOW, Spectrum

_GRID = "#285544"
_FRAME = "#447560"


def _sample_rate_text(rate: float) -> str:
    return group_digits(f"{rate:.0f}" if rate >= 1000 else f"{rate:.4g}")


class SpectrumScale:
    """Keep live density limits steady and always include the current peaks."""

    def __init__(self, unit, base_units, live):
        self.base_unit = self.unit = unit
        self.base_units = base_units
        self.live = live
        self.divisor = 1
        self.limits = None  # log10 in the original measurement units per sqrt(Hz)
        self.history = deque(maxlen=8)
        self.last_asd = None
        self.other_asd = ()
        self.has_positive = False

    @staticmethod
    def _outer_tick(exponent, upward):
        decade = math.floor(exponent)
        ticks = (decade, decade + math.log10(2), decade + math.log10(5), decade + 1)
        if upward:
            return next(tick for tick in ticks if tick >= exponent)
        return next(tick for tick in reversed(ticks) if tick <= exponent)

    def update(self, result, others=()):
        data = result.asd if result else ()
        extra = tuple(item.asd for item in others)
        if (
            data is self.last_asd
            and len(extra) == len(self.other_asd)
            and all(left is right for left, right in zip(extra, self.other_asd))
        ):
            return
        self.last_asd = data
        self.other_asd = extra
        positive = [
            value for values in (data, *extra) for value in values if value > 0 and math.isfinite(value)
        ]
        self.has_positive = bool(positive)
        if not positive:
            if not self.live:
                self.limits = None
                self.divisor, self.unit = 1, self.base_unit
            return
        if result and result.message and not extra and self.live and self.limits is not None:
            return  # Redisplaying the previous spectrum does not age the scale.
        maximum = max(positive)
        low, high = math.log10(min(positive)), math.log10(maximum)
        if self.live:
            self.history.append((low, high))
            recent_low = min(bounds[0] for bounds in self.history)
            recent_high = max(bounds[1] for bounds in self.history)
            bottom, top = self.limits or (math.inf, -math.inf)
            # Expand immediately with headroom. Contract only when an entire
            # history fits over half a decade inside the respective boundary.
            if low < bottom or recent_low - bottom > 0.5:
                bottom = self._outer_tick(recent_low - 0.12, False)
            if high > top or top - recent_high > 0.5:
                top = self._outer_tick(recent_high + 0.12, True)
            self.limits = bottom, top
            # The prefix follows the retained scale instead of a fluctuating bin.
            maximum = 10.0 ** min(top, 308)
        else:
            bottom, top = math.floor(low), math.ceil(high)
            self.limits = (bottom - 1, top + 1) if bottom == top else (bottom, top)
        if not self.base_units:
            self.divisor, self.unit = engineering(maximum, self.base_unit)


@dataclass
class _Trace:
    color: QColor
    points: tuple
    breaks: tuple[float, ...]
    spectrum: Spectrum | None
    spectrum_limits: tuple | None


class MeasurementPlot(QWidget):
    def __init__(self):
        super().__init__()
        self.setAccessibleName("Measurement chart")
        self.setMinimumSize(270, 165)
        self.has_measurements = False
        self.points: tuple[tuple[float, float], ...] = ()
        self.breaks: tuple[float, ...] = ()
        self.frozen_points: tuple[tuple[float, float], ...] | None = None
        self.span = 0.0
        self.live_sweep = False
        self.mode = "chart"
        self.scale = "auto"
        self.y_limits: tuple[float, float] | None = None
        self.range_limits: tuple[float, float] | None = None
        self.trace_color = QColor(DEVICE_COLORS[0])
        self.traces = ()
        self.multi_device = False
        self.active_offset = 0.0
        self.model: str | None = None
        self.unit = "V"
        self.spectrum: Spectrum | None = None
        self.spectrum_series_rate = None
        self.spectrum_limits = None
        self._spectrum_hover = None
        self._spectrum_scale_context = None
        self._spectrum_scale = SpectrumScale("V", False, False)

    @staticmethod
    def _points(points):
        valid = []
        for x, y in points:
            if math.isfinite(x) and math.isfinite(y):
                valid.append((float(x), float(y)))
        if any(before[0] > after[0] for before, after in zip(valid, valid[1:])):
            valid.sort(key=lambda point: point[0])
        return tuple(valid)

    def set_points(self, points: Iterable[tuple[float, float]], *, breaks=()) -> None:
        self.points = self._points(points)
        self.breaks = tuple(breaks)
        # A pause stops the worker. If the selection changed, the frozen
        # points must follow the newly selected meter, including its final sample.
        if self.frozen_points is not None:
            self.frozen_points = self.points
        self.update()

    def set_traces(self, traces, active_offset):
        self.active_offset = active_offset
        self.traces = tuple(
            _Trace(
                QColor(row["color"]),
                self._points(row.get("points", ())),
                tuple(row.get("breaks", ())),
                row.get("spectrum"),
                row.get("spectrum_limits"),
            )
            for row in traces
        )
        self.update()

    def set_held(self, held: bool) -> None:
        if held and self.frozen_points is None:
            self.frozen_points = self.points
        elif not held:
            self.frozen_points = None

    def _visible(self) -> tuple[tuple[tuple[float, float], ...], float, float]:
        series = self.points if self.frozen_points is None else self.frozen_points
        if self.span == 0:
            if not series:
                return (), 0.0, 10.0
            start = series[0][0]
            end = series[-1][0]
            return series, start, end if end > start else start + 1.0
        end = max(self.span, series[-1][0]) if series else self.span
        start = end - self.span
        first = bisect_left(series, (start, -math.inf))
        return series[first:], start, end

    def _visible_traces(self):
        if not self.traces and not self.active_offset:
            points, start, end = self._visible()
            return [(self.trace_color, points)], start, end
        main = self.points if self.frozen_points is None else self.frozen_points
        if self.active_offset:
            main = tuple((x + self.active_offset, y) for x, y in main)
        traces = [(self.trace_color, main), *((trace.color, trace.points) for trace in self.traces)]
        populated = [points for _, points in traces if points]
        if not populated:
            return traces, 0.0, self.span or 10.0
        end = max(points[-1][0] for points in populated)
        if self.span:
            end = max(self.span, end)
            start = end - self.span
            traces = [(color, points[bisect_left(points, (start, -math.inf)) :]) for color, points in traces]
        else:
            start = min(points[0][0] for points in populated)
        return traces, start, end if end > start else start + 1

    @staticmethod
    def _sweep_segments(
        points: tuple[tuple[float, float], ...],
        span: float,
    ) -> tuple[float, list[tuple[float, float]], list[tuple[float, float]]]:
        newest = points[-1][0]
        start = math.floor(newest / span) * span
        split = bisect_left(points, (start, -math.inf))
        # Older points remain on the right until the next pass paints over them.
        previous = [(x - (start - span), y) for x, y in points[:split]]
        current = [(x - start, y) for x, y in points[split:]]
        return newest - start, current, previous

    def _value_limits(self, values: list[float], scale: str, divisions: int = 4) -> tuple[float, float]:
        if scale == "fixed" and self.y_limits:
            return self.y_limits
        if scale == "range" and (self.range_limits or self.y_limits):
            return self.range_limits or self.y_limits
        quantum = voltage_display_quantum(self.unit)
        if not values:
            extent = max(1.0, 4 * (quantum or 0))
            return -extent, extent

        low, high = min(values), max(values)
        if scale == "zero":
            low, high = min(0.0, low), max(0.0, high)
        decimals = temperature_decimals(self.model, self.unit)
        if decimals is not None:
            return temperature_bounds(low, high, decimals, divisions, zero=scale == "zero")
        width = high - low
        if quantum and width < 8 * quantum:
            mid = round((low + high) / (2 * quantum)) * quantum
            half_width = max(4 * quantum, abs(mid) * 1e-9 if width == 0 else width * 0.58)
            if scale == "zero" and low == 0 and high > 0:
                return 0, 2 * half_width
            if scale == "zero" and low < 0 and high == 0:
                return -2 * half_width, 0
            return mid - half_width, mid + half_width
        if width == 0:
            half_width = max(abs(low) * 1e-9, 1e-12)
            return low - half_width, high + half_width
        pad = width * 0.08
        if scale == "zero":
            return low - (pad if low < 0 else 0), high + (pad if high > 0 else 0)
        return low - pad, high + pad

    def _value_formatter(self, low: float, high: float, divisions: int):
        if temperature_decimals(self.model, self.unit) is not None:
            return lambda value: format_display_number(value, self.unit, model=self.model)
        step = (high - low) / max(1, divisions)
        places = min(13, max(0, math.ceil(-math.log10(step)) + 1))
        magnitude = max(abs(low), abs(high))
        if voltage_display_quantum(self.unit) is not None:
            digits = max(1, min(15, 2 + math.ceil(math.log10(max(magnitude, step) / step))))
            return lambda value: format_display_number(value, self.unit, digits)
        if magnitude >= 1e6 or places > 10:
            significant = min(14, max(3, 2 + math.ceil(math.log10(magnitude / step))))
            return lambda value: group_digits(f"{value:.{significant - 1}e}")

        def fixed(value: float) -> str:
            zero_limit = 0.5 * 10**-places
            text = f"{0.0 if abs(value) < zero_limit else value:.{places}f}"
            return group_digits(text.rstrip("0").rstrip(".") if places else text)

        return fixed

    @staticmethod
    def _envelope(points, start: float, end: float, pixels: int):
        if len(points) <= max(2, pixels * 2):
            return points

        result = []
        buckets = {}
        factor = pixels / (end - start)
        for index, (x, y) in enumerate(points):
            column = min(pixels - 1, max(0, int((x - start) * factor)))
            if column not in buckets:
                buckets[column] = [index, index, index, index]
                continue
            record = buckets[column]
            if y < points[record[1]][1]:
                record[1] = index
            if y > points[record[2]][1]:
                record[2] = index
            record[3] = index
        for indices in buckets.values():
            result.extend(points[index] for index in sorted(set(indices)))
        return result

    @staticmethod
    def _histogram(values: list[float], low: float, high: float) -> list[int]:
        bins = 32
        counts = [0] * bins
        factor = bins / (high - low)
        for value in values:
            if low <= value <= high:
                index = min(bins - 1, int((value - low) * factor))
                counts[index] += 1
        return counts

    @staticmethod
    def _time_tick(elapsed: float, span: float, last: bool = False) -> str:
        if span >= 3600:
            hours, minutes = divmod(round(elapsed / 60), 60)
            label, unit = f"{group_digits(str(hours))}:{minutes:02d}", "h"
        elif span >= 60:
            minutes, seconds = divmod(round(elapsed), 60)
            label, unit = f"{minutes}:{seconds:02d}", "min"
        else:
            label, unit = group_digits(f"{elapsed:.3g}"), "s"
        return f"{label} {unit}" if last else label

    @staticmethod
    def _trace_runs(points, breaks):
        """Split before decimation so no stroke bridges a gap between acquisitions."""
        first = 0
        for start in breaks:
            index = bisect_left(points, (start, -math.inf), lo=first)
            if index > first:
                yield points[first:index]
            first = index
        if first < len(points):
            yield points[first:] if first else points

    def _draw_trace(self, painter, points, x_low, x_high, width, x_pixel, y_pixel, breaks=()) -> None:
        pixels = max(1, round(width))
        for run in self._trace_runs(points, breaks):
            visible = self._envelope(run, x_low, x_high, pixels)
            self._draw_run(painter, visible, x_pixel, y_pixel)

    @staticmethod
    def _draw_run(painter, visible, x_pixel, y_pixel):
        vertices = QPolygonF([QPointF(x_pixel(x), y_pixel(y)) for x, y in visible])
        if len(visible) == 1:
            painter.drawEllipse(vertices[0], 2.5, 2.5)
            return
        # A thick, antialiased path with thousands of nearly vertical joins
        # can block the Qt rasterizer for seconds. A cosmetic pen uses the
        # single-pixel line rasterizer even on a high-DPI screen.
        painter.save()
        if len(visible) > 96:
            pen = painter.pen()
            pen.setWidth(0)
            painter.setPen(pen)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.drawPolyline(vertices)
        painter.restore()

    @staticmethod
    def _log_ticks(low: float, high: float, max_ticks: int) -> list[float]:
        """Return logarithmic positions for readable 1–2–5 grid lines."""
        span = high - low
        stride = max(1, math.ceil(span / max_ticks))
        offsets = (0, math.log10(2), math.log10(5)) if span * 3 <= max_ticks else (0,)
        first = math.floor(low / stride) * stride
        ticks = [
            decade + offset
            for decade in range(first, math.ceil(high) + 1, stride)
            for offset in offsets
            if low + 1e-8 < decade + offset < high - 1e-8
        ]
        return [low, *ticks, high]

    def _draw_spectrum(self, painter) -> None:
        metrics = painter.fontMetrics()
        line = metrics.height()
        available = self.rect().adjusted(7, 2, -7, -2)
        white = QColor("#ffffff")
        painter.fillRect(self.rect(), QColor("#000000"))
        spectra = [
            (self.trace_color, self.spectrum, self.spectrum_limits),
            *((trace.color, trace.spectrum, trace.spectrum_limits) for trace in self.traces),
        ]
        populated = [(c, s, limits) for c, s, limits in spectra if s and s.frequencies]
        result = populated[0][1] if populated else self.spectrum
        self._spectrum_hover = None
        fields = ["", "", ""]
        compact = available.width() < metrics.horizontalAdvance(
            "Sample rate 0.000 888 8 Hz (instrument timer)    Band limit 0.000 888 8 Hz    Δf 0.000 888 Hz"
        )
        rate_label = "Fs" if compact else "Sample rate"
        host, instrument = ("PC", "DMM") if compact else ("PC clock", "instrument timer")
        if result is not None and result.sample_rate:
            rate = result.sample_rate
            source = host if result.timing_source == "host" else instrument
            fields[0] = f"{rate_label} {_sample_rate_text(rate)} Hz ({source})"
            if result.frequencies:
                upper = group_digits(f"{result.frequencies[-1]:.4g}")
                label = "Nyquist" if math.isclose(result.frequencies[-1], rate / 2) else "Band limit"
                fields[1] = f"{label} {upper} Hz"
            if result.resolution:
                fields[2] = f"Δf {group_digits(f'{result.resolution:.3g}')} Hz"
        # Size slots from the available window, never from the latest sample or status.
        exemplars = (
            f"{rate_label} 0.000 888 8 Hz ({instrument})",
            "Band limit 0.000 888 8 Hz",
            "Δf 0.000 888 Hz",
        )
        x, y = 0, 0
        flags = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        painter.setPen(white)
        for field, exemplar in zip(fields, exemplars):
            slot = metrics.horizontalAdvance(exemplar) + 10
            if x and x + slot > available.width():
                x, y = 0, y + line
            painter.drawText(QRectF(available.left() + x, available.top() + y, slot, line), flags, field)
            x += slot
        header_height = y + 2 * line
        if result is not None and result.frequencies:
            note = result.message or result.notice
            if self.spectrum_series_rate is not None:
                throughput = _sample_rate_text(self.spectrum_series_rate)
                note = "   ·   ".join(filter(None, (note, f"Session average {throughput} samples/s")))
            painter.setPen(QColor("#ffc568" if result.message else _MUTED))
            painter.drawText(
                QRectF(available.left(), available.top() + y + line, available.width(), line),
                flags,
                metrics.elidedText(note, Qt.TextElideMode.ElideRight, available.width()),
            )

        message = result.message if result is not None and not result.frequencies else ""
        if result is None:
            message = "Waiting for spectrum data"
        scale = self._spectrum_scale
        scale.update(result, [s for _, s, _ in populated[1:]])
        if not message and not scale.has_positive:
            message = "Spectral density is zero throughout the selected time window"
        bounds = []
        for _, spec, limits in spectra:
            if limits is not None:
                bounds.append(limits)
            elif spec and spec.sample_rate and spec.sample_rate > 0:
                bounds.append((spec.sample_rate / MAX_FFT_WINDOW, spec.sample_rate / 2))
            elif spec and spec.frequencies and spec.frequencies[-1] > spec.frequencies[0] > 0:
                bounds.append((spec.frequencies[0], spec.frequencies[-1]))
        limits = (min(lo for lo, _ in bounds), max(hi for _, hi in bounds)) if bounds else None
        if limits is None:
            painter.setPen(QColor(_MUTED))
            painter.drawText(
                available.adjusted(8, header_height + 6, -8, 0),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                message,
            )
            return

        divisor = scale.divisor
        density_unit = f"{scale.unit}/√Hz"
        x_low, x_high = (math.log10(bound) for bound in limits)
        y_ticks = []
        if scale.limits is not None:
            y_low, y_high = (bound - math.log10(divisor) for bound in scale.limits)
            y_ticks = self._log_ticks(y_low, y_high, max(2, available.height() // (2 * line)))

        def label(log_value):
            return group_digits(f"{10**log_value:.4g}")

        tick_width = max(metrics.horizontalAdvance(text) for text in ("0.000 888 8", "8.888e-308")) + 4
        left, right = tick_width + 6, tick_width / 2 + 4
        graph = QRectF(
            left,
            header_height + line + 8,
            max(1, self.width() - left - right),
            max(1, self.height() - header_height - 3 * line - 18),
        )
        # Use the stable timing reference for pixels per decade only. The padding
        # in that reference is not measured bandwidth. End the labelled axis at
        # the last available FFT bin, without sliding the other frequency ticks.
        upper = max((spec.frequencies[-1] for _, spec, _ in populated), default=None)
        if upper is not None:
            x_high = max(x_high, math.log10(upper))
        x_ticks = self._log_ticks(x_low, x_high, max(3, int(graph.width()) // 60))
        if upper is not None and math.log10(upper) > x_low:
            last_bin = math.log10(upper)
            graph.setWidth(graph.width() * (last_bin - x_low) / (x_high - x_low))
            x_high = last_bin
            x_ticks = [tick for tick in x_ticks if tick < x_high - 1e-8] + [x_high]

        def x_pixel(v):
            return graph.left() + (v - x_low) * graph.width() / (x_high - x_low)

        def y_pixel(v):
            return graph.bottom() - (v - y_low) * graph.height() / (y_high - y_low)

        painter.setPen(white)
        painter.drawText(
            QRectF(6, header_height + 3, self.width() - 12, line),
            Qt.AlignmentFlag.AlignLeft,
            f"Amplitude spectral density, {density_unit}",
        )
        painter.drawText(
            QRectF(graph.left(), graph.bottom() + line + 4, graph.width(), line),
            Qt.AlignmentFlag.AlignCenter,
            "Frequency, Hz",
        )

        last_y = math.inf
        for i, tick in enumerate(y_ticks):
            y = y_pixel(tick)
            painter.setPen(QPen(QColor(_GRID), 1))
            painter.drawLine(QPointF(graph.left(), y), QPointF(graph.right(), y))
            if i in (0, len(y_ticks) - 1) or (last_y - y > line + 2 and y - graph.top() > line + 2):
                painter.setPen(white)
                painter.drawText(
                    QRectF(0, y - line / 2, left - 5, line),
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    label(tick),
                )
                last_y = y
        prev_right = -math.inf
        final_left = graph.right() - metrics.horizontalAdvance(label(x_high)) / 2
        for i, tick in enumerate(x_ticks):
            x = x_pixel(tick)
            painter.setPen(QPen(QColor(_GRID), 1))
            painter.drawLine(QPointF(x, graph.top()), QPointF(x, graph.bottom()))
            width = metrics.horizontalAdvance(label(tick)) + 4
            if i in (0, len(x_ticks) - 1) or (
                x - width / 2 > prev_right + 4 and x + width / 2 < final_left - 4
            ):
                painter.setPen(white)
                painter.drawText(
                    QRectF(x - width / 2, graph.bottom() + 2, width, line),
                    Qt.AlignmentFlag.AlignCenter,
                    label(tick),
                )
                prev_right = x + width / 2
        painter.setPen(QPen(QColor(_FRAME), 1))
        painter.drawRect(graph)
        if message:
            painter.setPen(QColor(_MUTED))
            painter.drawText(
                graph.adjusted(8, 4, -8, -4), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, message
            )
            return
        painter.save()
        painter.setClipRect(graph)
        # Another instrument may extend beyond the selected card's band.
        if len(populated) > 1:
            band_x = x_pixel(math.log10(result.frequencies[-1]))
            if graph.right() - band_x > 2:
                painter.setPen(QPen(self.trace_color, 1, Qt.PenStyle.DashLine))
                painter.drawLine(QPointF(band_x, graph.top()), QPointF(band_x, graph.bottom()))
        for color, spec, _ in reversed(populated):
            painter.setPen(QPen(color, 1.5))
            run = []
            for freq, asd in zip(spec.frequencies, spec.asd):
                if freq > 0 and asd > 0:
                    run.append((math.log10(freq), math.log10(asd / divisor)))
                elif run:
                    self._draw_trace(painter, run, x_low, x_high, graph.width(), x_pixel, y_pixel)
                    run = []
            self._draw_trace(painter, run, x_low, x_high, graph.width(), x_pixel, y_pixel)
        painter.restore()
        self._spectrum_hover = graph, x_low, x_high, result, divisor, density_unit

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.ToolTip and self._spectrum_hover and self.mode == "spectrum":
            graph, x_low, x_high, result, divisor, unit = self._spectrum_hover
            if graph.contains(QPointF(event.pos())):
                fraction = (event.pos().x() - graph.left()) / graph.width()
                freq = 10 ** (x_low + (x_high - x_low) * fraction)
                if freq < result.frequencies[0] or freq > result.frequencies[-1]:
                    QToolTip.hideText()
                    return True
                index = min(bisect_left(result.frequencies, freq), len(result.frequencies) - 1)
                if index and freq - result.frequencies[index - 1] < result.frequencies[index] - freq:
                    index -= 1
                frequency = group_digits(f"{result.frequencies[index]:.5g}")
                density = group_digits(f"{result.asd[index] / divisor:.3g}")
                QToolTip.showText(
                    event.globalPos(), _reading_html(f"{frequency} Hz   ·   {density} {unit}"), self
                )
                return True
        return super().event(event)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        if not self.has_measurements and not self.traces:
            painter.fillRect(self.rect(), Qt.GlobalColor.black)
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setFont(_reading_font(max(10, min(16, self.width() // 57))))
        if self.mode == "spectrum":
            self._draw_spectrum(painter)
            return
        metrics = painter.fontMetrics()

        traces, time_low, time_high = self._visible_traces()
        points = traces[0][1]
        values = [value for _, data in traces for _, value in data]
        chart = self.mode == "chart"
        sweep = chart and self.live_sweep and self.span > 0 and not self.traces
        y_divisions = 4
        x_divisions = 4 if self.width() < 980 else 6
        low, high = self._value_limits(
            values, self.scale if chart else "auto", y_divisions if chart else x_divisions
        )
        if chart:
            value_label = self._value_formatter(low, high, y_divisions)
            y_low, y_high = low, high
            x_low, x_high = (0.0, self.span) if sweep else (time_low, time_high)

            def y_labels(value: float) -> str:
                label = value_label(value)
                return f"{label} {self.unit}" if value == y_high and self.unit else label

            def x_labels(seconds: float) -> str:
                elapsed = seconds if self.traces else seconds - x_low
                return self._time_tick(elapsed, x_high - x_low, seconds == x_high)
        else:
            histograms = [(color, self._histogram([v for _, v in data], low, high)) for color, data in traces]
            largest = max(max(counts) for _, counts in histograms)
            y_high = max(4, math.ceil(largest / y_divisions) * y_divisions)
            y_low = 0
            x_low, x_high = low, high
            value_label = self._value_formatter(low, high, x_divisions)

            def x_labels(value: float) -> str:
                label = value_label(value)
                return f"{label} {self.unit}" if value == x_high and self.unit else label

            def y_labels(count):
                return group_digits(str(round(count)))

        y_ticks = [y_low + (y_high - y_low) * i / y_divisions for i in range(y_divisions)] + [y_high]
        x_ticks = [x_low + (x_high - x_low) * i / x_divisions for i in range(x_divisions)] + [x_high]
        x_texts = [x_labels(tick) for tick in x_ticks]
        x_widths = [metrics.horizontalAdvance(text) + 4 for text in x_texts]
        voltage_axis = voltage_display_quantum(self.unit) is not None
        typical_width = metrics.horizontalAdvance("-8 888.888 888 888 mV") if voltage_axis else 0
        left = max(
            37,
            (typical_width if chart else typical_width / 2) + 10,
            max(metrics.horizontalAdvance(y_labels(tick)) for tick in y_ticks) + 10,
            math.ceil(x_widths[0] / 2) + 2,
        )
        right = max(
            16,
            math.ceil(x_widths[-1] / 2) + 2,
            (metrics.horizontalAdvance("888:88 min") if chart else typical_width) / 2 + 4,
        )
        bottom = metrics.height() + 10
        graph = QRectF(left, 12, max(1, self.width() - left - right), max(1, self.height() - 12 - bottom))
        # Keep the grid intact and choose evenly spaced labels that actually fit.
        tick_spacing = graph.width() / x_divisions
        label_stride = next(
            (
                stride
                for stride in range(1, x_divisions + 1)
                if x_divisions % stride == 0 and stride * tick_spacing >= max(x_widths) + 4
            ),
            x_divisions,
        )
        live_single = self.live_sweep and not self.multi_device
        painter.fillRect(graph, Qt.GlobalColor.black)
        axis_text = QColor(_MUTED if live_single else "#ffffff")

        def x_pixel(value: float) -> float:
            return graph.left() + (value - x_low) / (x_high - x_low) * graph.width()

        def y_pixel(value: float) -> float:
            return graph.bottom() - (value - y_low) / (y_high - y_low) * graph.height()

        for i, tick in enumerate(y_ticks):
            y = y_pixel(tick)
            painter.setPen(QPen(QColor(_GRID), 1))
            painter.drawLine(QPointF(graph.left(), y), QPointF(graph.right(), y))
            if chart and i < y_divisions and value_label(tick) == value_label(y_ticks[i + 1]):
                continue
            painter.setPen(axis_text)
            painter.drawText(
                QRectF(0, y - metrics.height() / 2, left - 6, metrics.height()),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                y_labels(tick),
            )
        for i, tick in enumerate(x_ticks):
            x = x_pixel(tick)
            painter.setPen(QPen(QColor(_GRID), 1))
            painter.drawLine(QPointF(x, graph.top()), QPointF(x, graph.bottom()))
            if i % label_stride:
                continue
            painter.setPen(axis_text)
            painter.drawText(
                QRectF(x - x_widths[i] / 2, graph.bottom() + 3, x_widths[i], metrics.height()),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                x_texts[i],
            )
        painter.setPen(QPen(QColor(_FRAME), 1))
        painter.drawRect(graph)

        if not values:
            painter.setPen(QColor(_MUTED))
            painter.drawText(graph, Qt.AlignmentFlag.AlignCenter, "Waiting for readings")
            return

        painter.save()
        painter.setClipRect(graph)
        if sweep:
            cursor, current, previous = self._sweep_segments(points, self.span)
            cursor_x = min(graph.right() - 1, max(graph.left() + 1, x_pixel(cursor)))
            gap = 4
            painter.setPen(QPen(self.trace_color, 1.5))
            sweep_start = math.floor(points[-1][0] / self.span) * self.span
            for segment, clip_left, clip_right, origin in (
                (current, graph.left(), cursor_x - gap, sweep_start),
                (previous, cursor_x + gap, graph.right(), sweep_start - self.span),
            ):
                if segment and clip_right > clip_left:
                    painter.save()
                    painter.setClipRect(
                        QRectF(clip_left, graph.top(), clip_right - clip_left, graph.height()),
                        Qt.ClipOperation.IntersectClip,
                    )
                    breaks = (t - origin for t in self.breaks)
                    self._draw_trace(painter, segment, 0, self.span, graph.width(), x_pixel, y_pixel, breaks)
                    painter.restore()
            painter.setPen(QPen(QColor("#73dd5c"), 2))
            painter.drawLine(QPointF(cursor_x, graph.top()), QPointF(cursor_x, graph.bottom()))
        elif chart:
            if not self.traces:
                last_x = x_pixel(points[-1][0])
                cursor = QColor(self.trace_color)
                cursor.setAlpha(110)
                painter.setPen(QPen(cursor, 1))
                painter.drawLine(QPointF(last_x, graph.top()), QPointF(last_x, graph.bottom()))
            for index in reversed(range(len(traces))):
                color, data = traces[index]
                breaks = (
                    self.traces[index - 1].breaks if index else (t + self.active_offset for t in self.breaks)
                )
                painter.setPen(QPen(color, 1.5))
                self._draw_trace(painter, data, x_low, x_high, graph.width(), x_pixel, y_pixel, breaks)
        else:
            for index, (color, counts) in enumerate(histograms):
                bin_width = graph.width() / len(counts)
                bar_width = bin_width / len(histograms)
                for i, count in enumerate(counts):
                    if count:
                        top = y_pixel(count)
                        left = graph.left() + i * bin_width + index * bar_width
                        painter.fillRect(
                            QRectF(left, top, max(0.5, bar_width - 1), graph.bottom() - top), color
                        )
        painter.restore()

        if self.frozen_points is not None:
            painter.setPen(QColor(_MUTED))
            painter.drawText(
                graph.adjusted(6, 4, -7, -4),
                Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight,
                "PAUSED",
            )

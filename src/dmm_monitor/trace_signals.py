"""Per-channel display state and time alignment, independent of acquisition settings."""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache

from dmm_monitor.capabilities import FUNCTIONS
from dmm_monitor.panel_controls import device_color
from dmm_monitor.readout import engineering, measurement_readout, parse_range_limit, temperature_decimals
from dmm_monitor.session_data import SeriesKey, Session

SignalKey = tuple[str, str]
LAYOUTS = {"overview": "Overview", "lanes": "Lanes", "overlay": "Overlay"}
_FUNCTIONS = {
    "VOLT:DC": "DCV",
    "VOLT:AC": "ACV",
    "CURR:DC": "DCI",
    "CURR:AC": "ACI",
    "RES": "Ω 2W",
    "FRES": "Ω 4W",
}
_CHANNEL_COLORS = (
    "#64befe",
    "#f692bc",
    "#bd9cfb",
    "#53dfcc",
    "#ff996a",
    "#81ccf9",
    "#b3db79",
    "#e9acfa",
    "#f6d487",
    "#83aafa",
    "#f6a96a",
    "#7ac2ef",
    "#f8b4e1",
    "#adc5fc",
    "#64dfc9",
    "#b8d36e",
    "#f39494",
    "#77bde3",
    "#fab877",
    "#bad6fa",
)


def _scale_label(step, unit):
    divisor, display = engineering(step, unit)
    return f"{step / divisor:g} {display}/div"


@lru_cache(maxsize=64)
def _scale_steps(model, unit):
    # Four vertical divisions per signal. Never print the same temperature on adjacent ticks.
    digits = temperature_decimals(model, unit)
    minimum = -digits if digits is not None else -9
    maximum = {"°C": 3, "°F": 3, "K": 3, "V": 3, "A": 2, "F": 1}.get(unit, 9)
    return tuple(
        (step, _scale_label(step, unit))
        for power in range(minimum, maximum + 1)
        for step in (float(f"{n}e{power}") for n in (1, 2, 5))
    )


@dataclass(slots=True)
class _Adjustment:
    unit: str
    session_id: str
    reference: float
    per_div: float | None = None
    center: float | None = None
    offset: float = 0


@dataclass(slots=True)
class Trace:
    """Only paint data are reduced. The cursor always looks up the original series."""

    key: SignalKey
    label: str
    function: str
    color: str
    unit: str
    model: str
    selected: bool
    focused: bool
    session: Session
    series: SeriesKey | None
    start: int
    reference: float
    value: str = "—"
    points: tuple[tuple[float, float], ...] = ()
    breaks: tuple[float, ...] = ()
    center: float = 0.0
    per_div: float = 1.0
    offset: float = 0.0
    auto: bool = True
    scales: tuple[tuple[float, str], ...] = ()
    time_zero: float = 0.0
    first_x: float = 0.0
    last_x: float = 0.0
    nominal: float | None = None
    offline: bool = False
    guide: tuple[float, float, float, float, float, float] | None = None
    smoothed: tuple[tuple[tuple[float, float], ...], ...] = ()
    marker_points: tuple[tuple[float, float], ...] = ()
    band_radius: float | None = None
    annotation: str = ""

    @property
    def scale_label(self):
        return _scale_label(self.per_div, self.unit)

    @property
    def origin_label(self):
        return self.format_value(self.center - self.offset * self.per_div)

    def format_value(self, value):
        text, unit = measurement_readout(value, self.unit, self.nominal, model=self.model)
        return f"{text} {unit}".strip()

    def point_at(self, x):
        if self.series is None or x < self.first_x - 1e-9 or x > self.last_x + 1e-9:
            return None
        row = self.session.nearest(
            self.series, min(self.last_x, max(self.first_x, x)) + self.time_zero, self.start
        )
        if not row or row.overload or row.value is None:
            return None
        return row.time_seconds - self.time_zero, row.value - self.reference

    def value_at(self, x):
        point = self.point_at(x)
        return self.format_value(point[1]) if point else "—"

    def adjust(self, setting, left):
        self.scales = _scale_steps(self.model, self.unit)
        self.auto = setting.per_div is None
        self.offset = setting.offset
        if not self.auto:
            self.per_div = setting.per_div
            if setting.center is not None:
                self.center = setting.center
                return
        # A stopped channel may still have old points preceding the common window.
        values = [value for t, value in self.points if t >= left]
        if values:
            low, high = min(values), max(values)
            self.center = (low + high) / 2
            if not self.auto:
                # With more than four divisions of drift, keep the latest
                # reading on screen. Lock the new level until the next reset.
                if high - low > 4 * self.per_div:
                    self.center = values[-1]
                setting.center = self.center
                return
            # Reserve enough headroom for the full ±0.5 division adjustment.
            target = max((high - low) / 2.8, abs(self.center) * 1e-8)
        else:
            if not self.auto:
                return  # Keep the manual scale pending until a valid reading arrives.
            target = 0.1 if self.unit in ("°C", "°F", "K") else 1
        self.per_div = next((v for v, _ in self.scales if v >= target), max(target, self.scales[-1][0]))
        if temperature_decimals(self.model, self.unit) is not None:
            self.center = round(self.center, 3)


def _channels(view):
    """Use one series per physical input. A user-selected archive series wins ties."""
    series = view.visible_series
    by_channel = {}
    if series:
        by_channel.update((item.channel, item) for item in view.session.keys)
        by_channel[series.channel] = series
    if view.is_live_series or not series:
        if not view.selection.get("resource") and not view.link and not series:
            return {}
        config = view.config if view.is_live_series and series else view.current
        channels = config.get("channels") or ()
        for number in channels:
            by_channel.setdefault(str(number), None)
        if not by_channel and view.model != "34970A":
            by_channel[""] = None
    return by_channel


class TraceBoard:
    """Maintain selections by (instrument id, channel), never by row number or label."""

    def __init__(self):
        self.mode = "overview"
        self.traces: dict[SignalKey, Trace] = {}
        self.focus = None
        self.hidden = set()
        self.follow_active = False
        self.limits = (0.0, 1.0)
        self._settings = {}
        self._windows = {}
        self._colors = {}

    def toggle(self, key, *, solo=False):
        if key not in self.traces:
            return
        # A manual edit starts with the channels currently shown by Active only.
        self.follow_active = False
        if solo:
            self.hidden = set(self.traces) - {key}
            self.focus = key
        elif key in self.hidden:
            self.hidden.remove(key)
            self.focus = key
        elif any(k != key and k not in self.hidden for k in self.traces):
            self.hidden.add(key)

    def select(self, preset, active):
        if preset == "active":
            self.follow_active = True
            self.hidden = {key for key in self.traces if key[0] != active}
        elif preset == "all":
            self.follow_active = False
            self.hidden.clear()
        elif preset == "first10":
            self.follow_active = False
            # Disconnected profiles must not consume any of the ten Overview slots.
            available = [k for k, t in self.traces.items() if self.mode != "overview" or not t.offline]
            if available:
                self.hidden = set(self.traces) - set(available[:10])

    def set_scale(self, key, step):
        trace = self.traces.get(key)
        if trace and (step is None or step in dict(trace.scales)):
            setting = self._settings[key]
            has_data = trace.points and trace.points[-1][0] >= self.limits[0]
            setting.center = trace.center if step is not None and has_data else None
            setting.per_div = step

    def lane_targets(self):
        if self.mode != "lanes":
            return {}
        return {
            key: (trace.session, trace.series)
            for key, trace in self.traces.items()
            if trace.selected and trace.series is not None
        }

    def recenter_lanes(self, targets):
        """Only recenter lanes still showing the series seen before confirmation."""
        for key, source in self.lane_targets().items():
            if targets.get(key) == source:
                setting = self._settings[key]
                setting.offset = 0.0
                setting.center = None

    def set_offset(self, key, value):
        if key in self._settings and math.isfinite(value):
            self._settings[key].offset = max(-0.5, min(0.5, value))

    def _color(self, key, colors):
        if not key[1]:
            return colors[key[0]]
        if key not in self._colors or self._colors[key] in colors.values():
            used = set(colors.values()) | set(self._colors.values())
            i = 3
            while device_color(i) in used:
                i += 1
            self._colors[key] = next((c for c in _CHANNEL_COLORS if c not in used), device_color(i))
        return self._colors[key]

    def clear_history(self):
        self.traces.clear()
        self._windows.clear()

    def _window(self, trace, left, width):
        series = trace.series
        session = trace.session
        # A slower channel can end well before the right edge. Reduce from
        # the shared left edge, caching until it crosses another raw reading.
        edge = trace.start
        if left > trace.first_x:
            edge = session.series_edge(series, trace.start, left + trace.time_zero)
        cache_key = (
            session,
            series,
            session.series_len(series),
            trace.start,
            edge,
            width,
            trace.time_zero,
            trace.reference,
        )
        cached = self._windows.get(trace.key)
        if cached and cached[0] == cache_key:
            return cached
        samples = session.series_window(series, edge, plot_width=width)
        if edge > trace.start:
            samples.insert(0, session.series_first(series, edge - 1))
        gaps = session.series_breaks(series, max(trace.start, edge - 1))
        points = []
        interrupted = False
        breaks = [t - trace.time_zero for t in gaps]
        for sample in samples:
            if sample.overload or sample.value is None or sample.time_seconds is None:
                interrupted = True
                continue
            x = sample.time_seconds - trace.time_zero
            if interrupted:
                breaks.append(x)
                interrupted = False
            points.append((x, sample.value - trace.reference))
        return cache_key, tuple(points), tuple(sorted(breaks))

    def update(self, devices, titles, colors, active, channel_name, span, width):
        inputs = {device: _channels(view) for device, view in devices.items()}
        sources = {
            (device, channel): series
            for device, signals in inputs.items()
            for channel, series in signals.items()
        }
        # Card changes, reconnects and scanner reconfiguration all pass through
        # here. Resolve the filter before computing the shared time window.
        if self.follow_active:
            self.hidden = {key for key in sources if key[0] != active}
        selected = [k for k in sources if k not in self.hidden]
        if not selected and sources and not self.follow_active:
            self.hidden.discard(next(iter(sources)))
            selected = [next(iter(sources))]
        if self.focus not in selected:
            self.focus = next((k for k in selected if k[0] == active), selected[0] if selected else None)
        traces = {}
        origins = {}
        for key, series in sources.items():
            device, channel = key
            view = devices[device]
            model = series.model if series else view.model
            mode = series.mode if series else view.current.get("function", "")
            fallback = FUNCTIONS.get(mode)
            unit = series.unit if series else (fallback.unit if fallback else "")
            name = titles[device]
            if channel:
                name = " · ".join(filter(None, (channel, channel_name(key), name)))
            ref = view.rel if series == view.series else view.bases.get(series)
            color = colors[device] if len(inputs[device]) == 1 else self._color(key, colors)
            trace = Trace(
                key,
                name,
                _FUNCTIONS.get(mode, mode),
                color,
                unit,
                model,
                key not in self.hidden,
                self.focus == key,
                view.session,
                series,
                view.resets.get(series, 0),
                ref or 0.0,
            )
            traces[key] = trace
            # A CSV opened explicitly is independent of the meter's connection.
            archive = series is not None and not view.is_live_series
            trace.offline = view.phase in ("offline", "connecting") and not archive
            if not series:
                continue
            last = view.session.series_first(series, view.session.series_len(series) - 1)
            if last:
                trace.nominal = (
                    None if mode in ("TEMP", "FREQ", "PER") else parse_range_limit(series.range_label, unit)
                )
                trace.value = trace.format_value(
                    None if last.overload or last.value is None else last.value - trace.reference
                )
            # Only plotted signals may contribute to the common time axis.
            if not trace.selected or (self.mode == "overview" and trace.offline):
                continue
            first = view.session.series_first(series, trace.start)
            if not first or first.time_seconds is None or not last or last.time_seconds is None:
                continue
            origins[key] = view.chart_origin(series)
            trace.time_zero = first.time_seconds
            trace.last_x = last.time_seconds - first.time_seconds
        # Work with relative seconds to preserve the resolution of fast hardware timers.
        epoch = min((t for t in origins.values() if t is not None), default=0.0)
        local_origins = {}
        for key, origin in origins.items():
            if origin is None:
                # Some archives have only relative timestamps. Channels of a single scan
                # still share one clock, including the delay between successive inputs.
                local_origins[key[0]] = min(local_origins.get(key[0], math.inf), traces[key].time_zero)
        right = 0.0
        for key, origin in origins.items():
            trace = traces[key]
            trace.first_x = origin - epoch if origin is not None else trace.time_zero - local_origins[key[0]]
            trace.time_zero -= trace.first_x
            trace.last_x += trace.first_x
            right = max(right, trace.last_x)
        # A fixed time window fills from the left before scrolling. Leave the
        # unused time empty, without extending samples, guides or statistics.
        if span:
            right = max(right, span)
            left = right - span
        else:
            left = 0.0
            right = max(right, 1e-6) if right else 1.0
        self.limits = left, right
        # Discard caches for hidden or replaced series. Archive sessions can be very large.
        windows = {}
        density = 8 if self.mode == "overview" else max(1, min(5, len(selected) // 4))
        for key, trace in traces.items():
            if key in origins and trace.last_x >= left:
                visible = windows[key] = self._window(trace, left, max(24, width // density))
                _, trace.points, trace.breaks = visible
            context = trace.unit, trace.session.session_id, trace.reference
            setting = self._settings.get(key)
            if not setting or (setting.unit, setting.session_id, setting.reference) != context:
                self._settings[key] = _Adjustment(*context)
            trace.adjust(self._settings[key], left)
        self.traces = traces
        self._windows = windows
        return tuple(traces.values())

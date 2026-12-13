"""Pair actual readings on a common clock without interpolation or sample reuse."""

from __future__ import annotations

import math
from bisect import bisect_left
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from functools import cache
from statistics import median_low
from typing import TYPE_CHECKING

from dmm_monitor.capabilities import FUNCTIONS
from dmm_monitor.readout import engineering

if TYPE_CHECKING:
    from dmm_monitor.device_view import DeviceView
    from dmm_monitor.session_data import Sample

MAX_SAMPLES = 8192
MAX_AUTO_SKEW_S = 0.250
_FUNCTIONS = {
    **{mode: function.label for mode, function in FUNCTIONS.items()},
    "VOLT:DC": "DCV",
    "VOLT:AC": "ACV",
    "CURR:DC": "DCI",
    "CURR:AC": "ACI",
    "RES": "Ω 2W",
    "FRES": "Ω 4W",
    "DIOD": "Diode",
}


@dataclass(frozen=True, slots=True)
class XYPair:
    x_time_s: float
    y_time_s: float
    x: float
    y: float
    x_raw: float
    y_raw: float

    @property
    def delta_s(self) -> float:
        return self.y_time_s - self.x_time_s


@dataclass(frozen=True)
class LinearFit:
    slope: float
    intercept: float
    r_squared: float | None
    endpoints: tuple[tuple[float, float], tuple[float, float]]


def linear_fit(pairs: tuple[XYPair, ...]) -> LinearFit | None:
    """Ordinary least squares on displayed values. Shift first to retain small variations."""
    if len(pairs) < 2:
        return None
    first = pairs[0]
    x = [p.x - first.x for p in pairs]
    y = [p.y - first.y for p in pairs]
    mx, my = math.fsum(x) / len(x), math.fsum(y) / len(y)
    xx = math.fsum((v - mx) ** 2 for v in x)
    if xx == 0:
        return None
    yy = math.fsum((v - my) ** 2 for v in y)
    xy = math.fsum((a - mx) * (b - my) for a, b in zip(x, y, strict=True))
    slope = xy / xx
    intercept = math.fsum((first.y, my, -slope * first.x, -slope * mx))
    r_squared = min(1.0, (xy / math.sqrt(xx) / math.sqrt(yy)) ** 2) if yy else None
    # Evaluate around the measured range instead of subtracting a large intercept.
    endpoints = tuple((first.x + v, first.y + my + slope * (v - mx)) for v in (min(x), max(x)))
    return LinearFit(slope, intercept, r_squared, endpoints)


@dataclass(frozen=True)
class Axis:
    unit: str = ""
    divisor: float = 1.0
    reference: float | None = None
    channel: str = ""
    session_id: str = ""
    base_unit: str = ""
    mode: str = ""

    @property
    def function(self) -> str:
        return _FUNCTIONS.get(self.mode, self.mode)

    @classmethod
    def from_view(cls, view: DeviceView | None):
        key = view.visible_series if view else None
        if not key:
            return cls()
        divisor, unit = engineering(view.divisor, key.unit)
        return cls(unit, divisor, view.rel, key.channel, key.session_id, key.unit, key.mode)

    def display(self, value: float) -> float:
        return (value - (self.reference or 0)) / self.divisor


@dataclass(frozen=True)
class XYResult:
    pairs: tuple[XYPair, ...] = ()
    tolerance_s: float = 0.0
    x_axis: Axis = Axis()
    y_axis: Axis = Axis()
    message: str = ""
    truncated: bool = False
    clock: str = "unix"


def _tail(view: DeviceView) -> tuple[list[Sample], bool]:
    key = view.visible_series
    count = view.session.series_len(key) - view.resets.get(key, 0)
    return view.session.series(key, limit=min(MAX_SAMPLES, max(0, count))), count > MAX_SAMPLES


def _time(sample: Sample, shared_clock: bool) -> float | None:
    if shared_clock:
        return sample.time_seconds
    stamp = sample.timestamp
    if isinstance(stamp, datetime):
        if stamp.tzinfo is None:
            return None
        stamp = stamp.timestamp()
    if stamp is None:
        return None
    if sample.instrument_time is not None and sample.elapsed_s is not None:
        # A USB packet has one receipt stamp and elapsed time, but the individual
        # conversions use the instrument clock, including its restart offset.
        return (stamp - sample.elapsed_s) + sample.time_seconds
    return stamp


@dataclass
class _Timeline:
    times: list[float]
    values: list[float | None]
    breaks: set[int]
    period: float | None

    @classmethod
    def build(cls, samples: list[Sample], shared_clock: bool, name: str):
        times = []
        values = []
        breaks = set()
        steps = []
        previous_epoch = None
        for sample in samples:
            stamp = _time(sample, shared_clock)
            if stamp is None or not math.isfinite(stamp):
                raise ValueError(f"{name} has no reliable timestamps for a shared clock.")
            if times:
                delta = stamp - times[-1]
                if delta < 0:
                    raise ValueError(f"{name} timestamps run backwards. Check the recording clock.")
                if delta == 0:
                    # Several readings with only one receipt stamp have no
                    # defensible ordering. Keep a barrier at this timestamp.
                    values[-1] = None
                    continue
                if sample.scan_epoch_s != previous_epoch:
                    breaks.add(len(times) - 1)
                else:
                    steps.append(delta)
            previous_epoch = sample.scan_epoch_s
            times.append(stamp)
            values.append(None if sample.overload else sample.value)
        period = median_low(steps) if steps else None
        if period:
            breaks.update(i for i in range(len(times) - 1) if times[i + 1] - times[i] > 3 * period)
        return cls(times, values, breaks, period)

    def crosses_break(self, index: int, other_time: float) -> bool:
        if other_time == self.times[index]:
            return False
        return (index if other_time > self.times[index] else index - 1) in self.breaks


def _match(x: _Timeline, y: _Timeline, x_axis: Axis, y_axis: Axis, cutoff: float, tolerance: float):
    """Linear mutual-nearest join. Resolve ties toward the earlier reading on each side."""
    xs, ys = x.times, y.times
    start = bisect_left(xs, cutoff)
    j = bisect_left(ys, cutoff)
    if j >= len(ys):
        return
    for i in range(start, len(xs)):
        tx = xs[i]
        while j + 1 < len(ys) and abs(ys[j + 1] - tx) < abs(ys[j] - tx):
            j += 1
        ty = ys[j]
        skew = abs(ty - tx)
        if skew > tolerance:
            continue
        if i > start and abs(xs[i - 1] - ty) <= skew:
            continue
        if i + 1 < len(xs) and abs(xs[i + 1] - ty) < skew:
            continue
        # Test eligibility after matching so a missing reading or overload
        # cannot be silently replaced by its next valid neighbour.
        vx, vy = x.values[i], y.values[j]
        if vx is None or vy is None or x.crosses_break(i, ty) or y.crosses_break(j, tx):
            continue
        yield XYPair(tx, ty, x_axis.display(vx), y_axis.display(vy), vx, vy)


def pair_sources(
    x_view: DeviceView | None,
    y_view: DeviceView | None,
    span: float = 0,
    tolerance_s: float | None = None,
) -> XYResult:
    """Match a bounded tail per source, with one trailing window on the shared clock."""
    return pair_series(x_view, [y_view], span, tolerance_s)[0]


def pair_series(
    x_view: DeviceView | None,
    y_views: Iterable[DeviceView | None],
    span: float = 0,
    tolerance_s: float | None = None,
) -> tuple[XYResult, ...]:
    """Match each Y independently to the same X readings, in selection order.

    Use the largest selected display scale for each physical unit. Convert from
    raw readings once, keeping the REL offset and channel of each instrument.
    """
    if tolerance_s is not None and (not math.isfinite(tolerance_s) or tolerance_s < 0):
        raise ValueError("The maximum time difference must be finite and nonnegative.")
    if not math.isfinite(span) or span < 0:
        raise ValueError("The time window must be finite and nonnegative.")
    x_axis = Axis.from_view(x_view)
    ys = [(view, Axis.from_view(view)) for view in y_views]
    scales = {}
    for _, axis in ys:
        if axis.base_unit not in scales or axis.divisor > scales[axis.base_unit].divisor:
            scales[axis.base_unit] = axis
    can_match = x_view and x_view.visible_series and any(view and view.visible_series for view, _ in ys)
    x_samples, x_clipped = _tail(x_view) if can_match else ([], False)
    x_relative = all(row.instrument_time is not None or row.elapsed_s is not None for row in x_samples)

    @cache
    def x_timeline(shared):
        return _Timeline.build(x_samples, shared, "X")

    def pair_y(y_view, axis):
        scale = scales[axis.base_unit]
        y_axis = replace(axis, unit=scale.unit, divisor=scale.divisor)
        options = dict(x_axis=x_axis, y_axis=y_axis, tolerance_s=tolerance_s or 0)
        if x_view is None or y_view is None:
            return XYResult(**options, message="Select a source for each axis.")
        if not x_samples or not y_view.visible_series:
            return XYResult(**options, message="Waiting for readings on both axes.")
        same_recording = x_view.session is y_view.session or (
            x_view.source is not None and x_view.source == y_view.source
        )
        if same_recording and x_view.visible_series == y_view.visible_series:
            return XYResult(**options, message="Choose two different sources for X and Y.")
        y_samples, y_clipped = _tail(y_view)
        if not y_samples:
            return XYResult(**options, message="Waiting for readings on both axes.")
        # Relative clocks are comparable only inside one acquisition.
        shared = (
            same_recording
            and x_axis.session_id == y_axis.session_id
            and x_relative
            and all(row.instrument_time is not None or row.elapsed_s is not None for row in y_samples)
        )
        if shared:
            options["clock"] = "session"
        try:
            x = x_timeline(shared)
            y = _Timeline.build(y_samples, shared, "Y")
        except ValueError as exc:
            return XYResult(**options, message=str(exc))
        cutoff = max(x.times[-1], y.times[-1]) - span if span else -math.inf
        options["truncated"] = (x_clipped and x.times[0] >= cutoff) or (y_clipped and y.times[0] >= cutoff)
        return _pair_timelines(x, y, cutoff, tolerance_s, options)

    return tuple(pair_y(view, axis) for view, axis in ys)


def _pair_timelines(x, y, cutoff, tolerance_s, options):
    if tolerance_s is None:
        periods = [p for p in (x.period, y.period) if p]
        tolerance_s = min(MAX_AUTO_SKEW_S, min(periods) / 2) if periods else 0
        options["tolerance_s"] = tolerance_s
    if max(cutoff, x.times[0], y.times[0]) > min(x.times[-1], y.times[-1]):
        return XYResult(**options, message="No time overlap in the selected window.")
    if not any(value is not None for value in x.values) or not any(value is not None for value in y.values):
        return XYResult(**options, message="No valid readings with distinct timestamps on both axes.")
    pairs = tuple(_match(x, y, options["x_axis"], options["y_axis"], cutoff, tolerance_s))
    message = "" if pairs else "No matching readings. Check the time window and maximum Δt."
    return XYResult(**options, pairs=pairs, message=message)

"""Background moving-median analysis and optional guides for the selected chart signal."""

from dataclasses import dataclass
from math import inf
from threading import Event
from time import monotonic

from dmm_monitor.session_data import SeriesKey, Session
from dmm_monitor.smoothed_trend import TrendResult, trend_statistics


@dataclass(frozen=True, slots=True)
class StatisticsSource:
    """Selected readings when the plot has no time-domain channel trace."""

    session: Session
    series: SeriesKey
    start: int
    reference: float
    color: str


def apply_guide(trace, mode, stats, trend, noise_note, noise_rms: float | None = None):
    """Attach one guide to a new trace in the same coordinates as its plotted readings."""
    if mode == "ns":
        trace.annotation = noise_note
        trace.smoothed, trace.band_radius = (), None
        if noise_rms is None or not 0 <= noise_rms < inf or stats.count < 2:
            return
    if not mode or not stats.count or stats.first_time is None:
        return
    x0 = stats.first_time - trace.time_zero
    x1 = stats.last_time - trace.time_zero
    reference = trace.reference

    def project(point):
        return point[0] - trace.time_zero, point[1] - reference

    if mode in ("minimum", "average", "maximum"):
        y = getattr(stats, mode) - reference
        trace.guide = x0, x1, y, y, y, y
        marker = {"minimum": stats.minimum_point, "maximum": stats.maximum_point}.get(mode)
        if marker is not None:
            trace.marker_points = (project(marker),)
    elif mode == "peak_to_peak":
        low, high = stats.minimum - reference, stats.maximum - reference
        trace.guide = x0, x1, low, low, high, high
    elif trend.segments and trend.span is not None:
        trace.smoothed = tuple(tuple(map(project, segment)) for segment in trend.segments)
        if mode == "trend_delta":
            trace.marker_points = trace.smoothed[0][0], trace.smoothed[-1][-1]
        elif mode in ("residual_rms", "ns"):
            trace.band_radius = noise_rms if mode == "ns" else trend.residual_rms


class OverviewAnalysis:
    """Keep the seven windowed metrics together. Never queue work behind a running calculation."""

    def __init__(self):
        self._source = self._pending = self._ready = None
        self._next = 0.0
        self._deferred = False

    def clear(self):
        if self._pending:
            _, future, cancel = self._pending
            cancel.set()
            future.cancel()
        self._source = self._pending = self._ready = None
        self._next = 0.0
        self._deferred = False

    @property
    def needs_refresh(self):
        if self._pending is not None:
            return self._pending[1].done()
        return self._deferred and monotonic() >= self._next

    def update(self, trace, stats, span, interval, pool):
        session, series = trace.session, trace.series
        source = session, series, trace.start, span, interval
        if self._source != source or not stats.count:
            self.clear()
            self._source = source
        if not stats.count or stats.first_time is None:
            return stats, TrendResult()
        self._deferred = False
        if self._pending and self._pending[1].done():
            previous, future, _ = self._pending
            self._pending = None
            self._ready = previous, future.result()
        if self._ready and self._ready[0] == stats:
            return self._ready
        if stats.stop_index - stats.start_index <= 256:
            if self._pending:
                self.clear()
                self._source = source
            self._ready = stats, trend_statistics(session, series, stats, interval)
        else:
            if self._ready and self._ready[0].stop_index <= stats.start_index:
                self._ready = None
            if self._pending is None and (not self._ready or monotonic() >= self._next):
                cancel = Event()
                future = pool.submit(trend_statistics, session, series, stats, interval, cancel)
                self._pending = stats, future, cancel
                self._next = monotonic() + 0.5
            elif self._pending is None:
                # A paused meter still needs one last refresh after the throttle expires.
                self._deferred = True
        return self._ready or (stats, TrendResult())

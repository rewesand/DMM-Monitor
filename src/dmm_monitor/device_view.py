"""Per-instrument desktop session and display settings."""

from dataclasses import dataclass, field, fields
from datetime import datetime
from pathlib import Path
from threading import Event

from dmm_monitor.measurement_preferences import MeasurementPreferences
from dmm_monitor.series_presentation import SeriesPresentation
from dmm_monitor.session_data import SeriesKey, Session

# A stalled paint or modal dialog can leave a large backlog. Catch up in
# order without unpacking the entire history during a single GUI tick.
_NOISE_BATCH = 2048


class ConnectionView:
    def __init__(self):
        self.pause_requested = Event()


@dataclass
class DeviceView(SeriesPresentation):
    """Fields shared by the readout, menus, analysis and export of a single meter."""

    phase: str = "offline"
    identity: str = ""
    model: str = "34410A"
    ports: dict = field(default_factory=dict)
    measurements: MeasurementPreferences | None = None
    current: dict = field(default_factory=dict)
    selection: dict = field(default_factory=dict)
    session: Session = field(default_factory=Session)
    series: SeriesKey | None = None
    config: dict = field(default_factory=dict)
    actual: dict = field(default_factory=dict)
    source: Path | None = None
    link: ConnectionView | None = None
    connection_view: ConnectionView = field(default_factory=ConnectionView)
    engine_session: str | None = None
    last_link_error: str | None = None
    last_state: tuple | None = None
    is_live_series: bool = False
    awaiting_new_series: bool = False
    held: bool = False
    configuring: bool = False
    self_test_available: bool = False
    rel: float | None = None
    bases: dict = field(default_factory=dict)
    resets: dict = field(default_factory=dict)
    band_noise: dict = field(default_factory=dict)
    offline_settings: dict = field(default_factory=dict)
    noise_offset: int = 0
    spectrum_starts: dict[SeriesKey, int] = field(default_factory=dict)
    spectrum_pending: tuple | None = None
    spectrum_result: object = None
    spectrum_view: tuple | None = None
    spectrum_count: int = -1
    spectrum_next_update: float = 0
    spectrum_reference_rates: dict = field(default_factory=dict)
    divisor: float = 1
    fixed: tuple | None = None
    scale: str = "auto"
    color: str = "#00ff00"

    @property
    def visible_series(self):
        return None if self.awaiting_new_series or self.phase in ("starting", "connecting") else self.series

    def sync(self, node):
        """Reflect confirmed worker state without copying or serializing measurement history."""
        changed_session = self.engine_session != node.session.session_id
        self.engine_session = node.session.session_id
        self.phase, self.model = node.phase, node.model
        self.configuring = node.pending_config is not None
        self.self_test_available = node.can_self_test()
        self.last_link_error = node.last_link_error
        self.selection = node.saved_connection()
        self.identity = node.identity
        self.link = self.connection_view if node.link else None
        self.ports, self.current = node.ports, node.current
        self.awaiting_new_series = node.awaiting_new_series or (
            node.phase == "ready" and bool(node.ports) and not node.current.get("channels")
        )
        paused = bool(node.link and node.link.pause_requested.is_set())
        if paused:
            self.connection_view.pause_requested.set()
        else:
            self.connection_view.pause_requested.clear()
        if changed_session and (node.is_live_series or self.is_live_series):
            self.source = node.source
            self.session = node.session
            self.series = node.series
            self.is_live_series = node.is_live_series
            self.noise_offset = 0
            self.band_noise.clear()
            self.bases.clear()
            self.resets.clear()
            self.spectrum_starts.clear()
            self.rel = self.fixed = self.spectrum_result = self.spectrum_view = None
            self.scale = "auto"
        self.held = node.held
        if self.is_live_series:
            self.actual, self.config = node.actual, node.config
            if self.series is None:
                self.series = node.series
            end = min(len(self.session.samples), self.noise_offset + _NOISE_BATCH)
            for sample in self.session.samples[self.noise_offset : end]:
                self.feed_noise(sample)
            self.noise_offset = end
        state = (
            self.phase,
            self.model,
            self.held,
            paused,
            self.current,
            self.actual,
            self.awaiting_new_series,
            self.ports,
            self.identity,
            self.selection,
            self.configuring,
            self.self_test_available,
            self.last_link_error,
            self.noise_offset,
        )
        changed = changed_session or state != self.last_state
        self.last_state = state
        return changed

    def chart_origin(self, key=None):
        """UTC of the plotted origin, using host elapsed time to align hardware-timed blocks."""
        key = key or self.visible_series
        first = self.session.series_first(key, self.resets.get(key, 0)) if key else None
        if first is None or first.timestamp is None:
            return None
        wall = first.timestamp.timestamp() if isinstance(first.timestamp, datetime) else first.timestamp
        if first.elapsed_s is not None and first.time_seconds is not None:
            return wall - first.elapsed_s + first.time_seconds
        return wall


def use_selected_device(cls):
    """Bind the existing single-instrument menu and export methods to the selected row."""
    for item in fields(DeviceView):
        key = item.name
        setattr(
            cls,
            key,
            property(
                lambda self, k=key: getattr(self.selected_device, k),
                lambda self, value, k=key: setattr(self.selected_device, k, value),
            ),
        )
    return cls

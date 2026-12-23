"""Time-stamped DMM readings, per-series statistics, and CSV storage."""

from __future__ import annotations

import csv
import json
import math
from bisect import bisect_left
from collections.abc import Iterable, Iterator
from concurrent.futures import CancelledError
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from typing import NamedTuple, Self
from uuid import uuid4

from dmm_monitor.sample_store import PackedSeries, SampleOrder, TrendIndex, valid_points
from dmm_monitor.window_stats import WindowIndex, WindowStatistics


class SeriesKey(NamedTuple):
    session_id: str
    model: str
    mode: str
    range_label: str
    unit: str
    channel: str
    nplc: float | None
    autozero: bool | None


@dataclass(frozen=True, slots=True)
class Sample:
    timestamp: datetime | float | None
    value: float | None
    model: str
    mode: str
    range_label: str
    unit: str
    channel: str = ""
    session_id: str = ""
    overload: bool = False
    instrument_time: float | None = None
    elapsed_s: float | None = None
    nplc: float | None = None
    autozero: bool | None = None
    overload_latched: bool = False
    # Origin of the current uninterrupted acquisition pass, including after a manual pause.
    scan_epoch_s: float = 0.0
    # First reading of a hardware burst: True for automatic rearm, False for a fresh start.
    # Other readings and recordings predating this marker leave it unset.
    auto_rearm: bool | None = None

    def __post_init__(self):
        if self.value is not None and (not math.isfinite(self.value) or abs(self.value) >= 9.0e37):
            object.__setattr__(self, "overload", True)

    @property
    def key(self) -> SeriesKey:
        return SeriesKey(
            self.session_id,
            self.model,
            self.mode,
            self.range_label,
            self.unit,
            str(self.channel),
            self.nplc,
            self.autozero,
        )

    @property
    def time_seconds(self) -> float | None:
        """Return the instrument time when available, or the real host time."""
        if self.instrument_time is not None:
            return self.scan_epoch_s + self.instrument_time
        if self.elapsed_s is not None:
            return self.elapsed_s
        if isinstance(self.timestamp, datetime):
            return self.timestamp.timestamp()
        return self.timestamp


@dataclass(frozen=True, slots=True)
class Statistics:
    count: int = 0
    minimum: float | None = None
    maximum: float | None = None
    average: float | None = None
    peak_to_peak: float | None = None
    rms: float | None = None
    sample_deviation: float | None = None
    overload_count: int = 0
    overload_latched: bool = False


class _StatisticsAccumulator:
    def __init__(self):
        self.count = 0
        self.minimum = math.inf
        self.maximum = -math.inf
        self.mean = 0.0
        self.m2 = 0.0
        self.overload_count = 0
        self.overload_latched = False

    def add(self, sample: Sample, recorded_latch: bool) -> None:
        if recorded_latch:
            self.overload_latched = False
        self.overload_latched |= sample.overload or sample.overload_latched
        if sample.overload:
            self.overload_count += 1
            return
        value = sample.value
        if value is None:
            return
        self.count += 1
        self.minimum = min(self.minimum, value)
        self.maximum = max(self.maximum, value)
        delta = value - self.mean
        self.mean += delta / self.count
        self.m2 += delta * (value - self.mean)

    def snapshot(self) -> Statistics:
        overload = {
            "overload_count": self.overload_count,
            "overload_latched": self.overload_latched,
        }
        if not self.count:
            return Statistics(**overload)
        m2 = max(0.0, self.m2)
        return Statistics(
            count=self.count,
            minimum=self.minimum,
            maximum=self.maximum,
            average=self.mean,
            peak_to_peak=self.maximum - self.minimum,
            rms=math.sqrt(m2 / self.count),
            sample_deviation=math.sqrt(m2 / (self.count - 1)) if self.count > 1 else None,
            **overload,
        )


class Session:
    """Keep replay history and compute independent, incremental series statistics."""

    def __init__(self, session_id: str | None = None, *, metadata: dict | None = None):
        self.session_id = session_id or uuid4().hex
        self.metadata = dict(metadata or {})
        self.samples: list[Sample] | SampleOrder = []
        self._series: dict[SeriesKey, list[Sample] | PackedSeries] = {}
        self._statistics: dict[SeriesKey, _StatisticsAccumulator] = {}
        self._window_stats: dict[SeriesKey, WindowIndex] = {}
        self._unaligned: set[SeriesKey] = set()
        self._trend_blocks: dict[SeriesKey, TrendIndex] = {}

    @property
    def keys(self) -> tuple[SeriesKey, ...]:
        return tuple(self._series)

    @property
    def latest_key(self) -> SeriesKey | None:
        return self.samples[-1].key if self.samples else None

    def append(self, sample: Sample, *, recorded_latch: bool = False) -> Sample:
        """Store and return the reading with its session ID and latched status."""
        if not sample.session_id:
            sample = replace(sample, session_id=self.session_id)
        key = sample.key
        if key not in self._series:
            self._series[key] = []
            self._statistics[key] = _StatisticsAccumulator()
            self._window_stats[key] = WindowIndex()
            self._trend_blocks[key] = TrendIndex()
        accumulator = self._statistics[key]
        accumulator.add(sample, recorded_latch)
        if accumulator.overload_latched != sample.overload_latched:
            sample = replace(sample, overload_latched=accumulator.overload_latched)
        readings = self._series[key]
        if isinstance(readings, list) and (
            (sample.model == "34410A" and sample.instrument_time is not None)
            or (
                sample.model == "34401A"
                and sample.mode == "VOLT:DC"
                and sample.nplc == 0.02
                and sample.range_label != "AUTO"
                and sample.instrument_time is None
                and sample.elapsed_s is not None
            )
        ):
            if isinstance(self.samples, list):
                self.samples = SampleOrder(self.samples)
            packed = PackedSeries()
            for existing in readings:
                packed.append(existing)
            self._series[key] = readings = packed
        if key not in self._unaligned:
            time_value = sample.time_seconds
            previous = readings[-1].time_seconds if readings else None
            if (
                time_value is None
                or not math.isfinite(time_value)
                or (previous is not None and time_value < previous)
            ):
                self._unaligned.add(key)
                self._trend_blocks.pop(key, None)
            elif sample.auto_rearm is not None and previous is not None:
                period = previous - readings[-2].time_seconds if len(readings) > 1 else 0
                gap = time_value - previous
                threshold = max(0.1, 5 * period)
                if gap >= threshold or math.isclose(gap, threshold):
                    self._trend_blocks[key].breaks.append((len(readings), time_value))
        readings.append(sample)
        if len(readings) % WindowIndex.block_size == 0:
            self._window_stats[key].append_block(readings, key not in self._unaligned)
        if len(readings) % TrendIndex.block_size == 0 and key not in self._unaligned:
            self._trend_blocks[key].append_block(readings)
        if isinstance(self.samples, SampleOrder):
            self.samples.appended_to(readings)
        else:
            self.samples.append(sample)
        return sample

    def series(self, key: SeriesKey | None = None, *, limit: int | None = None) -> list[Sample]:
        readings = self._series.get(key or self.latest_key, [])
        if limit is None:
            return readings[:]
        return readings[-limit:] if limit > 0 else []

    def series_len(self, key: SeriesKey | None = None) -> int:
        return len(self._series.get(key or self.latest_key, ()))

    def series_first(self, key: SeriesKey | None = None, offset: int = 0) -> Sample | None:
        readings = self._series.get(key or self.latest_key)
        return readings[offset] if readings and 0 <= offset < len(readings) else None

    def nearest(self, key: SeriesKey, at: float, start: int = 0) -> Sample | None:
        """Find a real reading for a time cursor, even when the display is decimated."""
        readings = self._series.get(key)
        if not readings or key in self._unaligned or not 0 <= start < len(readings):
            return None
        if at < readings[start].time_seconds or at > readings[-1].time_seconds:
            return None
        index = bisect_left(readings, at, lo=start, key=lambda row: row.time_seconds)
        right = readings[index]
        if index == start or at == right.time_seconds:
            return right
        if right.auto_rearm is not None and any(i == index for i, _ in self._trend_blocks[key].breaks):
            return None
        left = readings[index - 1]
        return left if at - left.time_seconds <= right.time_seconds - at else right

    def series_breaks(
        self, key: SeriesKey | None = None, start_index: int = 0, span: float = 0
    ) -> tuple[float, ...]:
        """Times of the first readings after significant pauses between timed bursts."""
        key = key or self.latest_key
        trend = self._trend_blocks.get(key)
        if not trend or not trend.breaks:
            return ()
        left = -math.inf
        if span > 0 and math.isfinite(span):
            left = self._series[key][-1].time_seconds - span
        return tuple(t for i, t in trend.breaks if i > start_index and t >= left)

    def series_edge(self, key: SeriesKey, start: int, left_time: float) -> int:
        """First sample eligible for reduction at a common chart boundary."""
        readings = self._series.get(key)
        if not readings or key in self._unaligned:
            return start
        return bisect_left(readings, left_time, lo=start, key=lambda row: row.time_seconds)

    def series_window(
        self,
        key: SeriesKey | None = None,
        start_index: int = 0,
        span: float = 0,
        *,
        plot_width: int = 0,
    ) -> list[Sample]:
        """Return the eligible time window and one point before its left edge."""
        key = key or self.latest_key
        readings = self._series.get(key)
        start = max(start_index, 0)
        if not readings or start >= len(readings):
            return []
        edge = start
        if span > 0 and math.isfinite(span) and key not in self._unaligned:
            left = readings[-1].time_seconds - span
            edge = self.series_edge(key, start, left)
            start = max(start, edge - 1)
        if plot_width > 0 and key not in self._unaligned:
            samples_per_pixel = (len(readings) - edge) // plot_width
            if samples_per_pixel >= TrendIndex.block_size:
                # The off-screen neighbour provides continuity but must never
                # displace the first visible block's minimum or maximum.
                visible = self._trend_blocks[key].window(readings, edge, samples_per_pixel)
                if start < edge:
                    visible.insert(0, readings[start])
                return visible
        return readings[start:]

    def stats(self, key: SeriesKey | None = None) -> Statistics:
        accumulator = self._statistics.get(key or self.latest_key)
        return accumulator.snapshot() if accumulator else Statistics()

    def window_stats(
        self,
        key: SeriesKey | None = None,
        *,
        span: float = 0.0,
        start_index: int = 0,
        left_time: float | None = None,
        end_time: float | None = None,
    ) -> WindowStatistics:
        """Use raw readings since reset within inclusive sample.time_seconds bounds."""
        key = key or self.latest_key
        if key not in self._series:
            return WindowStatistics()
        return self._window_stats[key].query(
            self._series[key], key not in self._unaligned, span, start_index, left_time, end_time
        )

    def window_points(self, key: SeriesKey, start: int, stop: int) -> Iterator[tuple[float, float]]:
        """Read valid points from the same raw half-open interval as window_stats."""
        return valid_points(self._series[key], start, stop)

    def reset_stats(self, key: SeriesKey | None = None) -> None:
        """Reset the selected statistics and overload latch while keeping raw readings."""
        key = key or self.latest_key
        if key in self._statistics:
            self._statistics[key] = _StatisticsAccumulator()
            self._window_stats[key].start = len(self._series[key])


_CSV_FIELDS = (
    "timestamp",
    "instrument_time_s",
    "elapsed_s",
    "value",
    "model",
    "mode",
    "range",
    "unit",
    "channel",
    "session_id",
    "nplc",
    "autozero",
    "overload",
    "overload_latched",
)


def _format_timestamp(value: datetime | float | None) -> str:
    if value is None:
        return ""
    if not isinstance(value, datetime):
        value = datetime.fromtimestamp(value, tz=UTC)
    if value.tzinfo is None:
        raise ValueError("Measurement timestamps need a timezone.")
    return value.isoformat()


def recording_path(directory: Path, model: str, stamp: datetime, session_id: str) -> Path:
    """Keep CSV, JSON and pre-scan backup unique even when two clocks coincide."""
    return directory / f"{model}_{stamp:%Y%m%d_%H%M%S_%f}_{session_id[-12:]}.csv"


class CsvRecorder:
    """Write all readings to a new CSV and flush each acquisition block."""

    def __init__(self, path: str | Path, *, session_id: str | None = None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.session_id = session_id or uuid4().hex
        self._overloaded: set[SeriesKey] = set()
        self._file = self.path.open("x", encoding="utf-8", newline="")
        self._writer = csv.writer(self._file)
        self._writer.writerow((*_CSV_FIELDS, "scan_epoch_s", "auto_rearm"))
        self._file.flush()

    def append(self, sample: Sample) -> None:
        self.append_many((sample,))

    def append_many(self, samples: Iterable[Sample]) -> None:
        self._writer.writerows(self._row(sample) for sample in samples)
        self._file.flush()

    def _row(self, sample: Sample):
        if not sample.session_id:
            sample = replace(sample, session_id=self.session_id)
        if sample.overload or sample.overload_latched:
            self._overloaded.add(sample.key)
        return (
            _format_timestamp(sample.timestamp),
            sample.instrument_time,
            sample.elapsed_s,
            sample.value,
            sample.model,
            sample.mode,
            sample.range_label,
            sample.unit,
            sample.channel,
            sample.session_id,
            sample.nplc,
            "" if sample.autozero is None else int(sample.autozero),
            int(sample.overload),
            int(sample.key in self._overloaded),
            sample.scan_epoch_s if sample.instrument_time is not None or sample.scan_epoch_s else "",
            "" if sample.auto_rearm is None else int(sample.auto_rearm),
        )

    def reset_overload(self, key: SeriesKey) -> None:
        self._overloaded.discard(key)

    def close(self) -> None:
        self._file.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()


def _optional_float(value) -> float | None:
    return float(value) if value is not None and value != "" else None


def _optional_bool(value) -> bool | None:
    if value is None or value == "":
        return None
    normalized = str(value).strip().lower()
    if normalized in ("1", "true", "on"):
        return True
    if normalized in ("0", "false", "off"):
        return False
    raise ValueError(f"Unknown boolean value {value!r}")


def _iso_timestamp(value: str) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("Measurement timestamps need a timezone.")
    return parsed


def _standard_sample(row: dict) -> Sample:
    return Sample(
        timestamp=_iso_timestamp(row["timestamp"]),
        value=_optional_float(row["value"]),
        model=row["model"],
        mode=row["mode"],
        range_label=row["range"],
        unit=row["unit"],
        channel=row["channel"],
        session_id=row["session_id"],
        overload=bool(_optional_bool(row["overload"])),
        instrument_time=_optional_float(row["instrument_time_s"]),
        elapsed_s=_optional_float(row["elapsed_s"]),
        nplc=_optional_float(row["nplc"]),
        autozero=_optional_bool(row["autozero"]),
        overload_latched=bool(_optional_bool(row["overload_latched"])),
        scan_epoch_s=_optional_float(row.get("scan_epoch_s")) or 0.0,
        auto_rearm=_optional_bool(row.get("auto_rearm")),
    )


def _original_sample(row: dict, session: Session) -> Sample:
    metadata = session.metadata
    if "received_at" in row:
        return Sample(
            _iso_timestamp(row["received_at"]),
            float(row["voltage_V"]),
            metadata.get("model", "34410A"),
            metadata.get("mode", "DCV"),
            metadata.get("range", ""),
            metadata.get("unit", "V"),
            str(metadata.get("channel", "")),
            session.session_id,
            elapsed_s=float(row["elapsed_s"]),
            nplc=_optional_float(metadata.get("nplc")),
            autozero=_optional_bool(metadata.get("autozero")),
        )
    revision = row["revision"]
    config = metadata.get("revisions", {}).get(revision, {})
    return Sample(
        None,
        float(row["voltage_V"]),
        metadata.get("model", "34970A"),
        metadata.get("mode", "DCV"),
        config.get("range", metadata.get("range", "")),
        metadata.get("unit", "V"),
        row["channel"],
        f"{session.session_id}:{row['boot']}:{revision}",
        instrument_time=float(row["time_s"]),
        nplc=float(row["plc"]),
        autozero=_optional_bool(config.get("autozero", metadata.get("autozero"))),
    )


def load_session(path: str | Path, *, cancelled: Event | None = None) -> Session:
    """Read monitor recordings or the original 34410A and 34970A recorder formats."""
    path = Path(path)
    sidecar = path.with_suffix(".json")
    metadata = json.loads(sidecar.read_text(encoding="utf-8")) if sidecar.exists() else {}
    if not isinstance(metadata, dict) or not isinstance(metadata.get("session_id", ""), str):
        raise ValueError(f"{sidecar.name}: invalid recording metadata.")
    if any(not isinstance(metadata.get(field, {}), dict) for field in ("settings", "requested", "revisions")):
        raise ValueError(f"{sidecar.name}: invalid measurement settings.")
    session = Session(metadata.get("session_id", path.stem), metadata=metadata)
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        fields = set(reader.fieldnames or ())
        standardized = set(_CSV_FIELDS).issubset(fields)
        if standardized:
            parse = _standard_sample
        elif {"received_at", "elapsed_s", "voltage_V"}.issubset(fields) or {
            "boot",
            "revision",
            "channel",
            "plc",
            "time_s",
            "voltage_V",
        }.issubset(fields):

            def parse(row):
                return _original_sample(row, session)
        else:
            raise ValueError(f"Unsupported DMM CSV format: {path.name}")
        for row in reader:
            if cancelled is not None and cancelled.is_set():
                raise CancelledError
            try:
                sample = parse(row)
                if standardized and sample.session_id:
                    if metadata.get("session_id") and sample.session_id != session.session_id:
                        raise ValueError(f"Session ID does not match {sidecar.name}.")
                    if not session.samples:
                        # A CSV export can travel without its acquisition sidecar.
                        session.session_id = sample.session_id
                        if sample.session_id.startswith("demo-"):
                            session.metadata["simulated"] = True
                session.append(sample, recorded_latch=standardized)
            except (KeyError, TypeError, ValueError, OverflowError) as error:
                raise ValueError(f"{path.name}, line {reader.line_num}: {error}") from error
    return session

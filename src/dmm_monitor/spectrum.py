"""One-sided Welch amplitude spectral density of a time-stamped DMM series."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from statistics import median

from dmm_monitor.session_data import Sample
from dmm_monitor.timed_acquisition import TimedAcquisition

MIN_SAMPLES = 32
MAX_SAMPLES = 32768
MAX_FFT_WINDOW = 4096


@dataclass(frozen=True, slots=True)
class Spectrum:
    frequencies: tuple[float, ...] = ()
    asd: tuple[float, ...] = ()
    sample_rate: float | None = None
    resolution: float | None = None
    sample_count: int = 0
    segment_count: int = 0
    timing_source: str = "host"
    message: str = ""
    notice: str = ""


def _time_basis(sample: Sample) -> str:
    if sample.instrument_time is not None:
        return "instrument"
    return "elapsed" if sample.elapsed_s is not None else "timestamp"


def _stable_suffix(times: list[float]) -> int:
    """Split at missing cycles or a sustained change in cadence, not USB jitter."""
    last = len(times) - 1
    recent = [times[i + 1] - times[i] for i in range(max(0, last - 63), last)]
    period = median(recent)
    if period <= 0 or not math.isfinite(period):
        return last

    start = 0
    for i in range(last - 1, -1, -1):
        # A delayed USB reply can take two or three ordinary intervals.
        # The nonuniform transform uses these real times without filling in
        # missing samples. A longer interruption starts a separate record.
        if times[i + 1] - times[i] > 3 * period:
            start = i + 1
            break
    for end in range(last, start + 31, -32):
        mean_period = (times[end] - times[end - 32]) / 32
        if abs(mean_period - period) > 0.18 * period:
            return end
    return start


def _window_band(times: list[float], start: int, size: int, period: float) -> float | None:
    """Return Nyquist for uniform timing, a lower limit for jitter, or None."""
    first = times[start]
    local_period = (times[start + size - 1] - first) / (size - 1)
    if abs(local_period - period) > 0.15 * period:
        return None
    max_interval = max_phase = phase_energy = interval_energy = block_energy = 0.0
    for i in range(1, size):
        interval = times[start + i] - times[start + i - 1]
        if interval < 0.25 * local_period:
            return None  # A batch of PC receipt timestamps cannot time the conversions.
        max_interval = max(max_interval, interval)
        squared_jitter = (interval / local_period - 1.0) ** 2
        interval_energy += squared_jitter
        block_energy += squared_jitter
        if i % 32 == 0:
            if block_energy > 32 * 0.44**2:
                return None
            block_energy = 0.0
        phase = (times[start + i] - first) / local_period - i
        max_phase = max(max_phase, abs(phase))
        phase_energy += phase * phase
    variance = interval_energy / (size - 1)
    if variance > 0.30**2:
        return None
    if (
        variance <= 0.035**2
        and max_phase <= 0.25
        and phase_energy <= size * 0.08**2
        and abs(local_period - period) <= 0.015 * period
    ):
        return 0.5 / period
    # Irregular sampling has no single Nyquist limit. Leave a margin below
    # the frequency corresponding to half a cycle across the widest interval.
    return 0.4 / max(period, max_interval)


@lru_cache(maxsize=10)
def _fft_plan(size: int):
    """Precompute radix-2 FFT tables at supported sizes."""
    order = [0]
    while len(order) < size:
        even = [2 * i for i in order]
        order = even + [i + 1 for i in even]
    roots = tuple(complex(math.cos(a), -math.sin(a)) for a in (math.tau * i / size for i in range(size // 2)))
    return order, roots


def _fft_power(values, bins):
    # Pack even and odd real samples into one half-length complex FFT.
    n = len(values)
    size = n // 2
    order, roots = _fft_plan(size)
    data = [complex(values[2 * i], values[2 * i + 1]) for i in order]
    width = 2
    while width <= size:
        half = width // 2
        stride = size // width
        for base in range(0, size, width):
            for j in range(half):
                left = base + j
                right = left + half
                a = data[left]
                b = data[right] * roots[j * stride]
                data[left], data[right] = a + b, a - b
        width *= 2
    _, outer_roots = _fft_plan(n)
    result = []
    for k in range(1, min(size - 1, bins) + 1):
        a = data[k]
        b = data[-k].conjugate()
        z = 0.5 * ((a + b) - 1j * outer_roots[k] * (a - b))
        result.append(z.real * z.real + z.imag * z.imag)
    if bins == size:
        result.append((data[0].real - data[0].imag) ** 2)
    return result


@lru_cache(maxsize=8)
def _hann(size: int) -> tuple[float, ...]:
    return tuple(0.5 - 0.5 * math.cos(math.tau * i / size) for i in range(size))


def _window_power(times, values, start, size, period, irregular, bins):
    # Remove the DC offset first to retain precision for nV fluctuations on 10 V.
    first = values[start]
    centered = [v - first for v in values[start : start + size]]
    average = math.fsum(centered) / size
    if not irregular:
        weights = _hann(size)
        signal = [(v - average) * w for v, w in zip(centered, weights)]
        energy = math.fsum(w * w for w in weights)
        return _fft_power(signal, bins), period / energy

    # Approximate sum(w_i*y_i*exp(-2πif*t_i)) at the actual sample times.
    # Cubic Lagrange weights approximate each complex exponential on a 4x
    # grid; they do not interpolate the measured voltages across missing data.
    # For f <= 0.4 Fs the worst absolute exponential error is below 0.004.
    first_time = times[start]
    local_period = (times[start + size - 1] - first_time) / (size - 1)
    grid = [0.0] * (4 * size)
    mask = len(grid) - 1
    energy = 0.0
    for i, value in enumerate(centered):
        elapsed = times[start + i] - first_time
        w = 0.5 - 0.5 * math.cos(math.tau * elapsed / (size * local_period))
        energy += w * w
        position = elapsed * 4 / period
        j = int(position)
        x = position - j
        y = (value - average) * w
        grid[(j - 1) & mask] -= y * x * (x - 1) * (x - 2) / 6
        grid[j & mask] += y * (x + 1) * (x - 1) * (x - 2) / 2
        grid[(j + 1) & mask] -= y * (x + 1) * x * (x - 2) / 2
        grid[(j + 2) & mask] += y * (x + 1) * x * (x - 1) / 6
    return _fft_power(grid, bins), local_period / energy


def _is_timer_rearm(rows, older):
    """Recognize adjacent acquisitions whose periodograms can share a mean."""
    last, first = rows[older], rows[older + 1]
    if first.auto_rearm is False or first.instrument_time != 0 or older == 0:
        return False
    before = rows[older - 1]
    if before.scan_epoch_s != last.scan_epoch_s or before.instrument_time is None:
        return False
    period = last.instrument_time - before.instrument_time
    if not math.isfinite(period) or period <= 0:
        return False
    if first.auto_rearm is None:
        # Older CSVs have no explicit rearm marker. Require the exact final
        # conversion of a full 34410A hardware burst before accepting them.
        index = last.instrument_time / period
        if not math.isclose(index, TimedAcquisition.capacity - 1, abs_tol=1e-4):
            return False
    gap = first.time_seconds - last.time_seconds
    if not 0 < gap <= max(0.25, 4 * period):
        return False
    if older + 2 < len(rows):
        second = rows[older + 2]
        if second.scan_epoch_s == first.scan_epoch_s:
            return second.instrument_time is not None and math.isclose(
                second.instrument_time, period, rel_tol=1e-6
            )
    return True


def _window_starts(times, size, period, timer):
    count = len(times)
    if count < size:
        return range(0)
    hop = size // 2
    if timer:
        # The input may start in the middle of an old burst when MAX_SAMPLES
        # slides forward. Lock the lattice to conversion 0 of each INIT.
        start = -round(times[0] / period) % hop
        return range(start, count - size + 1, hop)
    return range((count - size) % hop, count - size + 1, hop)


def estimate_spectrum(samples: Sequence[Sample], *, max_samples: int = MAX_SAMPLES) -> Spectrum:
    """Estimate ASD (reading units/√Hz) from recent complete Welch windows.

    A gap, a change of time base, an invalid measurement or a clock reset
    starts a new stretch. Across known timer rearms, independent windows on
    either side contribute to the power average. Never fill gaps or assign
    a sample rate from NPLC.
    Only instrument timestamps describe instrument timing; host timing gives
    an estimate from receipt times, even when those times appear regular.
    """
    if max_samples < 1:
        raise ValueError("max_samples must be positive")
    if not samples:
        return Spectrum(message=f"Collecting samples · 0 of {MIN_SAMPLES} samples")
    newest = samples[-1]
    basis = _time_basis(newest)
    source = "instrument" if basis == "instrument" else "host"
    key = newest.key
    timer = newest.model == "34410A" and basis == "instrument"
    rows = samples[-max_samples:]
    epoch = newest.scan_epoch_s
    runs = []
    times, values = [], []
    boundary = ""
    for i in range(len(rows) - 1, -1, -1):
        sample = rows[i]
        if sample.key != key or _time_basis(sample) != basis:
            boundary = "New series"
            break
        if sample.scan_epoch_s != epoch:
            if not timer or not _is_timer_rearm(rows, i):
                boundary = "After pause"
                break
            runs.append((times, values))
            times, values = [], []
            epoch = sample.scan_epoch_s
        stamp = sample.instrument_time if timer else sample.time_seconds
        value = sample.value
        if (
            sample.overload
            or value is None
            or not math.isfinite(value)
            or stamp is None
            or not math.isfinite(stamp)
        ):
            boundary = "After missing data"
            break
        if times and stamp >= times[-1]:
            boundary = "After a timestamp error"
            break
        times.append(stamp)
        values.append(value)
    if times:
        runs.append((times, values))
    stretches = []
    for times, values in runs:  # newest burst first
        times.reverse()
        values.reverse()
        start = _stable_suffix(times) if len(times) >= MIN_SAMPLES else 0
        if start:
            times = times[start:]
            if timer:
                # An unexpected discontinuity inside one INIT starts a new lattice.
                origin = times[0]
                times = [stamp - origin for stamp in times]
            stretches.append((times, values[start:]))
            boundary = "After a gap or sample rate change"
            break
        stretches.append((times, values))
    stretches.reverse()
    count = sum(len(times) for times, _ in stretches)
    if count < MIN_SAMPLES:
        message = f"{boundary or 'Collecting samples'} · {count} of {MIN_SAMPLES} samples"
        return Spectrum(sample_count=count, timing_source=source, message=message)

    # Exclude all rearm gaps from the estimate of the conversion period.
    intervals = count - len(stretches)
    if not intervals or max(len(t) for t, _ in stretches) < MIN_SAMPLES:
        return Spectrum(sample_count=count, timing_source=source, message="Collecting a full FFT window")
    period = math.fsum(t[-1] - t[0] for t, _ in stretches) / intervals
    if not math.isfinite(period) or period <= 0:
        return Spectrum(sample_count=count, timing_source=source, message="Invalid timestamps")
    rate = 1.0 / period
    latest = stretches[-1][0]
    last_start = len(latest) - MIN_SAMPLES
    if (
        last_start >= MIN_SAMPLES // 2
        and _window_band(latest, last_start, MIN_SAMPLES, period) is None
        and _window_band(latest, last_start - MIN_SAMPLES // 2, MIN_SAMPLES, period) is None
    ):
        return Spectrum(
            sample_count=count, timing_source=source, message="Irregular sampling · spectrum unavailable"
        )
    target = min(MAX_FFT_WINDOW, max(MIN_SAMPLES, count // 2))
    size = 1 << (target.bit_length() - 1)
    while size >= MIN_SAMPLES:
        hop = size // 2
        accepted = []
        candidates = 0
        last_candidate = None
        for run, (times, _) in enumerate(stretches):
            starts = _window_starts(times, size, period, timer)
            if not starts and size == MIN_SAMPLES and len(times) >= size:
                # The shortest user-selected interval may contain exactly one
                # FFT but start off the instrument lattice.
                starts = (len(times) - size,)
            candidates += len(starts)
            for offset in starts:
                last_candidate = run, offset
                band = _window_band(times, offset, size, period)
                if band is not None:
                    accepted.append((run, offset, band))
        # A long run of unsupported timing cannot masquerade as a live curve.
        if accepted and accepted[-1][0] == last_candidate[0] and accepted[-1][1] >= last_candidate[1] - hop:
            break
        size //= 2
    else:
        return Spectrum(
            sample_count=count, timing_source=source, message="Irregular sampling · spectrum unavailable"
        )

    step = rate / size
    nyquist = rate / 2
    bands = [band for _, _, band in accepted]
    irregular = min(bands) < nyquist * (1 - 1e-12)
    bins = max(1, min(size // 2, int(min(bands) / step + 1e-12)))
    power = [0.0] * bins
    used = 0
    previous_run, previous_end = None, 0
    for run, offset, band in accepted:
        times, values = stretches[run]
        partial, scale = _window_power(
            times, values, offset, size, period, band < nyquist * (1 - 1e-12), bins
        )
        for k, p in enumerate(partial):
            power[k] += p * scale
        if run != previous_run:
            previous_end = 0
        used += offset + size - max(offset, previous_end)
        previous_run = run
        previous_end = offset + size
    if bins == size // 2:
        power[-1] *= 0.5  # Nyquist lacks a distinct negative-frequency partner.
    notices = []
    if irregular:
        notices.append("Timing jitter · limited bandwidth")
    if len(accepted) < candidates:
        notices.append(f"{len(accepted)} of {candidates} windows used")
    if accepted[-1][0] < len(stretches) - 1:
        notices.append("Collecting the next block's first FFT window")
    return Spectrum(
        frequencies=tuple(k * step for k in range(1, bins + 1)),
        asd=tuple(math.sqrt(value * 2 / len(accepted)) for value in power),
        sample_rate=rate,
        resolution=step,
        sample_count=used,
        segment_count=len(accepted),
        timing_source=source,
        notice=" · ".join(notices),
    )

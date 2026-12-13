"""Streaming DC voltage noise estimator from the HP34970XE panel firmware."""

import math
from dataclasses import dataclass

_SQRT_TWO = math.sqrt(2.0)


@dataclass
class _ButterworthSection:
    highpass: bool
    position: float = 0.0
    velocity: float = 0.0
    previous_input: float = 0.0
    k: float = 0.0
    norm: float = 1.0

    def configure(self, cutoff_hz: float, dt: float) -> None:
        self.k = math.tan(math.pi * cutoff_hz * dt)
        self.norm = 1.0 / (1.0 + _SQRT_TWO * self.k + self.k * self.k)

    def step(self, value: float) -> float:
        # Trapezoidal integration keeps physical filter states across changes in dt.
        k = self.k
        first = self.position + k * self.velocity
        second = -k * self.position + (1.0 - _SQRT_TWO * k) * self.velocity
        second += k * (self.previous_input + value)
        self.position = ((1.0 + _SQRT_TWO * k) * first + k * second) * self.norm
        self.velocity = (-k * first + second) * self.norm
        self.previous_input = value
        if self.highpass:
            return value - self.position - _SQRT_TWO * self.velocity
        return self.position


class BandNoise:
    """Estimate the RMS of voltage readings within the selected frequency band.

    Use monotonically increasing timestamps in seconds. Pass settings from the
    current DC voltage measurement, and reset or replace the estimator when
    they change. Missing NPLC metadata lets observed timing determine the band.
    """

    def __init__(
        self,
        nplc: float | None = None,
        autozero: bool | None = None,
        line_hz: float = 50,
    ) -> None:
        if not math.isfinite(line_hz) or line_hz <= 0:
            raise ValueError("Line frequency must be positive and finite.")
        if nplc is not None and (not math.isfinite(nplc) or nplc <= 0):
            raise ValueError("NPLC must be positive and finite, or None.")
        self._nominal_period = (nplc or 0.0) / line_hz * (2 if autozero else 1)
        self.reset()

    def reset(self) -> None:
        """Discard the current result while retaining the measurement settings."""
        self._cadence = self._nominal_period
        self._gap_period = 0.0
        self._begin(0.0, None, self._select_high(self._cadence))

    @staticmethod
    def _select_high(sample_period: float) -> float:
        if sample_period <= 0.25:
            return 1.0
        maximum = 0.25 / sample_period
        decade = 1.0
        while maximum < 0.2 * decade:
            decade *= 0.1
        for factor in (1.0, 0.5, 0.25, 0.2):
            if factor * decade <= maximum * (1.0 + 1e-9):
                return factor * decade
        return 0.1 * decade

    def _begin(self, value: float, time_seconds: float | None, upper_hz: float) -> None:
        self._baseline = value
        self._last_time = self._start_time = time_seconds
        self._high_hz, self._low_hz = upper_hz, upper_hz * 0.1
        self._highpass = _ButterworthSection(highpass=True)
        self._lowpass = _ButterworthSection(highpass=False)
        self._period = self._last_output = self._energy = self._seconds = 0.0
        self._cadence_sum = 0.0
        self._cadence_count = 0

    @property
    def low_hz(self) -> float:
        return self._low_hz

    @property
    def high_hz(self) -> float:
        return self._high_hz

    @property
    def band_label(self) -> str:
        return f"{self.low_hz:g}–{self.high_hz:g} Hz"

    @property
    def ready(self) -> bool:
        return self._seconds >= 2.0 / self.low_hz

    @property
    def remaining(self) -> float:
        """Seconds of valid acquisition still required by the current band."""
        age = 0.0 if self._last_time is None else self._last_time - self._start_time
        settle = max(0.0, 1.0 / self.low_hz - age)
        integrate = max(0.0, 2.0 / self.low_hz - self._seconds)
        return settle + integrate

    @property
    def value(self) -> float | None:
        """RMS in volts, or None while the filter settles and accumulates data."""
        return math.sqrt(max(0.0, self._energy / self._seconds)) if self.ready else None

    def add(self, value: float, time_seconds: float) -> None:
        if not math.isfinite(value) or not math.isfinite(time_seconds):
            return
        if self._last_time is None:
            self._begin(value, time_seconds, self.high_hz)
            return
        dt = time_seconds - self._last_time
        if dt <= 0:
            return
        if self._cadence <= 0:
            self._cadence = dt

        # A gap resets the filter. Two comparable gaps confirm a slower cadence.
        if dt > max(0.25, 4.0 * self._cadence):
            upper_hz = self.high_hz
            if self._gap_period and abs(dt - self._gap_period) <= self._gap_period * 0.25:
                self._cadence = max(self._nominal_period, dt)
                self._gap_period = 0.0
                upper_hz = min(upper_hz, self._select_high(self._cadence))
            else:
                self._gap_period = dt
            self._begin(value, time_seconds, upper_hz)
            return

        self._gap_period = 0.0
        self._cadence_sum += dt
        self._cadence_count += 1
        if self._cadence_count >= 8:
            self._cadence = self._cadence_sum / self._cadence_count
            self._cadence_sum = 0.0
            self._cadence_count = 0

        upper_hz = self._select_high(max(self._nominal_period, self._cadence, dt))
        if upper_hz < self.high_hz * (1.0 - 1e-9):
            self._begin(value, time_seconds, upper_hz)
            return

        if self._period <= 0 or abs(dt - self._period) > self._period * 0.002:
            self._period = dt
            self._highpass.configure(self.low_hz, dt)
            self._lowpass.configure(self.high_hz, dt)

        output = self._lowpass.step(self._highpass.step(value - self._baseline))
        if self._last_time - self._start_time >= 1.0 / self.low_hz:
            self._energy += (self._last_output**2 + output**2) * 0.5 * dt
            self._seconds += dt
        self._last_output = output
        self._last_time = time_seconds

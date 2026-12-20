"""Shared readout formatting, trend data and spectrum calculation for one instrument."""

import math
from dataclasses import replace
from time import monotonic

from dmm_monitor.instruments import MODELS
from dmm_monitor.noise_band import BandNoise
from dmm_monitor.readout import (
    engineering,
    format_display_number,
    measurement_readout,
    parse_range_limit,
)
from dmm_monitor.spectrum import (
    MAX_FFT_WINDOW,
    MAX_SAMPLES,
    MIN_SAMPLES,
    Spectrum,
    estimate_spectrum,
)


class SeriesPresentation:
    def feed_noise(self, sample):
        if (
            sample.mode in ("DCV", "VOLT:DC")
            and sample.time_seconds is not None
            and not sample.overload
            and sample.value is not None
        ):
            key = sample.key
            if key not in self.band_noise:
                self.band_noise[key] = BandNoise(sample.nplc, sample.autozero)
            self.band_noise[key].add(sample.value, sample.time_seconds)

    def reset_spectrum(self):
        """Start a new FFT interval without trimming readings or the time plot."""
        key = self.visible_series
        if key is not None:
            self.spectrum_starts[key] = self.session.series_len(key)
        if self.spectrum_pending is not None:
            self.spectrum_pending[-1].cancel()
            self.spectrum_pending = None
        self.spectrum_view = self.spectrum_result = None
        self.spectrum_count = -1
        self.spectrum_next_update = 0.0

    def spectrum_start(self, key):
        return max(self.resets.get(key, 0), self.spectrum_starts.get(key, 0))

    def _spectrum_context(self, key, span):
        return self.session, key, self.spectrum_start(key), span

    def calculate_spectrum(self, span, pool, show_error):
        changed = False
        key = self.series
        view = self._spectrum_context(key, span)
        start = view[2]
        if self.spectrum_view != view:
            self.spectrum_view = view
            self.spectrum_result = None
            self.spectrum_count = -1
            self.spectrum_next_update = 0.0
            changed = True

        if self.spectrum_pending is not None:
            previous_view, count, input_count, future = self.spectrum_pending
            if not future.done():
                return changed
            self.spectrum_pending = None
            if previous_view == view:
                self.spectrum_count = count
                try:
                    result = future.result()
                except (ArithmeticError, ValueError) as error:
                    result = Spectrum(message="Spectrum calculation failed for this data.")
                    show_error(str(error))
                if not result.frequencies:
                    reason = result.message
                    if span and input_count < MIN_SAMPLES <= count - start:
                        reason = f"The selected window contains {input_count} of the {MIN_SAMPLES} samples required. Select a longer time window."
                    previous = self.spectrum_result
                    if previous is not None and previous.frequencies:
                        result = replace(previous, message=f"Previous spectrum · {reason}")
                    else:
                        result = replace(result, message=reason)
                self.spectrum_result = result
                changed = True

        count = self.session.series_len(key)
        if count == self.spectrum_count or monotonic() < self.spectrum_next_update:
            return changed
        samples = self.session.series(key, limit=min(MAX_SAMPLES, count - start))
        if samples and span and samples[-1].time_seconds is not None:
            cutoff = samples[-1].time_seconds - span
            for index in range(len(samples) - 2, -1, -1):
                timestamp = samples[index].time_seconds
                if timestamp is None or timestamp < cutoff:
                    samples = samples[index + 1 :]
                    break
        future = pool.submit(estimate_spectrum, samples)
        self.spectrum_pending = view, count, len(samples), future
        self.spectrum_next_update = monotonic() + 1.0
        return changed

    def spectrum_frequency_limits(self, key, last, result):
        source = "instrument" if last.instrument_time is not None else "host"
        timer = key.model == "34410A" and source == "instrument"
        mode = (
            key.model,
            key.mode,
            key.range_label,
            key.channel,
            key.nplc,
            key.autozero,
            self.config.get("pause") or 0,
            source,
        )
        reference = self.spectrum_reference_rates.get(mode)
        rate = result.sample_rate if result and result.timing_source == source else None
        if not timer and not (result and result.frequencies):
            # A saved PC timing reference alone says nothing about the next
            # usable frequency band. Wait for data after a reset.
            return None
        if rate is None and timer:
            # Adjacent instrument timestamps are multiples of the confirmed SAMP:TIM.
            pair = self.session.series(key, limit=2)
            if (
                len(pair) == 2
                and pair[0].instrument_time is not None
                and pair[0].scan_epoch_s == last.scan_epoch_s
                and last.instrument_time > pair[0].instrument_time
            ):
                rate = 1 / (last.instrument_time - pair[0].instrument_time)
        # Host timing and channel scan timing may vary within a mode. Reserve their
        # normal variation at both ends so the displayed bins never move the grid.
        margin = 0 if timer else 0.25
        if rate and math.isfinite(rate) and rate > 0:
            if reference is None or abs(rate - reference) > max(1e-6, margin) * reference:
                self.spectrum_reference_rates[mode] = reference = rate
        if reference is None:
            return None
        return reference * (1 - margin) / MAX_FFT_WINDOW, reference * (1 + margin) / 2

    def range_limit(self):
        key = self.series
        if not key or key.mode in ("FREQ", "PER", "TEMP"):
            return None
        label = key.range_label
        if label is None or label == "":
            actual = self.actual.get(key.channel, {})
            label = actual.get("range_value", self.config.get("range_value"))
        return parse_range_limit(label, key.unit)

    @staticmethod
    def readout_range(sample, fixed):
        if fixed is not None or sample.mode in ("FREQ", "PER", "TEMP"):
            return fixed
        if sample.mode == "DIOD":
            return 1.0
        profile = MODELS.get(sample.model)
        function = "VOLT:DC" if sample.mode == "DCV" else sample.mode
        ranges = profile.ranges.get(function, ()) if profile else ()
        if not ranges or sample.value is None or sample.overload:
            return None
        # AUTO archives carry the measured value, not the instrument's active range.
        # Use the narrowest supported range containing the unmodified reading, even in REL.
        return next((bound for bound in ranges if abs(sample.value) <= bound), ranges[-1])

    def measurement_frame(
        self, chart, span, width, base_units, stat_digits, statistic_name, *, include_points=True
    ):
        key = self.visible_series
        if key is None:
            return None
        stats = self.session.stats(key)
        recent = self.session.series(key, limit=1)
        if not recent:
            return
        last = recent[0]
        reference = self.rel or 0
        magnitude = max(abs((v or 0) - reference) for v in (stats.minimum, stats.maximum))
        self.divisor, unit = (1, key.unit) if base_units else engineering(magnitude, key.unit)

        def display(v):
            return None if v is None else (v - reference) / self.divisor

        def number(v, *, positive_limit=False):
            precision_reference = v if positive_limit else magnitude / self.divisor
            return format_display_number(
                v,
                unit,
                stat_digits,
                positive_limit=positive_limit,
                precision_reference=precision_reference,
                model=key.model,
            )

        points = []
        breaks = ()
        # A meter with incompatible units still updates its card and statistics.
        if include_points and chart not in ("spectrum", "xy"):
            start_index = self.resets.get(key, 0)
            first = self.session.series_first(key, start_index)
            origin = first.time_seconds if first else None
            samples = self.session.series_window(
                key, start_index, span, plot_width=width if chart == "chart" else 0
            )
            if chart == "chart" and origin is not None:
                breaks = tuple(t - origin for t in self.session.series_breaks(key, start_index, span))
            points = [
                ((s.time_seconds - origin), display(s.value))
                for s in samples
                if s.time_seconds is not None
                and origin is not None
                and s.value is not None
                and not s.overload
            ]
        ns = self.band_noise.get(key)
        extra = {
            "NS": ns.value if ns else None,
            "RMS": stats.rms,
            "DEV": stats.sample_deviation,
            "PP": stats.peak_to_peak,
        }[statistic_name]
        extra_name = statistic_name
        extra_unit = unit
        if extra_name == "NS" and ns:
            extra_name += " " + ns.band_label
            if not ns.ready:
                extra_name += f"  {int(ns.remaining)} s"
        if statistic_name == "NS" and extra is not None:
            # The DC level and its noise can be many orders of magnitude apart.
            # Only scale the displayed noise. The estimator and band stay in volts.
            divisor, extra_unit = engineering(abs(extra), key.unit)
            extra_text = format_display_number(
                extra / divisor, extra_unit, stat_digits, positive_limit=True, model=key.model
            )
        else:
            extra_text = number(None if extra is None else extra / self.divisor, positive_limit=True)
        threshold = (self.config.get("threshold") or 10) if key.mode == "CONT" else None
        limit = self.range_limit()
        current_value = None if last.overload or last.value is None else last.value - reference
        display_range = self.readout_range(last, limit)
        last_text, reading_unit = measurement_readout(current_value, key.unit, display_range, model=key.model)
        if threshold is not None and not last.overload and last.value is not None:
            last_text = ("CLOSED " if last.value < threshold else "OPEN ") + last_text
        # A card or time selector can repaint before the next worker poll.
        spectrum_view = self._spectrum_context(key, span) if chart == "spectrum" else None
        spectrum = self.spectrum_result if spectrum_view and spectrum_view == self.spectrum_view else None
        series_rate = None
        if chart == "spectrum" and key.model == "34410A" and last.instrument_time is not None:
            first = self.session.series_first(key)
            if first and first.instrument_time is not None and last.time_seconds > first.time_seconds:
                series_rate = (self.session.series_len(key) - 1) / (last.time_seconds - first.time_seconds)
        return dict(
            points=points,
            breaks=breaks,
            plot_model=key.model,
            reading=last_text,
            unit=unit,
            reading_unit=reading_unit,
            minimum=number(display(stats.minimum)),
            average=number(display(stats.average)),
            maximum=number(display(stats.maximum)),
            extra=extra_text,
            extra_unit=extra_unit,
            extra_label=extra_name,
            spectrum=spectrum,
            spectrum_unit=key.unit,
            spectrum_base_units=base_units,
            spectrum_live_view=spectrum_view if self.is_live_series else None,
            spectrum_series_rate=series_rate,
            spectrum_limits=self.spectrum_frequency_limits(key, last, spectrum)
            if chart == "spectrum"
            else None,
        )

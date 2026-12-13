import cmath
import math
import random
import unittest
from dataclasses import replace

from dmm_monitor.session_data import Sample
from dmm_monitor.spectrum import MIN_SAMPLES, estimate_spectrum


def readings(times, signal):
    return [Sample(None, signal(t), "34410A", "VOLT:DC", "10 V", "V", elapsed_s=t) for t in times]


def cumulative(intervals):
    times = [0.0]
    for interval in intervals:
        times.append(times[-1] + interval)
    return times


class SpectrumTests(unittest.TestCase):
    def test_uniform_sine_and_nyquist_normalization(self):
        times = [i / 64 for i in range(1024)]
        for frequency, rms in [(5, 1 / math.sqrt(2)), (32, 1.0)]:
            with self.subTest(frequency=frequency):
                samples = readings(times, lambda t: 10 + 1e-6 * math.cos(math.tau * frequency * t))
                result = estimate_spectrum(samples)
                self.assertEqual(result.notice, "")
                self.assertEqual(result.frequencies[-1], 32)
                self.assertEqual(result.frequencies[result.asd.index(max(result.asd))], frequency)
                measured = math.sqrt(sum(v * v for v in result.asd) * result.resolution)
                self.assertAlmostEqual(measured / 1e-6, rms, places=7)

    def test_moderate_usb_jitter_and_periodic_delays(self):
        rng = random.Random(42)
        fs = 40
        times = cumulative((rng.uniform(0.85, 1.15) + (0.30 if i % 10 == 0 else 0)) / fs for i in range(4095))
        samples = readings(times, lambda t: 10 + 2e-6 * math.sin(math.tau * 5 * t))
        result = estimate_spectrum(samples)
        self.assertIn("Timing jitter", result.notice)
        self.assertLess(result.frequencies[-1], result.sample_rate / 2)
        self.assertGreater(result.frequencies[-1], 10)
        self.assertAlmostEqual(result.sample_rate, (len(times) - 1) / times[-1], places=7)
        peak = result.frequencies[result.asd.index(max(result.asd))]
        self.assertLess(abs(peak - 5), result.resolution)
        rms = math.sqrt(sum(v * v for v in result.asd) * result.resolution)
        self.assertAlmostEqual(rms / 2e-6, 1 / math.sqrt(2), delta=0.02)

    def test_irregular_density_agrees_with_direct_fourier_sum(self):
        steps = (0.80, 1.13, 0.96, 1.25, 0.88)
        times = cumulative(steps[i % len(steps)] / 40 for i in range(MIN_SAMPLES - 1))
        samples = readings(times, lambda t: math.sin(math.tau * 4 * t) + math.cos(math.tau * 10 * t))
        result = estimate_spectrum(samples)
        self.assertEqual(result.segment_count, 1)
        self.assertTrue(result.notice)
        window = [0.5 - 0.5 * math.cos(math.tau * t * result.sample_rate / len(times)) for t in times]
        mean = sum(s.value for s in samples) / len(samples)
        norm = math.sqrt(2 / (result.sample_rate * sum(w * w for w in window)))
        direct = [
            norm
            * abs(
                sum(
                    (s.value - mean) * w * cmath.exp(-1j * math.tau * f * t)
                    for s, w, t in zip(samples, window, times)
                )
            )
            for f in result.frequencies
        ]
        self.assertLess(max(abs(a - b) for a, b in zip(result.asd, direct)), max(direct) * 0.004)

    def test_skips_bad_windows_but_requires_recent_usable_timing(self):
        intervals = [0.02] * 2047
        intervals[800:920] = [0.009, 0.031] * 60
        samples = readings(cumulative(intervals), lambda t: math.sin(t))
        result = estimate_spectrum(samples)
        self.assertTrue(result.asd)
        self.assertIn("windows used", result.notice)
        self.assertLess(result.sample_count, len(samples))
        intervals[-128:] = [0.009, 0.031] * 64
        bad_tail = estimate_spectrum(readings(cumulative(intervals), lambda t: t))
        self.assertFalse(bad_tail.asd)
        self.assertTrue(bad_tail.message)

    def test_gap_overload_and_pause_reset_for_both_clocks(self):
        times = [i / 50 for i in range(128)]
        samples = readings(times, lambda t: t)
        for clock in ("host", "instrument"):
            initial = (
                samples if clock == "host" else [replace(s, instrument_time=s.elapsed_s) for s in samples]
            )
            for boundary in ("gap", "overload", "pause", "reset"):
                with self.subTest(clock=clock, boundary=boundary):
                    tail = readings([2.56 + i / 50 for i in range(64)], lambda t: t)
                    if boundary == "gap":
                        tail = [replace(s, elapsed_s=s.elapsed_s + 2) for s in tail]
                    if boundary == "reset":
                        tail = [replace(s, elapsed_s=s.elapsed_s - 2.56) for s in tail]
                    if clock == "instrument":
                        tail = [replace(s, instrument_time=s.elapsed_s) for s in tail]
                    if boundary == "pause":
                        tail = [replace(s, scan_epoch_s=0.01) for s in tail]
                    head = initial if boundary != "overload" else [*initial, replace(initial[-1], value=None)]
                    self.assertFalse(estimate_spectrum(head + tail[:16]).asd)
                    after = estimate_spectrum(head + tail)
                    self.assertTrue(after.asd)
                    self.assertEqual(after.sample_count, 64)


if __name__ == "__main__":
    unittest.main()

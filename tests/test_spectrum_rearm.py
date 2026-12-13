"""Welch regression tests for the hardware timer's 50,000-conversion rearm."""

import math
import unittest
from dataclasses import replace

from dmm_monitor.session_data import Sample
from dmm_monitor.spectrum import MAX_FFT_WINDOW, MAX_SAMPLES, estimate_spectrum
from dmm_monitor.timed_acquisition import TimedAcquisition

RATE = 4096
BURST = TimedAcquisition.capacity
NEXT = BURST / RATE + 0.02


def timer_rows(start, stop, epoch, signal, *, marker=None, rate=RATE):
    return [
        Sample(
            None,
            signal(i),
            "34410A",
            "VOLT:DC",
            "0.1 V",
            "V",
            nplc=0.02,
            autozero=False,
            instrument_time=i / rate,
            scan_epoch_s=epoch,
            auto_rearm=marker if i == 0 else None,
        )
        for i in range(start, stop)
    ]


class RearmSpectrumTests(unittest.TestCase):
    def test_spectrum_survives_first_samples_and_keeps_same_fft_windows(self):
        def noisy_tone(i):
            return (1 + (i % 7919) / 7919) * math.cos(math.tau * 150 * i / RATE)

        old = timer_rows(BURST - MAX_SAMPLES, BURST, 0, noisy_tone)
        new = timer_rows(0, 512, NEXT, noisy_tone, marker=True)
        ref = estimate_spectrum(old)
        self.assertEqual(ref.resolution, 1)
        self.assertEqual(ref.frequencies[ref.asd.index(max(ref.asd))], 150)
        for count in (1, 128, 512):
            actual = estimate_spectrum(old + new[:count])
            self.assertEqual(actual.frequencies, ref.frequencies)
            self.assertEqual(actual.asd, ref.asd)
            self.assertEqual(actual.segment_count, ref.segment_count)
            self.assertIn("FFT window", actual.notice)

    def test_separate_windows_and_weighted_average_in_power(self):
        # A step at rearm and a new starting phase must produce no spectral leakage
        # from a fabricated time-domain connection between bursts.
        n_old, n_new = 16000, 7000
        old = timer_rows(BURST - n_old, BURST, 0, lambda i: 10 + math.cos(math.tau * 150 * i / RATE))
        new = timer_rows(
            0, n_new, NEXT, lambda i: -5 + 2 * math.cos(0.7 + math.tau * 150 * i / RATE), marker=True
        )
        ref = estimate_spectrum(old + new)
        size = MAX_FFT_WINDOW
        hop = size // 2
        old_starts = range(math.ceil((BURST - n_old) / hop) * hop, BURST - size + 1, hop)
        new_starts = range(0, n_new - size + 1, hop)
        expected_windows = len(old_starts) + len(new_starts)
        expected_power = (len(old_starts) + 4 * len(new_starts)) / (2 * expected_windows)
        self.assertEqual(ref.resolution, 1)
        self.assertEqual(ref.segment_count, expected_windows)
        self.assertEqual(ref.sample_count, (expected_windows + 2) * hop)
        self.assertAlmostEqual(sum(x * x for x in ref.asd) * ref.resolution, expected_power, places=10)
        self.assertLess(max(v for f, v in zip(ref.frequencies, ref.asd) if abs(f - 150) > 1), 1e-10)

    def test_manual_pause_overload_rate_change_and_old_files(self):
        old = timer_rows(BURST - 256, BURST, 0, lambda i: 1.0)
        legacy = timer_rows(0, 16, NEXT, lambda i: 2.0)
        self.assertTrue(estimate_spectrum(old + legacy).frequencies)
        for first in (replace(legacy[0], auto_rearm=False), replace(legacy[0], overload=True)):
            self.assertFalse(estimate_spectrum(old + [first] + legacy[1:]).frequencies)
        self.assertFalse(estimate_spectrum(old[:-1] + legacy).frequencies)
        long_pause = timer_rows(0, 16, NEXT + 5, lambda i: 2.0, marker=True)
        self.assertFalse(estimate_spectrum(old + long_pause).frequencies)
        faster = timer_rows(0, 128, NEXT, lambda i: 2.0, marker=True, rate=2 * RATE)
        self.assertFalse(estimate_spectrum(old + faster[:16]).frequencies)
        recovered = estimate_spectrum(old + faster)
        self.assertEqual(recovered.sample_rate, 2 * RATE)
        self.assertEqual(recovered.sample_count, len(faster))

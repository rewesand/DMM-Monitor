import math
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from dmm_monitor.session_data import CsvRecorder, Sample, Session, load_session


class CompactHistoryTests(unittest.TestCase):
    def test_archive_preserves_binary64_fields_packet_clocks_and_export(self):
        zone = timezone(timedelta(hours=1), "Meter time")
        base = datetime(2026, 12, 6, 12, 28, 32, 456123, tzinfo=zone)
        history = Session("run")
        original = []
        with patch("dmm_monitor.sample_store._RECENT_BLOCKS", 1):
            for i in range(3100):
                packet = i // 73
                stamp = base + timedelta(milliseconds=9 * packet)
                if packet == 1:
                    stamp = base.astimezone(timezone.utc)
                if packet == 2:
                    stamp = base.replace(fold=1)
                row = Sample(
                    stamp,
                    None if i == 150 else math.sin(i / 100) * 1.01e-9,
                    "34410A",
                    "VOLT:DC",
                    "10 V",
                    "V",
                    instrument_time=(i % 2048) * 0.0001,
                    elapsed_s=packet * 0.009,
                    scan_epoch_s=0.3 if i >= 2048 else 0,
                    nplc=1.0,
                    autozero=False,
                    overload=i == 150,
                    auto_rearm=bool(i) if i % 2048 == 0 else None,
                )
                if i == 151:
                    row = replace(row, value=-0.0, elapsed_s=None)
                if i == 152:
                    row = replace(row, value=1, nplc=1)
                if i == 153:
                    row = replace(row, nplc=1)
                if i == 0:
                    row = replace(row, instrument_time=0)
                original.append(history.append(row))
        recovered = list(history.samples)
        self.assertEqual(original, recovered)
        self.assertEqual(recovered[146].timestamp.fold, 1)
        self.assertEqual(recovered[73].timestamp.isoformat(), original[73].timestamp.isoformat())
        self.assertEqual(recovered[0].timestamp.tzname(), "Meter time")
        self.assertEqual(recovered[151].value.hex(), (-0.0).hex())
        self.assertEqual(history.series(limit=67), original[-67:])
        self.assertIs(history.samples[-1], original[-1])
        self.assertEqual(history.series_window(start_index=19, span=0.003), original[-32:])
        with tempfile.TemporaryDirectory() as tmp:
            reference = Path(tmp, "reference.csv")
            packed = Path(tmp, "packed.csv")
            with CsvRecorder(reference) as output:
                output.append_many(original)
            with CsvRecorder(packed) as output:
                output.append_many(history.samples)
            self.assertEqual(reference.read_bytes(), packed.read_bytes())
            restored = load_session(packed).samples
            self.assertEqual(restored[150].overload, True)
            self.assertIs(restored[0].auto_rearm, False)
            self.assertIsNone(restored[1].auto_rearm)
            self.assertIs(restored[2048].auto_rearm, True)

    def test_mixed_series_and_legacy_prefix_keep_the_acquisition_order(self):
        session = Session("mixed")
        host = Sample(0.0, 3.0, "34410A", "VOLT:DC", "10 V", "V")
        scan = Sample(None, 4.0, "34970A", "RES", "100 Ω", "Ω", channel="101")
        timed = replace(host, instrument_time=0.0, elapsed_s=1.0)
        original = []
        with patch("dmm_monitor.sample_store._RECENT_BLOCKS", 1):
            for row in (host, scan, timed, scan, host, *([timed] * 2200), scan, timed):
                original.append(session.append(row))
        self.assertEqual(list(session.samples), original)
        self.assertEqual(session.samples[::-37], original[::-37])
        self.assertEqual(session.samples[2:2067], original[2:2067])
        self.assertEqual(session.series(original[0].key), [row for row in original if row.model == "34410A"])
        self.assertEqual(session.series(original[1].key), [row for row in original if row.model == "34970A"])
        self.assertIsNone(session.series_first(original[0].key, -1))
        for i in (len(original), -len(original) - 1):
            with self.assertRaises(IndexError):
                session.samples[i]


if __name__ == "__main__":
    unittest.main()

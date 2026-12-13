import csv
import tempfile
import unittest
from pathlib import Path

from gui_support import RECORDS, Monitor
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from dmm_monitor.session_data import CsvRecorder, Sample, Session, load_session


class MonitorModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def test_channel_tile_tracks_model_and_visible_functions(self):
        with tempfile.TemporaryDirectory() as work:
            prefs = QSettings(str(Path(work, "test.ini")), QSettings.Format.IniFormat)
            monitor = Monitor(RECORDS / "noise_34410a.csv", preferences=prefs)
            self.addCleanup(monitor.close)
            monitor.timer.stop()
            for model, mode, unit in (
                ("34410A", "VOLT:DC", "V"),
                ("34970A", "RES", "Ω"),
                ("34401A", "VOLT:DC", "V"),
                ("34410A", "CAP", "F"),
            ):
                session = Session()
                row = session.append(
                    Sample(0, 0.000001, model, mode, "AUTO", unit, channel="101" if model == "34970A" else "")
                )
                monitor.session, monitor.series = session, row.key
                monitor.config, monitor.actual = {}, {}
                monitor.render()
                tiles = monitor.panel.controls
                self.assertEqual(tiles["channel"][2], model == "34970A")
                self.assertEqual(tiles["impedance"][2], mode == "VOLT:DC")
                self.assertEqual(tiles["nplc"][2], mode != "CAP")
                self.assertEqual(tiles["autozero"][2], mode != "CAP")


class HighRateDisplayTests(unittest.TestCase):
    def test_trend_preserves_extrema_without_downsampling_saved_data(self):
        session = Session()
        for i in range(4000):
            value = {503: 75.0, 504: -26.0}.get(i, 0.0)
            session.append(Sample(None, value, "34410A", "VOLT:DC", "100 V", "V", elapsed_s=i / 1000))
        rows = session.series_window(session.latest_key, plot_width=80)
        self.assertLess(len(rows), 1000)
        self.assertEqual(rows[0], session.samples[0])
        self.assertEqual(rows[-1], session.samples[-1])
        self.assertEqual([s.value for s in rows if s.value], [75, -26])
        session.append(Sample(None, 77.0, "34410A", "VOLT:DC", "100 V", "V", elapsed_s=4))
        self.assertEqual(session.series_window(session.latest_key, plot_width=80)[-1].value, 77)
        self.assertEqual(len(session.series_window(session.latest_key)), 4001)

    def test_flushed_csv_chunk_is_readable_before_writer_closes(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work, "test.csv")
            with CsvRecorder(path) as output:
                samples = [
                    Sample(None, x, "34410A", "VOLT:DC", "1 V", "V", instrument_time=x / 10000)
                    for x in range(5)
                ]
                output.append_many(samples)
                self.assertEqual([s.value for s in load_session(path).samples], list(range(5)))
                output.append(samples[-1])
                with path.open(encoding="utf-8") as file:
                    self.assertEqual(len(list(csv.DictReader(file))), 6)

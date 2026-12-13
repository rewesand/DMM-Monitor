import os
import tempfile
import time
import unittest
from pathlib import Path
from queue import Queue
from threading import Event
from unittest.mock import Mock, patch

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from dmm_monitor.engine import Engine
from dmm_monitor.instruments import MeasurementSettings
from dmm_monitor.local_api import ApiError
from dmm_monitor.session_data import Sample, load_session


class EngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.prefs = QSettings(str(self.directory / "engine.ini"), QSettings.Format.IniFormat)
        self.prefs.setValue("directory", str(self.directory / "records"))
        self.link = Mock(events=Queue(), cancel=Event(), pause_requested=Event())
        self.engine = Engine(self.prefs, link_factory=lambda selection, directory: self.link)
        self.addCleanup(self.engine.timer.stop)

    def receive(self, name, data):
        self.link.events.put((name, data))
        self.engine.tick()

    def test_two_series_reconfigure_shutdown_and_error(self):
        engine = self.engine
        self.assertEqual(engine.phase, "offline")
        self.assertIsNone(engine.link)
        engine.apply_configuration(dict(engine.current, nplc=10, record_csv=False))
        engine.connect_selection({"model": "34410A", "resource": "SIM::DMM"})
        self.assertEqual(engine.phase, "connecting")
        self.receive("connected", ("HP,34410A,TEST,A", "34410A", {}, {}))
        self.assertEqual(engine.phase, "starting")
        config = self.link.begin.call_args.args[0]
        self.assertEqual((config["nplc"], config["record_csv"]), (10, False))
        state = MeasurementSettings("VOLT:DC", 10, 10, True)
        self.receive("started", (None, "run-1", {None: state}, config))
        self.receive("samples", [Sample(None, 0.2, "34410A", "VOLT:DC", "10 V", "V")])
        self.assertEqual(engine.visible_series, engine.session.latest_key)
        self.assertEqual(engine.session.series()[0].value, 0.2)
        self.assertEqual(engine.actual[""]["range_value"], 10)
        self.assertIsNone(engine.selection.get("serial_settings"))
        engine.hold(True)
        self.assertTrue(self.link.pause_requested.is_set())
        self.receive("acquisition_hold", True)
        self.assertTrue(engine.held)
        engine.apply_configuration(dict(config, nplc=100))
        self.assertEqual(engine.phase, "stopping")
        self.assertTrue(self.link.cancel.is_set())
        self.receive("stopped", None)
        self.assertEqual(engine.phase, "starting")
        self.assertTrue(self.link.begin.call_args.kwargs["paused"])
        self.assertIsNone(engine.visible_series)
        config = self.link.begin.call_args.args[0]
        self.assertEqual(config["nplc"], 100)
        self.link.cancel.clear()
        self.receive("started", (None, "run-2", {None: state}, config))
        self.assertEqual(engine.session.session_id, "run-2")
        self.assertEqual(len(engine.session.samples), 0)
        complete = []
        engine.shutdown_complete.connect(lambda: complete.append(True))
        engine.close()
        self.assertEqual(engine.phase, "disconnecting")
        self.link.disconnect.assert_called_once()
        self.assertFalse(complete)
        self.receive("error", "restoration message from worker")
        self.receive("disconnected", None)
        self.assertEqual(engine.phase, "offline")
        self.assertEqual(engine.last_link_error, "restoration message from worker")
        self.assertTrue(complete)
        restarted = Engine(self.prefs)
        self.assertEqual(restarted.current["nplc"], 100)
        self.assertEqual(restarted.saved_connection()["resource"], "SIM::DMM")
        self.assertIsNone(restarted.link)

    def test_scanner_revalidates_saved_channels_and_model(self):
        engine = self.engine
        scanner = engine.measurements.restore("34970A", function="VOLT:DC")
        engine.apply_configuration(dict(scanner, channels=[101]), model="34970A")
        self.assertEqual(self.prefs.value("link/model"), "34970A")
        engine.connect_selection({"model": None, "resource": "SIM::SCAN"})
        self.assertEqual(self.prefs.value("link/model"), "")
        self.receive("connected", ("HP,34970A,TEST,A", "34970A", {"VOLT:DC": [201]}, {}))
        self.assertEqual(engine.current["channels"], [])
        self.assertEqual(engine.phase, "ready")
        self.link.begin.assert_not_called()
        with self.assertRaises(ApiError):
            engine.apply_configuration(dict(engine.current, channels=[101]))
        self.prefs.setValue("directory", str(self.directory / "other"))
        engine.apply_configuration(dict(engine.current, channels=[201]))
        self.assertEqual(self.link.begin.call_args.args[0]["channels"], [201])
        self.assertEqual(self.link.directory, self.directory / "other")
        engine.stop()
        self.assertTrue(self.link.cancel.is_set())
        engine.disconnect()
        self.receive("disconnected", None)

    def test_real_worker_records_csv_and_restores_instrument(self):
        engine = Engine(self.prefs)
        self.addCleanup(engine.finish_shutdown)
        state = MeasurementSettings("VOLT:DC", 10, 10, True)
        fake = Mock(model="34401A", identity="HP,34401A,TEST,A")
        fake.settings.return_value = state
        fake.configure.return_value = state
        fake.read.side_effect = [0.31, 0.32, 0.33]

        def wait_until(predicate):
            deadline = time.monotonic() + 4
            while not predicate() and time.monotonic() < deadline:
                self.qt.processEvents()
                time.sleep(0.005)
            self.assertTrue(predicate(), engine.last_link_error)

        draft = engine.measurements.restore("34401A")
        engine.apply_configuration(dict(draft, count=3, record_csv=True), model="34401A")
        with patch("dmm_monitor.acquisition.connect", return_value=fake):
            engine.connect_selection({"model": "34401A", "resource": "SIM::DMM"})
            wait_until(lambda: engine.phase == "ready" and len(engine.session.samples) == 3)
            self.assertEqual([s.value for s in load_session(engine.source).samples], [0.31, 0.32, 0.33])
            self.assertEqual(self.prefs.value("lastFile"), str(engine.source))
            engine.close()
            wait_until(lambda: engine.phase == "offline")
        fake.stop.assert_called_once()
        fake.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()

import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import Mock

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from dmm_monitor.engine import Engine
from dmm_monitor.instruments import MeasurementSettings
from dmm_monitor.local_api import ApiError
from dmm_monitor.monitor_api import dispatch_request
from dmm_monitor.session_data import Sample


class MonitorApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        settings = QSettings(str(Path(temp) / "test.ini"), QSettings.Format.IniFormat)
        settings.setValue("link/resource", "USB0::TEST::INSTR")
        settings.setValue("recordCsv", False)
        self.link = Mock(cancel=Event(), pause_requested=Event())
        self.window = Engine(preferences=settings, link_factory=lambda *_: self.link)
        self.addCleanup(self.window.timer.stop)

    def call(self, method, name, **data):
        return dispatch_request(self.window, method, "/v1/" + name, data)

    def begin(self):
        self.call("POST", "connect")
        self.window.receive("connected", ("Agilent,34410A,test", "34410A", {}, {}))
        actual = MeasurementSettings("VOLT:DC", 10.0, 10.0, True, True)
        self.window.receive("started", (None, "session1", {None: actual}, self.window.current))

    def test_batch_timing_is_reported_without_polluting_saved_settings(self):
        self.call("POST", "connect", resource="GPIB0::22::INSTR", model="34401A")
        self.window.receive("connected", ("HEWLETT-PACKARD,34401A,0,11-5-3", "34401A", {}, {}))
        actual = MeasurementSettings("VOLT:DC", 0.1, 0.02, False, True)
        timing = dict(timestamp_source="read_batch_estimated", batch_size=32, trigger_delay_s=0.0)
        self.window.receive("started", (None, "batch", {None: actual}, self.window.current, timing))
        state = self.call("GET", "status")
        for key, value in timing.items():
            self.assertEqual(state[key], value)
            self.assertNotIn(key, state["config"])
        self.window.receive("started", (None, "single", {None: actual}, self.window.current))
        self.assertNotIn("batch_size", self.call("GET", "status"))

    def test_api_uses_live_readback_and_invalidates_old_cursor(self):
        self.begin()
        for i in range(5):
            self.window.receive(
                "samples",
                [Sample(None, 10 + i * 1e-8, "34410A", "VOLT:DC", "10 V", "V", instrument_time=0.1 * i)],
            )
        state = self.call("GET", "status")
        self.assertEqual(state["actual"][""]["range_value"], 10)
        self.assertEqual(state["total"], 5)
        self.assertAlmostEqual(state["stats"]["average"], 10.00000002, places=12)
        page = self.call("GET", "readings", session_id="session1", offset="2", limit="2")
        self.assertEqual(page["next_offset"], 4)
        self.assertEqual(page["readings"][0]["value"], 10.00000002)
        self.call("POST", "measure", session_id="session1", nplc=1)
        self.assertTrue(self.link.cancel.is_set())
        self.assertEqual(self.window.pending_config["nplc"], 1)
        self.window.receive("stopped", None)
        self.window.receive("started", (None, "session2", {}, self.window.current))
        for method, name in (("GET", "readings"), ("POST", "stop")):
            with self.assertRaises(ApiError):
                self.call(method, name, session_id="session1")
        self.assertEqual(self.call("GET", "status")["total"], 0)

    def test_invalid_requests_leave_running_session_unchanged(self):
        self.begin()
        for fields in (
            {"nplc": True},
            {"nplc": 50},
            {"autozero": 1},
            {"count": -1},
            {"pause": float("nan")},
            {"record_csv": "false"},
            {"scpi": "*RST"},
        ):
            with self.subTest(fields=fields), self.assertRaises(ApiError):
                self.call("POST", "measure", session_id="session1", **fields)
            self.assertEqual(self.window.phase, "running")
        for fields in ({"offset": "-1"}, {"limit": "4097"}):
            with self.assertRaises(ApiError):
                self.call("GET", "readings", session_id="session1", **fields)
        self.assertFalse(self.link.cancel.is_set())

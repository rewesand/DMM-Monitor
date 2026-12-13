import os
import tempfile
import time
import unittest
from datetime import UTC, datetime
from importlib.util import find_spec
from pathlib import Path
from queue import Empty
from types import SimpleNamespace
from unittest.mock import patch

from fake_instruments import FakeTimer, fake_connect, fake_connections, fake_resource
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from dmm_monitor import acquisition
from dmm_monitor.acquisition import Link
from dmm_monitor.engine import EngineHub
from dmm_monitor.instruments import MODELS, InstrumentError, parse_identity, serial_port_warning
from dmm_monitor.session_data import load_session


class FakeInstrumentTests(unittest.TestCase):
    def test_fake_connections_are_test_only_and_scoped(self):
        self.assertIsNone(find_spec("dmm_monitor.simulation"))
        self.assertIsNone(find_spec("dmm_monitor.fake_instruments"))
        original = acquisition.connect, acquisition.TimedAcquisition
        with fake_connections():
            self.assertIs(acquisition.TimedAcquisition, FakeTimer)
            meter = acquisition.connect(" test::34410a::bench-a ")
            self.addCleanup(meter.close)
            self.assertEqual(meter.resource, "TEST::34410A::BENCH-A")
            self.assertEqual(parse_identity(meter.identity)[2], "TEST-BENCH-A")
            for resource in ("COM9", "USB0::TEST::INSTR", "TEST::UNSUPPORTED::1", "TEST::34410A::"):
                with self.subTest(resource=resource), self.assertRaises(InstrumentError):
                    acquisition.connect(resource)
            with self.assertRaises(InstrumentError):
                acquisition.connect(fake_resource("34410A"), "34401A")
        self.assertEqual((acquisition.connect, acquisition.TimedAcquisition), original)

    def test_all_advertised_functions_and_ranges(self):
        for model, capabilities in MODELS.items():
            meter = fake_connect(fake_resource(model))
            self.addCleanup(meter.close)
            for function, ranges in capabilities.ranges.items():
                for value in ranges or (None,):
                    with self.subTest(model=model, function=function, value=value):
                        if capabilities.has_channels:
                            channel = meter.channels(function)[0]
                            settings = meter.configure_scan([channel], function, range_value=value)[channel]
                        else:
                            settings = meter.configure(function, range_value=value)
                        self.assertEqual(settings.function, function)
                        if value is not None:
                            self.assertEqual(settings.range_value, value)
                        meter.stop()
            with self.assertRaises(InstrumentError):
                if capabilities.has_channels:
                    meter.configure_scan([101], "CURR:DC")
                else:
                    meter.configure("VOLT:DC", range_value=0.0001)

    def test_advanced_options_are_reflected_in_readback(self):
        meter = fake_connect(fake_resource("34410A"))
        self.addCleanup(meter.close)
        self.assertEqual(meter.configure("PER", gate=1).gate, 1)
        self.assertEqual(meter.configure("CURR:AC", ac_band=200).ac_band, 200)
        self.assertTrue(meter.configure("TEMP", temperature_sensor="4W PT100").autozero)
        self.assertFalse(meter.configure("VOLT:DC", autozero="ONCE").autozero)
        self.assertIsNone(meter.configure("VOLT:DC", range_value="AUTO").range_value)
        scanner = fake_connect(fake_resource("34970A"))
        self.addCleanup(scanner.close)
        self.assertEqual(scanner.channels("CURR:AC"), [121, 122])
        self.assertEqual(scanner.channels("FRES"), list(range(101, 111)))
        self.assertAlmostEqual(scanner.configure_scan([101], nplc=0.1)[101].aperture_seconds, 0.002)

    def test_serial_hints_follow_port_description_and_profile(self):
        bridge = SimpleNamespace(device="COM57", description="USB-SERIAL CH340", hwid="USB")
        with patch("serial.tools.list_ports.comports", return_value=[bridge]):
            self.assertIsNone(serial_port_warning("COM3", cdc=True))
            self.assertIsNone(serial_port_warning("COM57"))
            self.assertIn("USB CDC", serial_port_warning("ASRL57::INSTR", cdc=True))


class AcquisitionWorkerTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(fake_connections())
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def open(self, model, instance=1):
        link = Link({"resource": fake_resource(model, instance)}, self.directory)
        link.start()
        self.addCleanup(self.close, link)
        identity, actual, channels, initial = self.wait(link, "connected")
        self.assertIn(f"TEST-{instance}", identity)
        self.assertEqual(actual, model)
        self.assertEqual(bool(channels), MODELS[model].has_channels)
        self.assertEqual(bool(initial), not MODELS[model].has_channels)
        return link

    def close(self, link):
        link.disconnect()
        link.join(2)
        self.assertFalse(link.is_alive())
        self.wait(link, "disconnected")

    def wait(self, link, name):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            try:
                event, data = link.events.get(timeout=max(0, deadline - time.monotonic()))
            except Empty:
                break
            if event == "error":
                self.fail(data)
            if event == name:
                return data
        self.fail(f"Timed out waiting for {name}.")

    def test_simultaneous_timers_and_restarts_keep_csv_and_metadata_separate(self):
        # All three series collide at the wall clock's resolution.
        clock = self.enterContext(patch("dmm_monitor.acquisition.datetime"))
        clock.now.return_value = datetime(2026, 1, 1, tzinfo=UTC)
        a = self.open("34410A", 1)
        b = self.open("34410A", 2)
        config = {"function": "VOLT:DC", "nplc": 0.02, "count": 37, "range_value": 10, "record_csv": True}
        a.begin(config)
        b.begin(config)
        values = []
        for index, link in enumerate((a, b, a)):
            if index == 2:
                link.begin(config)
            path, session_id, settings, requested = self.wait(link, "started")
            self.wait(link, "stopped")
            self.assertEqual(requested, config)
            self.assertEqual(settings[None].nplc, config["nplc"])
            self.assertTrue(path.name.startswith("34410A_"))
            self.assertRegex(session_id, "^[0-9a-f]{32}$")
            session = load_session(path)
            self.assertEqual(session.session_id, session_id)
            self.assertNotIn("simulated", session.metadata)
            self.assertEqual(session.metadata["resource"], link.selection["resource"])
            self.assertEqual(session.metadata["requested"], config)
            self.assertEqual({row.session_id for row in session.samples}, {session_id})
            period = session.metadata["sample_timer_s"]
            self.assertEqual(
                [row.instrument_time for row in session.samples], [i * period for i in range(37)]
            )
            values.append([row.value for row in session.samples])
        self.assertNotEqual(values[0], values[1])
        self.assertEqual(values[0], values[2])
        self.assertEqual(len(list(self.directory.glob("*.csv"))), 3)
        self.assertEqual(len(list(self.directory.glob("*.json"))), 3)

    def test_decoupled_csv_preserves_origin_and_rejects_another_meters_metadata(self):
        link = self.open("34401A")
        link.begin({"function": "VOLT:DC", "count": 1, "record_csv": True})
        path, session_id, _, _ = self.wait(link, "started")
        self.wait(link, "stopped")
        copy = self.directory / "export.csv"
        copy.write_bytes(path.read_bytes())
        session = load_session(copy)
        self.assertEqual(session.session_id, session_id)
        self.assertNotIn("simulated", session.metadata)
        copy.with_suffix(".json").write_text('{"session_id":"other-device"}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Session ID does not match"):
            load_session(copy)

    def test_reconfigure_while_paused_and_no_delay_after_final_sample(self):
        link = self.open("34401A")
        link.begin({"function": "VOLT:DC", "range_value": 10, "record_csv": False})
        _, before, _, _ = self.wait(link, "started")
        self.assertEqual(self.wait(link, "samples")[0].unit, "V")
        link.pause_requested.set()
        self.assertTrue(self.wait(link, "acquisition_hold"))
        link.cancel.set()
        self.wait(link, "stopped")
        link.begin(
            {"function": "RES", "range_value": 100, "pause": 3600, "count": 1, "record_csv": False},
            paused=True,
        )
        _, after, settings, _ = self.wait(link, "started")
        self.assertNotEqual(before, after)
        self.assertEqual(settings[None].range_value, 100)
        self.assertTrue(self.wait(link, "acquisition_hold"))
        link.pause_requested.clear()
        self.assertFalse(self.wait(link, "acquisition_hold"))
        row = self.wait(link, "samples")[0]
        self.assertEqual((row.unit, row.session_id), ("Ω", after))
        self.wait(link, "stopped")
        self.assertFalse(list(self.directory.iterdir()))

    def test_multichannel_pause_during_long_scan_interval_and_resume(self):
        link = self.open("34970A")
        link.begin({"function": "VOLT:DC", "channels": [101, 102], "pause": 3600, "record_csv": True})
        path, _, settings, _ = self.wait(link, "started")
        self.assertEqual(list(settings), [101, 102])
        for expected in ("101", "102"):
            self.assertEqual(self.wait(link, "samples")[0].channel, expected)
        link.pause_requested.set()
        self.assertTrue(self.wait(link, "acquisition_hold"))
        link.pause_requested.clear()
        self.assertFalse(self.wait(link, "acquisition_hold"))
        self.assertEqual(self.wait(link, "samples")[0].channel, "101")
        link.cancel.set()
        self.wait(link, "stopped")
        session = load_session(path)
        self.assertEqual(session.metadata["scan_interval_s"], 3600)
        self.assertEqual(len(session.keys), 2)
        times = [r.time_seconds for r in session.samples]
        self.assertEqual(times, sorted(times))
        self.assertGreater(session.samples[2].scan_epoch_s, 0)


class ConcurrentAcquisitionTests(unittest.TestCase):
    """Run all three workers against the same registry used by the desktop API."""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.enterContext(fake_connections())
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings = QSettings(str(root / "test.ini"), QSettings.Format.IniFormat)
        settings.setValue("recordCsv", False)
        settings.setValue("directory", str(root / "data"))
        self.hub = EngineHub(settings)
        self.addCleanup(self.hub.finish_shutdown)

    def post(self, route, **payload):
        return self.hub.dispatch("POST", "/v1/" + route, payload)

    def wait_for(self, condition):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            self.qt.processEvents()
            states = {
                key: self.hub.dispatch("GET", f"/v1/devices/{key}/status", {}) for key in self.hub.devices
            }
            for state in states.values():
                self.assertIsNone(state["last_error"])
            if condition(states):
                return states
            time.sleep(0.005)
        self.fail(f"Timed out waiting for acquisition. Last states: {states}")

    def test_change_one_live_meter_without_interrupting_the_others(self):
        self.post("connect", model="34410A", resource=fake_resource("34410A"))
        for key, model in (("bench", "34401A"), ("scan", "34970A")):
            self.post("devices", id=key, model=model, resource=fake_resource(model))
            self.post(f"devices/{key}/connect")
        before = self.wait_for(lambda states: all(s["total"] > 0 for s in states.values()))
        self.assertEqual(before["scan"]["config"]["channels"], [101])

        sid = before["main"]["session_id"]
        self.post("hold", session_id=sid, enabled=True)
        self.wait_for(lambda states: states["main"]["held"])
        self.post("devices/main/move", session_id=sid, direction="down")
        self.post(
            "settings",
            session_id=sid,
            config={"function": "RES", "range_value": 1000, "nplc": 1, "record_csv": False},
            expected={"model": "34410A", "config": before["main"]["config"]},
        )
        paused = self.wait_for(lambda s: s["main"]["held"] and s["main"]["session_id"] != sid)
        self.assertEqual(paused["main"]["total"], 0)
        self.assertEqual(paused["main"]["actual"][""]["range_value"], 1000)
        self.post("hold", session_id=paused["main"]["session_id"], enabled=False)
        after = self.wait_for(
            lambda states: (
                states["main"]["total"] > 0
                and all(states[key]["total"] > before[key]["total"] for key in ("bench", "scan"))
            )
        )
        self.assertEqual(after["main"]["series"]["unit"], "Ω")
        for key in ("bench", "scan"):
            self.assertEqual(after[key]["session_id"], before[key]["session_id"])
            self.assertEqual(after[key]["series"]["unit"], "V")

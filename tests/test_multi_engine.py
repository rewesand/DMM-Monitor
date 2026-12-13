import json
import os
import tempfile
import unittest
from pathlib import Path
from queue import Queue
from threading import Event
from unittest.mock import Mock

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from dmm_monitor.instruments import MeasurementSettings
from dmm_monitor.local_api import ApiError
from dmm_monitor.registry import EngineHub
from dmm_monitor.session_data import Sample


class MultiEngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.settings = QSettings(str(directory / "multi.ini"), QSettings.Format.IniFormat)
        self.settings.setValue("recordCsv", False)
        self.links = []

        def link_factory(selection, folder):
            worker = Mock(events=Queue(), cancel=Event(), pause_requested=Event(), selection=selection)
            self.links.append(worker)
            return worker

        self.hub = EngineHub(self.settings, link_factory=link_factory)
        self.addCleanup(lambda: [d.timer.stop() for d in self.hub.devices.values()])

    def get(self, route, **data):
        return self.hub.dispatch("GET", "/v1/" + route, data)

    def post(self, route, **data):
        return self.hub.dispatch("POST", "/v1/" + route, data)

    def run_main(self):
        self.post("connect", model="34410A", resource="GPIB0::22::INSTR", profile=None, serial_settings=None)
        node = self.hub.devices["main"]
        node.receive("connected", ("Test,34410A,A,1", "34410A", {}, {}))
        config = node.link.begin.call_args.args[0]
        node.receive(
            "started", (None, "original", {None: MeasurementSettings("VOLT:DC", 10, 10, True)}, config)
        )
        node.receive("samples", [Sample(0, 0.125, "34410A", "VOLT:DC", "10 V", "V", session_id="original")])
        return node

    def test_move_and_rename_keep_active_sessions_and_survive_restart(self):
        main = self.run_main()
        self.post("devices", id="scanner", model="34970A", resource="COM6")
        self.post("devices", id="bench", model="34401A", resource="COM7")
        before = self.get("status")
        self.post("devices/main/rename", session_id="original", label="  Reference voltage  ")
        self.post("devices/main/move", session_id="original", direction="down")
        bench = self.get("devices/bench/status")
        self.post("devices/bench/move", session_id=bench["session_id"], direction="up")
        roster = self.get("devices")["devices"]
        self.assertEqual([d["id"] for d in roster], ["scanner", "bench", "main"])
        self.assertEqual(roster[-1]["label"], "Reference voltage")
        self.assertIs(main, self.hub.devices["main"])
        self.assertEqual(before, self.get("status"))
        self.assertFalse(main.link.cancel.is_set())
        restart = EngineHub(self.settings)
        self.assertEqual(list(restart.devices), ["scanner", "bench", "main"])
        self.assertEqual(restart.labels["main"], "Reference voltage")
        cleared = self.post("devices/main/rename", session_id="original", label="")["device"]
        self.assertEqual(cleared["label"], "34410A")

    def test_invalid_or_stale_edits_do_not_modify_the_roster(self):
        before = self.get("devices")
        sid = before["devices"][0]["session_id"]
        for route, fields, status in (
            ("rename", {"label": "a\nb"}, 400),
            ("rename", {"label": "n" * 121}, 400),
            ("rename", {"label": "x", "session_id": "stale"}, 409),
            ("move", {"direction": "left"}, 400),
            ("move", {"direction": "up"}, 409),
            ("move", {"direction": "down"}, 409),
            ("move", {"direction": "up", "session_id": "stale"}, 409),
            ("remove", {}, 409),
            ("clear", {"session_id": "stale"}, 409),
        ):
            with self.subTest(route=route, fields=fields):
                with self.assertRaises(ApiError) as caught:
                    self.post("devices/main/" + route, **{"session_id": sid, **fields})
                self.assertEqual(caught.exception.status, status)
                self.assertEqual(self.get("devices"), before)

    def test_clear_main_releases_address_drops_history_and_preserves_settings(self):
        state = self.get("status")
        self.post("settings", session_id=state["session_id"], config=dict(state["config"], nplc=10))
        main = self.run_main()
        self.post("devices", id="other", model="34401A")
        self.post("devices/main/rename", session_id="original", label="Reference")
        self.post("devices/main/move", session_id="original", direction="down")
        with self.assertRaises(ApiError):
            self.post("devices/main/clear", session_id="original")
        self.post("disconnect", session_id="original")
        main.receive("disconnected", None)
        self.assertEqual(self.get("status")["total"], 1)
        fresh = self.post("devices/main/clear", session_id="original")["device"]
        self.assertEqual(self.get("devices")["devices"][0], fresh)
        self.assertNotEqual(fresh["session_id"], "original")
        self.assertEqual(fresh["total"], 0)
        self.assertEqual(fresh["label"], fresh["model"])
        self.assertIsNone(fresh["resource"])
        self.assertEqual(self.get("status")["config"]["nplc"], 10)
        self.assertIsNone(self.get("status")["identity"])
        self.assertFalse(self.get("status")["saved_connection"]["resource"])
        with self.assertRaises(ApiError):
            self.post("connect", session_id="original", resource="GPIB::22")
        self.post("devices", resource="GPIB::22", model="34410A")
        self.assertIsNone(EngineHub(self.settings).summary("main")["resource"])

    def test_legacy_and_invalid_rosters_always_have_one_main(self):
        self.settings.setValue(
            "deviceRoster",
            json.dumps([{"id": "bench", "label": "Reference"}, {"id": "bench"}, {"id": "bad/id"}, None]),
        )
        restart = EngineHub(self.settings)
        self.assertEqual(list(restart.devices), ["main", "bench"])
        self.assertEqual(restart.labels["bench"], "Reference")
        self.settings.setValue("deviceRoster", "corrupt")
        self.assertEqual(list(EngineHub(self.settings).devices), ["main"])

    def test_moving_a_device_to_another_port_releases_its_old_address(self):
        original = self.post("devices", resource="GPIB::22")["device"]["id"]
        with self.assertRaises(ApiError):
            self.post("devices", resource="GPIB0::022::INSTR")
        self.post(f"devices/{original}/connect", resource="GPIB::23")
        current = self.post("devices", resource="GPIB::22")["device"]
        self.assertNotEqual(original, current["id"])
        self.assertEqual(self.get(f"devices/{original}/status")["resource"], "GPIB::23")

    def test_retired_addresses_cannot_start_or_reserve_a_slot(self):
        for address in ("DEMO::34410A::1", "demo::34401A::RT-1", " DeMo ::34410A::3 "):
            for route in ("devices", "connect"):
                with self.subTest(address=address, route=route), self.assertRaises(ApiError) as caught:
                    self.post(route, model="34410A", resource=address)
                self.assertEqual(caught.exception.status, 400)
        self.assertEqual(list(self.hub.devices), ["main"])
        self.assertEqual(self.links, [])

    def test_inherits_recording_default_but_keeps_explicit_choice(self):
        self.settings.setValue("recordCsv", False)
        options = {"model": "34410A", "resource": "GPIB0::12::INSTR"}
        key = self.post("devices", **options)["device"]["id"]
        route = f"devices/{key}/"
        state = self.get(route + "status")
        self.assertFalse(state["config"]["record_csv"])
        self.post(
            route + "settings", session_id=state["session_id"], config=dict(state["config"], record_csv=True)
        )
        self.post(route + "remove", session_id=state["session_id"])
        self.post("devices", **options)
        self.assertTrue(self.get(route + "status")["config"]["record_csv"])

    def test_serial_profile_change_and_replacement_by_visa_drop_obsolete_settings(self):
        for settings in ({"baudrate": -1}, {"stop_bits": True}, {"parity": "wrong"}, {"rts": "on"}):
            with self.subTest(settings=settings), self.assertRaises(ApiError):
                self.post("devices", model="34970A", serial_settings=settings, resource="COM6")
        self.assertEqual(list(self.hub.devices), ["main"])
        self.post("devices", id="scan", model="34970A", profile="34970A CDC", resource="COM6")
        node = self.hub.devices["scan"]
        self.post("devices/scan/connect", profile="34970A RS-232")
        self.assertEqual(node.selection["serial_settings"].baudrate, 9600)
        self.post("devices/scan/disconnect", session_id=node.session.session_id)
        node.receive("disconnected", None)
        self.post("devices/scan/connect", resource="GPIB::2", profile=None, serial_settings=None)
        self.assertNotIn("serial_settings", self.get("devices/scan/status")["saved_connection"])

    def test_stale_and_invalid_requests_leave_link_running(self):
        node = self.run_main()
        before = self.get("status")
        expected = {"model": node.model, "config": dict(before["config"], nplc=100)}
        for route, data, status in (
            ("settings", {"expected": expected, "config": before["config"]}, 409),
            ("measure", {"expected": expected, "nplc": 1}, 409),
            ("settings", {"config": dict(before["config"], nplc=3)}, 400),
            ("settings", {"config": dict(before["config"], record_csv=1)}, 400),
            ("settings", {"config": dict(before["config"], extra={"gate": 1})}, 400),
            ("measure", {"session_id": "outdated", "nplc": 1}, 409),
        ):
            with self.subTest(route=route, data=data):
                with self.assertRaises(ApiError) as caught:
                    self.post(route, **{"session_id": "original", **data})
                self.assertEqual(caught.exception.status, status)
                self.assertFalse(node.link.cancel.is_set())
                self.assertEqual(self.get("status"), before)

    def test_failed_live_configuration_keeps_last_confirmed_settings_and_samples(self):
        node = self.run_main()
        before = self.get("status")
        self.post("hold", session_id="original", enabled=True)
        node.receive("acquisition_hold", True)
        new = dict(before["config"], nplc=100)
        pending = self.post(
            "settings",
            session_id="original",
            config=new,
            expected={"model": node.model, "config": before["config"]},
        )
        self.assertEqual(pending["phase"], "stopping")
        self.assertEqual(pending["pending_config"], new)
        node.receive("stopped", None)
        self.assertTrue(node.link.begin.call_args.kwargs["paused"])
        self.assertEqual(self.get("status")["config"], before["config"])
        node.receive("error", "Instrument rejected the new range")
        node.receive("disconnected", None)
        after = self.get("status")
        self.assertEqual(after["session_id"], "original")
        self.assertEqual(after["total"], 1)
        self.assertEqual(after["actual"], before["actual"])
        self.assertIsNone(after["pending_config"])
        self.assertEqual(after["config"], before["config"])
        self.assertIn("rejected", after["last_error"])
        self.assertEqual(EngineHub(self.settings).devices["main"].current, before["config"])

    def test_fast_scan_accepts_explicit_autozero_off_but_rejects_on(self):
        self.post("connect", model="34970A", resource="COM6")
        node = self.hub.devices["main"]
        node.receive("connected", ("Test,34970A,B,1", "34970A", {"VOLT:DC": [101]}, {}))
        config = node.link.begin.call_args.args[0]
        node.receive("started", (None, "scan", {101: MeasurementSettings("VOLT:DC")}, config))
        with self.assertRaises(ApiError):
            self.post("measure", session_id="scan", nplc=0.1, autozero=True)
        self.assertFalse(node.link.cancel.is_set())
        state = self.post("measure", session_id="scan", nplc=0.1, autozero=False)
        self.assertIs(state["pending_config"]["autozero"], False)
        self.assertEqual(state["pending_config"]["channels"], [101])

    def test_stop_during_reconfiguration_cancels_the_queued_restart(self):
        node = self.run_main()
        self.post("hold", session_id="original", enabled=True)
        self.post("measure", session_id="original", nplc=100)
        self.post("stop", session_id="original")
        node.receive("stopped", None)
        self.assertEqual(node.phase, "ready")
        self.assertFalse(self.get("status")["pause_requested"])
        self.assertIsNone(node.pending_config)
        node.link.begin.assert_called_once()

    def test_removed_port_restores_custom_serial_settings_for_same_model_only(self):
        opts = {"resource": "COM6", "model": "34970A"}
        first = self.post("devices", **opts, profile="34970A CDC", serial_settings={"baudrate": 19200})[
            "device"
        ]
        route = f"devices/{first['id']}/"
        self.post(route + "remove", session_id=first["session_id"])
        second = self.post("devices", **opts)["device"]
        self.assertEqual(self.get(route + "status")["saved_connection"]["serial_settings"]["baudrate"], 19200)
        self.post(route + "remove", session_id=second["session_id"])
        self.post("devices", resource="COM6", model="34401A")
        self.assertNotIn("serial_settings", self.get(route + "status")["saved_connection"])

    def test_independent_links_settings_sessions_and_cursor_access(self):
        slot = self.post("devices", resource="COM6", model="34970A", profile="34970A CDC")["device"]["id"]
        route = f"devices/{slot}/"
        scanner = self.get(route + "status")
        self.assertEqual(scanner["saved_connection"]["serial_settings"]["baudrate"], 115200)
        self.assertFalse(scanner["config"]["record_csv"])
        self.post(
            route + "settings",
            session_id=scanner["session_id"],
            config=dict(scanner["config"], function="VOLT:DC", channels=[101], range_value=10, nplc=1),
        )
        main = self.get("status")
        self.assertEqual(main, self.get("devices/main/status"))
        self.post(
            "settings", session_id=main["session_id"], config=dict(main["config"], nplc=10, range_value=10)
        )
        self.post("connect", model="34410A", resource="USB0::0x0957::0x0607::TEST::INSTR")
        self.post(route + "connect")
        for key, model, serial, channel, plc, value in [
            ("main", "34410A", "A", None, 10, 10.01),
            (slot, "34970A", "B", 101, 1, 10.02),
        ]:
            device = self.hub.devices[key]
            worker = device.link
            worker.events.put(
                (
                    "connected",
                    (f"Agilent,{model},{serial},1", model, {} if channel is None else {"VOLT:DC": [101]}, {}),
                )
            )
            device.tick()
            config = worker.begin.call_args.args[0]
            worker.events.put(
                ("started", (None, serial, {channel: MeasurementSettings("VOLT:DC", 10, plc, True)}, config))
            )
            worker.events.put(
                (
                    "samples",
                    [
                        Sample(
                            100.0, value, model, "VOLT:DC", "10 V", "V", str(channel or ""), serial, nplc=plc
                        )
                    ],
                )
            )
            device.tick()
        self.assertTrue(all(s["phase"] == "running" for s in self.get("devices")["devices"]))
        for prefix, serial, value in [("", "A", 10.01), (route, "B", 10.02)]:
            self.assertEqual(self.get(prefix + "readings", session_id=serial)["readings"][0]["value"], value)
        with self.assertRaises(ApiError):
            self.get(route + "readings", session_id="A")
        self.post(route + "stop", session_id="B")
        self.assertFalse(self.links[0].cancel.is_set())
        self.assertTrue(self.links[1].cancel.is_set())
        with self.assertRaises(ApiError):
            self.post(route + "remove", session_id="B")
        self.assertEqual(self.get("status")["phase"], "running")

    def test_duplicate_resource_and_profile_restore_across_restart_and_remove(self):
        slot = self.post("devices", resource="COM6", model="34970A", label="Scanner")["device"]["id"]
        route = f"devices/{slot}/"
        with self.assertRaises(ApiError):
            self.post("devices", resource="asrl6::instr", model="34401A")
        with self.assertRaises(ApiError):
            self.post("connect", resource="ASRL6::INSTR", model="34970A")
        self.assertFalse(self.links)
        state = self.get(route + "status")
        self.post(
            route + "settings",
            session_id=state["session_id"],
            config=dict(state["config"], nplc=2, channels=[101]),
        )
        restart = EngineHub(self.settings)
        state = restart.dispatch("GET", "/v1/" + route + "status", {})
        self.assertEqual((state["config"]["nplc"], state["model"], state["phase"]), (2, "34970A", "offline"))
        self.post(route + "remove", session_id=self.get(route + "status")["session_id"])
        same_id = self.post("devices", resource="ASRL6::INSTR", model="34970A")["device"]["id"]
        self.assertEqual((same_id, self.get(route + "status")["config"]["nplc"]), (slot, 2))

    def test_shutdown_is_unavailable_through_the_api_even_when_every_meter_is_offline(self):
        self.post("devices", id="scanner", model="34970A", resource="COM6")
        sessions = {entry["id"]: entry["session_id"] for entry in self.get("devices")["devices"]}
        for route in ("shutdown", "devices/main/shutdown", "devices/scanner/shutdown"):
            with self.subTest(route=route), self.assertRaises(ApiError) as caught:
                self.post(route, session_id=sessions["main"], sessions=sessions)
            self.assertEqual(caught.exception.status, 404)
            self.assertFalse(self.hub.want_close)

    def test_app_close_drains_both_meters_before_emitting_completion_once(self):
        main = self.run_main()
        self.post("devices", id="bench", model="34401A", resource="COM6")
        self.post("devices/bench/connect")
        bench = self.hub.devices["bench"]
        bench.receive("connected", ("Test,34401A,B,1", "34401A", {}, {}))
        config = bench.link.begin.call_args.args[0]
        bench.receive("started", (None, "bench-run", {None: MeasurementSettings("VOLT:DC")}, config))
        self.post("measure", session_id="original", nplc=100)
        self.post("devices/bench/hold", session_id="bench-run", enabled=True)
        completed = []
        self.hub.shutdown_complete.connect(lambda: completed.append(True))
        self.hub.close()
        self.hub.close()
        self.assertTrue(self.hub.want_close)
        self.assertIsNone(main.pending_config)
        for worker in self.links:
            worker.disconnect.assert_called_once()
        with self.assertRaises(ApiError) as caught:
            self.post("devices", id="late")
        self.assertEqual(caught.exception.status, 409)
        main.receive("stopped", None)
        main.receive("disconnected", None)
        self.links[0].begin.assert_called_once()
        self.assertFalse(completed)
        final = Sample(0.5, 0.125, "34401A", "VOLT:DC", "10 V", "V", session_id="bench-run")
        bench.link.events.put(("samples", [final]))
        bench.link.events.put(("stopped", None))
        bench.link.events.put(("disconnected", None))
        self.hub.finish_shutdown()
        self.hub.finish_shutdown()
        self.links[1].join.assert_called_once()
        self.assertEqual(completed, [True])
        self.assertTrue(all(node.phase == "offline" for node in self.hub.devices.values()))
        self.assertEqual(self.get("devices/bench/status")["total"], 1)

    def test_resource_aliases_and_duplicate_identity_before_configuration(self):
        self.post("connect", model="34410A", resource="USB0::0x0957::0x0607::TEST::INSTR")
        with self.assertRaises(ApiError):
            self.post("devices", model="34410A", resource="USB::2391::1543::TEST::0::INSTR")
        self.post("devices", id="second", model="34410A", resource="GPIB0::22::INSTR")
        self.post("devices/second/connect")
        for node in self.hub.devices.values():
            node.receive("connected", ("Vendor,34410A,TEST,2.43", "34410A", {}, {}))
        second = self.hub.devices["second"]
        second.link.begin.assert_not_called()
        second.link.disconnect.assert_called_once()
        self.assertIn("already connected as main", second.last_link_error)

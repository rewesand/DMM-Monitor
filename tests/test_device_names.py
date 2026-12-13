"""Persist aliases independently of the connection and the chosen function."""

from contextlib import closing
from unittest.mock import patch

from fake_instruments import fake_connect, fake_resource
from gui_harness import MeterGuiTestCase
from PySide6.QtWidgets import QDialog

from dmm_monitor.device_names import suggested_label
from dmm_monitor.local_api import ApiError
from dmm_monitor.registry import EngineHub


def _tested_selection(instance, label):
    with closing(fake_connect(fake_resource("34401A", instance))) as meter:
        return dict(model=meter.model, resource=meter.resource, identity=meter.identity, label=label)


class DeviceNameTests(MeterGuiTestCase):
    def test_suggest_unused_model_and_preserve_explicit_names(self):
        self.assertEqual(suggested_label("34410A", ["34410a", "34410A #2"]), "34410A #3")
        self.assertEqual(suggested_label("34410A", ["34410A", "34410A \N{NUMERO SIGN}2"]), "34410A #3")
        self.assertEqual(suggested_label("34401A", ["34401A #2"]), "34401A")

    def test_primary_and_secondary_wizard_results_persist(self):
        window = self.open_monitor()
        with patch("dmm_monitor.engine_gui.ConnectionDialog") as wizard:
            dialog = wizard.return_value
            dialog.exec.return_value = QDialog.DialogCode.Accepted
            dialog.result_config.return_value = _tested_selection(1, "34401 #2")
            window.rack.buttons["add"].click()
            self.assertFalse(wizard.call_args.kwargs["editing"])
            self.wait_for(lambda: window.visible_series, "first series")
            self.assertFalse(window.source)
            self.assertEqual(self.hub.summary("main")["label"], "34401 #2")
            dialog.result_config.return_value = _tested_selection(2, "Control")
            window.rack.buttons["add"].click()
            self.assertEqual(wizard.call_args.kwargs["existing_names"], ["34401 #2"])
            key = window.active_id
            self.assertNotEqual(key, "main")
            self.wait_for(lambda: window.visible_series, "second series")
            window.disconnect_instrument()
            self.wait_for(lambda: window.phase == "offline", "release instrument")
            dialog.result_config.return_value = _tested_selection(2, "Control #2")
            window._connection_dialog()
            self.assertTrue(wizard.call_args.kwargs["editing"])
            self.assertEqual(wizard.call_args.kwargs["label"], "Control")
            self.wait_for(lambda: window.phase == "running", "reconnect")
        reopened = EngineHub(self.settings)
        self.addCleanup(reopened.finish_shutdown)
        self.assertEqual(reopened.labels, {"main": "34401 #2", key: "Control #2"})
        self.assertEqual(
            reopened.devices[key].saved_connection()["identity"], _tested_selection(2, "")["identity"]
        )

    def test_reject_duplicate_serial_before_creating_another_card(self):
        window = self.open_monitor()
        selection = _tested_selection(1, "Reference")
        window.connect_selection(selection)
        self.wait_for(lambda: window.visible_series, "first series")
        with self.assertRaisesRegex(ApiError, "Reference"):
            self.request("POST", "/v1/devices", dict(selection, resource=fake_resource("34401A", 2)))
        self.assertEqual(list(self.hub.devices), ["main"])

    def test_serial_changed_since_probe_stops_before_measurement(self):
        selection = _tested_selection(1, "Reference")
        selection["resource"] = fake_resource("34401A", 2)
        self.request("POST", "/v1/connect", selection)
        node = self.hub.devices["main"]
        self.wait_for(lambda: node.phase == "offline", "mismatched meter disconnected")
        self.assertIn("serial number changed", node.last_link_error)
        self.assertFalse(node.session.samples)
        self.assertFalse(node.is_live_series)

    def test_invalid_or_stale_connect_does_not_change_name(self):
        selection = _tested_selection(1, "Reference")
        for bad in (dict(session_id="stale"), dict(label="x\ny"), dict(identity="unknown")):
            with self.subTest(bad=bad), self.assertRaises(ApiError):
                self.request("POST", "/v1/connect", dict(selection, **bad))
            self.assertEqual(self.hub.labels["main"], "")
            self.assertEqual(self.hub.devices["main"].phase, "offline")

    def test_explicit_function_names_and_aliases_survive_reopening(self):
        names = {"x": "Temperature", "y": "Resistance", "custom": "Heater · ΔT", "existing": "34401A"}
        for key, name in names.items():
            model = "34410A" if key == "x" else "34401A"
            self.request(
                "POST",
                "/v1/devices",
                dict(id=key, model=model, resource=fake_resource(model, key), label=name),
            )
        reopened = EngineHub(self.settings)
        self.addCleanup(reopened.finish_shutdown)
        self.assertEqual(reopened.labels, {"main": "", **names})

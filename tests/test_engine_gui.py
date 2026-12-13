"""Desktop controls and automation requests sharing a single acquisition hub."""

import unittest
from uuid import uuid4

from gui_harness import GuiTestCase
from PySide6.QtCore import QTimer

from dmm_monitor.acquisition import Link
from dmm_monitor.instruments import FUNCTIONS, MeasurementSettings
from dmm_monitor.session_data import Sample


class FixtureLink(Link):
    """Provide deterministic worker events without loading VISA or opening a device."""

    def run(self):
        model = self.selection["model"]
        ports = {"VOLT:DC": [101, 102], "RES": [201]} if model == "34970A" else {}
        self.events.put(("connected", (f"TEST,{model},isolated,A", model, ports, {})))
        while not self.closing.is_set():
            config = self.requests.get()
            if config is None or self.closing.is_set():
                break
            function = config["function"]
            nominal_range = config["range_value"] or 10
            channels = config.get("channels") or [None]
            actual = {
                channel: MeasurementSettings(
                    function, nominal_range, config.get("nplc"), config.get("autozero"), channel=channel
                )
                for channel in channels
            }
            sid = uuid4().hex
            self.events.put(("started", (None, sid, actual, config)))
            count, held = 0, False
            while not self.cancel.is_set():
                if self.pause_requested.is_set() != held:
                    held = not held
                    self.events.put(("acquisition_hold", held))
                if not held:
                    channel = channels[count % len(channels)]
                    unit = FUNCTIONS[function].unit
                    value = 0.012345 if unit == "V" else 1234.5
                    row = Sample(
                        None,
                        value,
                        model,
                        function,
                        f"{nominal_range:g} {unit}",
                        unit,
                        str(channel or ""),
                        sid,
                        instrument_time=count * 0.02,
                        nplc=config["nplc"],
                    )
                    self.events.put(("samples", [row]))
                    count += 1
                    if config["count"] and count >= config["count"]:
                        break
                self.cancel.wait(0.02)
            self.events.put(("stopped", None))
        self.events.put(("disconnected", None))


class EngineGuiTests(GuiTestCase):
    link_factory = FixtureLink

    def state(self):
        return self.request("GET", "/v1/status")

    def command(self, name, **data):
        if name != "connect":
            data["session_id"] = self.state()["session_id"]
        return self.request("POST", "/v1/" + name, data)

    def edit_control(self, window, item, text):
        button = window.rack.control_widget(item)
        self.assertTrue(button.isEnabled())
        button.click()
        choices = {b.text(): b for b in window.panel._choice_menu.actions()}
        self.assertIn(text, choices)
        choices[text].trigger()
        window.panel.close_choices()

    def test_desktop_edits_offline_automation_changes_live_parameters_and_hold(self):
        window = self.open_monitor()
        self.assertEqual(window.phase, "offline")
        # A user can select the next softkey before Qt processes another refresh.
        self.edit_control(window, "range", "100 mV")
        self.edit_control(window, "nplc", "100 PLC")
        self.wait_for(lambda: window.current["nplc"] == 100, "100 PLC setting")
        self.assertEqual(self.state()["config"]["range_value"], 0.1)
        self.assertEqual(window.current["range_value"], 0.1)
        window.apply_configuration(dict(window.current, record_csv=False))
        self.wait_for(lambda: not self.state()["config"]["record_csv"], "disabled recording")
        window.connect_selection({"model": "34410A", "resource": "SIM::DMM"})
        self.wait_for(lambda: window.phase == "running" and len(window.session.samples) >= 3, "live readings")
        self.assertEqual(window.actual[""]["range_value"], 0.1)
        self.assertEqual(window.panel._unit.text(), "mV")
        self.assertEqual(window.panel._reading.text(), "012.345 000")
        self.assertTrue(window.panel._plot.has_measurements)
        first_sid = window.engine_session
        self.command("measure", range_value=10, nplc=10)
        self.wait_for(
            lambda: (
                window.engine_session != first_sid
                and window.phase == "running"
                and window.panel._unit.text() == "V"
            ),
            "new series and 10 V range from automation",
        )
        self.assertEqual(window.actual[""]["nplc"], 10)
        self.assertEqual(sum(d.isdigit() for d in window.panel._reading.text()), 9)
        previous_sid = window.engine_session
        self.edit_control(window, "range", "1 V")
        self.assertFalse(window.rack.control_widget("nplc").isEnabled())
        self.wait_for(
            lambda: (
                window.engine_session != previous_sid
                and window.phase == "running"
                and window.rack.control_widget("nplc").isEnabled()
            ),
            "confirmed live reconfiguration",
        )
        self.command("hold", enabled=True)
        self.wait_for(lambda: window.held, "hold acknowledgement")
        window.handle("hold")
        self.wait_for(lambda: not window.held and not self.state()["pause_requested"], "resume from GUI")
        window.stop()
        self.wait_for(lambda: window.phase == "ready", "stop")
        window.disconnect_instrument()
        self.wait_for(lambda: window.phase == "offline", "disconnect")

    def test_attach_close_and_reattach_to_continuous_acquisition(self):
        config = dict(self.state()["config"], range_value=0.1, count=0, nplc=10, record_csv=False)
        self.command("settings", model="34410A", config=config)
        self.command("connect", model="34410A", resource="SIM::DMM")
        self.wait_for(lambda: self.state()["total"] >= 4, "acquisition before opening a window")
        original = self.state()
        window = self.open_monitor()
        self.wait_for(lambda: len(window.session.samples) >= original["total"], "existing session data")
        self.assertEqual(window.actual, original["actual"])
        self.assertEqual(window.series.session_id, original["session_id"])
        self.assertEqual(window.panel._reading.text(), "012.345 000")
        window.close()
        self.assertFalse(window.timer.isActive())
        after = self.state()["total"]
        self.wait_for(lambda: self.state()["total"] >= after + 4, "acquisition to continue without a window")
        resumed = self.open_monitor()
        self.wait_for(lambda: len(resumed.session.samples) >= after + 4, "replayed and new samples")
        self.assertEqual(resumed.session.session_id, original["session_id"])
        self.assertEqual(resumed.phase, "running")
        self.assertEqual(resumed.session.samples[0].instrument_time, 0)
        self.assertEqual(resumed.panel._unit.text(), "mV")
        self.assertEqual(resumed.session.latest_key, resumed.series)

    def test_external_change_during_modal_edit_is_preserved(self):
        from PySide6.QtWidgets import QApplication

        from dmm_monitor.dialogs import MeasurementDialog

        window = self.open_monitor()
        errors = []

        def while_editing():
            dialog = QApplication.activeModalWidget()
            try:
                self.assertIsInstance(dialog, MeasurementDialog)
                dialog.range.setCurrentIndex(dialog.range.findData(0.1))
                config = dict(self.state()["config"], nplc=10)
                self.command("settings", model="34410A", config=config)
                self.wait_for(lambda: window.current["nplc"] == 10, "new configuration during a modal edit")
            except Exception as exc:  # noqa: BLE001 - re-raise Qt callback failures after the modal loop
                errors.append(exc)
            finally:
                if dialog:
                    dialog.accept()

        QTimer.singleShot(0, while_editing)
        window.configure()
        if errors:
            raise errors[0]
        self.wait_for(
            lambda: "changed while you were editing" in window.statusBar().currentMessage(),
            "a stale edit to receive a conflict",
        )
        current = self.state()["config"]
        self.assertEqual(current["nplc"], 10)
        self.assertIsNone(current["range_value"])
        self.assertIsNone(window.current["range_value"])
        self.edit_control(window, "range", "100 mV")
        self.wait_for(lambda: window.current["range_value"] == 0.1, "fresh edit after conflict")
        self.assertEqual(self.state()["config"]["nplc"], 10)

    def test_offline_model_selection_scanner_channel_and_bench_resistance(self):
        window = self.open_monitor()
        for model in ("34970A", "34401A"):
            with self.subTest(model=model):
                window.choose_instrument_model(model)
                self.wait_for(lambda model=model: window.model == model, "offline model selection")
                ports = {"RES": [201]} if model == "34970A" else None
                draft = window.measurements.restore(model, ports=ports, function="RES")
                self.command(
                    "settings", model=model, config={**draft, "range_value": 10000, "record_csv": False}
                )
                self.command("connect", model=model, resource="SIM::DMM")
                self.wait_for(
                    lambda model=model: (
                        window.phase == "running" and window.series and window.series.model == model
                    ),
                    "resistance readings",
                )
                self.assertEqual(window.series.unit, "Ω")
                self.assertEqual(window.panel._unit.text(), "kΩ")
                self.assertEqual(sum(c.isdigit() for c in window.panel._reading.text()), 9)
                self.assertEqual(window.series.channel, "201" if model == "34970A" else "")
                self.assertEqual(not window.panel.controls["channel"][2], model != "34970A")
                self.command("disconnect")
                self.wait_for(lambda: window.phase == "offline", "disconnected model")


if __name__ == "__main__":
    unittest.main()

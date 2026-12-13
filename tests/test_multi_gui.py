"""Control multiple instruments through a shared in-process hub."""

import math
import time
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from queue import Queue
from unittest.mock import patch

from gui_harness import GuiTestCase
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QSignalSpy, QTest
from test_engine_gui import FixtureLink


class DeviceEvents(Queue):
    def __init__(self, selection):
        super().__init__()
        self.tag = selection["resource"].split("::")[-1]
        self.start_time = 0.0

    def put(self, item, *args, **kwargs):
        event, data = item
        if event == "connected":
            _, model, ports, initial = data
            data = (f"TEST,{model},SERIAL-{self.tag},A", model, ports, initial)
        elif event == "started":
            self.start_time = time.time()
        elif event == "samples":
            rows = []
            for sample in data:
                elapsed = sample.instrument_time
                stamp = datetime.fromtimestamp(self.start_time + elapsed, UTC)
                base = 0.012345 if self.tag == "A" else 0.034567
                value = base + 1e-8 * math.sin(elapsed * 20) if sample.unit == "V" else 1234.5
                rows.append(replace(sample, timestamp=stamp, elapsed_s=elapsed, value=value))
            data = rows
        super().put((event, data), *args, **kwargs)


class TimedLink(FixtureLink):
    def __init__(self, selection, directory):
        super().__init__(selection, directory)
        self.events = DeviceEvents(selection)


class MultiDeviceGuiTests(GuiTestCase):
    link_factory = TimedLink

    def setUp(self):
        super().setUp()
        self.window = self.open_monitor()

    def write(self, key, route, **data):
        if route != "connect":
            data["session_id"] = self.status(key)["session_id"]
        return self.request("POST", f"/v1/devices/{key}/{route}", data)

    def prepare(self, key, port):
        config = dict(self.status(key)["config"], range_value=0.1, nplc=10, count=0, record_csv=False)
        self.write(key, "settings", model="34410A", config=config)
        self.write(key, "connect", model="34410A", resource=port)

    def test_gui_adds_two_real_rows_without_an_empty_default_row(self):
        window = self.window
        from dmm_monitor.panel_controls import DEVICE_COLORS

        window.add_selection({"model": "34410A", "resource": "SIM::A"})
        self.wait_for(
            lambda: (
                window.active_id != "main" and window.phase == "running" and len(window.session.samples) > 0
            ),
            "added instrument to connect",
        )
        first = window.active_id
        self.assertEqual(list(window.rack.cards), [first])
        self.assertEqual(window.rack.cards[first].item.color, DEVICE_COLORS[0])
        window.add_selection({"model": "34410A", "resource": "SIM::B"})
        self.wait_for(
            lambda: (
                window.active_id not in ("main", first)
                and window.phase == "running"
                and len(window.session.samples) > 0
            ),
            "second GUI addition",
        )
        second = window.active_id
        self.assertEqual(list(window.rack.cards), [first, second])
        self.assertEqual(window.rack.cards[second].item.color, DEVICE_COLORS[1])
        self.assertEqual(self.status("main")["phase"], "offline")
        self.assertEqual(self.status(first)["phase"], "running")
        window.select_device(first)
        self.write(first, "disconnect")
        self.wait_for(lambda: window.phase == "offline", "disconnected row")
        self.assertEqual(window.rack.cards[first].item.phase, "offline")
        self.write(first, "remove")
        self.wait_for(lambda: list(window.rack.cards) == [second], "removal of the first row")
        self.assertEqual(window.rack.cards[second].item.color, DEVICE_COLORS[1])

    def test_connection_dialog_filters_registered_addresses_and_aliases(self):
        from dmm_monitor.dialogs import ConnectionDialog

        dialog = ConnectionDialog(["COM6", "ASRL6::INSTR", "USB0::TEST::INSTR"], in_use=["COM6"])
        self.addCleanup(dialog.close)
        self.assertEqual(dialog.resource.count(), 1)
        self.assertEqual(dialog.resource.currentText(), "USB0::TEST::INSTR")
        dialog.resource.setCurrentText("asrl6::instr")
        self.assertFalse(dialog.connect_button.isEnabled())
        self.assertIn("already assigned", dialog.status.text())

    def test_hub_shutdown_with_idle_primary_preserves_both_active_histories(self):
        window = self.window
        for key in ("first", "second"):
            self.request("POST", "/v1/devices", {"id": key, "model": "34410A", "resource": "SIM::" + key})
            self.prepare(key, "SIM::" + key)
        self.wait_for(
            lambda: all(
                key in window.devices and len(window.devices[key].session.samples) >= 3
                for key in ("first", "second")
            ),
            "two synchronized histories",
        )
        for key in ("first", "second"):
            self.write(key, "hold", enabled=True)
        self.wait_for(lambda: all(self.status(key)["held"] for key in ("first", "second")), "both holds")
        observed = {key: self.status(key) for key in ("first", "second")}
        # Leave exactly one last conversion in each worker queue, with no Qt
        # event processing between enqueueing the readings and requesting exit.
        for key in observed:
            node = self.hub.devices[key]
            last = node.session.samples[-1]
            tail = replace(last, instrument_time=last.instrument_time + 0.02)
            node.link.events.put(("samples", [tail]))
        completed = QSignalSpy(self.hub.shutdown_complete)
        self.hub.close()
        self.wait_for(lambda: completed.count() == 1, "all acquisition workers to release their instruments")
        self.assertTrue(
            all(node.phase == "offline" and node.link is None for node in self.hub.devices.values())
        )
        self.wait_for(
            lambda: all(
                window.devices[key].phase == "offline"
                and len(window.devices[key].session.samples) == self.status(key)["total"]
                for key in observed
            ),
            "both instruments to publish their final readings",
        )
        for key, before in observed.items():
            view = window.devices[key]
            self.assertEqual(view.session.session_id, before["session_id"])
            self.assertEqual(len(view.session.samples), before["total"] + 1)
            times = [r.time_seconds for r in view.session.samples]
            self.assertEqual(times, sorted(set(times)))

    def test_select_control_and_remove_only_one_of_two_live_meters(self):
        window, panel = self.window, self.window.panel
        self.prepare("main", "SIM::A")
        self.wait_for(lambda: window.phase == "running" and len(window.session.samples) >= 5, "first series")
        original = self.status("main")
        self.request("POST", "/v1/devices", {"id": "second", "model": "34410A", "resource": "SIM::B"})
        self.prepare("second", "SIM::B")
        # A worker can append a batch before the next Qt refresh paints the cards.
        self.wait_for(
            lambda: (
                "second" in window.devices
                and len(window.devices["second"].session.samples) >= 5
                and all(
                    key in window.rack.cards and window.rack.cards[key].item.reading.strip()
                    for key in ("main", "second")
                )
            ),
            "independent second series and readings on both instrument cards",
        )
        self.assertEqual(window.active_id, "main")
        self.assertIsNot(window.devices["main"].session, window.devices["second"].session)
        second = self.status("second")
        self.assertNotEqual(second["session_id"], original["session_id"])
        self.assertNotEqual(window.rack.cards["main"].item.color, window.rack.cards["second"].item.color)
        self.assertIn("A", window.rack.cards["main"].item.resource)
        self.assertIn("B", window.rack.cards["second"].item.resource)
        self.assertAlmostEqual(
            float(window.rack.cards["main"].item.reading.replace(" ", "")), 12.345, places=3
        )
        self.assertAlmostEqual(
            float(window.rack.cards["second"].item.reading.replace(" ", "")), 34.567, places=3
        )
        self.wait_for(
            lambda: len(panel.workspace.selected) == 2 and all(t.points for t in panel.workspace.selected),
            "both signals in the overview",
        )
        window.set_chart("shared")
        self.wait_for(
            lambda: len(panel._plot.traces) == 1 and panel._plot.traces[0].points, "both chart traces"
        )
        plotted, _, _ = panel._plot._visible_traces()
        self.assertGreater(plotted[1][1][0][0], plotted[0][1][0][0])
        with patch("dmm_monitor.frontpanel.QColorDialog.getColor", return_value=QColor("#f46cb2")):
            window.rack.cards["second"].swatch.click()
        self.wait_for(lambda: panel._plot.traces[0].color.name() == "#f46cb2", "secondary color on the chart")
        window.set_chart("histogram")
        self.wait_for(
            lambda: panel._plot.mode == "hist" and bool(panel._plot.traces[0].points), "two live histograms"
        )
        window.set_chart("spectrum")
        self.wait_for(
            lambda: (
                panel._plot.mode == "spectrum"
                and panel._plot.spectrum
                and panel._plot.spectrum.frequencies
                and panel._plot.traces
                and panel._plot.traces[0].spectrum
                and panel._plot.traces[0].spectrum.frequencies
            ),
            "independent measured spectra for both devices",
        )
        window.set_chart("shared")

        QTest.mouseClick(window.rack.cards["second"].heading, Qt.MouseButton.LeftButton)
        self.wait_for(
            lambda: window.active_id == "second" and panel._active_id == "second", "selection from row"
        )
        window.rack.control_widget("nplc").click()
        sheet = panel._choice_menu
        choices = {b.text(): b for b in sheet.actions()}
        choices["100 PLC"].trigger()
        sheet.close()
        self.wait_for(
            lambda: (
                self.status("second")["phase"] == "running"
                and self.status("second")["actual"].get("", {}).get("nplc") == 100
            ),
            "selected meter to reconfigure",
        )
        main = self.status("main")
        self.assertEqual(main["session_id"], original["session_id"])
        self.assertEqual(main["actual"][""]["nplc"], 10)
        self.assertGreater(main["total"], original["total"])
        self.assertNotEqual(self.status("second")["session_id"], second["session_id"])

        draft = window.devices["second"].measurements.restore("34410A", function="RES")
        self.write(
            "second", "settings", model="34410A", config={**draft, "range_value": 10000, "record_csv": False}
        )
        self.wait_for(
            lambda: window.rack.cards["second"].item.unit == "kΩ" and panel._axis_note.isVisible(),
            "mixed-unit readings with an explanation on the chart",
        )
        self.assertEqual(window.rack.cards["main"].item.unit, "mV")
        self.assertFalse(panel._plot.traces)
        self.assertIn("different unit", panel._axis_note.text())

        self.write("second", "disconnect")
        self.wait_for(lambda: self.status("second")["phase"] == "offline", "secondary disconnect")
        self.write("second", "remove")
        self.wait_for(
            lambda: (
                window.active_id == "main"
                and tuple(window.rack.cards) == ("main",)
                and "second" not in window.devices
            ),
            "removed secondary device and restored selection",
        )
        self.assertEqual(self.status("main")["session_id"], original["session_id"])
        self.assertEqual(window.phase, "running")
        self.assertFalse(panel._plot.traces)


if __name__ == "__main__":
    unittest.main()

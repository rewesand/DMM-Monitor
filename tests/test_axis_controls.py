"""Verify the actual dropdowns, source selection, time-matched readings and CSV export."""

import csv
from unittest.mock import patch

from gui_harness import MeterGuiTestCase
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog


class AxisControlTests(MeterGuiTestCase):
    def setUp(self):
        super().setUp()
        self.window = self.open_monitor()
        self.panel = self.window.panel
        self.plot = self.panel.xy
        self.assertEqual(self.window.chart, "chart")
        self.assertEqual(self.window.dockWidgetArea(self.window.rack), Qt.DockWidgetArea.RightDockWidgetArea)

    def choose(self, key, prefix):
        self.panel._tiles[key].click()
        menu = self.panel._choice_menu
        item = next(a for a in menu.actions() if not a.isSeparator() and a.text().startswith(prefix))
        item.trigger()
        menu.close()
        self.window.tick()

    def start_xy(self):
        x = self.add_meter("RT-1", "34410A", function="TEMP", extra={"temperature_sensor": "PT100"})
        y = self.add_meter("RT-1", "34401A", function="RES", range_value=1000)
        self.choose("type", "X–Y")
        self.assertEqual(self.window.axes, {"x": x, "y": (y,)})
        self.wait_for(lambda: len(self.plot.pairs) >= 4, "paired temperature and resistance")
        self.assertTrue(self.plot.isVisible())
        self.assertFalse(self.panel._plot.isVisible())
        self.assertEqual(self.plot.result.x_axis.unit, "°C")
        self.assertEqual(self.plot.result.y_axis.unit, "Ω")
        self.assertTrue(all(abs(p.y - (100 + 0.385 * p.x)) < 0.24 for p in self.plot.pairs))
        self.assertFalse(any(view.source for view in self.window.devices.values()))
        return x, y

    def test_select_axes_without_changing_live_series_and_export(self):
        temp, res = self.start_xy()
        self.panel.fit_button.click()
        self.assertTrue(self.plot.fit_enabled)
        self.wait_for(lambda: self.plot.fit is not None, "linear fit to paired readings")
        before = {k: self.status(k)["session_id"] for k in (temp, res)}
        self.window.rack.cards[temp].heading.click()
        self.assertEqual(self.window.active_id, temp)
        self.assertEqual(self.window.axes, {"x": temp, "y": (res,)})
        self.panel._buttons["swap"].click()
        self.assertEqual(self.plot.result.x_axis.unit, "Ω")
        self.assertEqual(self.plot.result.y_axis.unit, "°C")
        self.choose("x", "34410A")
        self.assertEqual(self.window.axes, {"x": temp, "y": (res,)})
        self.choose("tolerance", "50 ms")
        self.assertEqual(self.plot.tolerance, 0.05)
        target = self.root / "pairs.csv"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(target), "CSV")):
            self.panel._buttons["save_xy"].click()
        with target.open(encoding="utf-8-sig") as f:
            saved = list(csv.DictReader(f))
        self.assertGreaterEqual(len(saved), 4)
        self.assertTrue(all(abs(float(row["y_minus_x_s"])) <= 0.05 for row in saved))
        self.choose("type", "Chart")
        self.assertFalse(self.plot.isVisible())
        self.assertTrue(self.panel.workspace.isVisible())
        self.assertEqual({trace.unit for trace in self.panel.workspace.selected}, {"°C", "Ω"})
        self.assertFalse(self.panel._axis_note.isVisible())
        self.choose("type", "Shared Y")
        self.assertTrue(self.panel._plot.isVisible())
        self.assertTrue(self.panel._axis_note.isVisible())
        self.choose("type", "X–Y")
        self.assertEqual(self.window.axes, {"x": temp, "y": (res,)})
        self.assertEqual({k: self.status(k)["session_id"] for k in before}, before)

    def test_removal_waits_for_explicit_replacement_and_no_stale_points(self):
        temp, res = self.start_xy()
        other = self.add_meter(2, "34401A")
        self.assertEqual(self.window.axes, {"x": temp, "y": (res,)})
        self.window.select_device(res)
        self.window.disconnect_instrument()
        self.wait_for(lambda: self.window.phase == "offline", "release meter")
        self.window._edit_roster(res, self.window.engine_session, "remove")
        self.wait_for(lambda: res not in self.window.devices, "released device removed")
        self.assertEqual(self.window.axes["y"], ())
        self.assertFalse(self.plot.pairs)
        self.assertFalse(self.panel._buttons["save_xy"].isEnabled())
        self.choose("y", "34401A")
        self.assertEqual(self.window.axes, {"x": temp, "y": (other,)})
        self.wait_for(lambda: bool(self.plot.pairs), "replacement voltage versus temperature")
        self.assertEqual(self.plot.result.y_axis.unit, "V")

    def test_select_multiple_y_using_names_only_and_swap_one_trace(self):
        x, y = self.start_xy()
        z = self.add_meter(2, "34401A")
        before = {k: self.status(k)["session_id"] for k in (x, y, z)}
        self.panel._tiles["y"].click()
        menu = self.panel._choice_menu
        self.qt.processEvents()
        actions = {a.text(): a for a in menu.actions() if a.isCheckable()}
        self.assertEqual(list(actions), ["34410A   ·   X", "34401A", "34401A #2"])
        self.assertFalse(actions["34410A   ·   X"].isEnabled())
        self.assertTrue(actions["34401A"].isChecked())
        point = menu.actionGeometry(actions["34401A #2"]).center()
        QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=point)
        self.assertEqual(self.window.axes, {"x": x, "y": (y, z)})
        self.assertTrue(menu.isVisible())
        self.assertIn("34401A #2", self.panel._tiles["y"].toolTip())
        menu.setActiveAction(actions["34401A"])
        QTest.keyClick(menu, Qt.Key.Key_Space)
        self.assertEqual(self.window.axes["y"], (z,))
        QTest.keyClick(menu, Qt.Key.Key_Return)
        self.assertEqual(self.window.axes["y"], (z, y))
        QTest.keyClick(menu, Qt.Key.Key_Escape)
        self.assertFalse(menu.isVisible())
        self.panel._buttons["swap"].click()
        swap = self.panel._choice_menu
        next(a for a in swap.actions() if a.text() == "34401A").trigger()
        swap.close()
        self.assertEqual(self.window.axes, {"x": y, "y": (z, x)})
        self.window._edit_roster(x, before[x], "rename", label="Thermometer")
        self.window.select_device(x)
        self.assertIn("Thermometer", self.panel._tiles["y"].toolTip())
        self.assertEqual(self.window.axes, {"x": y, "y": (z, x)})
        self.assertEqual({k: self.status(k)["session_id"] for k in before}, before)

    def test_multi_series_export_uses_names_modes_units_and_keeps_other_curves_on_removal(self):
        self.start_xy()
        self.add_meter("RT-1-B", "34401A", function="RES", range_value=1000)
        self.add_meter("RT-1-V", "34410A", function="VOLT:DC", range_value=1)
        self.choose("y", "34401A #2")
        self.choose("y", "34410A #2")
        self.wait_for(
            lambda: len(self.plot.results) == 3 and all(len(r.pairs) >= 3 for r in self.plot.results),
            "three X–Y curves",
        )
        self.assertEqual([r.y_axis.base_unit for r in self.plot.results], ["Ω", "Ω", "V"])
        self.assertTrue(all(r.x_axis.unit == "°C" for r in self.plot.results))
        self.assertFalse(any(view.source for view in self.window.devices.values()))
        target = self.root / "all.csv"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(target), "CSV")):
            self.panel._buttons["save_xy"].click()
        with target.open(encoding="utf-8-sig") as f:
            saved = list(csv.DictReader(f))
        self.assertEqual({row["x_label"] for row in saved}, {"34410A"})
        self.assertEqual(
            {(row["y_label"], row["y_mode"]) for row in saved},
            {("34401A", "RES"), ("34401A #2", "RES"), ("34410A #2", "VOLT:DC")},
        )
        first, second, third = self.window.axes["y"]
        self.window.select_device(first)
        self.window.disconnect_instrument()
        self.wait_for(lambda: self.window.phase == "offline", "release meter")
        self.window._edit_roster(first, self.window.engine_session, "remove")
        self.assertEqual(self.window.axes["y"], (second, third))
        self.assertEqual(len(self.plot.results), 2)

    def test_function_change_updates_axis_and_group_with_stable_names(self):
        x, y = self.start_xy()
        z = self.add_meter(2, "34401A")
        self.window._select_axis("y", z)
        self.assertEqual(self.plot.groups, ((0,), (1,)))
        original = {key: self.status(key)["session_id"] for key in (x, y)}
        names = self.panel._tiles["y"].value
        draft = self.window.measurements.restore("34401A", function="RES")
        self.window.apply_configuration({**draft, "range_value": 1000, "record_csv": False})
        self.wait_for(
            lambda: self.plot.groups == ((0, 1),) and all(r.pairs for r in self.plot.results),
            "reconfigured resistance on common scale",
        )
        self.assertTrue(all(r.y_axis.mode == "RES" for r in self.plot.results))
        self.assertEqual(self.panel._tiles["y"].value, names)
        self.assertEqual(self.window.axes, {"x": x, "y": (y, z)})
        self.assertEqual({key: self.status(key)["session_id"] for key in (x, y)}, original)

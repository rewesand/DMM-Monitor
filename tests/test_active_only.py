"""Active only follows card headings without changing either acquisition session."""

from gui_harness import MeterGuiTestCase
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest


class ActiveOnlyTests(MeterGuiTestCase):
    def click(self, button):
        self.qt.processEvents()
        self.assertTrue(button.isVisible() and button.isEnabled(), button.accessibleName())
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.qt.processEvents()

    def check_chart(self, device, expected, *, following):
        win = self.window
        rack, workspace = win.rack, win.panel.workspace
        bar = rack.signal_bar
        self.assertEqual(win.active_id, device)
        self.assertTrue(rack.cards[device].active)
        self.assertEqual(bar.presets["active"].isChecked(), following)
        self.assertEqual(bar.count.text(), f"{len(expected)} of {len(self.keys)}")
        self.assertEqual([t.key for t in workspace.selected], expected)
        if workspace.mode == "overview":
            self.assertEqual(list(workspace.overview.tiles), expected)
        else:
            self.assertEqual([t.key for t in workspace.canvas.traces], expected)
        for key in self.keys:
            self.assertEqual(rack.cards[key[0]].signal_buttons[key].isChecked(), key in expected, key)

        # A visible average guide must move to the new input, including a change of units.
        table = win.panel.overview_stats
        self.assertEqual(table.active, "average")
        self.assertTrue(table.cells["average"].isChecked())
        self.assertEqual(table.cells["average"].unit.text(), "V" if device == self.meter else "°C")
        active = device, win.visible_series.channel
        guides = [t.key for t in win.board.traces.values() if t.guide is not None]
        self.assertEqual(guides, [active] if active in expected else [])

    def test_active_only_follows_card_clicks_until_a_manual_or_preset_selection(self):
        win = self.window = self.open_monitor()
        win.resize(1400, 960)
        self.meter = self.add_meter(1, "34410A")
        channels = list(range(101, 112))
        scanner = self.add_meter(
            2, "34970A", function="TEMP", channels=channels, extra={"temperature_sensor": "NTC 10000"}
        )
        volts = [(self.meter, "")]
        temperatures = [(scanner, str(channel)) for channel in channels]
        self.keys = volts + temperatures
        rack, panel = win.rack, win.panel
        presets = rack.signal_bar.presets
        self.click(panel.layout_buttons["overview"])
        self.wait_for(
            lambda: all(key in win.board.traces and win.board.traces[key].points for key in self.keys),
            "readings on the meter and every scanner input",
        )
        before = {key: self.status(key) for key in (self.meter, scanner)}
        self.click(panel.overview_stats.cells["average"])
        self.click(presets["active"])
        for mode in ("overview", "lanes", "overlay"):
            self.click(panel.layout_buttons[mode])
            self.assertEqual(panel.workspace.mode, mode)
            self.check_chart(scanner, temperatures, following=True)
            self.click(rack.cards[self.meter].heading)
            self.check_chart(self.meter, volts, following=True)
            self.click(rack.cards[scanner].heading)
            self.check_chart(scanner, temperatures, following=True)

        self.click(rack.cards[scanner].signal_buttons[temperatures[-1]])
        self.check_chart(scanner, temperatures[:-1], following=False)
        self.click(rack.cards[self.meter].heading)
        self.check_chart(self.meter, temperatures[:-1], following=False)

        self.click(presets["active"])
        self.check_chart(self.meter, volts, following=True)
        self.click(presets["first10"])
        self.check_chart(self.meter, self.keys[:10], following=False)
        self.click(rack.cards[scanner].heading)
        self.check_chart(scanner, self.keys[:10], following=False)
        self.click(presets["active"])
        self.check_chart(scanner, temperatures, following=True)
        self.click(presets["all"])
        self.click(rack.cards[self.meter].heading)
        self.check_chart(self.meter, self.keys, following=False)

        self.wait_for(
            lambda: all(self.status(key)["total"] > initial["total"] for key, initial in before.items()),
            "both instruments to keep sampling",
        )
        for key, initial in before.items():
            current = self.status(key)
            self.assertEqual(current["phase"], "running")
            for field in ("session_id", "session_config", "held", "pause_requested", "csv_path"):
                self.assertEqual(current[field], initial[field], (key, field))

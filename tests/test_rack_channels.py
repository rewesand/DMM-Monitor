"""Exercise the channel picker in isolation, without instruments or a running desktop."""

import os
import unittest
from dataclasses import dataclass, replace
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from dmm_monitor.instrument_dock import InstrumentDock, InstrumentItem


@dataclass(frozen=True)
class SignalView:
    key: tuple[str, str]
    label: str
    color: str
    selected: bool
    value: str = "24.850 °C"
    focused: bool = False


def meter(key, model):
    return InstrumentItem(
        key,
        key,
        model,
        "",
        "#65e9ce",
        "Live",
        "",
        "running",
        False,
        True,
        True,
        False,
        reading="24.850",
        unit="°C",
        has_data=True,
    )


class RackChannelsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.qt = QApplication.instance() or QApplication([])
        if not QFontDatabase.families() and "WINDIR" in os.environ:
            # The Windows offscreen plugin starts without the system fonts.
            fonts = Path(os.environ["WINDIR"], "Fonts")
            for name in ("bahnschrift.ttf", "segoeui.ttf"):
                QFontDatabase.addApplicationFont(str(fonts / name))

    def setUp(self):
        self.rack = InstrumentDock(None)
        self.addCleanup(self.rack.deleteLater)
        self.addCleanup(self.rack.close)
        self.rack.resize(320, 720)
        self.items = (meter("bench", "34410A"), meter("scan", "34970A"))
        self.signals = (SignalView(("bench", ""), "Room", "#65e9ce", True),) + tuple(
            SignalView(("scan", str(ch)), f"Sensor {ch}", "#facc15", ch <= 102) for ch in range(101, 121)
        )
        self.rack.refresh(self.items, "bench", online=True, detail="")
        self.rack.set_signals(self.signals, "overview")
        self.rack.show()
        self.qt.processEvents()
        self.bench, self.scan = self.rack.cards.values()

    def test_plot_buttons_are_independent_of_card_selection_and_measurement_settings(self):
        toggled, renamed, selected, actions = [], [], [], []
        self.rack.signal_toggled.connect(toggled.append)
        self.rack.channel_rename_requested.connect(renamed.append)
        self.rack.selected.connect(selected.append)
        self.rack.action.connect(actions.append)
        self.assertFalse(self.scan.expanded)
        key = ("scan", "117")
        channel = self.scan.signal_buttons[key]
        self.assertIn("Right-click", channel.toolTip())
        self.assertIn("Sensor 117", channel.accessibleName())
        QTest.mouseClick(channel, Qt.MouseButton.RightButton)
        self.assertEqual(renamed, [key])
        self.assertFalse(channel.isChecked())
        QTest.mouseClick(channel, Qt.MouseButton.LeftButton)
        self.assertTrue(channel.isChecked())
        checkbox = self.bench.inline_signal
        self.assertTrue(checkbox.isChecked())
        QTest.mouseClick(checkbox, Qt.MouseButton.RightButton)
        QTest.mouseClick(checkbox, Qt.MouseButton.LeftButton)
        self.assertFalse(checkbox.isChecked())
        self.assertEqual(toggled, [key, ("bench", "")])
        self.assertEqual(renamed, [key])
        self.assertEqual((actions, selected), ([], []))
        self.assertIs(self.rack.editor.parentWidget(), self.bench)
        self.assertTrue(self.bench.expanded)

    def test_summary_presets_and_chart_modes(self):
        presets, modes = [], []
        self.rack.signal_preset.connect(presets.append)
        self.rack.layout_requested.connect(modes.append)
        bar = self.rack.signal_bar
        self.assertEqual(bar.caption.text(), "On chart")
        self.assertEqual([b.text() for b in bar.presets.values()], ["All", "Active only", "First 10"])
        self.assertEqual(bar.count.text(), "3 of 21")
        self.assertEqual(bar.compare.text(), "Compare 3")
        for key in ("all", "active", "first10"):
            bar.presets[key].click()
        self.assertEqual(presets, ["all", "active", "first10"])
        bar.compare.click()
        for mode in ("lanes", "overlay"):
            self.rack.set_signals(self.signals, mode)
            self.assertEqual(bar.compare.text(), "Overview")
            bar.compare.click()
        self.assertEqual(modes, ["lanes", "overview", "overview"])
        self.rack.set_signals(tuple(replace(s, selected=False) for s in self.signals), "overview")
        self.assertFalse(bar.compare.isEnabled())
        self.rack.set_signals(self.signals[1:], "lanes")
        self.assertFalse(bar.presets["active"].isEnabled())
        self.assertIsNone(self.bench.inline_signal)
        self.rack.set_signals(self.signals, None)
        self.assertFalse(bar.isVisible())
        self.assertFalse(self.scan.signal_buttons)
        self.rack.set_signals((), "lanes")
        self.assertFalse(bar.isVisible())

    def test_narrow_dock_retains_grid_and_focus_as_readings_arrive(self):
        bar = self.rack.signal_bar
        self.assertEqual(self.rack.width(), 320)
        for button in (bar.compare, *bar.presets.values()):
            self.assertTrue(bar.rect().contains(button.geometry()))
            self.assertGreaterEqual(button.width(), button.fontMetrics().horizontalAdvance(button.text()))
        controls = dict(self.scan.signal_buttons)
        self.assertEqual(len(controls), 20)
        self.assertEqual(len({button.x() for button in controls.values()}), 5)
        self.assertEqual(len({button.y() for button in controls.values()}), 4)
        for button in controls.values():
            self.assertTrue(button.isVisible())
            self.assertTrue(button.parentWidget().rect().contains(button.geometry()))
        focused = controls[("scan", "102")]
        focused.setFocus()
        self.qt.processEvents()
        self.assertTrue(focused.hasFocus())
        for i in range(10):
            incoming = tuple(replace(s, value=f"{i} °C", focused=s.key == focused.key) for s in self.signals)
            self.rack.set_signals(incoming, "overview")
            self.qt.processEvents()
        self.assertEqual(controls, self.scan.signal_buttons)
        self.assertTrue(focused.hasFocus())
        self.assertIn("9 °C", focused.toolTip())
        self.rack.refresh(self.items, "scan", online=True, detail="")
        self.assertTrue(self.scan.expanded)
        self.assertIs(self.rack.editor.parentWidget(), self.scan)
        self.scan.heading.click()
        self.assertFalse(self.scan.expanded)
        self.assertTrue(focused.isVisible())

    def test_single_scanner_channel_moves_between_heading_and_grid(self):
        key = ("scan", "101")
        button = self.scan.signal_buttons[key]
        self.rack.set_signals(self.signals[:2], "lanes")
        self.qt.processEvents()
        self.assertIs(button, self.scan.inline_signal)
        self.assertEqual(button.text(), "101")
        self.assertTrue(self.scan.heading.rect().contains(button.geometry()))
        self.rack.set_signals(tuple(reversed(self.signals)), "overview")
        self.qt.processEvents()
        self.assertIsNone(self.scan.inline_signal)
        self.assertIs(button, self.scan.signal_buttons[key])
        self.assertGreater(button.y(), self.scan.signal_buttons[("scan", "120")].y())
        self.rack.refresh(self.items[:1], "bench", online=True, detail="")
        self.rack.set_signals(self.signals, "overview")
        self.assertEqual(self.rack.signal_bar.count.text(), "1 of 1")

"""Exercise meter cards and the channel picker without instruments or a running desktop."""

import os
import unittest
from dataclasses import dataclass, replace
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QAccessible, QFontDatabase, QFontMetrics
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from dmm_monitor.instrument_dock import InstrumentDock, InstrumentItem
from dmm_monitor.panel_controls import _font


@dataclass(frozen=True)
class SignalView:
    key: tuple[str, str]
    label: str
    color: str
    selected: bool
    value: str = "24.850 °C"
    focused: bool = False
    offline: bool = False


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

    def test_measurement_buttons_fit_and_stop_keeps_its_position_when_ready(self):
        bench, scan = self.items
        buttons = self.rack.buttons
        self.rack.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        for width in (320, 350, 385, 510, 590):
            with self.subTest(width=width):
                self.rack.resize(width, 1080)
                paused = replace(bench, paused=True, recording=True)
                self.rack.refresh((paused, scan), "bench", online=True, detail="")
                self.qt.processEvents()
                self.assertEqual(self.rack.width(), width)
                self.assertEqual(self.rack.scroll.horizontalScrollBar().maximum(), 0)
                right = -1
                for key, title in (
                    ("hold", "Resume"),
                    ("stop", "Stop"),
                    ("record", "Stop REC"),
                    ("more", ""),
                ):
                    button = buttons[key]
                    self.assertTrue(button.isVisible() and button.isEnabled(), key)
                    self.assertEqual(button.text(), title)
                    self.assertGreater(button.x(), right)
                    self.assertTrue(self.rack.editor.rect().contains(button.geometry()))
                    right = button.geometry().right()
                    if title:
                        # RackButton paints its own text after a 30-unit icon column.
                        scale = button.height() / 42
                        metrics = QFontMetrics(_font(round(20 * scale)))
                        self.assertLessEqual(
                            metrics.horizontalAdvance(title), button.width() - 2 - 30 * scale
                        )
                position = buttons["stop"].geometry()
                ready = replace(bench, phase="ready")
                self.rack.refresh((ready, scan), "bench", online=True, detail="")
                self.qt.processEvents()
                self.assertEqual(buttons["stop"].geometry(), position)
                self.assertFalse(buttons["stop"].isEnabled())
                self.assertTrue(buttons["start"].isVisible() and buttons["start"].isEnabled())
                self.assertFalse(buttons["hold"].isVisible())

    def test_stop_and_start_are_separate_commands_and_block_repeated_clicks(self):
        actions = []
        self.rack.action.connect(actions.append)
        stop, start, record = (self.rack.buttons[key] for key in ("stop", "start", "record"))
        menu = self.rack.actions["stop"]

        def show(**state):
            self.rack.refresh(
                (replace(self.items[0], **state), self.items[1]), "bench", online=True, detail=""
            )
            self.qt.processEvents()

        show(recording=True, paused=True)
        self.assertIn("measurements", stop.accessibleName())
        self.assertIn("connected", stop.toolTip())
        self.assertIn("CSV", record.accessibleName())
        self.assertIn("keep measuring", record.toolTip())
        QTest.mouseClick(record, Qt.MouseButton.LeftButton)
        QTest.mouseClick(stop, Qt.MouseButton.LeftButton)
        stop.click()
        self.assertFalse(menu.isEnabled())
        self.assertEqual(actions, ["record", "stop"])
        for state in ({"phase": "stopping"}, {"busy": True}, {"phase": "starting"}, {"phase": "connecting"}):
            show(**state)
            for button in (stop, start, record, self.rack.buttons["hold"], menu):
                self.assertFalse(button.isEnabled())
        show(phase="ready")
        stop.click()
        self.assertEqual(menu.text(), "Start")
        menu.trigger()
        start.click()
        self.assertEqual(actions, ["record", "stop", "start"])
        show()
        self.assertEqual(menu.text(), "Stop")
        menu.trigger()
        self.assertEqual(actions[-1], "stop")
        show(phase="offline")
        self.assertFalse(stop.isVisible() or start.isVisible() or menu.isVisible())
        self.assertTrue(self.rack.buttons["link"].isVisible())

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
        presets = []
        self.rack.signal_preset.connect(presets.append)
        bar = self.rack.signal_bar
        self.assertEqual(bar.caption.text(), "On chart")
        self.assertEqual(
            [b.text() for b in bar.findChildren(QPushButton)], ["All", "Active only", "First 10"]
        )
        self.assertEqual(bar.count.text(), "3 of 21")
        for key in ("all", "active", "first10"):
            bar.presets[key].click()
        self.assertEqual(presets, ["all", "active", "first10"])
        self.rack.set_signals(tuple(replace(s, selected=False) for s in self.signals), "overview")
        self.assertEqual(bar.count.text(), "0 of 21")
        self.assertTrue(bar.presets["active"].isEnabled())
        self.rack.set_signals(self.signals[1:], "lanes")
        self.assertFalse(bar.presets["active"].isEnabled())
        self.assertIsNone(self.bench.inline_signal)
        self.rack.set_signals(self.signals, None)
        self.assertFalse(bar.isVisible())
        self.assertFalse(self.scan.signal_buttons)
        self.rack.set_signals((), "lanes")
        self.assertFalse(bar.isVisible())

    def test_overview_excludes_disconnected_history_but_keeps_card_choices(self):
        bar = self.rack.signal_bar
        checkbox = self.bench.inline_signal
        buttons = dict(self.scan.signal_buttons)
        history = (replace(self.signals[0], offline=True), *self.signals[1:])
        self.rack.set_signals(history, "overview")
        self.assertEqual(bar.count.text(), "2 of 20")
        self.assertFalse(bar.presets["active"].isEnabled())
        self.assertIs(self.bench.inline_signal, checkbox)
        self.assertTrue(checkbox.isChecked())
        for mode in ("lanes", "overlay"):
            self.rack.set_signals(history, mode)
            self.assertEqual(bar.count.text(), "3 of 21")
            self.assertTrue(bar.presets["active"].isEnabled())
        self.rack.set_signals(tuple(replace(s, offline=True) for s in history), "overview")
        self.assertFalse(bar.isVisible())
        self.assertFalse(bar.presets["active"].isEnabled())
        self.assertEqual(buttons, self.scan.signal_buttons)
        self.rack.set_signals(self.signals, "overview")
        self.assertTrue(bar.isVisible())
        self.assertEqual(bar.count.text(), "3 of 21")
        self.assertTrue(bar.presets["active"].isEnabled())
        self.assertIs(self.bench.inline_signal, checkbox)
        self.assertEqual(
            [key for key, b in buttons.items() if b.isChecked()], [("scan", "101"), ("scan", "102")]
        )

    def test_active_only_stays_checked_and_follows_the_current_card(self):
        bar = self.rack.signal_bar
        active = bar.presets["active"]
        accessible = QAccessible.queryAccessibleInterface(active)
        presets, selected, changes = [], [], []
        self.rack.signal_preset.connect(presets.append)
        self.rack.selected.connect(selected.append)
        active.toggled.connect(changes.append)
        self.assertTrue(active.isCheckable())
        self.assertFalse(active.isChecked())
        self.assertIn("bench", active.toolTip())
        geometry = active.geometry()
        QTest.mouseClick(active, Qt.MouseButton.LeftButton)
        self.rack.set_signals(self.signals, "overview", follow_active=True)
        self.qt.processEvents()
        self.assertEqual(active.geometry(), geometry)
        self.assertTrue(accessible.state().checked)
        self.assertEqual(active.accessibleDescription(), active.toolTip())
        for text in ("bench", "All", "First 10", "checkbox"):
            self.assertIn(text, active.toolTip())

        QTest.keyClick(active, Qt.Key.Key_Space)
        self.assertTrue(active.isChecked())
        self.assertEqual(changes, [True])
        self.assertEqual(presets, ["active", "active"])
        self.assertEqual(selected, [])
        self.assertEqual(self.rack.active_id, "bench")

        # A new active card can leave both the signal count and availability unchanged.
        self.rack.refresh(self.items, "scan", online=True, detail="")
        self.rack.set_signals(self.signals, "overview", follow_active=True)
        self.assertIn("scan", active.accessibleDescription())
        self.assertNotIn("bench", active.toolTip())
        self.assertTrue(active.isChecked())
        self.rack.set_signals(self.signals, "overview", follow_active=False)
        self.assertFalse(accessible.state().checked)
        self.assertEqual(changes, [True, False])
        self.assertEqual(presets, ["active", "active"])

    def test_active_only_keeps_its_state_when_history_is_unavailable_in_overview(self):
        active = self.rack.signal_bar.presets["active"]
        history = (replace(self.signals[0], offline=True), *self.signals[1:])
        self.rack.set_signals(history, "overview", follow_active=True)
        self.assertTrue(active.isChecked())
        self.assertFalse(active.isEnabled())
        self.assertIn("No channels", active.toolTip())
        self.rack.set_signals(history, "lanes", follow_active=True)
        self.assertTrue(active.isEnabled())
        self.assertTrue(active.isChecked())
        self.assertNotIn("No channels", active.toolTip())
        self.rack.set_signals(history, "lanes")
        self.assertFalse(active.isChecked())

    def test_active_only_uses_available_signals_even_for_a_csv_on_an_offline_card(self):
        bar = self.rack.signal_bar
        items = (self.items[0], replace(self.items[1], phase="offline"))
        self.rack.refresh(items, "scan", online=True, detail="")
        history = tuple(replace(s, offline=True) for s in self.signals[1:])
        self.rack.set_signals((self.signals[0], *history), "overview")
        self.assertEqual(bar.count.text(), "1 of 1")
        self.assertFalse(bar.presets["active"].isEnabled())
        csv = replace(history[-1], offline=False)
        self.rack.set_signals((self.signals[0], *history[:-1], csv), "overview")
        self.assertEqual(bar.count.text(), "1 of 2")
        self.assertTrue(bar.presets["active"].isEnabled())

    def test_narrow_dock_retains_grid_and_focus_as_readings_arrive(self):
        bar = self.rack.signal_bar
        self.assertEqual(self.rack.width(), 320)
        for button in (bar.caption, bar.count, *bar.presets.values()):
            self.assertTrue(bar.rect().contains(button.geometry()))
            self.assertGreaterEqual(button.width(), button.fontMetrics().horizontalAdvance(button.text()))
            self.assertLessEqual(abs(button.geometry().center().y() - bar.count.geometry().center().y()), 1)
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

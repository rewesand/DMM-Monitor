"""Exercise the instrument dock with test meters and real acquisition workers."""

import unittest
from unittest.mock import patch

from gui_harness import MeterGuiTestCase
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QColorDialog


class InstrumentDockTests(MeterGuiTestCase):
    def setUp(self):
        super().setUp()
        self.open_window()

    def open_window(self):
        self.window = self.open_monitor()
        self.rack = self.window.rack
        self.wait_for(lambda: self.rack.buttons["add"].isEnabled(), "dock ready")

    def rows(self):
        return list(self.rack.cards)

    def click(self, name):
        button = self.rack.buttons.get(name)
        if button and button.isVisible():
            self.assertTrue(button.isEnabled(), name)
            button.click()
            return
        action = self.rack.actions[name]
        self.assertTrue(action.isVisible() and action.isEnabled(), name)
        action.trigger()

    def test_three_cards_share_one_persistent_editor_and_only_scanner_has_a_channel(self):
        self.assertEqual(self.rows(), [])
        self.assertTrue(self.rack.hint.isVisible())
        self.assertEqual(self.rack.count.text(), "0")
        self.assertEqual(self.window.dockWidgetArea(self.rack), Qt.DockWidgetArea.RightDockWidgetArea)
        self.assertTrue(self.rack.buttons["add"].isVisible())
        self.window.resize(1350, 760)
        self.window.resizeDocks([self.rack], [390], Qt.Orientation.Horizontal)
        first = self.add_meter(1)
        impedance = self.rack.control_widget("impedance")
        second = self.add_meter(1, "34401A")
        scanner = self.add_meter(1, "34970A")
        cards = dict(self.rack.cards)
        self.assertEqual(self.rows(), [first, second, scanner])
        self.assertEqual(self.rack.count.text(), "3")
        self.wait_for(
            lambda: all(c.item.reading and c.item.unit == "V" for c in cards.values()),
            "all three readings displayed",
        )
        self.assertEqual([k for k, c in cards.items() if c.expanded], [scanner])
        self.assertIs(self.rack.editor.parentWidget(), cards[scanner])
        channel = self.rack.control_widget("channel")
        self.assertTrue(channel.isVisible())
        self.assertEqual(channel.text(), "101")
        self.assertEqual(self.rack.scroll.verticalScrollBar().maximum(), 0)
        cards[first].heading.click()
        self.assertFalse(channel.isVisible())
        self.assertIs(self.rack.control_widget("impedance"), impedance)
        self.assertIs(self.rack.editor.parentWidget(), cards[first])
        impedance.setFocus()
        original_count = len(self.window.session.samples)
        self.wait_for(lambda: len(self.window.session.samples) > original_count + 3, "new measurements")
        self.assertIs(self.window.focusWidget(), impedance)
        self.assertEqual(self.rack.cards, cards)
        cards[first].heading.click()
        self.assertFalse(self.rack.editor.isVisible())
        cards[first].heading.click()
        self.assertTrue(self.rack.editor.isVisible())
        with patch.object(QColorDialog, "getColor", return_value=QColor("#fa47b2")):
            cards[second].swatch.click()
        self.wait_for(lambda: cards[second].swatch.color.name() == "#fa47b2", "trace swatch")
        self.assertEqual(self.window.active_id, first)

    def test_record_toggle_changes_only_the_selected_series(self):
        first, second = self.add_meter(1), self.add_meter(2)
        other = self.status(first)["session_id"]
        record = self.rack.buttons["record"]
        self.assertIn("new series", record.toolTip())
        self.click("record")
        self.wait_for(
            lambda: self.rack.cards[second].item.recording and len(self.window.session.samples) > 0,
            "recording enabled",
        )
        self.assertEqual(record.text(), "Stop REC")
        path = self.window.source
        self.assertTrue(path.is_file())
        self.click("record")
        self.wait_for(
            lambda: (
                self.window.phase == "running"
                and self.window.source is None
                and not self.rack.cards[second].item.recording
            ),
            "live monitoring without CSV",
        )
        self.assertEqual(record.text(), "Record")
        self.assertTrue(path.is_file())
        self.assertEqual(self.status(first)["session_id"], other)
        self.click("stop")
        self.wait_for(lambda: self.window.phase == "ready" and record.isEnabled(), "ready to record")
        self.click("record")
        self.wait_for(lambda: self.rack.cards[second].item.recording, "recording from ready")
        self.assertNotEqual(self.window.source, path)

    def test_scrolling_is_preserved_as_readings_arrive(self):
        self.window.resize(1150, 620)
        ids = [self.add_meter(i) for i in range(1, 7)]
        scroll = self.rack.scroll.verticalScrollBar()
        self.wait_for(lambda: scroll.value() > 0, "selection revealed after adding a meter")
        scroll.setValue(0)
        count = len(self.window.session.samples)
        self.wait_for(lambda: len(self.window.session.samples) > count + 5, "samples while scrolled up")
        self.assertEqual(scroll.value(), 0)
        self.rack.cards[ids[0]].heading.click()
        self.assertEqual(self.rack.active_id, ids[0])
        self.assertTrue(self.rack.cards[ids[0]].expanded)
        self.assertEqual(len(self.rack.cards), 6)

    def test_move_pause_reconfigure_and_remove_one_live_meter(self):
        from PySide6.QtWidgets import QInputDialog, QMessageBox

        first, second = self.add_meter(1), self.add_meter(2)
        self.assertEqual(self.rows(), [first, second])
        original, other = self.status(first), self.status(second)
        self.assertNotEqual(first, second)
        self.rack.cards[first].heading.click()
        self.assertEqual(self.window.active_id, first)
        self.assertFalse(self.rack.actions["remove"].isEnabled())
        with patch.object(QInputDialog, "getText", return_value=("Reference", True)) as prompt:
            self.click("rename")
            prompt.assert_called_once()
        self.wait_for(lambda: self.rack.cards[first].item.name == "Reference", "updated alias")
        self.click("down")
        self.wait_for(lambda: self.rows() == [second, first], "updated order")
        self.assertEqual(self.rack.active_id, self.rows()[1])
        self.assertEqual(self.window.active_id, first)
        self.assertEqual(self.rack.cards[first].item.title, "Reference")
        self.assertFalse(self.rack.actions["down"].isEnabled())

        self.click("hold")
        self.wait_for(lambda: self.window.held and self.rack.buttons["hold"].text() == "Resume", "pause")
        panel = self.window.panel
        self.rack.control_widget("nplc").click()
        choices = {action.text(): action for action in panel._choice_menu.actions()}
        choices["10 PLC"].trigger()
        panel.close_choices()
        self.wait_for(
            lambda: (
                self.window.phase == "running"
                and self.window.engine_session != original["session_id"]
                and self.window.held
                and self.rack.buttons["hold"].isEnabled()
            ),
            "paused replacement series",
        )
        paused = self.status(first)
        self.assertEqual(paused["actual"][""]["nplc"], 10)
        self.assertTrue(paused["held"] and paused["pause_requested"])
        self.assertEqual(paused["total"], 0)
        self.assertEqual(self.status(second)["session_id"], other["session_id"])
        self.click("hold")
        self.wait_for(
            lambda: not self.window.held and len(self.window.session.samples) > 0, "resumed readings"
        )
        self.assertEqual(self.status(first)["session_id"], paused["session_id"])

        self.click("stop")
        self.wait_for(
            lambda: self.window.phase == "ready" and self.rack.actions["stop"].text() == "Start", "stop"
        )
        self.click("start")
        self.wait_for(
            lambda: self.window.phase == "running" and self.window.engine_session != paused["session_id"],
            "new acquisition",
        )
        restarted = self.status(first)
        self.assertEqual(restarted["actual"][""]["nplc"], 10)
        self.click("link")
        self.wait_for(lambda: self.window.phase == "offline", "disconnect")
        self.assertEqual(self.rack.buttons["link"].text(), "Reconnect")
        self.click("link")
        self.wait_for(
            lambda: self.window.phase == "running" and len(self.window.session.samples) > 0, "reconnect"
        )
        reconnected = self.status(first)
        self.assertNotEqual(reconnected["session_id"], restarted["session_id"])
        self.assertEqual(reconnected["resource"], original["resource"])
        self.assertEqual(reconnected["actual"][""]["nplc"], 10)
        self.click("link")
        self.wait_for(lambda: self.window.phase == "offline", "final disconnect")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes) as confirm:
            self.click("remove")
            confirm.assert_called_once()
        self.wait_for(lambda: self.rows() == [second] and self.window.active_id == second, "remaining meter")
        self.assertNotIn(first, self.window.devices)
        devices = self.request("GET", "/v1/devices")["devices"]
        self.assertNotIn(first, {entry["id"] for entry in devices})
        live = self.status(second)
        self.assertEqual(live["session_id"], other["session_id"])
        self.assertEqual(live["actual"], other["actual"])
        self.assertEqual(live["phase"], "running")
        self.assertGreater(live["total"], other["total"])

    def test_reopening_window_restores_selected_meter_while_hub_keeps_measuring(self):
        first, second = self.add_meter(1), self.add_meter(2)
        sessions = {key: self.status(key)["session_id"] for key in (first, second)}
        self.click("close")
        self.assertTrue(self.rack.isHidden())
        self.window.close()
        self.open_window()
        self.wait_for(
            lambda: (
                self.rows() == [first, second]
                and self.window.active_id == second
                and all(len(self.window.devices[key].session.samples) for key in sessions)
            ),
            "original selection and both histories",
        )
        self.assertTrue(self.rack.isHidden())
        self.window.toggle_instruments()
        self.assertEqual(self.rack.active_id, self.rows()[1])
        for key, session_id in sessions.items():
            self.assertEqual(self.window.devices[key].engine_session, session_id)
            self.assertEqual(self.status(key)["phase"], "running")


if __name__ == "__main__":
    unittest.main()

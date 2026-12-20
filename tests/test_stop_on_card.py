"""Card controls stop just one acquisition while keeping its connection and history."""

from unittest.mock import patch

from gui_harness import MeterGuiTestCase
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest

from dmm_monitor.session_data import CsvRecorder, load_session


class StopOnCardTests(MeterGuiTestCase):
    def setUp(self):
        super().setUp()
        self.window = self.open_monitor()
        self.window.resize(1350, 760)
        self.target = self.add_meter(1, "34410A")
        self.other = self.add_meter(2, "34401A")
        self.rack = self.window.rack
        self.card = self.rack.cards[self.target]
        QTest.mouseClick(self.card.heading, Qt.MouseButton.LeftButton)
        self.wait_for(lambda: self.card.expanded and self.window.active_id == self.target, "active card")
        self.link = self.hub.devices[self.target].link
        self.other_before = self.status(self.other)
        self.actions = []
        self.rack.action.connect(self.actions.append)

    def click(self, name):
        button = self.rack.buttons[name]
        self.assertTrue(self.card.isAncestorOf(button))
        self.assertTrue(button.isVisible() and button.isEnabled(), name)
        self.actions.clear()
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.assertEqual(self.actions, [name])

    def stop_and_check_ready(self):
        history = self.window.session
        samples = list(history.samples)
        before = self.status(self.target)
        self.assertTrue(samples)
        self.click("stop")
        self.wait_for(
            lambda: self.window.phase == "ready" and self.card.item.state == "Ready",
            "stopped meter to remain connected and ready",
        )
        buttons = self.rack.buttons
        self.assertTrue(buttons["start"].isVisible() and buttons["start"].isEnabled())
        self.assertFalse(buttons["stop"].isVisible() and buttons["stop"].isEnabled())
        self.assertEqual(buttons["record"].text(), "Record")
        self.assertFalse(self.card.item.recording)
        self.assertIs(self.hub.devices[self.target].link, self.link)
        self.assertIs(self.window.session, history)
        # A final in-flight packet may arrive before the worker confirms Stop.
        self.assertEqual(history.samples[: len(samples)], samples)
        after = self.status(self.target)
        for field in ("session_id", "resource", "identity", "csv_path"):
            self.assertEqual(after[field], before[field], field)
        self.assertFalse(after["held"] or after["pause_requested"])
        self.assertIsNone(after["pending_config"])
        self.assertIsNone(after["last_error"])

        # A queued Stop may arrive after the card already offers Start.
        self.actions.clear()
        QTimer.singleShot(0, self.rack, lambda: self.rack.action.emit("stop"))
        self.wait_for(lambda: self.actions, "a late Stop to reach the controller")
        self.assertEqual(self.actions, ["stop"])
        self.assertEqual(self.status(self.target)["phase"], "ready")
        other_total = self.status(self.other)["total"]
        self.wait_for(lambda: self.status(self.other)["total"] > other_total, "other meter to keep measuring")
        still_ready = self.status(self.target)
        for field in ("phase", "session_id", "total", "csv_path"):
            self.assertEqual(still_ready[field], after[field], field)
        other = self.status(self.other)
        for field in ("session_id", "session_config", "phase", "held", "pause_requested", "csv_path"):
            self.assertEqual(other[field], self.other_before[field], field)

    def start_new_series(self, button, *, recording):
        previous = self.window.session
        self.click(button)
        self.wait_for(
            lambda: (
                self.window.phase == "running"
                and self.window.session is not previous
                and self.window.visible_series
                and self.card.item.recording == recording
            ),
            f"new series after {button}",
        )
        self.assertIs(self.hub.devices[self.target].link, self.link)
        self.assertNotEqual(self.window.session.session_id, previous.session_id)
        self.assertEqual(self.window.source is not None, recording)
        self.assertEqual(self.rack.buttons["record"].text(), "Stop REC" if recording else "Record")

    def test_pause_then_stop_keeps_readings_and_start_begins_an_unpaused_series(self):
        self.click("hold")
        self.wait_for(lambda: self.window.held and self.card.item.state == "Paused", "pause confirmed")
        self.assertEqual(self.rack.buttons["hold"].text(), "Resume")
        paused = self.status(self.target)
        self.assertTrue(paused["held"] and paused["pause_requested"])
        self.stop_and_check_ready()
        self.assertEqual(self.status(self.target)["total"], paused["total"])
        self.start_new_series("start", recording=False)
        resumed = self.status(self.target)
        self.assertFalse(resumed["held"] or resumed["pause_requested"])
        self.assertEqual(resumed["session_config"], paused["session_config"])
        self.assertEqual(self.rack.buttons["hold"].text(), "Pause")

    def test_stop_rec_keeps_measuring_but_stop_finalizes_the_recording_in_ready(self):
        closed = []

        class ObservedRecorder(CsvRecorder):
            def close(self):
                super().close()
                closed.append(self.path)

        with patch("dmm_monitor.acquisition.CsvRecorder", ObservedRecorder):
            self.start_new_series("record", recording=True)
            first = self.window.source
            self.start_new_series("record", recording=False)
            self.assertEqual(closed, [first])

            self.start_new_series("record", recording=True)
            path = self.window.source
            self.assertNotEqual(path, first)
            self.assertTrue(path.is_relative_to(self.root))
            self.stop_and_check_ready()
            self.assertEqual(closed, [first, path])
            saved = load_session(path)
            self.assertEqual(saved.session_id, self.window.session.session_id)
            self.assertEqual(list(saved.samples), list(self.window.session.samples))

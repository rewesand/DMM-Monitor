"""Loading recordings must not interrupt the desktop event loop or replace new data."""

import threading
from concurrent.futures import CancelledError
from unittest.mock import patch

from gui_harness import GuiTestCase
from PySide6.QtCore import QTimer
from test_engine_gui import FixtureLink

from dmm_monitor.engine_gui import EngineMonitor
from dmm_monitor.noise_band import BandNoise
from dmm_monitor.session_data import CsvRecorder, Sample, Session, load_session


class LargeArchiveTests(GuiTestCase):
    link_factory = FixtureLink

    def setUp(self):
        super().setUp()
        self.small = self.root / "small.csv"
        self.large = self.root / "large.csv"
        with CsvRecorder(self.small) as writer:
            writer.append(Sample(None, 1.0, "34410A", "VOLT:DC", "10", "V", elapsed_s=0.0))
        # A genuinely large file is used below for the full parser and noise tests.
        # Race tests replace only the read operation with a controllable wait.
        with self.large.open("wb") as stream:
            stream.truncate(1024 * 1024 + 1)
        self.message = self.enterContext(patch.object(EngineMonitor, "message"))

    def wait_for_reader(self, monitor):
        self.wait_for(lambda: monitor._archive_reader is None, "archive completion")

    def delayed_read(self, monitor, *, fail=False):
        started = threading.Event()
        release = threading.Event()

        def delayed(path, **kwargs):
            if path != self.large:
                return load_session(path)
            started.set()
            if not release.wait(5):
                raise TimeoutError("Timed out waiting for the test to release the file")
            if fail:
                raise ValueError("Obsolete CSV error")
            return load_session(self.small)

        self.enterContext(patch("dmm_monitor.archive_loader.load_session", side_effect=delayed))
        monitor.open_file(self.large)
        reader = monitor._archive_reader
        self.assertIsNotNone(reader)

        def finish():
            release.set()
            reader.join(3)
            self.assertFalse(reader.is_alive())
            self.qt.processEvents()

        self.addCleanup(finish)
        self.assertTrue(started.wait(1))
        self.assertIn(self.large.name, monitor.statusBar().currentMessage())
        return finish

    def test_large_csv_and_noise_run_off_gui_and_publish_together(self):
        self.large.unlink()
        count = 18_000
        expected = BandNoise(1, True)

        def samples():
            for i in range(count):
                value = 5.0 + (i % 11) * 1e-6
                expected.add(value, i * 0.04)
                yield Sample(
                    None,
                    value,
                    "34410A",
                    "VOLT:DC",
                    "10",
                    "V",
                    instrument_time=i * 0.04,
                    nplc=1,
                    autozero=True,
                )

        with CsvRecorder(self.large) as writer:
            writer.append_many(samples())
        self.assertGreater(self.large.stat().st_size, 1024 * 1024)
        monitor = self.open_monitor()
        monitor.open_file(self.small)
        previous = monitor.session
        self.assertEqual(monitor.source, self.small)
        self.assertEqual(len(previous.samples), 1)
        threads = set()
        original_add = BandNoise.add

        def observe_noise(band, *args):
            threads.add(threading.get_ident())
            original_add(band, *args)

        def observe_read(path, **kwargs):
            threads.add(threading.get_ident())
            return load_session(path, **kwargs)

        with (
            patch("dmm_monitor.archive_loader.load_session", observe_read),
            patch.object(BandNoise, "add", observe_noise),
        ):
            monitor.open_file(self.large)
            self.assertIs(monitor.session, previous)
            self.assertEqual(monitor.profile.value("lastFile"), str(self.small))
            self.wait_for_reader(monitor)
        self.message.assert_not_called()
        self.assertEqual(len(threads), 1)
        self.assertNotIn(threading.get_ident(), threads)
        self.assertEqual(monitor.source, self.large)
        self.assertEqual(len(monitor.session.samples), count)
        self.assertEqual(monitor.series, monitor.session.latest_key)
        self.assertEqual(monitor.profile.value("lastFile"), str(self.large))
        self.assertEqual(monitor.session.stats().count, count)
        self.assertTrue(expected.ready)
        self.assertEqual(monitor.band_noise[monitor.series].value, expected.value)

    def test_cancelled_csv_never_publishes_a_partial_session(self):
        cancelled = threading.Event()
        cancelled.set()
        with self.assertRaises(CancelledError):
            load_session(self.small, cancelled=cancelled)

    def test_event_loop_stays_active_and_small_file_supersedes_large_error(self):
        monitor = self.open_monitor()
        finish = self.delayed_read(monitor, fail=True)
        calls = []
        QTimer.singleShot(0, lambda: calls.append(monitor.source))
        self.wait_for(lambda: calls, "a timer during CSV loading")
        self.assertEqual(calls, [None])
        monitor.open_file(self.small)
        self.assertEqual(monitor.source, self.small)
        self.assertIsNone(monitor._archive_reader)
        finish()
        self.assertEqual(monitor.profile.value("lastFile"), str(self.small))
        self.message.assert_not_called()

    def test_new_large_request_overtakes_pending_read(self):
        monitor = self.open_monitor()
        finish = self.delayed_read(monitor)
        replacement = self.root / "replacement.csv"
        replacement.write_bytes(self.small.read_bytes() + b"\n" * 1024**2)
        monitor.open_file(replacement)
        self.wait_for_reader(monitor)
        self.assertEqual(monitor.source, replacement)
        finish()
        self.assertEqual(monitor.source, replacement)
        self.assertEqual(monitor.profile.value("lastFile"), str(replacement))
        self.message.assert_not_called()

    def test_card_change_and_return_discards_old_result(self):
        monitor = self.open_monitor()
        monitor.open_file(self.small)
        original = monitor.session
        self.request("POST", "/v1/devices", {"id": "second", "model": "34401A"})
        monitor.tick()
        finish = self.delayed_read(monitor)
        monitor.select_device("second")
        monitor.select_device("main")
        finish()
        self.wait_for_reader(monitor)
        self.assertIs(monitor.session, original)
        self.assertIsNone(monitor.devices["second"].source)
        self.message.assert_not_called()

    def test_new_hub_session_beats_pending_archive_even_before_desktop_refresh(self):
        monitor = self.open_monitor()
        initial = monitor.session
        finish = self.delayed_read(monitor)
        monitor.timer.stop()
        self.hub.devices["main"].session = Session()
        finish()
        self.wait_for_reader(monitor)
        self.assertIs(monitor.session, initial)
        self.assertIsNone(monitor.source)
        self.message.assert_not_called()

    def test_connect_during_load_keeps_live_readings(self):
        monitor = self.open_monitor()
        finish = self.delayed_read(monitor)
        monitor.connect_selection({"model": "34410A", "resource": "SIM::TEST"})
        self.wait_for(lambda: monitor.is_live_series and monitor.visible_series, "new instrument series")
        finish()
        self.wait_for_reader(monitor)
        self.assertIs(monitor.session, self.hub.devices["main"].session)
        self.assertNotEqual(monitor.source, self.large)
        self.message.assert_not_called()

    def test_startup_archive_uses_original_primary_row_with_another_device(self):
        self.request("POST", "/v1/devices", {"id": "second", "model": "34401A"})
        with patch("dmm_monitor.archive_loader.load_session", return_value=load_session(self.small)):
            monitor = EngineMonitor(self.large, self.settings, hub=self.hub)
            self.addCleanup(monitor.close)
            monitor.show()
            self.wait_for_reader(monitor)
        self.assertEqual(monitor.active_id, "main")
        self.assertEqual(monitor.source, self.large)
        self.assertIsNone(monitor.devices["second"].source)
        self.message.assert_not_called()

    def test_dispose_and_close_ignore_late_errors(self):
        for action in ("close", "dispose"):
            with self.subTest(action=action):
                monitor = self.open_monitor()
                finish = self.delayed_read(monitor, fail=True)
                getattr(monitor, action)()
                finish()
                self.wait_for_reader(monitor)
                self.assertIsNone(monitor.source)
                self.message.assert_not_called()

    def test_parse_or_noise_error_preserves_previous_file_and_status(self):
        monitor = self.open_monitor()
        monitor.open_file(self.small)
        original = monitor.session
        noise = monitor.band_noise
        monitor.open_file(self.large)
        monitor.statusBar().showMessage("Another notification")
        self.wait_for_reader(monitor)
        self.assertIn("large.csv", self.message.call_args.args[0])
        self.assertEqual(monitor.statusBar().currentMessage(), "Another notification")
        with (
            patch("dmm_monitor.archive_loader.load_session", return_value=load_session(self.small)),
            patch.object(BandNoise, "add", side_effect=ValueError("Invalid noise settings")),
        ):
            monitor.open_file(self.large)
            self.wait_for_reader(monitor)
        self.message.assert_called_with("large.csv: Invalid noise settings")
        self.assertIs(monitor.session, original)
        self.assertIs(monitor.band_noise, noise)
        self.assertEqual(monitor.source, self.small)
        self.assertEqual(monitor.profile.value("lastFile"), str(self.small))

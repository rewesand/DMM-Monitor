import tempfile
import unittest
from unittest.mock import Mock, patch

from dmm_monitor.acquisition import Link
from dmm_monitor.instruments import (
    Instrument,
    InstrumentError,
    MeasurementSettings,
    _SerialLink,
)


class AcquisitionFailureTests(unittest.TestCase):
    def test_scanner_reports_original_command_after_cleanup_and_port_close_fail(self):
        transport = Mock()
        transport.query.side_effect = InstrumentError("No complete response within 2.5 s (3 bytes received).")
        transport.close.side_effect = OSError("Port close failed.")
        meter = Instrument(transport, "TEST,34970A,SERIAL,1", "34970A")
        meter.channels = Mock(return_value=[101])

        def configure(**options):
            meter._scan_channels = (101,)
            meter._restore = ["TRIG:COUN 1"]
            return {101: MeasurementSettings("VOLT:DC", 10, 10, False, channel=101)}

        meter.configure_scan = configure
        with (
            tempfile.TemporaryDirectory() as folder,
            patch("dmm_monitor.acquisition.connect", return_value=meter),
        ):
            link = Link({"model": "34970A", "resource": "SIM"}, folder)
            link.begin(dict(function="VOLT:DC", channels=[101], record_csv=False, range_value=10, nplc=10))
            link.run()
        events = list(link.events.queue)
        self.assertEqual(events[-1], ("disconnected", None))
        self.assertNotIn("stopped", [name for name, _ in events])
        report = [data for name, data in events if name == "error"][-1]
        self.assertTrue(report.startswith("DATA:POIN?: No complete response"), report)
        self.assertIn("3 bytes received", report)
        self.assertIn("before settings could be restored", report)
        self.assertIn("Port close failed", report)
        transport.query.assert_called_once_with("DATA:POIN?", 2.5)
        transport.write.assert_not_called()
        transport.close.assert_called_once()

    def test_partial_serial_reply_reports_its_size_without_retrying_a_destructive_read(self):
        transport = _SerialLink.__new__(_SerialLink)
        transport.port = Mock(in_waiting=0)
        transport.port.read.return_value = b"#2"
        with patch("dmm_monitor.transport.time.monotonic", side_effect=[0, 0, 5]):
            with self.assertRaisesRegex(InstrumentError, r"R\? 1.*2 bytes received"):
                transport.query("R? 1", timeout=5)
        transport.port.write.assert_called_once_with(b"R? 1\n")

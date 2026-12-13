import io
import struct
import unittest
from unittest.mock import Mock, patch

from dmm_monitor.acquisition import Link
from dmm_monitor.instruments import InstrumentError, MeasurementSettings, _VisaLink
from dmm_monitor.timed_acquisition import TimedAcquisition


class TimerTests(unittest.TestCase):
    def setUp(self):
        self.meter = Mock(model="34410A", _restore=[])
        self.meter._save.return_value = ["SAMP:TIM 1", "SAMP:SOUR IMM"]
        self.meter._query.side_effect = {"SAMP:SOUR?": "TIM", "FORM:BORD?": "NORM"}.__getitem__
        self.registers = {"SAMP:TIM?": 0.0001, "STAT:QUES:EVEN?": 0}
        self.meter._number.side_effect = self.registers.__getitem__
        self.samples = []
        self.meter._buffer_count.side_effect = lambda: len(self.samples)
        self.meter._link.remove_doubles.side_effect = self.remove
        self.timer = TimedAcquisition(self.meter)
        self.cancel = Mock()
        self.cancel.wait.return_value = False

    def remove(self, count, byte_order):
        self.assertEqual(byte_order, ">")
        removed = self.samples[:count]
        del self.samples[:count]
        return removed

    def test_exact_timer_grid_partial_stop_overload_and_rearm(self):
        self.assertEqual(self.meter._restore, ["SAMP:TIM 1", "SAMP:SOUR IMM"])
        self.timer.start(54_000)
        self.assertEqual(self.timer.count, 50_000)
        self.samples.extend([1.0, 9.9e37, 3.0])
        self.timer.max_batch = 2
        self.assertEqual(
            self.timer.read_batch(self.cancel), [(None, 1.0, 0), (None, None, self.timer.period)]
        )
        self.assertEqual(list(self.timer.stop()), [[(None, 3.0, 2 * self.timer.period)]])
        self.meter._write.assert_called_with("ABOR")
        self.assertFalse(self.timer.active)
        self.assertEqual(self.samples, [])
        self.timer.start(1)
        self.samples.append(4.0)
        self.assertEqual(self.timer.read_batch(self.cancel), [(None, 4.0, 0)])
        self.assertFalse(self.timer.active)
        self.assertEqual(list(self.timer.stop()), [])

    def test_timing_violation_discards_unreliable_tail(self):
        for flag in (4, 16384):
            with self.subTest(flag=flag):
                self.registers["STAT:QUES:EVEN?"] = 0
                self.timer.start(12)
                self.samples[:] = [1.0] * 8
                self.timer.max_batch = 2
                self.registers["STAT:QUES:EVEN?"] = flag
                with self.assertRaisesRegex(InstrumentError, "sample timer error"):
                    self.timer.read_batch(self.cancel)
                self.assertEqual(list(self.timer.stop()), [])
                self.assertEqual(self.samples, [])

    def test_manual_resume_and_automatic_rearm_are_marked_separately(self):
        link = Link({}, ".")
        # Pause exactly when a block fills, where timestamps alone are ambiguous.
        link.pause_requested.is_set = Mock(side_effect=(False, True, False, False))
        self.registers["STAT:OPER:COND?"] = 0
        self.meter.configure.return_value = MeasurementSettings("VOLT:DC", 0.1, 0.02, False)

        def write(command):
            if command == "INIT":
                self.samples.extend([1e-6, -1e-6])

        self.meter._write.side_effect = write
        with patch.object(TimedAcquisition, "capacity", 2):
            link.acquire(self.meter, dict(function="VOLT:DC", nplc=0.02, record_csv=False, count=6))
        rows = [sample for event, batch in link.events.queue if event == "samples" for sample in batch]
        self.assertEqual([row.auto_rearm for row in rows], [False, None, False, None, True, None])

    def test_unknown_data_and_active_trigger_preserved_before_configuration(self):
        for busy, stored in [(0, 5), (32, 0), (16, 0)]:
            with self.subTest(busy=busy, stored=stored):
                meter = Mock(model="34410A")
                meter._number.return_value = busy
                meter._buffer_count.return_value = stored
                link = Link({}, ".")
                with self.assertRaises(InstrumentError):
                    link._record(meter, dict(function="VOLT:DC", nplc=0.006, record_csv=False))
                meter.configure.assert_not_called()
                meter._write.assert_not_called()


class BlockTests(unittest.TestCase):
    def test_byte_orders_embedded_lf_and_usb_transfer_size(self):
        for order in ("<", ">"):
            with self.subTest(order=order):
                # This finite double has an LF in its representation, as can actual readings.
                value = struct.unpack(">d", bytes.fromhex("3ff0000000000a00"))[0]
                wire = io.BytesIO(b"#216" + struct.pack(order + "2d", value, -2.0) + b"\n")
                link = _VisaLink.__new__(_VisaLink)
                session = link.session = Mock(resource_name="USB0::DMM", read_termination="\n")

                def read(size, **kwargs):
                    self.assertIsNone(session.read_termination)
                    if size == 16:
                        self.assertEqual(kwargs, {"chunk_size": 120})
                    return wire.read(size)

                session.read_bytes.side_effect = read
                self.assertEqual(link.remove_doubles(2, order), (value, -2.0))
                session.write.assert_called_once_with("R? 2")
                self.assertEqual(session.read_termination, "\n")
                self.assertEqual(wire.read(), b"")

    def test_truncated_block_recovers_transport(self):
        link = _VisaLink.__new__(_VisaLink)
        session = link.session = Mock(resource_name="USB0::DMM", read_termination="\n")
        session.read_bytes.side_effect = [b"#1", b"4"]
        with self.assertRaises(InstrumentError):
            link.remove_doubles(1, ">")
        session.clear.assert_called_once()
        self.assertEqual(session.read_termination, "\n")


if __name__ == "__main__":
    unittest.main()

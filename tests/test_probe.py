"""Verify the identification-only handshake without opening physical devices."""

import unittest
from types import SimpleNamespace
from unittest.mock import call, patch

from dmm_monitor.instruments import (
    SERIAL_PROFILES,
    InstrumentError,
    SerialSettings,
    connect,
    parse_identity,
    probe,
)

IDN_ONLY = [call.query("*IDN?", 3), call.close()]


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.visa = self.enterContext(patch("dmm_monitor.instruments._VisaLink"))
        self.serial = self.enterContext(patch("dmm_monitor.instruments._SerialLink"))
        self.ports = self.enterContext(patch("serial.tools.list_ports.comports", return_value=[]))

    def test_serial_profiles_and_explicit_settings_are_used_unchanged(self):
        custom = SerialSettings(baudrate=19200, data_bits=7, parity="E", flow="XON/XOFF", dtr=False)
        for resource, model, supplied, expected in (
            ("COM9", None, SerialSettings(baudrate=115200), SERIAL_PROFILES["34970A CDC"]),
            (" asrl9::instr ", None, {"baudrate": 115200}, SERIAL_PROFILES["34970A CDC"]),
            ("COM9", "34970A", None, SERIAL_PROFILES["34970A CDC"]),
            ("COM9", "34970A", SERIAL_PROFILES["34970A RS-232"], SERIAL_PROFILES["34970A RS-232"]),
            ("COM9", "34401A", None, SERIAL_PROFILES["34401A RS-232"]),
            ("com9", "34401A", custom, custom),
        ):
            with self.subTest(resource=resource, model=model, supplied=supplied):
                self.serial.reset_mock()
                detected = model or "34970A"
                identity = f"HEWLETT-PACKARD,{detected},TEST,A"
                self.serial.return_value.query.return_value = identity
                self.assertEqual(probe(resource, model, supplied), (identity, detected))
                self.serial.assert_called_once_with("COM9", expected)
                self.assertEqual(self.serial.return_value.method_calls, IDN_ONLY)
        self.visa.assert_not_called()

    def test_visa_detects_supported_models_without_setup_or_remote_commands(self):
        for resource, identity, model in (
            ("USB0::1::2::TEST::INSTR", "Agilent Technologies,34410A,TEST,A", "34410A"),
            ("GPIB0::22::INSTR", "Hewlett-Packard, 34401a, xYz-123 ,A.2", "34401A"),
            ("TCPIP0::meter.test::inst0::INSTR", "KEYSIGHT TECHNOLOGIES,34970A,TEST,B", "34970A"),
        ):
            with self.subTest(resource=resource):
                self.visa.reset_mock()
                self.visa.return_value.query.return_value = identity
                self.assertEqual(probe(resource), (identity, model))
                self.visa.assert_called_once_with(resource)
                self.assertEqual(self.visa.return_value.method_calls, IDN_ONLY)
        self.serial.assert_not_called()
        self.assertEqual(
            parse_identity("Hewlett-Packard, 34401a, xYz-123 ,A.2"),
            ("HEWLETT-PACKARD", "34401A", "xYz-123", "A.2"),
        )

    def test_invalid_or_unexpected_identity_closes_port(self):
        for reply in (
            "",
            "UNKNOWN,34401A,TEST,A",
            "HEWLETT-PACKARD,34401A,,A",
            "HEWLETT-PACKARD,34401A,TEST",
            "HEWLETT-PACKARD,UNSUPPORTED,TEST,A",
            "HEWLETT-PACKARD,34970A,TEST,A",
            "DMM Monitor,34401A,DEMO-1,1.0",
        ):
            with self.subTest(reply=reply):
                link = self.serial.return_value
                link.reset_mock()
                link.query.return_value = reply
                with self.assertRaisesRegex(InstrumentError, "COM9"):
                    probe("COM9", "34401A")
                self.assertEqual(link.method_calls, IDN_ONLY)

    def test_serial_auto_detect_rejects_a_visa_only_meter(self):
        link = self.serial.return_value
        link.query.return_value = "Agilent Technologies,34410A,TEST,A"
        with self.assertRaisesRegex(InstrumentError, "VISA.*34410A"):
            probe("COM9", serial_settings=SerialSettings(baudrate=115200))
        self.assertEqual(link.method_calls, IDN_ONLY)

    def test_transport_timeout_releases_visa_and_serial(self):
        for resource, transport in (("GPIB0::22::INSTR", self.visa), ("COM9", self.serial)):
            with self.subTest(resource=resource):
                link = transport.return_value
                link.query.side_effect = TimeoutError("No reply")
                with self.assertRaisesRegex(InstrumentError, "No reply"):
                    probe(resource, "34401A")
                self.assertEqual(link.method_calls, IDN_ONLY)

    def test_failed_release_does_not_report_success(self):
        link = self.visa.return_value
        link.query.return_value = "HEWLETT-PACKARD,34401A,TEST,A"
        link.close.side_effect = OSError("Could not release VISA session")
        with self.assertRaisesRegex(InstrumentError, "Could not release VISA session"):
            probe("GPIB0::22::INSTR")
        self.assertEqual(link.method_calls, IDN_ONLY)

    def test_invalid_inputs_are_rejected_before_opening_a_link(self):
        for resource, model, settings in (
            (" ", None, None),
            ("COM9", "unknown", None),
            ("COM9", "34410A", None),
            ("COM9", None, None),
            ("COM9", None, SerialSettings(baudrate=0)),
            ("ASRL9::INSTR", "34970A", {"parity": "invalid"}),
        ):
            with self.subTest(resource=resource, model=model, settings=settings):
                with self.assertRaises(InstrumentError):
                    probe(resource, model, settings)
        with self.assertRaisesRegex(InstrumentError, "explicitly"):
            connect("COM9", serial_settings=SerialSettings(baudrate=115200))
        self.ports.return_value = [SimpleNamespace(device="COM9", description="CH340", hwid="USB")]
        with self.assertRaisesRegex(InstrumentError, "CH340"):
            probe("COM9", "34970A", SERIAL_PROFILES["34970A CDC"])
        self.serial.assert_not_called()
        self.visa.assert_not_called()

    def test_retired_and_test_resources_are_rejected_before_io(self):
        for operation in (probe, connect):
            for resource in ("DEMO", "DEMO::invalid", " demo::34410a::2 ", "TEST::34401A::1"):
                with self.subTest(operation=operation.__name__, resource=resource):
                    with self.assertRaisesRegex(InstrumentError, "hardware address"):
                        operation(resource)
        self.serial.assert_not_called()
        self.visa.assert_not_called()
        self.ports.assert_not_called()

    def test_connect_releases_serial_after_remote_command_failure(self):
        link = self.serial.return_value
        link.query.return_value = "HEWLETT-PACKARD,34401A,TEST,A"
        link.write.side_effect = OSError("Write failed")
        with self.assertRaisesRegex(InstrumentError, "Write failed"):
            connect("COM9", "34401A")
        self.assertEqual(link.method_calls, [call.query("*IDN?", 3), call.write("SYST:REM"), call.close()])


class SerialProbeTests(unittest.TestCase):
    def test_partial_open_is_closed_and_the_original_failure_is_preserved(self):
        with patch("serial.Serial") as serial:
            port = serial.return_value
            port.open.side_effect = OSError("Port initialization failed")
            port.close.side_effect = OSError("Already closed")
            with self.assertRaisesRegex(InstrumentError, "COM9: Port initialization failed"):
                probe("COM9", serial_settings=SerialSettings(baudrate=115200))
            port.write.assert_not_called()
            port.close.assert_called_once_with()

    def test_pending_serial_data_is_left_untouched(self):
        with patch("serial.Serial") as serial:
            port = serial.return_value
            port.in_waiting = 5
            with self.assertRaisesRegex(InstrumentError, "pending serial data"):
                probe("COM9", serial_settings=SerialSettings(baudrate=115200))
            port.read.assert_not_called()
            port.write.assert_not_called()
            port.close.assert_called_once_with()

    def test_wire_command_for_auto_detection_is_idn_only(self):
        with patch("serial.Serial") as serial, patch("serial.tools.list_ports.comports", return_value=[]):
            port = serial.return_value
            port.in_waiting = 0
            port.read.side_effect = [b"HEWLETT-PACKARD,", b"34970A,TEST,A\r\n"]
            identity, model = probe("ASRL9::INSTR", serial_settings=SerialSettings(baudrate=115200))
            self.assertEqual((identity, model), ("HEWLETT-PACKARD,34970A,TEST,A", "34970A"))
            self.assertEqual(serial.call_args.kwargs["baudrate"], 115200)
            self.assertEqual(port.port, "COM9")
            port.open.assert_called_once_with()
            port.write.assert_called_once_with(b"*IDN?\n")
            port.close.assert_called_once_with()

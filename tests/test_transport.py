"""Transport selection tests. No real serial ports or VISA backends are used."""

import unittest
from types import SimpleNamespace
from unittest.mock import call, patch

from dmm_monitor.instruments import (
    SERIAL_PROFILES,
    InstrumentError,
    connect,
    discover_resources,
)


class ResourceDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.visa = self.enterContext(patch("dmm_monitor.transport._visa_manager")).return_value
        self.ports = self.enterContext(patch("serial.tools.list_ports.comports"))

    def test_discovery_merges_serial_aliases_without_opening_resources(self):
        self.visa.list_resources.return_value = ("GPIB0::22::INSTR", "ASRL7::INSTR")
        self.ports.return_value = [SimpleNamespace(device="COM7"), SimpleNamespace(device="COM2")]
        self.assertEqual(discover_resources(), ["COM2", "COM7", "GPIB0::22::INSTR"])
        self.visa.open_resource.assert_not_called()

    def test_failed_backend_does_not_hide_resources_from_the_other_backend(self):
        self.visa.list_resources.side_effect = OSError("no VISA runtime")
        self.ports.return_value = [SimpleNamespace(device="COM2")]
        self.assertEqual(discover_resources(), ["COM2"])
        self.ports.side_effect = OSError("no serial driver")
        with self.assertRaisesRegex(InstrumentError, "no VISA runtime.*no serial driver"):
            discover_resources()


class ConnectionHandshakeTests(unittest.TestCase):
    def test_wrong_model_releases_visa_resource_without_sending_setup_commands(self):
        visa = self.enterContext(patch("dmm_monitor.instruments._VisaLink"))
        link = visa.return_value
        link.query.return_value = "HEWLETT-PACKARD,34401A,TEST,A"
        with self.assertRaisesRegex(InstrumentError, "expected 34410A"):
            connect("GPIB0::22::INSTR", "34410A")
        self.assertEqual(link.method_calls, [call.query("*IDN?", 3), call.close()])

    def test_serial_remote_mode_is_only_enabled_after_successful_identification(self):
        serial = self.enterContext(patch("dmm_monitor.instruments._SerialLink"))
        link = serial.return_value
        link.query.return_value = "Unknown,34401A,TEST,A"
        with self.assertRaisesRegex(InstrumentError, "identification"):
            connect("ASRL7::INSTR", "34401A")
        link.write.assert_not_called()
        link.close.assert_called_once()
        link.reset_mock()
        link.query.return_value = "HEWLETT-PACKARD,34401A,TEST,A"
        meter = connect("ASRL7::INSTR", "34401A")
        serial.assert_called_with("COM7", SERIAL_PROFILES["34401A RS-232"])
        meter.close()
        self.assertEqual(
            link.method_calls,
            [call.query("*IDN?", 3), call.write("SYST:REM"), call.write("SYST:LOC"), call.close()],
        )

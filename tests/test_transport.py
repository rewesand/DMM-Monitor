"""Transport selection tests. No real serial ports or VISA backends are used."""

import unittest
from types import SimpleNamespace
from unittest.mock import call, patch

from pyvisa.constants import RENLineOperation

from dmm_monitor.device_profiles import normalized_resource
from dmm_monitor.gpib_diagnostics import gpib_adapter_hint
from dmm_monitor.instruments import (
    SERIAL_PROFILES,
    InstrumentError,
    connect,
    discover_resources,
    probe,
)
from dmm_monitor.transport import gpib_instrument


class GpibTests(unittest.TestCase):
    def test_adapter_hints_distinguish_initialization_driver_failure_and_missing_visa(self):
        with patch("dmm_monitor.gpib_diagnostics._usb_gpib_devices") as devices:
            for states, expected in (
                ([(False, 28)], "Code 28"),
                ([(False, 0)], "initializing"),
                ([(True, 0)], "VISA configuration"),
                ([(True, 10)], "Code 10"),
            ):
                with self.subTest(states=states):
                    devices.return_value = states
                    self.assertIn(expected, gpib_adapter_hint())
            devices.return_value = []
            self.assertEqual(gpib_adapter_hint(), "")
            devices.side_effect = OSError("no Windows device manager")
            self.assertEqual(gpib_adapter_hint(), "")

    def test_address_aliases_retain_the_board_and_secondary_address(self):
        for resource, expected in (
            ("gpib::07", "GPIB0::7::INSTR"),
            ("GPIB0::022::0003::INSTR", "GPIB0::22::3::INSTR"),
            ("GPIB01::22::03", "GPIB1::22::3::INSTR"),
            ("GPIB2::30::00::INSTR", "GPIB2::30::0::INSTR"),
        ):
            with self.subTest(resource=resource):
                self.assertEqual(gpib_instrument(resource), expected)
                self.assertEqual(normalized_resource(resource), expected)
        for value in ("GPIB0::INTFC", "GPIB::31", "GPIB::1::31", "GPIB-VXI0::22", "COM7"):
            self.assertIsNone(gpib_instrument(value))

    def test_probe_and_disconnect_return_only_the_addressed_meter_to_local(self):
        manager = self.enterContext(patch("dmm_monitor.transport._visa_manager")).return_value
        session = manager.open_resource.return_value
        session.query.return_value = "HEWLETT-PACKARD,34401A,0,11-5-2"
        resource = "GPIB1::22::INSTR"
        expected = [call.query("*IDN?"), call.control_ren(RENLineOperation.address_gtl), call.close()]
        probe(resource)
        self.assertEqual(session.method_calls, expected)
        session.reset_mock()
        session.query.side_effect = [session.query.return_value, "1", '""', "0", "1"]
        meter = connect(resource)
        remote = call.control_ren(RENLineOperation.asrt_address)
        opened = [
            call.query("*IDN?"),
            remote,
            call.query("DISP?"),
            call.query("DISP:TEXT?"),
            call.write("DISP OFF"),
            call.query("DISP?"),
        ]
        self.assertEqual(session.method_calls, opened)
        meter.stop()
        self.assertEqual(session.method_calls, opened)
        meter.close()
        meter.close()
        self.assertEqual(
            session.method_calls, [*opened, call.write("DISP ON"), call.query("DISP?"), *expected[1:]]
        )

    def test_gpib_remote_failure_stops_before_configuration_and_releases_the_address(self):
        manager = self.enterContext(patch("dmm_monitor.transport._visa_manager")).return_value
        session = manager.open_resource.return_value
        session.query.return_value = "HEWLETT-PACKARD,34401A,0,11-5-3"
        session.control_ren.side_effect = [OSError("cannot enable REN"), None]
        with self.assertRaisesRegex(InstrumentError, "cannot enable REN"):
            connect("GPIB0::22::INSTR", "34401A")
        session.write.assert_not_called()
        self.assertEqual(
            session.method_calls,
            [
                call.query("*IDN?"),
                call.control_ren(RENLineOperation.asrt_address),
                call.control_ren(RENLineOperation.address_gtl),
                call.close(),
            ],
        )

    def test_failed_gtl_still_releases_handle_and_preserves_probe_error(self):
        manager = self.enterContext(patch("dmm_monitor.transport._visa_manager")).return_value
        session = manager.open_resource.return_value
        session.query.side_effect = TimeoutError("no response")
        session.control_ren.side_effect = OSError("no listener")
        with self.assertRaisesRegex(InstrumentError, "no response"):
            probe("GPIB0::22::INSTR")
        session.close.assert_called_once()

    def test_non_gpib_does_not_change_ren(self):
        manager = self.enterContext(patch("dmm_monitor.transport._visa_manager")).return_value
        session = manager.open_resource.return_value
        session.query.return_value = "AGILENT TECHNOLOGIES,34410A,TEST,A"
        connect("USB0::0x0957::0x0607::TEST::INSTR").close()
        session.control_ren.assert_not_called()
        session.close.assert_called_once()


class ResourceDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.visa = self.enterContext(patch("dmm_monitor.transport._visa_manager")).return_value
        self.ports = self.enterContext(patch("serial.tools.list_ports.comports"))

    def test_discovery_merges_serial_aliases_without_opening_resources(self):
        self.visa.list_resources.return_value = ("GPIB0::22::INSTR", "ASRL7::INSTR")
        self.ports.return_value = [SimpleNamespace(device="COM7"), SimpleNamespace(device="COM2")]
        self.assertEqual(discover_resources(), ["COM2", "COM7", "GPIB0::22::INSTR"])
        self.visa.open_resource.assert_not_called()

    def test_controller_discovery_is_optional_and_does_not_open_a_meter(self):
        self.ports.return_value = []
        self.visa.list_resources.side_effect = [
            ("GPIB1::22::INSTR",),
            ("GPIB1::INTFC",),
            ("GPIB1::22::INSTR",),
            OSError("no interface enumeration"),
        ]
        self.assertEqual(
            discover_resources(include_gpib_interfaces=True), ["GPIB1::22::INSTR", "GPIB1::INTFC"]
        )
        self.assertEqual(discover_resources(include_gpib_interfaces=True), ["GPIB1::22::INSTR"])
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
        link.query.side_effect = ["HEWLETT-PACKARD,34401A,TEST,A", "1", '""', "0", "1"]
        meter = connect("ASRL7::INSTR", "34401A")
        serial.assert_called_with("COM7", SERIAL_PROFILES["34401A RS-232"])
        meter.close()
        self.assertEqual(
            link.method_calls,
            [
                call.query("*IDN?", 3),
                call.write("SYST:REM"),
                call.query("DISP?", 6),
                call.query("DISP:TEXT?", 6),
                call.write("DISP OFF"),
                call.query("DISP?", 6),
                call.write("DISP ON"),
                call.query("DISP?", 6),
                call.write("SYST:LOC"),
                call.close(),
            ],
        )

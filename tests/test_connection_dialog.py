"""Exercise the actual connection UI without discovering or opening hardware."""

import sys
import threading
from dataclasses import asdict, replace
from unittest.mock import patch

from gui_harness import GuiTestCase
from PySide6.QtCore import QCoreApplication, QEvent, QThreadPool
from PySide6.QtWidgets import QDialog

from dmm_monitor.device_profiles import connection_options
from dmm_monitor.dialogs import ConnectionDialog
from dmm_monitor.instruments import SERIAL_PROFILES, InstrumentError

_CDC_REPLY = ("AGILENT TECHNOLOGIES,34970A,MY12345678,11-5-3", "34970A")
_BENCH_REPLY = ("HEWLETT-PACKARD,34401A,12345,1.30", "34401A")


class ConnectionDialogTests(GuiTestCase):
    def setUp(self):
        super().setUp()
        self.discover = self.enterContext(
            patch("dmm_monitor.connection_dialog.discover_resources", return_value=[])
        )
        self.adapter = self.enterContext(
            patch("dmm_monitor.connection_dialog.gpib_adapter_hint", return_value="")
        )
        self.probe = self.enterContext(patch("dmm_monitor.connection_dialog.probe", return_value=_CDC_REPLY))

    def dialog(self, resources=(), **kwargs):
        dialog = ConnectionDialog(resources, **kwargs)
        self.addCleanup(dialog.close)
        dialog.show()
        return dialog

    @staticmethod
    def select(combo, value):
        index = combo.findData(value)
        if index < 0:
            raise AssertionError(f"Missing choice {value!r}.")
        combo.setCurrentIndex(index)

    def verify(self, dialog):
        self.assertTrue(dialog.test_button.isEnabled(), dialog.status.text())
        dialog.test_button.click()
        self.assertFalse(dialog.connect_button.isEnabled())
        self.wait_for(dialog.test_button.isEnabled, "identification reply")
        self.assertTrue(dialog.name.isEnabled(), dialog.status.text())

    def test_gpib_requires_test_numbers_names_and_returns_identity(self):
        self.probe.return_value = _BENCH_REPLY
        dialog = self.dialog(
            ["GPIB0::21::INSTR", "GPIB0::22::INSTR"],
            in_use=["GPIB::21"],
            existing_names=["34401A"],
        )
        self.assertEqual(dialog.interface.currentData(), "gpib")
        self.assertFalse(dialog.serial_group.isVisible())
        self.assertFalse(dialog.name.isEnabled())
        self.assertFalse(dialog.connect_button.isEnabled())
        self.assertEqual(dialog.resource.findText("GPIB0::21::INSTR"), -1)
        self.assertEqual(dialog.resource.currentText(), "GPIB0::22::INSTR")
        self.assertGreater(dialog.status.y(), dialog.test_button.geometry().bottom())
        dialog.accept()
        self.assertEqual(dialog.result_config(), {})
        self.verify(dialog)
        self.assertEqual(dialog.name.text(), "34401A #2")
        for value in ("HEWLETT-PACKARD", "34401A", "12345", "1.30"):
            self.assertIn(value, dialog.status.text())
        dialog.name.setText("   ")
        self.assertFalse(dialog.connect_button.isEnabled())
        dialog.name.setText("  Bench 1  ")
        dialog.connect_button.click()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(
            dialog.result_config(),
            {
                "resource": "GPIB0::22::INSTR",
                "model": "34401A",
                "identity": _BENCH_REPLY[0],
                "label": "Bench 1",
                "profile": None,
                "serial_settings": None,
            },
        )
        self.discover.assert_not_called()
        self.probe.assert_called_once_with("GPIB0::22::INSTR", None, None)

    def test_gpib_adapter_is_not_a_meter_and_manual_address_is_canonical(self):
        self.probe.return_value = _BENCH_REPLY
        dialog = self.dialog(["GPIB0::INTFC"], in_use=["GPIB1::22::INSTR"])
        self.select(dialog.interface, "gpib")
        self.assertEqual(dialog.resource.count(), 0)
        self.assertFalse(dialog.test_button.isEnabled())
        self.assertIn("VISA detected GPIB0", dialog.status.text())
        dialog.resource.setCurrentText("gpib01::22")
        self.assertFalse(dialog.test_button.isEnabled())
        dialog.resource.setCurrentText("gpib02::07")
        self.verify(dialog)
        self.probe.assert_called_once_with("GPIB2::7::INSTR", None, None)

    def test_missing_driver_hint_is_removed_when_the_bus_appears(self):
        self.adapter.return_value = "Keysight 82357B (Code 28)"
        dialog = self.dialog()
        self.wait_for(dialog.refresh.isEnabled, "initial discovery")
        self.select(dialog.interface, "gpib")
        self.assertIn("Code 28", dialog.status.text())
        self.discover.return_value = ["GPIB1::INTFC", "GPIB1::22::INSTR"]
        dialog.refresh.click()
        self.wait_for(dialog.refresh.isEnabled, "GPIB discovery")
        self.assertEqual(dialog.resource.currentText(), "GPIB1::22::INSTR")
        self.assertNotIn("Code 28", dialog.status.text())
        self.assertTrue(dialog.test_button.isEnabled())
        self.adapter.assert_called_once()

    def test_numeric_address_uses_only_detected_bus_and_requires_choice_for_multiple_buses(self):
        dialog = self.dialog(["GPIB1::INTFC"])
        self.select(dialog.interface, "gpib")
        dialog.resource.setCurrentText("22")
        self.assertIn("GPIB1::22::INSTR", dialog.status.text())
        self.verify(dialog)
        self.probe.assert_called_once_with("GPIB1::22::INSTR", None, None)
        dialog = self.dialog(["GPIB0::INTFC", "GPIB1::INTFC"])
        self.select(dialog.interface, "gpib")
        dialog.resource.setCurrentText("22")
        self.assertFalse(dialog.test_button.isEnabled())
        self.assertIn("Choose a bus", dialog.status.text())

    def test_late_discovery_does_not_redirect_a_numeric_address(self):
        started, release = self.delayed_reply(self.discover, ["GPIB1::INTFC"])
        dialog = self.dialog()
        self.assertTrue(started.wait(1))
        self.select(dialog.interface, "gpib")
        self.assertIn("adapter driver", dialog.status.text())
        dialog.resource.setCurrentText("22")
        release.set()
        self.wait_for(dialog.refresh.isEnabled, "GPIB discovery")
        self.verify(dialog)
        self.probe.assert_called_once_with("GPIB0::22::INSTR", None, None)

    def test_edit_usb_resource_and_reopen_require_new_test(self):
        address = "USB0::0x0957::0x0607::MY12345678::INSTR"
        self.probe.return_value = ("AGILENT TECHNOLOGIES,34410A,MY12345678,2.1", "34410A")
        dialog = self.dialog(["COM7"], saved={"resource": address}, editing=True)
        self.assertEqual(dialog.interface.currentData(), "usb")
        self.assertEqual(dialog.resource.currentText(), address)
        self.verify(dialog)
        dialog.accept()
        self.assertEqual(dialog.result_config()["resource"], address)
        self.assertEqual(dialog.result_config()["label"], "34410A")
        dialog.show()
        self.assertEqual(dialog.result_config(), {})
        self.assertFalse(dialog.name.isEnabled())
        self.assertFalse(dialog.connect_button.isEnabled())
        self.verify(dialog)

    def test_only_supported_hardware_addresses_are_offered(self):
        available = "TCPIP0::dmm.local::inst0::INSTR"
        dialog = self.dialog(
            ["UNKNOWN::1", "TCPIP0::busy::INSTR", available, "COM7"],
            saved={"resource": "UNSUPPORTED::1"},
            in_use=["TCPIP::busy"],
        )
        self.assertEqual(dialog.interface.currentData(), "lan")
        self.assertEqual(dialog.resource.count(), 1)
        self.assertEqual(dialog.resource.currentText(), available)
        self.verify(dialog)
        dialog.resource.setCurrentText("busy")
        self.assertFalse(dialog.test_button.isEnabled())
        self.assertFalse(dialog.connect_button.isEnabled())
        self.probe.assert_called_once_with(available, None, None)

    def test_edit_preserves_name_and_restores_serial_parameters(self):
        settings = replace(SERIAL_PROFILES["34401A RS-232"], baudrate=19200)
        saved = {"resource": "COM14", "model": "34401A", "serial_settings": asdict(settings), "profile": ""}
        self.probe.return_value = _BENCH_REPLY
        dialog = self.dialog(["COM14"], saved=saved, editing=True, label="Voltage")
        self.assertEqual(dialog.connect_button.text().replace("&&", "&"), "Save & connect")
        self.assertEqual(dialog.profile.currentText(), "Custom")
        self.assertEqual(dialog.baud.currentText(), "19200")
        self.verify(dialog)
        self.probe.assert_called_once_with("COM14", None, settings)
        self.assertEqual(dialog.name.text(), "Voltage")
        dialog.connect_button.click()
        selection = dialog.result_config()
        self.assertEqual(selection["model"], "34401A")
        self.assertIsNone(selection["profile"])
        self.assertEqual(connection_options(selection)["serial_settings"], settings)

    def test_presets_set_all_serial_parameters_and_return_model(self):
        dialog = self.dialog(["COM4", "asrl4::INSTR"])
        self.assertEqual(dialog.resource.count(), 1)
        self.assertLess(dialog.height(), 600)
        self.assertTrue(dialog.serial_group.isVisible())
        for preset, settings in SERIAL_PROFILES.items():
            with self.subTest(preset=preset):
                self.select(dialog.profile, preset)
                self.assertFalse(dialog.connect_button.isEnabled())
                self.assertEqual(dialog.baud.currentText(), str(settings.baudrate))
                model = preset.split()[0]
                self.probe.return_value = _CDC_REPLY if model == "34970A" else _BENCH_REPLY
                self.verify(dialog)
                self.probe.assert_called_with("COM4", model, settings)
                self.assertEqual(dialog.name.text(), model)

    def test_each_connection_parameter_revokes_previous_test(self):
        dialog = self.dialog(["COM8", "COM9"])
        for field in (
            dialog.resource,
            dialog.baud,
            dialog.bits,
            dialog.parity,
            dialog.stop_bits,
            dialog.flow,
            dialog.dtr,
            dialog.rts,
            dialog.interface,
        ):
            with self.subTest(field=field):
                self.verify(dialog)
                if field in (dialog.dtr, dialog.rts):
                    field.click()
                else:
                    field.setCurrentIndex(1 if field.currentIndex() == 0 else 0)
                self.assertFalse(dialog.name.isEnabled())
                self.assertFalse(dialog.connect_button.isEnabled())
                dialog.accept()
                self.assertEqual(dialog.result_config(), {})

    def test_addresses_scoped_to_interface_aliases_blocked_and_drafts_preserved(self):
        dialog = self.dialog(
            ["COM9", "USB0::A::INSTR", "GPIB0::9::INSTR", "TCPIP0::scope::INSTR"],
            in_use=["COM11", "GPIB0::01::INSTR", "TCPIP::dmm::INSTR"],
        )
        self.assertEqual(
            [dialog.interface.itemData(i) for i in range(dialog.interface.count())],
            ["serial", "gpib", "usb", "lan"],
        )
        for kind, invalid, address, expected in (
            ("serial", "ASRL11::INSTR", "asrl8::instr", "COM8"),
            ("gpib", "1", "22", "GPIB0::22::INSTR"),
            ("lan", "dmm", "192.168.1.1", "TCPIP0::192.168.1.1::inst0::INSTR"),
            ("usb", "COM7", "USB0::B::INSTR", "USB0::B::INSTR"),
        ):
            with self.subTest(interface=kind):
                self.select(dialog.interface, kind)
                self.assertEqual(dialog.resource.count(), 1)
                self.assertEqual(dialog.serial_group.isVisible(), kind == "serial")
                dialog.resource.setCurrentText(invalid)
                self.assertFalse(dialog.test_button.isEnabled())
                dialog.resource.setCurrentText(address)
                self.verify(dialog)
                self.assertEqual(self.probe.call_args.args[0], expected)
                if kind != "serial":
                    self.assertIsNone(self.probe.call_args.args[2])
        self.select(dialog.interface, "gpib")
        self.assertEqual(dialog.resource.currentText(), "22")
        self.assertFalse(dialog.connect_button.isEnabled())

    def test_failed_retest_blocks_submission_and_invalid_parameters_never_probe(self):
        dialog = self.dialog(["COM8"])
        self.verify(dialog)
        self.probe.side_effect = InstrumentError("Timed out reading *IDN?")
        dialog.test_button.click()
        self.wait_for(dialog.test_button.isEnabled, "failed probe")
        self.assertIn("Timed out", dialog.status.text())
        self.assertFalse(dialog.name.isEnabled())
        self.assertFalse(dialog.connect_button.isEnabled())
        for value in ("", "0", "299", "1000000"):
            dialog.baud.setCurrentText(value)
            self.assertFalse(dialog.test_button.isEnabled())
        self.select(dialog.interface, "gpib")
        dialog.resource.setCurrentText("31")
        self.assertFalse(dialog.test_button.isEnabled())
        self.select(dialog.interface, "usb")
        dialog.resource.setCurrentText("USB0::::INSTR")
        self.assertFalse(dialog.test_button.isEnabled())
        self.assertEqual(self.probe.call_count, 2)

    def test_lan_accepts_visa_and_blocks_bad_hosts_and_socket_ports(self):
        dialog = self.dialog(["TCPIP0::scope::INSTR"])
        for value in (
            "192.168.1.999",
            "http://host/",
            "TCPIP0::host::0::SOCKET",
            "TCPIP0::host::65536::SOCKET",
        ):
            dialog.resource.setCurrentText(value)
            self.assertFalse(dialog.test_button.isEnabled(), value)
        for value in ("TCPIP::dmm.local::inst0::INSTR", "TCPIP0::192.168.1.2::5025::SOCKET"):
            dialog.resource.setCurrentText(value)
            self.verify(dialog)
            self.probe.assert_called_with(value, None, None)

    def delayed_reply(self, operation, value):
        started = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def run(*args, **kwargs):
            started.set()
            release.wait(3)
            return value

        operation.side_effect = run
        return started, release

    def test_probe_runs_off_gui_thread_and_rejects_stale_round_trip(self):
        dialog = self.dialog(["COM7"])
        started, release = self.delayed_reply(self.probe, _CDC_REPLY)
        dialog.test_button.click()
        self.assertTrue(started.wait(1))
        self.assertFalse(dialog.test_button.isEnabled())
        dialog.resource.setCurrentText("COM3")
        dialog.resource.setCurrentText("COM7")
        release.set()
        self.wait_for(dialog.test_button.isEnabled, "stale reply discarded")
        self.assertFalse(dialog.connect_button.isEnabled())
        self.assertFalse(dialog.name.isEnabled())
        self.assertNotIn("MY12345678", dialog.status.text())
        self.verify(dialog)

    def test_late_discovery_preserves_typed_address_and_test(self):
        started, release = self.delayed_reply(self.discover, ["COM1", "COM4"])
        dialog = self.dialog()
        self.assertTrue(started.wait(1))
        dialog.resource.setCurrentText("COM77")
        self.verify(dialog)
        release.set()
        self.wait_for(dialog.refresh.isEnabled, "discovery")
        self.assertEqual(dialog.resource.currentText(), "COM77")
        self.assertEqual(dialog.resource.count(), 2)
        self.assertTrue(dialog.connect_button.isEnabled())

    def test_close_and_delete_with_probe_pending(self):
        started, release = self.delayed_reply(self.probe, _CDC_REPLY)
        dialog = ConnectionDialog(["COM9"])
        dialog.show()
        with patch.object(sys, "excepthook") as exceptions:
            dialog.test_button.click()
            self.assertTrue(started.wait(1))
            dialog.close()
            dialog.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            release.set()
            self.assertTrue(QThreadPool.globalInstance().waitForDone(3000))
            self.qt.processEvents()
            exceptions.assert_not_called()

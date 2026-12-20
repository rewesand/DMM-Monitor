import unittest

from PySide6.QtWidgets import QApplication

from dmm_monitor.dialogs import MeasurementDialog
from dmm_monitor.instruments import MODELS, Instrument, InstrumentError
from dmm_monitor.measurement_controls import change_setting, control_options, control_values


class BenchLink:
    """Only implement the configuration registers touched by these tests."""

    def __init__(self):
        self.registers = {
            "FUNC": '"VOLT:DC"',
            "FORM:DATA": "ASC",
            "CALC:STAT": "0",
            "SAMP:COUN": "2",
            "TRIG:COUN": "1",
            "TRIG:SOUR": "BUS",
            "TRIG:DEL:AUTO": "1",
            "UNIT:TEMP": "K",
            "TEMP:TRAN:TYPE": "RTD",
            "TEMP:TRAN:FRTD:RES": "500",
            "TEMP:TRAN:RTD:RES": "100",
            "TEMP:TRAN:THER:TYPE": "2252",
            "TEMP:TRAN:FTH:TYPE": "5000",
            "TEMP:APER:ENAB": "0",
            "TEMP:NPLC": "10",
            "TEMP:ZERO:AUTO": "0",
            "CAP:RANG": "1e-08",
            "CAP:RANG:AUTO": "0",
        }
        self.commands = []

    def query(self, command, timeout):
        if command == "SYST:ERR?":
            return '+0,"No error"'
        return self.registers[command.removesuffix("?")]

    def write(self, commands):
        for command in commands.split(";:"):
            self.commands.append(command)
            register, value = command.split(" ", 1)
            if register == "TEMP:ZERO:AUTO" and self.registers["TEMP:TRAN:TYPE"].startswith("F"):
                raise ValueError("Cannot change zero in a four-wire measurement")
            if register == "CAP:RANG":
                self.registers["CAP:RANG:AUTO"] = "0"
            self.registers[register] = {"ON": "1", "OFF": "0"}.get(value, value)


class BenchFunctionTests(unittest.TestCase):
    def test_34401a_preserves_math_results_before_changing_function(self):
        link = BenchLink()
        link.registers["CALC:STAT"] = "1"
        with self.assertRaisesRegex(InstrumentError, "Math"):
            Instrument(link, "", "34401A").configure("RES")
        self.assertEqual(link.commands, [])

    def test_34401a_reads_voltage_and_restores_infinite_trigger_count(self):
        link = BenchLink()
        link.registers.update(
            {
                "VOLT:DC:RANG:AUTO": "1",
                "VOLT:DC:NPLC": "10",
                "INP:IMP:AUTO": "0",
                "ZERO:AUTO": "1",
                "TRIG:COUN": "+9.90000000E+37",
                "READ": "+1.234567E+00",
            }
        )
        before = link.registers.copy()
        meter = Instrument(link, "", "34401A", "GPIB0::22::INSTR")
        meter.configure("VOLT:DC")
        self.assertEqual(meter.read(), 1.234567)
        meter.stop()
        self.assertEqual(link.registers, {**before, "TRIG:COUN": "INF"})

    def test_scpi_temperature_readback_and_restore(self):
        for initial, probe, az in (
            ("RTD", "4W NTC 10000", None),
            ("FRTD", "PT100.0123", False),
            ("FTH", "NTC 5000", True),
            ("RTD", "4W PT1000", True),
        ):
            with self.subTest(initial=initial, probe=probe):
                link = BenchLink()
                link.registers["TEMP:TRAN:TYPE"] = initial
                before = link.registers.copy()
                meter = Instrument(link, "", "34410A")
                settings = meter.configure("TEMP", nplc=2, temperature_sensor=probe, autozero=az)
                self.assertEqual(settings.temperature_sensor, probe)
                self.assertEqual(settings.autozero, True if probe.startswith("4W ") else az)
                self.assertEqual(settings.nplc, 2)
                self.assertEqual(link.registers["UNIT:TEMP"], "C")
                meter.stop()
                self.assertEqual(link.registers, before)

    def test_scpi_capacitance_manual_and_autorange(self):
        for value in (*MODELS["34410A"].ranges["CAP"], "AUTO"):
            with self.subTest(value=value):
                link = BenchLink()
                meter = Instrument(link, "", "34410A")
                state = meter.configure("CAP", range_value=value)
                self.assertEqual(state.range_value, None if value == "AUTO" else value)
                self.assertIsNone(state.nplc)
                self.assertIsNone(state.autozero)
                meter.stop()
                self.assertEqual(float(link.registers["CAP:RANG"]), 1e-8)
                self.assertEqual(link.registers["CAP:RANG:AUTO"], "0")

    def test_reject_unsupported_probe_before_writes(self):
        for probe in ("PT48", "PT2101", "TC K", "NTC 2200"):
            link = BenchLink()
            with self.subTest(probe=probe), self.assertRaises(InstrumentError):
                Instrument(link, "", "34410A").configure("TEMP", temperature_sensor=probe)
            self.assertFalse(link.commands)

    def test_model_specific_softkeys(self):
        def options(m, c, k):
            return [v for _, v, _ in control_options(m, c, {}, k)[1]]

        config = {"function": "VOLT:DC"}
        self.assertIn("CAP", options("34410A", config, "function"))
        self.assertNotIn("CAP", options("34401A", config, "function"))
        self.assertNotIn("TEMP:TC", options("34410A", config, "function"))
        self.assertIn("TEMP:TC", options("34970A", config, "function"))
        self.assertNotIn("TEMP:RTD", options("34401A", config, "function"))
        self.assertEqual(options("34401A", config, "channel"), [])
        self.assertEqual(options("34410A", config, "channel"), [])
        temp = change_setting("34410A", config, {}, "function", "TEMP:NTC")
        temp = change_setting("34410A", temp, {}, "range", "4W NTC 10000")
        self.assertEqual(control_values("34410A", temp)["range"], "4W NTC 10000")
        self.assertEqual(options("34410A", temp, "autozero"), [])
        self.assertIn(100, options("34410A", temp, "nplc"))
        self.assertEqual(options("34410A", {"function": "CAP"}, "nplc"), [])
        scanner_temperature = options("34970A", {"function": "TEMP"}, "nplc")
        self.assertIn(20, scanner_temperature)
        self.assertNotIn(50, scanner_temperature)

    def test_dialog_restores_custom_r0_and_displays_range_units(self):
        _app = QApplication.instance() or QApplication([])
        dialog = MeasurementDialog("34410A", {"function": "TEMP", "temperature_sensor": "4W PT99.987"})
        self.assertEqual(dialog._measurement_selection()["extra"], {"temperature_sensor": "4W PT99.987"})
        self.assertFalse(dialog.autozero.isEnabled())
        dialog.function.setCurrentIndex(dialog.function.findData("CAP"))
        self.assertEqual(dialog.range.itemText(dialog.range.findData(1e-8)), "10 nF")
        self.assertEqual(dialog.range.itemText(dialog.range.findData(1e-5)), "10 µF")
        dialog.function.setCurrentIndex(dialog.function.findData("TEMP"))
        self.assertEqual(dialog._measurement_selection()["extra"], {"temperature_sensor": "4W PT99.987"})
        dialog.close()

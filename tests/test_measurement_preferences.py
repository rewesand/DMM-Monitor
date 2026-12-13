import json
import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from dmm_monitor.dialogs import MeasurementDialog
from dmm_monitor.measurement_controls import change_setting, control_options, control_values
from dmm_monitor.measurement_preferences import MeasurementPreferences


class PreferenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = str(Path(tmp.name, "prefs.ini"))
        self.store = self.reopen()

    def reopen(self):
        return MeasurementPreferences(QSettings(self.path, QSettings.Format.IniFormat))

    def test_legacy_readback_keeps_recording_preference_and_connection(self):
        settings = self.store.settings
        settings.setValue("recordCsv", False)
        settings.setValue("link/resource", "USB0::DMM")
        settings.setValue("link/model", "34401A")
        settings.setValue("lastFile", "previous.csv")
        before = set(settings.allKeys())
        self.assertEqual(self.store.last_model(), "34401A")
        observed = {
            "function": "VOLT:DC",
            "range_value": None,
            "aperture_seconds": 0.015,
            "nplc": None,
            "high_impedance": True,
        }
        config = self.store.restore("34410A", observed)
        self.assertIsNone(config["nplc"])
        self.assertEqual(config["range_value"], "AUTO")
        self.assertFalse(config["record_csv"])
        self.assertEqual(set(settings.allKeys()), before)
        self.store.set_last_model("34410A")
        self.assertEqual(self.reopen().last_model(), "34410A")
        self.assertEqual(settings.value("link/model"), "34401A")
        self.assertEqual(settings.value("link/resource"), "USB0::DMM")
        self.assertEqual(settings.value("lastFile"), "previous.csv")

    def test_round_trip_by_model_function_and_global_acquisition(self):
        self.store.remember(
            "34410A",
            dict(
                function="VOLT:DC",
                range_value=0.1,
                nplc=0.02,
                autozero="ONCE",
                high_impedance=False,
                count=1000,
                record_csv=False,
                pause=0.012,
            ),
        )
        self.store.remember(
            "34410A", dict(function="TEMP", extra={"temperature_sensor": "4W PT99.987"}, nplc=2)
        )
        self.store.remember("34401A", dict(function="VOLT:DC", range_value=10, nplc=10, autozero=True))
        store = self.reopen()
        self.assertEqual(store.last_model(), "34401A")
        self.assertEqual(store.restore("34410A")["extra"], {"temperature_sensor": "4W PT99.987"})
        dc = store.restore("34410A", function="VOLT:DC")
        self.assertEqual(
            (dc["range_value"], dc["nplc"], dc["autozero"], dc["high_impedance"]), (0.1, 0.02, "ONCE", False)
        )
        other = store.restore("34401A")
        self.assertEqual((other["range_value"], other["nplc"], other["autozero"]), (10, 10, True))
        self.assertEqual((other["count"], other["pause"], other["record_csv"]), (1000, 0.012, False))
        store.remember("34410A", {**dc, "range_value": None, "nplc": None})
        observed = dict(function="VOLT:DC", nplc=100, range_value=10, aperture_seconds=None)
        restored = self.reopen().restore("34410A", observed)
        self.assertIsNone(restored["nplc"])
        self.assertIsNone(restored["range_value"])

    def test_fields_follow_function_and_corrupt_profiles_fall_back(self):
        for function, extra in (
            ("VOLT:AC", {"ac_band": 20}),
            ("FREQ", {"gate": 0.01}),
            ("PER", {"gate": 0.1}),
            ("TEMP", {"temperature_sensor": "NTC 2252"}),
        ):
            self.store.remember("34410A", dict(function=function, extra={**extra, "nonsense": 9e99}))
            self.assertEqual(self.store.restore("34410A", function=function)["extra"], extra)
        q = self.store.settings
        q.setValue("measurement/34401A/lastFunction", "CAP")
        q.setValue(
            "measurement/34401A/VOLT:DC",
            json.dumps({"range_value": True, "nplc": 0.006, "autozero": 1, "extra": {"gate": 1}}),
        )
        q.setValue("measurement/pause", "nan")
        q.setValue("measurement/count", "-10")
        restored = self.store.restore("34401A")
        self.assertEqual(restored["function"], "VOLT:DC")
        self.assertTrue(all(restored[k] is None for k in ("range_value", "nplc", "autozero")))
        self.assertEqual((restored["extra"], restored["pause"], restored["count"]), ({}, 0, 0))
        q.setValue("measurement/34401A/VOLT:DC", "corrupt")
        self.assertEqual(
            self.store.restore("34401A", {"function": "VOLT:DC", "range_value": 1})["range_value"], 1
        )

    def test_scanner_modules_fresh_map_wins_without_substituting_a_channel(self):
        self.assertIsNone(self.store.known_ports("34970A"))
        self.assertNotIn("channels", self.store.restore("34970A"))
        ports = {"VOLT:DC": [101, 125, 140], "CURR:DC": [221, 222], "FRES": [201, 202]}
        self.assertEqual(self.store.restore("34970A", ports=ports)["channels"], [101])
        self.store.remember("34970A", {"function": "VOLT:DC", "channels": [125, 140]}, ports)
        self.store.remember("34970A", {"function": "FRES", "channels": [202]}, ports)
        store = self.reopen()
        self.assertEqual(store.known_ports("34970A")["VOLT:DC"], [101, 125, 140])
        self.assertEqual(store.restore("34970A", ports=ports)["channels"], [202])
        new = {"VOLT:DC": [101, 102]}
        self.assertEqual(store.restore("34970A", ports=new, function="VOLT:DC")["channels"], [])
        self.assertEqual(store.restore("34970A", ports={}, function="VOLT:DC")["channels"], [])
        stale = store.restore("34970A", ports=new, function="VOLT:DC")
        self.assertEqual(change_setting("34970A", stale, new, "range", 10)["channels"], [])
        deferred = change_setting("34970A", {"function": "VOLT:DC"}, None, "range", 10)
        self.assertNotIn("channels", deferred)
        self.assertEqual(
            control_options("34970A", {"function": "VOLT:DC", "channels": [125]}, {}, "channel")[1], []
        )

    def test_rapid_scan_forces_off_and_restores_the_choice_when_slowed(self):
        for function in ("VOLT:DC", "CURR:DC", "RES"):
            with self.subTest(function=function):
                initial = {"function": function, "nplc": 1, "autozero": "ONCE"}
                dialog = MeasurementDialog("34970A", initial)
                self.assertTrue(dialog.autozero.isEnabled())
                dialog.nplc.setCurrentIndex(dialog.nplc.findData(0.1))
                self.assertFalse(dialog.autozero.isEnabled())
                self.assertIs(dialog.autozero.currentData(), False)
                dialog.function.setCurrentIndex(dialog.function.findData("VOLT:AC"))
                dialog.function.setCurrentIndex(dialog.function.findData(function))
                self.assertFalse(dialog.autozero.isEnabled())
                dialog.nplc.setCurrentIndex(dialog.nplc.findData(1))
                self.assertTrue(dialog.autozero.isEnabled())
                self.assertEqual(dialog.autozero.currentData(), "ONCE")
                dialog.nplc.setCurrentIndex(dialog.nplc.findData(0.02))
                dialog.accept()
                config = dialog.result_config()
                self.assertIs(config["autozero"], False)
                self.assertEqual(control_options("34970A", config, None, "autozero")[1], [])
                self.assertEqual(control_values("34970A", config)["autozero"], "Off")

    def test_temperature_and_bench_modes_keep_autozero_at_low_nplc(self):
        for model, function in (("34970A", "TEMP"), ("34410A", "VOLT:DC"), ("34401A", "RES")):
            with self.subTest(model=model, function=function):
                initial = {"function": function, "nplc": 1, "autozero": True}
                dialog = MeasurementDialog(model, initial)
                dialog.nplc.setCurrentIndex(dialog.nplc.findData(0.2))
                self.assertTrue(dialog.autozero.isEnabled())
                dialog.accept()
                self.assertIs(dialog.result_config()["autozero"], True)
                self.assertIs(change_setting(model, initial, None, "nplc", 0.2)["autozero"], True)

    def test_dialog_function_memory_and_offline_scanner_without_modules(self):
        self.store.remember("34410A", dict(function="VOLT:AC", range_value=10, extra={"ac_band": 3}))
        initial = self.store.restore("34410A", function="VOLT:DC")
        dialog = MeasurementDialog(
            "34410A", initial, saved_for_function=lambda f: self.store.restore("34410A", function=f)
        )
        dialog.function.setCurrentIndex(dialog.function.findData("VOLT:AC"))
        self.assertEqual(dialog.bandwidth.currentData(), 3)
        self.assertEqual(dialog.range.currentData(), 10)
        dialog.bandwidth.setCurrentIndex(dialog.bandwidth.findData(200))
        dialog.function.setCurrentIndex(dialog.function.findData("VOLT:DC"))
        dialog.function.setCurrentIndex(dialog.function.findData("VOLT:AC"))
        self.assertEqual(dialog.bandwidth.currentData(), 200)
        dialog.reject()
        self.assertEqual(self.store.restore("34410A")["extra"]["ac_band"], 3)
        scanner = MeasurementDialog("34970A", {"function": "VOLT:DC"}, None)
        self.assertTrue(scanner.apply_button.isEnabled())
        scanner.accept()
        self.assertNotIn("channels", scanner.result_config())
        scanner = MeasurementDialog("34970A", {"function": "VOLT:DC"}, {})
        self.assertFalse(scanner.apply_button.isEnabled())
        scanner.reject()

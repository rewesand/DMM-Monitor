"""Verify first-run behavior using temporary INI files instead of the Windows registry."""

import json
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QSettings, QStandardPaths

from dmm_monitor import __version__, desktop_settings
from dmm_monitor.registry import EngineHub


def test_desktop_package_matches_runtime():
    project_file = Path(__file__).resolve().parents[1] / "pyproject.toml"
    project = tomllib.loads(project_file.read_text(encoding="utf-8"))["project"]
    assert project["version"] == __version__
    assert project["name"] == "dmm-monitor"
    assert project["gui-scripts"] == {"dmm-monitor": "dmm_monitor.launcher:main"}


class DesktopSettingsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.current = self.profile("current")
        self.previous = self.profile("previous")
        self.profiles = {
            ("DMM Monitor Project", "DMM Monitor"): self.current,
            ("Metrology", "DMM Meter"): self.previous,
        }
        self.enterContext(patch.object(desktop_settings, "QSettings", side_effect=self.open_profile))

    def profile(self, name):
        return QSettings(str(self.root / f"{name}.ini"), QSettings.Format.IniFormat)

    def open_profile(self, organization, application):
        return self.profiles[organization, application]

    def test_imports_profiles_and_nested_settings_once_without_modifying_source(self):
        roster = json.dumps([{"id": "meter2", "label": "Reference"}])
        values = {
            "deviceRoster": roster,
            "selectedDevice": "meter2",
            "devices/meter2/link/resource": "GPIB0::12::INSTR",
            "devices/meter2/recordCsv": False,
            "devices/meter2/directory": str(self.root / "Custom"),
            "deviceColors/meter2": "#123456",
        }
        for key, value in values.items():
            self.previous.setValue(key, value)
        settings = desktop_settings.desktop_settings()
        self.assertFalse(settings.fallbacksEnabled())
        self.assertFalse(self.previous.fallbacksEnabled())
        saved = self.profile("current")
        self.assertEqual({key: saved.value(key) for key in values}, values)
        hub = EngineHub()
        self.addCleanup(hub.finish_shutdown)
        self.assertEqual(hub.summary("meter2")["label"], "Reference")
        self.assertEqual(hub.summary("meter2")["resource"], "GPIB0::12::INSTR")
        self.assertEqual(hub.summary("meter2")["phase"], "offline")
        self.assertEqual(hub.devices["meter2"].directory, self.root / "Custom")
        settings.setValue("selectedDevice", "main")
        settings.remove("devices/meter2")
        self.previous.setValue("deviceRoster", "[]")
        again = desktop_settings.desktop_settings()
        self.assertEqual(again.value("selectedDevice"), "main")
        self.assertEqual(again.value("deviceRoster"), roster)
        self.assertFalse(again.contains("devices/meter2/link/resource"))
        self.assertEqual(self.previous.value("selectedDevice"), "meter2")
        self.assertEqual(self.previous.value("devices/meter2/link/resource"), "GPIB0::12::INSTR")

    def test_existing_profile_never_merges_old_values(self):
        self.current.setValue("trace", "#789abc")
        self.previous.setValue("trace", "#123456")
        self.previous.setValue("link/resource", "COM6")
        settings = desktop_settings.desktop_settings()
        self.assertEqual(settings.value("trace"), "#789abc")
        self.assertFalse(settings.contains("link/resource"))

    def test_clean_install_does_not_import_profiles_created_after_first_launch(self):
        desktop_settings.desktop_settings()
        self.previous.setValue("selectedDevice", "late")
        self.assertFalse(desktop_settings.desktop_settings().contains("selectedDevice"))
        with patch.object(QStandardPaths, "writableLocation", return_value=str(self.root)):
            self.assertEqual(
                desktop_settings.recordings_directory(), self.root / "DMM Monitor" / "Recordings"
            )

    def test_removes_retired_profiles_without_removing_hardware_or_recordings(self):
        p = self.current
        recording = self.root / "previous.csv"
        recording.write_text("saved", encoding="utf-8")
        p.setValue(
            "deviceRoster",
            json.dumps(
                [
                    {"id": "main", "label": "Old software channel"},
                    {"id": "sim", "label": "34410A #2"},
                    {"id": "real", "label": "Temperature"},
                ]
            ),
        )
        p.setValue("link/resource", "DEMO::34401A::1")
        p.setValue("link/identity", "retired")
        p.setValue("selectedDevice", "sim")
        p.setValue("directory", str(self.root))
        p.setValue("lastFile", str(recording))
        p.setValue("devices/sim/link/resource", "demo::34410A::RT-1")
        p.setValue("devices/sim/lastFile", str(recording))
        p.setValue("deviceColors/sim", "#ffff00")
        p.setValue("devices/real/link/resource", "GPIB0::12::INSTR")
        p.setValue("devices/real/recordCsv", True)
        p.setValue("deviceColors/real", "#ff0101")
        for _ in range(2):
            hub = EngineHub(p)
            self.addCleanup(hub.finish_shutdown)
            self.assertEqual(hub.labels, {"main": "", "real": "Temperature"})
            self.assertIsNone(hub.summary("main")["resource"])
            self.assertEqual(hub.summary("real")["resource"], "GPIB0::12::INSTR")
            self.assertEqual(p.value("selectedDevice"), "real")
            self.assertEqual(p.value("deviceColors/real"), "#ff0101")
            self.assertEqual(p.value("directory"), str(self.root))
            self.assertTrue(p.value("devices/real/recordCsv", type=bool))
            self.assertFalse(p.contains("devices/sim/link/resource"))
            self.assertFalse(p.contains("deviceColors/sim"))
            self.assertFalse(p.contains("link/identity"))
            self.assertEqual(p.value("lastFile"), str(recording))
            self.assertEqual(recording.read_text(encoding="utf-8"), "saved")
            self.assertEqual([r["id"] for r in json.loads(p.value("deviceRoster"))], ["main", "real"])

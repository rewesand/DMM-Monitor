"""Desktop integration harness. Each test owns a local hub and an isolated settings file."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fake_instruments import fake_connections, fake_resource
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from dmm_monitor.device_names import suggested_label
from dmm_monitor.registry import EngineHub


class GuiTestCase(unittest.TestCase):
    link_factory = None

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.root)}))
        self.settings = QSettings(str(self.root / "test.ini"), QSettings.Format.IniFormat)
        self.settings.setValue("directory", str(self.root / "recordings"))
        self.hub = self.create_hub()
        self.addCleanup(self.hub.finish_shutdown)

    def create_hub(self):
        return EngineHub(self.settings, link_factory=self.link_factory)

    def open_monitor(self):
        from dmm_monitor.engine_gui import EngineMonitor

        monitor = EngineMonitor(preferences=self.settings, hub=self.hub)
        self.addCleanup(monitor.close)
        monitor.show()
        self.wait_for(lambda: monitor.engine_available, "desktop to synchronize with the hub")
        return monitor

    def request(self, method, path, data=None):
        data = data or {}
        if method == "GET":
            data = {key: str(value) for key, value in data.items()}
        return self.hub.dispatch(method, path, data)

    def status(self, key):
        return self.request("GET", f"/v1/devices/{key}/status")

    def wait_for(self, predicate, expected, timeout=9):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.qt.processEvents()
            if predicate():
                return
            time.sleep(0.01)
        self.fail(f"Timed out waiting for {expected}.")


class MeterGuiTestCase(GuiTestCase):
    """Run acquisition workers against test meters for the lifetime of the hub."""

    def create_hub(self):
        # unittest runs cleanups in reverse order. Stop the hub before restoring the transport.
        self.enterContext(fake_connections())
        self.settings.setValue("recordCsv", False)
        return super().create_hub()

    def add_meter(self, instance=1, model="34410A", *, function=None, **settings):
        window = self.window
        resource = fake_resource(model, instance)
        name = suggested_label(model, window._instrument_names())
        window.add_selection(dict(model=model, resource=resource, label=name))
        self.wait_for(
            lambda: (
                window.phase == "running"
                and window.selection.get("resource") == resource
                and window.visible_series
            ),
            f"initial readings from {resource}",
        )
        if function:
            previous = window.engine_session
            window.apply_configuration(
                {"function": function, "nplc": 1, "autozero": True, "record_csv": False, **settings}
            )
            self.wait_for(
                lambda: (
                    window.phase == "running"
                    and window.engine_session != previous
                    and window.visible_series
                    and window.visible_series.mode == function
                ),
                f"configured readings from {resource}",
            )
        return window.active_id

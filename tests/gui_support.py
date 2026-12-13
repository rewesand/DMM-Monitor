"""Use the desktop controller with a deterministic worker in unit tests."""

from pathlib import Path

from dmm_monitor.engine_gui import EngineMonitor
from dmm_monitor.registry import EngineHub

RECORDS = Path(__file__).parent / "fixtures"


class Monitor(EngineMonitor):
    def __init__(self, path=None, *, preferences, link_factory=None):
        def no_hardware(*args):
            raise AssertionError("Unexpected attempt to connect an instrument")

        hub = EngineHub(preferences, link_factory=link_factory or no_hardware)
        super().__init__(path, preferences, hub=hub)
        self.timer.stop()

    def tick(self):
        self.hub.devices["main"].tick()
        super().tick()

"""DMM Monitor desktop application and local API client."""

import os
from pathlib import Path

APP_NAME = "DMM Monitor"
ORGANIZATION = "DMM Monitor Project"
__version__ = "0.4.14"


def api_directory() -> Path:
    """Keep desktop discovery separate from the legacy monitor's API and locks."""
    root = os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share"
    return Path(root) / "DMMMonitor" / "Desktop"

"""User profile and default recording location for the desktop application."""

from pathlib import Path

from PySide6.QtCore import QSettings, QStandardPaths

from dmm_monitor import APP_NAME, ORGANIZATION


def desktop_settings() -> QSettings:
    """Seed an empty profile once, leaving the old application's settings untouched."""
    settings = QSettings(ORGANIZATION, APP_NAME)
    settings.setFallbacksEnabled(False)
    if not settings.allKeys():
        # Only the previous standalone version shares this profile format.
        # The older Metrology / DMM Monitor uses its own acquisition service.
        previous = QSettings("Metrology", "DMM Meter")
        previous.setFallbacksEnabled(False)
        for key in previous.allKeys():
            settings.setValue(key, previous.value(key))
        settings.setValue("migration/checkedMeter01", True)
        settings.sync()
    return settings


def recordings_directory() -> Path:
    documents = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
    return Path(documents) / APP_NAME / "Recordings"

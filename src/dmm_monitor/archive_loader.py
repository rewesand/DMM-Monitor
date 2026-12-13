"""Prepare a recording and its noise estimates without touching desktop state."""

from concurrent.futures import CancelledError
from dataclasses import dataclass, field
from pathlib import Path
from threading import BoundedSemaphore, Event, Thread

from dmm_monitor.series_presentation import SeriesPresentation
from dmm_monitor.session_data import Session, load_session


@dataclass
class Archive(SeriesPresentation):
    session: Session
    band_noise: dict = field(default_factory=dict)

    @classmethod
    def read(cls, path: Path, cancelled: Event | None = None):
        session = load_session(path, cancelled=cancelled)
        if not session.samples:
            raise ValueError("The selected file contains no readings.")
        archive = cls(session)
        for sample in session.samples:
            if cancelled is not None and cancelled.is_set():
                return None
            archive.feed_noise(sample)
        return archive


class ArchiveReader(Thread):
    """A read-only worker. The GUI takes ownership only after the thread exits."""

    # A replacement may start while an obsolete CSV is still being parsed.
    # Bound simultaneous allocations even if the user repeatedly changes files.
    _slots = BoundedSemaphore(2)

    def __init__(self, path: Path):
        super().__init__(name="DMM archive", daemon=True)
        self.path = path
        self.cancelled = Event()
        self.result = None
        self.error = None

    def run(self):
        try:
            with self._slots:
                if not self.cancelled.is_set():
                    self.result = Archive.read(self.path, self.cancelled)
        except CancelledError:
            return
        except Exception as error:
            self.error = str(error) or type(error).__name__

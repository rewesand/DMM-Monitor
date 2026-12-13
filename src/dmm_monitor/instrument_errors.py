"""Shared connection, protocol and acquisition exceptions."""


class InstrumentError(RuntimeError):
    """A connection, protocol, configuration or restoration error."""


class ReadCancelled(InstrumentError):
    """A requested stop, with no pending response left to consume."""


class OverloadError(InstrumentError):
    """The instrument reported an overload instead of a numeric reading."""


class ExistingBufferError(InstrumentError):
    """The selected acquisition would clear readings that have not been saved."""

    def __init__(self, count):
        self.count = count
        super().__init__(
            f"The 34970A holds {count} earlier readings. Select a backup file before starting a new scan."
        )


class ScanCleanupError(InstrumentError):
    """Scan cleanup failed after some final readings had already been retrieved."""

    def __init__(self, message, readings):
        self.readings = readings
        super().__init__(message)

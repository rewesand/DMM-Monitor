"""Hardware-clocked DCV readings from the 34410A reading memory."""

import math
import time

from dmm_monitor.instruments import InstrumentError


class TimedAcquisition:
    """Run finite timer bursts so a delayed consumer cannot overwrite readings."""

    capacity = 50_000
    max_batch = 2048

    def __init__(self, meter):
        self.meter = meter
        self.active = False
        self.valid = True
        self.period = 0.0
        self.started = 0.0
        self.count = self.index = 0
        self.next_poll = self.deadline = 0.0
        meter._restore.extend(meter._save(("SAMP:TIM", "SAMP:SOUR")))
        border = meter._query("FORM:BORD?").upper()
        if border not in ("NORM", "SWAP"):
            raise InstrumentError(f"Unknown byte order for 34410A readings: {border}")
        self.byte_order = ">" if border == "NORM" else "<"
        meter._write("TRIG:DEL 0;:SAMP:SOUR TIM;:FORM:DATA REAL,64")
        # Configure for multi-sample operation before requesting the minimum interval.
        meter._write("SAMP:COUN 2;:SAMP:TIM MIN")
        meter._errors()
        self.period = meter._number("SAMP:TIM?")
        if self.period <= 0 or meter._query("SAMP:SOUR?").upper() not in ("TIM", "TIMER"):
            raise InstrumentError("The 34410A did not confirm the sample timer settings.")

    def start(self, remaining):
        self.count = min(remaining or self.capacity, self.capacity)
        self.index = 0
        self.meter._write(f"SAMP:COUN {self.count}")
        self.meter._errors()
        # This event register is latched. Events before INIT belong to the previous run.
        self.meter._number("STAT:QUES:EVEN?")
        self.started = time.monotonic()
        self.next_poll = self.started + min(0.05, self.count * self.period)
        self.deadline = self.next_poll + max(3.0, 3 * self.period)
        self.active = True
        self.meter._write("INIT")

    def _remove(self, count):
        # A failed or truncated transfer may already have removed data on the device.
        # Only publish the remaining tail while its sample indices are still known.
        self.valid = False
        values = self.meter._link.remove_doubles(count, self.byte_order)
        # Check latched timing and memory overflow events before publishing timestamps.
        status = int(self.meter._number("STAT:QUES:EVEN?"))
        if status & (4 | 16384):
            raise InstrumentError("The 34410A reported a sample timer error or a buffer overflow.")
        if any(not math.isfinite(value) for value in values):
            raise InstrumentError("The 34410A returned an invalid reading in a sample block.")
        rows = [
            (None, value if abs(value) < 9e36 else None, (self.index + i) * self.period)
            for i, value in enumerate(values)
        ]
        self.index += count
        self.valid = True
        return rows

    def read_batch(self, cancel):
        if cancel.wait(max(0.0, self.next_poll - time.monotonic())):
            return []
        available = self.meter._buffer_count()
        now = time.monotonic()
        if available > self.count - self.index:
            self.valid = False
            raise InstrumentError("The 34410A returned more samples than requested.")
        if not available:
            if now > self.deadline:
                self.meter._errors()
                raise InstrumentError("Timed out waiting for samples in the 34410A buffer.")
            self.next_poll = now + min(0.025, max(self.period, 0.001))
            return []
        count = min(self.max_batch, available)
        rows = self._remove(count)
        self.next_poll = (
            now if count < available else now + min(0.05, (self.count - self.index) * self.period)
        )
        self.deadline = self.next_poll + max(3.0, 3 * self.period)
        if self.index == self.count:
            self.active = False
            self.meter._errors()
        return rows

    def stop(self):
        """Stop the timer and yield all already completed conversions."""
        if self.active:
            self.meter._write("ABOR")
            self.active = False
            try:
                available = self.meter._buffer_count()
                while available and self.valid:
                    count = min(available, self.max_batch)
                    yield self._remove(count)
                    available -= count
            finally:
                if not self.valid:
                    available = self.meter._buffer_count()
                    while available:
                        count = min(available, self.max_batch)
                        self.meter._link.remove_doubles(count, self.byte_order)
                        available -= count
                self.meter._errors()

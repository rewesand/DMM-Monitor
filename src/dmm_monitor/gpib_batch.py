"""Short 34401A DC voltage bursts over GPIB. The meter returns values without timestamps."""

import math

from dmm_monitor.instrument_errors import InstrumentError
from dmm_monitor.transport import gpib_instrument


class GpibBatch:
    # About 80 ms with the 34401A display on. Keep pause and stop responsive.
    capacity = 32

    @classmethod
    def prepare(cls, meter, actual, limit, pause):
        if (
            meter.model != "34401A"
            or pause
            or limit == 1
            or actual.function != "VOLT:DC"
            or actual.nplc != 0.02
            or actual.range_value is None
            or not gpib_instrument(meter.resource)
        ):
            return None
        return cls(meter, min(limit or cls.capacity, cls.capacity))

    def __init__(self, meter, size):
        self.meter = meter
        self.size = 0
        # configure() saved the previous delay and sample count for stop().
        # Leave DISP untouched.
        meter._write("TRIG:DEL 0")
        self.set_size(size)
        if meter._number("TRIG:DEL?") != 0 or meter._number("TRIG:DEL:AUTO?") != 0:
            raise InstrumentError("The 34401A did not confirm zero trigger delay.")

    def set_size(self, size):
        if size == self.size:
            return
        self.meter._write(f"SAMP:COUN {size}")
        self.meter._errors()
        if self.meter._number("SAMP:COUN?") != size:
            raise InstrumentError(f"The 34401A did not confirm a sample count of {size}.")
        self.size = size

    def read(self):
        # Read one complete ASCII response per trigger without retrying.
        reply = self.meter._query("READ?", self.meter._timeout)
        fields = reply.removesuffix(",").split(",")
        if len(fields) != self.size:
            raise InstrumentError(f"Expected {self.size} readings from the 34401A, received {len(fields)}.")
        try:
            values = [float(field) for field in fields]
        except ValueError as exc:
            raise InstrumentError("Invalid numeric reading in a 34401A batch.") from exc
        if not all(map(math.isfinite, values)):
            raise InstrumentError("Nonfinite reading in a 34401A batch.")
        return [(None, None if abs(value) >= 9e36 else value, None) for value in values]

"""Exercise the acquisition worker and 34401A driver against an in-memory SCPI link."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from itertools import pairwise
from types import SimpleNamespace

import pytest

from dmm_monitor import acquisition
from dmm_monitor.instruments import Instrument, InstrumentError
from dmm_monitor.session_data import load_session

GPIB = "GPIB0::22::INSTR"
DCV = {
    "function": "VOLT:DC",
    "range_value": 0.1,
    "nplc": 0.02,
    "autozero": False,
    "high_impedance": True,
    "pause": 0,
    "count": 33,
    "record_csv": False,
}


class Bench:
    """The pending READ? returns exactly the programmed number of signed ASCII values."""

    def __init__(self, directory, resource=GPIB, *, auto_delay=False):
        self.worker = acquisition.Link({"model": "34401A", "resource": resource}, directory)
        self.meter = Instrument(
            self,
            "HEWLETT-PACKARD,34401A,0,10-5-2",
            "34401A",
            resource,
            serial_link=resource.startswith("COM"),
        )
        self.original = {
            "FUNC": '"VOLT:DC"',
            "CALC:STAT": 0,
            "SAMP:COUN": 7,
            "TRIG:COUN": 3,
            "TRIG:SOUR": "BUS",
            "TRIG:DEL:AUTO": int(auto_delay),
            "TRIG:DEL": 0 if auto_delay else 0.125,
            "VOLT:DC:RANG": 10,
            "VOLT:DC:RANG:AUTO": 0,
            "VOLT:DC:NPLC": 10,
            "INP:IMP:AUTO": 0,
            "ZERO:AUTO": 1,
            "RES:RANG": 1000,
            "RES:RANG:AUTO": 0,
            "RES:NPLC": 10,
        }
        self.state = self.original.copy()
        self.reads = []
        self.on_read = None
        self.clock = 100.0

    def write(self, commands):
        for command in commands.split(";"):
            key, value = command.lstrip(":").split(" ", 1)
            assert key in self.original, f"Unexpected write: {command}"
            if key == "TRIG:DEL" or key.endswith(":RANG"):
                self.state[key + ":AUTO"] = 0
            if key not in ("FUNC", "TRIG:SOUR"):
                value = float({"ON": "1", "OFF": "0"}.get(value, value))
            self.state[key] = value

    def query(self, command, timeout):
        if command == "SYST:ERR?":
            return '+0,"No error"'
        if command == "READ?":
            first = sum(self.counts) + 1
            self.reads.append(self.state.copy())
            n = int(self.state["SAMP:COUN"])
            self.clock += n * 0.002
            fields = [f"{(i if i % 2 else -i) * 1e-6:+.8E}" for i in range(first, first + n)]
            if self.on_read:
                self.on_read(fields)
            return ",".join(fields)
        value = self.state[command.removesuffix("?")]
        if command.endswith("COUN?"):
            return f"{value:+.0f}"
        if command.endswith(("NPLC?", "DEL?", "RANG?")):
            return f"{value:+.8E}"
        return str(value) if isinstance(value, str) else f"{value:.0f}"

    @property
    def counts(self):
        return [int(state["SAMP:COUN"]) for state in self.reads]

    def acquire(self, **options):
        self.worker.acquire(self.meter, {**DCV, **options})

    def groups(self):
        return [data for name, data in self.worker.events.queue if name == "samples"]


@pytest.mark.parametrize(("count", "sizes"), [(7, [7]), (33, [32, 1]), (65, [32, 32, 1])])
def test_batched_readings_and_recording(tmp_path, monkeypatch, count, sizes):
    bench = Bench(tmp_path)

    def now():
        return datetime.fromtimestamp(1_700_000_000 + bench.clock, UTC)

    # A synthetic two milliseconds per conversion avoids platform clock resolution effects.
    monkeypatch.setattr(acquisition, "time", SimpleNamespace(monotonic=lambda: bench.clock))
    monkeypatch.setattr(acquisition, "datetime", SimpleNamespace(now=now))

    def overload(fields):
        if len(bench.reads) == 1:
            fields[2] = "+9.90000000E+37"

    bench.on_read = overload
    bench.acquire(count=count, record_csv=True)
    assert bench.counts == sizes
    assert bench.state == bench.original
    for state in bench.reads:
        assert state["TRIG:SOUR"] == "IMM" and state["TRIG:COUN"] == 1
        assert state["TRIG:DEL"] == state["TRIG:DEL:AUTO"] == 0
        assert state["VOLT:DC:RANG"] == 0.1 and state["VOLT:DC:RANG:AUTO"] == 0
        assert state["VOLT:DC:NPLC"] == 0.02

    events = bench.worker.events.queue
    assert events[0][0] == "started" and events[-1][0] == "stopped"
    path, session_id, settings, requested, timing = events[0][1]
    assert settings[None].nplc == 0.02 and requested["count"] == count
    assert [len(group) for group in bench.groups()] == sizes
    samples = [s for group in bench.groups() for s in group]
    assert samples[2].overload and samples[2].value is None
    for i, sample in enumerate(samples, 1):
        if i != 3:
            assert not sample.overload
            assert sample.value == pytest.approx((i if i % 2 else -i) * 1e-6)
        assert sample.instrument_time is None
        assert 0 <= sample.elapsed_s < count * 0.002
    assert all(a.timestamp < b.timestamp and a.elapsed_s < b.elapsed_s for a, b in pairwise(samples))

    session = load_session(path)
    assert session.session_id == session_id
    for metadata in (timing, session.metadata):
        assert metadata["timestamp_source"] == "read_batch_estimated"
        assert metadata["batch_size"] == sizes[0]
    assert [s.value for s in session.samples] == [s.value for s in samples]
    assert all(s.instrument_time is None for s in session.samples)


@pytest.mark.parametrize(
    ("resource", "options"),
    [
        ("COM7", {}),
        (GPIB, {"range_value": "AUTO"}),
        (GPIB, {"nplc": 0.2}),
        (GPIB, {"count": 1}),
        (GPIB, {"pause": 0.001}),
        (GPIB, {"function": "RES", "range_value": 100, "high_impedance": None}),
    ],
)
def test_ineligible_run_keeps_single_reads(tmp_path, resource, options):
    bench = Bench(tmp_path, resource)
    config = {"count": 3, **options}
    bench.acquire(**config)
    assert bench.counts == [1] * config["count"]
    assert all(state["TRIG:DEL:AUTO"] == 1 for state in bench.reads)
    assert len(bench.worker.events.queue[0][1]) == 4
    assert [len(group) for group in bench.groups()] == bench.counts
    assert bench.state == bench.original


@pytest.mark.parametrize(
    ("command", "register", "programmed", "invalid"),
    [
        ("VOLT:DC:NPLC?", "VOLT:DC:NPLC", 0.02, "+2.00000000E-01"),
        ("TRIG:DEL?", "TRIG:DEL", 0, "+1.25000000E-01"),
        ("TRIG:DEL:AUTO?", "TRIG:DEL", 0, "1"),
        ("SAMP:COUN?", "SAMP:COUN", 32, "+1"),
        ("SYST:ERR?", "SAMP:COUN", 32, '-222,"Data out of range"'),
    ],
)
def test_rejected_batch_setup_restores_without_reading(
    tmp_path, monkeypatch, command, register, programmed, invalid
):
    bench = Bench(tmp_path)
    query = bench.query

    def reject(request, timeout):
        if request == command and bench.state[register] == programmed:
            return invalid
        return query(request, timeout)

    monkeypatch.setattr(bench, "query", reject)
    with pytest.raises(InstrumentError):
        bench.acquire()
    assert not bench.reads and not bench.groups()
    assert bench.state == bench.original


def test_rejected_single_sample_tail_does_not_trigger_another_batch(tmp_path, monkeypatch):
    bench = Bench(tmp_path)
    query = bench.query

    def reject(request, timeout):
        if request == "SAMP:COUN?" and bench.reads and bench.state["SAMP:COUN"] == 1:
            return "+32"
        return query(request, timeout)

    monkeypatch.setattr(bench, "query", reject)
    with pytest.raises(InstrumentError):
        bench.acquire()
    assert bench.counts == [32]
    assert [len(group) for group in bench.groups()] == [32]
    assert bench.state == bench.original


@pytest.mark.parametrize(
    ("count", "reply"),
    [(34, "+1.00000000E-04"), (34, "+1,+2,+3"), (34, "+1,invalid"), (34, "NaN,-2"), (1, "+1,+2")],
)
def test_bad_reply_discards_entire_group_without_retry(tmp_path, count, reply):
    bench = Bench(tmp_path)

    def corrupt(fields):
        if sum(bench.counts) == count:
            fields[:] = reply.split(",")

    bench.on_read = corrupt
    with pytest.raises(InstrumentError):
        bench.acquire(count=count)
    assert bench.counts == ([1] if count == 1 else [32, 2])
    assert [len(group) for group in bench.groups()] == bench.counts[:-1]
    assert bench.state == bench.original


def test_unbounded_cancel_keeps_complete_in_flight_packet_and_allows_reconfiguration(tmp_path):
    bench = Bench(tmp_path, auto_delay=True)
    bench.on_read = lambda fields: bench.worker.cancel.set()
    bench.acquire(count=0)
    assert bench.counts == [32]
    assert [len(group) for group in bench.groups()] == [32]
    assert bench.worker.events.queue[-1][0] == "stopped"
    assert bench.state == bench.original

    bench.worker.cancel.clear()
    bench.on_read = None
    bench.acquire(count=2, nplc=0.2)
    assert bench.counts == [32, 1, 1]
    assert all(state["TRIG:DEL:AUTO"] == 1 for state in bench.reads[1:])
    assert bench.state == bench.original


def test_hold_between_reads_keeps_remaining_count(tmp_path):
    bench = Bench(tmp_path)
    worker = bench.worker

    def hold(fields):
        if len(bench.reads) == 1:
            worker.pause_requested.set()

    bench.on_read = hold
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(bench.acquire)
        try:
            assert worker.events.get(timeout=2)[0] == "started"
            name, chunk = worker.events.get(timeout=2)
            assert name == "samples" and len(chunk) == 32
            assert worker.events.get(timeout=2) == ("acquisition_hold", True)
            assert bench.counts == [32]
            worker.pause_requested.clear()
            future.result(timeout=2)
        finally:
            worker.cancel.set()
            worker.pause_requested.clear()
    assert bench.counts == [32, 1]
    assert worker.events.get_nowait() == ("acquisition_hold", False)
    (tail,) = bench.groups()
    assert len(tail) == 1 and tail[0].scan_epoch_s > chunk[-1].scan_epoch_s
    assert bench.state == bench.original

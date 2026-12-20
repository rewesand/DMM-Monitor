"""Fast 34401A readings keep their host clocks across the packed history boundary."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from dmm_monitor import sample_store
from dmm_monitor.monitor_api import _readings
from dmm_monitor.session_data import CsvRecorder, Sample, Session, load_session


def _sample():
    return Sample(
        datetime(2026, 10, 25, 2, 30, 0, 123456, tzinfo=timezone(timedelta(hours=2), "CEST")),
        1.0,
        "34401A",
        "VOLT:DC",
        "10 V",
        "V",
        elapsed_s=0.0,
        nplc=0.02,
        autozero=False,
    )


def test_packed_host_time_survives_history_api_and_csv(monkeypatch, tmp_path):
    monkeypatch.setattr(sample_store, "_RECENT_BLOCKS", 1)
    history = Session("run")
    base = _sample()
    original = []
    for i in range(2100):
        elapsed = i / 410 + (0.25 if i >= 1024 else 0.0)
        row = replace(
            base,
            timestamp=base.timestamp + timedelta(seconds=elapsed),
            elapsed_s=elapsed,
            value=None if i == 1023 else i / 1000,
            overload=i == 1023,
            scan_epoch_s=0.25 if i >= 1024 else 0.0,
        )
        original.append(history.append(row))

    assert isinstance(history.samples, sample_store.SampleOrder)
    assert history.samples[0] is not original[0]
    assert history.samples[-1] is original[-1]
    assert history.series() == original
    assert history.stats().count == len(original) - 1
    assert history.stats().overload_count == 1
    assert history.nearest(original[0].key, original[1017].elapsed_s) == original[1017]

    page = {"session_id": "run", "offset": "1010", "limit": "1050"}
    reference = SimpleNamespace(session_id="run", samples=original)
    assert _readings(SimpleNamespace(session=history), page) == _readings(
        SimpleNamespace(session=reference), page
    )

    path = tmp_path / "readings.csv"
    with CsvRecorder(path) as output:
        output.append_many(history.samples)
    assert list(load_session(path).samples) == original


@pytest.mark.parametrize(
    "change",
    [
        {"model": "34410A"},
        {"mode": "VOLT:AC"},
        {"range_label": "AUTO"},
        {"nplc": 0.2},
        {"instrument_time": 0.0},
        {"elapsed_s": None},
    ],
)
def test_other_host_readings_keep_existing_storage(change):
    history = Session()
    history.append(replace(_sample(), **change))
    assert isinstance(history.samples, list)

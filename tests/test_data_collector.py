from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

import lib.Data_collector as collector_module
from lib.Data_collector import Data_collector
from lib.Data_rr import Data_rr


@pytest.fixture
def collector():
    worker = Data_collector(
        address=None,
        display_graph=False,
        capture_ecg=False,
        save_current_time=False,
        output_filename='',
        setting_values={'representation_type': 0, 'display_states': False},
    )
    worker.data_rr = Data_rr()
    return worker


@pytest.mark.parametrize(('payload', 'heart_rate'), [
    ('10 48 00 04', 72),
    ('11 2c 01 00 04', 300),
    ('18 48 34 12 00 04', 72),
    ('1b 2c 01 34 12 00 04', 300),
])
def test_parse_rr_respects_optional_fields(collector, payload, heart_rate):
    collector.parse_rr(None, bytearray.fromhex(payload))

    assert collector.data_rr.hr_values == [heart_rate]
    assert collector.data_rr.rr_values == [1000.0]


def test_parse_rr_expands_beats_in_order_and_backdates_timestamps(collector, monkeypatch):
    received_at = datetime(2025, 1, 1, 12, 0, 10)
    monkeypatch.setattr(collector_module, 'ts', SimpleNamespace(time=received_at.timestamp))
    collector.save_current_time = True
    collector.setting_values.update(representation_type=1, rr_window=10)

    # RR ticks in oldest-to-newest order: 1024, 992, 960.
    collector.parse_rr(None, bytearray.fromhex('10 3e 00 04 e0 03 c0 03'))

    assert collector.data_rr.hr_values == [62, 62, 62]
    assert collector.data_rr.rr_values == [1000.0, 968.75, 937.5]
    assert collector.data_rr.time == pytest.approx([-1.90625, -0.9375, 0.0])
    assert collector.data_rr.current_time == [
        (received_at - timedelta(seconds=1.90625)).time(),
        (received_at - timedelta(seconds=0.9375)).time(),
        received_at.time(),
    ]
    assert collector.data_rr.std == pytest.approx([0.0, 15.625, 25.515518])


def test_parse_rr_averages_in_milliseconds(collector):
    collector.setting_values['average_rr'] = True
    collector.parse_rr(None, bytearray.fromhex('10 3d 00 04 e0 03'))

    assert len(collector.data_rr.time) == 1
    assert collector.data_rr.hr_values == [61]
    assert collector.data_rr.rr_values == [984.375]
    assert collector.data_rr.current_time == []


@pytest.mark.parametrize('payload', [
    '',                       # No flags.
    '00 48',                  # Heart rate only; no RR flag.
    '08 48 34 12',            # Energy expended but no RR flag.
    '11 2c',                  # Truncated UINT16 heart rate.
    '18 48 34',               # Truncated energy expended.
    '10 48',                  # RR flag without an interval.
    '10 48 00',               # No complete interval.
    '10 48 00 04 ff',         # Complete interval followed by a truncated one.
])
def test_parse_rr_ignores_packets_without_valid_rr_data(collector, payload):
    collector.parse_rr(None, bytearray.fromhex(payload))

    assert collector.data_rr.time == []
    assert collector.data_rr.hr_values == []
    assert collector.data_rr.rr_values == []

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


def test_parse_rr_expands_milliseconds_and_backdates_beats(collector, monkeypatch):
    monkeypatch.setattr(collector_module, 'ts', SimpleNamespace(time=lambda: 100.0))
    collector.setting_values.update(representation_type=1, rr_window=10)

    # RR ticks in oldest-to-newest order: 1024, 992, 960.
    collector.parse_rr(None, bytearray.fromhex('10 3e 00 04 e0 03 c0 03'))

    assert collector.data_rr.hr_values == [62, 62, 62]
    assert collector.data_rr.rr_values == [1000.0, 968.75, 937.5]
    assert collector.data_rr.time == pytest.approx([-1.90625, -0.9375, 0.0])
    assert collector.data_rr.std == pytest.approx([0.0, 15.625, 25.515518])


def test_parse_rr_averages_in_milliseconds(collector):
    collector.setting_values['average_rr'] = True
    collector.parse_rr(None, bytearray.fromhex('10 3d 00 04 e0 03'))

    assert len(collector.data_rr.time) == 1
    assert collector.data_rr.hr_values == [61]
    assert collector.data_rr.rr_values == [984.375]

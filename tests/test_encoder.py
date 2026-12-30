"""Encoder CPR helpers: datasheet formula and count recovery from firmware rpm telemetry."""

import numpy as np
import pytest

from motor_tuner.math.encoder import CountAccumulator, counts_from_rpm, cpr_from_datasheet, firmware_line


def fw_rpm(counts: int, tpr: float, dt_ms: int) -> float:
    """What PID_TEST.cpp prints: (Δcounts / TICKS_PER_REV) * (60 / dt), 2 decimals."""
    return round(counts / tpr * 60.0 / (dt_ms / 1000.0), 2)


def test_datasheet_formula():
    assert cpr_from_datasheet(11, 4, 17) == 748
    assert cpr_from_datasheet(12, 4, 30) == 1440
    assert cpr_from_datasheet(500, 1, 1) == 500
    with pytest.raises(ValueError):
        cpr_from_datasheet(0, 4, 1)


@pytest.mark.parametrize("dt_ms", [50, 51, 52, 53])
@pytest.mark.parametrize("counts", [-37, -1, 0, 1, 2, 5, 13, 40])
def test_counts_recovered_exactly(counts, dt_ms):
    assert counts_from_rpm(fw_rpm(counts, 748.0, dt_ms), 748.0) == counts


def test_hand_turn_measures_true_cpr_with_wrong_firmware_constant():
    """Wheel really has 1440 counts/rev, firmware assumes 748: 10 turns must give 1440."""
    true_cpr, fw_tpr, turns = 1440, 748.0, 10
    rng = np.random.default_rng(3)
    total = true_cpr * turns
    acc = CountAccumulator(1, fw_tpr)
    done = 0
    while done < total:                       # uneven hand speed, loop period jitter 50-52 ms
        n = int(min(total - done, rng.integers(0, 25)))
        acc.add([fw_rpm(n, fw_tpr, int(rng.integers(50, 53)))])
        done += n
    assert acc.counts[0] == total
    assert acc.cpr(0, turns) == pytest.approx(true_cpr)
    assert acc.revolutions(0) == pytest.approx(total / fw_tpr)


def test_direction_ignored_and_idle_motor_reports_none():
    acc = CountAccumulator(2, 748.0)
    for _ in range(20):
        acc.add([fw_rpm(-15, 748.0, 50), 0.0])
    assert acc.cpr(0, 300 / 748) == pytest.approx(748)
    assert acc.cpr(1, 1) is None


def test_firmware_line():
    assert firmware_line(1440.2) == "const float TICKS_PER_REV = 1440.0f;"

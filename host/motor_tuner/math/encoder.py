"""
PID Tuner — Encoder resolution (CPR) helpers

The PID test firmware does not send raw encoder counts. It sends speed computed as

    rpm = (Δcounts / TICKS_PER_REV) * (60 / dt)          dt = actual loop time (≥ 50 ms)

printed with 2 decimals. Δcounts is an integer, so it can be recovered exactly from
each rpm sample: try the possible loop times (50, 51, 52 … ms) and keep the one that
gives the closest whole number of counts. Summing those over a hand-turned wheel
of known turns gives the true counts per revolution.
"""

from __future__ import annotations

QUADRATURE_EDGES = {"x4": 4, "x2": 2, "x1": 1}


def cpr_from_datasheet(ppr: float, edges: int = 4, gear_ratio: float = 1.0) -> float:
    """Counts per output-shaft revolution: pulses per motor rev × counted edges × gearbox ratio.

    Example: 11-pulse Hall encoder, x4 quadrature, 17:1 gearbox → 11 × 4 × 17 = 748.
    """
    if ppr <= 0 or edges <= 0 or gear_ratio <= 0:
        raise ValueError("PPR, edges and gear ratio must be positive")
    return float(ppr) * edges * float(gear_ratio)


def counts_from_rpm(rpm: float, ticks_per_rev: float, sample_ms: int = 50, jitter_ms: int = 4) -> int:
    """Encoder counts in one telemetry sample, recovered from the reported rpm.

    `ticks_per_rev` is the firmware's constant (TICKS_PER_REV). The loop period may be a few
    ms longer than `sample_ms`; the candidate period giving the most integral count wins.
    """
    if rpm == 0:
        return 0
    best_n, best_err = 0, float("inf")
    for ms in range(sample_ms, sample_ms + jitter_ms + 1):
        x = rpm * ticks_per_rev * (ms / 1000.0) / 60.0
        n = round(x)
        err = abs(x - n)
        if err < best_err - 1e-9:
            best_n, best_err = n, err
    return int(best_n)


class CountAccumulator:
    """Running encoder count per motor, fed with telemetry rpm samples."""

    def __init__(self, n_motors: int, ticks_per_rev: float, sample_ms: int = 50):
        self.ticks_per_rev = float(ticks_per_rev)
        self.sample_ms = int(sample_ms)
        self.counts = [0] * n_motors
        self.samples = 0

    def add(self, rpm: list[float]):
        for i, v in enumerate(rpm[: len(self.counts)]):
            self.counts[i] += counts_from_rpm(v, self.ticks_per_rev, self.sample_ms)
        self.samples += 1

    def revolutions(self, i: int) -> float:
        """Turns as the firmware sees them (with its TICKS_PER_REV)."""
        return self.counts[i] / self.ticks_per_rev

    def cpr(self, i: int, turns: float) -> float | None:
        """Measured counts per revolution after `turns` real turns (direction ignored)."""
        if turns <= 0 or self.counts[i] == 0:
            return None
        return abs(self.counts[i]) / turns


def firmware_line(cpr: float) -> str:
    return f"const float TICKS_PER_REV = {round(cpr):d}.0f;"

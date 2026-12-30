"""
PID Tuner — Tuning Algorithms
SIMC, IMC, AMIGO, Cohen-Coon, Ms-targeted robustness tuning, gain scheduling.
Relay / Ziegler-Nichols tuning lives in identify.relay_autotune + zn_from_relay.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal

from .identify import (
    KI_MAX,
    KP_MAX,
    FOPDTModel,
    amigo,
    cohen_coon,
    common_tau_c,
    imc_lambda,
    ms_search_tau_c,
    simc_pi,
    stability_margins,
)

# ─── Tuning Methods ──────────────────────────────────────────────────────


@dataclass
class TuningMethod:
    """Description of an available tuning method."""
    name: str
    description: str
    supports_robustness_target: bool = True


TUNING_METHODS = {
    "SIMC": TuningMethod("SIMC", "Skogestad IMC — robust, simple, industry standard", True),
    "IMC": TuningMethod("IMC / Lambda", "Internal Model Control — speed set by the lambda factor", True),
    "AMIGO": TuningMethod("AMIGO", "Approximate M-constrained Integral Gain Optimization", True),
    "ZN": TuningMethod("Ziegler-Nichols", "Classic oscillation-based tuning (requires relay test)", False),
    "CC": TuningMethod("Cohen-Coon", "FOPDT-based, aggressive; for processes with large dead time", True),
    "RELAY": TuningMethod("Relay Auto-tune", "Relay feedback → Ku, Pu → ZN / Tyreus-Luyben", False),
}


@dataclass
class TuningResult:
    """Complete tuning result."""
    method: str
    Kp: float
    Ki: float
    Kd: float
    Tf: float               # Derivative filter time constant (s)
    FF: float               # Feed-forward gain (PWM/rpm)
    Offset: float           # Dead-band offset (PWM)
    tau_c: float            # Closed-loop time constant used (s)
    gain_margin_db: float
    phase_margin_deg: float
    delay_margin_s: float
    Ms: float               # Sensitivity peak
    robustness_target: str  # Description of the robustness target


def _result(method: str, model: FOPDTModel, Kp: float, Ki: float, Kd: float, Tf: float,
            tau_c: float, desc: str, h: float = 0.0) -> TuningResult:
    gm, pm, dm, Ms = stability_margins(model.K, model.tau, model.L, Kp, Ki, Kd, Tf, h=h)
    FF = min(1.0 / model.K, 10.0) if model.K > 0 else 0.0
    return TuningResult(method=method, Kp=Kp, Ki=Ki, Kd=Kd, Tf=Tf, FF=FF, Offset=model.pwm0,
                        tau_c=tau_c, gain_margin_db=gm, phase_margin_deg=pm, delay_margin_s=dm,
                        Ms=Ms, robustness_target=desc)


# ─── Core Tuning Functions ───────────────────────────────────────────────

def tune_pi(
    model: FOPDTModel,
    method: Literal["SIMC", "IMC", "AMIGO", "ZN", "CC", "RELAY"] = "SIMC",
    robustness: dict | None = None,
    kp_max: float = KP_MAX,
    ki_max: float = KI_MAX,
    h: float = 0.0,
) -> TuningResult:
    """
    PI gains for a FOPDT model.

    robustness keys: "tau_c_factor" (SIMC, default 0.5), "lambda_factor" (IMC, default 1.0).
    h: controller sample period (0 = continuous). With h > 0 the model's L is the dead time identified
    from the sampled speed; the tuning rules then use L + h/2 (the PWM hold) and the margins are
    those of the exact sampled loop.
    """
    K, tau, L = model.K, model.tau, model.L + h / 2.0
    rob = robustness or {}

    if method == "SIMC":
        f = rob.get("tau_c_factor", 0.5)
        Kp, Ki = simc_pi(K, tau, L, tau_c_factor=f, kp_max=kp_max, ki_max=ki_max)
        return _result("SIMC", model, Kp, Ki, 0.0, 0.0, max(2.0 * L, f * tau), f"SIMC tau_c_factor={f}", h)
    if method == "IMC":
        lam = rob.get("lambda_factor", 1.0)
        Kp, Ki = imc_lambda(K, tau, L, lambda_factor=lam, kp_max=kp_max, ki_max=ki_max)
        return _result("IMC", model, Kp, Ki, 0.0, 0.0, lam * (tau + L), f"IMC lambda={lam}", h)
    if method == "AMIGO":
        Kp, Ki = amigo(K, tau, L, kp_max=kp_max, ki_max=ki_max)
        return _result("AMIGO", model, Kp, Ki, 0.0, 0.0, Kp / Ki * 0.5 if Ki else tau, "AMIGO", h)
    if method == "CC":
        Kp, Ki = cohen_coon(K, tau, L, kp_max=kp_max, ki_max=ki_max)
        return _result("CC", model, Kp, Ki, 0.0, 0.0, Kp / Ki * 0.5 if Ki else tau, "Cohen-Coon", h)
    if method == "ZN":
        raise NotImplementedError("ZN requires a relay test: use relay_autotune() + zn_from_relay().")
    if method == "RELAY":
        raise NotImplementedError("Use relay_autotune() first, then zn_from_relay().")
    raise ValueError(f"Unknown method: {method}")


def tune_pid(
    model: FOPDTModel,
    method: Literal["SIMC", "IMC", "AMIGO"] = "SIMC",
    robustness: dict | None = None,
    Tf: float = 0.01,
    kp_max: float = KP_MAX,
    ki_max: float = KI_MAX,
    kd_max: float = 2.0,
    h: float = 0.0,
) -> TuningResult:
    """PID gains: PI part from `method`, derivative Td = tau/2 with filter Tf."""
    pi = tune_pi(model, method, robustness, kp_max, ki_max, h)
    Kd = min(pi.Kp * model.tau / 2.0, kd_max)
    r = _result(method + "-PID", model, pi.Kp, pi.Ki, Kd, Tf, pi.tau_c, pi.robustness_target + " + D", h)
    return r


def tune_for_robustness(
    model: FOPDTModel,
    Ms_target: float = 1.6,
    method: Literal["SIMC", "IMC"] = "SIMC",
    kp_max: float = KP_MAX,
    ki_max: float = KI_MAX,
    h: float = 0.0,
) -> TuningResult:
    """
    Gains that achieve a target sensitivity peak Ms — the recommended production
    approach (tune for robustness, not speed). With h > 0 the Ms is that of the exact
    sampled loop the firmware runs (see tune_pi for how L is read).
    """
    K, tau, L_id = model.K, model.tau, model.L
    L = L_id + h / 2.0
    if method == "SIMC":
        tau_c = ms_search_tau_c(K, tau, L_id, Ms_target, h)
        Kp, Ki = simc_pi(K, tau, L, tau_c=tau_c, kp_max=kp_max, ki_max=ki_max)
    elif method == "IMC":
        lo, hi = 0.0, 10.0
        for _ in range(40):
            lam = (lo + hi) / 2
            kp, ki = imc_lambda(K, tau, L, lam, kp_max=float("inf"), ki_max=float("inf"))
            gm, pm, _, ms = stability_margins(K, tau, L_id if h else L, kp, ki, h=h)
            if gm < 0 or pm < 0 or ms > Ms_target:
                lo = lam
            else:
                hi = lam
        Kp, Ki = imc_lambda(K, tau, L, hi, kp_max, ki_max)
        tau_c = hi * (tau + L)
    else:
        raise ValueError(f"Unknown method: {method}")
    return _result(f"{method}-Ms{Ms_target}", model, Kp, Ki, 0.0, 0.0, tau_c, f"Ms={Ms_target}", h)


# ─── Auto-Tune Configuration ─────────────────────────────────────────────

@dataclass
class AutoTuneConfig:
    """
    Configuration for the full auto-tune sequence (see motor_tuner.procedures).

    Defaults reproduce the proven motor_calibrate.py workflow: open-loop steps,
    adaptive low-speed levels, PI tuning, closed-loop verification with detuning,
    then a feed-forward speed-up pass.
    """
    method: Literal["Ms-target", "SIMC", "SIMC-common", "IMC", "AMIGO", "CC"] = "Ms-target"
    # 1.4: with 50 ms sampling and encoder steps, 1.6 already gives 2-count ripple and leaves no room for FF
    Ms_target: float = 1.4
    tau_c_factor: float = 0.25        # SIMC: tau_c >= tau_c_factor * tau
    tau_c_L_mult: float = 1.25        # SIMC: tau_c >= tau_c_L_mult * L
    lambda_factor: float = 1.0        # IMC
    test_pwms: tuple[int, ...] = (150, 180, 210)
    test_duration: float = 2.5        # s per step
    settle_stop: float = 1.5          # s to coast to rest between steps
    sample_dt: float = 0.05           # telemetry period (s), must match firmware
    verify_rpm: float = 30.0
    ripple_max_rpm: float = 3.5      # 2 encoder counts at 748 CPR / 50 ms is 3.2 rpm
    max_overshoot_pct: float = 5.0
    detune_factor: float = 0.75
    max_detune_rounds: int = 3
    ff_scale: float = 0.0             # starting FF as a fraction of 1/K (0 = dead-band offset only)
    ff_speedup: tuple[float, ...] = (0.4, 0.7, 1.0)
    adaptive_levels: bool = True
    refine_rpms: tuple[float, ...] = (15.0, 35.0)
    min_test_pwm: int = 40
    max_test_pwm: int = 250
    reverse: bool = True              # also tune the reverse gain set
    kp_max: float = 50.0
    ki_max: float = 500.0
    sweep_speeds: tuple[float, ...] = (10.0, 20.0, 30.0, 50.0, 70.0, 100.0)
    sweep_spread_rpm: float = 2.5
    sweep_after_autotune: bool = False


def tune_from_config(model: FOPDTModel, config: AutoTuneConfig,
                     tau_c: float | None = None) -> TuningResult:
    """PI gains for one plant according to an AutoTuneConfig.
    `tau_c` is the shared closed-loop time constant used by method 'SIMC-common'."""
    caps = dict(kp_max=config.kp_max, ki_max=config.ki_max, h=config.sample_dt)
    h = config.sample_dt
    if config.method == "Ms-target":
        return tune_for_robustness(model, config.Ms_target, **caps)
    if config.method == "SIMC-common":
        if tau_c is None:
            tau_c = common_tau_c([replace(model, L=model.L + h / 2)], config.tau_c_factor, config.tau_c_L_mult)
        Kp, Ki = simc_pi(model.K, model.tau, model.L + h / 2, tau_c=tau_c,
                         kp_max=config.kp_max, ki_max=config.ki_max)
        return _result("SIMC-common", model, Kp, Ki, 0.0, 0.0, tau_c, f"shared tau_c={tau_c:.3f}s", h)
    robustness = {"tau_c_factor": config.tau_c_factor, "lambda_factor": config.lambda_factor}
    return tune_pi(model, config.method, robustness, **caps)


# ─── Gain Scheduling ─────────────────────────────────────────────────────

@dataclass
class GainSchedule:
    """Gain scheduling for nonlinear plants: [(rpm_threshold, gains), ...] ascending."""
    breakpoints: list[tuple[float, TuningResult]]

    def get_gains(self, rpm: float) -> TuningResult:
        """Linearly interpolated gains for the given speed."""
        if not self.breakpoints:
            return TuningResult("schedule", 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, "")
        for i, (threshold, gains) in enumerate(self.breakpoints):
            if rpm <= threshold:
                if i == 0:
                    return gains
                prev_threshold, prev_gains = self.breakpoints[i - 1]
                t = (rpm - prev_threshold) / (threshold - prev_threshold)
                return self._interpolate(prev_gains, gains, t)
        return self.breakpoints[-1][1]

    @staticmethod
    def _interpolate(a: TuningResult, b: TuningResult, t: float) -> TuningResult:
        return TuningResult(
            method=f"interp({a.method},{b.method})",
            Kp=a.Kp + t * (b.Kp - a.Kp),
            Ki=a.Ki + t * (b.Ki - a.Ki),
            Kd=a.Kd + t * (b.Kd - a.Kd),
            Tf=a.Tf + t * (b.Tf - a.Tf),
            FF=a.FF + t * (b.FF - a.FF),
            Offset=a.Offset + t * (b.Offset - a.Offset),
            tau_c=a.tau_c + t * (b.tau_c - a.tau_c),
            gain_margin_db=0, phase_margin_deg=0, delay_margin_s=0, Ms=0,
            robustness_target="interpolated",
        )

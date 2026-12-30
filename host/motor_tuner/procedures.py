"""
PID Tuner — Test Procedures (autotune, step test, speed sweep)

Procedures run in a background thread and drive the motors through a
``QtTransportBridge``. Time is measured in telemetry frames (one per firmware
sample period), so they work identically against real hardware and against
the simulator running faster than real time.

The autotune reproduces the proven motor_calibrate.py sequence:
  1. open-loop steps at the test PWMs (+ adaptive low-speed levels) per motor/direction
  2. FOPDT identification (K, pwm0, tau, L)
  3. PI gains (Ms-target / SIMC / shared-tau_c SIMC / IMC / AMIGO / CC)
  4. closed-loop verification, detuning on overshoot or ripple
  5. feed-forward speed-up: keep the fastest FF fraction that stays within limits
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field, replace

import numpy as np
from PySide6.QtCore import QObject, Signal

from .math.identify import FOPDTModel, StepMetrics, common_tau_c, identify_step_ls, step_metrics
from .math.tune import AutoTuneConfig, TuningResult, tune_from_config
from .transport.serial import ALL_MOTORS, GAIN_PARAMS, TelemetryFrame, wire_key


class Aborted(Exception):
    """Raised inside a procedure when the operator hits STOP."""


# ─── Result Records ──────────────────────────────────────────────────────

@dataclass
class StepRecord:
    """One closed-loop step of one motor."""
    motor: str            # motor id "1".."8"
    name: str
    direction: str        # "F" / "R"
    target_rpm: float     # positive magnitude
    dt: float
    rpm: list[float]      # sign-normalised samples (positive = towards target)
    metrics: StepMetrics
    label: str = ""
    passed: bool = True


@dataclass
class MotorTuneRecord:
    """Everything the autotune learned about one motor in one direction."""
    motor: str
    name: str
    direction: str
    model: FOPDTModel
    levels: list[int]
    steady_rpms: list[float]
    responses: list[list[float]]
    tuning: TuningResult | None = None
    gains: dict = field(default_factory=dict)        # final applied Kp/Ki/Kd/FF/Offset
    verifications: list[StepRecord] = field(default_factory=list)
    detune_rounds: int = 0
    ff_optimized: bool = False

    @property
    def final_step(self) -> StepRecord | None:
        """The step that represents the applied gains: the last passing verification
        (later rejected trials, e.g. a feed-forward increase that overshot, were reverted)."""
        passed = [v for v in self.verifications if v.passed]
        return passed[-1] if passed else (self.verifications[-1] if self.verifications else None)


@dataclass
class SweepRow:
    direction: str
    speed: float
    finals: dict[str, float]
    spread: float
    worst_miss: float
    flagged: bool


@dataclass
class ProcedureResult:
    kind: str                                   # "autotune" | "step" | "sweep"
    records: list[MotorTuneRecord] = field(default_factory=list)
    steps: list[StepRecord] = field(default_factory=list)
    sweep: list[SweepRow] = field(default_factory=list)
    message: str = ""


# ─── Rig: synchronous facade over the bridge ─────────────────────────────

class Rig:
    """Blocking helpers for procedures: send commands, capture N frames."""

    def __init__(self, bridge, motor_names: list[str], sample_dt: float, abort: threading.Event):
        self.bridge = bridge
        self.names = motor_names
        self.dt = sample_dt
        self.abort = abort
        self._cond = threading.Condition()
        self._frames: list[TelemetryFrame] | None = None
        self._count = 0
        self.last_rpm: list[float] = [0.0] * len(motor_names)
        bridge.add_listener(self._on_frame)

    def close(self):
        self.bridge.remove_listener(self._on_frame)

    def _on_frame(self, frame: TelemetryFrame):
        with self._cond:
            self._count += 1
            self.last_rpm = list(frame.rpm)
            if self._frames is not None:
                self._frames.append(frame)
            self._cond.notify_all()

    def _check(self):
        if self.abort.is_set():
            raise Aborted()
        if not self.bridge.is_connected():
            raise RuntimeError("Connection lost")

    def frames_for(self, seconds: float) -> int:
        return max(1, int(round(seconds / self.dt)))

    def wait_frames(self, n: int):
        """Block until n more telemetry frames arrived (telemetry time, not wall time)."""
        with self._cond:
            goal = self._count + n
            deadline = time.monotonic() + max(3.0, n * self.dt * 3 + 2.0)
            while self._count < goal:
                self._check()
                if time.monotonic() > deadline:
                    raise RuntimeError("Telemetry stopped: no data from the board")
                self._cond.wait(0.05)

    def wait(self, seconds: float):
        self.wait_frames(self.frames_for(seconds))

    def capture(self, seconds: float) -> np.ndarray:
        """Record rpm of all motors for `seconds`: array (n_samples, n_motors)."""
        n = self.frames_for(seconds)
        with self._cond:
            self._frames = []
        try:
            self.wait_frames(n)
        finally:
            with self._cond:
                frames, self._frames = self._frames or [], None
        if len(frames) < 0.8 * n:
            raise RuntimeError(f"Only {len(frames)} of {n} samples received: serial data lost")
        return np.array([f.rpm for f in frames[:n]], dtype=float)

    # commands
    def target(self, motor: int, rpm: float):
        self._check()
        self.bridge.set_target(motor, rpm)

    def pwm(self, motor: int, pwm: int):
        self._check()
        self.bridge.set_pwm(motor, pwm)

    def stop_all(self):
        self.bridge.set_target(ALL_MOTORS, 0.0)

    def push_gains(self, motor_idx: int, direction: str, gains: dict):
        for p in GAIN_PARAMS:
            if p in gains:
                self.bridge.set_gain(motor_idx, wire_key(p, direction), float(gains[p]))

    def wait_stopped(self, motor_idx: int, settle: float):
        self.wait(settle)
        if abs(self.last_rpm[motor_idx]) > 2.0:
            self.wait(1.5)


# ─── Base Runner ─────────────────────────────────────────────────────────

class ProcedureRunner(QObject):
    """Runs one procedure in a daemon thread and reports through Qt signals."""

    log = Signal(str)
    progress = Signal(int, str)                     # percent, status text
    gains_changed = Signal(str, str, dict)          # motor id, direction, gains
    step_recorded = Signal(object)                  # StepRecord (for the live overlay)
    finished = Signal(object)                       # ProcedureResult
    failed = Signal(str)

    def __init__(self, bridge, motor_names: list[str], sample_dt: float, config: AutoTuneConfig):
        super().__init__()
        self.bridge = bridge
        self.names = motor_names
        self.dt = sample_dt
        self.cfg = config
        self.abort_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.title = "Procedure"

    def start(self):
        self._thread = threading.Thread(target=self._main, name=self.title, daemon=True)
        self._thread.start()

    def abort(self):
        self.abort_event.set()

    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _main(self):
        rig = Rig(self.bridge, self.names, self.dt, self.abort_event)
        try:
            rig.stop_all()
            rig.wait(0.5)
            result = self.run(rig)
            rig.stop_all()
            self.finished.emit(result)
        except Aborted:
            rig.stop_all()
            self.failed.emit(f"{self.title} aborted")
        except Exception as e:
            rig.stop_all()
            self.failed.emit(f"{self.title} failed: {e}")
        finally:
            rig.close()

    def run(self, rig: Rig) -> ProcedureResult:  # pragma: no cover - abstract
        raise NotImplementedError

    # shared helper: closed-loop step of one motor (or all, motor_idx=None)
    def _closed_step(self, rig: Rig, motor_ids: list[str], direction: str, rpm: float,
                     label: str, emit: bool = True) -> list[StepRecord]:
        sign = 1 if direction == "F" else -1
        cfg = self.cfg
        if len(motor_ids) == len(self.names):
            rig.target(ALL_MOTORS, sign * rpm)
        else:
            for m in motor_ids:
                rig.target(int(m) - 1, sign * rpm)
        data = rig.capture(cfg.test_duration)
        for m in motor_ids:
            rig.target(int(m) - 1, 0.0)
        records = []
        for m in motor_ids:
            i = int(m) - 1
            y = sign * data[:, i]
            met = step_metrics(y, rpm, self.dt, band_pct=0.05, min_band=1.3)
            ok = met.overshoot_pct <= cfg.max_overshoot_pct and met.ripple_pp <= cfg.ripple_max_rpm
            rec = StepRecord(m, self.names[i], direction, rpm, self.dt, y.tolist(), met, label, ok)
            records.append(rec)
            if emit:                       # sweep steps stay out of the verification view
                self.step_recorded.emit(rec)
        return records


def _fmt_step(rec: StepRecord) -> str:
    m = rec.metrics
    rise = f"{m.rise_90_s:.2f}s" if m.rise_90_s is not None else "never"
    sign = 1 if rec.direction == "F" else -1
    return (f"overshoot {m.overshoot_pct:.1f}%, rise90 {rise}, settle {m.settle_s:.2f}s, "
            f"ripple {m.ripple_pp:.1f} rpm pp, final {sign * m.final_rpm:.1f} rpm")


# ─── Autotune ────────────────────────────────────────────────────────────

class AutotuneRunner(ProcedureRunner):
    """Identify → tune → verify/detune → FF speed-up, for each selected motor and direction."""

    def __init__(self, bridge, motor_names, sample_dt, config, motor_ids: list[str],
                 current_gains: dict[tuple[str, str], dict]):
        super().__init__(bridge, motor_names, sample_dt, config)
        self.title = "Autotune"
        self.motor_ids = motor_ids
        self.current = {k: dict(v) for k, v in current_gains.items()}

    def run(self, rig: Rig) -> ProcedureResult:
        cfg = self.cfg
        dirs = ("F", "R") if cfg.reverse else ("F",)
        jobs = [(m, d) for m in self.motor_ids for d in dirs]

        # step counts for progress
        n_ident = len(cfg.test_pwms) + (len(cfg.refine_rpms) if cfg.adaptive_levels else 0)
        n_verify = cfg.max_detune_rounds + 1 + len(cfg.ff_speedup)
        self._total = max(1, len(jobs) * (n_ident + n_verify))
        self._done = 0

        records: dict[tuple[str, str], MotorTuneRecord] = {}
        for m, d in jobs:                                          # pass 1: identify
            records[(m, d)] = self._identify(rig, m, d)

        tau_c = None
        if cfg.method == "SIMC-common":
            tau_c = common_tau_c([replace(r.model, L=r.model.L + self.dt / 2) for r in records.values()],
                                 cfg.tau_c_factor, cfg.tau_c_L_mult)
            self.log.emit(f"Shared closed-loop time constant tau_c = {tau_c:.3f} s")

        for (m, d), rec in records.items():                         # pass 2: gains
            # Tuned for the sampled loop: rules use L + dt/2 (PWM hold), margins are exact for dt.
            t = tune_from_config(rec.model, replace(cfg, sample_dt=self.dt), tau_c)
            rec.tuning = t
            gains = {"Kp": round(t.Kp, 3), "Ki": round(t.Ki, 3), "Kd": 0.0,
                     "FF": round(cfg.ff_scale / rec.model.K, 3), "Offset": round(rec.model.pwm0, 1)}
            self._apply(rig, m, d, gains)
            self.log.emit(f"{rec.name} {d}: {t.method} → Kp={gains['Kp']} Ki={gains['Ki']} "
                          f"(PM {t.phase_margin_deg:.0f}°, GM {t.gain_margin_db:.1f} dB, Ms {t.Ms:.2f})")
        if not cfg.reverse:
            for m in self.motor_ids:
                self._apply(rig, m, "R", dict(self.current[(m, "F")]))

        for (m, d), rec in records.items():                         # pass 3: verify
            self._verify(rig, m, d, rec)

        for (m, d), rec in records.items():
            rec.gains = dict(self.current[(m, d)])
        self.progress.emit(100, "Autotune complete")
        return ProcedureResult("autotune", records=list(records.values()),
                               message=f"Autotune complete: {len(records)} motor/direction sets tuned")

    def _tick(self, text: str):
        self._done += 1
        self.progress.emit(min(99, int(100 * self._done / self._total)), text)

    def _apply(self, rig: Rig, m: str, d: str, gains: dict):
        self.current[(m, d)] = dict(gains)
        rig.push_gains(int(m) - 1, d, gains)
        self.gains_changed.emit(m, d, dict(gains))

    def _identify(self, rig: Rig, m: str, d: str) -> MotorTuneRecord:
        cfg = self.cfg
        i = int(m) - 1
        name = self.names[i]
        sign = 1 if d == "F" else -1
        tag = "fwd" if d == "F" else "rev"
        levels: list[int] = []
        responses: list[np.ndarray] = []

        def run(pwm: int, note: str = ""):
            self._tick(f"Autotune {name} {tag}: open-loop step {sign * pwm} PWM{note}")
            rig.pwm(i, sign * pwm)
            data = rig.capture(cfg.test_duration)
            rig.target(i, 0.0)
            responses.append(sign * data[:, i])
            levels.append(pwm)
            rig.wait_stopped(i, cfg.settle_stop)

        for pwm in cfg.test_pwms:
            run(int(pwm))
        model = identify_step_ls(levels, responses, self.dt)
        if cfg.adaptive_levels:
            for rpm in cfg.refine_rpms:
                pwm = int(round(min(cfg.max_test_pwm, max(cfg.min_test_pwm, model.pwm0 + rpm / model.K))))
                if any(abs(pwm - lv) < 8 for lv in levels):
                    self._tick(f"Autotune {name} {tag}: skipping refine step ({pwm} PWM already tested)")
                    continue
                run(pwm, f" (aiming at {rpm:.0f} rpm)")
            model = identify_step_ls(levels, responses, self.dt)

        self.log.emit(f"{name} {tag}: K={model.K:.3f} rpm/PWM, dead-band={model.pwm0:.1f} PWM, "
                      f"tau={model.tau:.3f}s, L={model.L:.3f}s (fit rms {model.fit_rms:.2f} rpm, "
                      f"linearity {model.lin_err_rpm:.2f} rpm, levels {sorted(levels)})")
        steady = [float(np.mean(r[-max(3, int(len(r) * 0.3)):])) for r in responses]
        return MotorTuneRecord(m, name, d, model, levels, steady, [r.tolist() for r in responses])

    def _verify(self, rig: Rig, m: str, d: str, rec: MotorTuneRecord):
        cfg = self.cfg
        i = int(m) - 1
        tag = "fwd" if d == "F" else "rev"
        verify_rpm = max(10.0, min(cfg.verify_rpm, 0.8 * rec.model.ss_max))
        gains = self.current[(m, d)]
        step = None
        for rnd in range(cfg.max_detune_rounds + 1):
            self._tick(f"Autotune {rec.name} {tag}: verifying at {verify_rpm:.0f} rpm (PI round {rnd + 1})")
            step = self._closed_step(rig, [m], d, verify_rpm, f"PI round {rnd + 1}")[0]
            rec.verifications.append(step)
            rig.wait_stopped(i, cfg.settle_stop)
            self.log.emit(f"{rec.name} {tag} verify [PI round {rnd + 1}]: {_fmt_step(step)} "
                          f"(Kp={gains['Kp']} Ki={gains['Ki']})")
            if step.passed or rnd == cfg.max_detune_rounds:
                break
            gains = dict(gains, Kp=round(gains["Kp"] * cfg.detune_factor, 3),
                         Ki=round(gains["Ki"] * cfg.detune_factor, 3))
            rec.detune_rounds += 1
            self._apply(rig, m, d, gains)
        self._done += cfg.max_detune_rounds - rec.detune_rounds

        if step.metrics.overshoot_pct > cfg.max_overshoot_pct or step.metrics.rise_90_s is None:
            self._done += len(cfg.ff_speedup)
            return
        best_ff, best_rise = gains["FF"], step.metrics.rise_90_s
        for frac in cfg.ff_speedup:
            trial = dict(gains, FF=round(frac / rec.model.K, 3))
            self._apply(rig, m, d, trial)
            self._tick(f"Autotune {rec.name} {tag}: feed-forward {frac:.1f}/K")
            step = self._closed_step(rig, [m], d, verify_rpm, f"FF {frac:.1f}/K")[0]
            rec.verifications.append(step)
            rig.wait_stopped(i, cfg.settle_stop)
            self.log.emit(f"{rec.name} {tag} verify [FF {frac:.1f}/K]: {_fmt_step(step)}")
            r = step.metrics.rise_90_s
            if step.passed and r is not None and r < best_rise - 0.02:
                best_ff, best_rise = trial["FF"], r
                rec.ff_optimized = True
            else:
                break
        self._apply(rig, m, d, dict(gains, FF=best_ff))
        self.log.emit(f"{rec.name} {tag}: final FF={best_ff}, rise90 {best_rise:.2f}s")


# ─── Step Test ───────────────────────────────────────────────────────────

class StepTestRunner(ProcedureRunner):
    """Closed-loop step 0 -> ±rpm with the current gains, forward then reverse."""

    def __init__(self, bridge, motor_names, sample_dt, config, motor_ids: list[str],
                 rpm: float, directions: tuple[str, ...] = ("F", "R")):
        super().__init__(bridge, motor_names, sample_dt, config)
        self.title = "Step test"
        self.motor_ids = motor_ids
        self.rpm = abs(rpm)
        self.directions = directions

    def run(self, rig: Rig) -> ProcedureResult:
        steps: list[StepRecord] = []
        for k, d in enumerate(self.directions):
            tag = "fwd" if d == "F" else "rev"
            self.progress.emit(int(100 * k / len(self.directions)),
                               f"Step test {tag}: 0 → {'+' if d == 'F' else '-'}{self.rpm:.0f} rpm")
            recs = self._closed_step(rig, self.motor_ids, d, self.rpm, f"step {tag}")
            for r in recs:
                self.log.emit(f"Step test {r.name} {tag}: {_fmt_step(r)}  [{'PASS' if r.passed else 'CHECK'}]")
            steps += recs
            rig.wait(self.cfg.settle_stop)
        self.progress.emit(100, "Step test complete")
        bad = sum(not s.passed for s in steps)
        msg = "Step test complete: all steps within limits" if not bad else \
            f"Step test complete: {bad} step(s) outside overshoot/ripple limits"
        return ProcedureResult("step", steps=steps, message=msg)


# ─── Speed Sweep ─────────────────────────────────────────────────────────

class SpeedSweepRunner(ProcedureRunner):
    """All motors 0 -> ±speed for every sweep speed; flags spread / missed targets."""

    def __init__(self, bridge, motor_names, sample_dt, config, rpm_limit: float = 120.0):
        super().__init__(bridge, motor_names, sample_dt, config)
        self.title = "Speed sweep"
        self.speeds = [s for s in config.sweep_speeds if s <= rpm_limit]

    def run(self, rig: Rig) -> ProcedureResult:
        cfg = self.cfg
        rows: list[SweepRow] = []
        steps: list[StepRecord] = []
        ids = [str(i + 1) for i in range(len(self.names))]
        total = 2 * len(self.speeds)
        k = 0
        for d in ("F", "R"):
            tag = "fwd" if d == "F" else "rev"
            for spd in self.speeds:
                self.progress.emit(int(100 * k / total), f"Speed sweep {tag}: 0 → {spd:.0f} rpm")
                k += 1
                recs = self._closed_step(rig, ids, d, spd, f"sweep {tag} {spd:.0f}", emit=False)
                steps += recs
                finals = {r.name: r.metrics.final_rpm for r in recs}
                spread = max(finals.values()) - min(finals.values())
                miss = max(abs(v - spd) for v in finals.values())
                bad = spread > cfg.sweep_spread_rpm or miss > cfg.sweep_spread_rpm
                rows.append(SweepRow(d, spd, finals, spread, miss, bad))
                sign = 1 if d == "F" else -1
                parts = " | ".join(f"{n} {sign * v:6.1f}" for n, v in finals.items())
                self.log.emit(f"Sweep {tag} {sign * spd:+.0f} rpm: spread {spread:.1f}, worst miss "
                              f"{miss:.1f} | {parts}{'   ← CHECK' if bad else ''}")
                rig.wait(cfg.settle_stop)
        self.progress.emit(100, "Speed sweep complete")
        n_bad = sum(r.flagged for r in rows)
        msg = "Speed sweep complete: all speeds OK" if not n_bad else \
            f"Speed sweep complete: {n_bad} speed(s) flagged"
        return ProcedureResult("sweep", steps=steps, sweep=rows, message=msg)

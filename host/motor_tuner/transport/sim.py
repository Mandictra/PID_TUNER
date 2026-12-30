"""
PID Tuner — Simulation Transport

Virtual motors for development, demos and CI. Each motor runs the same
controller as PID_TEST.cpp (PI(D) + feed-forward, separate forward/reverse
gain sets, integral clamp, open-loop PWM mode) at the firmware sample period,
driving a FOPDT plant with dead-band, dead time and encoder quantisation.

Simulated time can run faster than real time (``speed``); the autotune counts
telemetry frames rather than wall-clock seconds, so it simply finishes sooner.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, Optional

import numpy as np

from .serial import ALL_MOTORS, HandshakeInfo, TelemetryFrame

# ─── Virtual Motor Model ─────────────────────────────────────────────────


@dataclass
class SimMotorConfig:
    """Plant parameters of one simulated motor (positive direction)."""
    K: float = 0.6            # rpm per PWM above the dead-band
    pwm0: float = 25.0        # dead-band (PWM)
    tau: float = 0.12         # mechanical time constant (s)
    L: float = 0.02           # transport delay (s)
    cpr: int = 748            # encoder counts per output revolution
    pwm_max: int = 255
    rpm_limit: float = 120.0  # firmware target clamp
    reverse_K_ratio: float = 1.0   # K in reverse = K * ratio (asymmetric gearboxes)
    noise_rpm: float = 0.0    # extra white noise on the measurement (quantisation is always on)
    # realistic disturbances, in PWM-equivalent units, applied before the dead-band
    load_noise_pwm: float = 1.0     # slowly varying load / friction (low-pass filtered noise)
    load_noise_hz: float = 1.5      # bandwidth of that load variation
    ripple_pwm: float = 1.5         # gearbox / cogging torque ripple, locked to shaft position
    ripple_per_rev: float = 7.0     # ripple periods per output revolution
    # firmware's TICKS_PER_REV used to convert counts to rpm (None = correct, i.e. equal to cpr);
    # set it differently to reproduce a firmware with the wrong encoder constant
    fw_ticks_per_rev: float | None = None


@dataclass
class GainSet:
    Kp: float = 2.0
    Ki: float = 5.0
    Kd: float = 0.0
    FF: float = 3.4
    Offset: float = 0.0


class SimMotor:
    """One motor: firmware controller + FOPDT plant + quadrature encoder."""

    PLANT_DT = 0.001  # internal integration step (s)

    def __init__(self, config: SimMotorConfig, control_dt: float = 0.05, seed: int = 0):
        self.config = config
        self.control_dt = control_dt
        self.fwd = GainSet()
        self.rev = GainSet()
        self._rng = np.random.default_rng(seed)
        self.reset()

    def reset(self):
        self.target = 0.0
        self.open_loop = False
        self.open_pwm = 0
        self.integral = 0.0
        self.prev_error = 0.0
        self.last_rev = False
        self.pwm = 0
        self.rpm_true = 0.0
        self.rpm_meas = 0.0
        self.count_frac = 0.0
        self.count = 0
        self._last_count = 0
        self._load = 0.0
        self.hand_request: tuple[float, float] | None = None   # (revolutions, seconds), set by any thread
        self._hand: tuple[float, float, float] | None = None   # (revolutions, seconds, elapsed)
        self._ripple_phase = float(self._rng.uniform(0, 2 * np.pi))
        n_delay = max(0, int(round(self.config.L / self.PLANT_DT)))
        self._delay = deque([0.0] * n_delay, maxlen=n_delay) if n_delay else None

    # --- firmware-equivalent controller (PID_TEST.cpp SimplePID::compute) ---
    def _compute(self, meas: float) -> int:
        dt = self.control_dt
        if self.open_loop:
            self.integral = self.prev_error = 0.0
            return int(np.clip(self.open_pwm, -self.config.pwm_max, self.config.pwm_max))
        if self.target == 0.0:
            self.integral = self.prev_error = 0.0
            return 0
        rev = self.target < 0.0
        g = self.rev if rev else self.fwd
        if rev != self.last_rev:
            self.integral = self.prev_error = 0.0
            self.last_rev = rev
        error = self.target - meas
        self.integral += error * dt
        if g.Ki > 0:
            lim = self.config.pwm_max / g.Ki
            self.integral = float(np.clip(self.integral, -lim, lim))
        else:
            self.integral = 0.0
        derivative = (error - self.prev_error) / dt
        self.prev_error = error
        ff = self.target * g.FF + (g.Offset if self.target > 0 else -g.Offset)
        out = ff + g.Kp * error + g.Ki * self.integral + g.Kd * derivative
        return int(np.clip(out, -self.config.pwm_max, self.config.pwm_max))

    # --- plant ---
    def _plant_step(self, pwm: float):
        c = self.config
        if self._hand is not None:                    # wheel turned by hand: speed imposed from outside
            revs, T, el = self._hand
            # smooth start/stop profile whose integral is exactly `revs` turns over T seconds
            self.rpm_true = revs * 60.0 / T * (1.0 - np.cos(2 * np.pi * el / T))
            el += self.PLANT_DT
            self._hand = (revs, T, el) if el < T else None
            if self._hand is None:
                self.rpm_true = 0.0
            self.count_frac += self.rpm_true / 60.0 * c.cpr * self.PLANT_DT
            whole = int(self.count_frac)
            self.count += whole
            self.count_frac -= whole
            return
        if self._delay is not None:
            delayed = self._delay[0]
            self._delay.append(pwm)
        else:
            delayed = pwm
        if c.load_noise_pwm:
            # first-order filtered white noise with standard deviation ≈ load_noise_pwm
            a_n = 2 * np.pi * c.load_noise_hz * self.PLANT_DT
            self._load += a_n * (self._rng.normal(0.0, c.load_noise_pwm * np.sqrt(2 / a_n)) - self._load)
            delayed += self._load
        if c.ripple_pwm:
            angle = self.count / c.cpr * 2 * np.pi * c.ripple_per_rev + self._ripple_phase
            delayed += c.ripple_pwm * np.sin(angle)
        mag = abs(delayed) - c.pwm0
        drive = 0.0 if mag <= 0 else (mag if delayed > 0 else -mag)
        k = c.K * (c.reverse_K_ratio if drive < 0 else 1.0)
        a = self.PLANT_DT / c.tau
        self.rpm_true += (k * drive - self.rpm_true) * a
        self.count_frac += self.rpm_true / 60.0 * c.cpr * self.PLANT_DT
        whole = int(self.count_frac)
        self.count += whole
        self.count_frac -= whole

    def tick(self) -> None:
        """Advance one control period: compute PWM, integrate plant, measure speed."""
        if self.hand_request is not None:
            revs, T = self.hand_request
            self.hand_request = None
            self._hand = (float(revs), max(0.2, float(T)), 0.0)
        self.pwm = 0 if self._hand is not None else self._compute(self.rpm_meas)
        for _ in range(int(round(self.control_dt / self.PLANT_DT))):
            self._plant_step(self.pwm)
        dc = self.count - self._last_count
        self._last_count = self.count
        tpr = self.config.fw_ticks_per_rev or self.config.cpr
        rpm = round(dc / tpr * 60.0 / self.control_dt, 2)     # Serial.print(float): 2 decimals
        if self.config.noise_rpm:
            rpm += float(self._rng.normal(0.0, self.config.noise_rpm))
        self.rpm_meas = rpm

    # --- commands ---
    def set_target(self, rpm: float):
        self.target = float(np.clip(rpm, -self.config.rpm_limit, self.config.rpm_limit))
        self.open_loop = False

    def set_pwm(self, pwm: int):
        self.open_loop = True
        self.open_pwm = int(pwm)

    def set_gain(self, key: str, value: float):
        mapping = {"Kp": (self.fwd, "Kp"), "Ki": (self.fwd, "Ki"), "Kd": (self.fwd, "Kd"),
                   "FF": (self.fwd, "FF"), "Offset": (self.fwd, "Offset"),
                   "kp_r": (self.rev, "Kp"), "ki_r": (self.rev, "Ki"), "kd_r": (self.rev, "Kd"),
                   "ff_r": (self.rev, "FF"), "offset_r": (self.rev, "Offset")}
        if key in mapping:
            obj, attr = mapping[key]
            setattr(obj, attr, float(value))


def default_sim_configs(n: int) -> list[SimMotorConfig]:
    """Slightly different motors (deterministic), so per-motor tuning matters."""
    rng = np.random.default_rng(1234)
    cfgs = []
    for _ in range(n):
        s = rng.uniform(0.88, 1.12, size=4)
        cfgs.append(SimMotorConfig(K=0.6 * s[0], pwm0=25.0 * s[1], tau=0.12 * s[2], L=0.02 * s[3],
                                   reverse_K_ratio=float(rng.uniform(0.93, 1.0))))
    return cfgs


# ─── Simulation Transport ────────────────────────────────────────────────

class SimTransport:
    """Mimics the serial transports' async API with virtual motors."""

    def __init__(self, n_motors: int = 4, motor_configs: list[SimMotorConfig] | None = None,
                 dt: float = 0.05, motor_names: list[str] | None = None, speed: float = 1.0):
        if motor_configs is None:
            motor_configs = default_sim_configs(n_motors)
        self.n_motors = len(motor_configs)
        self.dt = dt
        self.speed = max(0.1, float(speed))
        self.motors = [SimMotor(cfg, dt, seed=i) for i, cfg in enumerate(motor_configs)]
        self.motor_names = motor_names or [f"M{i + 1}" for i in range(self.n_motors)]
        self._callback: Optional[Callable[[TelemetryFrame], None]] = None
        self._task: Optional[asyncio.Task] = None
        self._connected = False
        self._seq = 0
        self._sim_time = 0.0

    @property
    def is_connected(self) -> bool:
        return self._connected

    async def connect(self) -> HandshakeInfo:
        self._connected = True
        self._task = asyncio.create_task(self._loop())
        return HandshakeInfo(
            n_motors=self.n_motors, motor_names=list(self.motor_names),
            pwm_max=self.motors[0].config.pwm_max, pwm_resolution_bits=8,
            cpr=[m.config.cpr for m in self.motors], sample_dt=self.dt,
            rpm_limit=self.motors[0].config.rpm_limit,
            firmware_version=f"SIM-1.0 (x{self.speed:g})",
            capabilities=["velocity", "open_loop", "reverse_gains"],
        )

    async def disconnect(self):
        self._connected = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    def on_telemetry(self, callback: Callable[[TelemetryFrame], None]):
        self._callback = callback

    def _targets(self, motor: int):
        return self.motors if motor == ALL_MOTORS else (
            [self.motors[motor]] if 0 <= motor < self.n_motors else [])

    async def set_gain(self, motor: int, param: str, value: float):
        for m in self._targets(motor):
            m.set_gain(param, value)

    async def set_target(self, motor: int, rpm: float):
        for m in self._targets(motor):
            m.set_target(rpm)

    async def set_targets_all(self, rpm: float):
        await self.set_target(ALL_MOTORS, rpm)

    async def set_pwm(self, motor: int, pwm: int):
        for m in self._targets(motor):
            m.set_pwm(pwm)

    async def estop(self):
        for m in self.motors:
            m.set_target(0.0)

    async def configure(self, config_id: int, value: float):
        pass

    def hand_turn(self, motor: int, revolutions: float, seconds: float):
        """Simulate turning wheel(s) by hand: exactly `revolutions` turns over `seconds` (sim time)."""
        for m in self._targets(motor):
            m.hand_request = (revolutions, seconds)

    async def _loop(self):
        start = time.perf_counter()
        ticks = 0
        while self._connected:
            due = int((time.perf_counter() - start) * self.speed / self.dt)
            # never try to catch up more than 1 s of sim time at once
            if due - ticks > int(1.0 / self.dt):
                ticks = due - int(1.0 / self.dt)
            while ticks < due:
                ticks += 1
                for m in self.motors:
                    m.tick()
                self._sim_time = ticks * self.dt
                self._seq = (self._seq + 1) & 0xFFFF
                if self._callback:
                    self._callback(TelemetryFrame(
                        timestamp_us=int(self._sim_time * 1e6),
                        rpm=[m.rpm_meas for m in self.motors],
                        pwm=[m.pwm for m in self.motors],
                        error=[m.target - m.rpm_meas for m in self.motors],
                        integral=[m.integral for m in self.motors],
                        sequence=self._seq,
                        target=[m.target for m in self.motors],
                    ))
            await asyncio.sleep(0.005)

"""
PID Tuner — System Identification Algorithms

Plant per motor:  rpm = K * (pwm - pwm0), first-order lag tau, dead time L  (FOPDT).

Contents
- fit_fopdt_grid / identify_step_ls : least-squares FOPDT fit, multi-level steps
- identify_m_t                       : M/T speed estimate from encoder counts + timestamps
- simulate_relay / relay_autotune    : Åström–Hägglund relay test -> Ku, Pu
- generate_prbs / chirp_signal       : excitation signals
- estimate_frequency_response        : Welch H1 frequency response estimate
- step_metrics                       : closed-loop step metrics
- stability_margins                  : GM / PM / delay margin / Ms for FOPDT + PID
- simc_pi / imc_lambda / amigo / tune_for_ms / common_tau_c : PI tuning rules
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Literal

import numpy as np

# Default gain ceilings used by the tuning rules (PWM/rpm and PWM/(rpm*s)).
KP_MAX = 100.0
KI_MAX = 1000.0


# ─── Data Classes ────────────────────────────────────────────────────────

@dataclass
class FOPDTModel:
    """First-Order Plus Dead Time model: G(s) = K e^{-Ls} / (tau s + 1)."""
    K: float                  # Gain (rpm per PWM)
    tau: float                # Time constant (s)
    L: float                  # Dead time (s)
    pwm0: float = 0.0         # Dead-band offset (PWM)
    fit_rms: float = 0.0      # Model fit RMS error (rpm)
    lin_err_rpm: float = 0.0  # Worst deviation of the steady states from the K/pwm0 line (rpm)
    ss_max: float = 0.0       # Largest steady-state speed seen during identification (rpm)
    cov: np.ndarray | None = None  # Optional parameter covariance

    def __str__(self) -> str:
        return (f"FOPDT(K={self.K:.4g}, tau={self.tau:.4g}s, L={self.L:.4g}s, "
                f"pwm0={self.pwm0:.4g}, fit_rms={self.fit_rms:.3g})")


@dataclass
class IdentificationResult:
    """Complete identification result per motor/direction."""
    motor: str
    direction: Literal["F", "R"]
    model: FOPDTModel
    levels_tested: list[int] = field(default_factory=list)
    steady_rpms: list[float] = field(default_factory=list)
    step_responses: list[list[float]] = field(default_factory=list)
    method: Literal["step_ls", "relay", "prbs", "mt_period"] = "step_ls"


@dataclass
class StepMetrics:
    """Closed-loop step response metrics (positive-direction convention)."""
    rise_90_s: float | None       # Time from the step until the response first reaches 90 % of target
    overshoot_pct: float          # Peak overshoot (% of target)
    settle_2pct_s: float          # Time after which the response stays inside the settle band
    steady_state: float           # Mean of the last 30 % of the record
    ripple_pp: float              # Peak-to-peak of the last 30 % (raw samples)
    peak: float                   # Peak value of the (lightly smoothed) response
    undershoot_pct: float = 0.0   # Largest excursion opposite to the target (% of target)
    delay_s: float | None = None  # Time to reach 10 % of target
    steady_error: float = 0.0     # target - steady_state

    # Aliases used by the dashboard / legacy code
    @property
    def settle_s(self) -> float:
        return self.settle_2pct_s

    @property
    def final_rpm(self) -> float:
        return self.steady_state

    @property
    def steady_error_rpm(self) -> float:
        return self.steady_error


# ─── Utility Functions ───────────────────────────────────────────────────

def _smooth(x: np.ndarray, n: int = 3) -> np.ndarray:
    """Centred moving average with edge padding (same length as x)."""
    x = np.asarray(x, dtype=float)
    if len(x) < n or n <= 1:
        return x.copy()
    h = n // 2
    padded = np.pad(x, (h, h), mode="edge")
    return np.convolve(padded, np.ones(n) / n, mode="valid")


def _steady(x: np.ndarray, frac: float = 0.3) -> float:
    """Steady-state value: mean of the last `frac` of the signal."""
    x = np.asarray(x, dtype=float)
    tail = x[-max(3, int(len(x) * frac)):]
    return float(np.mean(tail))


def _crossing(x: np.ndarray, level: float, dt: float) -> float | None:
    """First time x reaches `level`, linearly interpolated. Sample i is at t=(i+1)*dt."""
    prev_t, prev_v = 0.0, 0.0
    for i, v in enumerate(x):
        t = (i + 1) * dt
        if v >= level:
            if v == prev_v:
                return t
            return prev_t + (level - prev_v) / (v - prev_v) * (t - prev_t)
        prev_t, prev_v = t, v
    return None


# ─── FOPDT Least-Squares Fit ─────────────────────────────────────────────

def _fopdt_basis(ts: np.ndarray, tau: float, Ls: np.ndarray) -> np.ndarray:
    """Unit-step FOPDT responses for several dead times: shape (len(Ls), len(ts))."""
    arg = ts[None, :] - Ls[:, None]
    return np.where(arg > 0, 1.0 - np.exp(-np.clip(arg, 0, None) / tau), 0.0)


def _best_on_grid(ts: np.ndarray, y: np.ndarray, taus: np.ndarray, Ls: np.ndarray,
                  fixed_gain: float | None) -> tuple[float, float, float, float]:
    """Exhaustive search over (tau, L). Gain is solved by linear LS unless fixed.
    Returns (sse, tau, L, gain)."""
    best = (float("inf"), float(taus[0]), float(Ls[0]), 0.0)
    for tau in taus:
        phi = _fopdt_basis(ts, float(tau), Ls)               # (nL, n)
        if fixed_gain is None:
            den = np.einsum("ij,ij->i", phi, phi)
            gains = np.where(den > 1e-12, phi @ y / np.maximum(den, 1e-12), 0.0)
        else:
            gains = np.full(len(Ls), fixed_gain)
        resid = y[None, :] - gains[:, None] * phi
        sse = np.einsum("ij,ij->i", resid, resid)
        i = int(np.argmin(sse))
        if sse[i] < best[0]:
            best = (float(sse[i]), float(tau), float(Ls[i]), float(gains[i]))
    return best


def fit_fopdt_grid(t: np.ndarray, y: np.ndarray, dt: float | None = None,
                   u_step: float = 1.0, fixed_gain: float | None = None) -> FOPDTModel:
    """
    Least-squares FOPDT fit of a step response y(t) = K*u_step*(1 - exp(-(t-L)/tau)) for t > L.

    Coarse logarithmic grid over tau and linear grid over L, followed by two
    local refinement passes. The gain is solved in closed form for every (tau, L).

    Args:
        t: Sample times (s). The step is applied at t[0] - (t[1]-t[0]) convention-free:
           times are used as given, relative to the step instant t=0.
        y: Response samples (same length as t), starting from rest.
        dt: Sample time; only used to bound the dead-time grid resolution.
        u_step: Size of the input step (model K = fitted gain / u_step).
        fixed_gain: If given, the steady-state gain (in output units) is not fitted.
    """
    ts = np.asarray(t, dtype=float)
    y = np.asarray(y, dtype=float)
    if len(ts) != len(y) or len(y) < 4:
        raise ValueError("fit_fopdt_grid needs matching t/y arrays with at least 4 samples")
    if dt is None:
        dt = float(np.median(np.diff(ts)))
    T = float(ts[-1])

    taus = np.geomspace(max(dt * 0.5, 1e-3), max(T, 10 * dt), 70)
    L_max = max(min(0.5 * T, 1.0), 2 * dt)
    L_step = max(dt, L_max / 60.0)
    Ls = np.arange(0.0, L_max + 1e-12, L_step)

    sse, tau, L, gain = _best_on_grid(ts, y, taus, Ls, fixed_gain)
    tau_ratio = taus[1] / taus[0]
    for _ in range(2):  # local refinement
        taus_f = np.linspace(tau / tau_ratio, tau * tau_ratio, 21)
        Ls_f = np.clip(np.linspace(L - L_step, L + L_step, 21), 0.0, None)
        sse, tau, L, gain = _best_on_grid(ts, y, taus_f, np.unique(Ls_f), fixed_gain)
        tau_ratio = 1.0 + (tau_ratio - 1.0) / 8.0
        L_step /= 8.0

    rms = math.sqrt(sse / len(y))
    return FOPDTModel(K=gain / u_step, tau=tau, L=max(L, 0.0), fit_rms=rms,
                      ss_max=float(np.max(np.abs(y))))


def identify_step_ls(
    levels: list[float],
    responses: list[np.ndarray],
    dt: float,
    min_steady_rpm: float = 3.0,
) -> FOPDTModel:
    """
    Multi-level open-loop step identification.

    K and pwm0 come from a least-squares line through the steady states of all
    steps (rpm = K*(pwm - pwm0)). With a single usable step, pwm0 is taken as 0.
    tau and L are the median of per-step FOPDT fits (robust to quantisation).

    Args:
        levels: PWM of each step (positive magnitudes)
        responses: rpm samples of each step, sample i at t=(i+1)*dt
        dt: Sample time (s)
        min_steady_rpm: Steps whose steady speed is below this are ignored for K/pwm0
    """
    responses = [np.asarray(r, dtype=float) for r in responses]
    steady = [_steady(r) for r in responses]

    pts = [(float(p), s) for p, s in zip(levels, steady) if s >= min_steady_rpm]
    if not pts:
        raise ValueError(f"Motor barely moves (steady rpm {[round(s, 1) for s in steady]}): "
                         "increase the test PWM levels")

    if len(pts) == 1:
        p, s = pts[0]
        K, pwm0, lin_err = s / p, 0.0, 0.0
    else:
        px = np.array([p for p, _ in pts])
        py = np.array([s for _, s in pts])
        mx, my = float(np.mean(px)), float(np.mean(py))
        sxx = float(np.sum((px - mx) ** 2))
        if sxx <= 0:
            K, pwm0 = my / mx, 0.0
        else:
            K = float(np.sum((px - mx) * (py - my)) / sxx)
            if K <= 0:
                raise ValueError(f"Non-positive gain K={K:.3f}: check encoder polarity / PWM levels")
            pwm0 = mx - my / K
        lin_err = float(np.max(np.abs(py - K * (px - pwm0))))

    if K <= 0:
        raise ValueError(f"Non-positive gain K={K:.3f}: check encoder polarity / PWM levels")

    big = max(steady)
    use = [i for i, s in enumerate(steady) if s >= max(10.0, 0.3 * big)] or [int(np.argmax(steady))]
    fits = []
    for i in use:
        r = responses[i]
        ts = (np.arange(len(r)) + 1) * dt
        fits.append(fit_fopdt_grid(ts, r, dt))

    taus = sorted(f.tau for f in fits)
    Ls = sorted(f.L for f in fits)
    return FOPDTModel(
        K=float(K),
        tau=float(taus[len(taus) // 2]),
        L=float(Ls[len(Ls) // 2]),
        pwm0=float(pwm0),
        fit_rms=float(max(f.fit_rms for f in fits)),
        lin_err_rpm=lin_err,
        ss_max=float(big),
    )


# ─── M/T Speed Estimation (Low Speed) ────────────────────────────────────

def identify_m_t(
    counts: np.ndarray,
    timestamps_us: np.ndarray,
    cpr: int,
    window_s: float = 0.05,
) -> tuple[float, float]:
    """
    M/T method: speed from encoder count changes over *measured* time.

    Instead of dividing a count delta by a nominal sample period, the count
    trajectory is regressed against the actual timestamps, which gives a much
    finer speed resolution at low speed.

    Returns:
        (steady rpm, tau estimate in s). tau is the 63 % rise time of the windowed
        speed profile, 0.0 if the motor was already at speed when recording began.
    """
    c = np.asarray(counts, dtype=float)
    t = np.asarray(timestamps_us, dtype=float) / 1e6
    if len(c) < 10 or len(c) != len(t):
        raise ValueError("identify_m_t needs at least 10 matching count/timestamp samples")

    tail = slice(int(len(c) * 0.7), None)
    slope = np.polyfit(t[tail], c[tail], 1)[0]          # counts / s
    rpm_ss = float(slope / cpr * 60.0)

    # Windowed speed profile (least-squares slope per window)
    edges = np.arange(t[0], t[-1], window_s)
    speeds, centers = [], []
    for a in edges:
        m = (t >= a) & (t < a + window_s)
        if np.count_nonzero(m) >= 2:
            speeds.append(np.polyfit(t[m], c[m], 1)[0] / cpr * 60.0)
            centers.append(a + window_s / 2)
    tau = 0.0
    if speeds and abs(rpm_ss) > 1e-9:
        sp = np.array(speeds) / rpm_ss
        if sp[0] < 0.63:
            idx = int(np.argmax(sp >= 0.63))
            tau = float(centers[idx] - t[0])
    return rpm_ss, tau


# ─── Relay Feedback (Åström–Hägglund) ────────────────────────────────────

def simulate_relay(
    K: float, tau: float, L: float, h: float,
    duration: float = 10.0, dt: float = 0.001,
    setpoint: float = 0.0, hysteresis: float = 0.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """
    Simulate an ideal relay (amplitude h, optional hysteresis) around a FOPDT plant.

    Returns (t, y, u).
    """
    n = int(round(duration / dt))
    t = np.arange(n) * dt
    y = np.zeros(n)
    u = np.zeros(n)
    a = math.exp(-dt / tau) if tau > 0 else 0.0
    delay = max(0, int(round(L / dt)))
    u_prev = h
    for k in range(n):
        e = setpoint - y[k]
        if e > hysteresis:
            u_prev = h
        elif e < -hysteresis:
            u_prev = -h
        u[k] = u_prev
        if k + 1 < n:
            u_del = u[k - delay] if k - delay >= 0 else 0.0
            y[k + 1] = a * y[k] + (1.0 - a) * K * u_del
    return t, y, u


def relay_autotune(t: np.ndarray, y: np.ndarray, u: np.ndarray,
                   discard_frac: float = 0.4) -> tuple[float, float]:
    """
    Extract ultimate gain and period from a recorded relay experiment.

    Ku = 4h / (pi a)  (describing function), Pu = mean period of the sustained oscillation.
    The first `discard_frac` of the record is treated as transient.
    """
    t = np.asarray(t, dtype=float)
    y = np.asarray(y, dtype=float)
    u = np.asarray(u, dtype=float)
    start = int(len(t) * discard_frac)
    ts, ys, us = t[start:], y[start:], u[start:]
    if len(ts) < 10:
        raise ValueError("Relay record too short")

    h = (np.max(us) - np.min(us)) / 2.0
    a = (np.max(ys) - np.min(ys)) / 2.0
    if a <= 0 or h <= 0:
        raise ValueError("No oscillation found in relay record")

    yc = ys - (np.max(ys) + np.min(ys)) / 2.0
    up = np.where((yc[:-1] < 0) & (yc[1:] >= 0))[0]
    if len(up) < 2:
        raise ValueError("Fewer than two oscillation cycles in relay record")
    # interpolate exact crossing times
    tc = ts[up] + (0 - yc[up]) / (yc[up + 1] - yc[up]) * (ts[up + 1] - ts[up])
    Pu = float(np.mean(np.diff(tc)))
    Ku = float(4.0 * h / (math.pi * a))
    return Ku, Pu


def zn_from_relay(Ku: float, Pu: float, method: Literal["ZN", "TY"] = "ZN") -> tuple[float, float]:
    """Ziegler–Nichols or Tyreus–Luyben PI gains from relay Ku/Pu."""
    if method == "ZN":
        Kp, Ti = 0.45 * Ku, Pu / 1.2
    elif method == "TY":
        Kp, Ti = 0.31 * Ku, 2.2 * Pu
    else:
        raise ValueError(f"Unknown method: {method}")
    return Kp, Kp / Ti


# ─── Excitation Signals ──────────────────────────────────────────────────

# Maximal-length Fibonacci LFSR taps (1-indexed bit positions).
_LFSR_TAPS = {
    5: (5, 3), 6: (6, 5), 7: (7, 6), 8: (8, 6, 5, 4), 9: (9, 5), 10: (10, 7),
    11: (11, 9), 12: (12, 6, 4, 1), 13: (13, 4, 3, 1), 14: (14, 5, 3, 1),
    15: (15, 14), 16: (16, 15, 13, 4), 17: (17, 14), 18: (18, 11), 19: (19, 6, 2, 1),
    20: (20, 17),
}


def generate_prbs(length: int, amplitude: float = 1.0, min_len: int = 1,
                  seed: int | None = None, clock_div: int | None = None) -> np.ndarray:
    """
    Maximal-length pseudo-random binary sequence, values +-amplitude.

    Args:
        length: Number of samples
        amplitude: Output level
        min_len: Samples per PRBS chip (shortest constant interval)
        seed: Optional LFSR start state selector
        clock_div: Alias for min_len (backwards compatibility)
    """
    hold = max(1, int(clock_div if clock_div is not None else min_len))
    chips = int(math.ceil(length / hold))
    n_bits = 5
    while (1 << n_bits) - 1 < chips and n_bits < 20:
        n_bits += 1
    taps = _LFSR_TAPS[n_bits]
    period = (1 << n_bits) - 1
    state = ((seed or 0) % period) + 1
    out = np.empty(chips)
    for i in range(chips):
        bit = 0
        for tp in taps:
            bit ^= (state >> (tp - 1)) & 1
        state = ((state << 1) | bit) & period
        out[i] = amplitude if (state & 1) else -amplitude
    return np.repeat(out, hold)[:length]


def chirp_signal(f_start: float, f_end: float, duration: float, dt: float,
                 amplitude: float = 1.0, method: Literal["log", "linear"] = "log"
                 ) -> tuple[np.ndarray, np.ndarray]:
    """Frequency sweep from f_start to f_end (Hz). Returns (t, u)."""
    n = int(round(duration / dt)) + 1
    t = np.arange(n) * dt
    if method == "linear":
        phase = 2 * np.pi * (f_start * t + 0.5 * (f_end - f_start) / duration * t ** 2)
    else:
        k = (f_end / f_start) ** (1.0 / duration)
        phase = 2 * np.pi * f_start * (k ** t - 1.0) / math.log(k)
    return t, amplitude * np.sin(phase)


def generate_chirp(length: int, f_start: float, f_end: float, dt: float,
                   amplitude: float = 1.0) -> np.ndarray:
    """Backwards-compatible chirp of `length` samples."""
    return chirp_signal(f_start, f_end, (length - 1) * dt, dt, amplitude)[1][:length]


# ─── Frequency Response Estimation ───────────────────────────────────────

def estimate_frequency_response(t: np.ndarray, u: np.ndarray, y: np.ndarray,
                                nperseg: int | None = None) -> dict:
    """
    Welch-averaged H1 estimate G(f) = S_uy / S_uu.

    Returns dict with 'freq' (Hz), 'mag', 'phase' (rad) and 'coherence', DC excluded.
    """
    t = np.asarray(t, dtype=float)
    u = np.asarray(u, dtype=float)
    y = np.asarray(y, dtype=float)
    n = len(u)
    dt = float(np.median(np.diff(t)))
    if nperseg is None:
        nperseg = 1 << max(6, int(math.log2(max(64, n // 4))))
    nperseg = min(nperseg, n)
    step = nperseg // 2
    win = np.hanning(nperseg)
    Suu = Syy = 0.0
    Suy = 0.0
    count = 0
    for s in range(0, n - nperseg + 1, step):
        us = u[s:s + nperseg]
        ys = y[s:s + nperseg]
        U = np.fft.rfft((us - us.mean()) * win)
        Y = np.fft.rfft((ys - ys.mean()) * win)
        Suu = Suu + np.abs(U) ** 2
        Syy = Syy + np.abs(Y) ** 2
        Suy = Suy + np.conj(U) * Y
        count += 1
    if count == 0:
        raise ValueError("Signal too short for frequency response estimate")
    freq = np.fft.rfftfreq(nperseg, dt)
    G = Suy / np.maximum(Suu, 1e-300)
    coh = np.abs(Suy) ** 2 / np.maximum(Suu * Syy, 1e-300)
    return {"freq": freq[1:], "mag": np.abs(G)[1:], "phase": np.angle(G)[1:],
            "coherence": coh[1:]}


def frequency_response_from_prbs(input_signal: np.ndarray, output_signal: np.ndarray,
                                 dt: float, n_fft: int = 1024):
    """Backwards-compatible wrapper returning (freq, mag, phase)."""
    t = np.arange(len(input_signal)) * dt
    r = estimate_frequency_response(t, input_signal, output_signal, nperseg=n_fft)
    return r["freq"], r["mag"], r["phase"]


# ─── Step Response Metrics ───────────────────────────────────────────────

def step_metrics(rpm: np.ndarray, target: float, dt: float,
                 band_pct: float = 0.02, min_band: float = 0.0) -> StepMetrics:
    """
    Metrics of a closed-loop step 0 -> target (sample i at t=(i+1)*dt).

    The settle band is max(band_pct*|target|, min_band). The autotune uses
    band_pct=0.05, min_band=1.3 rpm (one encoder count at 50 ms).
    """
    rpm = np.asarray(rpm, dtype=float)
    if target == 0 or len(rpm) == 0:
        raise ValueError("step_metrics needs a non-zero target and data")
    sign = 1.0 if target > 0 else -1.0
    r = rpm * sign
    tgt = abs(target)
    y = _smooth(r)

    rise = _crossing(y, 0.9 * tgt, dt)
    delay = _crossing(y, 0.1 * tgt, dt)
    peak = float(np.max(y))
    overshoot = max(0.0, (peak - tgt) / tgt * 100.0)
    undershoot = max(0.0, -float(np.min(y)) / tgt * 100.0)

    band = max(band_pct * tgt, min_band)
    outside = np.nonzero(np.abs(y - tgt) > band)[0]
    # settling time: start of the final run of samples inside the band (sample i is at (i+1)*dt)
    settle = float(min(outside[-1] + 2, len(y)) * dt) if len(outside) else dt

    final = _steady(r)
    tail = r[-max(3, int(len(r) * 0.3)):]
    ripple = float(np.max(tail) - np.min(tail))

    return StepMetrics(
        rise_90_s=rise,
        overshoot_pct=float(overshoot),
        settle_2pct_s=settle,
        steady_state=float(final * sign),
        ripple_pp=ripple,
        peak=float(peak * sign),
        undershoot_pct=float(undershoot),
        delay_s=delay,
        steady_error=float((tgt - final) * sign),
    )


# ─── Stability Analysis ──────────────────────────────────────────────────

_W = np.logspace(-3, 5, 6000)  # rad/s


def sampled_plant_response(K: float, tau: float, L: float, h: float, w: np.ndarray) -> np.ndarray:
    """
    Exact discrete frequency response G(e^{jwh}) of a FOPDT motor as the PID_TEST firmware sees it:
    the PWM is held for one period h, the speed is the mean over the last period (counts / h), and
    the controller uses the speed measured over the previous period.

    `L` is the dead time as identified from that sampled speed: the averaging already shows up as
    about h/2 of extra delay in the fit, so the physical delay is taken as max(L - h/2, 0).
    """
    Lp = max(L - h / 2.0, 0.0)

    def S(t):  # integral of the unit-step response (step at t=0, delay Lp)
        a = np.asarray(t, dtype=float) - Lp
        ap = np.clip(a, 0.0, None)
        return np.where(a > 0, K * (ap - tau * (1.0 - np.exp(-ap / tau))), 0.0)

    # g_j: mean speed over period j caused by a unit PWM pulse in period 0. From n0 on it is geometric.
    n0 = int(math.floor(Lp / h)) + 2
    Sv = S(np.arange(-1, n0 + 2) * h)                       # times (j-1)h for j = 0 .. n0+2
    g = (Sv[2:] - 2.0 * Sv[1:-1] + Sv[:-2]) / h             # g_0 .. g_n0
    zinv = np.exp(-1j * np.outer(w * h, np.arange(1, n0 + 1)))   # z^-(j+1), j = 0 .. n0-1
    r = math.exp(-h / tau)
    zi = np.exp(-1j * w * h)
    tail = g[n0] * zi ** (n0 + 1) / (1.0 - r * zi)           # sum_{j>=n0} g_n0 r^(j-n0) z^-(j+1)
    return zinv @ g[:n0] + tail


def _margins(w: np.ndarray, Lw: np.ndarray) -> tuple[float, float, float, float]:
    mag = np.abs(Lw)
    phase = np.unwrap(np.angle(Lw))
    # Integrator phase starts at -90 deg; unwrap may start at an offset of 2*pi*k.
    phase -= 2 * np.pi * np.round((phase[0] + np.pi / 2) / (2 * np.pi))

    # Gain margin: first crossing of -180 deg
    gm_db = float("inf")
    idx = np.nonzero((phase[:-1] > -np.pi) & (phase[1:] <= -np.pi))[0]
    if len(idx):
        i = idx[0]
        f = (-np.pi - phase[i]) / (phase[i + 1] - phase[i])
        m = mag[i] + f * (mag[i + 1] - mag[i])
        gm_db = float(-20 * np.log10(m)) if m > 0 else float("inf")

    # Phase margin: first gain crossover (|L| goes from >1 to <=1)
    pm_deg, dm = float("inf"), float("inf")
    idx = np.nonzero((mag[:-1] > 1.0) & (mag[1:] <= 1.0))[0]
    if len(idx):
        i = idx[0]
        f = (1.0 - mag[i]) / (mag[i + 1] - mag[i])
        ph = phase[i] + f * (phase[i + 1] - phase[i])
        wc = w[i] + f * (w[i + 1] - w[i])
        pm = np.pi + ph
        pm_deg = float(np.degrees(pm))
        dm = float(pm / wc) if wc > 0 else float("inf")

    Ms = float(np.max(np.abs(1.0 / (1.0 + Lw))))
    return gm_db, pm_deg, dm, Ms


def stability_margins(K: float, tau: float, L: float, Kp: float, Ki: float,
                      Kd: float = 0.0, Tf: float = 0.0, h: float = 0.0) -> tuple[float, float, float, float]:
    """
    Margins of the speed loop.

    h = 0: continuous loop C(s) G(s), G = K e^{-Ls}/(tau s + 1), C = Kp + Ki/s + Kd s/(Tf s + 1).
    h > 0: the loop exactly as the firmware runs it every h seconds (see sampled_plant_response;
           L is then the identified dead time), with the firmware's PID
           C(z) = Kp + Ki h / (1 - z^-1) + Kd (1 - z^-1) / h.

    Returns (gain_margin_db, phase_margin_deg, delay_margin_s, Ms). Margins that do
    not exist on the evaluated frequency range are returned as +inf.
    """
    if h > 0:
        w = np.logspace(-3, math.log10(math.pi / h), 3000)
        G = sampled_plant_response(K, tau, L, h, w)
        zinv = np.exp(-1j * w * h)
        C = Kp + Ki * h / (1.0 - zinv) + Kd * (1.0 - zinv) / h
        return _margins(w, G * C)
    s = 1j * _W
    G = K * np.exp(-L * s) / (tau * s + 1.0)
    C = Kp + Ki / s + (Kd * s / (Tf * s + 1.0) if Kd else 0.0)
    return _margins(_W, G * C)


# ─── Common Tau_c (Shared Closed-Loop Time Constant) ─────────────────────

def common_tau_c(models: list[FOPDTModel], tau_c_factor: float = 0.5, L_mult: float = 2.0) -> float:
    """
    Shared closed-loop time constant: the slowest motor sets it so all motors respond alike.
    tau_c = max_m max(L_mult*L_m, tau_c_factor*tau_m), with L_mult >= 1.
    """
    return max(max(max(L_mult, 1.0) * m.L, tau_c_factor * m.tau) for m in models)


# ─── PI Tuning Rules ─────────────────────────────────────────────────────

def _simc_raw(K: float, tau: float, L: float, tau_c: float) -> tuple[float, float]:
    kp = tau / (K * (tau_c + L))
    Ti = min(tau, 4.0 * (tau_c + L))
    return kp, kp / Ti


def simc_pi(K: float, tau: float, L: float, tau_c: float | None = None,
            tau_c_factor: float = 0.5, kp_max: float = KP_MAX, ki_max: float = KI_MAX
            ) -> tuple[float, float]:
    """
    SIMC PI (Skogestad 2003) for FOPDT.

    Kp = tau / (K (tau_c + L)),  Ti = min(tau, 4 (tau_c + L)).
    If tau_c is not given: tau_c = max(2 L, tau_c_factor * tau).
    Returns (Kp [PWM/rpm], Ki [PWM/(rpm*s)]), clipped to the ceilings.
    """
    if K <= 0 or tau <= 0:
        raise ValueError("simc_pi needs K > 0 and tau > 0")
    if tau_c is None:
        tau_c = max(2.0 * L, tau_c_factor * tau)
    tau_c = max(tau_c, 1e-6)
    kp, ki = _simc_raw(K, tau, L, tau_c)
    return min(kp, kp_max), min(ki, ki_max)


def imc_lambda(K: float, tau: float, L: float, lambda_factor: float = 1.0,
               kp_max: float = KP_MAX, ki_max: float = KI_MAX) -> tuple[float, float]:
    """IMC / lambda tuning: closed-loop time constant lambda = lambda_factor * (tau + L)."""
    return simc_pi(K, tau, L, tau_c=lambda_factor * (tau + L), kp_max=kp_max, ki_max=ki_max)


def amigo(K: float, tau: float, L: float, kp_max: float = KP_MAX, ki_max: float = KI_MAX
          ) -> tuple[float, float]:
    """AMIGO PI rules (Åström & Hägglund 2004) for FOPDT."""
    L = max(L, 1e-3 * tau)
    kp = 0.15 / K + (0.35 - L * tau / (L + tau) ** 2) * tau / (K * L)
    Ti = 0.35 * L + 13.0 * L * tau ** 2 / (tau ** 2 + 12.0 * L * tau + 7.0 * L ** 2)
    return min(kp, kp_max), min(kp / Ti, ki_max)


def cohen_coon(K: float, tau: float, L: float, kp_max: float = KP_MAX, ki_max: float = KI_MAX
               ) -> tuple[float, float]:
    """Cohen–Coon PI rules for FOPDT."""
    L = max(L, 1e-3 * tau)
    r = L / tau
    kp = (1.0 / K) * (1.0 / r) * (0.9 + r / 12.0)
    Ti = L * (30.0 + 3.0 * r) / (9.0 + 20.0 * r)
    return min(kp, kp_max), min(kp / Ti, ki_max)


def ms_search_tau_c(K: float, tau: float, L: float, Ms_target: float = 1.6, h: float = 0.0) -> float:
    """SIMC closed-loop time constant whose (unclipped) PI gives sensitivity peak Ms_target.
    h > 0: L is the identified dead time, the PI uses L + h/2 and Ms is that of the exact sampled loop."""
    L_rule = L + h / 2.0
    lo = 1e-4 * max(tau, L_rule, 1e-3)
    hi = 20.0 * (tau + L_rule)

    def ms(tc: float) -> float:
        kp, ki = _simc_raw(K, tau, L_rule, tc)
        gm, pm, _, m = stability_margins(K, tau, L, kp, ki, h=h)
        return float("inf") if (gm < 0 or pm < 0) else m      # unstable loop: never acceptable

    if ms(lo) <= Ms_target:   # even the most aggressive setting is robust enough
        return lo
    if ms(hi) >= Ms_target:
        return hi
    for _ in range(40):       # Ms decreases monotonically with tau_c
        mid = math.sqrt(lo * hi)
        if ms(mid) > Ms_target:
            lo = mid
        else:
            hi = mid
    return hi


def tune_for_ms(K: float, tau: float, L: float, Ms_target: float = 1.6,
                kp_max: float = KP_MAX, ki_max: float = KI_MAX) -> tuple[float, float]:
    """PI gains (SIMC structure) that achieve the target sensitivity peak Ms (1.4–2.0 typical)."""
    tc = ms_search_tau_c(K, tau, L, Ms_target)
    return simc_pi(K, tau, L, tau_c=tc, kp_max=kp_max, ki_max=ki_max)

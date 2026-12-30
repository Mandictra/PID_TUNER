"""
PID Tuner — Unit Tests for Identification Module
Tests for FOPDT model fitting, step response metrics, relay autotune, etc.
"""

import pytest
import numpy as np
from motor_tuner.math.identify import (
    FOPDTModel, StepMetrics,
    fit_fopdt_grid, identify_step_ls, identify_m_t,
    relay_autotune, simulate_relay,
    generate_prbs, chirp_signal,
    estimate_frequency_response,
    step_metrics, stability_margins,
    simc_pi, imc_lambda, amigo, tune_for_ms,
    common_tau_c,
)


class TestFOPDTModel:
    """Tests for FOPDTModel dataclass."""

    def test_model_creation(self):
        model = FOPDTModel(K=1.0, tau=0.1, L=0.02, pwm0=10.0)
        assert model.K == 1.0
        assert model.tau == 0.1
        assert model.L == 0.02
        assert model.pwm0 == 10.0

    def test_model_defaults(self):
        model = FOPDTModel(K=1.0, tau=0.1, L=0.02)
        assert model.pwm0 == 0.0
        assert model.ss_max == 0.0
        assert model.cov is None

    def test_model_str(self):
        model = FOPDTModel(K=0.15, tau=0.08, L=0.01, pwm0=12.0)
        s = str(model)
        assert "K=0.15" in s
        assert "tau=0.08" in s


class TestStepMetrics:
    """Tests for StepMetrics dataclass."""

    def test_metrics_creation(self):
        m = StepMetrics(
            rise_90_s=0.2, overshoot_pct=5.0, settle_2pct_s=0.5,
            steady_state=100.0, ripple_pp=1.0, peak=105.0,
            undershoot_pct=0.0, delay_s=0.02
        )
        assert m.rise_90_s == 0.2
        assert m.overshoot_pct == 5.0


class TestFitFOPDTGrid:
    """Tests for grid-search FOPDT fitting."""

    def test_perfect_first_order(self):
        # Generate perfect first-order step response
        dt = 0.001
        t = np.arange(0, 1.0, dt)
        K, tau = 1.0, 0.1
        y = K * (1 - np.exp(-t / tau))

        model = fit_fopdt_grid(t, y, dt)
        assert abs(model.K - K) < 0.05
        assert abs(model.tau - tau) < 0.02
        assert model.L >= 0

    def test_with_dead_time(self):
        dt = 0.001
        t = np.arange(0, 1.0, dt)
        K, tau, L = 1.0, 0.1, 0.05
        y = np.zeros_like(t)
        mask = t > L
        y[mask] = K * (1 - np.exp(-(t[mask] - L) / tau))

        model = fit_fopdt_grid(t, y, dt)
        assert abs(model.K - K) < 0.05
        assert abs(model.tau - tau) < 0.02
        assert abs(model.L - L) < 0.01

    def test_noisy_data(self):
        dt = 0.001
        t = np.arange(0, 1.0, dt)
        K, tau = 1.0, 0.1
        y = K * (1 - np.exp(-t / tau)) + np.random.normal(0, 0.02, len(t))

        model = fit_fopdt_grid(t, y, dt)
        assert abs(model.K - K) < 0.1
        assert abs(model.tau - tau) < 0.03


class TestIdentifyStepLS:
    """Tests for multi-level step least-squares identification."""

    def test_single_level(self):
        dt = 0.001
        t = np.arange(0, 1.0, dt)
        K, tau = 0.15, 0.08
        pwm_levels = [150]
        responses = [K * (1 - np.exp(-t / tau)) * 150]

        model = identify_step_ls(pwm_levels, responses, dt)
        assert abs(model.K - K) < 0.02
        assert abs(model.tau - tau) < 0.02

    def test_multi_level(self):
        dt = 0.001
        t = np.arange(0, 1.0, dt)
        K, tau, L = 0.15, 0.08, 0.01

        pwm_levels = [150, 180, 210]
        responses = []
        for pwm in pwm_levels:
            y = np.zeros_like(t)
            mask = t > L
            y[mask] = K * (pwm - 12) * (1 - np.exp(-(t[mask] - L) / tau))
            responses.append(y)

        model = identify_step_ls(pwm_levels, responses, dt)
        assert abs(model.K - K) < 0.02
        assert abs(model.tau - tau) < 0.02
        assert abs(model.L - L) < 0.01
        assert abs(model.pwm0 - 12) < 2


class TestIdentifyMT:
    """Tests for M/T encoder period method (low speed)."""

    def test_basic(self):
        # Simulate encoder counts at constant velocity
        cpr = 748
        rpm = 10.0
        dt = 0.001
        duration = 5.0
        n_samples = int(duration / dt)

        # Count increases linearly
        counts = np.arange(n_samples) * (rpm / 60.0 * cpr * dt)
        timestamps = np.arange(n_samples) * dt * 1e6

        rpm_est, tau_est = identify_m_t(counts, timestamps, cpr)
        assert abs(rpm_est - rpm) < 0.5  # Within 0.5 RPM


class TestRelayAutotune:
    """Tests for relay feedback autotune."""

    def test_simulate_relay(self):
        # Simulate relay oscillation on FOPDT
        K, tau, L = 1.0, 0.1, 0.02
        h = 0.5  # Relay amplitude

        t, y, u = simulate_relay(K, tau, L, h, duration=10.0, dt=0.001)

        # Should oscillate
        assert len(t) > 0
        assert np.max(y) > 0
        assert np.min(y) < 0

    def test_relay_autotune(self):
        # Known FOPDT: K=1, tau=0.1, L=0.02
        # Relay with h=0.5
        K, tau, L = 1.0, 0.1, 0.02
        h = 0.5

        t, y, u = simulate_relay(K, tau, L, h, duration=20.0, dt=0.001)
        Ku, Pu = relay_autotune(t, y, u)

        # Exact limit cycle of an ideal relay around a FOPDT plant:
        #   amplitude a = K h (1 - e^{-L/tau}),  Pu = 2 tau ln(2 e^{L/tau} - 1)
        # (half period = L + tau ln(2 - e^{-L/tau})), and the describing-function
        # ultimate gain is Ku = 4h / (pi a).
        a = K * h * (1 - np.exp(-L / tau))
        expected_Ku = 4 * h / (np.pi * a)
        expected_Pu = 2 * tau * np.log(2 * np.exp(L / tau) - 1)

        assert abs(Ku - expected_Ku) / expected_Ku < 0.1
        assert abs(Pu - expected_Pu) / expected_Pu < 0.1


class TestPRBS:
    """Tests for PRBS signal generation."""

    def test_generate_prbs(self):
        n = 1000
        u = generate_prbs(n, amplitude=1.0, min_len=10)

        assert len(u) == n
        assert np.all(np.abs(u) <= 1.0)
        # Check it switches
        diff = np.diff(u)
        assert np.any(diff != 0)

    def test_prbs_properties(self):
        u = generate_prbs(10000, amplitude=1.0, min_len=10)
        # Mean should be near zero
        assert abs(np.mean(u)) < 0.1
        # Autocorrelation should drop quickly
        corr = np.correlate(u - np.mean(u), u - np.mean(u), mode='full')
        corr = corr[len(corr)//2:]
        # First zero crossing should be around min_len
        zero_cross = np.where(np.diff(np.signbit(corr)))[0]
        if len(zero_cross) > 0:
            assert zero_cross[0] > 5


class TestChirpSignal:
    """Tests for chirp signal generation."""

    def test_chirp_generation(self):
        t, u = chirp_signal(f_start=1.0, f_end=50.0, duration=5.0, dt=0.001, amplitude=1.0)

        assert len(t) == len(u)
        assert t[-1] - t[0] == pytest.approx(5.0, abs=0.01)
        assert np.max(np.abs(u)) <= 1.0

    def test_frequency_sweep(self):
        t, u = chirp_signal(f_start=1.0, f_end=100.0, duration=10.0, dt=0.0001)
        # Instantaneous frequency should increase
        # Check zero crossings get closer
        zero_cross = np.where(np.diff(np.signbit(u)))[0]
        if len(zero_cross) > 10:
            early_period = zero_cross[5] - zero_cross[0]
            late_period = zero_cross[-1] - zero_cross[-6]
            assert late_period < early_period  # Frequency increased


class TestFrequencyResponse:
    """Tests for frequency response estimation."""

    def test_frd_estimation(self):
        dt = 0.001
        t = np.arange(0, 10.0, dt)

        # PRBS input
        u = generate_prbs(len(t), amplitude=10.0, min_len=10)

        # FOPDT output
        K, tau, L = 0.15, 0.08, 0.01
        # Simple simulation
        y = np.zeros_like(t)
        for i in range(1, len(t)):
            y[i] = y[i-1] + dt * (K * u[max(0, i - int(L/dt))] - y[i-1]) / tau

        frd = estimate_frequency_response(t, u, y)

        assert 'freq' in frd
        assert 'mag' in frd
        assert 'phase' in frd
        assert len(frd['freq']) == len(frd['mag']) == len(frd['phase'])

        # Check magnitude at low freq ≈ K
        low_freq_idx = np.argmin(np.abs(frd['freq'] - 1.0))
        if low_freq_idx < len(frd['mag']):
            assert abs(frd['mag'][low_freq_idx] - K) < 0.05


class TestStepMetrics:
    """Tests for step response metrics."""

    def test_ideal_step(self):
        dt = 0.001
        t = np.arange(0, 2.0, dt)
        # First-order response to step
        y = 100 * (1 - np.exp(-t / 0.2))

        m = step_metrics(y, target=100.0, dt=dt)

        assert m.rise_90_s is not None
        assert 0.15 < m.rise_90_s < 0.5  # ~2.3*tau for 90%
        assert m.overshoot_pct < 1.0  # First-order has no overshoot
        assert m.steady_state == pytest.approx(100.0, abs=1.0)

    def test_overshoot_step(self):
        dt = 0.001
        t = np.arange(0, 2.0, dt)
        # Underdamped second-order
        y = 100 * (1 - np.exp(-t/0.1) * np.cos(20*t))

        m = step_metrics(y, target=100.0, dt=dt)

        assert m.overshoot_pct > 0
        assert m.peak > 100.0


class TestStabilityMargins:
    """Tests for stability margin computation."""

    def test_first_order_margins(self):
        # FOPDT with PI controller
        K, tau, L = 1.0, 0.1, 0.02
        Kp, Ki = 5.0, 20.0  # SIMC-ish

        gm, pm, dm, Ms = stability_margins(K, tau, L, Kp, Ki)

        assert gm > 0  # Positive gain margin
        assert pm > 0  # Positive phase margin
        assert dm > 0  # Positive delay margin
        assert 1.0 < Ms < 3.0  # Reasonable sensitivity peak

    def test_robust_tuning(self):
        K, tau, L = 0.15, 0.08, 0.01
        # Ms-targeted tuning
        Kp, Ki = tune_for_ms(K, tau, L, Ms_target=1.6)

        gm, pm, dm, Ms = stability_margins(K, tau, L, Kp, Ki)
        assert abs(Ms - 1.6) < 0.1


class TestTuningMethods:
    """Tests for various tuning methods."""

    def test_simc_pi(self):
        K, tau, L = 1.0, 0.1, 0.02
        Kp, Ki = simc_pi(K, tau, L, tau_c_factor=0.5)

        assert Kp > 0
        assert Ki > 0
        # SIMC: Kp = tau/(K*(tau_c+L)), Ki = Kp/tau
        tau_c = max(2*L, 0.5*tau)
        expected_Kp = tau / (K * (tau_c + L))
        expected_Ki = expected_Kp / tau
        assert abs(Kp - expected_Kp) < 0.01
        assert abs(Ki - expected_Ki) < 0.01

    def test_imc_lambda(self):
        K, tau, L = 1.0, 0.1, 0.02
        Kp, Ki = imc_lambda(K, tau, L, lambda_factor=1.0)

        assert Kp > 0
        assert Ki > 0
        lam = 1.0 * (tau + L)
        expected_Kp = tau / (K * (lam + L))
        expected_Ki = expected_Kp / tau
        assert abs(Kp - expected_Kp) < 0.01

    def test_amigo(self):
        K, tau, L = 1.0, 0.1, 0.02
        Kp, Ki = amigo(K, tau, L)

        assert Kp > 0
        assert Ki > 0

    def test_tune_for_ms(self):
        K, tau, L = 1.0, 0.1, 0.02
        Kp, Ki = tune_for_ms(K, tau, L, Ms_target=1.6)

        assert Kp > 0
        assert Ki > 0
        gm, pm, dm, Ms = stability_margins(K, tau, L, Kp, Ki)
        assert abs(Ms - 1.6) < 0.1

    def test_common_tau_c(self):
        models = [
            FOPDTModel(K=1.0, tau=0.1, L=0.02),
            FOPDTModel(K=0.5, tau=0.2, L=0.01),
            FOPDTModel(K=2.0, tau=0.05, L=0.03),
        ]
        tau_c = common_tau_c(models)
        # Should be >= max(2*L) and reasonable
        assert tau_c >= max(2*m.L for m in models)
        assert tau_c <= 10 * max(m.tau for m in models)


class TestEdgeCases:
    """Tests for edge cases and error conditions."""

    def test_zero_dead_time(self):
        K, tau, L = 1.0, 0.1, 0.0
        Kp, Ki = simc_pi(K, tau, L)
        assert Kp > 0
        assert Ki > 0

    def test_small_tau(self):
        K, tau, L = 1.0, 0.001, 0.001
        Kp, Ki = simc_pi(K, tau, L)
        assert Kp > 0
        assert Ki > 0

    def test_large_dead_time(self):
        K, tau, L = 1.0, 0.1, 1.0
        Kp, Ki = simc_pi(K, tau, L, tau_c_factor=1.0)
        assert Kp > 0
        assert Ki > 0


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
"""
PID Tuner — Unit Tests for Tuning Module
Tests for SIMC, IMC, AMIGO, ZN, CC, Ms-targeted tuning, and auto-tune orchestration.
"""

import pytest
import numpy as np
from motor_tuner.math.tune import (
    TuningMethod, TuningResult,
    TUNING_METHODS,
    tune_pi, tune_pid, tune_for_robustness,
    AutoTuneConfig,
    GainSchedule,
)
from motor_tuner.math.identify import FOPDTModel


class TestTuningMethods:
    """Tests for tuning method registry."""

    def test_methods_exist(self):
        assert "SIMC" in TUNING_METHODS
        assert "IMC" in TUNING_METHODS
        assert "AMIGO" in TUNING_METHODS
        assert "ZN" in TUNING_METHODS
        assert "CC" in TUNING_METHODS
        assert "RELAY" in TUNING_METHODS

    def test_method_properties(self):
        simc = TUNING_METHODS["SIMC"]
        assert simc.name == "SIMC"
        assert simc.supports_robustness_target is True

        zn = TUNING_METHODS["ZN"]
        assert zn.supports_robustness_target is False


class TestTunePI:
    """Tests for PI tuning functions."""

    def test_simc_pi_basic(self):
        model = FOPDTModel(K=0.15, tau=0.08, L=0.01, pwm0=12.0)
        result = tune_pi(model, method="SIMC", robustness={"tau_c_factor": 0.5})

        assert result.method == "SIMC"
        assert result.Kp > 0
        assert result.Ki > 0
        assert result.Kd == 0.0
        assert result.Ms > 1.0
        assert result.gain_margin_db > 0
        assert result.phase_margin_deg > 0

    def test_imc_pi(self):
        model = FOPDTModel(K=0.15, tau=0.08, L=0.01)
        result = tune_pi(model, method="IMC", robustness={"lambda_factor": 1.0})

        assert result.method == "IMC"
        assert result.Kp > 0
        assert result.Ki > 0

    def test_amigo_pi(self):
        model = FOPDTModel(K=0.15, tau=0.08, L=0.01)
        result = tune_pi(model, method="AMIGO")

        assert result.method == "AMIGO"
        assert result.Kp > 0
        assert result.Ki > 0

    def test_cc_pi(self):
        model = FOPDTModel(K=0.15, tau=0.08, L=0.01)
        result = tune_pi(model, method="CC")

        assert result.method == "CC"
        assert result.Kp > 0
        assert result.Ki > 0

    def test_zn_requires_relay(self):
        model = FOPDTModel(K=0.15, tau=0.08, L=0.01)
        with pytest.raises(NotImplementedError):
            tune_pi(model, method="ZN")

    def test_relay_requires_autotune(self):
        model = FOPDTModel(K=0.15, tau=0.08, L=0.01)
        with pytest.raises(NotImplementedError):
            tune_pi(model, method="RELAY")

    def test_unknown_method(self):
        model = FOPDTModel(K=0.15, tau=0.08, L=0.01)
        with pytest.raises(ValueError):
            tune_pi(model, method="UNKNOWN")

    def test_gain_limits(self):
        model = FOPDTModel(K=0.001, tau=0.08, L=0.01)  # Very small K -> large gains
        result = tune_pi(model, method="SIMC", kp_max=10.0, ki_max=20.0)

        assert result.Kp <= 10.0
        assert result.Ki <= 20.0

    def test_feedforward_calculation(self):
        model = FOPDTModel(K=0.15, tau=0.08, L=0.01, pwm0=12.0)
        result = tune_pi(model, method="SIMC")

        # FF should be approximately 1/K
        expected_ff = min(1.0 / model.K, 10.0)
        assert result.FF == pytest.approx(expected_ff, rel=0.01)
        assert result.Offset == model.pwm0


class TestTunePID:
    """Tests for PID tuning (with derivative)."""

    def test_simc_pid(self):
        model = FOPDTModel(K=0.15, tau=0.08, L=0.01)
        result = tune_pid(model, method="SIMC")

        assert result.method == "SIMC-PID"
        assert result.Kp > 0
        assert result.Ki > 0
        assert result.Kd > 0
        assert result.Tf > 0

    def test_imc_pid(self):
        model = FOPDTModel(K=0.15, tau=0.08, L=0.01)
        result = tune_pid(model, method="IMC")

        assert result.method == "IMC-PID"
        assert result.Kd > 0

    def test_amigo_pid(self):
        model = FOPDTModel(K=0.15, tau=0.08, L=0.01)
        result = tune_pid(model, method="AMIGO")

        assert result.method == "AMIGO-PID"
        assert result.Kd > 0

    def test_derivative_filter(self):
        model = FOPDTModel(K=0.15, tau=0.08, L=0.01)
        result = tune_pid(model, method="SIMC", Tf=0.005)

        assert result.Tf == 0.005

    def test_kd_limit(self):
        model = FOPDTModel(K=0.001, tau=1.0, L=0.01)  # Large tau -> large Kd
        result = tune_pid(model, method="SIMC", kd_max=0.5)

        assert result.Kd <= 0.5


class TestTuneForRobustness:
    """Tests for Ms-targeted robustness tuning."""

    def test_simc_ms_target(self):
        model = FOPDTModel(K=0.15, tau=0.08, L=0.01)
        result = tune_for_robustness(model, Ms_target=1.6, method="SIMC")

        assert result.method == "SIMC-Ms1.6"
        assert result.Ms == pytest.approx(1.6, abs=0.1)
        assert result.robustness_target == "Ms=1.6"

    def test_imc_ms_target(self):
        model = FOPDTModel(K=0.15, tau=0.08, L=0.01)
        result = tune_for_robustness(model, Ms_target=1.8, method="IMC")

        assert result.method == "IMC-Ms1.8"
        assert result.Ms == pytest.approx(1.8, abs=0.15)

    def test_ms_range(self):
        model = FOPDTModel(K=0.15, tau=0.08, L=0.01)

        for ms_target in [1.4, 1.6, 1.8, 2.0]:
            result = tune_for_robustness(model, Ms_target=ms_target)
            assert 1.3 < result.Ms < 2.1

    def test_higher_ms_more_aggressive(self):
        model = FOPDTModel(K=0.15, tau=0.08, L=0.01)

        result_conservative = tune_for_robustness(model, Ms_target=1.4)
        result_aggressive = tune_for_robustness(model, Ms_target=2.0)

        # Higher Ms target -> higher gains
        assert result_aggressive.Kp > result_conservative.Kp
        assert result_aggressive.Ki > result_conservative.Ki


class TestAutoTuneConfig:
    """Tests for auto-tune configuration."""

    def test_default_config(self):
        config = AutoTuneConfig()
        assert config.method == "Ms-target"
        assert config.Ms_target == 1.4
        assert config.test_pwms == (150, 180, 210)
        assert config.test_duration == 2.5
        assert config.detune_factor == 0.75
        assert config.max_detune_rounds == 3

    def test_custom_config(self):
        config = AutoTuneConfig(
            method="SIMC",
            Ms_target=1.8,
            test_pwms=(100, 130, 160),
            test_duration=3.0,
            detune_factor=0.8,
        )
        assert config.method == "SIMC"
        assert config.Ms_target == 1.8
        assert config.test_pwms == (100, 130, 160)


class TestGainSchedule:
    """Tests for gain scheduling."""

    def test_empty_schedule(self):
        schedule = GainSchedule(breakpoints=[])
        gains = schedule.get_gains(100.0)

        assert gains.Kp == 0
        assert gains.Ki == 0

    def test_single_breakpoint(self):
        r1 = TuningResult("test", 2.0, 5.0, 0, 0, 3.0, 10.0, 0.1, 10, 45, 0.1, 1.6, "t1")
        schedule = GainSchedule(breakpoints=[(100.0, r1)])
        gains = schedule.get_gains(50.0)

        assert gains.Kp == 2.0
        assert gains.Ki == 5.0

    def test_interpolation(self):
        r1 = TuningResult("low", 1.0, 2.0, 0, 0, 2.0, 10.0, 0.1, 10, 45, 0.1, 1.4, "low")
        r2 = TuningResult("high", 3.0, 6.0, 0, 0, 4.0, 10.0, 0.1, 10, 45, 0.1, 1.8, "high")
        schedule = GainSchedule(breakpoints=[(50.0, r1), (100.0, r2)])

        # At midpoint
        gains = schedule.get_gains(75.0)
        assert gains.Kp == pytest.approx(2.0, abs=0.01)
        assert gains.Ki == pytest.approx(4.0, abs=0.01)

    def test_above_highest(self):
        r1 = TuningResult("low", 1.0, 2.0, 0, 0, 2.0, 10.0, 0.1, 10, 45, 0.1, 1.4, "low")
        r2 = TuningResult("high", 3.0, 6.0, 0, 0, 4.0, 10.0, 0.1, 10, 45, 0.1, 1.8, "high")
        schedule = GainSchedule(breakpoints=[(50.0, r1), (100.0, r2)])

        gains = schedule.get_gains(150.0)
        assert gains.Kp == 3.0
        assert gains.Ki == 6.0


class TestTuningResult:
    """Tests for TuningResult dataclass."""

    def test_result_creation(self):
        result = TuningResult(
            method="SIMC", Kp=2.5, Ki=10.0, Kd=0.05, Tf=0.01,
            FF=3.5, Offset=12.0, tau_c=0.1, gain_margin_db=12.0,
            phase_margin_deg=60.0, delay_margin_s=0.05, Ms=1.6,
            robustness_target="SIMC tau_c_factor=0.5"
        )
        assert result.Kp == 2.5
        assert result.Ki == 10.0
        assert result.Kd == 0.05
        assert result.FF == 3.5


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
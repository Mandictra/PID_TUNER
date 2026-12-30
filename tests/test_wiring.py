"""Runtime wiring protocol (firmware/wiring.py) and board catalog."""

from pathlib import Path

from motor_tuner.firmware.boards import BOARDS, boards_for_variant, get_board
from motor_tuner.firmware.wiring import (DRIVERS, MotorWiring, config_lines, parse_info, parse_motor,
                                         validate)

ROOT = Path(__file__).resolve().parents[1]


def test_config_lines_roundtrip():
    w = [MotorWiring("en_in1_in2", "5", "7", "8", "2", "4", reverse=True, enc_mult=4),
         MotorWiring("pwm_dir", "6", "9", "12", "3", "11")]
    lines = config_lines(["FL", "FR"], [748, 1440.5], w, 50, 120)
    assert lines[:2] == ["#N 2", "#G 50 120.00"]
    assert lines[2] == "#M1 FL 3 5 7 8 2 4 -1 4 748.00"
    assert lines[3] == "#M2 FR 1 6 9 - 3 11 1 2 1440.50"     # pin 3 dropped: PWM+DIR uses two pins
    idx, name, cpr, back = parse_motor(lines[2])
    assert (idx, name, cpr) == (0, "FL", 748.0)
    assert back == w[0]


def test_validate_catches_missing_and_duplicate_pins():
    w = [MotorWiring("in1pwm_in2dir", "5", "-", "-", "2", "4"),
         MotorWiring("in1pwm_in2dir", "6", "7", "-", "2", "D9")]
    errs = validate(["L", "R"], [748, 748], w, 4)
    assert any("IN2 pin is missing" in e for e in errs)
    assert any("pin 2 is also used" in e for e in errs)
    assert validate(["L"], [748], [MotorWiring("in1pwm_in2dir", "PA8", "PB12", "-", "PB6", "PB7")], 8) == []
    assert any("at most 4" in e for e in validate(["a", "b", "c", "d", "e"], [1] * 5, [MotorWiring()] * 5, 4))
    assert any("not a pin" in e for e in validate(["L"], [748], [MotorWiring("pwm_dir", "GPIO5", "6", "-", "2", "3")], 4))


def test_parse_info():
    b = parse_info("#INFO fw=PID_TEST ver=2.0 board=bluepill_f103c8 mcu=stm32 max=8 n=0 sample=50 "
                   "limit=120.00 pwm=255 cfg=none")
    assert b.variant == "bluepill_f103c8" and b.max_motors == 8 and not b.configured
    assert parse_info("Target:0.00 FL:0.00") is None


def test_wiring_dict_roundtrip():
    w = MotorWiring("two_pwm", "25", "26", "-", "32", "33", reverse=True, enc_mult=4)
    assert MotorWiring.from_dict(w.to_dict()) == w
    assert MotorWiring.from_dict({}) == MotorWiring()


def test_board_catalog_consistent():
    ids = [b.id for b in BOARDS]
    assert len(ids) == len(set(ids))
    for b in BOARDS:
        assert b.methods
        for ex in b.example:
            assert ex[0] in DRIVERS
        assert len(b.example) <= b.max_motors
    assert get_board("uno").avr_baud == 115200 and get_board("nano_old").avr_baud == 57600
    assert {b.id for b in boards_for_variant("atmega328p")} == {"uno", "nano", "nano_old", "promini"}
    assert {b.id for b in boards_for_variant("esp32c3")} == {"esp32c3_usb", "esp32c3_uart"}
    assert {b.id for b in boards_for_variant("esp32s3")} == {"esp32s3", "esp32s3_usb"}
    assert not any(b.family == "stm32" for b in BOARDS)      # STM32 is not offered yet


def test_every_board_has_a_firmware_env():
    ini = (ROOT / "firmware" / "platformio.ini").read_text()
    import sys
    sys.path.insert(0, str(ROOT / "tools"))
    from build_firmware import DEFAULT_ENVS, ENVS
    outputs = {ENVS[e][0] for e in DEFAULT_ENVS}            # every offered board is in the default build
    for b in BOARDS:
        assert b.binary in outputs, b.id
    for env in ENVS:
        assert f"[env:{env}]" in ini

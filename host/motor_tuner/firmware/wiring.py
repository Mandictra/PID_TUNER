"""
PID Tuner — motor wiring sent to the PID_TEST firmware at runtime.

Protocol (firmware v2, lines starting with '#'):
    #?                       -> #INFO fw=PID_TEST ver=2.0 board=<variant> mcu=<id> max=8 n=4 sample=50
                                      limit=120.00 pwm=255 cfg=ok|none
                                #M1 FL 0 25 26 - 32 33 1 2 748.00
                                ...
                                #END
    #N <n>                   number of motors
    #G <sample_ms> <limit>   control period, target clamp
    #M<i> <name> <driver> <p1> <p2> <p3> <encA> <encB> <dir> <mult> <cpr>
    #C / #W / #X             check / save + run / forget
Replies: #OK, #SAVED, #ERR <text>.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# driver key -> (firmware code, label, pin roles)
DRIVERS: dict[str, tuple[int, str, tuple[str, ...]]] = {
    "in1pwm_in2dir": (0, "2-pin H-bridge: IN1 = PWM, IN2 = direction", ("IN1 (PWM)", "IN2", "")),
    "pwm_dir": (1, "PWM + DIR driver (Cytron MD10C, MDD10A …)", ("PWM", "DIR", "")),
    "two_pwm": (2, "2 PWM inputs (DRV8833, L9110S, MX1508, BTS7960)", ("IN1 / RPWM", "IN2 / LPWM", "")),
    "en_in1_in2": (3, "EN + IN1 + IN2 (L298N, L293D, TB6612FNG)", ("EN / PWMA", "IN1", "IN2")),
}
DRIVER_BY_CODE = {v[0]: k for k, v in DRIVERS.items()}
PIN_RE = re.compile(r"^(-|\d{1,2}|[AaDd]\d{1,2}|[Pp][A-Ka-k]\d{1,2})$")
NAME_RE = re.compile(r"^[A-Za-z0-9_]{1,8}$")


@dataclass
class MotorWiring:
    driver: str = "in1pwm_in2dir"
    p1: str = "-"
    p2: str = "-"
    p3: str = "-"
    enc_a: str = "-"
    enc_b: str = "-"
    reverse: bool = False        # flips both the motor output and the measured speed
    enc_mult: int = 2            # 2 = both edges of A (default), 4 = both edges of A and B

    def pins(self) -> list[str]:
        return [self.p1, self.p2, self.p3, self.enc_a, self.enc_b]

    def to_dict(self) -> dict:
        return {"driver": self.driver, "pins": [self.p1, self.p2, self.p3], "encoder": [self.enc_a, self.enc_b],
                "reverse": self.reverse, "encoder_mode": f"x{self.enc_mult}"}

    @classmethod
    def from_dict(cls, d: dict | None) -> "MotorWiring":
        if not d:
            return cls()
        pins = list(d.get("pins", [])) + ["-"] * 3
        enc = list(d.get("encoder", [])) + ["-"] * 2
        mode = str(d.get("encoder_mode", "x2")).lstrip("xX") or "2"
        return cls(driver=d.get("driver", "in1pwm_in2dir") if d.get("driver") in DRIVERS else "in1pwm_in2dir",
                   p1=str(pins[0]), p2=str(pins[1]), p3=str(pins[2]), enc_a=str(enc[0]), enc_b=str(enc[1]),
                   reverse=bool(d.get("reverse", False)), enc_mult=4 if mode == "4" else 2)

    @classmethod
    def from_example(cls, ex: tuple) -> "MotorWiring":
        drv, p1, p2, p3, a, b = ex
        return cls(drv, p1, p2, p3, a, b)


def pin_count(driver: str) -> int:
    return 3 if driver == "en_in1_in2" else 2


def validate(names: list[str], cprs: list[float], wiring: list[MotorWiring], max_motors: int) -> list[str]:
    """Problems the app can see before asking the board (the board checks PWM / interrupt capability)."""
    errs = []
    if len(names) > max_motors:
        errs.append(f"This board drives at most {max_motors} motors; the robot has {len(names)}.")
    seen: dict[str, str] = {}
    for i, (n, cpr, w) in enumerate(zip(names, cprs, wiring)):
        tag = f"Motor {i + 1} ({n})"
        if not NAME_RE.match(n):
            errs.append(f"{tag}: name must be 1–8 letters, digits or _.")
        if not cpr or cpr <= 0:
            errs.append(f"{tag}: CPR must be > 0.")
        roles = list(DRIVERS[w.driver][2][:pin_count(w.driver)]) + ["encoder A", "encoder B"]
        pins = w.pins()[:pin_count(w.driver)] + [w.enc_a, w.enc_b]
        for role, p in zip(roles, pins):
            p = p.strip()
            if not p or p == "-":
                errs.append(f"{tag}: {role} pin is missing.")
            elif not PIN_RE.match(p):
                errs.append(f"{tag}: '{p}' is not a pin (use 25, A3 or PA8).")
            else:
                key = p.upper().lstrip("D") if not p.upper().startswith("P") else p.upper()
                if key in seen:
                    errs.append(f"{tag}: pin {p} is also used by {seen[key]}.")
                seen[key] = f"{tag} {role}"
    return errs


def config_lines(names: list[str], cprs: list[float], wiring: list[MotorWiring],
                 sample_ms: int, rpm_limit: float) -> list[str]:
    """Commands that write a full configuration (without the final #W)."""
    lines = [f"#N {len(names)}", f"#G {int(sample_ms)} {rpm_limit:.2f}"]
    for i, (n, cpr, w) in enumerate(zip(names, cprs, wiring)):
        code = DRIVERS[w.driver][0]
        pins = [p.strip() or "-" for p in w.pins()]
        if pin_count(w.driver) < 3:
            pins[2] = "-"
        lines.append(f"#M{i + 1} {n} {code} {' '.join(pins)} {-1 if w.reverse else 1} {w.enc_mult} {float(cpr):.2f}")
    return lines


# ─── parsing board replies ──

@dataclass
class BoardInfo:
    fw: str = ""
    version: str = ""
    variant: str = ""            # BOARD_VARIANT, e.g. "atmega328p", "bluepill_f103c8"
    mcu: str = ""
    max_motors: int = 0
    n_motors: int = 0
    sample_ms: int = 50
    rpm_limit: float = 120.0
    pwm_max: int = 255
    configured: bool = False
    motors: list[tuple[str, float, MotorWiring]] = field(default_factory=list)   # (name, cpr, wiring)

    @property
    def label(self) -> str:
        return f"{self.fw} {self.version} on {self.variant}" if self.fw else ""


def parse_info(line: str) -> BoardInfo | None:
    line = line.strip()
    if not line.startswith("#INFO"):
        return None
    kv = dict(p.split("=", 1) for p in line.split()[1:] if "=" in p)
    try:
        return BoardInfo(fw=kv.get("fw", ""), version=kv.get("ver", ""), variant=kv.get("board", ""),
                         mcu=kv.get("mcu", ""), max_motors=int(kv.get("max", 0)), n_motors=int(kv.get("n", 0)),
                         sample_ms=int(kv.get("sample", 50)), rpm_limit=float(kv.get("limit", 120)),
                         pwm_max=int(kv.get("pwm", 255)), configured=kv.get("cfg") == "ok")
    except ValueError:
        return None


def parse_motor(line: str) -> tuple[int, str, float, MotorWiring] | None:
    """'#M1 FL 0 25 26 - 32 33 1 2 748.00' -> (0, 'FL', 748.0, MotorWiring)"""
    parts = line.strip().split()
    if len(parts) != 11 or not parts[0].startswith("#M") or not parts[0][2:].isdigit():
        return None
    try:
        idx = int(parts[0][2:]) - 1
        drv = DRIVER_BY_CODE.get(int(parts[2]), "in1pwm_in2dir")
        w = MotorWiring(drv, parts[3], parts[4], parts[5], parts[6], parts[7],
                        reverse=int(parts[8]) < 0, enc_mult=4 if parts[9] == "4" else 2)
        return idx, parts[1], float(parts[10]), w
    except ValueError:
        return None

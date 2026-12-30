"""
PID Tuner — Motor Profile System
YAML-based motor configuration with validation.
"""

from __future__ import annotations
import hashlib
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Literal, Optional
import yaml
from jsonschema import validate, ValidationError


# ─── Profile Schema ──────────────────────────────────────────────────────

PROFILE_SCHEMA = {
    "type": "object",
    "required": ["robot_name", "motors"],
    "properties": {
        "robot_name": {"type": "string"},
        "firmware": {"type": "string"},
        "drive": {"type": "string", "enum": ["differential", "custom"]},
        "board": {"type": "string"},
        "motors": {
            "type": "array",
            "minItems": 1,
            "maxItems": 8,
            "items": {
                "type": "object",
                "required": ["id", "name", "cpr", "driver", "pwm_max"],
                "properties": {
                    "id": {"type": "string", "pattern": "^[1-8]$"},
                    "name": {"type": "string", "pattern": "^[A-Za-z0-9_]{1,8}$"},
                    "cpr": {"type": "integer", "minimum": 1, "maximum": 10000000},
                    "gear_ratio": {"type": "number", "minimum": 0.01, "maximum": 1000, "default": 1.0},
                    "driver": {"type": "string", "enum": ["h_bridge", "dir_pwm", "esc_dshot", "3phase"]},
                    "pwm_max": {"type": "integer", "minimum": 1, "maximum": 65535},
                    "poles": {"type": "integer", "minimum": 2, "maximum": 48, "default": 14},
                    "voltage_nom": {"type": "number", "minimum": 1.0, "maximum": 100.0, "default": 12.0},
                    "limits": {
                        "type": "object",
                        "properties": {
                            "rpm_max": {"type": "number", "minimum": 1, "maximum": 100000, "default": 3000},
                            "current_max": {"type": "number", "minimum": 0.1, "maximum": 200.0, "default": 10.0},
                            "temp_max": {"type": "number", "minimum": 30, "maximum": 150, "default": 80}
                        }
                    },
                    "wiring": {
                        "type": "object",
                        "properties": {
                            "driver": {"type": "string"},
                            "pins": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
                            "encoder": {"type": "array", "items": {"type": "string"}, "maxItems": 2},
                            "reverse": {"type": "boolean"},
                            "encoder_mode": {"type": "string", "enum": ["x2", "x4"]}
                        }
                    },
                    "encoder": {
                        "type": "object",
                        "properties": {
                            "type": {"type": "string", "enum": ["quad", "hall", "spi_abs", "abi"], "default": "quad"},
                            "cpr_raw": {"type": "integer", "minimum": 1, "maximum": 10000000},
                            "polarity": {"type": "integer", "enum": [-1, 1], "default": 1}
                        }
                    }
                }
            }
        }
    }
}


# ─── Data Classes ────────────────────────────────────────────────────────

@dataclass
class MotorLimits:
    rpm_max: float = 3000.0
    current_max: float = 10.0
    temp_max: float = 80.0


@dataclass
class EncoderConfig:
    type: Literal["quad", "hall", "spi_abs", "abi"] = "quad"
    cpr_raw: int = 0
    polarity: int = 1


@dataclass
class MotorProfile:
    """Single motor configuration."""
    id: str                    # "1".."8"
    name: str                  # "FL", "FR", etc.
    cpr: int                   # Effective CPR (after gearing)
    gear_ratio: float = 1.0
    driver: Literal["h_bridge", "dir_pwm", "esc_dshot", "3phase"] = "h_bridge"
    pwm_max: int = 255
    poles: int = 14
    voltage_nom: float = 12.0
    limits: MotorLimits = field(default_factory=MotorLimits)
    encoder: EncoderConfig = field(default_factory=EncoderConfig)
    wiring: dict = field(default_factory=dict)   # board pins / driver, see firmware/wiring.py ({} = not set)

    def __post_init__(self):
        if self.encoder.cpr_raw == 0:
            self.encoder.cpr_raw = self.cpr


@dataclass
class RobotProfile:
    """Complete robot profile."""
    robot_name: str
    firmware: str = "pid_test_v1"
    motors: list[MotorProfile] = field(default_factory=list)
    drive: str = "custom"          # "differential" (left / right sides) or "custom"
    board: str = ""                # board id from firmware/boards.py ('' = not chosen)

    def __post_init__(self):
        # Sort by motor id
        self.motors.sort(key=lambda m: int(m.id))

    @property
    def n_motors(self) -> int:
        return len(self.motors)

    def get_motor(self, motor_id: str) -> Optional[MotorProfile]:
        for m in self.motors:
            if m.id == motor_id:
                return m
        return None

    def motor_names(self) -> list[str]:
        return [m.name for m in self.motors]

    def cpr_list(self) -> list[int]:
        return [m.cpr for m in self.motors]

    def hash(self) -> str:
        """SHA256 of profile for reproducibility."""
        data = yaml.dump(asdict(self), sort_keys=True).encode()
        return hashlib.sha256(data).hexdigest()[:16]


# ─── Loader ──────────────────────────────────────────────────────────────

class ProfileLoader:
    """Load and validate motor profiles from YAML."""

    @staticmethod
    def load(path: str | Path) -> RobotProfile:
        """Load profile from YAML file."""
        path = Path(path)
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f)

        # Validate
        validate(instance=data, schema=PROFILE_SCHEMA)

        # Convert to dataclasses
        motors = []
        for m in data["motors"]:
            limits = MotorLimits(**(m.get("limits", {})))
            encoder = EncoderConfig(**(m.get("encoder", {})))

            motors.append(MotorProfile(
                id=m["id"],
                name=m["name"],
                cpr=m["cpr"],
                gear_ratio=m.get("gear_ratio", 1.0),
                driver=m["driver"],
                pwm_max=m["pwm_max"],
                poles=m.get("poles", 14),
                voltage_nom=m.get("voltage_nom", 12.0),
                limits=limits,
                encoder=encoder,
                wiring=dict(m.get("wiring", {}) or {}),
            ))

        return RobotProfile(
            robot_name=data["robot_name"],
            firmware=data.get("firmware", "pid_test_v1"),
            motors=motors,
            drive=data.get("drive", "custom"),
            board=data.get("board", "") or "",
        )

    @staticmethod
    def save(profile: RobotProfile, path: str | Path):
        """Save profile to YAML file."""
        path = Path(path)
        data = {
            "robot_name": profile.robot_name,
            "firmware": profile.firmware,
            "drive": profile.drive,
            "motors": []
        }
        if profile.board:
            data["board"] = profile.board
        for m in profile.motors:
            data["motors"].append({
                "id": m.id,
                "name": m.name,
                "cpr": m.cpr,
                "gear_ratio": m.gear_ratio,
                "driver": m.driver,
                "pwm_max": m.pwm_max,
                "poles": m.poles,
                "voltage_nom": m.voltage_nom,
                "limits": asdict(m.limits),
                "encoder": asdict(m.encoder)
            })
            if m.wiring:
                data["motors"][-1]["wiring"] = m.wiring
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"# PID Tuner robot profile: {profile.robot_name}\n"
                    "# Motor order = firmware channel order (motor 1 = channel 1, ...)\n\n")
            yaml.dump(data, f, sort_keys=False, default_flow_style=False, allow_unicode=True)


# ─── Built-in Profiles ───────────────────────────────────────────────────

BUILTIN_PROFILES = {
    "quad_4wd": RobotProfile(
        robot_name="Quad 4WD",
        firmware="pid_test_v1",
        drive="differential",
        motors=[
            MotorProfile("1", "FL", 748, 1.0, "h_bridge", 255, 14, 12.0),
            MotorProfile("2", "FR", 748, 1.0, "h_bridge", 255, 14, 12.0),
            MotorProfile("3", "RL", 748, 1.0, "h_bridge", 255, 14, 12.0),
            MotorProfile("4", "RR", 748, 1.0, "h_bridge", 255, 14, 12.0),
        ]
    ),
    "rover_diff": RobotProfile(
        robot_name="Differential Rover",
        firmware="pid_test_v1",
        drive="differential",
        motors=[
            MotorProfile("1", "LEFT", 1440, 30.0, "h_bridge", 255, 12, 12.0,
                        MotorLimits(200, 5, 80),
                        EncoderConfig("quad", 48)),
            MotorProfile("2", "RIGHT", 1440, 30.0, "h_bridge", 255, 12, 12.0,
                        MotorLimits(200, 5, 80),
                        EncoderConfig("quad", 48)),
        ]
    ),
}


def get_builtin(name: str) -> Optional[RobotProfile]:
    """Get built-in profile by name."""
    return BUILTIN_PROFILES.get(name)


def list_builtins() -> list[str]:
    """List available built-in profiles."""
    return list(BUILTIN_PROFILES.keys())
"""
PID Tuner — Application settings

Persisted with QSettings. On first run, values are seeded from a `.env` file
(current directory or host/): SERIAL_PORT, BAUD_RATE, GAINS_FILE, GAINS_HEADER, AUTOLOAD_GAINS.

Portable build (see paths.py): settings live in <app>/data/settings.ini and paths inside the app
folder are stored relative to it, so the app keeps working from a flash drive on any laptop.
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from . import paths
from .math.tune import AutoTuneConfig

ORG, APP = "PIDTuner", "PIDTuner"
SETTINGS_ENV = "PID_TUNER_SETTINGS"     # path of an .ini file to use instead of the user settings


def open_settings():
    """The app's QSettings: the per-user store, or the .ini file named by $PID_TUNER_SETTINGS
    (portable installs, tests)."""
    from PySide6.QtCore import QSettings
    path = os.environ.get(SETTINGS_ENV)
    if not path and paths.is_portable():
        path = str(paths.data_dir() / "settings.ini")
    if path:
        return QSettings(path, QSettings.Format.IniFormat)
    return QSettings(ORG, APP)


def _parse_env_file() -> dict[str, str]:
    for p in (Path.cwd() / ".env", Path(__file__).resolve().parents[1] / ".env"):
        if p.is_file():
            out = {}
            for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    out[k.strip()] = v.split("#", 1)[0].strip().strip('"').strip("'")
            return out
    return {}


def _env(key: str, default: str = "") -> str:
    return os.environ.get(key) or _parse_env_file().get(key, default)


def _default_gains_file() -> str:
    if paths.is_portable():
        return str(paths.data_dir() / "tuned_gains.json")
    return _env("GAINS_FILE", "tuned_gains.json")


def _default_report_dir() -> str:
    if paths.is_portable():
        return str(paths.data_dir() / "reports")
    return str(Path.home() / "PID Tuner Reports")


PATH_FIELDS = ("gains_file", "gains_header", "report_dir", "profile_path")


@dataclass
class Settings:
    # connection
    transport: str = "serial"            # "serial" | "sim"
    serial_port: str = field(default_factory=lambda: _env("SERIAL_PORT", ""))
    baud_rate: int = field(default_factory=lambda: int(_env("BAUD_RATE", "115200") or 115200))
    sim_speed: float = 1.0
    sample_dt: float = 0.05              # firmware SAMPLE_TIME_MS / 1000
    fw_ticks_per_rev: float = 748.0      # firmware TICKS_PER_REV (counts -> rpm conversion on the board)
    rpm_limit: float = 120.0             # firmware target clamp
    # files
    gains_file: str = field(default_factory=_default_gains_file)
    auto_load_gains: bool = field(default_factory=lambda: _env("AUTOLOAD_GAINS", "1") == "1")
    auto_save_after_autotune: bool = True
    report_dir: str = field(default_factory=_default_report_dir)
    gains_header: str = field(default_factory=lambda: _env("GAINS_HEADER", ""))
    # board (Board & Firmware dialog)
    board_id: str = ""                   # last board chosen for upload (firmware/boards.py)
    upload_method: str = ""
    # robot
    profile_path: str = ""               # robot profile YAML loaded at start-up ('' = default motors)
    # ui
    theme: str = "light"
    operator: str = ""
    # autotune
    autotune: AutoTuneConfig = field(default_factory=AutoTuneConfig)

    def gains_header_path(self) -> str:
        """Where SAVE GAINS writes the C header ('' = next to the JSON file)."""
        return self.gains_header

    # ─── persistence ──
    def load(self) -> "Settings":
        qs = open_settings()
        for f in fields(self):
            if f.name == "autotune":
                continue
            if qs.contains(f.name):
                setattr(self, f.name, _coerce(qs.value(f.name), getattr(self, f.name)))
        qs.beginGroup("autotune")
        for f in fields(self.autotune):
            if qs.contains(f.name):
                setattr(self.autotune, f.name, _coerce(qs.value(f.name), getattr(self.autotune, f.name)))
        qs.endGroup()
        for name in PATH_FIELDS:
            setattr(self, name, paths.from_stored(getattr(self, name)))
        if not qs.contains("autotune_v2"):
            # The Ms target default changed from 1.6 to 1.4; every save stored the old default, so move an
            # untouched 1.6 to the new one once. Any other value was chosen by the user and is kept.
            if abs(self.autotune.Ms_target - 1.6) < 1e-9:
                self.autotune.Ms_target = 1.4
                qs.setValue("autotune/Ms_target", 1.4)
            qs.setValue("autotune_v2", True)
        if not qs.contains("ui/style_v2"):
            # first start with the instrument-style UI: default to the light (white) theme
            self.theme = "light"
            qs.setValue("ui/style_v2", True)
        return self

    def save(self):
        qs = open_settings()
        for k, v in asdict(self).items():
            if k == "autotune":
                continue
            qs.setValue(k, paths.to_stored(v) if k in PATH_FIELDS else v)
        qs.beginGroup("autotune")
        for k, v in asdict(self.autotune).items():
            qs.setValue(k, ",".join(str(x) for x in v) if isinstance(v, tuple) else v)
        qs.endGroup()
        qs.sync()


def _coerce(value, like):
    """QSettings returns strings on some platforms: convert back to the default's type."""
    if value is None:
        return like
    try:
        if isinstance(like, bool):
            return value if isinstance(value, bool) else str(value).lower() in ("1", "true", "yes")
        if isinstance(like, int):
            return int(float(value))
        if isinstance(like, float):
            return float(value)
        if isinstance(like, tuple):
            if isinstance(value, (list, tuple)):
                items = list(value)
            else:
                items = [x for x in str(value).split(",") if x.strip()]
            conv = type(like[0]) if like else float
            return tuple(conv(float(x)) if conv is int else conv(x) for x in items)
        return str(value)
    except (TypeError, ValueError):
        return like


def parse_number_list(text: str, kind=float) -> tuple:
    """'150, 180 210' -> (150, 180, 210)."""
    parts = [p for p in text.replace(";", ",").replace(" ", ",").split(",") if p.strip()]
    return tuple(kind(float(p)) if kind is int else kind(p) for p in parts)

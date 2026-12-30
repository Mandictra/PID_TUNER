"""
PID Tuner — where things live.

Development checkout:  <repo>/host/motor_tuner/...   app_dir() = <repo>
Portable build:        <folder>/PIDTuner.exe          app_dir() = <folder>

Next to the app:
    firmware_bin/   prebuilt PID_TEST binaries, one per board family (+ manifest.json)
    flash_tools/    avrdude (esptool is built into the app)
    profiles/       example robot profiles
    data/           portable mode only: settings, gains, robot profile, reports
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_dir() -> Path:
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def firmware_dir() -> Path:
    return app_dir() / "firmware_bin"


def tools_dir() -> Path:
    return app_dir() / "flash_tools"


def profiles_dir() -> Path:
    return app_dir() / "profiles"


def is_portable() -> bool:
    """Portable mode: the frozen app, unless a file 'installed.txt' sits next to the exe.
    Everything the app writes then goes to <app>/data, so it runs from a flash drive and
    leaves nothing on the laptop."""
    if os.environ.get("PID_TUNER_PORTABLE") == "1":
        return True
    return is_frozen() and not (app_dir() / "installed.txt").exists()


def data_dir() -> Path:
    d = app_dir() / "data"
    d.mkdir(parents=True, exist_ok=True)
    return d


def to_stored(path: str) -> str:
    """Path to remember in the settings: relative to the app folder when it is inside it, so the
    settings still work when the flash drive gets another drive letter on the next laptop."""
    if not path or not is_portable():
        return path
    try:
        return str(Path(path).resolve().relative_to(app_dir()))
    except ValueError:
        return path


def from_stored(path: str) -> str:
    if not path or not is_portable():
        return path
    p = Path(path)
    return str(app_dir() / p) if not p.is_absolute() else path

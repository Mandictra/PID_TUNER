"""
Build the portable Windows app: dist/PIDTuner/ (copy anywhere, run PIDTuner.exe) and a zip of it.

    python tools/build_portable.py                 # uses existing firmware_bin/ and flash_tools/
    python tools/build_portable.py --firmware      # rebuild the firmware first
    python tools/build_portable.py --tools         # (re)collect the upload tools first

Run with the project venv (it has PySide6, esptool and PyInstaller):
    .venv\\Scripts\\python tools\\build_portable.py --firmware --tools
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
APP = DIST / "PIDTuner"
sys.path.insert(0, str(ROOT / "host"))

PORTABLE_README = """PID Tuner {version} — portable

Run PIDTuner.exe. Nothing to install: the folder can live on a flash drive or anywhere on a laptop.
Settings, gains (data\\tuned_gains.json), the robot profile and reports are kept in the data\\ folder
next to the exe. Delete the folder to remove everything.

First time with a board
  1. Plug the board in.
  2. Board > Upload Firmware (Ctrl+U): pick your board and its COM port, press Upload.
  3. Board > Motor Wiring (Ctrl+Shift+W): pick the motor driver, type the pins, Write to board.
  4. Lift the wheels, then tune (Run > Autotune, Ctrl+T). Save gains with Ctrl+S.

Boards: ESP32 / ESP32-S3 / ESP32-C3, Arduino Uno / Nano / Mega / Leonardo / Pro Mini.
ESP32-S3 / C3 boards with two USB sockets work through either socket.

USB drivers
  Most boards work straight away on Windows 10/11. Cheap clones with a CH340 or CP2102 chip need the
  driver once (Windows Update usually installs it). See drivers\\README.txt.

To install it for one user instead (settings in the user profile): create an empty file
installed.txt next to PIDTuner.exe.
"""

DRIVERS_README = """USB drivers (needed once per PC, administrator rights)

CH340 / CH341 (most cheap Arduino Nano / Uno clones, many ESP32 boards)
    https://www.wch-ic.com/downloads/CH341SER_EXE.html
CP210x (ESP32 DevKit, NodeMCU)
    https://www.silabs.com/developers/usb-to-uart-bridge-vcp-drivers
FTDI (Pro Mini adapters)
    https://ftdichip.com/drivers/vcp-drivers/
ESP32-S3 / ESP32-C3 native USB
    No driver needed on Windows 10/11.

Windows 10/11 usually installs CH340, CP210x and FTDI drivers automatically through Windows Update
the first time the board is plugged in (give it a minute).
"""


def run(cmd, **kw):
    print(">", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def make_icon():
    """packaging/pid_tuner.ico, drawn with Qt (no extra dependency)."""
    ico = ROOT / "packaging" / "pid_tuner.ico"
    if ico.is_file():
        return
    code = r'''
import sys
from PySide6.QtCore import Qt, QRectF, QPointF
from PySide6.QtGui import QGuiApplication, QImage, QPainter, QColor, QPen, QPainterPath
app = QGuiApplication([])
img = QImage(256, 256, QImage.Format.Format_ARGB32)
img.fill(Qt.GlobalColor.transparent)
p = QPainter(img); p.setRenderHint(QPainter.RenderHint.Antialiasing)
p.setBrush(QColor("#1f4fd1")); p.setPen(Qt.PenStyle.NoPen); p.drawRoundedRect(QRectF(8, 8, 240, 240), 48, 48)
pen = QPen(QColor("#ffffff"), 18); pen.setCapStyle(Qt.PenCapStyle.RoundCap); p.setPen(pen)
path = QPainterPath(QPointF(40, 190)); path.cubicTo(80, 190, 90, 60, 130, 60); path.cubicTo(170, 60, 160, 128, 216, 128)
p.setBrush(Qt.BrushStyle.NoBrush); p.drawPath(path)
pen2 = QPen(QColor("#9fc0ff"), 8, Qt.PenStyle.DashLine); p.setPen(pen2); p.drawLine(40, 128, 216, 128)
p.end()
sys.exit(0 if img.save(sys.argv[1], "ICO") else 1)
'''
    r = subprocess.run([sys.executable, "-c", code, str(ico)])
    print("icon:", "ok" if r.returncode == 0 else "skipped (Qt ICO writer unavailable)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--firmware", action="store_true", help="rebuild firmware_bin/ with PlatformIO first")
    ap.add_argument("--tools", action="store_true", help="re-collect flash_tools/ first")
    ap.add_argument("--no-zip", action="store_true")
    ap.add_argument("--dist", type=Path, default=None,
                    help="output folder instead of dist/ (e.g. when dist/PIDTuner is open in Explorer)")
    args = ap.parse_args()
    global DIST, APP
    if args.dist:
        DIST = args.dist.resolve()
        APP = DIST / "PIDTuner"

    if args.firmware:
        run([sys.executable, ROOT / "tools" / "build_firmware.py"])
    if args.tools:
        run([sys.executable, ROOT / "tools" / "fetch_flash_tools.py"])
    for need in ("firmware_bin", "flash_tools"):
        if not (ROOT / need).is_dir():
            sys.exit(f"{need}/ is missing: run with --firmware / --tools")

    from motor_tuner import __version__ as version
    make_icon()
    run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--distpath", DIST,
         "--workpath", ROOT / "build" / "pyinstaller", ROOT / "packaging" / "pid_tuner.spec"])

    # bundled folders next to the exe (visible, replaceable)
    for name in ("firmware_bin", "flash_tools", "profiles"):
        dst = APP / name
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(ROOT / name, dst)
    (APP / "drivers").mkdir(exist_ok=True)
    (APP / "drivers" / "README.txt").write_text(DRIVERS_README, encoding="utf-8")
    manual = ROOT / "docs" / "manual" / "pid_tuner_manual.pdf"
    if manual.is_file():
        shutil.copy2(manual, APP / "PID Tuner manual.pdf")
    (APP / "README.txt").write_text(PORTABLE_README.format(version=version), encoding="utf-8")
    (APP / "data").mkdir(exist_ok=True)
    for stale in ("data/settings.ini", "installed.txt"):
        (APP / stale).unlink(missing_ok=True)

    size = sum(f.stat().st_size for f in APP.rglob("*") if f.is_file())
    print(f"\n{APP}  ({size / 1e6:.0f} MB)")
    if not args.no_zip:
        zpath = DIST / f"PIDTuner-{version}-win64-portable.zip"
        zpath.unlink(missing_ok=True)
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for f in sorted(APP.rglob("*")):
                z.write(f, Path("PIDTuner") / f.relative_to(APP))
        print(f"{zpath}  ({zpath.stat().st_size / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()

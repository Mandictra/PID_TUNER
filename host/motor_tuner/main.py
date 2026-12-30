"""
PID Tuner — entry point.

    pid-tuner                       connect to the configured / first serial port
    pid-tuner --sim                 four simulated motors
    pid-tuner --port COM5 --baud 115200 --profile profiles/4wd.yaml --theme dark
"""

from __future__ import annotations

import argparse
import sys


def _parse(argv):
    p = argparse.ArgumentParser(prog="pid-tuner", description="Motor PID tuning dashboard")
    p.add_argument("--sim", action="store_true", help="use simulated motors instead of a serial port")
    p.add_argument("--sim-speed", type=float, help="simulation time factor (default 1)")
    p.add_argument("--port", help="serial port, e.g. COM5 or /dev/ttyUSB0")
    p.add_argument("--baud", type=int, help="baud rate (default 115200)")
    p.add_argument("--profile", help="robot profile YAML (motor names, CPR)")
    p.add_argument("--theme", choices=["auto", "light", "dark"], help="colour theme")
    p.add_argument("--no-connect", action="store_true", help="start without connecting")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse(sys.argv[1:] if argv is None else argv)

    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QApplication, QMessageBox

    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("PID Tuner")
    app.setOrganizationName("PIDTuner")

    from .config import Settings
    from .main_window import MainWindow
    from .profiles.loader import ProfileLoader
    from .styles.theme import ThemeMode, apply_theme

    settings = Settings().load()
    # command-line options apply to this session and are remembered
    if args.sim:
        settings.transport = "sim"
    elif args.port:
        settings.transport = "serial"
        settings.serial_port = args.port
    if args.sim_speed:
        settings.sim_speed = args.sim_speed
    if args.baud:
        settings.baud_rate = args.baud
    if args.theme:
        settings.theme = args.theme

    apply_theme(app, ThemeMode(settings.theme))

    profile = None
    if args.profile:
        try:
            profile = ProfileLoader.load(args.profile)
        except Exception as e:
            QMessageBox.critical(None, "Invalid profile", f"{args.profile}\n\n{e}")
            return 2
        settings.profile_path = args.profile
    elif settings.profile_path:                       # robot from the last session
        try:
            profile = ProfileLoader.load(settings.profile_path)
        except Exception:
            settings.profile_path = ""

    win = MainWindow(settings, profile=profile, autoconnect=not args.no_connect)
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())

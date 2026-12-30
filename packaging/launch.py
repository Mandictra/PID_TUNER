"""Entry point of the portable PIDTuner.exe (PyInstaller)."""
import sys

from motor_tuner.main import main

if __name__ == "__main__":
    sys.exit(main())

"""
PID Tuner — Professional Motor PID Tuning Dashboard
====================================================

Hardware-agnostic PID tuning for any motor with an encoder:
system identification (FOPDT step fit, relay, PRBS), SIMC / IMC / AMIGO /
Ms-targeted tuning, closed-loop verification, exports and reports.

Run the dashboard:
    pid-tuner --sim                # no hardware needed
    python -m motor_tuner --port COM3
"""

__version__ = "2.0.0"
__author__ = "PID Tuner Contributors"
__license__ = "MIT"

__all__ = ["run_dashboard", "__version__"]


def run_dashboard(argv: list[str] | None = None) -> int:
    """Start the Qt dashboard (imported lazily so the math modules stay Qt-free)."""
    from .main import main
    return main(argv)

"""
PID Tuner — Sidebar Widgets

Cards stacked in the left column:
    MotorSelector   which motor the gain editor / tests act on, live rpm per motor
    TargetCard      closed-loop speed setpoint
    GainEditor      Kp, Ki, Kd, FF, Offset for the selected motor and direction
    TuningCard      autotune / step test / speed sweep + progress
plus the status bar shown at the bottom of the window.

All styling comes from the application stylesheet (styles/theme.py) via object
names and dynamic properties; the only inline colours are the per-motor series
dots, which are data colours.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from PySide6.QtCore import QSignalBlocker, Qt, QTime, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QButtonGroup,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QSizePolicy,
    QSlider,
    QStatusBar,
    QVBoxLayout,
    QWidget,
)

from motor_tuner.styles.theme import SPACING

# ─── Data Classes ────────────────────────────────────────────────────────


@dataclass
class MotorInfo:
    id: str          # "1".."8", or "A" for all motors
    name: str        # "FL"
    color: str       # series colour
    rpm: float = 0.0


@dataclass
class GainSet:
    """One direction's gain set (same five values as the firmware)."""
    Kp: float = 2.0
    Ki: float = 5.0
    Kd: float = 0.0
    FF: float = 3.4
    Offset: float = 0.0

    def as_dict(self) -> dict:
        return {"Kp": self.Kp, "Ki": self.Ki, "Kd": self.Kd, "FF": self.FF, "Offset": self.Offset}

    def update(self, values: dict):
        for k, v in values.items():
            if hasattr(self, k):
                setattr(self, k, float(v))


@dataclass
class MotorGains:
    forward: GainSet = field(default_factory=GainSet)
    reverse: GainSet = field(default_factory=GainSet)

    def get(self, direction: str) -> GainSet:
        return self.forward if direction == "F" else self.reverse


DEFAULT_GAINS = GainSet().as_dict()


# ─── Building blocks ─────────────────────────────────────────────────────

def set_role(label: QLabel, role: str) -> QLabel:
    label.setProperty("role", role)
    return label


def repolish(w: QWidget):
    """Re-apply the stylesheet after a dynamic property changed."""
    w.style().unpolish(w)
    w.style().polish(w)


class Card(QFrame):
    """Panel with a title strip (title on the left, optional tool widgets on the right) and a body."""

    def __init__(self, title: str = "", parent: QWidget | None = None, body_margins: bool = True):
        super().__init__(parent)
        self.setObjectName("card")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(1, 1, 1, 1)
        outer.setSpacing(0)
        self.header_widget = QWidget()
        self.header_widget.setObjectName("cardHeader")
        self.header_widget.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.header_widget.setMinimumHeight(28)
        self.header = QHBoxLayout(self.header_widget)
        self.header.setContentsMargins(SPACING["md"], 2, 4, 2)
        self.header.setSpacing(4)
        self.title_label = set_role(QLabel(title), "cardTitle")
        self.header.addWidget(self.title_label)
        self.header.addStretch(1)
        outer.addWidget(self.header_widget)
        self.body = QVBoxLayout()
        m = SPACING["md"] if body_margins else 0
        self.body.setContentsMargins(m, m - 2 if m else 0, m, m)
        self.body.setSpacing(SPACING["sm"])
        outer.addLayout(self.body)

    def set_title(self, title: str):
        self.title_label.setText(title)

    def add_header_widget(self, w: QWidget):
        self.header.addWidget(w)


class Segmented(QWidget):
    """Two or more mutually exclusive buttons that look like one control."""

    changed = Signal(str)

    def __init__(self, options: list[tuple[str, str]], parent: QWidget | None = None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self._buttons: dict[str, QPushButton] = {}
        for i, (key, text) in enumerate(options):
            b = QPushButton(text)
            b.setCheckable(True)
            b.setProperty("variant", "segment")
            b.setProperty("pos", "first" if i == 0 else "last" if i == len(options) - 1 else "mid")
            b.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            self.group.addButton(b)
            self._buttons[key] = b
            b.toggled.connect(lambda on, k=key: on and self.changed.emit(k))
            lay.addWidget(b)
        self._buttons[options[0][0]].setChecked(True)

    def value(self) -> str:
        for k, b in self._buttons.items():
            if b.isChecked():
                return k
        return next(iter(self._buttons))

    def set_value(self, key: str, emit: bool = False):
        b = self._buttons.get(key)
        if not b or b.isChecked():
            return
        if emit:
            b.setChecked(True)
            return
        blockers = [QSignalBlocker(x) for x in self._buttons.values()]
        b.setChecked(True)          # group exclusivity still unchecks the other button
        del blockers


def color_dot(color: str, size: int = 10) -> QLabel:
    """Legend-style line swatch in the series colour (matches the plot traces)."""
    sw = QLabel()
    sw.setFixedSize(16, size)
    sw.setStyleSheet(f"background: transparent; border: none; border-bottom: 2px solid {color}; "
                     f"margin-bottom: {size // 2 - 1}px;")
    return sw


# ─── Motor Selector ──────────────────────────────────────────────────────

class MotorSelector(Card):
    """Motor list: radio per motor, colour key and live rpm. 'All motors' applies to every motor."""

    motor_changed = Signal(str)
    setup_requested = Signal()

    def __init__(self, motors: list[MotorInfo], parent: QWidget | None = None, robot_name: str = ""):
        super().__init__("Motors", parent)
        self.robot_label = set_role(QLabel(robot_name), "muted")
        self.robot_label.setToolTip("Current robot profile")
        self.add_header_widget(self.robot_label)
        setup = QPushButton("Setup…")
        setup.setProperty("variant", "ghost")
        setup.setToolTip("Robot setup: drive type, number of motors, names and channel order (Ctrl+Shift+L)")
        setup.clicked.connect(self.setup_requested.emit)
        self.add_header_widget(setup)
        self.motors = motors
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self._rpm_labels: dict[str, QLabel] = {}
        self._radios: dict[str, QRadioButton] = {}

        grid = QGridLayout()
        grid.setHorizontalSpacing(SPACING["sm"])
        grid.setVerticalSpacing(2)
        grid.setColumnStretch(2, 1)
        for row, m in enumerate(motors):
            rb = QRadioButton()
            rb.setCursor(Qt.CursorShape.PointingHandCursor)
            rb.toggled.connect(lambda on, mid=m.id: on and self.motor_changed.emit(mid))
            self.group.addButton(rb)
            self._radios[m.id] = rb
            grid.addWidget(rb, row, 0)
            if m.id == "A":
                grid.addWidget(QLabel(), row, 1)
                name = QLabel("All motors")
            else:
                grid.addWidget(color_dot(m.color), row, 1)
                name = QLabel(m.name)
            name.setBuddy(rb)
            name.mousePressEvent = lambda _e, r=rb: r.setChecked(True)
            name.setCursor(Qt.CursorShape.PointingHandCursor)
            grid.addWidget(name, row, 2)
            if m.id != "A":
                rpm = set_role(QLabel("0.0"), "rpm")
                rpm.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                rpm.setMinimumWidth(56)
                grid.addWidget(rpm, row, 3)
                grid.addWidget(set_role(QLabel("rpm"), "unit"), row, 4)
                self._rpm_labels[m.id] = rpm
        self.body.addLayout(grid)
        first = next((m.id for m in motors if m.id != "A"), motors[0].id)
        self._radios[first].setChecked(True)

    def selected(self) -> str:
        for mid, rb in self._radios.items():
            if rb.isChecked():
                return mid
        return "A"

    def select(self, motor_id: str):
        if motor_id in self._radios:
            self._radios[motor_id].setChecked(True)

    def update_rpm(self, motor_id: str, rpm: float):
        lbl = self._rpm_labels.get(motor_id)
        if lbl:
            lbl.setText(f"{rpm:.1f}")

    def set_enabled(self, enabled: bool):
        for rb in self._radios.values():
            rb.setEnabled(enabled)


# ─── Target / Setpoint ───────────────────────────────────────────────────

class TargetCard(Card):
    """Closed-loop speed setpoint for the selected motor(s)."""

    target_requested = Signal(float)

    PRESETS = (-60, -30, -10, 10, 30, 60)

    def __init__(self, rpm_limit: float = 120.0, parent: QWidget | None = None):
        super().__init__("Setpoint", parent)
        self.applies_to = set_role(QLabel("All motors"), "muted")
        self.add_header_widget(self.applies_to)

        row = QHBoxLayout()
        row.setSpacing(SPACING["sm"])
        self.spin = QDoubleSpinBox()
        self.spin.setRange(-rpm_limit, rpm_limit)
        self.spin.setDecimals(1)
        self.spin.setSingleStep(5.0)
        self.spin.setSuffix(" rpm")
        self.spin.setValue(30.0)
        self.spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.spin.setKeyboardTracking(False)
        self.spin.setToolTip("Target speed. Enter applies it; Up/Down step 5 rpm.")
        self.spin.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.spin.lineEdit().returnPressed.connect(self._apply)
        row.addWidget(self.spin, 1)
        self.run_btn = QPushButton("Run")
        self.run_btn.setProperty("variant", "primary")
        self.run_btn.setToolTip("Send this target (closed loop)")
        self.run_btn.clicked.connect(self._apply)
        row.addWidget(self.run_btn)
        self.zero_btn = QPushButton("Stop")
        self.zero_btn.setToolTip("Target 0 rpm for the selected motor(s)")
        self.zero_btn.clicked.connect(lambda: self.target_requested.emit(0.0))
        row.addWidget(self.zero_btn)
        self.body.addLayout(row)

        presets = QHBoxLayout()
        presets.setSpacing(4)
        self._preset_btns = []
        for v in self.PRESETS:
            b = QPushButton(f"{v:+d}")
            b.setStyleSheet("padding: 2px 0px;")
            b.setToolTip(f"Run at {v:+d} rpm")
            b.clicked.connect(lambda _=False, v=v: (self.spin.setValue(v), self._apply()))
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            b.setMinimumWidth(30)
            presets.addWidget(b)
            self._preset_btns.append(b)
        self.body.addLayout(presets)

    def _apply(self):
        self.target_requested.emit(float(self.spin.value()))

    def set_scope(self, text: str):
        self.applies_to.setText(text)

    def set_limit(self, rpm_limit: float):
        self.spin.setRange(-rpm_limit, rpm_limit)

    def value(self) -> float:
        return float(self.spin.value())


# ─── Gain Editor ─────────────────────────────────────────────────────────

class GainRow(QWidget):
    """Label + slider + numeric field for one gain. Emits `committed` on release / Enter."""

    committed = Signal(float)

    LIMITS = {               # min, max, step, decimals
        "Kp": (0.0, 50.0, 0.01, 3),
        "Ki": (0.0, 500.0, 0.1, 3),
        "Kd": (0.0, 5.0, 0.001, 3),
        "FF": (0.0, 10.0, 0.001, 3),
        "Offset": (0.0, 150.0, 0.1, 1),
    }
    TIPS = {
        "Kp": "Proportional gain (PWM per rpm of error). Firmware command P / p",
        "Ki": "Integral gain (PWM per rpm·s). Firmware command I / i",
        "Kd": "Derivative gain (PWM per rpm/s). Usually 0: encoder quantisation makes D noisy. Command D / d",
        "FF": "Feed-forward (PWM per rpm of target), ideally ≤ 1/K. Command F / f",
        "Offset": "Dead-band offset (PWM added in the direction of the target). Command B / b",
    }
    SCALE = 1000

    def __init__(self, param: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.param = param
        lo, hi, step, dec = self.LIMITS[param]
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(SPACING["sm"])

        name = QLabel(param)
        name.setFixedWidth(44)
        name.setToolTip(self.TIPS[param])
        lay.addWidget(name)

        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(int(lo * self.SCALE), int(hi * self.SCALE))
        self.slider.setSingleStep(max(1, int(step * self.SCALE)))
        self.slider.setPageStep(max(1, int(step * self.SCALE * 10)))
        self.slider.setToolTip(self.TIPS[param])
        lay.addWidget(self.slider, 1)

        self.spin = QDoubleSpinBox()
        self.spin.setRange(lo, hi)
        self.spin.setDecimals(dec)
        self.spin.setSingleStep(step)
        self.spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.spin.setKeyboardTracking(False)
        self.spin.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.spin.setFixedWidth(78)
        self.spin.setToolTip(f"{self.TIPS[param]}\nType a value and press Enter.")
        lay.addWidget(self.spin)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(300)
        self._debounce.timeout.connect(self._commit)

        self.slider.valueChanged.connect(self._on_slider)
        self.slider.sliderReleased.connect(self._commit)
        self.spin.valueChanged.connect(self._on_spin)

    def _on_slider(self, v: int):
        with QSignalBlocker(self.spin):
            self.spin.setValue(v / self.SCALE)
        if not self.slider.isSliderDown():  # keyboard / wheel / page click
            self._debounce.start()

    def _on_spin(self, v: float):
        with QSignalBlocker(self.slider):
            self.slider.setValue(int(round(v * self.SCALE)))
        self._commit()

    def _commit(self):
        self._debounce.stop()
        self.committed.emit(float(self.spin.value()))

    def value(self) -> float:
        return float(self.spin.value())

    def set_value(self, v: float):
        with QSignalBlocker(self.spin), QSignalBlocker(self.slider):
            self.spin.setValue(v)
            self.slider.setValue(int(round(v * self.SCALE)))


class GainEditor(Card):
    """Five gains of the selected motor in the selected direction (forward: target > 0)."""

    gain_committed = Signal(str, float)     # param, value
    direction_changed = Signal(str)         # "F" / "R"
    reset_requested = Signal()
    copy_requested = Signal()               # copy current direction to the other one
    resend_requested = Signal()

    PARAMS = ("Kp", "Ki", "Kd", "FF", "Offset")

    def __init__(self, parent: QWidget | None = None):
        super().__init__("Gains", parent)
        self.direction = Segmented([("F", "Fwd"), ("R", "Rev")])
        self.direction.setToolTip("Forward set is used for positive targets, reverse set for negative")
        self.direction.changed.connect(self.direction_changed.emit)
        self.add_header_widget(self.direction)

        self.rows: dict[str, GainRow] = {}
        for p in self.PARAMS:
            row = GainRow(p)
            row.committed.connect(lambda v, p=p: self.gain_committed.emit(p, v))
            self.rows[p] = row
            self.body.addWidget(row)

        self.hint = set_role(QLabel(""), "muted")
        self.hint.setWordWrap(True)
        self.hint.hide()
        self.body.addWidget(self.hint)

        btns = QHBoxLayout()
        btns.setSpacing(4)
        for text, tip, sig in (
            ("Reset", "Restore firmware defaults (Kp 2, Ki 5, Kd 0, FF 3.4, Offset 0)", self.reset_requested),
            ("Copy to Rev", "Copy this direction's gains to the other direction", self.copy_requested),
            ("Resend", "Send all gains of the selected motor(s) to the board again", self.resend_requested),
        ):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(sig.emit)
            btns.addWidget(b)
            if text == "Copy to Rev":
                self.copy_btn = b
        self.body.addLayout(btns)
        self.direction_changed.connect(self._update_copy_label)

    def _update_copy_label(self, d: str):
        self.copy_btn.setText("Copy to Rev" if d == "F" else "Copy to Fwd")

    def current_direction(self) -> str:
        return self.direction.value()

    def set_direction(self, d: str):
        self.direction.set_value(d)
        self._update_copy_label(d)

    def set_motor_name(self, name: str, all_motors: bool = False):
        self.set_title(f"Gains · {name}")
        if all_motors:
            self.hint.setText("Editing applies to every motor. Values shown are motor 1's.")
            self.hint.show()
        else:
            self.hint.hide()

    def set_gains(self, gains: dict):
        for p, row in self.rows.items():
            if p in gains:
                row.set_value(float(gains[p]))

    def values(self) -> dict:
        return {p: r.value() for p, r in self.rows.items()}


# ─── Tuning Actions ──────────────────────────────────────────────────────

class TuningCard(Card):
    autotune_requested = Signal()
    step_test_requested = Signal()
    speed_sweep_requested = Signal()
    options_requested = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__("Test & tune", parent)
        opts = QPushButton("Options…")
        opts.setProperty("variant", "ghost")
        opts.setToolTip("Autotune method, test levels, limits")
        opts.clicked.connect(self.options_requested.emit)
        self.add_header_widget(opts)

        self.autotune_btn = QPushButton("Autotune")
        self.autotune_btn.setProperty("variant", "primary")
        self.autotune_btn.setMinimumHeight(34)
        self.autotune_btn.setToolTip("Identify → tune → verify → feed-forward, for the selected motor "
                                     "(or all). Spins the motors: lift the wheels. Shortcut: Ctrl+T")
        self.autotune_btn.clicked.connect(self.autotune_requested.emit)
        self.body.addWidget(self.autotune_btn)

        row = QHBoxLayout()
        row.setSpacing(SPACING["sm"])
        self.step_btn = QPushButton("Step test")
        self.step_btn.setToolTip("Closed-loop step 0 → ±setpoint with the current gains (Ctrl+R)")
        self.step_btn.clicked.connect(self.step_test_requested.emit)
        self.sweep_btn = QPushButton("Speed sweep")
        self.sweep_btn.setToolTip("All motors, several speeds forward and reverse (Ctrl+W)")
        self.sweep_btn.clicked.connect(self.speed_sweep_requested.emit)
        row.addWidget(self.step_btn)
        row.addWidget(self.sweep_btn)
        self.body.addLayout(row)

        self.method_label = set_role(QLabel(""), "muted")
        self.method_label.setWordWrap(True)
        self.body.addWidget(self.method_label)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setTextVisible(False)
        self.status = set_role(QLabel(""), "caption")
        self.status.setWordWrap(True)
        self.progress.hide()
        self.status.hide()
        self.body.addWidget(self.progress)
        self.body.addWidget(self.status)

    def set_busy(self, busy: bool, title: str = ""):
        for b in (self.autotune_btn, self.step_btn, self.sweep_btn):
            b.setEnabled(not busy)
        self.autotune_btn.setText(f"{title}…" if busy and title == "Autotune" else "Autotune")
        self.progress.setVisible(busy)
        self.status.setVisible(busy)
        if busy:
            self.progress.setValue(0)
            self.status.setText(f"{title} starting… press Space or STOP to abort")

    def set_progress(self, pct: int, text: str):
        self.progress.setValue(pct)
        self.status.setText(text)

    def set_connected(self, connected: bool):
        for b in (self.autotune_btn, self.step_btn, self.sweep_btn):
            b.setEnabled(connected)


# ─── Status Bar ──────────────────────────────────────────────────────────

class StatusBar(QStatusBar):
    """Temporary messages on the left; connection, firmware, safety state and clock on the right."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setSizeGripEnabled(False)
        self.conn_label = QLabel("● Disconnected")
        self.conn_label.setObjectName("conn")
        self.conn_label.setProperty("connected", "false")
        self.fw_label = QLabel("")
        self.safety_label = QLabel("SAFE")
        self.safety_label.setObjectName("safety")
        self.safety_label.setProperty("state", "SAFE")
        self.safety_label.setToolTip("SAFE: motors idle · ARMED: a target is active · BUSY: test running · "
                                     "ESTOP: emergency stop sent")
        self.time_label = QLabel(QTime.currentTime().toString("HH:mm:ss"))
        for w in (self.conn_label, self.fw_label, self.safety_label, self.time_label):
            self.addPermanentWidget(w)
        self._timer = QTimer(self)
        self._timer.timeout.connect(lambda: self.time_label.setText(QTime.currentTime().toString("HH:mm:ss")))
        self._timer.start(1000)

    def set_connection(self, connected: bool, text: str = ""):
        self.conn_label.setText(f"● {text or ('Connected' if connected else 'Disconnected')}")
        self.conn_label.setProperty("connected", "true" if connected else "false")
        repolish(self.conn_label)

    def set_firmware(self, text: str):
        self.fw_label.setText(text)
        self.fw_label.setVisible(bool(text))

    def set_safety(self, state: str):
        self.safety_label.setText(state)
        self.safety_label.setProperty("state", state)
        repolish(self.safety_label)

    def safety(self) -> str:
        return self.safety_label.property("state")


__all__ = [
    "MotorInfo", "GainSet", "MotorGains", "DEFAULT_GAINS", "Card", "Segmented", "MotorSelector",
    "TargetCard", "GainRow", "GainEditor", "TuningCard", "StatusBar", "set_role", "repolish", "color_dot",
]

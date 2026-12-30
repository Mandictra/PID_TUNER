"""
PID Tuner — Dialogs: settings, command palette, keyboard shortcuts, speed-sweep results.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .config import Settings, parse_number_list
from .transport.serial import list_serial_ports
from .widgets.sidebar import set_role

BAUD_RATES = [9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600]
METHODS = [
    ("Ms-target", "Ms-target (robust, recommended)"),
    ("SIMC-common", "SIMC, shared τc (all motors respond alike)"),
    ("SIMC", "SIMC per motor"),
    ("IMC", "IMC / lambda"),
    ("AMIGO", "AMIGO"),
    ("CC", "Cohen–Coon (aggressive)"),
]


def _form() -> tuple[QWidget, QFormLayout]:
    w = QWidget()
    f = QFormLayout(w)
    f.setContentsMargins(16, 16, 16, 16)
    f.setHorizontalSpacing(16)
    f.setVerticalSpacing(10)
    f.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
    f.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    return w, f


def _dspin(lo, hi, val, step=0.1, dec=2, suffix="") -> QDoubleSpinBox:
    s = QDoubleSpinBox()
    s.setRange(lo, hi)
    s.setDecimals(dec)
    s.setSingleStep(step)
    s.setValue(val)
    if suffix:
        s.setSuffix(suffix)
    return s


def _ispin(lo, hi, val) -> QSpinBox:
    s = QSpinBox()
    s.setRange(lo, hi)
    s.setValue(val)
    return s


def _path_row(edit: QLineEdit, directory: bool, parent: QWidget, filt: str = "") -> QWidget:
    w = QWidget()
    h = QHBoxLayout(w)
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(6)
    h.addWidget(edit, 1)
    b = QPushButton("Browse…")

    def pick():
        if directory:
            p = QFileDialog.getExistingDirectory(parent, "Choose folder", edit.text())
        else:
            p, _ = QFileDialog.getOpenFileName(parent, "Choose file", edit.text(), filt)
        if p:
            edit.setText(p)
    b.clicked.connect(pick)
    h.addWidget(b)
    return w


class SettingsDialog(QDialog):
    """Edits a copy of Settings; call result_settings() after exec() == Accepted."""

    def __init__(self, settings: Settings, parent: QWidget | None = None, start_tab: int = 0):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(560)
        self.s = settings
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        self.tabs = QTabWidget()
        lay.addWidget(self.tabs)
        self._connection_tab()
        self._autotune_tab()
        self._general_tab()
        self.tabs.setCurrentIndex(start_tab)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        bb.button(QDialogButtonBox.StandardButton.Ok).setProperty("variant", "primary")
        lay.addWidget(bb)

    # ── tabs
    def _connection_tab(self):
        w, f = _form()
        s = self.s
        self.transport = QComboBox()
        self.transport.addItem("Serial port (hardware)", "serial")
        self.transport.addItem("Simulation (virtual motors)", "sim")
        self.transport.setCurrentIndex(0 if s.transport == "serial" else 1)
        f.addRow("Connect to", self.transport)

        port_row = QWidget()
        h = QHBoxLayout(port_row)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(6)
        self.port = QComboBox()
        self.port.setEditable(True)
        self._fill_ports()
        h.addWidget(self.port, 1)
        rb = QPushButton("Refresh")
        rb.clicked.connect(self._fill_ports)
        h.addWidget(rb)
        f.addRow("Serial port", port_row)

        self.baud = QComboBox()
        for b in BAUD_RATES:
            self.baud.addItem(str(b), b)
        self.baud.setCurrentText(str(s.baud_rate))
        f.addRow("Baud rate", self.baud)
        self.sim_speed = _dspin(0.5, 10, s.sim_speed, 0.5, 1, "×")
        self.sim_speed.setToolTip("Simulated time runs this much faster than real time "
                                  "(above ~10× command latency distorts the tests)")
        f.addRow("Simulation speed", self.sim_speed)
        self.sample_dt = _dspin(0.001, 1.0, s.sample_dt, 0.005, 3, " s")
        self.sample_dt.setToolTip("Firmware telemetry/control period (sent to the board with Motor Wiring; default 50 ms)")
        f.addRow("Sample period", self.sample_dt)
        self.rpm_limit = _dspin(10, 50000, s.rpm_limit, 10, 0, " rpm")
        self.rpm_limit.setToolTip("Firmware target clamp; setpoints and sweep speeds are limited to it")
        f.addRow("Target limit", self.rpm_limit)

        def sync():
            sim = self.transport.currentData() == "sim"
            for wdg in (self.port, rb, self.baud):
                wdg.setEnabled(not sim)
            self.sim_speed.setEnabled(sim)
        self.transport.currentIndexChanged.connect(sync)
        sync()
        self.tabs.addTab(w, "Connection")

    def _fill_ports(self):
        cur = self.port.currentText() or self.s.serial_port
        self.port.clear()
        for p in list_serial_ports():
            self.port.addItem(f"{p['device']} — {p['description']}", p["device"])
        if cur:
            i = self.port.findData(cur)
            if i >= 0:
                self.port.setCurrentIndex(i)
            else:
                self.port.setEditText(cur)

    def _autotune_tab(self):
        w, f = _form()
        a = self.s.autotune
        self.method = QComboBox()
        for key, text in METHODS:
            self.method.addItem(text, key)
        self.method.setCurrentIndex(max(0, self.method.findData(a.method)))
        f.addRow("Method", self.method)
        self.ms_target = _dspin(1.2, 2.5, a.Ms_target, 0.05, 2)
        self.ms_target.setToolTip("Sensitivity peak of the sampled speed loop (lower = calmer, higher = faster). 1.3 smooth · 1.4 balanced (default) · 1.6 fast, more encoder ripple and less room for feed-forward · above 1.8 usually oscillates")
        f.addRow("Target Ms", self.ms_target)
        self.tau_c_factor = _dspin(0.05, 3.0, a.tau_c_factor, 0.05, 2)
        self.tau_c_factor.setToolTip("SIMC: closed-loop time constant ≥ factor × τ (lower = faster)")
        f.addRow("SIMC τc factor", self.tau_c_factor)
        self.tau_c_L = _dspin(1.0, 4.0, a.tau_c_L_mult, 0.05, 2)
        self.tau_c_L.setToolTip("SIMC-common only: shared τc ≥ k × dead time. Plain SIMC always uses 2 × L.")
        f.addRow("SIMC τc ≥ k·L", self.tau_c_L)
        self.test_pwms = QLineEdit(", ".join(str(x) for x in a.test_pwms))
        self.test_pwms.setToolTip("Open-loop PWM levels; every level must clearly move the motor")
        f.addRow("Test PWMs", self.test_pwms)
        self.adaptive = QCheckBox("Add steps aimed at low speeds")
        self.adaptive.setChecked(a.adaptive_levels)
        self.refine = QLineEdit(", ".join(f"{x:g}" for x in a.refine_rpms))
        f.addRow("Adaptive levels", self.adaptive)
        f.addRow("…aiming at (rpm)", self.refine)
        self.duration = _dspin(0.5, 20, a.test_duration, 0.5, 1, " s")
        f.addRow("Step duration", self.duration)
        self.settle = _dspin(0.2, 10, a.settle_stop, 0.1, 1, " s")
        f.addRow("Coast between steps", self.settle)
        self.verify_rpm = _dspin(5, 1000, a.verify_rpm, 5, 0, " rpm")
        f.addRow("Verification speed", self.verify_rpm)
        self.max_os = _dspin(0, 50, a.max_overshoot_pct, 0.5, 1, " %")
        f.addRow("Max overshoot", self.max_os)
        self.ripple = _dspin(0.5, 50, a.ripple_max_rpm, 0.5, 1, " rpm")
        f.addRow("Max ripple (pp)", self.ripple)
        self.detune = _dspin(0.3, 0.95, a.detune_factor, 0.05, 2)
        f.addRow("Detune factor", self.detune)
        self.rounds = _ispin(0, 10, a.max_detune_rounds)
        f.addRow("Max detune rounds", self.rounds)
        self.ff = QLineEdit(", ".join(f"{x:g}" for x in a.ff_speedup))
        self.ff.setToolTip("Feed-forward fractions of 1/K tried after the PI passes; empty = skip")
        f.addRow("FF speed-up steps", self.ff)
        self.reverse = QCheckBox("Tune the reverse gain set too")
        self.reverse.setChecked(a.reverse)
        f.addRow("Reverse", self.reverse)
        self.sweep = QLineEdit(", ".join(f"{x:g}" for x in a.sweep_speeds))
        f.addRow("Sweep speeds (rpm)", self.sweep)
        self.sweep_after = QCheckBox("Run the speed sweep after autotune")
        self.sweep_after.setChecked(a.sweep_after_autotune)
        f.addRow("", self.sweep_after)
        self.kp_max = _dspin(0.1, 1000, a.kp_max, 1, 1)
        self.ki_max = _dspin(0.1, 10000, a.ki_max, 10, 1)
        f.addRow("Kp ceiling", self.kp_max)
        f.addRow("Ki ceiling", self.ki_max)

        def sync():
            m = self.method.currentData()
            self.ms_target.setEnabled(m == "Ms-target")
            self.tau_c_factor.setEnabled(m in ("SIMC", "SIMC-common"))
            self.tau_c_L.setEnabled(m == "SIMC-common")
            self.refine.setEnabled(self.adaptive.isChecked())
        self.method.currentIndexChanged.connect(sync)
        self.adaptive.toggled.connect(sync)
        sync()
        from PySide6.QtWidgets import QScrollArea
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setWidget(w)
        self.tabs.addTab(sc, "Autotune")

    def _general_tab(self):
        w, f = _form()
        s = self.s
        self.gains_file = QLineEdit(s.gains_file)
        f.addRow("Gains file", _path_row(self.gains_file, False, self, "JSON (*.json)"))
        self.autoload = QCheckBox("Load the gains file at start-up")
        self.autoload.setChecked(s.auto_load_gains)
        f.addRow("", self.autoload)
        self.autosave = QCheckBox("Save gains (JSON + header) after a successful autotune")
        self.autosave.setChecked(s.auto_save_after_autotune)
        f.addRow("", self.autosave)
        self.header = QLineEdit(s.gains_header)
        self.header.setPlaceholderText("next to the gains JSON")
        f.addRow("Gains C header", _path_row(self.header, False, self, "C headers (*.h)"))
        self.report_dir = QLineEdit(s.report_dir)
        f.addRow("Report folder", _path_row(self.report_dir, True, self))
        self.operator = QLineEdit(s.operator)
        self.operator.setPlaceholderText("shown in reports")
        f.addRow("Operator", self.operator)
        self.theme = QComboBox()
        for k, t in (("light", "Light (white)"), ("dark", "Dark"), ("auto", "Follow system")):
            self.theme.addItem(t, k)
        self.theme.setCurrentIndex(max(0, self.theme.findData(s.theme)))
        f.addRow("Theme", self.theme)
        self.tabs.addTab(w, "General")

    # ── result
    def _accept(self):
        try:
            pwms = parse_number_list(self.test_pwms.text(), int)
            refine = parse_number_list(self.refine.text(), float)
            ff = parse_number_list(self.ff.text(), float)
            sweep = parse_number_list(self.sweep.text(), float)
        except ValueError:
            QMessageBox.warning(self, "Settings", "Lists must be numbers separated by commas.")
            return
        if len(pwms) < 1 or any(p <= 0 or p > 65535 for p in pwms):
            QMessageBox.warning(self, "Settings", "Enter at least one positive test PWM.")
            return
        s = self.s
        s.transport = self.transport.currentData()
        s.serial_port = self.port.currentData() or self.port.currentText().split(" — ")[0].strip()
        s.baud_rate = int(self.baud.currentData() or self.baud.currentText())
        s.sim_speed = self.sim_speed.value()
        s.sample_dt = self.sample_dt.value()
        s.rpm_limit = self.rpm_limit.value()
        a = s.autotune
        a.method = self.method.currentData()
        a.Ms_target = self.ms_target.value()
        a.tau_c_factor = self.tau_c_factor.value()
        a.tau_c_L_mult = self.tau_c_L.value()
        a.test_pwms = tuple(sorted(pwms))
        a.adaptive_levels = self.adaptive.isChecked()
        a.refine_rpms = refine
        a.test_duration = self.duration.value()
        a.settle_stop = self.settle.value()
        a.verify_rpm = self.verify_rpm.value()
        a.max_overshoot_pct = self.max_os.value()
        a.ripple_max_rpm = self.ripple.value()
        a.detune_factor = self.detune.value()
        a.max_detune_rounds = self.rounds.value()
        a.ff_speedup = ff
        a.reverse = self.reverse.isChecked()
        a.sweep_speeds = sweep
        a.sweep_after_autotune = self.sweep_after.isChecked()
        a.kp_max = self.kp_max.value()
        a.ki_max = self.ki_max.value()
        a.sample_dt = s.sample_dt
        s.gains_header = self.header.text().strip()
        s.gains_file = self.gains_file.text().strip() or "tuned_gains.json"
        s.auto_load_gains = self.autoload.isChecked()
        s.auto_save_after_autotune = self.autosave.isChecked()
        s.report_dir = self.report_dir.text().strip()
        s.operator = self.operator.text().strip()
        s.theme = self.theme.currentData()
        self.accept()


class CommandPalette(QDialog):
    """Ctrl+K: type to filter every menu action, Enter runs it."""

    def __init__(self, actions: list[QAction], parent: QWidget | None = None):
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setMinimumWidth(460)
        self.setObjectName("palette")
        self._actions = [a for a in actions if a.text() and not a.isSeparator() and a.menu() is None]
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("Type a command…")
        lay.addWidget(self.edit)
        self.list = QListWidget()
        self.list.setMinimumHeight(300)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        lay.addWidget(self.list)
        self.edit.textChanged.connect(self._filter)
        self.edit.returnPressed.connect(self._run)
        self.list.itemActivated.connect(lambda _i: self._run())
        self.edit.installEventFilter(self)
        self._filter("")

    def eventFilter(self, obj, ev):
        if obj is self.edit and ev.type() == ev.Type.KeyPress and ev.key() in (Qt.Key.Key_Down, Qt.Key.Key_Up):
            row = self.list.currentRow() + (1 if ev.key() == Qt.Key.Key_Down else -1)
            self.list.setCurrentRow(max(0, min(self.list.count() - 1, row)))
            return True
        return super().eventFilter(obj, ev)

    def _filter(self, text: str):
        self.list.clear()
        words = text.lower().split()
        for a in self._actions:
            label = a.text().replace("&", "")
            if all(w in label.lower() for w in words):
                sc = a.shortcut().toString(QKeySequence.SequenceFormat.NativeText)
                item = QListWidgetItem(f"{label}" + (f"    —  {sc}" if sc else ""))
                item.setData(Qt.ItemDataRole.UserRole, a)
                item.setFlags(item.flags() if a.isEnabled() else Qt.ItemFlag.NoItemFlags)
                self.list.addItem(item)
        for i in range(self.list.count()):
            if self.list.item(i).flags() & Qt.ItemFlag.ItemIsEnabled:
                self.list.setCurrentRow(i)
                break

    def _run(self):
        item = self.list.currentItem()
        if item and item.flags() & Qt.ItemFlag.ItemIsEnabled:
            action = item.data(Qt.ItemDataRole.UserRole)
            self.accept()
            action.trigger()


def shortcuts_dialog(parent: QWidget, rows: list[tuple[str, str]]) -> QDialog:
    d = QDialog(parent)
    d.setWindowTitle("Keyboard shortcuts")
    lay = QVBoxLayout(d)
    t = QTableWidget(len(rows), 2)
    t.setHorizontalHeaderLabels(["Key", "Action"])
    t.verticalHeader().hide()
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    t.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
    t.setShowGrid(False)
    for r, (k, a) in enumerate(rows):
        t.setItem(r, 0, QTableWidgetItem(k))
        t.setItem(r, 1, QTableWidgetItem(a))
    t.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
    t.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
    t.setMinimumSize(420, 30 * len(rows) + 40)
    lay.addWidget(t)
    bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
    bb.rejected.connect(d.reject)
    lay.addWidget(bb)
    return d


def sweep_dialog(parent: QWidget, rows, motor_names: list[str]) -> QDialog:
    d = QDialog(parent)
    d.setWindowTitle("Speed sweep results")
    lay = QVBoxLayout(d)
    cols = ["Dir", "Target"] + motor_names + ["Spread", "Worst miss", ""]
    t = QTableWidget(len(rows), len(cols))
    t.setHorizontalHeaderLabels(cols)
    t.verticalHeader().hide()
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    for r, row in enumerate(rows):
        sign = 1 if row.direction == "F" else -1
        vals = ["Fwd" if row.direction == "F" else "Rev", f"{sign * row.speed:+.0f}"]
        vals += [f"{sign * row.finals.get(n, float('nan')):.1f}" for n in motor_names]
        vals += [f"{row.spread:.1f}", f"{row.worst_miss:.1f}", "CHECK" if row.flagged else "OK"]
        for c, v in enumerate(vals):
            it = QTableWidgetItem(v)
            it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                                if c not in (0, len(vals) - 1) else Qt.AlignmentFlag.AlignCenter)
            t.setItem(r, c, it)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    t.horizontalHeader().setStretchLastSection(True)
    t.setMinimumSize(560, min(600, 28 * len(rows) + 50))
    lay.addWidget(t)
    bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
    bb.rejected.connect(d.reject)
    lay.addWidget(bb)
    return d


# ─── Robot setup ─────────────────────────────────────────────────────────

import re  # noqa: E402
from dataclasses import replace as _replace  # noqa: E402
from pathlib import Path  # noqa: E402

from .profiles.loader import MotorProfile, ProfileLoader, RobotProfile  # noqa: E402

NAME_RE = re.compile(r"^[A-Za-z0-9_]{1,8}$")
MAX_MOTORS = 8

# default names for a differential drive with n motors per side, in channel order
DIFF_NAMES = {
    1: ["LEFT", "RIGHT"],
    2: ["FL", "FR", "RL", "RR"],
    3: ["FL", "FR", "ML", "MR", "RL", "RR"],
    4: ["L1", "R1", "L2", "R2", "L3", "R3", "L4", "R4"],
}


class RobotSetupDialog(QDialog):
    """Define the robot: drive type, number of motors, and each channel's name, CPR and PWM range."""

    COLS = ["Channel", "Name", "Encoder CPR", "PWM max"]

    def __init__(self, profile: RobotProfile | None, motor_names: list[str], parent: QWidget | None = None,
                 profiles_dir: str = "", measure_cpr=None):
        super().__init__(parent)
        self.setWindowTitle("Robot setup")
        self.measure_cpr = measure_cpr
        self.setMinimumSize(520, 520)
        self.profiles_dir = profiles_dir
        self.saved_path = ""
        self._result: RobotProfile | None = None
        self._board = profile.board if profile else ""
        if profile is None:
            profile = RobotProfile("Robot", motors=[MotorProfile(str(i + 1), n, 748)
                                                    for i, n in enumerate(motor_names)])
        self._rows: list[MotorProfile] = [_replace(m) for m in profile.motors]

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)
        form = QFormLayout()
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(8)
        self.name = QLineEdit(profile.robot_name)
        form.addRow("Robot name", self.name)
        self.drive = QComboBox()
        self.drive.addItem("Differential drive (left / right sides)", "differential")
        self.drive.addItem("Custom (any motors)", "custom")
        self.drive.setCurrentIndex(0 if profile.drive == "differential" else 1)
        form.addRow("Drive type", self.drive)
        self.count_label = QLabel()
        self.count = QSpinBox()
        self.count.setFixedWidth(80)
        form.addRow(self.count_label, self.count)
        cpr_row = QWidget()
        h = QHBoxLayout(cpr_row)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(6)
        self.cpr_all = QSpinBox()
        self.cpr_all.setRange(1, 10_000_000)
        self.cpr_all.setValue(self._rows[0].cpr if self._rows else 748)
        self.cpr_all.setFixedWidth(100)
        self.cpr_all.setToolTip("Encoder counts per output-shaft revolution (after quadrature and gearbox)")
        h.addWidget(self.cpr_all)
        b = QPushButton("Apply to all motors")
        b.clicked.connect(self._apply_cpr_all)
        h.addWidget(b)
        if measure_cpr:
            mb = QPushButton("Measure / calculate…")
            mb.setToolTip("Find the CPR by turning the wheels by hand, or from the encoder datasheet")
            mb.clicked.connect(self._measure)
            h.addWidget(mb)
        h.addStretch(1)
        form.addRow("Encoder CPR", cpr_row)
        lay.addLayout(form)

        mid = QHBoxLayout()
        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        mid.addWidget(self.table, 1)
        side = QVBoxLayout()
        self.up_btn = QPushButton("Move up")
        self.down_btn = QPushButton("Move down")
        self.names_btn = QPushButton("Default names")
        self.up_btn.clicked.connect(lambda: self._move(-1))
        self.down_btn.clicked.connect(lambda: self._move(1))
        self.names_btn.clicked.connect(self._default_names)
        self.names_btn.setToolTip("Replace all names with the defaults for this drive type")
        for w in (self.up_btn, self.down_btn, self.names_btn):
            side.addWidget(w)
        side.addStretch(1)
        mid.addLayout(side)
        lay.addLayout(mid, 1)

        note = set_role(QLabel(
            "Each row is a firmware channel: row 1 is motor 1 on the board (commands T1, P1 …), row 2 is "
            "motor 2, and so on. Type the name that matches your wiring, e.g. FL, FR, RR, RL. Names are used "
            "in the plots, gains files and exports (letters, digits, _ ; up to 8 characters)."), "caption")
        note.setWordWrap(True)
        lay.addWidget(note)

        bottom = QHBoxLayout()
        load = QPushButton("Load profile…")
        load.clicked.connect(self._load)
        save = QPushButton("Save as profile…")
        save.clicked.connect(self._save)
        bottom.addWidget(load)
        bottom.addWidget(save)
        bottom.addStretch(1)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText("Apply")
        bb.button(QDialogButtonBox.StandardButton.Ok).setProperty("variant", "primary")
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        bottom.addWidget(bb)
        lay.addLayout(bottom)

        self._sync_count_widget()
        self._fill_table()
        self.drive.currentIndexChanged.connect(self._on_drive)
        self.count.valueChanged.connect(self._on_count)

    # ── table <-> rows
    def _fill_table(self):
        self.table.setRowCount(len(self._rows))
        for r, m in enumerate(self._rows):
            ch = QTableWidgetItem(str(r + 1))
            ch.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            ch.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(r, 0, ch)
            self.table.setItem(r, 1, QTableWidgetItem(m.name))
            cpr = QSpinBox()
            cpr.setRange(1, 10_000_000)
            cpr.setValue(int(m.cpr))
            cpr.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
            self.table.setCellWidget(r, 2, cpr)
            pwm = QSpinBox()
            pwm.setRange(1, 65535)
            pwm.setValue(int(m.pwm_max))
            pwm.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
            self.table.setCellWidget(r, 3, pwm)

    def _read_table(self):
        for r, m in enumerate(self._rows):
            item = self.table.item(r, 1)
            m.name = item.text().strip() if item else m.name
            m.cpr = self.table.cellWidget(r, 2).value()
            m.pwm_max = self.table.cellWidget(r, 3).value()

    # ── drive type / count
    def _is_diff(self) -> bool:
        return self.drive.currentData() == "differential"

    def _sync_count_widget(self):
        self.count.blockSignals(True)
        n = len(self._rows)
        if self._is_diff():
            self.count_label.setText("Motors per side")
            self.count.setRange(1, MAX_MOTORS // 2)
            self.count.setValue(max(1, min(MAX_MOTORS // 2, (n + 1) // 2)))
            self.count.setToolTip("1 = two-wheel rover (LEFT, RIGHT) · 2 = four motors (FL, FR, RL, RR) · …")
        else:
            self.count_label.setText("Number of motors")
            self.count.setRange(1, MAX_MOTORS)
            self.count.setValue(n)
            self.count.setToolTip("Total number of motor channels on the board")
        self.count.blockSignals(False)

    def _resize_rows(self, n: int, names: list[str] | None):
        template = self._rows[-1] if self._rows else MotorProfile("1", "M1", 748)
        while len(self._rows) < n:
            self._rows.append(_replace(template, name=f"M{len(self._rows) + 1}", wiring={}))
        del self._rows[n:]
        if names:
            for m, nm in zip(self._rows, names):
                m.name = nm

    def _on_drive(self):
        self._read_table()
        if self._is_diff():
            per_side = max(1, min(MAX_MOTORS // 2, (len(self._rows) + 1) // 2))
            self._resize_rows(2 * per_side, DIFF_NAMES[per_side])
        self._sync_count_widget()
        self._fill_table()

    def _on_count(self, value: int):
        self._read_table()
        if self._is_diff():
            self._resize_rows(2 * value, DIFF_NAMES[value])
        else:
            self._resize_rows(value, None)
        self._fill_table()

    def _default_names(self):
        self._read_table()
        names = DIFF_NAMES.get(len(self._rows) // 2) if self._is_diff() else None
        for i, m in enumerate(self._rows):
            m.name = names[i] if names else f"M{i + 1}"
        self._fill_table()

    def _move(self, delta: int):
        r = self.table.currentRow()
        j = r + delta
        if r < 0 or not (0 <= j < len(self._rows)):
            return
        self._read_table()
        self._rows[r], self._rows[j] = self._rows[j], self._rows[r]
        self._fill_table()
        self.table.selectRow(j)

    def _apply_cpr_all(self):
        self._read_table()
        for m in self._rows:
            m.cpr = self.cpr_all.value()
        self._fill_table()

    def _measure(self):
        self._read_table()
        result = self.measure_cpr([m.name for m in self._rows], [int(m.cpr) for m in self._rows], self)
        for i, cpr in result.items():
            if i < len(self._rows):
                self._rows[i].cpr = cpr
        if result:
            self.cpr_all.setValue(next(iter(result.values())))
        self._fill_table()

    # ── profile in / out
    def _validated(self) -> RobotProfile | None:
        self._read_table()
        names = [m.name for m in self._rows]
        bad = [n for n in names if not NAME_RE.match(n)]
        if bad:
            QMessageBox.warning(self, "Robot setup", f"Invalid motor name(s): {', '.join(repr(b) for b in bad)}\n\n"
                                "Use 1–8 letters, digits or _ (no spaces).")
            return None
        dup = sorted({n for n in names if [x.upper() for x in names].count(n.upper()) > 1})
        if dup:
            QMessageBox.warning(self, "Robot setup", f"Each motor needs its own name. Repeated: {', '.join(dup)}")
            return None
        motors = [_replace(m, id=str(i + 1)) for i, m in enumerate(self._rows)]
        return RobotProfile(self.name.text().strip() or "Robot", motors=motors, drive=self.drive.currentData(),
                            board=self._board)

    def result_profile(self) -> RobotProfile | None:
        return self._result

    def _accept(self):
        self._result = self._validated()
        if self._result:
            self.accept()

    def _load(self):
        path, _ = QFileDialog.getOpenFileName(self, "Load robot profile", self.profiles_dir, "Profiles (*.yaml *.yml)")
        if not path:
            return
        try:
            prof = ProfileLoader.load(path)
        except Exception as e:
            QMessageBox.critical(self, "Invalid profile", f"{path}\n\n{e}")
            return
        self.name.setText(prof.robot_name)
        self._board = prof.board or self._board
        self._rows = [_replace(m) for m in prof.motors]
        self.drive.blockSignals(True)
        self.drive.setCurrentIndex(0 if prof.drive == "differential" else 1)
        self.drive.blockSignals(False)
        self._sync_count_widget()
        self._fill_table()

    def _save(self):
        prof = self._validated()
        if not prof:
            return
        start = str(Path(self.profiles_dir) / (re.sub(r"\W+", "_", prof.robot_name).strip("_").lower() + ".yaml"))
        path, _ = QFileDialog.getSaveFileName(self, "Save robot profile", start, "Profiles (*.yaml)")
        if not path:
            return
        try:
            ProfileLoader.save(prof, path)
        except OSError as e:
            QMessageBox.critical(self, "Save failed", str(e))
            return
        self.saved_path = path

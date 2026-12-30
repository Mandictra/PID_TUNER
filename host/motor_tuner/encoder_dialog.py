"""
PID Tuner — Encoder CPR dialog

Two ways to get the encoder resolution (counts per output-shaft revolution):

    Measure        turn each wheel by hand exactly N turns; the encoder counts are
                   recovered from the firmware's rpm telemetry (math/encoder.py)
    From datasheet encoder pulses per motor revolution × counted edges × gear ratio

The result can be applied to the robot profile. Because PID_TEST converts counts to rpm
with the CPR it was given in Motor Wiring, the dialog also says when that has to be rewritten
to change when the measured value differs from it.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Slot
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .math.encoder import QUADRATURE_EDGES, CountAccumulator, cpr_from_datasheet, firmware_line
from .widgets.sidebar import repolish, set_role

MIN_COUNTS = 50          # a motor needs at least this many counts to count as "turned"


class EncoderCprDialog(QDialog):
    """Measure or calculate encoder CPR. After exec() == Accepted, read `result_cprs` {motor index: cpr}."""

    COLS = ["Motor", "Profile CPR", "Counts", "Turns (board sees)", "Measured CPR"]

    def __init__(self, bridge, motor_names: list[str], current_cprs: list[int], fw_ticks_per_rev: float = 748.0,
                 sample_dt: float = 0.05, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Encoder CPR")
        self.setMinimumSize(620, 560)
        self.bridge = bridge
        self.names = list(motor_names)
        self.current = list(current_cprs) + [748] * (len(motor_names) - len(current_cprs))
        self.sample_ms = int(round(sample_dt * 1000))
        self.acc: CountAccumulator | None = None
        self.measuring = False
        self.result_cprs: dict[int, int] = {}
        self.fw_ticks_per_rev = fw_ticks_per_rev

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        self.tabs = QTabWidget()
        lay.addWidget(self.tabs, 1)
        self._measure_tab()
        self._datasheet_tab()

        self.firmware_note = set_role(QLabel(""), "caption")
        self.firmware_note.setWordWrap(True)
        self.firmware_note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.firmware_note.hide()
        fw_row = QHBoxLayout()
        fw_row.addWidget(self.firmware_note, 1)
        self.copy_btn = QPushButton("Copy firmware line")
        self.copy_btn.hide()
        self.copy_btn.clicked.connect(self._copy_line)
        fw_row.addWidget(self.copy_btn, 0, Qt.AlignmentFlag.AlignTop)
        lay.addLayout(fw_row)

        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.ok_btn = bb.button(QDialogButtonBox.StandardButton.Ok)
        self.ok_btn.setText("Use these values")
        self.ok_btn.setProperty("variant", "primary")
        self.ok_btn.setEnabled(False)
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh)
        self._timer.start(100)
        self.tabs.currentChanged.connect(lambda _i: self._update_result())
        self._update_result()

    # ── measure tab
    def _measure_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(12, 12, 12, 12)
        v.setSpacing(8)
        steps = QLabel(
            "<ol style='margin-left:-20px'>"
            "<li>Lift the robot so the wheels turn freely, and put a mark (tape) on each wheel.</li>"
            "<li>Press <b>Start</b>. The motors are stopped and the counts are zeroed.</li>"
            "<li>Turn each wheel by hand exactly the number of turns below, slowly, in either direction. "
            "You can do the wheels one after another; each motor is counted separately.</li>"
            "<li>Press <b>Stop</b> and check the measured CPR.</li></ol>")
        steps.setWordWrap(True)
        v.addWidget(steps)

        form = QFormLayout()
        form.setHorizontalSpacing(14)
        self.turns = QSpinBox()
        self.turns.setRange(1, 200)
        self.turns.setValue(10)
        self.turns.setSuffix(" turns")
        self.turns.setFixedWidth(110)
        self.turns.setToolTip("More turns = more accurate; ±10° of misalignment over 10 turns is 0.3 %")
        form.addRow("Turns per wheel", self.turns)
        self.fw_tpr = QDoubleSpinBox()
        self.fw_tpr.setRange(1, 10_000_000)
        self.fw_tpr.setDecimals(1)
        self.fw_tpr.setValue(self.fw_ticks_per_rev)
        self.fw_tpr.setFixedWidth(110)
        self.fw_tpr.setToolTip("The CPR the board currently converts with (Board › Motor Wiring). It is "
                               "needed to recover the encoder counts from the rpm the board reports.")
        form.addRow("CPR on the board", self.fw_tpr)
        v.addLayout(form)

        self.table = QTableWidget(len(self.names), len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        for r, n in enumerate(self.names):
            self._set(r, 0, n, left=True)
            self._set(r, 1, str(self.current[r]))
            for c in (2, 3, 4):
                self._set(r, c, "—")
        v.addWidget(self.table, 1)

        row = QHBoxLayout()
        self.start_btn = QPushButton("Start")
        self.start_btn.setProperty("variant", "primary")
        self.start_btn.clicked.connect(self._toggle)
        row.addWidget(self.start_btn)
        self.reset_btn = QPushButton("Reset counts")
        self.reset_btn.clicked.connect(self._reset)
        row.addWidget(self.reset_btn)
        self.sim_btn = QPushButton("Simulate hand turns")
        self.sim_btn.setToolTip("Simulation only: turns every simulated wheel the set number of turns")
        self.sim_btn.clicked.connect(self._simulate)
        self.sim_btn.setVisible(self._is_sim())
        row.addWidget(self.sim_btn)
        row.addStretch(1)
        self.measure_status = set_role(QLabel(""), "caption")
        row.addWidget(self.measure_status)
        v.addLayout(row)

        if not (self.bridge and self.bridge.is_connected()):
            for wdg in (self.start_btn, self.reset_btn, self.sim_btn):
                wdg.setEnabled(False)
            self.measure_status.setText("Connect to the board first (F5) to measure.")
        self.tabs.addTab(w, "Measure (turn by hand)")

    def _set(self, r: int, c: int, text: str, left: bool = False, state: str = ""):
        it = self.table.item(r, c)
        if it is None:
            it = QTableWidgetItem()
            self.table.setItem(r, c, it)
        it.setText(text)
        it.setTextAlignment((Qt.AlignmentFlag.AlignLeft if left else Qt.AlignmentFlag.AlignRight)
                            | Qt.AlignmentFlag.AlignVCenter)
        f = it.font()
        f.setBold(state == "result")
        it.setFont(f)

    def _is_sim(self) -> bool:
        return bool(self.bridge) and hasattr(getattr(self.bridge, "transport", None), "hand_turn")

    def _toggle(self):
        if self.measuring:
            self._stop()
        else:
            self._start()

    def _start(self):
        self.bridge.estop()                     # motors idle while the wheels are turned by hand
        self.acc = CountAccumulator(len(self.names), self.fw_tpr.value(), self.sample_ms)
        self.measuring = True
        self.bridge.telemetry_received.connect(self._on_frame)
        self.start_btn.setText("Stop")
        self.fw_tpr.setEnabled(False)
        self.measure_status.setText("Counting… turn the wheels now.")

    def _stop(self):
        self.measuring = False
        try:
            self.bridge.telemetry_received.disconnect(self._on_frame)
        except (RuntimeError, TypeError):
            pass
        self.start_btn.setText("Start")
        self.fw_tpr.setEnabled(True)
        self.measure_status.setText("Stopped." if self.acc and self.acc.samples else "")
        self._refresh()
        self._update_result()

    def _reset(self):
        if self.acc:
            self.acc = CountAccumulator(len(self.names), self.fw_tpr.value(), self.sample_ms)
        self._refresh()
        self._update_result()

    def _simulate(self):
        if not self.measuring:
            self._start()
        self.bridge.transport.hand_turn(0xFF, float(self.turns.value()), 1.2 * self.turns.value())

    @Slot(object)
    def _on_frame(self, frame):
        if self.measuring and self.acc:
            self.acc.add(frame.rpm)

    def _measured(self) -> dict[int, float]:
        if not self.acc:
            return {}
        out = {}
        for i in range(len(self.names)):
            if abs(self.acc.counts[i]) >= MIN_COUNTS:
                out[i] = self.acc.cpr(i, self.turns.value())
        return out

    def _refresh(self):
        if not self.acc:
            return
        meas = self._measured()
        for i in range(len(self.names)):
            self._set(i, 2, f"{self.acc.counts[i]:d}")
            self._set(i, 3, f"{self.acc.revolutions(i):.2f}")
            self._set(i, 4, f"{meas[i]:.1f}" if i in meas else "—", state="result" if i in meas else "")
        if self.measuring:
            self._update_result()

    # ── datasheet tab
    def _datasheet_tab(self):
        w = QWidget()
        f = QFormLayout(w)
        f.setContentsMargins(16, 16, 16, 16)
        f.setHorizontalSpacing(14)
        f.setVerticalSpacing(10)
        note = set_role(QLabel("CPR = encoder pulses per motor revolution × counted edges × gearbox ratio. "
                               "Example: 11-pulse Hall encoder, x4, 17:1 gearbox = 748. Choose the counting that matches "
                               "'Enc ×4' in Board › Motor Wiring."), "caption")
        note.setWordWrap(True)
        f.addRow(note)
        self.ppr = QDoubleSpinBox()
        self.ppr.setRange(0.1, 1_000_000)
        self.ppr.setDecimals(1)
        self.ppr.setValue(11)
        self.ppr.setToolTip("Pulses (lines) per channel per motor-shaft revolution, from the encoder datasheet")
        f.addRow("Encoder PPR", self.ppr)
        self.edges = QComboBox()
        # the PID_TEST firmware counts x2 (default) or x4; it never counts x1
        self.edges.addItem("x2: both edges of A ('Enc ×4' not ticked, the default)", "x2")
        self.edges.addItem("x4: both edges of A and B ('Enc ×4' ticked)", "x4")
        f.addRow("Counting", self.edges)
        self.gear = QDoubleSpinBox()
        self.gear.setRange(0.001, 100_000)
        self.gear.setDecimals(3)
        self.gear.setValue(17.0)
        self.gear.setToolTip("Gearbox reduction (motor turns per wheel turn); 1 if the encoder is on the wheel")
        f.addRow("Gear ratio", self.gear)
        self.apply_to = QComboBox()
        self.apply_to.addItem("All motors", -1)
        for i, n in enumerate(self.names):
            self.apply_to.addItem(n, i)
        f.addRow("Apply to", self.apply_to)
        self.ds_result = set_role(QLabel(""), "kpi")
        f.addRow("Result", self.ds_result)
        for wdg in (self.ppr, self.gear):
            wdg.valueChanged.connect(lambda _v: self._update_result())
        for wdg in (self.edges, self.apply_to):
            wdg.currentIndexChanged.connect(lambda _i: self._update_result())
        self.tabs.addTab(w, "From datasheet")

    def _datasheet_cpr(self) -> float:
        return cpr_from_datasheet(self.ppr.value(), QUADRATURE_EDGES[self.edges.currentData()], self.gear.value())

    # ── result
    def _pending(self) -> dict[int, float]:
        if self.tabs.currentIndex() == 0:
            return self._measured()
        cpr = self._datasheet_cpr()
        scope = self.apply_to.currentData()
        return {i: cpr for i in range(len(self.names))} if scope == -1 else {scope: cpr}

    def _update_result(self):
        if self.tabs.currentIndex() == 1:
            self.ds_result.setText(f"{self._datasheet_cpr():g} counts / rev")
        pending = self._pending()
        self.ok_btn.setEnabled(bool(pending) and not self.measuring)
        fw = self.fw_tpr.value()
        off = {i: v for i, v in pending.items() if abs(v - fw) / fw > 0.01}
        if off:
            vals = sorted({round(v) for v in off.values()})
            names = ", ".join(self.names[i] for i in off)
            self._line = firmware_line(vals[0])
            self._line = ""
            text = (f"<b>Board update needed.</b> {names}: {', '.join(map(str, vals))} counts/rev, but the "
                    f"board converts with CPR = {fw:g}, so every speed it reports (and controls) is off "
                    f"by {100 * (vals[0] / fw - 1):+.0f} %. Press <i>Use these values</i>, then "
                    f"<i>Write to board</i> in Board › Motor Wiring, then retune.")
            self.firmware_note.setText(text)
            self.firmware_note.setProperty("state", "warn")
        else:
            self._line = ""
            self.firmware_note.setText("The board's CPR matches." if pending else "")
            self.firmware_note.setProperty("state", "ok" if pending else "")
        repolish(self.firmware_note)
        self.firmware_note.setVisible(bool(self.firmware_note.text()))
        self.copy_btn.setVisible(bool(self._line))

    def _copy_line(self):
        QGuiApplication.clipboard().setText(self._line)

    def _accept(self):
        self.result_cprs = {i: int(round(v)) for i, v in self._pending().items()}
        self.fw_ticks_per_rev = self.fw_tpr.value()
        self.accept()

    def done(self, r: int):
        if self.measuring:
            self._stop()
        self._timer.stop()
        super().done(r)

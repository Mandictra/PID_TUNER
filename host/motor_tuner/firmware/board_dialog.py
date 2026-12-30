"""
PID Tuner — Board & Firmware dialog.

    1. Board     pick the board (ESP32 / Arduino / STM32 …)
    2. Upload    flash the bundled PID_TEST firmware (USB cable, adapter, ST-Link …)
    3. Wiring    motor driver type, pins, encoder pins per motor -> written to the board's EEPROM

`host` is the MainWindow: it owns the serial connection (bridge), the settings and the robot profile.
"""

from __future__ import annotations

from dataclasses import replace

import serial.tools.list_ports
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..profiles.loader import MotorProfile, RobotProfile
from ..widgets.sidebar import set_role
from .boards import (BOARDS, FAMILY_LABELS, METHOD_HELP, METHOD_LABELS, METHOD_NEEDS_PORT, Board,
                     boards_for_variant, get_board)
from .flasher import FlashJob, firmware_file, list_ports_with_hints, method_available
from .wiring import DRIVERS, MotorWiring, config_lines, pin_count, validate

TAB_UPLOAD, TAB_WIRING = 0, 1
COL_NAME, COL_DRV, COL_P1, COL_P2, COL_P3, COL_EA, COL_EB, COL_X4, COL_REV, COL_CPR = range(10)


class BoardDialog(QDialog):
    def __init__(self, host, start_tab: int = TAB_UPLOAD):
        super().__init__(host)
        self.host = host
        self.setWindowTitle("Board & firmware")
        self.setMinimumSize(900, 600)
        self.job: FlashJob | None = None
        self._pending = None          # concurrent future of a board command
        self._pending_kind = ""
        self._ports_before: set[str] = set()

        prof = host.profile
        names = list(host.motor_names)
        self._names = names
        self._cprs = [float(m.cpr) for m in prof.motors] if prof and prof.motor_names() == names else [748.0] * len(names)
        self._wiring = [MotorWiring.from_dict(m.wiring) for m in prof.motors] \
            if prof and prof.motor_names() == names else [MotorWiring() for _ in names]

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)

        # ── board picker
        top = QFormLayout()
        self.board_combo = QComboBox()
        for fam in ("esp32", "avr", "stm32"):
            if not any(b.family == fam for b in BOARDS):     # STM32: later release
                continue
            self.board_combo.addItem(f"── {FAMILY_LABELS[fam]} ──")
            idx = self.board_combo.count() - 1
            self.board_combo.model().item(idx).setEnabled(False)
            for b in BOARDS:
                if b.family == fam:
                    self.board_combo.addItem("   " + b.label, b.id)
        top.addRow("Board", self.board_combo)
        self.board_info = set_role(QLabel(""), "caption")
        self.board_info.setWordWrap(True)
        top.addRow("", self.board_info)
        lay.addLayout(top)

        self.tabs = QTabWidget()
        lay.addWidget(self.tabs, 1)
        self.tabs.addTab(self._upload_tab(), "1 · Upload firmware")
        self.tabs.addTab(self._wiring_tab(), "2 · Motor wiring")

        # ── shared log
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        self.log.setFixedHeight(140)
        lay.addWidget(self.log)
        bottom = QHBoxLayout()
        self.conn_label = set_role(QLabel(""), "caption")
        bottom.addWidget(self.conn_label, 1)
        close = QPushButton("Close")
        close.clicked.connect(self.close)
        bottom.addWidget(close)
        lay.addLayout(bottom)

        # initial board: profile, then last used, then whatever the connected board reports
        bid = (prof.board if prof else "") or host.settings.board_id
        hs = getattr(host, "handshake", None)
        if not bid and hs is not None and getattr(hs, "board", None):
            cands = boards_for_variant(hs.board.variant)
            bid = cands[0].id if cands else ""
        i = self.board_combo.findData(bid or "esp32")
        self.board_combo.setCurrentIndex(i if i >= 0 else 1)
        self.board_combo.currentIndexChanged.connect(self._on_board)
        self._on_board()
        self._fill_ports()
        self.tabs.setCurrentIndex(start_tab)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll)
        self._timer.start(100)
        self._update_conn()

    # ═══ board ═══════════════════════════════════════════════════════════
    def board(self) -> Board:
        return get_board(self.board_combo.currentData()) or BOARDS[0]

    def _on_board(self):
        b = self.board()
        fw = firmware_file(b)
        self.board_info.setText(
            f"Up to {b.max_motors} motors · firmware {fw.name}"
            + ("" if fw.is_file() else "  —  MISSING from this copy of the app"))
        # methods
        self.method_combo.blockSignals(True)
        self.method_combo.clear()
        for i, m in enumerate(b.methods):
            ok, why = method_available(m)
            label = METHOD_LABELS[m] + (" (recommended)" if i == 0 and len(b.methods) > 1 else "")
            self.method_combo.addItem(label if ok else f"{label} — not available", m)
            if not ok:
                self.method_combo.setItemData(i, why, Qt.ItemDataRole.ToolTipRole)
        last = self.host.settings.upload_method
        j = self.method_combo.findData(last)
        self.method_combo.setCurrentIndex(j if j >= 0 else 0)
        self.method_combo.blockSignals(False)
        self._on_method()
        self.pin_hint.setText(b.pin_hint)
        self.host.settings.board_id = b.id

    # ═══ upload tab ══════════════════════════════════════════════════════
    def _upload_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        f = QFormLayout()
        self.method_combo = QComboBox()
        self.method_combo.currentIndexChanged.connect(self._on_method)
        f.addRow("Connection", self.method_combo)
        prow = QHBoxLayout()
        self.port_combo = QComboBox()
        self.port_combo.setMinimumWidth(380)
        prow.addWidget(self.port_combo, 1)
        rb = QPushButton("Refresh")
        rb.clicked.connect(self._fill_ports)
        prow.addWidget(rb)
        self.port_row = QWidget()
        self.port_row.setLayout(prow)
        prow.setContentsMargins(0, 0, 0, 0)
        f.addRow("COM port", self.port_row)
        v.addLayout(f)
        self.method_help = QLabel("")
        self.method_help.setWordWrap(True)
        v.addWidget(self.method_help)
        v.addStretch(1)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        v.addWidget(self.progress)
        row = QHBoxLayout()
        row.addStretch(1)
        self.cancel_btn = QPushButton("Cancel upload")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._cancel_upload)
        row.addWidget(self.cancel_btn)
        self.upload_btn = QPushButton("Upload firmware")
        self.upload_btn.setProperty("variant", "primary")
        self.upload_btn.clicked.connect(self._upload)
        row.addWidget(self.upload_btn)
        v.addLayout(row)
        return w

    def _on_method(self):
        m = self.method_combo.currentData()
        if not m:
            return
        self.port_row.setEnabled(METHOD_NEEDS_PORT[m])
        ok, why = method_available(m)
        self.method_help.setText(METHOD_HELP[m] + ("" if ok else f"\n\nNot available: {why}"))
        self.host.settings.upload_method = m

    def _fill_ports(self):
        cur = self.port_combo.currentData() or self.host.settings.serial_port
        self.port_combo.clear()
        for dev, label in list_ports_with_hints():
            self.port_combo.addItem(label, dev)
        if self.port_combo.count() == 0:
            self.port_combo.addItem("No COM port found: plug the board in, then Refresh", "")
        i = self.port_combo.findData(cur)
        if i >= 0:
            self.port_combo.setCurrentIndex(i)

    def _upload(self):
        if self.job and self.job.is_running():
            return
        if self.host.runner is not None and self.host.runner.is_running():
            QMessageBox.information(self, "Upload", "Stop the running test first.")
            return
        b, m = self.board(), self.method_combo.currentData()
        ok, why = method_available(m)
        if not ok:
            QMessageBox.warning(self, "Upload", why)
            return
        if not firmware_file(b).is_file():
            QMessageBox.warning(self, "Upload", f"This copy of the app has no firmware for {b.label}.")
            return
        port = self.port_combo.currentData() if METHOD_NEEDS_PORT[m] else ""
        if METHOD_NEEDS_PORT[m] and not port:
            QMessageBox.information(self, "Upload", "Choose the COM port of the board.")
            return
        self.host.disconnect_device(quiet=True)          # free the COM port
        self._ports_before = {p.device for p in serial.tools.list_ports.comports()}
        self._log(f"── Upload to {b.label} via {METHOD_LABELS[m]}" + (f" on {port}" if port else ""))
        self.job = FlashJob(b, m, port, self)
        self.job.line.connect(self._log)
        self.job.progress.connect(self._on_progress)
        self.job.finished.connect(self._upload_done)
        self._set_busy(True)
        self.job.start()

    def _cancel_upload(self):
        if self.job:
            self.job.cancel()

    def _on_progress(self, pct: int):
        if pct < 0:
            if self.progress.maximum() != 0 and self.progress.value() == 0:
                self.progress.setRange(0, 0)       # busy indicator
        else:
            self.progress.setRange(0, 100)
            self.progress.setValue(pct)

    def _set_busy(self, busy: bool):
        self.upload_btn.setEnabled(not busy)
        self.cancel_btn.setEnabled(busy)
        self.board_combo.setEnabled(not busy)
        self.method_combo.setEnabled(not busy)
        self.write_btn.setEnabled(not busy)
        self.read_btn.setEnabled(not busy)
        if busy:
            self.progress.setRange(0, 100)
            self.progress.setValue(0)

    def _upload_done(self, ok: bool, msg: str):
        self._set_busy(False)
        self.progress.setRange(0, 100)
        self.progress.setValue(100 if ok else 0)
        if not ok:
            self._log(f"✗ Upload failed: {msg}")
            QMessageBox.warning(self, "Upload failed", msg)
            return
        self._log("✓ Firmware uploaded")
        b, m = self.board(), self.method_combo.currentData()
        port = msg if METHOD_NEEDS_PORT[m] else ""
        if b.id != (self.host.profile.board if self.host.profile else ""):
            self._store_profile(board_only=True)
        if port:
            self.host.settings.serial_port = port
            self.host.settings.transport = "serial"
            self.host.settings.save()
        if m == "stm32_serial":
            self._log("Set BOOT0 back to 0 and press RESET on the board, then press Connect (F5). The board "
                      "answers on this adapter and on its own USB port.")
        elif port:
            # ESP32 native-USB ports vanish and re-appear after the reset: give them time
            QTimer.singleShot(3000 if b.family == "esp32" else 1500, self._reconnect)
        else:
            self._log("Looking for the board's COM port…")
            QTimer.singleShot(1000, lambda: self._wait_new_port(12))
        self.tabs.setCurrentIndex(TAB_WIRING)

    def _wait_new_port(self, tries: int):
        now = {p.device for p in serial.tools.list_ports.comports()}
        new = sorted(now - self._ports_before)
        if new:
            self._log(f"Board found on {new[0]}")
            self.host.settings.serial_port = new[0]
            self.host.settings.transport = "serial"
            self.host.settings.save()
            self._fill_ports()
            QTimer.singleShot(800, self._reconnect)
            return
        if tries <= 0:
            self._log("No new COM port appeared. Choose the board's port in Connection › Settings, then press F5.")
            return
        QTimer.singleShot(1000, lambda: self._wait_new_port(tries - 1))

    def _reconnect(self):
        self._log("Connecting…")
        self.host.connect_device()

    # ═══ wiring tab ══════════════════════════════════════════════════════
    def _wiring_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        note = set_role(QLabel(
            "One row per motor, in channel order (Robot setup sets the names and the count). Pick the motor "
            "driver and type the pins as printed on the board: 25 (GPIO or Arduino pin number) or A3 (Arduino analog pin). "
            "'Reverse' flips a motor whose wheel turns backwards or whose speed reads negative. Encoder ×4 counts "
            "both edges of A and B (CPR is then twice as high)."), "caption")
        note.setWordWrap(True)
        v.addWidget(note)

        self.table = QTableWidget(0, 10)
        self.table.setHorizontalHeaderLabels(["Motor", "Driver", "Pin 1", "Pin 2", "Pin 3", "Enc A", "Enc B",
                                              "Enc ×4", "Reverse", "CPR"])
        self.table.verticalHeader().hide()
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(COL_DRV, QHeaderView.ResizeMode.Stretch)
        v.addWidget(self.table, 1)

        self.pin_hint = set_role(QLabel(""), "caption")
        self.pin_hint.setWordWrap(True)
        v.addWidget(self.pin_hint)

        row = QHBoxLayout()
        ex = QPushButton("Fill example wiring")
        ex.setToolTip("Example pins for this board; change them to match your robot")
        ex.clicked.connect(self._fill_example)
        row.addWidget(ex)
        self.read_btn = QPushButton("Read from board")
        self.read_btn.clicked.connect(self._read_board)
        row.addWidget(self.read_btn)
        row.addStretch(1)
        save = QPushButton("Save in profile")
        save.setToolTip("Keep this wiring with the robot profile without writing it to the board")
        save.clicked.connect(lambda: self._store_profile() and self._log("Wiring saved in the robot profile"))
        row.addWidget(save)
        self.write_btn = QPushButton("Write to board")
        self.write_btn.setProperty("variant", "primary")
        self.write_btn.clicked.connect(self._write_board)
        row.addWidget(self.write_btn)
        v.addLayout(row)
        self._fill_table()
        return w

    def _fill_table(self):
        self.table.setRowCount(len(self._names))
        for r, (name, cpr, wv) in enumerate(zip(self._names, self._cprs, self._wiring)):
            it = QTableWidgetItem(f"{r + 1} · {name}")
            it.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.table.setItem(r, COL_NAME, it)
            drv = QComboBox()
            for key, (_code, label, _roles) in DRIVERS.items():
                drv.addItem(label, key)
            drv.setCurrentIndex(max(0, drv.findData(wv.driver)))
            drv.currentIndexChanged.connect(lambda _i, row=r: self._sync_roles(row))
            self.table.setCellWidget(r, COL_DRV, drv)
            for col, val in ((COL_P1, wv.p1), (COL_P2, wv.p2), (COL_P3, wv.p3), (COL_EA, wv.enc_a), (COL_EB, wv.enc_b)):
                e = QLineEdit("" if val == "-" else val)
                e.setMaxLength(5)
                e.setFixedWidth(70)
                self.table.setCellWidget(r, col, e)
            x4 = QCheckBox()
            x4.setChecked(wv.enc_mult == 4)
            self.table.setCellWidget(r, COL_X4, _centered(x4))
            rev = QCheckBox()
            rev.setChecked(wv.reverse)
            self.table.setCellWidget(r, COL_REV, _centered(rev))
            sp = QDoubleSpinBox()
            sp.setRange(1, 10_000_000)
            sp.setDecimals(1)
            sp.setValue(float(cpr))
            sp.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.NoButtons)
            sp.setFixedWidth(90)
            self.table.setCellWidget(r, COL_CPR, sp)
            self._sync_roles(r)

    def _sync_roles(self, r: int):
        drv = self.table.cellWidget(r, COL_DRV).currentData()
        roles = DRIVERS[drv][2]
        for k, col in enumerate((COL_P1, COL_P2, COL_P3)):
            e: QLineEdit = self.table.cellWidget(r, col)
            e.setPlaceholderText(roles[k] or "—")
            e.setEnabled(k < pin_count(drv))
            e.setToolTip(roles[k] or "not used by this driver")
        self.table.cellWidget(r, COL_EA).setPlaceholderText("A")
        self.table.cellWidget(r, COL_EB).setPlaceholderText("B")

    def _read_table(self):
        out = []
        for r in range(self.table.rowCount()):
            drv = self.table.cellWidget(r, COL_DRV).currentData()
            txt = [self.table.cellWidget(r, c).text().strip() or "-" for c in (COL_P1, COL_P2, COL_P3, COL_EA, COL_EB)]
            if pin_count(drv) < 3:
                txt[2] = "-"
            x4 = self.table.cellWidget(r, COL_X4).findChild(QCheckBox).isChecked()
            rev = self.table.cellWidget(r, COL_REV).findChild(QCheckBox).isChecked()
            out.append(MotorWiring(drv, *txt, reverse=rev, enc_mult=4 if x4 else 2))
            self._cprs[r] = self.table.cellWidget(r, COL_CPR).value()
        self._wiring = out
        return out

    def _fill_example(self):
        b = self.board()
        if not b.example:
            return
        self._read_table()
        for i in range(len(self._names)):
            ex = b.example[i] if i < len(b.example) else None
            self._wiring[i] = MotorWiring.from_example(ex) if ex else MotorWiring()
        self._fill_table()
        extra = len(self._names) - len(b.example)
        self._log(f"Example wiring for {b.label}" + (f"; set the pins of the last {extra} motor(s) yourself"
                                                       if extra > 0 else "") + ". Check it against your robot.")

    def _store_profile(self, board_only: bool = False) -> bool:
        """Write board + wiring + CPR into the robot profile (remembered for the next start)."""
        if not board_only:
            self._read_table()
        prof = self.host.profile
        if prof is None or prof.motor_names() != self._names:
            prof = RobotProfile(prof.robot_name if prof else "Robot",
                                motors=[MotorProfile(str(i + 1), n, int(round(c)))
                                        for i, (n, c) in enumerate(zip(self._names, self._cprs))],
                                drive=prof.drive if prof else "custom")
        motors = []
        for i, m in enumerate(prof.motors):
            if board_only:
                motors.append(replace(m))
            else:
                motors.append(replace(m, cpr=int(round(self._cprs[i])), wiring=self._wiring[i].to_dict()))
        new = replace(prof, motors=motors, board=self.board().id)
        self.host.store_profile(new)
        return True

    # ── board commands
    def _connected_v2(self) -> bool:
        br = self.host.bridge
        hs = getattr(self.host, "handshake", None)
        if not br or not br.is_connected():
            QMessageBox.information(self, "Board", "Not connected. Plug the board in and press Connect (F5), "
                                    "or upload the firmware first.")
            return False
        if not br.supports_wiring():
            QMessageBox.information(self, "Board", "Simulation mode has no board to configure.")
            return False
        if hs is None or getattr(hs, "board", None) is None:
            # The reply to the query sent while connecting can be missed (board still restarting after the
            # upload, USB port re-appearing): ask once more before giving up.
            self._log("Asking the board for its firmware…")
            info = None
            fut = br.query_board()
            if fut is not None:
                QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
                try:
                    info = fut.result(timeout=3.0)
                except Exception:
                    info = None
                finally:
                    QApplication.restoreOverrideCursor()
            if info is not None:
                if hs is not None:
                    hs.board = info
                self._log(f"Board: {info.label}")
                return True
            port = self.host.settings.serial_port or "this port"
            QMessageBox.warning(
                self, "Board",
                f"The PID_TEST firmware does not answer on {port}.\n\n"
                "• ESP32: press the board's RESET (EN / RST) button, wait 2 s, then reconnect with F5.\n"
                "• Check that this is the board's port (Connection › Settings).\n"
                "• Close any other program that uses the port (Arduino serial monitor).\n"
                "• If the upload was made with an older copy of PID Tuner, upload the firmware again "
                "(tab 1): ESP32-S3 / C3 firmware now answers on both USB sockets.")
            return False
        return True

    def _read_board(self):
        if not self._connected_v2():
            return
        self._pending = self.host.bridge.query_board()
        self._pending_kind = "read"
        self._log("Reading the wiring stored on the board…")

    def _write_board(self):
        wiring = self._read_table()
        b = self.board()
        hs = self.host.handshake
        max_m = hs.board.max_motors if hs is not None and getattr(hs, "board", None) else b.max_motors
        errs = validate(self._names, self._cprs, wiring, max_m)
        if errs:
            QMessageBox.warning(self, "Wiring", "Please fix:\n\n• " + "\n• ".join(errs[:12]))
            return
        if not self._connected_v2():
            return
        s = self.host.settings
        lines = config_lines(self._names, self._cprs, wiring, int(round(s.sample_dt * 1000)), s.rpm_limit) + ["#W"]
        self.host.bridge.estop()
        self._pending = self.host.bridge.send_config(lines)
        self._pending_kind = "write"
        self.write_btn.setEnabled(False)
        self._log("Writing the wiring to the board…")
        for ln in lines:
            self._log("  " + ln)

    def _poll(self):
        self._update_conn()
        f = self._pending
        if f is None or not f.done():
            return
        self._pending = None
        kind = self._pending_kind
        try:
            res = f.result()
        except Exception as e:
            self._log(f"✗ {e}")
            self.write_btn.setEnabled(True)
            return
        if kind == "read":
            self._apply_read(res)
        else:
            self._apply_write(res)

    def _apply_read(self, info):
        if info is None:
            self._log("✗ The board did not answer")
            return
        self._log(f"Board: {info.label}, {info.n_motors if info.configured else 0} motor(s) configured"
                  + ("" if info.configured else " — no valid wiring stored"))
        motors = [m for m in info.motors if m and m[2] is not None]
        if not motors:
            return
        if len(motors) != len(self._names):
            QMessageBox.information(self, "Read from board",
                                    f"The board has {len(motors)} motor(s), the robot setup {len(self._names)}. "
                                    "Rows are filled in channel order; change the motor count in Robot setup "
                                    "if needed.")
        self._read_table()
        for i, (name, cpr, w) in enumerate(motors[:len(self._names)]):
            self._wiring[i] = w
            self._cprs[i] = cpr
        self._fill_table()
        cands = boards_for_variant(info.variant)
        if cands and self.board() not in cands:
            j = self.board_combo.findData(cands[0].id)
            if j >= 0:
                self.board_combo.setCurrentIndex(j)

    def _apply_write(self, res):
        self.write_btn.setEnabled(True)
        errors = [(ln, r) for ln, r in res if r.startswith("#ERR")]
        silent = [ln for ln, r in res if not r]
        for ln, r in res:
            if r.startswith("#ERR"):
                self._log(f"✗ {ln}\n    {r}")
        if errors:
            QMessageBox.warning(self, "Wiring rejected", "The board rejected the wiring:\n\n" + "\n".join(
                r.replace("#ERR ", "") for _ln, r in errors)[:1500] + "\n\nNothing was saved.")
            return
        if silent and silent[-1] == "#W":
            # ESP32 restarts right after #SAVED; the reply may be lost with the restart
            self._log("No confirmation from the board; reconnecting to check.")
        else:
            self._log("✓ Wiring saved on the board")
        self._store_profile()
        QTimer.singleShot(1500, self._reconnect)

    # ── misc
    def _update_conn(self):
        hs = getattr(self.host, "handshake", None)
        br = self.host.bridge
        if br and br.is_connected():
            b = getattr(hs, "board", None) if hs else None
            if b:
                state = "wiring OK" if b.configured else "no wiring yet"
                self.conn_label.setText(f"Connected: {br.description} · {b.label} · {state}")
            else:
                self.conn_label.setText(f"Connected: {br.description} · {hs.firmware_version if hs else ''}")
        else:
            self.conn_label.setText("Not connected")

    def _log(self, text: str):
        self.log.appendPlainText(text)
        self.host.log(text) if text.startswith(("✓", "✗", "──")) else None

    def closeEvent(self, e):
        if self.job and self.job.is_running():
            if QMessageBox.question(self, "Upload running", "Cancel the upload and close?") != \
                    QMessageBox.StandardButton.Yes:
                e.ignore()
                return
            self.job.cancel()
        self.host.settings.save()
        super().closeEvent(e)


def _centered(w: QWidget) -> QWidget:
    box = QWidget()
    h = QHBoxLayout(box)
    h.setContentsMargins(0, 0, 0, 0)
    h.addStretch(1)
    h.addWidget(w)
    h.addStretch(1)
    return box

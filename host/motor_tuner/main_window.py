"""
PID Tuner — Main Window

Layout
    ┌──────────────┬───────────────────────────────────────────────┐
    │ Motors       │ [Live | Step response]   window  pause  …     │
    │ Setpoint     │ ● Target ● FL ● FR …                          │
    │ Gains        │                 plot                          │
    │ Test & tune  │                                               │
    │   (scrolls)  ├───────────────────────────────────────────────┤
    │              │ Rise │ Overshoot │ Settle │ Ripple │ PM        │
    │ [ STOP ]     ├───────────────────────────────────────────────┤
    │              │ Activity log                                  │
    └──────────────┴───────────────────────────────────────────────┘
    status bar: messages · connection · firmware · safety · clock
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QAction, QActionGroup, QDesktopServices, QGuiApplication, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from . import __version__
from .config import Settings, open_settings
from .encoder_dialog import EncoderCprDialog
from .dialogs import CommandPalette, RobotSetupDialog, SettingsDialog, shortcuts_dialog, sweep_dialog
from .export import formats as fmt
from .firmware.board_dialog import TAB_UPLOAD, TAB_WIRING, BoardDialog
from .firmware.boards import boards_for_variant
from .paths import profiles_dir
from .math.identify import stability_margins
from .procedures import (
    AutotuneRunner,
    MotorTuneRecord,
    ProcedureResult,
    SpeedSweepRunner,
    StepRecord,
    StepTestRunner,
)
from .profiles.loader import MotorProfile, ProfileLoader, RobotProfile
from .styles.theme import ThemeMode, apply_theme, current_theme
from .transport.qt_bridge import QtTransportBridge
from .transport.serial import (
    ALL_MOTORS,
    GAIN_PARAMS,
    TextSerialTransport,
    list_serial_ports,
    wire_key,
)
from .transport.sim import SimMotorConfig, SimTransport, default_sim_configs
from .widgets.sidebar import (
    DEFAULT_GAINS,
    Card,
    GainEditor,
    MotorGains,
    MotorInfo,
    MotorSelector,
    StatusBar,
    TargetCard,
    TuningCard,
    set_role,
)
from .widgets.waveform_plot import MetricsStrip, PlotPanel

SIDEBAR_WIDTH = 340


class _ReportWorker(QObject):
    done = Signal(dict, str)

    def run(self, run_data, out_dir: Path):
        from .export.report import generate_report
        try:
            res = generate_report(run_data, out_dir, ["html", "pdf", "zip", "json"])
            self.done.emit({k: str(v) for k, v in res.items()}, "")
        except Exception as e:  # pragma: no cover - reported in the UI
            self.done.emit({}, str(e))


class MainWindow(QMainWindow):
    """PID Tuner dashboard."""

    def __init__(self, settings: Settings | None = None, motor_names: list[str] | None = None,
                 profile: RobotProfile | None = None, autoconnect: bool = True):
        super().__init__()
        self.settings = settings or Settings().load()
        self.profile = profile
        self.motor_names = list(motor_names or (profile.motor_names() if profile else ["FL", "FR", "RL", "RR"]))
        self.gains: dict[str, MotorGains] = {}
        self._ensure_gains()
        self.current_motor = "1"
        self.current_direction = "F"
        self.bridge: QtTransportBridge | None = None
        self.handshake = None
        self.runner = None
        self._latest_frame = None
        self._gains_dirty = False
        self._estop_until = 0.0
        self.tune_records: dict[tuple[str, str], MotorTuneRecord] = {}
        self.last_steps: dict[tuple[str, str], StepRecord] = {}
        self.sweep_rows = []
        self._report_thread: threading.Thread | None = None

        self.setWindowTitle("PID Tuner")
        self.setAcceptDrops(True)
        self._build_ui()
        self._build_actions()
        self._build_menus()
        self._restore_window()
        self._refresh_editor()
        self._update_method_label()
        self._set_connected_ui(False)

        if self.settings.auto_load_gains and Path(self.settings.gains_file).is_file():
            self._load_gains_file(self.settings.gains_file, push=False, quiet=True)

        self._ui_timer = QTimer(self)
        self._ui_timer.timeout.connect(self._tick_ui)
        self._ui_timer.start(50)

        hints = QGuiApplication.styleHints()
        if hasattr(hints, "colorSchemeChanged"):
            hints.colorSchemeChanged.connect(
                lambda *_: self.settings.theme == "auto" and self._apply_theme("auto"))

        self.log("PID Tuner ready. Space = emergency stop. Lift the wheels before autotune or sweeps.")
        if autoconnect:
            QTimer.singleShot(0, self.connect_device)

    # ═══ UI construction ═════════════════════════════════════════════════

    def _build_ui(self):
        root = QWidget()
        root.setObjectName("appRoot")
        self.setCentralWidget(root)
        outer = QHBoxLayout(root)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(8)

        # ── left column
        left = QWidget()
        left.setFixedWidth(SIDEBAR_WIDTH)
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(8)
        self.sidebar_scroll = QScrollArea()
        self.sidebar_scroll.setObjectName("sidebarScroll")
        self.sidebar_scroll.setWidgetResizable(True)
        self.sidebar_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.sidebar_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        inner.setObjectName("sidebarInner")
        self.sidebar_layout = QVBoxLayout(inner)
        self.sidebar_layout.setContentsMargins(0, 0, 4, 0)
        self.sidebar_layout.setSpacing(8)

        self.motor_selector = self._make_motor_selector()
        self.sidebar_layout.addWidget(self.motor_selector)
        self.target_card = TargetCard(self.settings.rpm_limit)
        self.target_card.target_requested.connect(self.set_target)
        self.sidebar_layout.addWidget(self.target_card)
        self.gain_editor = GainEditor()
        self.gain_editor.gain_committed.connect(self._on_gain_committed)
        self.gain_editor.direction_changed.connect(self._on_direction_changed)
        self.gain_editor.reset_requested.connect(self._reset_gains)
        self.gain_editor.copy_requested.connect(self._copy_direction)
        self.gain_editor.resend_requested.connect(self._resend_selected)
        self.sidebar_layout.addWidget(self.gain_editor)
        self.tuning_card = TuningCard()
        self.tuning_card.autotune_requested.connect(self.start_autotune)
        self.tuning_card.step_test_requested.connect(self.start_step_test)
        self.tuning_card.speed_sweep_requested.connect(self.start_speed_sweep)
        self.tuning_card.options_requested.connect(lambda: self.show_settings(1))
        self.sidebar_layout.addWidget(self.tuning_card)
        self.sidebar_layout.addStretch(1)
        self.sidebar_scroll.setWidget(inner)
        lv.addWidget(self.sidebar_scroll, 1)

        self.stop_btn = QPushButton("STOP MOTORS")
        self.stop_btn.setProperty("variant", "danger")
        self.stop_btn.setMinimumHeight(46)
        self.stop_btn.setToolTip("Emergency stop: all targets to 0 and abort any test (Space)")
        self.stop_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.stop_btn.clicked.connect(self.emergency_stop)
        lv.addWidget(self.stop_btn)
        outer.addWidget(left)

        # ── right column
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(0)
        self.right_split = QSplitter(Qt.Orientation.Vertical)
        self.right_split.setChildrenCollapsible(False)
        self.right_split.setHandleWidth(8)

        top = QWidget()
        tv = QVBoxLayout(top)
        tv.setContentsMargins(0, 0, 0, 0)
        tv.setSpacing(8)
        self.plot_panel = PlotPanel(self.motor_names)
        self.plot_panel.snapshot_requested.connect(self.save_snapshot)
        self.plot_panel.export_csv_requested.connect(self.export_csv)
        tv.addWidget(self.plot_panel, 1)
        self.metrics = MetricsStrip()
        self.metrics.set_limits(self.settings.autotune.max_overshoot_pct, self.settings.autotune.ripple_max_rpm)
        tv.addWidget(self.metrics)
        self.right_split.addWidget(top)

        self.log_card = Card("Activity log", body_margins=False)
        clear = QPushButton("Clear")
        clear.setProperty("variant", "ghost")
        clear.clicked.connect(lambda: self.log_view.clear())
        save = QPushButton("Save…")
        save.setProperty("variant", "ghost")
        save.clicked.connect(self.save_log)
        self.log_card.add_header_widget(clear)
        self.log_card.add_header_widget(save)
        self.log_card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("log")
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        self.log_view.setMinimumHeight(60)
        self.log_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.log_card.body.addWidget(self.log_view)
        self.right_split.addWidget(self.log_card)
        self.right_split.setStretchFactor(0, 1)
        self.right_split.setStretchFactor(1, 0)
        self.right_split.setSizes([620, 170])
        rv.addWidget(self.right_split)
        outer.addWidget(right, 1)

        self.status = StatusBar()
        self.setStatusBar(self.status)

    def _make_motor_selector(self) -> MotorSelector:
        t = current_theme()
        motors = [MotorInfo(str(i + 1), n, t["series"][i % len(t["series"])]) for i, n in enumerate(self.motor_names)]
        motors.append(MotorInfo("A", "All", t["series"][0]))
        sel = MotorSelector(motors, robot_name=self.profile.robot_name if self.profile else "")
        sel.setup_requested.connect(self.show_robot_setup)
        sel.select(self.current_motor if hasattr(self, "current_motor") else "1")
        sel.motor_changed.connect(self._on_motor_changed)
        return sel

    def _replace_motor_selector(self):
        old = self.motor_selector
        self.motor_selector = self._make_motor_selector()
        self.sidebar_layout.replaceWidget(old, self.motor_selector)
        old.hide()
        old.setParent(None)
        old.deleteLater()

    def _build_actions(self):
        A = self._action
        self.act_robot = A("&Robot Setup…", self.show_robot_setup, "Ctrl+Shift+L")
        self.act_profile = A("Load &Profile…", self.load_profile_dialog, "Ctrl+L")
        self.act_cpr = A("Encoder &CPR…", self.show_encoder_cpr, "Ctrl+Shift+E")
        self.act_import = A("&Import Gains…", self.import_gains, QKeySequence.StandardKey.Open)
        self.act_save = A("&Save Gains", self.save_gains, QKeySequence.StandardKey.Save)
        self.act_save_as = A("Save Gains &As…", self.save_gains_as, "Ctrl+Alt+S")
        self.act_report = A("Export &Report (HTML / PDF / ZIP)…", self.export_report, "Ctrl+E")
        self.act_csv = A("Export Telemetry &CSV…", self.export_csv)
        self.act_snapshot = A("Save Plot &Snapshot…", self.save_snapshot, "Ctrl+Shift+S")
        self.act_quit = A("E&xit", self.close, QKeySequence.StandardKey.Quit)
        self.export_actions = [A(label + "…", lambda _=False, k=key: self.export_gains(k))
                               for key, label in fmt.EXPORT_FORMATS]

        self.act_connect = A("&Connect / Reconnect", self.connect_device, "F5")
        self.act_disconnect = A("&Disconnect", self.disconnect_device)
        self.act_sim = A("&Simulation Mode", self.toggle_sim, checkable=True)
        self.act_sim.setChecked(self.settings.transport == "sim")
        self.act_settings = A("Se&ttings…", lambda: self.show_settings(0), "Ctrl+,")

        self.act_autotune = A("&Autotune…", self.start_autotune, "Ctrl+T")
        self.act_step = A("&Step Test", self.start_step_test, "Ctrl+R")
        self.act_sweep = A("Speed S&weep", self.start_speed_sweep, "Ctrl+Shift+R")
        self.act_stop = A("&Emergency Stop", self.emergency_stop)
        self.act_stop.setShortcuts([QKeySequence(Qt.Key.Key_Space), QKeySequence(Qt.Key.Key_Escape)])
        self.act_board = A("&Upload Firmware to Board…", lambda: self.show_board(TAB_UPLOAD), "Ctrl+U")
        self.act_wiring = A("Motor &Wiring (pins, driver)…", lambda: self.show_board(TAB_WIRING), "Ctrl+Shift+W")

        self.act_pause = A("&Pause Plot", self.plot_panel.toggle_pause, "P")
        self.act_follow = A("&Fit Graph to View", self.plot_panel.fit_view, "Home")
        self.act_follow.setShortcuts([QKeySequence(Qt.Key.Key_Home), QKeySequence(Qt.Key.Key_F),
                                      QKeySequence("Ctrl+0")])
        self.act_view_live = A("&Live View", lambda: self.plot_panel.show_view("live"), "Ctrl+1")
        self.act_view_step = A("Step &Response View", lambda: self.plot_panel.show_view("step"), "Ctrl+2")
        self.act_log = A("Show Activity &Log", self._toggle_log, "Ctrl+J", checkable=True)
        self.act_log.setChecked(True)
        self.act_palette = A("&Command Palette…", self.show_palette, "Ctrl+K")
        self.act_shortcuts = A("&Keyboard Shortcuts", self.show_shortcuts, "F1")
        self.act_about = A("&About PID Tuner", self.show_about)

        self.theme_group = QActionGroup(self)
        self.theme_actions = {}
        for key, label in (("light", "Light"), ("dark", "Dark"), ("auto", "Follow System")):
            act = QAction(label, self, checkable=True)
            act.setChecked(self.settings.theme == key)
            act.triggered.connect(lambda _=False, k=key: self._apply_theme(k))
            self.theme_group.addAction(act)
            self.theme_actions[key] = act

        self.device_actions = [self.act_autotune, self.act_step, self.act_sweep]

    def _action(self, text, slot, shortcut=None, checkable=False) -> QAction:
        act = QAction(text, self)
        act.setCheckable(checkable)
        if shortcut is not None:
            act.setShortcut(QKeySequence(shortcut))
        act.triggered.connect(lambda checked=False: slot())
        self.addAction(act)  # shortcuts work even when menus are closed
        return act

    def _build_menus(self):
        mb = self.menuBar()
        m = mb.addMenu("&File")
        m.addAction(self.act_robot)
        m.addAction(self.act_profile)
        m.addSeparator()
        m.addAction(self.act_import)
        m.addAction(self.act_save)
        m.addAction(self.act_save_as)
        ex = m.addMenu("Export &Gains")
        for a in self.export_actions:
            ex.addAction(a)
        m.addAction(self.act_report)
        m.addAction(self.act_csv)
        m.addAction(self.act_snapshot)
        m.addSeparator()
        m.addAction(self.act_quit)

        m = mb.addMenu("&Connection")
        m.addAction(self.act_connect)
        m.addAction(self.act_disconnect)
        m.addSeparator()
        m.addAction(self.act_sim)
        m.addSeparator()
        m.addAction(self.act_settings)

        m = mb.addMenu("&Run")
        m.addAction(self.act_autotune)
        m.addAction(self.act_step)
        m.addAction(self.act_sweep)
        m.addAction(self.act_cpr)
        m.addSeparator()
        m.addAction(self.act_stop)

        m = mb.addMenu("&Board")
        m.addAction(self.act_board)
        m.addAction(self.act_wiring)

        m = mb.addMenu("&View")
        m.addAction(self.act_view_live)
        m.addAction(self.act_view_step)
        m.addAction(self.act_pause)
        m.addAction(self.act_follow)
        m.addAction(self.act_log)
        m.addSeparator()
        tm = m.addMenu("&Theme")
        for a in self.theme_actions.values():
            tm.addAction(a)
        m.addSeparator()
        m.addAction(self.act_palette)

        m = mb.addMenu("&Help")
        m.addAction(self.act_shortcuts)
        m.addAction(self.act_about)

    # ═══ Logging / status ════════════════════════════════════════════════

    def log(self, text: str):
        self.log_view.appendPlainText(f"{time.strftime('%H:%M:%S')}  {text}")

    def notify(self, text: str, ms: int = 5000):
        self.status.showMessage(text, ms)
        self.log(text)

    def _toggle_log(self):
        self.log_card.setVisible(self.act_log.isChecked())

    # ═══ Connection ══════════════════════════════════════════════════════

    def _make_transport(self):
        s = self.settings
        n = len(self.motor_names)
        if s.transport == "sim":
            cfgs = default_sim_configs(n)
            if self.profile:
                for c, mp in zip(cfgs, self.profile.motors):
                    c.cpr = mp.cpr
            return SimTransport(n, cfgs, dt=s.sample_dt, motor_names=self.motor_names,
                                speed=s.sim_speed), f"Simulation ×{s.sim_speed:g}"
        port = s.serial_port
        if not port:
            ports = list_serial_ports()
            if not ports:
                return None, ""
            port = ports[0]["device"]
            self.log(f"No serial port configured; trying {port} ({ports[0]['description']})")
        return TextSerialTransport(port, s.baud_rate, default_names=self.motor_names,
                                   sample_dt=s.sample_dt), f"{port} @ {s.baud_rate}"

    def connect_device(self):
        if self.runner and self.runner.is_running():
            self.notify("Stop the running test before reconnecting")
            return
        self.disconnect_device(quiet=True)
        transport, desc = self._make_transport()
        if transport is None:
            self.status.set_connection(False, "No serial port")
            self.notify("No serial port found. Plug in the board, choose a port in Settings, "
                        "or switch to Connection › Simulation Mode.", 10000)
            return
        self.status.set_connection(False, f"Connecting to {desc}…")
        self.log(f"Connecting to {desc}…")
        b = QtTransportBridge(transport, desc)
        b.handshake_complete.connect(self._on_handshake)
        b.connected.connect(self._on_connected)
        b.connection_lost.connect(self._on_connection_lost)
        b.error_occurred.connect(self._on_transport_error)
        b.telemetry_received.connect(self._on_telemetry)
        self.bridge = b
        b.start()

    def disconnect_device(self, quiet: bool = False):
        b, self.bridge = self.bridge, None
        if b:
            for sig in (b.handshake_complete, b.connected, b.connection_lost, b.telemetry_received,
                        b.error_occurred):
                try:
                    sig.disconnect()
                except (RuntimeError, TypeError):
                    pass
            b.stop()
            if not quiet:
                self.log("Disconnected")
        self.handshake = None
        self._set_connected_ui(False)
        self.status.set_connection(False)
        self.status.set_firmware("")

    def toggle_sim(self):
        self.settings.transport = "sim" if self.act_sim.isChecked() else "serial"
        self.settings.save()
        self.connect_device()

    @Slot(object)
    def _on_handshake(self, info):
        self.handshake = info
        names = list(info.motor_names)
        if names and names != self.motor_names and not (self.profile and len(self.profile.motors) == len(names)):
            self.log(f"Board reports motors {', '.join(names)}")
            self._set_motor_names(names)
        self.target_card.set_limit(min(self.settings.rpm_limit, info.rpm_limit or self.settings.rpm_limit))
        self.status.set_firmware(info.firmware_version)
        board = getattr(info, "board", None)
        if board is not None:
            self.log(f"Board: {board.label}" + ("" if board.configured else " — no motor wiring stored yet"))
            if self.profile and not self.profile.board:
                cands = boards_for_variant(board.variant)
                if len(cands) == 1:
                    self.store_profile(replace(self.profile, board=cands[0].id))
            if not board.configured:
                self.notify("The board has no motor wiring yet: Board › Motor Wiring (Ctrl+Shift+W)", 15000)
                QTimer.singleShot(300, self._offer_wiring)

    @Slot()
    def _on_connected(self):
        if not self.bridge:
            return
        self.status.set_connection(True, self.bridge.description)
        self._set_connected_ui(True)
        self.log(f"Connected: {self.bridge.description} — pushing current gains")
        self._push_all_gains()

    @Slot(str)
    def _on_connection_lost(self, reason: str):
        if self.runner and self.runner.is_running():
            self.runner.abort()
        self._set_connected_ui(False)
        self.status.set_connection(False, "Disconnected")
        self.status.set_safety("SAFE")
        self.notify(f"Connection closed: {reason}. Press F5 to reconnect.", 10000)

    @Slot(str)
    def _on_transport_error(self, err: str):
        self.log(f"Transport: {err}")

    def _set_connected_ui(self, connected: bool):
        busy = self.runner is not None
        for a in self.device_actions:
            a.setEnabled(connected and not busy)
        self.tuning_card.set_connected(connected and not busy)
        for w in (self.target_card.run_btn, self.target_card.zero_btn, *self.target_card._preset_btns):
            w.setEnabled(connected and not busy)

    # ═══ Telemetry ═══════════════════════════════════════════════════════

    @Slot(object)
    def _on_telemetry(self, frame):
        self._latest_frame = frame
        tgt = None
        if frame.target:
            i = 0 if self.current_motor == "A" else min(int(self.current_motor) - 1, len(frame.target) - 1)
            tgt = frame.target[i]
        self.plot_panel.live.append_frame(frame.timestamp_us / 1e6, frame.rpm, tgt)

    def _tick_ui(self):
        self.plot_panel.live.update_curves()
        f = self._latest_frame
        if f is not None:
            for i, v in enumerate(f.rpm):
                self.motor_selector.update_rpm(str(i + 1), v)
            busy = self.runner and self.runner.is_running()
            if not busy and time.monotonic() > self._estop_until:
                armed = any(abs(t) > 1e-6 for t in (f.target or []))
                state = "ARMED" if armed else "SAFE"
                if self.status.safety() != state:
                    self.status.set_safety(state)

    # ═══ Motors / gains ══════════════════════════════════════════════════

    def _ensure_gains(self):
        for i in range(len(self.motor_names)):
            self.gains.setdefault(str(i + 1), MotorGains())

    def _selected_ids(self) -> list[str]:
        return [str(i + 1) for i in range(len(self.motor_names))] if self.current_motor == "A" \
            else [self.current_motor]

    def _set_motor_names(self, names: list[str]):
        old_names, self.motor_names = self.motor_names, list(names)
        self._ensure_gains()
        if self.current_motor != "A" and int(self.current_motor) > len(names):
            self.current_motor = "1"
        self._replace_motor_selector()
        if names != old_names:            # results of another robot no longer apply
            self.tune_records.clear()
            self.last_steps.clear()
            self.sweep_rows = []
            self.plot_panel.step.clear_view()
            self.plot_panel.step_caption.setText("")
            self.plot_panel.show_view("live")
        self.plot_panel.set_motor_names(names)
        self._refresh_editor()

    @Slot(str)
    def _on_motor_changed(self, mid: str):
        self.current_motor = mid
        self._refresh_editor()

    @Slot(str)
    def _on_direction_changed(self, d: str):
        self.current_direction = d
        self._refresh_editor()

    def _refresh_editor(self):
        mid = self.current_motor
        ref = "1" if mid == "A" else mid
        name = "All motors" if mid == "A" else self.motor_names[int(mid) - 1]
        self.gain_editor.set_motor_name(name, all_motors=mid == "A")
        self.gain_editor.set_direction(self.current_direction)
        self.gain_editor.set_gains(self.gains[ref].get(self.current_direction).as_dict())
        self.target_card.set_scope(name)
        self._update_metrics()

    @Slot(str, float)
    def _on_gain_committed(self, param: str, value: float):
        d = self.current_direction
        changed = False
        for mid in self._selected_ids():
            gs = self.gains[mid].get(d)
            if abs(getattr(gs, param) - value) > 1e-12:
                setattr(gs, param, value)
                changed = True
        if not changed:
            return
        motor = ALL_MOTORS if self.current_motor == "A" else int(self.current_motor) - 1
        if self.bridge:
            self.bridge.set_gain(motor, wire_key(param, d), value)
        self._mark_dirty()
        self._update_metrics()

    def _push_gains(self, mid: str, direction: str | None = None):
        if not self.bridge:
            return
        for d in ([direction] if direction else ["F", "R"]):
            gs = self.gains[mid].get(d).as_dict()
            for p in GAIN_PARAMS:
                self.bridge.set_gain(int(mid) - 1, wire_key(p, d), gs[p])

    def _push_all_gains(self):
        for mid in self.gains:
            if int(mid) <= len(self.motor_names):
                self._push_gains(mid)

    def _reset_gains(self):
        d = self.current_direction
        for mid in self._selected_ids():
            self.gains[mid].get(d).update(DEFAULT_GAINS)
            self._push_gains(mid, d)
        self._mark_dirty()
        self._refresh_editor()
        self.notify(f"Gains reset to defaults ({'forward' if d == 'F' else 'reverse'})", 3000)

    def _copy_direction(self):
        src = self.current_direction
        dst = "R" if src == "F" else "F"
        for mid in self._selected_ids():
            self.gains[mid].get(dst).update(self.gains[mid].get(src).as_dict())
            self._push_gains(mid, dst)
        self._mark_dirty()
        self.notify(f"Copied {'forward' if src == 'F' else 'reverse'} gains to "
                    f"{'reverse' if src == 'F' else 'forward'}", 3000)

    def _resend_selected(self):
        if not self.bridge or not self.bridge.is_connected():
            self.notify("Not connected", 3000)
            return
        for mid in self._selected_ids():
            self._push_gains(mid)
        self.notify("Gains sent", 2000)

    def _mark_dirty(self, dirty: bool = True):
        self._gains_dirty = dirty
        self.setWindowTitle("PID Tuner" + (" — unsaved gains" if dirty else ""))

    # ═══ Setpoint / stop ═════════════════════════════════════════════════

    def set_target(self, rpm: float):
        if not self.bridge or not self.bridge.is_connected():
            self.notify("Not connected", 3000)
            return
        lim = self.settings.rpm_limit
        rpm = max(-lim, min(lim, rpm))
        if self.current_motor == "A":
            self.bridge.set_targets_all(rpm)
        else:
            self.bridge.set_target(int(self.current_motor) - 1, rpm)
        if rpm != 0:
            d = "F" if rpm > 0 else "R"
            if d != self.current_direction:
                self.current_direction = d
                self._refresh_editor()
        self._estop_until = 0.0
        self.status.showMessage(f"Target {rpm:+.1f} rpm → {self.target_card.applies_to.text()}", 3000)

    def emergency_stop(self):
        if self.runner and self.runner.is_running():
            self.runner.abort()
        if self.bridge:
            self.bridge.estop()
        self._estop_until = time.monotonic() + 3.0
        self.status.set_safety("ESTOP")
        self.notify("EMERGENCY STOP — all motor targets set to 0", 5000)

    # ═══ Procedures ══════════════════════════════════════════════════════

    def _require_connection(self) -> bool:
        if not self.bridge or not self.bridge.is_connected():
            QMessageBox.information(self, "Not connected",
                                    "Connect to the board first (F5), or enable Connection › Simulation Mode.")
            return False
        if self.runner is not None:          # cleared only once its result was handled
            self.notify("A test is already running", 3000)
            return False
        return True

    def _sample_dt(self) -> float:
        return (self.handshake.sample_dt if self.handshake else None) or self.settings.sample_dt

    def _confirm_spin(self, what: str) -> bool:
        if self.settings.transport == "sim":
            return True
        r = QMessageBox.warning(
            self, f"Confirm {what}",
            f"{what} spins the motors (up to PWM {max(self.settings.autotune.test_pwms)} in both directions).\n\n"
            "Lift the wheels and keep the area clear. Space stops everything.\n\nContinue?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        return r == QMessageBox.StandardButton.Yes

    def start_autotune(self):
        if not self._require_connection() or not self._confirm_spin("Autotune"):
            return
        cfg = replace(self.settings.autotune, sample_dt=self._sample_dt())
        ids = self._selected_ids()
        current = {(m, d): self.gains[m].get(d).as_dict() for m in self.gains for d in "FR"}
        r = AutotuneRunner(self.bridge, self.motor_names, self._sample_dt(), cfg, ids, current)
        names = ", ".join(self.motor_names[int(m) - 1] for m in ids)
        self.log(f"Autotune started: {names} · method {cfg.method}"
                 + (f" (Ms {cfg.Ms_target})" if cfg.method == "Ms-target" else "")
                 + (" · forward + reverse" if cfg.reverse else " · forward only"))
        self._run(r)

    def start_step_test(self):
        if not self._require_connection():
            return
        rpm = abs(self.target_card.value()) or self.settings.autotune.verify_rpm
        r = StepTestRunner(self.bridge, self.motor_names, self._sample_dt(), self.settings.autotune,
                           self._selected_ids(), rpm)
        self.log(f"Step test: 0 → ±{rpm:.0f} rpm on {self.target_card.applies_to.text()}")
        self._run(r)

    def start_speed_sweep(self):
        if not self._require_connection() or not self._confirm_spin("Speed sweep"):
            return
        r = SpeedSweepRunner(self.bridge, self.motor_names, self._sample_dt(), self.settings.autotune,
                             rpm_limit=self.settings.rpm_limit)
        if not r.speeds:
            self.notify("No sweep speeds within the target limit (Settings › Autotune)")
            return
        self.log(f"Speed sweep: {', '.join(f'{s:g}' for s in r.speeds)} rpm, forward and reverse")
        self._run(r)

    def _run(self, runner):
        self.runner = runner
        runner.log.connect(self.log)
        runner.progress.connect(self._on_progress)
        runner.gains_changed.connect(self._on_runner_gains)
        runner.step_recorded.connect(self._on_step_recorded)
        runner.finished.connect(self._on_runner_finished)
        runner.failed.connect(self._on_runner_failed)
        self.tuning_card.set_busy(True, runner.title)
        self.gain_editor.setEnabled(False)
        self.target_card.setEnabled(False)
        self.motor_selector.set_enabled(False)
        self.status.set_safety("BUSY")
        self._set_connected_ui(True)
        runner.start()

    def _end_run(self):
        self.tuning_card.set_busy(False)
        self.gain_editor.setEnabled(True)
        self.target_card.setEnabled(True)
        self.motor_selector.set_enabled(True)
        self._set_connected_ui(bool(self.bridge and self.bridge.is_connected()))
        if time.monotonic() > self._estop_until:
            self.status.set_safety("SAFE")
        self._refresh_editor()

    @Slot(int, str)
    def _on_progress(self, pct: int, text: str):
        self.tuning_card.set_progress(pct, text)
        self.status.showMessage(text)

    @Slot(str, str, dict)
    def _on_runner_gains(self, mid: str, d: str, gains: dict):
        self.gains[mid].get(d).update(gains)
        self._mark_dirty()
        if mid in self._selected_ids() and d == self.current_direction:
            self.gain_editor.set_gains(self.gains[mid if self.current_motor != "A" else "1"].get(d).as_dict())

    @Slot(object)
    def _on_step_recorded(self, rec: StepRecord):
        self.last_steps[(rec.motor, rec.direction)] = rec
        if self.plot_panel.stack.currentIndex() == 1:
            self.plot_panel.show_steps([rec], self._step_caption([rec]))
        self._update_metrics()

    def _step_caption(self, recs: list[StepRecord]) -> str:
        parts = []
        for r in recs:
            m = r.metrics
            rise = f"{m.rise_90_s:.2f} s" if m.rise_90_s is not None else "never"
            parts.append(f"{r.name} {'fwd' if r.direction == 'F' else 'rev'} {r.label}: overshoot "
                         f"{m.overshoot_pct:.1f} %, rise {rise}, settle {m.settle_s:.2f} s, ripple {m.ripple_pp:.1f} rpm")
        return "   ·   ".join(parts[:4])

    @Slot(object)
    def _on_runner_finished(self, result: ProcedureResult):
        if self.sender() is not self.runner:
            return
        kind = result.kind
        self.runner = None
        self._end_run()
        self.notify(result.message, 8000)
        if kind == "autotune":
            for rec in result.records:
                self.tune_records[(rec.motor, rec.direction)] = rec
                if rec.final_step:          # the accepted step, not a later rejected trial
                    self.last_steps[(rec.motor, rec.direction)] = rec.final_step
            sel = self._selected_ids()[0]
            rec = self.tune_records.get((sel, self.current_direction)) or result.records[0]
            if rec.final_step:
                self.plot_panel.show_steps([rec.final_step], self._step_caption([rec.final_step]))
                self.plot_panel.show_view("step")
            if self.settings.auto_save_after_autotune:
                self.save_gains(quiet=True)
            if self.settings.autotune.sweep_after_autotune:
                QTimer.singleShot(300, self.start_speed_sweep)
        elif kind == "step":
            d = self.current_direction
            recs = [s for s in result.steps if s.direction == d] or result.steps
            self.plot_panel.show_steps(recs, self._step_caption(recs))
            self.plot_panel.show_view("step")
        elif kind == "sweep":
            self.sweep_rows = result.sweep
            sweep_dialog(self, result.sweep, self.motor_names).exec()
        self._update_metrics()

    @Slot(str)
    def _on_runner_failed(self, msg: str):
        if self.sender() is not self.runner:
            return
        self.runner = None
        self._end_run()
        self.notify(msg, 10000)

    def _update_metrics(self):
        mid = "1" if self.current_motor == "A" else self.current_motor
        d = self.current_direction
        vals: dict = {}
        self.metrics.set_subject(f"{self.motor_names[int(mid) - 1]} {'forward' if d == 'F' else 'reverse'}"
                                 + ("" if (mid, d) in self.last_steps else " · no step yet"))
        step = self.last_steps.get((mid, d))
        if step:
            m = step.metrics
            vals.update(rise_90=m.rise_90_s, overshoot=m.overshoot_pct, settle=m.settle_s, ripple=m.ripple_pp)
        rec = self.tune_records.get((mid, d))
        if rec:
            g = self.gains[mid].get(d)
            model = rec.model
            try:
                _, pm, _, _ = stability_margins(model.K, model.tau, model.L,
                                                g.Kp, g.Ki, g.Kd, h=self._sample_dt())
                vals["phase_margin"] = pm if math.isfinite(pm) else None
            except Exception:
                pass
        self.metrics.update_metrics(vals)

    # ═══ Gains files ═════════════════════════════════════════════════════

    def _gain_rows(self) -> list[fmt.MotorGainRow]:
        return [fmt.MotorGainRow(str(i + 1), n, self.gains[str(i + 1)].forward.as_dict(),
                                 self.gains[str(i + 1)].reverse.as_dict())
                for i, n in enumerate(self.motor_names)]

    def _robot_name(self) -> str:
        return self.profile.robot_name if self.profile else "Robot"

    def save_gains(self, quiet: bool = False):
        path = self.settings.gains_file
        if not path:
            return self.save_gains_as()
        self._write_gains(path, quiet)

    def save_gains_as(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save gains", self.settings.gains_file, "JSON (*.json)")
        if path:
            self.settings.gains_file = path
            self.settings.save()
            self._write_gains(path)

    def _write_gains(self, path: str, quiet: bool = False):
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_text(fmt.gains_json(self._gain_rows(), {"robot": self._robot_name()}),
                                  encoding="utf-8")
            header = self.settings.gains_header_path() or str(Path(path).with_suffix(".h"))
            Path(header).parent.mkdir(parents=True, exist_ok=True)
            Path(header).write_text(fmt.c_header(self._gain_rows(), self._robot_name()), encoding="utf-8")
            self._mark_dirty(False)
            self.notify(f"Gains saved: {path} and {header}", 5000 if not quiet else 4000)
        except OSError as e:
            QMessageBox.critical(self, "Save failed", str(e))

    def import_gains(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import gains", self.settings.gains_file, "JSON (*.json)")
        if path:
            self._load_gains_file(path, push=True)

    def _load_gains_file(self, path: str, push: bool, quiet: bool = False):
        try:
            data = fmt.parse_gains_json(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            if not quiet:
                QMessageBox.critical(self, "Import failed", f"{path}\n\n{e}")
            return
        n = 0
        for mid, sets in data.items():
            if mid in self.gains:
                self.gains[mid].forward.update(sets["F"])
                self.gains[mid].reverse.update(sets["R"])
                n += 1
                if push:
                    self._push_gains(mid)
        self.settings.gains_file = path
        self._refresh_editor()
        self._mark_dirty(False)
        self.log(f"Loaded gains for {n} motor(s) from {path}")

    def export_gains(self, key: str):
        files = fmt.export_files(key, self._gain_rows(), self._robot_name())
        if len(files) == 1:
            name, text = next(iter(files.items()))
            start = str(Path(self.settings.gains_file).parent / name)
            path, _ = QFileDialog.getSaveFileName(self, "Export gains", start)
            if not path:
                return
            Path(path).write_text(text, encoding="utf-8")
            self.notify(f"Exported {path}")
        else:
            d = QFileDialog.getExistingDirectory(self, "Export gains to folder",
                                                 str(Path(self.settings.gains_file).parent))
            if not d:
                return
            for name, text in files.items():
                (Path(d) / name).write_text(text, encoding="utf-8")
            self.notify(f"Exported {', '.join(files)} to {d}")

    # ═══ Reports / exports ═══════════════════════════════════════════════

    def _build_run_data(self):
        from .export import report as rp
        dt = self._sample_dt()
        prof = rp.ReportProfile()
        if self.profile and self.profile.motors:
            m0 = self.profile.motors[0]
            prof = rp.ReportProfile(self.profile.robot_name, m0.cpr, m0.gear_ratio, m0.driver,
                                    m0.pwm_max, m0.poles, m0.voltage_nom)
        idents, tunes, verifs = [], [], []
        names = {str(i + 1): n for i, n in enumerate(self.motor_names)}
        for (mid, d), rec in sorted(self.tune_records.items()):
            md = rec.model
            name = names.get(mid, mid)
            idents.append(rp.IdentRow(name, d, md.K, md.pwm0, md.tau, md.L, md.fit_rms, md.lin_err_rpm, md.ss_max,
                                      list(rec.levels), list(rec.steady_rpms),
                                      rp.ident_plot(rec.levels, rec.responses, dt, md.K, md.pwm0, md.tau, md.L)))
            g = self.gains[mid].get(d)
            gm, pm, dm, ms = stability_margins(md.K, md.tau, md.L, g.Kp, g.Ki, g.Kd, h=dt)
            tunes.append(rp.TuneRow(name, d, rec.tuning.method if rec.tuning else "manual",
                                    rec.tuning.tau_c if rec.tuning else 0.0, g.Kp, g.Ki, g.Kd, g.FF, g.Offset,
                                    gm, pm, dm, ms))
        for (mid, d), st in sorted(self.last_steps.items()):
            m = st.metrics
            rec = self.tune_records.get((mid, d))
            verifs.append(rp.VerifyRow(
                st.name, d, st.target_rpm, m.rise_90_s, m.overshoot_pct, m.settle_s, m.ripple_pp,
                m.final_rpm, m.steady_error_rpm, st.passed,
                rec.detune_rounds if rec else 0, rec.ff_optimized if rec else False,
                rp.step_plot(st.rpm, st.dt, st.target_rpm, f"{st.name} {'fwd' if d == 'F' else 'rev'} — {st.label}")))
        sweep = [rp.SweepRowData(r.direction, r.speed, r.finals, r.spread, r.worst_miss, r.flagged)
                 for r in self.sweep_rows]
        fw = self.handshake.firmware_version if self.handshake else "unknown"
        return rp.RunData(
            id=datetime.now().strftime("%Y%m%d_%H%M%S"), timestamp=datetime.now(),
            robot_name=self._robot_name(), profile=prof, firmware_version=fw, dashboard_version=__version__,
            operator=self.settings.operator, notes="",
            identifications=idents, tunings=tunes, verifications=verifs, sweep=sweep,
            sweep_motors=list(self.motor_names), gains=self._gain_rows(),
            telemetry_csv=self.plot_panel.live.csv_text())

    def export_report(self):
        if self._report_thread and self._report_thread.is_alive():
            self.notify("A report is already being generated", 3000)
            return
        if not self.tune_records and not self.last_steps:
            r = QMessageBox.question(self, "Export report",
                                     "No autotune or step test results yet. The report will only contain the "
                                     "current gains and telemetry.\n\nExport anyway?")
            if r != QMessageBox.StandardButton.Yes:
                return
        d = QFileDialog.getExistingDirectory(self, "Report folder", self.settings.report_dir or str(Path.home()))
        if not d:
            return
        self.settings.report_dir = d
        run = self._build_run_data()
        self.notify("Generating report (HTML, PDF, ZIP)…", 15000)
        self._report_worker = _ReportWorker()
        self._report_worker.done.connect(self._on_report_done)
        self._report_thread = threading.Thread(target=self._report_worker.run, args=(run, Path(d)), daemon=True)
        self._report_thread.start()

    @Slot(dict, str)
    def _on_report_done(self, files: dict, error: str):
        if error:
            QMessageBox.critical(self, "Report failed", error)
            return
        for k, p in files.items():
            self.log(f"Report {k.upper()}: {p}")
        if "pdf" not in files:
            self.log("PDF skipped: no WeasyPrint/GTK and no Edge/Chrome found")
        self.notify("Report generated", 5000)
        if "html" in files:
            QDesktopServices.openUrl(QUrl.fromLocalFile(files["html"]))

    def export_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export telemetry",
                                              f"telemetry_{time.strftime('%Y%m%d_%H%M%S')}.csv", "CSV (*.csv)")
        if path:
            self.plot_panel.live.export_csv(path)
            self.notify(f"Telemetry exported: {path}", 4000)

    def save_snapshot(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save plot snapshot",
                                              f"pid_plot_{time.strftime('%Y%m%d_%H%M%S')}.png", "PNG (*.png)")
        if path:
            self.plot_panel.current_plot().grab().save(path)
            self.notify(f"Snapshot saved: {path}", 4000)

    def save_log(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save activity log",
                                              f"pid_log_{time.strftime('%Y%m%d_%H%M%S')}.txt", "Text (*.txt)")
        if path:
            Path(path).write_text(self.log_view.toPlainText(), encoding="utf-8")

    # ═══ Profiles ════════════════════════════════════════════════════════

    def load_profile_dialog(self):
        start = str(profiles_dir())
        path, _ = QFileDialog.getOpenFileName(self, "Load motor profile", start, "Profiles (*.yaml *.yml)")
        if path:
            self.load_profile(path)

    def load_profile(self, path: str):
        try:
            prof = ProfileLoader.load(path)
        except Exception as e:
            QMessageBox.critical(self, "Invalid profile", f"{path}\n\n{e}")
            return
        self.apply_profile(prof, path)

    def apply_profile(self, prof: RobotProfile, path: str = ""):
        """Switch to a robot profile; `path` is remembered and loaded again at the next start."""
        self.profile = prof
        self._set_motor_names(prof.motor_names())
        self._replace_motor_selector()           # robot name in the header, even if names did not change
        if not path:                             # set up in the dialog and not saved: keep a private copy
            path = str(_app_data_dir() / "robot_profile.yaml")
            try:
                ProfileLoader.save(prof, path)
            except OSError as e:
                self.log(f"Could not store the robot profile: {e}")
                path = ""
        self.settings.profile_path = path
        self.settings.save()
        self.log(f"Robot: {prof.robot_name} ({'differential' if prof.drive == 'differential' else 'custom'}) — "
                 + ", ".join(f"{i + 1}:{n}" for i, n in enumerate(prof.motor_names())))
        if self.bridge:
            self.connect_device()

    def show_robot_setup(self):
        if self.runner is not None:
            self.notify("Stop the running test first", 3000)
            return
        dlg = RobotSetupDialog(self.profile, self.motor_names, self,
                               str(profiles_dir()),
                               measure_cpr=self._measure_cpr)
        if dlg.exec() == RobotSetupDialog.DialogCode.Accepted and dlg.result_profile():
            self.apply_profile(dlg.result_profile(), dlg.saved_path)

    def _offer_wiring(self):
        if self.runner is not None or QApplication.activeModalWidget() is not None:
            return
        r = QMessageBox.question(self, "Motor wiring",
                                 "The board runs the PID Tuner firmware but does not know your wiring yet.\n\n"
                                 "Set the motor driver and pins now?")
        if r == QMessageBox.StandardButton.Yes:
            self.show_board(TAB_WIRING)

    def _measure_cpr(self, names: list[str], cprs: list[int], parent=None) -> dict[int, int]:
        """Open the encoder CPR dialog; returns {motor index: cpr} (empty if cancelled)."""
        fw = self.settings.fw_ticks_per_rev
        hs = self.handshake
        if hs is not None and getattr(hs, "board", None) is not None and hs.board.configured and hs.cpr:
            fw = float(hs.cpr[0])                       # v2 firmware converts with the CPR it was given
        tr = self.bridge.transport if self.bridge else None
        if isinstance(tr, SimTransport) and tr.motors:   # the simulated board converts with its own constant
            c = tr.motors[0].config
            fw = c.fw_ticks_per_rev or c.cpr
        dlg = EncoderCprDialog(self.bridge, names, cprs, fw,
                               self._sample_dt(), parent or self)
        if dlg.exec() != EncoderCprDialog.DialogCode.Accepted:
            return {}
        v2 = hs is not None and getattr(hs, "board", None) is not None
        if not isinstance(tr, SimTransport) and not v2 and dlg.fw_ticks_per_rev != self.settings.fw_ticks_per_rev:
            self.settings.fw_ticks_per_rev = dlg.fw_ticks_per_rev
            self.settings.save()
        return dlg.result_cprs

    def show_encoder_cpr(self):
        if self.runner is not None:
            self.notify("Stop the running test first", 3000)
            return
        names = list(self.motor_names)
        prof = self.profile or RobotProfile("Robot", motors=[MotorProfile(str(i + 1), n, 748)
                                                              for i, n in enumerate(names)])
        if prof.motor_names() != names:              # names came from the board: follow them
            prof = RobotProfile(prof.robot_name, motors=[MotorProfile(str(i + 1), n, 748)
                                                         for i, n in enumerate(names)],
                                drive=prof.drive)
        result = self._measure_cpr(names, [m.cpr for m in prof.motors])
        if not result:
            return
        motors = [replace(m, cpr=result.get(i, m.cpr)) for i, m in enumerate(prof.motors)]
        new = replace(prof, motors=motors)
        self.log("Encoder CPR: " + ", ".join(f"{names[i]} {c}" for i, c in sorted(result.items())))
        path = self.settings.profile_path
        builtin = profiles_dir().resolve()
        if path and Path(path).resolve().parent == builtin:   # never overwrite the shipped examples
            path = ""
        if path:
            try:
                ProfileLoader.save(new, path)
            except OSError as e:
                self.log(f"Could not update {path}: {e}")
                path = ""
        self.apply_profile(new, path)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() and any(u.toLocalFile().lower().endswith((".yaml", ".yml", ".json"))
                                          for u in e.mimeData().urls()):
            e.acceptProposedAction()

    def dropEvent(self, e):
        for u in e.mimeData().urls():
            p = u.toLocalFile()
            if p.lower().endswith((".yaml", ".yml")):
                self.load_profile(p)
            elif p.lower().endswith(".json"):
                self._load_gains_file(p, push=True)

    # ═══ Board: firmware upload and wiring ═══════════════════════════════

    def show_board(self, tab: int = TAB_UPLOAD):
        if self.runner is not None and self.runner.is_running():
            self.notify("Stop the running test first", 3000)
            return
        if self.settings.transport == "sim" and tab == TAB_WIRING:
            self.notify("Simulation mode: switch to the serial connection to configure a board", 6000)
        BoardDialog(self, tab).exec()
        self.settings.save()

    def store_profile(self, prof: RobotProfile):
        """Keep `prof` (with board and wiring) as the current robot without reconnecting."""
        path = self.settings.profile_path
        if not path or Path(path).resolve().parent == profiles_dir().resolve():   # never overwrite the examples
            path = str(_app_data_dir() / "robot_profile.yaml")
        try:
            ProfileLoader.save(prof, path)
        except OSError as e:
            self.log(f"Could not store the robot profile: {e}")
            path = ""
        self.profile = prof
        if prof.motor_names() != self.motor_names:
            self._set_motor_names(prof.motor_names())
        self._replace_motor_selector()
        self.settings.profile_path = path
        self.settings.save()

    # ═══ Dialogs ═════════════════════════════════════════════════════════

    def show_settings(self, tab: int = 0):
        before = (self.settings.transport, self.settings.serial_port, self.settings.baud_rate,
                  self.settings.sim_speed, self.settings.sample_dt)
        theme_before = self.settings.theme
        dlg = SettingsDialog(self.settings, self, tab)
        if dlg.exec() != SettingsDialog.DialogCode.Accepted:
            return
        self.settings.save()
        self.act_sim.setChecked(self.settings.transport == "sim")
        self.target_card.set_limit(self.settings.rpm_limit)
        self.metrics.set_limits(self.settings.autotune.max_overshoot_pct, self.settings.autotune.ripple_max_rpm)
        self._update_method_label()
        self._update_metrics()
        if self.settings.theme != theme_before:
            self._apply_theme(self.settings.theme)
        after = (self.settings.transport, self.settings.serial_port, self.settings.baud_rate,
                 self.settings.sim_speed, self.settings.sample_dt)
        if after != before:
            self.connect_device()

    def _update_method_label(self):
        a = self.settings.autotune
        method = {"Ms-target": f"Ms-target {a.Ms_target:g}", "SIMC-common": "SIMC shared τc"}.get(a.method, a.method)
        self.tuning_card.method_label.setText(
            f"Method {method}, test PWM {'/'.join(str(p) for p in a.test_pwms)}, "
            f"{'fwd + rev' if a.reverse else 'fwd only'}, verify at {a.verify_rpm:g} rpm")

    def show_palette(self):
        acts = [a for a in self.actions() if isinstance(a, QAction)] + list(self.theme_actions.values())
        pal = CommandPalette(acts, self)
        geo = self.geometry()
        pal.adjustSize()
        pal.move(geo.center().x() - pal.width() // 2, geo.top() + 90)
        pal.exec()

    def show_shortcuts(self):
        rows = [("Space / Esc", "Emergency stop (also aborts a running test)"),
                ("Ctrl+T", "Autotune"), ("Ctrl+R", "Step test"), ("Ctrl+Shift+R", "Speed sweep"),
                ("Enter (in setpoint)", "Apply target speed"),
                ("Ctrl+S", "Save gains (JSON + C header)"), ("Ctrl+O", "Import gains"),
                ("Ctrl+E", "Export report"), ("Ctrl+L", "Load robot profile"),
                ("Ctrl+Shift+L", "Robot setup (motors, names, channel order)"),
                ("Ctrl+Shift+E", "Encoder CPR: measure by hand or from datasheet"),
                ("F5", "Connect / reconnect"), ("Ctrl+,", "Settings"),
                ("Ctrl+U", "Upload firmware to the board"), ("Ctrl+Shift+W", "Motor wiring (driver, pins)"),
                ("P", "Pause / resume live plot"), ("F / Home / Ctrl+0 / double-click", "Fit graph: jump back to the traces after zooming / panning"),
                ("Ctrl+1 / Ctrl+2", "Live / step response view"), ("Ctrl+J", "Show / hide activity log"),
                ("Ctrl+Shift+S", "Save plot snapshot"), ("Ctrl+K", "Command palette"), ("F1", "This list")]
        shortcuts_dialog(self, rows).exec()

    def show_about(self):
        QMessageBox.about(self, "About PID Tuner",
                          f"<b>PID Tuner {__version__}</b><br>Motor PID tuning dashboard<br><br>"
                          "FOPDT identification · SIMC / Ms-target tuning · closed-loop verification<br>"
                          "PySide6 + pyqtgraph · MIT licence")

    # ═══ Theme ═══════════════════════════════════════════════════════════

    def _apply_theme(self, key: str):
        self.settings.theme = key
        if key in self.theme_actions:
            self.theme_actions[key].setChecked(True)
        apply_theme(QApplication.instance(), ThemeMode(key))
        self.plot_panel.refresh_theme()
        self.metrics.refresh_theme()
        self._replace_motor_selector()
        self.settings.save()

    # ═══ Window state ════════════════════════════════════════════════════

    def _restore_window(self):
        qs = open_settings()
        geo = qs.value("window/geometry")
        if geo is not None and self.restoreGeometry(geo):
            pass
        else:
            scr = QGuiApplication.primaryScreen().availableGeometry()
            w, h = min(1480, int(scr.width() * 0.92)), min(920, int(scr.height() * 0.9))
            self.resize(w, h)
            self.move(scr.center().x() - w // 2, scr.center().y() - h // 2)
        sizes = qs.value("window/split")
        if sizes:
            try:
                self.right_split.setSizes([int(x) for x in sizes])
            except (TypeError, ValueError):
                pass
        self.setMinimumSize(980, 620)

    def closeEvent(self, event):
        if self.runner and self.runner.is_running():
            r = QMessageBox.question(self, "Test running", "A test is running. Stop the motors and quit?")
            if r != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.runner.abort()
        if self._gains_dirty:
            r = QMessageBox.question(
                self, "Unsaved gains", f"Save the current gains to {self.settings.gains_file}?",
                QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard
                | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Save)
            if r == QMessageBox.StandardButton.Cancel:
                event.ignore()
                return
            if r == QMessageBox.StandardButton.Save:
                self.save_gains(quiet=True)
        if self.bridge:
            self.bridge.estop()
        self.disconnect_device(quiet=True)
        qs = open_settings()
        qs.setValue("window/geometry", self.saveGeometry())
        qs.setValue("window/split", self.right_split.sizes())
        self.settings.save()
        event.accept()


def _app_data_dir() -> Path:
    import os
    from PySide6.QtCore import QStandardPaths
    from .config import SETTINGS_ENV
    from .paths import data_dir, is_portable
    if is_portable() and not os.environ.get(SETTINGS_ENV):
        return data_dir()
    if os.environ.get(SETTINGS_ENV):                 # keep everything next to the override settings file
        d = Path(os.environ[SETTINGS_ENV]).resolve().parent
        d.mkdir(parents=True, exist_ok=True)
        return d
    loc = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
    d = Path(loc) if loc else Path.home() / ".pid_tuner"
    d.mkdir(parents=True, exist_ok=True)
    return d

"""
PID Tuner — Plot Widgets

Plots are styled as engineering figures (MATLAB / scope style): white
background, closed axis box with inward ticks, light grid, plain axis labels
with units in parentheses, a boxed legend inside the axes (click an entry to
hide that trace), thin traces in the MATLAB colour order.

    WaveformPlot      live rpm of every motor + target, hover crosshair, pause, CSV
    StepResponsePlot  measured closed-loop step(s) with sample markers, target,
                      tolerance band and stepinfo-style annotations; or an
                      identification record (open-loop steps + FOPDT model)
    PlotPanel         panel with a tool strip (view, window, pause, export) and both plots
    MetricsStrip      step response characteristics with limits
"""

from __future__ import annotations

import csv
import math
from collections import deque

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont, QImage
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from motor_tuner.styles.theme import SPACING, css_to_qcolor, current_theme, get_series_color
from motor_tuner.widgets.sidebar import Card, Segmented, repolish, set_role

MAX_POINTS = 12000          # per series (10 min at 20 Hz)

pg.setConfigOptions(antialias=True)


# ─── Figure styling ──────────────────────────────────────────────────────

def _pen(color: str, width: float = 1.3, style: Qt.PenStyle = Qt.PenStyle.SolidLine):
    p = pg.mkPen(css_to_qcolor(color), width=width)
    p.setCosmetic(True)
    p.setStyle(style)
    return p


def _font(size: float = 8.0, bold: bool = False) -> QFont:
    f = QFont(current_theme()["font_ui"])
    f.setPointSizeF(size)
    f.setBold(bold)
    return f


def _fig() -> dict:
    """Plot colours of the current theme."""
    s = current_theme()["surface"]
    return {"bg": s["plot_bg"], "axis": s["plot_axis"], "text": s["plot_text"],
            "grid_alpha": s["plot_grid_alpha"], "muted": s["ink_muted"]}


def style_figure(pw: pg.PlotWidget, title: str = "", y_label: str = "Speed (rpm)",
                 x_label: str = "Time (s)"):
    """Boxed axes, inward ticks, light grid, plain labels. Safe to call again after a theme change."""
    f = _fig()
    pi = pw.getPlotItem()
    pw.setBackground(css_to_qcolor(f["bg"]))
    grid = int(255 * f["grid_alpha"] * (2.2 if current_theme()["is_dark"] else 1))
    for name in ("left", "bottom", "top", "right"):
        pi.showAxis(name)
        ax = pi.getAxis(name)
        ax.setPen(_pen(f["axis"], 1))
        ax.setTextPen(_pen(f["text"], 1))
        ax.setTickFont(_font(8))
        ax.enableAutoSIPrefix(False)
        outer = name in ("top", "right")
        ax.setStyle(tickLength=-5, showValues=not outer, tickTextOffset=4)
        ax.setGrid(False if outer else grid)
    pi.getAxis("left").setWidth(46)
    pi.getAxis("right").setWidth(6)
    pi.getAxis("top").setHeight(6)
    label_style = {"color": f["text"], "font-size": "8.5pt"}
    pi.setLabel("left", y_label, **label_style)
    pi.setLabel("bottom", x_label, **label_style)
    set_title(pw, title)
    pi.getViewBox().setBorder(None)
    pi.layout.setContentsMargins(2, 2, 10, 2)


def set_title(pw: pg.PlotWidget, title: str):
    pi = pw.getPlotItem()
    pi.setTitle(title or None, color=_fig()["text"], size="9pt", bold=True)
    pw._figure_title = title


def style_legend(legend: pg.LegendItem):
    f = _fig()
    legend.setBrush(pg.mkBrush(css_to_qcolor(f["bg"])))
    legend.setPen(_pen(f["axis"], 1))
    legend.setLabelTextColor(css_to_qcolor(f["text"]))
    legend.setLabelTextSize("8pt")


def _add_legend(pw: pg.PlotWidget) -> pg.LegendItem:
    lg = pw.getPlotItem().addLegend(offset=(-8, 8), verSpacing=-6, horSpacing=8)
    style_legend(lg)
    return lg


# ─── Live waveform ───────────────────────────────────────────────────────

class WaveformPlot(pg.PlotWidget):
    """Real-time rpm plot. Call append_frame() per telemetry frame, update_curves() at ~20 Hz."""

    TITLE = "Measured speed"

    def __init__(self, motor_names: list[str], parent: QWidget | None = None):
        super().__init__(parent)
        self.setMinimumHeight(220)
        self.motor_names = list(motor_names)
        self._paused = False
        self._follow = True
        self._x_window = 20.0
        self._t = deque(maxlen=MAX_POINTS)
        self._y: dict[str, deque] = {}
        self.curves: dict[str, pg.PlotDataItem] = {}
        self.visible: dict[str, bool] = {}
        self._dirty = False

        pi = self.getPlotItem()
        pi.setMenuEnabled(False)
        pi.hideButtons()
        pi.setClipToView(True)
        pi.setDownsampling(auto=True, mode="peak")
        self.setMouseEnabled(x=True, y=True)
        style_figure(self, self.TITLE)
        self.legend = _add_legend(self)
        self.setToolTip("Drag to pan · wheel to zoom · double-click, F or Home to fit the graph · "
                        "click a legend entry to hide / show that trace")
        self._build_series()

        self._readout = pg.TextItem(anchor=(0, 0))
        self._readout.setZValue(1000)
        self._readout.hide()
        self.addItem(self._readout, ignoreBounds=True)
        self._vline = pg.InfiniteLine(angle=90, movable=False)
        self._vline.setZValue(900)
        self._vline.hide()
        self.addItem(self._vline, ignoreBounds=True)
        self.scene().sigMouseMoved.connect(self._on_mouse_move)
        self.getViewBox().sigRangeChangedManually.connect(self._on_manual_range)
        self.setYRange(-10, 40)
        self.refresh_theme()

    # ── series
    def series_color(self, name: str) -> str:
        t = current_theme()
        if name == "Target":
            return t["surface"]["plot_axis"]
        return get_series_color(self.motor_names.index(name), t)

    def _build_series(self):
        for c in self.curves.values():
            self.removeItem(c)
        self.curves.clear()
        self._y = {n: deque(maxlen=MAX_POINTS) for n in ["Target"] + self.motor_names}
        self._t.clear()
        for name in ["Target"] + self.motor_names:
            c = self.plot(name=name)
            c.setZValue(10 if name == "Target" else 20)
            c.setVisible(self.visible.get(name, True))
            c.visibleChanged.connect(lambda n=name, c=c: self._on_visibility(n, c))
            self.curves[name] = c
        self._apply_pens()
        self.setYRange(-10, 40)

    def _on_visibility(self, name: str, curve):
        self.visible[name] = curve.isVisible()
        self._dirty = True
        if not self._paused:
            self.update_curves()

    def _apply_pens(self):
        for name, c in self.curves.items():
            if name == "Target":
                c.setPen(_pen(self.series_color(name), 1.0, Qt.PenStyle.DashLine))
            else:
                c.setPen(_pen(self.series_color(name), 1.3))

    def set_motor_names(self, names: list[str]):
        self.motor_names = list(names)
        self._build_series()

    def refresh_theme(self):
        style_figure(self, self.TITLE + (" (paused)" if self._paused else ""))
        style_legend(self.legend)
        self._apply_pens()
        f = _fig()
        self._vline.setPen(_pen(f["muted"], 1, Qt.PenStyle.DashLine))
        self._readout.fill = pg.mkBrush(css_to_qcolor(f["bg"]))
        self._readout.border = _pen(f["axis"], 1)

    # ── data
    def append_frame(self, t: float, rpm: list[float], target: float | None):
        self._t.append(t)
        for i, name in enumerate(self.motor_names):
            self._y[name].append(rpm[i] if i < len(rpm) else math.nan)
        self._y["Target"].append(target if target is not None else math.nan)
        self._dirty = True

    def clear_data(self):
        self._t.clear()
        for d in self._y.values():
            d.clear()
        for c in self.curves.values():
            c.clear()
        self.setYRange(-10, 40)

    def update_curves(self):
        if self._paused or not self._dirty or not self._t:
            return
        self._dirty = False
        t = np.fromiter(self._t, float, len(self._t))
        for name, c in self.curves.items():
            if c.isVisible():
                c.setData(t, np.fromiter(self._y[name], float, len(self._y[name])), connect="finite")
        if self._follow:
            self._fit(t)

    def _fit(self, t: np.ndarray, force_y: bool = False):
        t1 = t[-1]
        t0 = max(t[0], t1 - self._x_window) if self._x_window > 0 else t[0]
        self.setXRange(t0, max(t1, t0 + 1.0), padding=0.01)
        self._autoscale_y(t, t0, force_y)

    def _autoscale_y(self, t: np.ndarray, t0: float, force: bool = False):
        i0 = int(np.searchsorted(t, t0))
        vals = []
        for name, c in self.curves.items():
            if c.isVisible():
                arr = np.fromiter(self._y[name], float, len(self._y[name]))[i0:]
                arr = arr[np.isfinite(arr)]
                if arr.size:
                    vals += [arr.min(), arr.max()]
        if vals:
            lo, hi = min(min(vals), 0.0), max(max(vals), 0.0)
            if hi - lo < 20.0:                       # keep at least ±10 rpm of context around idle
                lo, hi = min(lo, -10.0 if lo < 0 else -2.0), max(hi, lo + 20.0)
            span = hi - lo
            vr = self.viewRange()[1]
            want_lo, want_hi = lo - 0.1 * span, hi + 0.1 * span
            # only rescale when data leaves the view or the view is far too large (avoids jitter)
            if force or want_lo < vr[0] or want_hi > vr[1] or (vr[1] - vr[0]) > 2.5 * (want_hi - want_lo):
                self.setYRange(want_lo, want_hi, padding=0)

    def _on_manual_range(self, *_):
        self._follow = False

    def follow_live(self):
        self._follow = True
        self._dirty = True
        self.update_curves()

    def fit_view(self):
        """Bring the traces back into view after panning / zooming (works while paused too)."""
        self._follow = True
        if not self._t:
            self.setYRange(-10, 40)
            return
        t = np.fromiter(self._t, float, len(self._t))
        self._fit(t, force_y=True)
        self._dirty = True
        self.update_curves()

    def auto_range(self):
        self.fit_view()

    def set_x_window(self, seconds: float):
        self._x_window = seconds
        self.follow_live()

    def set_paused(self, paused: bool):
        self._paused = paused
        set_title(self, self.TITLE + (" (paused)" if paused else ""))
        if not paused:
            self._dirty = True
            self.update_curves()

    def is_paused(self) -> bool:
        return self._paused

    def toggle_series(self, name: str, visible: bool):
        if name in self.curves:
            self.curves[name].setVisible(visible)

    # ── hover crosshair
    def _on_mouse_move(self, pos):
        vb = self.getViewBox()
        if not self._t or not vb.sceneBoundingRect().contains(pos):
            self._readout.hide()
            self._vline.hide()
            return
        p = vb.mapSceneToView(pos)
        t = np.fromiter(self._t, float, len(self._t))
        i = int(np.clip(np.searchsorted(t, p.x()), 0, len(t) - 1))
        if i > 0 and abs(t[i - 1] - p.x()) < abs(t[i] - p.x()):
            i -= 1
        f = _fig()
        lines = [f"t = {t[i]:.2f} s"]
        for name, c in self.curves.items():
            if c.isVisible():
                v = self._y[name][i]
                if math.isfinite(v):
                    lines.append(f"<span style='color:{self.series_color(name)}'>━</span> "
                                 f"{name}&nbsp;&nbsp;{v:.1f}")
        self._readout.setHtml(f"<div style='color:{f['text']}; font-size:8pt'>" + "<br>".join(lines) + "</div>")
        (x0, x1), (y0, y1) = vb.viewRange()
        right = p.x() > x0 + 0.6 * (x1 - x0)
        self._readout.setAnchor((1.05, 1) if right else (-0.05, 1))
        self._readout.setPos(t[i], y0 + 0.03 * (y1 - y0))
        self._vline.setPos(t[i])
        self._readout.show()
        self._vline.show()

    def leaveEvent(self, ev):
        self._readout.hide()
        self._vline.hide()
        super().leaveEvent(ev)

    def mouseDoubleClickEvent(self, ev):
        self.fit_view()
        super().mouseDoubleClickEvent(ev)

    # ── export
    def snapshot(self) -> QImage:
        return self.grab().toImage()

    def export_csv(self, path: str):
        names = ["Target"] + self.motor_names
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["time_s"] + [f"{n}_rpm" for n in names])
            cols = [list(self._y[n]) for n in names]
            for k, t in enumerate(self._t):
                w.writerow([f"{t:.4f}"] + [("" if not math.isfinite(c[k]) else f"{c[k]:.3f}") for c in cols])

    def csv_text(self, max_rows: int = 20000) -> str:
        names = ["Target"] + self.motor_names
        rows = ["time_s," + ",".join(f"{n}_rpm" for n in names)]
        cols = [list(self._y[n]) for n in names]
        ts = list(self._t)[-max_rows:]
        off = len(self._t) - len(ts)
        for k, t in enumerate(ts):
            rows.append(f"{t:.4f}," + ",".join("" if not math.isfinite(c[off + k]) else f"{c[off + k]:.3f}"
                                               for c in cols))
        return "\n".join(rows) + "\n"


# ─── Step response / identification view ─────────────────────────────────

class StepResponsePlot(pg.PlotWidget):
    """Static figure of the last test: closed-loop steps or an identification record."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMinimumHeight(220)
        pi = self.getPlotItem()
        pi.setMenuEnabled(False)
        pi.hideButtons()
        style_figure(self, "Step response")
        self._legend = _add_legend(self)
        self.setToolTip("Drag to pan · wheel to zoom · double-click, F or Home to fit the graph")
        self._home: tuple | None = None
        self._content = None
        self._empty = pg.TextItem("No step response yet.\nRun a step test or autotune.", anchor=(0.5, 0.5))
        self.clear_view()

    def refresh_theme(self):
        if self._content:
            kind, args = self._content
            getattr(self, kind)(*args)
        else:
            self.clear_view()

    def _reset(self):
        self.clear()
        self._legend.clear()

    def clear_view(self):
        """Back to the empty state."""
        self._content = None
        self._reset()
        style_figure(self, "Step response")
        style_legend(self._legend)
        self._empty.setColor(css_to_qcolor(_fig()["muted"]))
        self._empty.setPos(1.25, 15)
        self.addItem(self._empty)
        self.setXRange(0, 2.5)
        self.setYRange(0, 30)
        self._remember_home()

    def _remember_home(self):
        self._home = tuple(tuple(r) for r in self.viewRange())

    def fit_view(self):
        """Return to the framing the figure was drawn with."""
        if self._home:
            (x0, x1), (y0, y1) = self._home
            self.setXRange(x0, x1, padding=0)
            self.setYRange(y0, y1, padding=0)
        else:
            self.autoRange(padding=0.05)

    def mouseDoubleClickEvent(self, ev):
        self.fit_view()
        super().mouseDoubleClickEvent(ev)

    def _text(self, html: str, x: float, y: float, anchor=(0, 1), boxed: bool = True):
        f = _fig()
        item = pg.TextItem(html=f"<div style='color:{f['text']}; font-size:8pt'>{html}</div>", anchor=anchor,
                           border=_pen(f["axis"], 0.8) if boxed else None,
                           fill=pg.mkBrush(css_to_qcolor(f["bg"])) if boxed else None)
        item.setPos(x, y)
        item.setZValue(50)
        self.addItem(item, ignoreBounds=True)
        return item

    def show_steps(self, records: list, colors: dict[str, str] | None = None, title: str = ""):
        """records: StepRecord list (same direction preferred)."""
        if not records:
            return
        self._content = ("show_steps", (records, colors, title))
        self._reset()
        t = current_theme()
        f = _fig()
        r0 = records[0]
        target = r0.target_rpm
        dur = max(len(r.rpm) * r.dt for r in records)
        band = max(0.05 * target, 1.3)

        # target (zero-order step at t = 0) and tolerance band
        self.plot([-0.05 * dur, 0, 0, dur], [0, 0, target, target],
                  pen=_pen(f["axis"], 1.0, Qt.PenStyle.DashLine), name="Target")
        dot = _pen(f["muted"], 1.0, Qt.PenStyle.DotLine)
        for yb in (target - band, target + band):
            self.plot([0, dur], [yb, yb], pen=dot)
        self._text(f"±{band:.1f} rpm band", dur, target - band, anchor=(1.0, 0.0), boxed=False)

        # measured responses: line through the 20 Hz samples, with sample markers
        for k, r in enumerate(records):
            color = (colors or {}).get(r.name) or get_series_color(k, t)
            xs = np.r_[0.0, np.arange(1, len(r.rpm) + 1) * r.dt]
            ys = np.r_[0.0, r.rpm]
            label = f"{r.name} measured" if len(records) == 1 else r.name
            self.plot(xs, ys, pen=_pen(color, 1.3), name=label, symbol="o", symbolSize=3.5,
                      symbolBrush=css_to_qcolor(color), symbolPen=None)

        direction = "forward" if r0.direction == "F" else "reverse"
        names = r0.name if len(records) == 1 else ", ".join(r.name for r in records[:6])
        style_figure(self, title or f"Closed-loop step response: {names}, {direction}, 0 → {target:.0f} rpm",
                     x_label="Time since step (s)")
        style_legend(self._legend)
        if len(records) == 1:
            self._annotate(r0, target)
        ys_all = np.concatenate([np.asarray(r.rpm, float) for r in records] + [np.array([0.0, target + band])])
        self.setXRange(-0.05 * dur, dur, padding=0.02)
        self.setYRange(min(0.0, ys_all.min()), ys_all.max(), padding=0.08)
        self._remember_home()

    def _annotate(self, r, target: float):
        """stepinfo-style markers for rise time, peak and settling time.

        The values are the step metrics (computed on a 3-sample average to reject encoder
        quantisation); markers sit on the plotted trace at the metric's time.
        """
        f = _fig()
        m = r.metrics
        y = np.asarray(r.rpm, float)
        xs = np.arange(1, len(y) + 1) * r.dt
        x_all, y_all = np.r_[0.0, xs], np.r_[0.0, y]
        on_trace = lambda x: float(np.interp(x, x_all, y_all))  # noqa: E731
        drop = _pen(f["muted"], 1.0, Qt.PenStyle.DotLine)
        mk = dict(symbol="o", symbolSize=7, symbolPen=_pen(f["axis"], 1.2),
                  symbolBrush=pg.mkBrush(css_to_qcolor(f["bg"])))
        if m.rise_90_s is not None:
            xr = m.rise_90_s
            self.plot([xr, xr], [0, on_trace(xr)], pen=drop)
            self.plot([xr], [on_trace(xr)], pen=None, **mk)
            self._text(f"Rise time<br><b>{xr:.2f} s</b>", xr, 0.42 * target, anchor=(-0.1, 0.5))
        if m.overshoot_pct > 0.5:
            k = int(np.argmax(np.convolve(np.pad(y, 1, mode="edge"), np.ones(3) / 3, mode="valid")))
            self.plot([xs[k]], [y[k]], pen=None, **mk)
            self._text(f"Overshoot <b>{m.overshoot_pct:.1f} %</b><br>at {xs[k]:.2f} s", xs[k], y[k],
                       anchor=(-0.1, 0.0))
        if m.settle_s is not None and 0 < m.settle_s < xs[-1]:
            xsel = m.settle_s
            self.plot([xsel, xsel], [0, on_trace(xsel)], pen=drop)
            self.plot([xsel], [on_trace(xsel)], pen=None, **mk)
            self._text(f"Settling time<br><b>{xsel:.2f} s</b>", xsel, 0.14 * target, anchor=(-0.1, 0.5))

    def show_identification(self, rec, color: str | None = None):
        """rec: MotorTuneRecord — open-loop steps (measured, solid) and FOPDT model (dashed)."""
        self._content = ("show_identification", (rec, color))
        self._reset()
        t = current_theme()
        f = _fig()
        m = rec.model
        order = sorted(range(len(rec.levels)), key=lambda i: rec.levels[i])
        dt = rec.verifications[0].dt if rec.verifications else 0.05
        for k, i in enumerate(order):
            y = np.asarray(rec.responses[i], float)
            xs = np.arange(1, len(y) + 1) * dt
            c = get_series_color(k, t)
            self.plot(xs, y, pen=_pen(c, 1.3), name=f"{rec.levels[i]} PWM", symbol="o", symbolSize=3,
                      symbolBrush=css_to_qcolor(c), symbolPen=None)
            ss = m.K * max(0.0, rec.levels[i] - m.pwm0)
            model = np.where(xs > m.L, ss * (1 - np.exp(-(xs - m.L) / m.tau)), 0.0)
            self.plot(xs, model, pen=_pen(c, 1.0, Qt.PenStyle.DashLine))
        self.plot([], [], pen=_pen(f["axis"], 1.0, Qt.PenStyle.DashLine), name="FOPDT model")
        d = "forward" if rec.direction == "F" else "reverse"
        style_figure(self, f"Open-loop identification: {rec.name} {d}  (K = {m.K:.3f} rpm/PWM, "
                           f"τ = {m.tau:.3f} s, L = {m.L:.3f} s)", x_label="Time since step (s)")
        style_legend(self._legend)
        self.autoRange(padding=0.05)
        self._remember_home()


# ─── Plot panel ──────────────────────────────────────────────────────────

class PlotPanel(Card):
    """Tool strip (view switch, time span, pause, export) above the live / step figures."""

    pause_toggled = Signal(bool)
    snapshot_requested = Signal()
    export_csv_requested = Signal()

    WINDOWS = [("5 s", 5), ("10 s", 10), ("20 s", 20), ("30 s", 30), ("60 s", 60), ("All", 0)]

    def __init__(self, motor_names: list[str], parent: QWidget | None = None):
        super().__init__("", parent, body_margins=False)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.title_label.hide()
        self.header.takeAt(self.header.count() - 1)        # drop the default stretch
        self.header.setContentsMargins(4, 3, 4, 3)

        self.view = Segmented([("live", "Live"), ("step", "Step response")])
        self.header.addWidget(self.view)
        self.header.addStretch(1)
        self.window_label = set_role(QLabel("Time span"), "caption")
        self.header.addWidget(self.window_label)
        self.window_combo = QComboBox()
        for text, _ in self.WINDOWS:
            self.window_combo.addItem(text)
        self.window_combo.setCurrentIndex(2)
        self.window_combo.setToolTip("Visible time span of the live plot")
        self.header.addWidget(self.window_combo)
        self.header.addSpacing(6)
        self.fit_btn = QPushButton("Fit graph")
        self.fit_btn.setToolTip("Zoom / pan back to the traces (F, Home or double-click the plot)")
        self.fit_btn.clicked.connect(self.fit_view)
        self.pause_btn = QPushButton("Pause")
        self.pause_btn.setCheckable(True)
        self.pause_btn.setToolTip("Freeze the live plot (P). Data keeps being recorded.")
        self.pause_btn.toggled.connect(self._on_pause)
        self.snap_btn = QPushButton("Save image…")
        self.snap_btn.setToolTip("Save the current figure as PNG (Ctrl+Shift+S)")
        self.snap_btn.clicked.connect(self.snapshot_requested.emit)
        self.csv_btn = QPushButton("Export CSV…")
        self.csv_btn.setToolTip("Export recorded telemetry as CSV")
        self.csv_btn.clicked.connect(self.export_csv_requested.emit)
        for b in (self.fit_btn, self.pause_btn, self.snap_btn, self.csv_btn):
            b.setProperty("variant", "ghost")
            self.header.addWidget(b)

        self.stack = QStackedWidget()
        self.live = WaveformPlot(motor_names)
        self.step = StepResponsePlot()
        self.stack.addWidget(self.live)
        self.stack.addWidget(self.step)
        self.body.addWidget(self.stack, 1)
        self.step_caption = set_role(QLabel(""), "caption")
        self.step_caption.setContentsMargins(8, 2, 8, 4)
        self.step_caption.hide()
        self.body.addWidget(self.step_caption)

        self.view.changed.connect(self._on_view)
        self.window_combo.currentIndexChanged.connect(
            lambda i: self.live.set_x_window(self.WINDOWS[i][1]))

    def set_motor_names(self, names: list[str]):
        self.live.set_motor_names(names)

    def refresh_theme(self):
        self.live.refresh_theme()
        self.step.refresh_theme()

    def _on_pause(self, paused: bool):
        self.pause_btn.setText("Resume" if paused else "Pause")
        self.live.set_paused(paused)
        self.pause_toggled.emit(paused)

    def toggle_pause(self):
        self.pause_btn.toggle()

    def _on_view(self, key: str):
        live = key == "live"
        self.stack.setCurrentIndex(0 if live else 1)
        for w in (self.window_label, self.window_combo, self.pause_btn, self.csv_btn):
            w.setVisible(live)
        self.step_caption.setVisible(not live and bool(self.step_caption.text()))

    def show_view(self, key: str):
        self.view.set_value(key, emit=True)

    def show_steps(self, records: list, caption: str = ""):
        colors = {n: self.live.series_color(n) for n in self.live.motor_names}
        self.step.show_steps(records, colors)
        self.step_caption.setText(caption)
        self.step_caption.setVisible(self.stack.currentIndex() == 1 and bool(caption))

    def show_identification(self, rec, caption: str = ""):
        self.step.show_identification(rec)
        self.step_caption.setText(caption)
        self.step_caption.setVisible(self.stack.currentIndex() == 1 and bool(caption))

    def fit_view(self):
        """Bring the visible figure's traces back into view."""
        self.current_plot().fit_view()

    def current_plot(self) -> pg.PlotWidget:
        return self.live if self.stack.currentIndex() == 0 else self.step


# ─── Step response characteristics ───────────────────────────────────────

class MetricCell(QWidget):
    """One measurement: name, value + unit, and the limit it is judged against."""

    def __init__(self, label: str, unit: str, tip: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setToolTip(tip)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(SPACING["md"], 6, SPACING["md"], 6)
        lay.setSpacing(1)
        name = set_role(QLabel(label), "caption")
        name.setMinimumWidth(10)
        lay.addWidget(name)
        row = QHBoxLayout()
        row.setSpacing(4)
        self.value = set_role(QLabel("—"), "kpi")
        row.addWidget(self.value)
        self.unit = set_role(QLabel(unit), "unit")
        row.addWidget(self.unit, 0, Qt.AlignmentFlag.AlignBottom)
        row.addStretch(1)
        lay.addLayout(row)
        self.spec = set_role(QLabel(""), "spec")
        self.spec.setMinimumWidth(10)
        lay.addWidget(self.spec)

    def set(self, value: float | None, state: str | None, fmt: str, spec: str):
        if value is None or (isinstance(value, float) and not math.isfinite(value)):
            self.value.setText("—")
            self.spec.setText(spec)
            self.spec.setProperty("state", "")
            self.value.setProperty("state", "")
        else:
            self.value.setText(fmt.format(value))
            mark = {"ok": "✓", "warn": "!", "fail": "✗"}.get(state, "")
            self.spec.setText(f"{mark} {spec}".strip())
            self.spec.setProperty("state", state or "")
            self.value.setProperty("state", "fail" if state == "fail" else "")
        repolish(self.spec)
        repolish(self.value)


class MetricsStrip(Card):
    """Characteristics of the latest closed-loop step of the selected motor and direction."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__("Step response characteristics", parent, body_margins=False)
        self.subject = set_role(QLabel("no data"), "muted")
        self.add_header_widget(self.subject)
        self.header.setContentsMargins(SPACING["md"], 2, SPACING["md"], 2)
        self.limits = {"overshoot": 5.0, "ripple": 3.5}
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.cells: dict[str, MetricCell] = {}
        spec = [
            ("rise_90", "Rise time (90 %)", "s", "Time from the step until the speed first reaches 90 % of target "
                                                 "(3-sample average, rejects encoder quantisation)"),
            ("overshoot", "Overshoot", "%", "Peak above the target, on a 3-sample average "
                                         "(rejects encoder quantisation)"),
            ("settle", "Settling time", "s", "Time from which the speed stays within ±5 % (min 1.3 rpm) of target"),
            ("ripple", "Ripple (p-p)", "rpm", "Peak-to-peak speed in the last 30 % of the step "
                                             "(1 encoder count ≈ 1.6 rpm at 748 CPR / 50 ms)"),
            ("phase_margin", "Phase margin", "°", "Predicted from the identified model and the current gains"),
        ]
        for i, (key, label, unit, tip) in enumerate(spec):
            if i:
                sep = QFrame()
                sep.setFrameShape(QFrame.Shape.VLine)
                sep.setObjectName("vdivider")
                sep.setStyleSheet(f"color: {current_theme()['surface']['border_hairline']};")
                row.addWidget(sep)
                self._seps = getattr(self, "_seps", []) + [sep]
            cell = MetricCell(label, unit, tip)
            self.cells[key] = cell
            row.addWidget(cell, 1)
        self.body.addLayout(row)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.clear()

    def refresh_theme(self):
        for sep in getattr(self, "_seps", []):
            sep.setStyleSheet(f"color: {current_theme()['surface']['border_hairline']};")

    def set_limits(self, max_overshoot_pct: float, ripple_max_rpm: float):
        self.limits = {"overshoot": max_overshoot_pct, "ripple": ripple_max_rpm}

    def set_subject(self, text: str):
        self.subject.setText(text)

    def _rules(self) -> dict:
        os_, rp = self.limits["overshoot"], self.limits["ripple"]
        # key: (good limit, warning limit, higher-is-better, format, spec text)
        return {
            "rise_90": (0.5, 1.0, False, "{:.2f}", "target ≤ 0.50 s"),
            "overshoot": (os_, 2 * os_, False, "{:.1f}", f"limit ≤ {os_:g} %"),
            "settle": (1.0, 2.5, False, "{:.2f}", "target ≤ 1.00 s"),
            "ripple": (rp, 2 * rp, False, "{:.1f}", f"limit ≤ {rp:g} rpm"),
            "phase_margin": (45.0, 30.0, True, "{:.0f}", "target ≥ 45°"),
        }

    def update_metrics(self, metrics: dict):
        for key, (good, warn, higher, fmt, spec) in self._rules().items():
            v = metrics.get(key)
            state = None
            if v is not None and math.isfinite(v):
                if higher:
                    state = "ok" if v >= good else "warn" if v >= warn else "fail"
                else:
                    state = "ok" if v <= good else "warn" if v <= warn else "fail"
            self.cells[key].set(v, state, fmt, spec)

    def clear(self):
        self.update_metrics({})


__all__ = ["WaveformPlot", "StepResponsePlot", "PlotPanel", "MetricsStrip", "MetricCell", "style_figure"]

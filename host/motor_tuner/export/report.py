"""
PID Tuner — Report Generator

Builds an interactive HTML report, a print-ready PDF and a ZIP with every
deployment artifact from a ``RunData`` record. Plots are inline SVG, so the
HTML is a single self-contained file.

PDF backends, in order: WeasyPrint (needs GTK/Pango) → Edge/Chrome headless.

CLI:  pid-tuner-report session.json -o reports/ [--formats html pdf zip]
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import formats as fmt

TEMPLATE_DIR = Path(__file__).parent / "templates"


# ─── Data Classes ────────────────────────────────────────────────────────

@dataclass
class ReportProfile:
    name: str = "default"
    cpr: int = 748
    gear_ratio: float = 1.0
    driver: str = "h_bridge"
    pwm_max: int = 255
    poles: int = 14
    voltage_nom: float = 12.0


@dataclass
class IdentRow:
    motor: str
    direction: str
    K: float
    pwm0: float
    tau: float
    L: float
    fit_rms: float
    lin_err_rpm: float
    ss_max: float
    levels_tested: list[int] = field(default_factory=list)
    steady_rpms: list[float] = field(default_factory=list)
    plot_uri: str = ""


@dataclass
class TuneRow:
    motor: str
    direction: str
    method: str
    tau_c: float
    Kp: float
    Ki: float
    Kd: float
    FF: float
    Offset: float
    gain_margin_db: float | None = None
    phase_margin_deg: float | None = None
    delay_margin_s: float | None = None
    sensitivity_peak: float | None = None


@dataclass
class VerifyRow:
    motor: str
    direction: str
    target_rpm: float
    rise_90_s: float | None
    overshoot_pct: float
    settle_s: float
    ripple_pp_rpm: float
    final_rpm: float
    steady_error_rpm: float
    passed: bool
    detune_rounds: int = 0
    ff_optimized: bool = False
    plot_uri: str = ""


@dataclass
class SweepRowData:
    direction: str
    speed: float
    finals: dict
    spread: float
    worst_miss: float
    flagged: bool


@dataclass
class RunData:
    """Everything a report needs. Serialisable to JSON (session file)."""
    id: str
    timestamp: datetime
    robot_name: str
    profile: ReportProfile
    firmware_version: str
    dashboard_version: str
    operator: str = ""
    notes: str = ""
    identifications: list[IdentRow] = field(default_factory=list)
    tunings: list[TuneRow] = field(default_factory=list)
    verifications: list[VerifyRow] = field(default_factory=list)
    sweep: list[SweepRowData] = field(default_factory=list)
    sweep_motors: list[str] = field(default_factory=list)
    gains: list[fmt.MotorGainRow] = field(default_factory=list)
    telemetry_csv: str = ""

    def to_json(self) -> str:
        d = asdict(self)
        d["timestamp"] = self.timestamp.isoformat()
        return json.dumps(d, indent=1, default=float)

    @classmethod
    def from_json(cls, text: str) -> "RunData":
        d = json.loads(text)
        return cls(
            id=d["id"], timestamp=datetime.fromisoformat(d["timestamp"]), robot_name=d["robot_name"],
            profile=ReportProfile(**d.get("profile", {})), firmware_version=d.get("firmware_version", ""),
            dashboard_version=d.get("dashboard_version", ""), operator=d.get("operator", ""),
            notes=d.get("notes", ""),
            identifications=[IdentRow(**x) for x in d.get("identifications", [])],
            tunings=[TuneRow(**x) for x in d.get("tunings", [])],
            verifications=[VerifyRow(**x) for x in d.get("verifications", [])],
            sweep=[SweepRowData(**x) for x in d.get("sweep", [])],
            sweep_motors=d.get("sweep_motors", []),
            gains=[fmt.MotorGainRow(**x) for x in d.get("gains", [])],
            telemetry_csv=d.get("telemetry_csv", ""),
        )


# ─── Inline SVG plots ────────────────────────────────────────────────────

PALETTE = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]


def _nice_ticks(lo: float, hi: float, n: int = 5) -> list[float]:
    if hi <= lo:
        hi = lo + 1.0
    raw = (hi - lo) / n
    mag = 10 ** math.floor(math.log10(raw))
    step = min((s * mag for s in (1, 2, 2.5, 5, 10) if s * mag >= raw), default=raw)
    start = math.ceil(lo / step) * step
    ticks, v = [], start
    while v <= hi + 1e-9:
        ticks.append(round(v, 10))
        v += step
    return ticks


def svg_plot(series: list[dict], title: str = "", x_label: str = "Time (s)",
             y_label: str = "rpm", width: int = 560, height: int = 260) -> str:
    """
    series: [{"x": [...], "y": [...], "label": str, "color": str, "dash": bool}]
    Returns a data: URI with an SVG line chart.
    """
    ml, mr, mt, mb = 52, 12, 26 if title else 12, 38
    pw, ph = width - ml - mr, height - mt - mb
    xs = [x for s in series for x in s["x"]] or [0, 1]
    ys = [y for s in series for y in s["y"]] or [0, 1]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(0.0, min(ys)), max(ys)
    pad = (y1 - y0) * 0.08 or 1.0
    y0, y1 = y0 - (pad if y0 < 0 else 0), y1 + pad
    if x1 <= x0:
        x1 = x0 + 1

    def sx(v): return ml + (v - x0) / (x1 - x0) * pw
    def sy(v): return mt + ph - (v - y0) / (y1 - y0) * ph

    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
           f'font-family="Segoe UI, Helvetica, Arial, sans-serif" font-size="11">',
           f'<rect width="{width}" height="{height}" fill="#ffffff"/>']
    if title:
        out.append(f'<text x="{ml}" y="16" font-size="12" font-weight="600" fill="#191919">{title}</text>')
    for t in _nice_ticks(y0, y1):
        y = sy(t)
        out.append(f'<line x1="{ml}" y1="{y:.1f}" x2="{ml + pw}" y2="{y:.1f}" stroke="#e7e7e7"/>')
        out.append(f'<text x="{ml - 6}" y="{y + 4:.1f}" text-anchor="end" fill="#666">{t:g}</text>')
    for t in _nice_ticks(x0, x1, 6):
        x = sx(t)
        out.append(f'<line x1="{x:.1f}" y1="{mt}" x2="{x:.1f}" y2="{mt + ph}" stroke="#f0f0f0"/>')
        out.append(f'<text x="{x:.1f}" y="{mt + ph + 15}" text-anchor="middle" fill="#666">{t:g}</text>')
    out.append(f'<line x1="{ml}" y1="{mt + ph}" x2="{ml + pw}" y2="{mt + ph}" stroke="#c2c2c2"/>')
    out.append(f'<text x="{ml + pw / 2}" y="{height - 6}" text-anchor="middle" fill="#666">{x_label}</text>')
    out.append(f'<text x="12" y="{mt + ph / 2}" text-anchor="middle" fill="#666" '
               f'transform="rotate(-90 12 {mt + ph / 2})">{y_label}</text>')
    lx = ml + 8
    for s in series:
        if not s["x"]:
            continue
        pts = " ".join(f"{sx(x):.1f},{sy(y):.1f}" for x, y in zip(s["x"], s["y"]))
        dash = ' stroke-dasharray="5 4"' if s.get("dash") else ""
        w = 1.4 if s.get("dash") else 2
        out.append(f'<polyline points="{pts}" fill="none" stroke="{s["color"]}" stroke-width="{w}"'
                   f' stroke-linejoin="round"{dash}/>')
        if s.get("label"):
            out.append(f'<line x1="{lx}" y1="{mt + 10}" x2="{lx + 14}" y2="{mt + 10}" stroke="{s["color"]}"'
                       f' stroke-width="2"{dash}/>')
            out.append(f'<text x="{lx + 18}" y="{mt + 14}" fill="#333">{s["label"]}</text>')
            lx += 26 + 6.5 * len(s["label"])
    out.append("</svg>")
    svg = "".join(out)
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")


def ident_plot(levels: list[int], responses: list[list[float]], dt: float, K: float, pwm0: float,
               tau: float, L: float, title: str = "") -> str:
    series = []
    order = sorted(range(len(levels)), key=lambda i: levels[i])
    for k, i in enumerate(order):
        r = responses[i]
        xs = [(j + 1) * dt for j in range(len(r))]
        color = PALETTE[k % len(PALETTE)]
        series.append({"x": xs, "y": r, "label": f"{levels[i]} PWM", "color": color})
        ss = K * max(0.0, levels[i] - pwm0)
        model = [0.0 if t <= L else ss * (1 - math.exp(-(t - L) / tau)) for t in xs]
        series.append({"x": xs, "y": model, "label": "", "color": color, "dash": True})
    return svg_plot(series, title or "Open-loop steps (solid) and FOPDT fit (dashed)")


def step_plot(rpm: list[float], dt: float, target: float, title: str = "") -> str:
    xs = [(j + 1) * dt for j in range(len(rpm))]
    return svg_plot([
        {"x": [0.0] + xs, "y": [0.0] + [target] * len(xs), "label": "Target", "color": "#999999", "dash": True},
        {"x": xs, "y": rpm, "label": "Measured", "color": PALETTE[0]},
    ], title or "Closed-loop step")


# ─── Generator ───────────────────────────────────────────────────────────

class ReportGenerator:
    def __init__(self, template_dir: Path | None = None):
        self.template_dir = template_dir or TEMPLATE_DIR
        self.env = Environment(loader=FileSystemLoader(str(self.template_dir)),
                               autoescape=select_autoescape(["html", "xml", "j2"]),
                               trim_blocks=True, lstrip_blocks=True)
        self.env.filters["format_num"] = lambda v, p=3: (
            "—" if v is None or (isinstance(v, float) and not math.isfinite(v)) else f"{v:.{p}f}")
        self.env.filters["format_pct"] = lambda v: f"{v:.1f}%" if v is not None else "—"

    def generate(self, run: RunData, output_dir: Path, formats: list[str] | None = None) -> dict[str, Path]:
        """Write the requested formats; returns {format: path}. PDF may be absent if no backend works."""
        formats = formats or ["html", "pdf", "zip"]
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in run.robot_name)
        base = f"pid_report_{safe}_{run.id}"
        results: dict[str, Path] = {}

        html = self.render_html(run)
        html_path = output_dir / f"{base}.html"
        if "html" in formats or "pdf" in formats:
            html_path.write_text(html, encoding="utf-8")
            if "html" in formats:
                results["html"] = html_path
        if "pdf" in formats:
            pdf_path = output_dir / f"{base}.pdf"
            if self._pdf(html, html_path, pdf_path):
                results["pdf"] = pdf_path
        if "zip" in formats:
            zip_path = output_dir / f"{base}_artifacts.zip"
            self._zip(run, zip_path)
            results["zip"] = zip_path
        if "json" in formats:
            p = output_dir / f"{base}_session.json"
            p.write_text(run.to_json(), encoding="utf-8")
            results["json"] = p
        return results

    # ─── HTML ──
    def _exports(self, run: RunData) -> dict[str, str]:
        rows, robot = run.gains, run.robot_name
        h, c = fmt.stm32_files(rows, robot)
        return {
            "c_header": fmt.c_header(rows, robot),
            "arduino": fmt.arduino_header(rows, robot),
            "stm32_h": h + "\n/* ---- motor_config.c ---- */\n" + c,
            "micropython": fmt.micropython(rows, robot),
            "ros2": fmt.ros2_yaml(rows, robot),
            "json": fmt.gains_json(rows, {"robot": robot}),
            "config_yaml": self._config_yaml(run),
            "identification_json": json.dumps([{k: v for k, v in asdict(i).items() if k != "plot_uri"}
                                               for i in run.identifications], indent=2),
            "verification_json": json.dumps([{k: v for k, v in asdict(v_).items() if k != "plot_uri"}
                                             for v_ in run.verifications], indent=2, default=float),
        }

    def context(self, run: RunData) -> dict:
        ver = run.verifications
        all_passed = bool(ver) and all(v.passed for v in ver)
        critical = any(v.overshoot_pct > 10 or v.ripple_pp_rpm > 5 for v in ver)
        if all_passed and not critical:
            verdict, verdict_class = "PASS", "pass"
        elif critical:
            verdict, verdict_class = "FAIL", "fail"
        elif ver:
            verdict, verdict_class = "CONDITIONAL", "conditional"
        else:
            verdict, verdict_class = "NOT VERIFIED", "conditional"
        finite = lambda xs: [x for x in xs if x is not None and math.isfinite(x)]  # noqa: E731
        pms = finite(t.phase_margin_deg for t in run.tunings)
        gms = finite(t.gain_margin_db for t in run.tunings)
        return {
            "run": run,
            "verdict": verdict,
            "verdict_class": verdict_class,
            "timestamp_str": run.timestamp.strftime("%Y-%m-%d %H:%M:%S"),
            "timestamp_iso": run.timestamp.isoformat(),
            "motors_tested": sorted({v.motor for v in ver} | {t.motor for t in run.tunings}),
            "directions_tested": sorted({v.direction for v in ver}),
            "max_overshoot": max((v.overshoot_pct for v in ver), default=None),
            "max_ripple": max((v.ripple_pp_rpm for v in ver), default=None),
            "max_settle": max((v.settle_s for v in ver), default=None),
            "min_phase_margin": min(pms) if pms else None,
            "min_gain_margin": min(gms) if gms else None,
            "profile_hash": hashlib.sha256(json.dumps(asdict(run.profile), sort_keys=True).encode()).hexdigest()[:16],
            "generation_time": datetime.now().isoformat(),
            "exports": self._exports(run),
        }

    def render_html(self, run: RunData) -> str:
        return self.env.get_template("report.html.j2").render(**self.context(run))

    @staticmethod
    def _config_yaml(run: RunData) -> str:
        import yaml
        return yaml.safe_dump({
            "robot_name": run.robot_name, "timestamp": run.timestamp.isoformat(),
            "profile": asdict(run.profile), "firmware_version": run.firmware_version,
            "dashboard_version": run.dashboard_version, "operator": run.operator, "notes": run.notes,
        }, sort_keys=False)

    # ─── PDF ──
    def _pdf(self, html: str, html_path: Path, pdf_path: Path) -> bool:
        try:
            from weasyprint import CSS, HTML  # type: ignore
            css = self.template_dir / "print.css"
            HTML(string=html, base_url=str(self.template_dir)).write_pdf(
                str(pdf_path), stylesheets=[CSS(filename=str(css))] if css.exists() else None)
            return pdf_path.exists()
        except Exception:
            pass  # WeasyPrint missing or its GTK libraries are not installed
        browser = find_browser()
        if not browser:
            return False
        try:
            subprocess.run([browser, "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
                            f"--print-to-pdf={pdf_path}", html_path.resolve().as_uri()],
                           check=True, timeout=90, capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (subprocess.SubprocessError, OSError):
            return False
        return pdf_path.exists() and pdf_path.stat().st_size > 0

    # ─── ZIP ──
    def _zip(self, run: RunData, path: Path):
        rows, robot = run.gains, run.robot_name
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            for key, _ in fmt.EXPORT_FORMATS:
                for name, text in fmt.export_files(key, rows, robot).items():
                    zf.writestr(name, text)
            ex = self._exports(run)
            zf.writestr("identification.json", ex["identification_json"])
            zf.writestr("verification.json", ex["verification_json"])
            zf.writestr("config.yaml", ex["config_yaml"])
            if run.telemetry_csv:
                zf.writestr("telemetry.csv", run.telemetry_csv)
            zf.writestr("session.json", run.to_json())


def find_browser() -> str | None:
    """Locate a Chromium-based browser able to print to PDF headlessly."""
    for name in ("msedge", "chrome", "google-chrome", "chromium", "chromium-browser"):
        p = shutil.which(name)
        if p:
            return p
    candidates = []
    for env in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if base:
            candidates += [Path(base) / "Microsoft/Edge/Application/msedge.exe",
                           Path(base) / "Google/Chrome/Application/chrome.exe"]
    candidates += [Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
                   Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")]
    for c in candidates:
        if c.exists():
            return str(c)
    return None


def generate_report(run: RunData, output_dir: Path, formats: list[str] | None = None) -> dict[str, Path]:
    return ReportGenerator().generate(run, output_dir, formats)


def generate_report_cli(argv: list[str] | None = None) -> int:
    """Entry point `pid-tuner-report`: regenerate a report from a saved session JSON."""
    ap = argparse.ArgumentParser(prog="pid-tuner-report",
                                 description="Generate a PID tuning report from a session JSON")
    ap.add_argument("session", help="session JSON written by the dashboard (Export Report)")
    ap.add_argument("-o", "--output", default="reports_out", help="output directory")
    ap.add_argument("--formats", nargs="+", default=["html", "pdf", "zip"],
                    choices=["html", "pdf", "zip", "json"])
    args = ap.parse_args(argv)
    run = RunData.from_json(Path(args.session).read_text(encoding="utf-8"))
    results = generate_report(run, Path(args.output), args.formats)
    for k, p in results.items():
        print(f"{k:5s} {p}")
    if "pdf" in args.formats and "pdf" not in results:
        print("pdf   skipped: install WeasyPrint (with GTK) or Microsoft Edge / Google Chrome", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(generate_report_cli())

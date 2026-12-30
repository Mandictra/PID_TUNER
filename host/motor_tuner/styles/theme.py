"""
PID Tuner — Theme System

Look: an engineering instrument, not a web app. Flat grey window chrome, white
panels with a titled header strip, 1 px solid borders, 2–3 px corners, native
sized controls, and plots styled like MATLAB / oscilloscope figures (white,
boxed axes, inward ticks, light grid, MATLAB default colour order).

Widgets opt into styles with object names and dynamic properties, so a theme
switch restyles everything:
    QFrame#card, QWidget#cardHeader   titled panel
    QLabel[role="cardTitle"|"caption"|"muted"|"heading"|"value"|"rpm"|"kpi"|"unit"|"spec"]
    QLabel[state="ok"|"warn"|"fail"]  measurement colouring
    QPushButton[variant="primary"|"danger"|"ghost"|"segment"]
"""

from __future__ import annotations

import sys
from enum import Enum
from pathlib import Path
from typing import Literal

ICON_DIR = Path(__file__).parent / "icons"


class ThemeMode(Enum):
    LIGHT = "light"
    DARK = "dark"
    AUTO = "auto"


# Series colours: MATLAB default colour order (light) and a brightened version for dark plots
SERIES_LIGHT = ["#0072BD", "#D95319", "#EDB120", "#7E2F8E", "#77AC30", "#4DBEEE", "#A2142F", "#404040"]
SERIES_DARK = ["#3d9be9", "#f0723a", "#f5c542", "#b77fd0", "#93c94a", "#6fd0f5", "#e0475f", "#d0d0d0"]

SEQUENTIAL_LIGHT = ["#cce3fd", "#b6d5f8", "#9dc8f7", "#84b9f3", "#6aabf1", "#519ced", "#338ced",
                    "#257de0", "#2370cd", "#1b64be", "#1757ac", "#0f4a96", "#0e3d7e"]
SEQUENTIAL_DARK = list(reversed(SEQUENTIAL_LIGHT))

STATUS = {
    "good":     {"light": "#1e7b34", "dark": "#5cc46e"},
    "warning":  {"light": "#a86300", "dark": "#f0b13c"},
    "serious":  {"light": "#c4501b", "dark": "#f18a59"},
    "critical": {"light": "#c62828", "dark": "#f0605d"},
}

SURFACES = {
    "light": {
        "page": "#ececec", "panel": "#ffffff", "header": "#f6f6f6", "elevated": "#ffffff",
        "sunken": "#f4f4f4", "button": "#fbfbfb",
        "ink_primary": "#1a1a1a", "ink_secondary": "#4b4b4b", "ink_muted": "#7c7c7c",
        "border_hairline": "#d4d4d4", "border_strong": "#a8a8a8",
        "gridline": "#e3e3e3", "baseline": "#262626", "focus_ring": "#1d5fa6",
        "accent": "#1d5fa6", "accent_soft": "#d9e7f6", "hover": "#e7f0fa", "pressed": "#cfe0f3",
        # plot (figure) colours
        "plot_bg": "#ffffff", "plot_axis": "#262626", "plot_text": "#262626", "plot_grid": "#000000",
        "plot_grid_alpha": 0.10,
    },
    "dark": {
        "page": "#1e1e1e", "panel": "#252526", "header": "#2d2d30", "elevated": "#2d2d30",
        "sunken": "#1b1b1c", "button": "#333337",
        "ink_primary": "#e4e4e4", "ink_secondary": "#b4b4b4", "ink_muted": "#808080",
        "border_hairline": "#3f3f46", "border_strong": "#5a5a62",
        "gridline": "#333333", "baseline": "#cfcfcf", "focus_ring": "#4a90d9",
        "accent": "#3a7fcf", "accent_soft": "#26415f", "hover": "#2f3a48", "pressed": "#26415f",
        "plot_bg": "#1b1b1c", "plot_axis": "#cfcfcf", "plot_text": "#cfcfcf", "plot_grid": "#ffffff",
        "plot_grid_alpha": 0.10,
    },
}

SPACING = {"xs": 4, "sm": 6, "md": 10, "lg": 14, "xl": 18, "2xl": 24, "3xl": 32}
RADIUS = {"none": 0, "sm": 2, "md": 2, "lg": 3, "xl": 3, "full": 9999}


def _ui_font_family() -> str:
    if sys.platform.startswith("win"):
        return "Segoe UI"
    if sys.platform == "darwin":
        return ".AppleSystemUIFont"
    return "Noto Sans"


def _mono_font_family() -> str:
    try:
        from PySide6.QtGui import QFontDatabase
        fams = set(QFontDatabase.families())
    except Exception:
        fams = set()
    for f in ("Consolas", "Cascadia Mono", "SF Mono", "Menlo", "DejaVu Sans Mono", "Liberation Mono"):
        if f in fams:
            return f
    return "monospace"


# ─── Theme Resolution ────────────────────────────────────────────────────

def system_prefers_dark() -> bool:
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QGuiApplication
        return QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
    except Exception:
        return False


def resolve_theme(mode: ThemeMode = ThemeMode.LIGHT) -> dict:
    if mode == ThemeMode.AUTO:
        mode = ThemeMode.DARK if system_prefers_dark() else ThemeMode.LIGHT
    is_dark = mode == ThemeMode.DARK
    suf = "dark" if is_dark else "light"
    return {
        "mode": suf,
        "is_dark": is_dark,
        "series": SERIES_DARK if is_dark else SERIES_LIGHT,
        "sequential": SEQUENTIAL_DARK if is_dark else SEQUENTIAL_LIGHT,
        "status": {k: v[suf] for k, v in STATUS.items()},
        "surface": SURFACES[suf],
        "font_ui": _ui_font_family(),
        "font_mono": _mono_font_family(),
        "spacing": SPACING,
        "radius": RADIUS,
    }


def _rgba(hex_color: str, alpha: float) -> str:
    h = hex_color.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return f"rgba({r},{g},{b},{alpha:.2f})"


def _shade(hex_color: str, factor: float) -> str:
    """Darken (<1) or lighten (>1) a hex colour."""
    h = hex_color.lstrip("#")
    rgb = [int(h[i:i + 2], 16) for i in (0, 2, 4)]
    if factor < 1:
        rgb = [int(c * factor) for c in rgb]
    else:
        rgb = [int(c + (255 - c) * (factor - 1)) for c in rgb]
    return "#" + "".join(f"{max(0, min(255, c)):02x}" for c in rgb)


def generate_qss(theme: dict) -> str:
    s = theme["surface"]
    st = theme["status"]
    accent = s["accent"]
    danger = st["critical"]
    mono = theme["font_mono"]
    chevron = (ICON_DIR / ("chevron_dark.svg" if theme["is_dark"] else "chevron_light.svg")).as_posix()
    chevron_up = (ICON_DIR / ("chevron_up_dark.svg" if theme["is_dark"] else "chevron_up_light.svg")).as_posix()
    check = (ICON_DIR / "check.svg").as_posix()

    return f"""
/* PID Tuner — {theme['mode']} theme (generated from tokens in styles/theme.py) */

QMainWindow, QDialog {{ background: {s['page']}; }}
QWidget {{ color: {s['ink_primary']}; }}
QWidget#appRoot, QWidget#sidebarInner, QScrollArea#sidebarScroll,
QScrollArea#sidebarScroll > QWidget > QWidget {{ background: {s['page']}; }}

/* ─── Panels ─── */
QFrame#card {{ background: {s['panel']}; border: 1px solid {s['border_hairline']}; border-radius: 3px; }}
QWidget#cardHeader {{
    background: {s['header']}; border: none; border-bottom: 1px solid {s['border_hairline']};
    border-top-left-radius: 2px; border-top-right-radius: 2px;
}}
QFrame#card QLabel, QFrame#card QRadioButton, QFrame#card QCheckBox {{ background: transparent; }}
QFrame#divider {{ background: {s['border_hairline']}; border: none; max-height: 1px; min-height: 1px; }}

/* ─── Type ─── */
QLabel[role="cardTitle"] {{ color: {s['ink_primary']}; font-weight: 600; }}
QLabel[role="caption"]   {{ color: {s['ink_secondary']}; }}
QLabel[role="muted"]     {{ color: {s['ink_muted']}; }}
QLabel[role="heading"]   {{ font-size: 11pt; font-weight: 600; }}
QLabel[role="value"]     {{ font-family: "{mono}"; }}
QLabel[role="rpm"]       {{ font-family: "{mono}"; color: {s['ink_primary']}; }}
QLabel[role="kpi"]       {{ font-family: "{mono}"; font-size: 13pt; }}
QLabel[role="unit"]      {{ color: {s['ink_secondary']}; }}
QLabel[role="spec"]      {{ color: {s['ink_muted']}; font-size: 8pt; }}
QLabel[state="ok"]   {{ color: {st['good']}; }}
QLabel[state="warn"] {{ color: {st['warning']}; }}
QLabel[state="fail"] {{ color: {danger}; }}

/* ─── Buttons ─── */
QPushButton, QToolButton {{
    background: {s['button']}; border: 1px solid {s['border_strong']}; border-radius: 2px;
    padding: 3px 10px; min-height: 18px;
}}
QPushButton:hover, QToolButton:hover {{ background: {s['hover']}; border-color: {accent}; }}
QPushButton:pressed, QToolButton:pressed {{ background: {s['pressed']}; }}
QPushButton:focus, QToolButton:focus {{ border-color: {accent}; }}
QPushButton:disabled, QToolButton:disabled {{
    color: {s['ink_muted']}; background: {s['sunken']}; border-color: {s['border_hairline']};
}}
QPushButton:checked, QToolButton:checked {{ background: {s['pressed']}; border-color: {accent}; }}
QToolButton::menu-indicator {{ image: url("{chevron}"); subcontrol-position: right center; subcontrol-origin: padding; right: 6px; }}

QPushButton[variant="primary"] {{ background: {accent}; border-color: {_shade(accent, 0.8)}; color: #ffffff; font-weight: 600; }}
QPushButton[variant="primary"]:hover {{ background: {_shade(accent, 0.9)}; }}
QPushButton[variant="primary"]:pressed {{ background: {_shade(accent, 0.8)}; }}
QPushButton[variant="primary"]:disabled {{ background: {s['sunken']}; border-color: {s['border_hairline']}; color: {s['ink_muted']}; }}

QPushButton[variant="danger"] {{ background: {danger}; border: 1px solid {_shade(danger, 0.75)}; color: #ffffff; font-weight: 700; }}
QPushButton[variant="danger"]:hover {{ background: {_shade(danger, 0.9)}; }}
QPushButton[variant="danger"]:pressed {{ background: {_shade(danger, 0.78)}; }}

/* toolbar-style button: flat until hovered */
QPushButton[variant="ghost"] {{ background: transparent; border-color: transparent; padding: 2px 8px; }}
QPushButton[variant="ghost"]:hover {{ background: {s['hover']}; border-color: {s['border_strong']}; }}
QPushButton[variant="ghost"]:pressed {{ background: {s['pressed']}; }}

QPushButton[variant="segment"] {{ border-radius: 0; padding: 2px 10px; background: {s['button']}; }}
QPushButton[variant="segment"][pos="first"] {{ border-top-left-radius: 2px; border-bottom-left-radius: 2px; }}
QPushButton[variant="segment"][pos="last"]  {{ border-top-right-radius: 2px; border-bottom-right-radius: 2px; border-left: none; }}
QPushButton[variant="segment"]:checked {{ background: {s['accent_soft']}; border-color: {accent}; color: {accent}; font-weight: 600; }}

/* ─── Inputs ─── */
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTextEdit, QListWidget, QTableWidget {{
    background: {s['panel']}; border: 1px solid {s['border_strong']}; border-radius: 2px;
    selection-background-color: {accent}; selection-color: #ffffff;
}}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {{ padding: 2px 6px; min-height: 18px; }}
QSpinBox, QDoubleSpinBox {{ font-family: "{mono}"; }}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QPlainTextEdit:focus {{ border-color: {accent}; }}
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled {{ color: {s['ink_muted']}; background: {s['sunken']}; }}
QSpinBox, QDoubleSpinBox {{ padding-right: 20px; }}
QSpinBox[buttonSymbols="2"], QDoubleSpinBox[buttonSymbols="2"] {{ padding-right: 6px; }}
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{
    subcontrol-origin: border; width: 16px; border: none; border-left: 1px solid {s['border_hairline']}; background: {s['header']};
}}
QAbstractSpinBox::up-button {{ subcontrol-position: top right; }}
QAbstractSpinBox::down-button {{ subcontrol-position: bottom right; }}
QAbstractSpinBox::up-button:hover, QAbstractSpinBox::down-button:hover {{ background: {s['hover']}; }}
QAbstractSpinBox::up-arrow {{ image: url("{chevron_up}"); width: 8px; height: 8px; }}
QAbstractSpinBox::down-arrow {{ image: url("{chevron}"); width: 8px; height: 8px; }}
QAbstractSpinBox::up-arrow:disabled, QAbstractSpinBox::down-arrow:disabled,
QAbstractSpinBox::up-arrow:off, QAbstractSpinBox::down-arrow:off {{ image: none; }}
QComboBox {{ padding-right: 20px; }}
QComboBox::drop-down {{ subcontrol-origin: padding; subcontrol-position: center right; width: 18px; border: none; }}
QComboBox::down-arrow {{ image: url("{chevron}"); width: 10px; height: 10px; }}
QComboBox QAbstractItemView {{
    background: {s['panel']}; border: 1px solid {s['border_strong']}; outline: none;
    selection-background-color: {s['accent_soft']}; selection-color: {s['ink_primary']};
}}
QPlainTextEdit#log {{ background: {s['panel']}; font-family: "{mono}"; font-size: 9pt; border: none; }}

/* ─── Radio / Check ─── */
QRadioButton, QCheckBox {{ spacing: 6px; background: transparent; }}
QRadioButton::indicator, QCheckBox::indicator {{
    width: 12px; height: 12px; border: 1px solid {s['border_strong']}; background: {s['panel']};
}}
QRadioButton::indicator {{ border-radius: 7px; }}
QCheckBox::indicator {{ border-radius: 2px; }}
QRadioButton::indicator:hover, QCheckBox::indicator:hover {{ border-color: {accent}; }}
QRadioButton::indicator:checked {{
    border-color: {accent};
    background: qradialgradient(cx:0.5, cy:0.5, radius:0.5, fx:0.5, fy:0.5,
                                stop:0 {accent}, stop:0.42 {accent}, stop:0.52 {s['panel']}, stop:1 {s['panel']});
}}
QCheckBox::indicator:checked {{ background: {accent}; border-color: {_shade(accent, 0.8)}; image: url("{check}"); }}
QRadioButton::indicator:disabled, QCheckBox::indicator:disabled {{ background: {s['sunken']}; border-color: {s['border_hairline']}; }}

/* ─── Slider ─── */
QSlider::groove:horizontal {{ height: 4px; background: {s['border_hairline']}; border: 1px solid {s['border_strong']}; border-radius: 1px; }}
QSlider::sub-page:horizontal {{ background: {accent}; border: 1px solid {_shade(accent, 0.8)}; border-radius: 1px; }}
QSlider::handle:horizontal {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {s['button']}, stop:1 {s['header'] if theme['is_dark'] else '#e2e2e2'});
    border: 1px solid {_shade(s['border_strong'], 0.8) if not theme['is_dark'] else s['border_strong']};
    width: 10px; margin: -7px 0; border-radius: 2px;
}}
QSlider::handle:horizontal:hover {{ border-color: {accent}; background: {s['hover']}; }}
QSlider::sub-page:horizontal:disabled {{ background: {s['ink_muted']}; border-color: {s['ink_muted']}; }}

/* ─── Progress ─── */
QProgressBar {{
    background: {s['sunken']}; border: 1px solid {s['border_strong']}; border-radius: 2px;
    max-height: 10px; min-height: 10px; text-align: center; color: transparent;
}}
QProgressBar::chunk {{ background: {accent}; }}

/* ─── Tables / lists ─── */
QTableWidget {{ gridline-color: {s['border_hairline']}; }}
QHeaderView::section {{
    background: {s['header']}; border: none; border-right: 1px solid {s['border_hairline']};
    border-bottom: 1px solid {s['border_strong']}; padding: 3px 6px; font-weight: 600;
}}
QListWidget::item {{ padding: 4px 6px; }}
QListWidget::item:selected {{ background: {s['accent_soft']}; color: {s['ink_primary']}; }}

/* ─── Menus / status bar / tooltips ─── */
QMenuBar {{ background: {s['panel']}; border-bottom: 1px solid {s['border_hairline']}; }}
QMenuBar::item {{ background: transparent; padding: 3px 9px; }}
QMenuBar::item:selected {{ background: {s['hover']}; }}
QMenu {{ background: {s['panel']}; border: 1px solid {s['border_strong']}; padding: 2px; }}
QMenu::item {{ padding: 4px 28px 4px 24px; }}
QMenu::item:selected {{ background: {s['accent_soft']}; color: {s['ink_primary']}; }}
QMenu::item:disabled {{ color: {s['ink_muted']}; }}
QMenu::separator {{ height: 1px; background: {s['border_hairline']}; margin: 3px 4px; }}

QStatusBar {{ background: {s['page']}; border-top: 1px solid {s['border_hairline']}; color: {s['ink_secondary']}; }}
QStatusBar::item {{ border: none; }}
QStatusBar QLabel {{ color: {s['ink_secondary']}; padding: 0 6px; border-left: 1px solid {s['border_hairline']}; }}
QLabel#safety {{ font-weight: 700; padding: 0 10px; margin: 2px 0; border: 1px solid; border-radius: 2px; }}
QLabel#safety[state="SAFE"]  {{ color: {st['good']}; border-color: {st['good']}; }}
QLabel#safety[state="ARMED"] {{ color: {st['warning']}; border-color: {st['warning']}; }}
QLabel#safety[state="BUSY"]  {{ color: {accent}; border-color: {accent}; }}
QLabel#safety[state="ESTOP"] {{ color: #ffffff; background: {danger}; border-color: {danger}; }}
QLabel#conn[connected="true"]  {{ color: {st['good']}; }}
QLabel#conn[connected="false"] {{ color: {danger}; }}

QToolTip {{ background: {s['panel']}; color: {s['ink_primary']}; border: 1px solid {s['border_strong']}; padding: 3px 5px; }}

QSplitter::handle {{ background: {s['page']}; }}
QSplitter::handle:hover {{ background: {s['border_hairline']}; }}
"""


# ─── Convenience Functions ───────────────────────────────────────────────

def get_series_color(index: int, theme: dict) -> str:
    return theme["series"][index % len(theme["series"])]


def get_status_color(role: Literal["good", "warning", "serious", "critical"], theme: dict) -> str:
    return theme["status"][role]


def get_sequential_color(step: int, theme: dict) -> str:
    idx = max(0, min(12, (step - 100) // 50))
    return theme["sequential"][idx]


def css_to_qcolor(css: str):
    """'#rrggbb' or 'rgba(r,g,b,a)' -> QColor."""
    from PySide6.QtGui import QColor
    css = css.strip()
    if css.startswith("rgba("):
        r, g, b, a = [p.strip() for p in css[5:-1].split(",")]
        return QColor(int(r), int(g), int(b), int(float(a) * 255))
    return QColor(css)


# ─── Global Theme Instance ───────────────────────────────────────────────

_current_theme: dict | None = None
_current_mode: ThemeMode = ThemeMode.LIGHT


def current_theme() -> dict:
    global _current_theme
    if _current_theme is None:
        _current_theme = resolve_theme(_current_mode)
    return _current_theme


def current_mode() -> ThemeMode:
    return _current_mode


def set_theme(mode: ThemeMode) -> dict:
    global _current_theme, _current_mode
    _current_mode = mode
    _current_theme = resolve_theme(mode)
    return _current_theme


def apply_theme(app, mode: ThemeMode = ThemeMode.LIGHT) -> dict:
    """Apply stylesheet, palette and fonts to the QApplication. Returns the resolved theme."""
    from PySide6.QtGui import QColor, QFont, QPalette

    if app.style().objectName().lower() != "fusion":
        app.setStyle("Fusion")
    theme = set_theme(mode)

    font = QFont(theme["font_ui"])
    font.setPointSizeF(9.0 if sys.platform.startswith("win") else 10.0)
    app.setFont(font)

    s = theme["surface"]
    pal = QPalette()
    role = QPalette.ColorRole
    pal.setColor(role.Window, QColor(s["page"]))
    pal.setColor(role.WindowText, QColor(s["ink_primary"]))
    pal.setColor(role.Base, QColor(s["panel"]))
    pal.setColor(role.AlternateBase, QColor(s["sunken"]))
    pal.setColor(role.Text, QColor(s["ink_primary"]))
    pal.setColor(role.PlaceholderText, QColor(s["ink_muted"]))
    pal.setColor(role.Button, QColor(s["button"]))
    pal.setColor(role.ButtonText, QColor(s["ink_primary"]))
    pal.setColor(role.BrightText, QColor("#ffffff"))
    pal.setColor(role.ToolTipBase, QColor(s["panel"]))
    pal.setColor(role.ToolTipText, QColor(s["ink_primary"]))
    pal.setColor(role.Highlight, QColor(s["accent"]))
    pal.setColor(role.HighlightedText, QColor("#ffffff"))
    pal.setColor(role.Link, QColor(s["accent"]))
    pal.setColor(role.Mid, QColor(s["border_strong"]))
    pal.setColor(role.Dark, QColor(s["border_strong"]))
    pal.setColor(role.Light, QColor(s["panel"]))
    for r_ in (role.WindowText, role.Text, role.ButtonText):
        pal.setColor(QPalette.ColorGroup.Disabled, r_, QColor(s["ink_muted"]))
    app.setPalette(pal)
    app.setStyleSheet(generate_qss(theme))
    return theme

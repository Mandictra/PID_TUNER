# PyInstaller spec for the portable Windows build. Run through tools/build_portable.py.
# -*- mode: python -*-
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

ROOT = Path(SPECPATH).parent
PKG = ROOT / "host" / "motor_tuner"

datas = [
    (str(PKG / "export" / "templates"), "motor_tuner/export/templates"),
    (str(PKG / "styles" / "icons"), "motor_tuner/styles/icons"),
]
binaries = []
hiddenimports = []
for mod in ("esptool",):
    d, b, h = collect_all(mod)
    datas += d
    binaries += b
    hiddenimports += h

# Qt modules the app does not use (keeps the folder ~150 MB smaller)
excludes = [
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick", "PySide6.QtWebChannel",
    "PySide6.QtWebSockets", "PySide6.QtQuick", "PySide6.QtQuick3D", "PySide6.QtQml", "PySide6.QtQuickWidgets",
    "PySide6.Qt3DCore", "PySide6.Qt3DRender", "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets",
    "PySide6.QtPdf", "PySide6.QtPdfWidgets", "PySide6.QtCharts", "PySide6.QtDataVisualization",
    "PySide6.QtGraphs", "PySide6.QtLocation", "PySide6.QtPositioning", "PySide6.QtSensors",
    "PySide6.QtBluetooth", "PySide6.QtNfc", "PySide6.QtDesigner", "PySide6.QtHelp", "PySide6.QtSql",
    "PySide6.QtTest", "PySide6.QtRemoteObjects", "PySide6.QtScxml", "PySide6.QtSpatialAudio",
    "PySide6.QtTextToSpeech", "PySide6.QtHttpServer", "PySide6.QtSerialBus",
    "weasyprint", "pytest", "tkinter", "matplotlib", "IPython", "PyQt5", "PyQt6",
]

a = Analysis(
    [str(ROOT / "packaging" / "launch.py")],
    pathex=[str(ROOT / "host")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=excludes,
    noarchive=False,
)
pyz = PYZ(a.pure)
icon = ROOT / "packaging" / "pid_tuner.ico"
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PIDTuner",
    console=False,
    icon=str(icon) if icon.is_file() else None,
    version=None,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="PIDTuner")

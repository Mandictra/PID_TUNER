"""
Collect the upload tools the app bundles into flash_tools/:

    flash_tools/avrdude/      avrdude.exe + avrdude.conf          (Arduino AVR)
    flash_tools/stm32flash/   stm32flash.exe                       (STM32 serial bootloader)
    flash_tools/dfu-util/     dfu-util.exe + libusb DLL            (STM32 USB DFU)
    flash_tools/openocd/      bin/openocd.exe + scripts/           (ST-Link)

They come from the PlatformIO package registry (Windows x64 builds), installed into <repo>/.pio-core.
esptool is a Python package and is built into the app itself.
All four tools are GPL-2.0 licensed; flash_tools/THIRD_PARTY.txt says where their sources are.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / ".pio-core"
OUT = ROOT / "flash_tools"
sys.path.insert(0, str(Path(__file__).parent))
from build_firmware import pio_exe  # noqa: E402

PACKAGES = ["platformio/tool-avrdude"]
# STM32 upload tools, for the later STM32 release: python tools/fetch_flash_tools.py --stm32
STM32_PACKAGES = ["platformio/tool-stm32duino", "platformio/tool-dfuutil", "platformio/tool-openocd"]
WITH_STM32 = "--stm32" in sys.argv

THIRD_PARTY = """Upload tools bundled with PID Tuner (unmodified Windows builds from the PlatformIO registry)

avrdude     GPL-2.0   https://github.com/avrdudes/avrdude
stm32flash  GPL-2.0   https://sourceforge.net/p/stm32flash/code/
dfu-util    GPL-2.0   https://dfu-util.sourceforge.net/  (uses libusb, LGPL-2.1, https://libusb.info)
OpenOCD     GPL-2.0   https://openocd.org/
esptool     GPL-2.0   https://github.com/espressif/esptool   (built into PIDTuner.exe)

Each tool is run as a separate program. Source code is available at the addresses above.
"""


def find(pkg_dir: Path, name: str) -> Path:
    hits = sorted(pkg_dir.rglob(name))
    if not hits:
        sys.exit(f"{name} not found in {pkg_dir}")
    return hits[0]


def main():
    env = dict(os.environ, PLATFORMIO_CORE_DIR=str(CORE))
    for p in PACKAGES + (STM32_PACKAGES if WITH_STM32 else []):
        print(">", "pio pkg install -g -t", p, flush=True)
        subprocess.run([pio_exe(), "pkg", "install", "-g", "-t", p], check=True, env=env)
    pk = CORE / "packages"
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir()

    # avrdude
    exe = find(pk / "tool-avrdude", "avrdude.exe")
    shutil.copytree(exe.parent, OUT / "avrdude")

    if not WITH_STM32:
        (OUT / "THIRD_PARTY.txt").write_text(THIRD_PARTY.split("stm32flash")[0] + THIRD_PARTY[THIRD_PARTY.index("esptool"):],
                                             encoding="utf-8")
        report()
        return

    # stm32flash
    exe = find(pk / "tool-stm32duino", "stm32flash.exe")
    (OUT / "stm32flash").mkdir()
    for f in exe.parent.iterdir():
        if f.is_file():
            shutil.copy2(f, OUT / "stm32flash" / f.name)

    # dfu-util (+ its DLLs)
    exe = find(pk / "tool-dfuutil", "dfu-util.exe")
    (OUT / "dfu-util").mkdir()
    for f in exe.parent.iterdir():
        if f.is_file() and f.suffix.lower() in (".exe", ".dll"):
            shutil.copy2(f, OUT / "dfu-util" / f.name)

    # openocd: bin/ + scripts/
    exe = find(pk / "tool-openocd", "openocd.exe")
    ocd_root = exe.parent.parent
    shutil.copytree(exe.parent, OUT / "openocd" / "bin")
    scripts = next((p for p in (ocd_root / "openocd" / "scripts", ocd_root / "scripts",
                                ocd_root / "share" / "openocd" / "scripts") if p.is_dir()), None)
    if not scripts:
        sys.exit(f"OpenOCD scripts not found under {ocd_root}")
    shutil.copytree(scripts, OUT / "openocd" / "scripts")

    (OUT / "THIRD_PARTY.txt").write_text(THIRD_PARTY, encoding="utf-8")
    report()


def report():
    total = sum(f.stat().st_size for f in OUT.rglob("*") if f.is_file())
    print(f"flash_tools: {total / 1e6:.1f} MB")
    for sub in sorted(OUT.iterdir()):
        print("  ", sub.name)


if __name__ == "__main__":
    main()

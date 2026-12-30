"""
Build the PID_TEST firmware for every board family and copy the binaries to firmware_bin/.

    python tools/build_firmware.py               # ESP32 + Arduino boards (STM32: name the envs)
    python tools/build_firmware.py esp32 mega2560

Needs PlatformIO (pip install platformio). Toolchains are kept in <repo>/.pio-core so the
build does not depend on (or disturb) a PlatformIO installation in the user profile.
ESP32 images are merged (bootloader + partitions + app) so the app flashes one file at 0x0.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FW = ROOT / "firmware"
OUT = ROOT / "firmware_bin"
CORE = ROOT / ".pio-core"

# env -> (output file, kind)
ENVS = {
    "esp32": ("esp32.bin", "esp32"),
    "esp32s3": ("esp32s3.bin", "esp32s3"),
    "esp32s3_usb": ("esp32s3_usb.bin", "esp32s3"),
    "esp32c3_usb": ("esp32c3_usb.bin", "esp32c3"),
    "esp32c3_uart": ("esp32c3_uart.bin", "esp32c3"),
    "atmega328p": ("atmega328p.hex", "hex"),
    "mega2560": ("mega2560.hex", "hex"),
    "atmega32u4": ("atmega32u4.hex", "hex"),
    "bluepill_f103c8": ("bluepill_f103c8.bin", "bin"),
    "blackpill_f401cc": ("blackpill_f401cc.bin", "bin"),
    "blackpill_f411ce": ("blackpill_f411ce.bin", "bin"),
    "nucleo_f103rb": ("nucleo_f103rb.bin", "bin"),
    "nucleo_f401re": ("nucleo_f401re.bin", "bin"),
    "nucleo_f411re": ("nucleo_f411re.bin", "bin"),
    "nucleo_f446re": ("nucleo_f446re.bin", "bin"),
}
# Built and shipped by default. STM32 is planned for a later release: build it explicitly by name.
DEFAULT_ENVS = [e for e in ENVS if not e.startswith(("bluepill", "blackpill", "nucleo"))]
# ESP32 flash layout (Arduino core 2.x, default.csv)
ESP_BOOT_ADDR = {"esp32": "0x1000", "esp32s3": "0x0", "esp32c3": "0x0"}


def pio_exe() -> str:
    for cand in (ROOT / ".venv-fw" / "Scripts" / "pio.exe", ROOT / ".venv-fw" / "bin" / "pio"):
        if cand.is_file():
            return str(cand)
    found = shutil.which("pio") or shutil.which("platformio")
    if not found:
        sys.exit("PlatformIO not found: python -m venv .venv-fw && .venv-fw\\Scripts\\pip install platformio")
    return found


def run(cmd: list[str], **kw):
    print(">", " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True, **kw)


def merge_esp(env: str, chip: str, out: Path):
    build = FW / ".pio" / "build" / env
    boot_app0 = CORE / "packages" / "framework-arduinoespressif32" / "tools" / "partitions" / "boot_app0.bin"
    if not boot_app0.is_file():
        sys.exit(f"boot_app0.bin not found at {boot_app0}")
    run([sys.executable, "-m", "esptool", "--chip", chip, "merge-bin", "-o", str(out),
         "--flash-mode", "dio", "--flash-freq", "80m" if chip != "esp32" else "40m", "--flash-size", "4MB",
         ESP_BOOT_ADDR[chip], str(build / "bootloader.bin"),
         "0x8000", str(build / "partitions.bin"),
         "0xe000", str(boot_app0),
         "0x10000", str(build / "firmware.bin")])


def main(argv: list[str]):
    envs = argv or DEFAULT_ENVS
    unknown = [e for e in envs if e not in ENVS]
    if unknown:
        sys.exit(f"Unknown env(s): {unknown}. Known: {', '.join(ENVS)}")
    env_vars = dict(os.environ, PLATFORMIO_CORE_DIR=str(CORE))
    cmd = [pio_exe(), "run", "-d", str(FW)]
    for e in envs:
        cmd += ["-e", e]
    run(cmd, env=env_vars)

    OUT.mkdir(exist_ok=True)
    manifest_path = OUT / "manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.is_file() else {"files": {}}
    for e in envs:
        name, kind = ENVS[e]
        dst = OUT / name
        build = FW / ".pio" / "build" / e
        if kind == "hex":
            shutil.copyfile(build / "firmware.hex", dst)
        elif kind == "bin":
            shutil.copyfile(build / "firmware.bin", dst)
        else:
            merge_esp(e, kind, dst)
        manifest["files"][name] = {"env": e, "bytes": dst.stat().st_size,
                                   "sha256": hashlib.sha256(dst.read_bytes()).hexdigest()}
        print(f"  {name}: {dst.stat().st_size} bytes")
    src = (FW / "src" / "PID_TEST.cpp").read_text(encoding="utf-8")
    ver = next((ln.split('"')[1] for ln in src.splitlines() if ln.startswith("#define FW_VERSION")), "?")
    manifest.update(firmware="PID_TEST", version=ver, built=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    manifest_path.write_text(json.dumps(manifest, indent=2))
    print(f"Firmware {ver}: {len(envs)} binaries in {OUT}")


if __name__ == "__main__":
    main(sys.argv[1:])

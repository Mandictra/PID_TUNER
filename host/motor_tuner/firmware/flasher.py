"""
PID Tuner — uploads the bundled PID_TEST firmware to a board.

Runs in a background thread and reports through Qt signals. External tools come from flash_tools/
(see tools/fetch_flash_tools.py); esptool is a Python package built into the app.
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import shutil
import string
import subprocess
import threading
import time
from pathlib import Path

import serial
import serial.tools.list_ports
from PySide6.QtCore import QObject, Signal

from ..paths import firmware_dir, tools_dir
from .boards import (AVR109, AVRDUDE, ESPTOOL, NUCLEO_MSD, STLINK, STM32_DFU, STM32_SERIAL, Board)

_PCT = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*%")
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class FlashError(RuntimeError):
    pass


def _exe(name: str) -> str:
    return name + (".exe" if os.name == "nt" else "")


def tool_path(method: str) -> Path | None:
    """Path of the external tool a method needs (None for esptool / Nucleo copy)."""
    t = tools_dir()
    return {
        AVRDUDE: t / "avrdude" / _exe("avrdude"),
        AVR109: t / "avrdude" / _exe("avrdude"),
        STM32_SERIAL: t / "stm32flash" / _exe("stm32flash"),
        STM32_DFU: t / "dfu-util" / _exe("dfu-util"),
        STLINK: t / "openocd" / "bin" / _exe("openocd"),
    }.get(method)


def method_available(method: str) -> tuple[bool, str]:
    """(usable, reason if not)."""
    if method == ESPTOOL:
        try:
            import esptool  # noqa: F401
        except ImportError:
            return False, "esptool is not installed"
        return True, ""
    if method == NUCLEO_MSD:
        return True, ""
    p = tool_path(method)
    if p and p.is_file():
        return True, ""
    return False, f"{p.name if p else method} is missing from {tools_dir()}"


def firmware_file(board: Board) -> Path:
    return firmware_dir() / board.binary


def find_nucleo_drives() -> list[Path]:
    """Drives that look like an ST-Link mass-storage drive (NODE_F411RE, NUCLEO, DIS_…)."""
    found = []
    if os.name == "nt":
        import ctypes
        bitmask = ctypes.windll.kernel32.GetLogicalDrives()
        for i, letter in enumerate(string.ascii_uppercase):
            if not bitmask & (1 << i) or letter in "AB":
                continue
            root = Path(f"{letter}:\\")
            name_buf = ctypes.create_unicode_buffer(261)
            ok = ctypes.windll.kernel32.GetVolumeInformationW(str(root), name_buf, 261, None, None, None, None, 0)
            label = name_buf.value.upper() if ok else ""
            try:
                has_mbed = (root / "MBED.HTM").exists() or (root / "DETAILS.TXT").exists()
            except OSError:
                has_mbed = False
            if label.startswith(("NODE_", "NUCLEO", "DIS_")) or has_mbed:
                found.append(root)
    return found


class FlashJob(QObject):
    """One upload. Call start(); listen to line / progress / finished."""

    line = Signal(str)
    progress = Signal(int)          # 0..100, or -1 = busy without a percentage
    finished = Signal(bool, str)    # ok, message (new port name for AVR109 / message on error)

    def __init__(self, board: Board, method: str, port: str = "", parent: QObject | None = None):
        super().__init__(parent)
        self.board = board
        self.method = method
        self.port = port
        self._proc: subprocess.Popen | None = None
        self._cancel = False
        self._thread: threading.Thread | None = None
        self.result_port = port

    def start(self):
        self._thread = threading.Thread(target=self._run, name="flash", daemon=True)
        self._thread.start()

    def cancel(self):
        self._cancel = True
        p = self._proc
        if p and p.poll() is None:
            try:
                p.kill()
            except OSError:
                pass

    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    # ── worker ──
    def _run(self):
        try:
            fw = firmware_file(self.board)
            if not fw.is_file():
                raise FlashError(f"Firmware file missing: {fw}")
            ok, why = method_available(self.method)
            if not ok:
                raise FlashError(why)
            self.line.emit(f"Board: {self.board.label}")
            self.line.emit(f"Firmware: {fw.name} ({fw.stat().st_size // 1024} KB)")
            {
                ESPTOOL: self._esptool, AVRDUDE: self._avrdude, AVR109: self._avr109,
                STM32_SERIAL: self._stm32_serial, STM32_DFU: self._dfu, STLINK: self._stlink,
                NUCLEO_MSD: self._nucleo_copy,
            }[self.method](fw)
            if self._cancel:
                raise FlashError("Cancelled")
            self.progress.emit(100)
            self.finished.emit(True, self.result_port)
        except FlashError as e:
            self.finished.emit(False, str(e))
        except Exception as e:  # pragma: no cover - shown in the UI
            self.finished.emit(False, f"{e.__class__.__name__}: {e}")

    def _need_port(self):
        if not self.port:
            raise FlashError("Choose the COM port of the board")

    def _run_tool(self, args: list[str], cwd: Path | None = None, ok_codes=(0,)) -> int:
        self.line.emit("> " + " ".join(f'"{a}"' if " " in a else a for a in args))
        self._proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                      cwd=str(cwd) if cwd else None, creationflags=CREATE_NO_WINDOW)
        buf = bytearray()
        while True:
            ch = self._proc.stdout.read(1)
            if not ch:
                break
            if ch in (b"\n", b"\r"):
                self._emit_text(buf.decode("utf-8", errors="replace"))
                buf.clear()
            else:
                buf.extend(ch)
        if buf:
            self._emit_text(buf.decode("utf-8", errors="replace"))
        code = self._proc.wait()
        self._proc = None
        if self._cancel:
            raise FlashError("Cancelled")
        if code not in ok_codes:
            raise FlashError(f"{Path(args[0]).stem} failed (exit code {code}); see the log above")
        return code

    _last_line = ""

    def _emit_text(self, text: str):
        text = text.rstrip()
        if not text:
            return
        m = _PCT.search(text)
        if m:
            try:
                self.progress.emit(min(100, int(float(m.group(1)))))
            except ValueError:
                pass
            # progress lines repeat a lot: log only every few percent
            if text.split("(")[0] == self._last_line.split("(")[0] and not text.endswith("100 %") \
                    and "100%" not in text:
                self._last_line = text
                return
        self._last_line = text
        self.line.emit(text)

    # ── ESP32 ──
    def _esptool(self, fw: Path):
        self._need_port()
        import esptool
        args = ["--chip", self.board.esp_chip, "--port", self.port, "--baud", "460800",
                "--before", "default-reset", "--after", "hard-reset",
                "write-flash", "-z", "0x0", str(fw)]
        self.line.emit("> esptool " + " ".join(args))
        self.progress.emit(-1)
        writer = _LineWriter(self._emit_text)
        code = 0
        with contextlib.redirect_stdout(writer), contextlib.redirect_stderr(writer):
            try:
                esptool.main(args)
            except SystemExit as e:
                code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
            except Exception as e:
                writer.flush()
                raise FlashError(f"esptool: {e}") from e
        writer.flush()
        if code:
            raise FlashError(f"esptool failed (exit code {code}). Check the port; hold BOOT while connecting.")

    # ── AVR ──
    def _avrdude_args(self, fw: Path, port: str, programmer: str, baud: int) -> list[str]:
        exe = tool_path(AVRDUDE)
        args = [str(exe)]
        conf = exe.parent / "avrdude.conf"
        if conf.is_file():
            args += ["-C", str(conf)]
        return args + ["-p", self.board.avr_mcu, "-c", programmer, "-P", port, "-b", str(baud),
                       "-D", "-U", f"flash:w:{fw}:i"]

    def _avrdude(self, fw: Path):
        self._need_port()
        self.progress.emit(-1)
        self._run_tool(self._avrdude_args(fw, self.port, self.board.avr_programmer, self.board.avr_baud))

    def _avr109(self, fw: Path):
        self._need_port()
        before = {p.device for p in serial.tools.list_ports.comports()}
        self.line.emit(f"Resetting {self.port} into the bootloader (1200 baud touch)…")
        try:
            s = serial.Serial(self.port, 1200)
            s.dtr = False
            time.sleep(0.05)
            s.close()
        except serial.SerialException as e:
            raise FlashError(f"Cannot open {self.port}: {e}")
        boot_port = None
        deadline = time.monotonic() + 8.0
        time.sleep(0.5)
        while time.monotonic() < deadline and not self._cancel:
            now = {p.device for p in serial.tools.list_ports.comports()}
            new = sorted(now - before)
            if new:
                boot_port = new[0]
                break
            time.sleep(0.2)
        if not boot_port:          # some PCs keep the same COM number for the bootloader
            boot_port = self.port
            self.line.emit("No new port appeared; trying the same port")
        self.line.emit(f"Bootloader on {boot_port}")
        time.sleep(0.5)
        self.progress.emit(-1)
        self._run_tool(self._avrdude_args(fw, boot_port, "avr109", 57600))
        self.result_port = self.port

    # ── STM32 ──
    def _stm32_serial(self, fw: Path):
        self._need_port()
        self.progress.emit(-1)
        self._run_tool([str(tool_path(STM32_SERIAL)), "-b", "115200", "-w", str(fw), "-v", "-g", "0x08000000",
                        self.port])
        self.line.emit("Done. Set BOOT0 back to 0 and press RESET, then connect.")

    def _dfu(self, fw: Path):
        self.progress.emit(-1)
        # dfu-util returns 74 when the board leaves DFU before it answers the final status request
        self._run_tool([str(tool_path(STM32_DFU)), "-d", "0483:df11", "-a", "0", "-s", "0x08000000:leave",
                        "-D", str(fw)], ok_codes=(0, 74))

    def _stlink(self, fw: Path):
        exe = tool_path(STLINK)
        scripts = exe.parent.parent / "openocd" / "scripts"
        if not scripts.is_dir():
            scripts = exe.parent.parent / "scripts"
        target = self.board.ocd_target or "stm32f1x"
        fw_arg = str(fw).replace("\\", "/")
        self.progress.emit(-1)
        self._run_tool([str(exe), "-s", str(scripts), "-f", "interface/stlink.cfg",
                        "-c", "set CPUTAPID 0",          # accept CKS32 / GD32 clones
                        "-f", f"target/{target}.cfg",
                        "-c", f"program {{{fw_arg}}} 0x08000000 verify reset exit"])

    def _nucleo_copy(self, fw: Path):
        drives = find_nucleo_drives()
        if not drives:
            raise FlashError("No Nucleo drive (NODE_…) found. Plug the Nucleo in by USB and wait for the drive.")
        drive = drives[0]
        self.line.emit(f"Copying {fw.name} to {drive} …")
        self.progress.emit(-1)
        shutil.copyfile(fw, drive / fw.name)
        # the ST-Link flashes, then the drive disappears and comes back
        deadline = time.monotonic() + 20
        time.sleep(2)
        while time.monotonic() < deadline and not self._cancel:
            fail = drive / "FAIL.TXT"
            try:
                if fail.exists():
                    raise FlashError("ST-Link reports: " + fail.read_text(errors="ignore").strip())
                if drive.exists() and not (drive / fw.name).exists():
                    break
            except OSError:
                pass
            time.sleep(0.5)
        self.line.emit("Firmware copied; the Nucleo restarts with it.")


class _LineWriter(io.TextIOBase):
    """File-like object that hands complete lines (split on \\n and \\r) to a callback."""

    def __init__(self, fn):
        super().__init__()
        self._fn = fn
        self._buf = ""

    def write(self, s):
        self._buf += s
        parts = re.split(r"[\r\n]", self._buf)
        self._buf = parts.pop()
        for p in parts:
            self._fn(p)
        return len(s)

    def flush(self):
        if self._buf:
            self._fn(self._buf)
            self._buf = ""

    def isatty(self):
        return False


def list_ports_with_hints() -> list[tuple[str, str]]:
    """[(device, 'COM5 — USB-SERIAL CH340 (CH340 USB-serial)'), ...], USB devices first."""
    from .boards import usb_hint
    out = []
    for p in sorted(serial.tools.list_ports.comports(), key=lambda p: (p.vid is None, p.device)):
        hint = usb_hint(p.vid, p.pid)
        desc = p.description or ""
        label = f"{p.device} — {desc}" + (f"  [{hint}]" if hint and hint.lower() not in desc.lower() else "")
        out.append((p.device, label))
    return out


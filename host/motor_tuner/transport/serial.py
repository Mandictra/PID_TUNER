"""
PID Tuner — Serial transport

``TextSerialTransport`` speaks the line protocol of ``PID_TEST.cpp``:
    host -> board   <cmd><sel><value>\\n   cmd: T P I D F B M (forward) / p i d f b (reverse)
                                           sel: A (all) or 1..8
    board -> host   "Target:30.00 FL:29.5 FR:30.1 RL:29.8 RR:30.2" every SAMPLE_TIME_MS
It exposes the same async API as the simulator, used by ``QtTransportBridge``:
connect / disconnect / on_telemetry / set_gain / set_target / set_targets_all /
set_pwm / estop / configure.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

import serial
import serial.tools.list_ports

from ..firmware.wiring import BoardInfo, parse_info, parse_motor

ALL_MOTORS = 0xFF

# Canonical gain keys (forward) and their reverse-direction counterparts.
GAIN_PARAMS = ("Kp", "Ki", "Kd", "FF", "Offset")
REVERSE_KEYS = {"Kp": "kp_r", "Ki": "ki_r", "Kd": "kd_r", "FF": "ff_r", "Offset": "offset_r"}
TEXT_GAIN_CMD = {
    "Kp": "P", "Ki": "I", "Kd": "D", "FF": "F", "Offset": "B",
    "kp_r": "p", "ki_r": "i", "kd_r": "d", "ff_r": "f", "offset_r": "b",
}


def wire_key(param: str, direction: str) -> str:
    """Canonical param + direction ('F'/'R') -> transport key ('Kp' / 'kp_r')."""
    return param if direction == "F" else REVERSE_KEYS[param]


# ─── Data Structures ─────────────────────────────────────────────────────

@dataclass
class HandshakeInfo:
    """Board capabilities, inferred from the first telemetry line (or given by the simulator)."""
    n_motors: int
    motor_names: list[str]
    pwm_max: int
    pwm_resolution_bits: int
    cpr: list[int]
    sample_dt: float
    rpm_limit: float
    firmware_version: str
    capabilities: list[str] = field(default_factory=list)
    board: BoardInfo | None = None       # PID_TEST v2: board type and stored wiring (None = v1 firmware)


@dataclass
class TelemetryFrame:
    """One telemetry sample for all motors."""
    timestamp_us: int
    rpm: list[float]
    pwm: list[int]
    error: list[float]
    integral: list[float]
    sequence: int
    target: list[float] | None = None


# ─── Text Protocol (PID_TEST.cpp) ────────────────────────────────────────

class TextSerialTransport:
    """
    Async transport for the PID_TEST.cpp line protocol.

    Motor names are discovered from the first telemetry line; if the board is
    silent the `default_names` are used.
    """

    def __init__(self, port: str, baud: int = 115200, default_names: list[str] | None = None,
                 reset_wait_s: float = 2.0, sample_dt: float = 0.05):
        self.port = port
        self.baud = baud
        self.default_names = default_names or ["FL", "FR", "RL", "RR"]
        self.reset_wait_s = reset_wait_s
        self.sample_dt = sample_dt
        self._serial: Optional[serial.Serial] = None
        self._callback: Optional[Callable[[TelemetryFrame], None]] = None
        self._connected = False
        self._names: list[str] = list(self.default_names)
        self._reader: Optional[asyncio.Task] = None
        self._tx_lock: Optional[asyncio.Lock] = None
        self._t0 = 0.0
        self._seq = 0
        self._buf = bytearray()
        self._board: BoardInfo | None = None
        self._replies: Optional[asyncio.Queue] = None
        self._message_cb: Optional[Callable[[str], None]] = None

    @property
    def is_connected(self) -> bool:
        return self._connected

    async def connect(self) -> HandshakeInfo:
        self._serial = serial.Serial(self.port, self.baud, timeout=0, write_timeout=0.5)
        self._tx_lock = asyncio.Lock()
        self._replies = asyncio.Queue()
        await asyncio.sleep(self.reset_wait_s)          # ESP32 / Uno reset when the port opens
        self._serial.reset_input_buffer()
        self._t0 = time.monotonic()

        # Ask a v2 firmware for its board type and wiring; v1 ignores the line.
        self._board = None
        self._saw_end = False
        self._serial.write(b"#?\n")
        names: list[str] | None = None
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline:
            sample = self._read_sample()
            if sample and names is None:
                names = [k for k in sample if k != "Target"] or None
            if self._board is not None and self._saw_end:
                break                                   # v2 firmware: names and CPR come from #M lines
            if names and self._board is None and time.monotonic() > deadline - 1.5:
                break                                   # v1 firmware: telemetry, no #INFO
            await asyncio.sleep(0.01)

        b = self._board
        if b and b.configured and b.motors:
            self._names = [m[0] for m in b.motors]
        elif names:
            self._names = names
        self._connected = True
        self._reader = asyncio.create_task(self._read_loop())
        n = len(self._names)
        if b:
            cpr = [int(round(m[1])) for m in b.motors] if b.configured and b.motors else [748] * n
            return HandshakeInfo(
                n_motors=n, motor_names=list(self._names), pwm_max=b.pwm_max, pwm_resolution_bits=8,
                cpr=cpr, sample_dt=b.sample_ms / 1000.0, rpm_limit=b.rpm_limit,
                firmware_version=b.label, capabilities=["velocity", "open_loop", "reverse_gains", "wiring"],
                board=b,
            )
        return HandshakeInfo(
            n_motors=n, motor_names=list(self._names), pwm_max=255, pwm_resolution_bits=8,
            cpr=[748] * n, sample_dt=self.sample_dt, rpm_limit=120.0,
            firmware_version="PID_TEST (text protocol)",
            capabilities=["velocity", "open_loop", "reverse_gains"],
        )

    async def disconnect(self):
        if self._serial and self._serial.is_open:
            try:
                self._serial.write(b"TA0\n")
                self._serial.flush()
            except Exception:
                pass
        self._connected = False
        if self._reader:
            self._reader.cancel()
            try:
                await self._reader
            except (asyncio.CancelledError, Exception):
                pass
        if self._serial:
            try:
                self._serial.close()
            except Exception:
                pass

    def on_telemetry(self, callback: Callable[[TelemetryFrame], None]):
        self._callback = callback

    def on_message(self, callback: Callable[[str], None] | None):
        """Lines from the board that are not telemetry (#INFO, #ERR, boot messages)."""
        self._message_cb = callback

    # ─── Commands ──
    @staticmethod
    def _sel(motor: int) -> str:
        return "A" if motor == ALL_MOTORS else str(motor + 1)

    async def _send(self, line: str):
        if not self._serial or not self._serial.is_open:
            raise RuntimeError("Not connected")
        async with self._tx_lock:
            self._serial.write((line + "\n").encode("ascii"))
            await asyncio.sleep(0.01)                    # keep under the ESP32 RX buffer

    async def set_gain(self, motor: int, param: str, value: float):
        if param not in TEXT_GAIN_CMD:
            raise ValueError(f"Unknown param: {param}")
        await self._send(f"{TEXT_GAIN_CMD[param]}{self._sel(motor)}{value:.4f}")

    async def set_target(self, motor: int, rpm: float):
        await self._send(f"T{self._sel(motor)}{rpm:.2f}")

    async def set_targets_all(self, rpm: float):
        await self.set_target(ALL_MOTORS, rpm)

    async def set_pwm(self, motor: int, pwm: int):
        await self._send(f"M{self._sel(motor)}{int(pwm)}")

    async def estop(self):
        if self._serial and self._serial.is_open:
            self._serial.write(b"TA0\n")                 # bypass the queue: immediate

    async def configure(self, config_id: int, value: float):
        pass  # not supported by the text firmware

    async def send_config(self, lines: list[str], timeout: float = 1.5) -> list[tuple[str, str]]:
        """Send '#' configuration lines one by one and wait for each reply (#OK / #ERR … / #SAVED).
        Returns [(line, reply)], reply '' when the board did not answer."""
        out = []
        for line in lines:
            while not self._replies.empty():
                self._replies.get_nowait()
            await self._send(line)
            reply = ""
            errs = []
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                try:
                    r = await asyncio.wait_for(self._replies.get(), timeout=max(0.01, end - time.monotonic()))
                except asyncio.TimeoutError:
                    break
                if r.startswith("#ERR"):
                    errs.append(r)
                    if not line.startswith(("#C", "#W")):
                        break
                    end = min(end, time.monotonic() + 0.3)   # more #ERR lines may follow
                    continue
                if r.startswith(("#OK", "#SAVED")):
                    reply = r
                    break
            out.append((line, "\n".join(errs) if errs else reply))
        return out

    async def query_board(self, timeout: float = 2.0) -> BoardInfo | None:
        self._board = None
        self._saw_end = False
        await self._send("#?")
        end = time.monotonic() + timeout
        while time.monotonic() < end and not self._saw_end:
            await asyncio.sleep(0.02)
        return self._board

    # ─── Reading ──
    _saw_end = False

    def _read_sample(self) -> dict | None:
        """Return the newest complete telemetry line as a dict, if any; handle '#' replies."""
        data = self._serial.read(self._serial.in_waiting or 0)
        if data:
            self._buf.extend(data)
        sample = None
        while b"\n" in self._buf:
            raw, _, rest = self._buf.partition(b"\n")
            self._buf = bytearray(rest)
            text = raw.decode("utf-8", errors="ignore").strip()
            if text.startswith("#"):
                self._handle_hash(text)
                continue
            parsed = parse_text_telemetry(text)
            if parsed:
                sample = parsed
                if self._connected:
                    self._emit(parsed)
            elif text and self._message_cb:
                self._message_cb(text)
        return sample

    def _handle_hash(self, text: str):
        info = parse_info(text)
        if info:
            self._board = info
            self._saw_end = False
        elif text.startswith("#M") and self._board is not None:
            m = parse_motor(text)
            if m:
                idx, name, cpr, w = m
                while len(self._board.motors) <= idx:
                    self._board.motors.append(("", 0.0, None))
                self._board.motors[idx] = (name, cpr, w)
        elif text.startswith("#END"):
            self._saw_end = True
        elif self._replies is not None and text.startswith(("#OK", "#ERR", "#SAVED")):
            self._replies.put_nowait(text)
        if self._message_cb and text.startswith(("#ERR", "#SAVED")):
            self._message_cb(text)

    def _emit(self, sample: dict):
        if not self._callback:
            return
        rpm = [float(sample.get(n, 0.0)) for n in self._names]
        tgt = float(sample.get("Target", 0.0))
        self._seq = (self._seq + 1) & 0xFFFF
        self._callback(TelemetryFrame(
            timestamp_us=int((time.monotonic() - self._t0) * 1e6),
            rpm=rpm, pwm=[0] * len(rpm), error=[tgt - r for r in rpm],
            integral=[0.0] * len(rpm), sequence=self._seq, target=[tgt] * len(rpm),
        ))

    async def _read_loop(self):
        while self._connected:
            try:
                self._read_sample()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # port vanished (USB unplugged, board reset)
                self._connected = False
                raise ConnectionError(f"Serial read failed: {e}") from e
            await asyncio.sleep(0.005)


def parse_text_telemetry(line: str) -> dict | None:
    """Parse 'Target:30.0 FL:29.5 ...' into {'Target': 30.0, 'FL': 29.5, ...}."""
    line = line.strip()
    if not line.startswith("Target"):
        return None
    out = {}
    for part in line.split():
        key, sep, val = part.partition(":")
        if sep:
            try:
                out[key] = float(val)
            except ValueError:
                return None
    return out if len(out) >= 2 else None


# ─── Port Discovery ──────────────────────────────────────────────────────

def list_serial_ports() -> list[dict]:
    """Available serial ports, most likely microcontroller first."""
    ports = []
    for p in serial.tools.list_ports.comports():
        ports.append({"device": p.device, "description": p.description, "hwid": p.hwid,
                      "vid": p.vid, "pid": p.pid})
    # USB devices (have a VID) before legacy/Bluetooth ports
    ports.sort(key=lambda d: (d["vid"] is None, d["device"]))
    return ports

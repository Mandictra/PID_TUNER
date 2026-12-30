"""
PID Tuner — Qt Transport Bridge

Runs an async transport (serial or simulation) on an
asyncio loop in a background thread and exposes it to the GUI as Qt signals.

Signals are emitted directly from the worker thread; Qt delivers them to
receivers in the GUI thread through queued connections. Background procedures
(autotune, step test) subscribe with ``add_listener`` and receive every frame
in the transport thread.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Callable, Optional

from PySide6.QtCore import QObject, Signal

from .serial import ALL_MOTORS, HandshakeInfo, TelemetryFrame


class QtTransportBridge(QObject):
    """Qt-compatible wrapper for an async transport."""

    telemetry_received = Signal(object)  # TelemetryFrame
    handshake_complete = Signal(object)  # HandshakeInfo
    connected = Signal()
    connection_lost = Signal(str)        # reason
    error_occurred = Signal(str)
    board_message = Signal(str)          # non-telemetry lines from the board (#ERR, boot text)

    def __init__(self, transport, description: str = ""):
        super().__init__()
        self._transport = transport
        self.description = description
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._stop_event: Optional[asyncio.Event] = None
        self._running = False
        self._connected = False
        self._listeners: list[Callable[[TelemetryFrame], None]] = []
        self._listeners_lock = threading.Lock()
        self.handshake: Optional[HandshakeInfo] = None
        self._transport.on_telemetry(self._on_frame)
        if hasattr(self._transport, "on_message"):
            self._transport.on_message(self.board_message.emit)

    # ─── lifecycle ──
    @property
    def transport(self):
        return self._transport

    def start(self):
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._run_loop, name="transport", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 3.0):
        """Disconnect (motors are stopped by the transport) and join the thread."""
        if not self._running:
            return
        self._running = False
        loop, ev = self._loop, self._stop_event
        if loop and ev and loop.is_running():
            loop.call_soon_threadsafe(ev.set)
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout)
        self._thread = None

    def is_connected(self) -> bool:
        return self._connected

    def _run_loop(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._stop_event = asyncio.Event()
        try:
            loop.run_until_complete(self._session())
        finally:
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            loop.close()
            self._loop = None

    async def _session(self):
        reason = "stopped"
        try:
            info = await self._transport.connect()
            self.handshake = info
            self._connected = True
            self.handshake_complete.emit(info)
            self.connected.emit()
            # Wait until asked to stop or the transport drops.
            while self._running and getattr(self._transport, "is_connected", True):
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=0.2)
                except asyncio.TimeoutError:
                    pass
            if self._running:
                reason = "device stopped responding"
        except Exception as e:  # serial port missing, handshake failed, ...
            reason = str(e) or e.__class__.__name__
            self.error_occurred.emit(reason)
        finally:
            was_connected = self._connected
            self._connected = False
            try:
                await asyncio.wait_for(self._transport.disconnect(), timeout=2.0)
            except Exception:
                pass
            if was_connected or self._running:
                self.connection_lost.emit(reason)
            self._running = False

    # ─── telemetry ──
    def _on_frame(self, frame: TelemetryFrame):
        self.telemetry_received.emit(frame)
        with self._listeners_lock:
            listeners = list(self._listeners)
        for fn in listeners:
            try:
                fn(frame)
            except Exception:
                pass

    def add_listener(self, fn: Callable[[TelemetryFrame], None]):
        with self._listeners_lock:
            self._listeners.append(fn)

    def remove_listener(self, fn: Callable[[TelemetryFrame], None]):
        with self._listeners_lock:
            if fn in self._listeners:
                self._listeners.remove(fn)

    # ─── thread-safe commands ──
    def _submit(self, coro_fn, *args):
        loop = self._loop
        if not (loop and loop.is_running() and self._connected):
            return None
        fut = asyncio.run_coroutine_threadsafe(coro_fn(*args), loop)
        fut.add_done_callback(self._report_error)
        return fut

    def _report_error(self, fut):
        try:
            exc = fut.exception()
        except Exception:
            return
        if exc is not None:
            self.error_occurred.emit(f"Command failed: {exc}")

    def set_gain(self, motor: int, param: str, value: float):
        return self._submit(self._transport.set_gain, motor, param, float(value))

    def set_target(self, motor: int, rpm: float):
        return self._submit(self._transport.set_target, motor, float(rpm))

    def set_targets_all(self, rpm: float):
        return self._submit(self._transport.set_target, ALL_MOTORS, float(rpm))

    def set_pwm(self, motor: int, pwm: int):
        return self._submit(self._transport.set_pwm, motor, int(pwm))

    def estop(self):
        return self._submit(self._transport.estop)

    def configure(self, config_id: int, value: float):
        return self._submit(self._transport.configure, config_id, float(value))

    def supports_wiring(self) -> bool:
        return hasattr(self._transport, "send_config")

    def send_config(self, lines: list[str]):
        """concurrent.futures.Future -> [(line, reply)]; None if not connected."""
        loop = self._loop
        if not (loop and loop.is_running() and self._connected and self.supports_wiring()):
            return None
        return asyncio.run_coroutine_threadsafe(self._transport.send_config(lines), loop)

    def query_board(self):
        loop = self._loop
        if not (loop and loop.is_running() and self._connected and self.supports_wiring()):
            return None
        return asyncio.run_coroutine_threadsafe(self._transport.query_board(), loop)

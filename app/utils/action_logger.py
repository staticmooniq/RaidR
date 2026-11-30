"""Real-time dual-stream action logger for RaidR.

Provides instantaneous, zero-delay log streaming for the UI:
- Simple stream: Clean, human-friendly milestones (simple asf).
- Detailed stream: Micro-actions (looking for template, clicked, waiting, completed).
"""
from __future__ import annotations

import datetime
import threading
import time
from typing import Callable, List, Optional


class ActionLogger:
    _instance: Optional[ActionLogger] = None
    _lock = threading.Lock()

    def __init__(self):
        self._listeners: List[Callable[[str, bool], None]] = []
        self._simple_history: List[str] = []
        self._detailed_history: List[str] = []
        self._max_history = 3000
        self._last_look_key = ""
        self._last_look_time = 0.0

    @classmethod
    def get(cls) -> ActionLogger:
        with cls._lock:
            if cls._instance is None:
                cls._instance = ActionLogger()
            return cls._instance

    def add_listener(self, callback: Callable[[str, bool], None]) -> None:
        with self._lock:
            if callback not in self._listeners:
                self._listeners.append(callback)

    def remove_listener(self, callback: Callable[[str, bool], None]) -> None:
        with self._lock:
            if callback in self._listeners:
                self._listeners.remove(callback)

    def emit(self, text: str, *, detailed: bool = False) -> None:
        """
        Emit a log message immediately to registered listeners and histories.
        detailed=False: High-level milestone (added to simple & detailed).
        detailed=True: Fine-grained action (added only to detailed).
        """
        now_str = datetime.datetime.now().strftime('%H:%M:%S')
        line = f"[{now_str}] {text}"

        with self._lock:
            if not detailed:
                self._simple_history.append(line)
                if len(self._simple_history) > self._max_history:
                    self._simple_history.pop(0)
            self._detailed_history.append(line)
            if len(self._detailed_history) > self._max_history:
                self._detailed_history.pop(0)
            listeners = list(self._listeners)

        for cb in listeners:
            try:
                cb(line, detailed)
            except Exception:
                pass

    def emit_looking(self, target: str, *, region: str = '') -> None:
        """Debounced 'Looking for <target>...' event."""
        now = time.monotonic()
        key = f"{target}:{region}"
        with self._lock:
            if key == self._last_look_key and (now - self._last_look_time) < 1.0:
                return
            self._last_look_key = key
            self._last_look_time = now
        extra = f" in {region}" if region else ""
        self.emit(f"Looking for {target}{extra}...", detailed=True)

    def emit_found(self, target: str, x: int, y: int, conf: float = 0.0) -> None:
        conf_str = f" [conf={conf:.2f}]" if conf > 0 else ""
        self.emit(f"Found {target} at ({x}, {y}){conf_str}", detailed=True)

    def emit_clicked(self, x: int, y: int, label: str = '') -> None:
        lbl = f" ({label})" if label else ""
        self.emit(f"Clicked{lbl} at ({x}, {y})", detailed=True)

    def emit_waiting(self, seconds: float, reason: str = '') -> None:
        rsn = f" for {reason}" if reason else ""
        self.emit(f"Waiting {seconds:.1f}s{rsn}...", detailed=True)

    def emit_completed(self, phase: str) -> None:
        self.emit(f"Completed {phase}.", detailed=True)

    def get_history(self, detailed: bool = False) -> List[str]:
        with self._lock:
            return list(self._detailed_history if detailed else self._simple_history)

    def clear(self) -> None:
        with self._lock:
            self._simple_history.clear()
            self._detailed_history.clear()
            self._last_look_key = ""
            self._last_look_time = 0.0

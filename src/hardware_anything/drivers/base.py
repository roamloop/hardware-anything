"""Base driver contract, freshness verifier, and hardware-agnostic safety guard."""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional

from ..protocol import DeviceHaltedError, ReceiptLedger, SafetyEnvelope


@dataclass
class FreshnessResult:
    fresh: bool
    reason: str
    frame_hash: str
    age_ms: int
    delta_bytes: int


class FreshnessMonitor:
    """Detects 'connected but frozen/replayed' sensor streams (e.g., stuck USB cameras)."""

    def __init__(self, max_age_ms: int = 5000, max_identical_frames: int = 2) -> None:
        self.max_age_ms = max_age_ms
        self.max_identical_frames = max_identical_frames
        self._last_hash: Optional[str] = None
        self._last_ts_ms: Optional[int] = None
        self._identical_streak: int = 0

    def evaluate(
        self,
        payload: bytes,
        captured_ts_ms: int,
        now_ms: Optional[int] = None,
        allow_static_scene: bool = False,
    ) -> FreshnessResult:
        now = now_ms if now_ms is not None else int(time.time() * 1000)
        age_ms = max(0, now - captured_ts_ms)
        h = hashlib.sha256(payload).hexdigest()[:16]
        if not payload:
            return FreshnessResult(False, "empty_frame", h, age_ms, 0)
        if captured_ts_ms > now:
            return FreshnessResult(False, "future_timestamp", h, age_ms, 0)
        if self._last_ts_ms is not None and captured_ts_ms < self._last_ts_ms:
            return FreshnessResult(False, "clock_regression", h, age_ms, 0)
        if age_ms > self.max_age_ms:
            return FreshnessResult(False, "stale_frame_exceeded_max_age", h, age_ms, 0)

        if h == self._last_hash:
            self._identical_streak += 1
        else:
            self._identical_streak = 0

        delta = 0 if h == self._last_hash else len(payload)
        self._last_hash = h
        self._last_ts_ms = captured_ts_ms

        if not allow_static_scene and self._identical_streak >= self.max_identical_frames:
            return FreshnessResult(False, "frozen_or_replayed_stream", h, age_ms, delta)
        return FreshnessResult(True, "fresh", h, age_ms, delta)


class GuardedDevice:
    """Wraps any driver with endpoint safety limits, latching E-stop, and write-ahead receipt ledger."""

    def __init__(
        self,
        device_id: str,
        envelope: SafetyEnvelope,
        ledger: ReceiptLedger,
    ) -> None:
        self.device_id = device_id
        self.envelope = envelope
        self.ledger = ledger
        self.estopped = False

    def estop(self, command_id: str, reason: str = "operator_or_agent_estop") -> Dict[str, Any]:
        self.estopped = True
        self._hardware_cut_power()
        self.ledger.begin_in_flight(command_id, self.device_id, "estop", {"reason": reason})
        return self.ledger.finalize(command_id, "estopped", {"estopped": True, "reason": reason})

    def reset_estop(self, command_id: str, operator_confirm: bool = False) -> Dict[str, Any]:
        if not operator_confirm:
            raise DeviceHaltedError("reset_estop requires operator_confirm=True")
        self.estopped = False
        self.ledger.begin_in_flight(command_id, self.device_id, "reset_estop", {"operator_confirm": True})
        return self.ledger.finalize(command_id, "completed", {"estopped": False})

    def _hardware_cut_power(self) -> None:
        return None

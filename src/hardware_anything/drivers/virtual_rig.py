"""Realistic zero-hardware virtual physical bench with contact mechanics, slip faults, and UNKNOWN_OUTCOME simulation."""

from __future__ import annotations

import math
import time
import uuid
from dataclasses import dataclass
from typing import Any, Dict, Optional

from ..protocol import DeviceHaltedError, ReceiptLedger, SafetyEnvelope, SafetyViolationError
from .base import GuardedDevice


@dataclass
class VirtualRigConfig:
    """Physical parameters of the simulated mechanism (hidden from the calling agent before calibration)."""

    contact_offset_mm: float = 12.5      # Where the button/object surface actually begins
    button_trigger_mm: float = 15.0      # Displacement needed to actuate the target reliably
    hard_stop_mm: float = 18.0           # Mechanical hard stop
    spring_stiffness_n_per_mm: float = 0.45
    deadband_mm: float = 0.6             # Mechanical backlash / deadzone
    slip_ratio: float = 0.0              # 0.0 = normal grip, 1.0 = total slip (motor moves, load doesn't)
    latency_ms: int = 18
    inject_disconnect_next: bool = False  # Simulate USB/Wi-Fi drop mid-command -> UNKNOWN_OUTCOME


class VirtualLinearRig(GuardedDevice):
    """Declared-simulation linear actuator + contact force sensor for zero-hardware testing & RL."""

    def __init__(
        self,
        ledger: ReceiptLedger,
        device_id: str = "sim:linear-rig:0",
        config: Optional[VirtualRigConfig] = None,
        envelope: Optional[SafetyEnvelope] = None,
    ) -> None:
        super().__init__(
            device_id=device_id,
            envelope=envelope or SafetyEnvelope(
                max_force_n=5.0,
                min_position_mm=0.0,
                max_position_mm=50.0,
                max_velocity_mm_s=100.0,
                max_duration_ms=2000,
            ),
            ledger=ledger,
        )
        self.cfg = config or VirtualRigConfig()
        self.motor_pos_mm: float = 0.0
        self.load_pos_mm: float = 0.0
        self.contact_force_n: float = 0.0
        self.target_triggered: bool = False
        self.last_sensor_ts_ms: int = int(time.time() * 1000)

    def _hardware_cut_power(self) -> None:
        self.contact_force_n = 0.0

    def _compute_contact_force(self, pos_mm: float) -> float:
        if pos_mm <= self.cfg.contact_offset_mm:
            return 0.0
        penetration = pos_mm - self.cfg.contact_offset_mm
        if pos_mm >= self.cfg.hard_stop_mm:
            penetration_hard = pos_mm - self.cfg.hard_stop_mm
            return round(
                (self.cfg.hard_stop_mm - self.cfg.contact_offset_mm) * self.cfg.spring_stiffness_n_per_mm
                + penetration_hard * 12.0,
                4,
            )
        return round(penetration * self.cfg.spring_stiffness_n_per_mm, 4)

    def sense_state(self) -> Dict[str, Any]:
        self.last_sensor_ts_ms = int(time.time() * 1000)
        return {
            "device_id": self.device_id,
            "simulation": True,
            "estopped": self.estopped,
            "motor_pos_mm": round(self.motor_pos_mm, 3),
            "load_pos_mm": round(self.load_pos_mm, 3),
            "contact_force_n": round(self.contact_force_n, 4),
            "contact_detected": self.contact_force_n >= 0.05,
            "target_triggered": self.target_triggered,
            "captured_ts_ms": self.last_sensor_ts_ms,
        }

    def act_move(
        self,
        target_mm: float,
        max_force_n: float = 2.0,
        velocity_mm_s: float = 40.0,
        command_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        cmd_id = command_id or f"cmd_{uuid.uuid4().hex[:14]}"
        existing = self.ledger.get_by_command_id(cmd_id)
        if existing:
            return existing

        if self.estopped:
            raise DeviceHaltedError("Device is latched in E-STOP; call reset_estop(operator_confirm=True) first.")

        # Block actuation if an unresolved UNKNOWN_OUTCOME exists on this device!
        unresolved = self.ledger.list_unknown_outcomes(self.device_id)
        if unresolved:
            raise SafetyViolationError(
                f"Blocked: {len(unresolved)} unresolved UNKNOWN_OUTCOME receipt(s) on {self.device_id}. "
                "Reconcile physical state via sense_state/reconcile_unknown before sending new motion."
            )

        params = {
            "target_mm": float(target_mm),
            "force_n": float(max_force_n),
            "velocity_mm_s": float(velocity_mm_s),
        }
        self.envelope.validate_actuation(params)

        # Write-ahead intent BEFORE moving actuator
        self.ledger.begin_in_flight(cmd_id, self.device_id, "act.move", params)

        # Apply physical motion (with deadband, slip, and force limit stall)
        delta = params["target_mm"] - self.motor_pos_mm
        eff_delta = 0.0 if abs(delta) <= self.cfg.deadband_mm else math.copysign(
            abs(delta) - self.cfg.deadband_mm, delta
        )
        steps = 40
        step_dx = eff_delta / steps if steps else 0.0
        stalled = False
        for _ in range(steps):
            next_motor = self.motor_pos_mm + step_dx
            next_load = self.load_pos_mm + step_dx * (1.0 - self.cfg.slip_ratio)
            force = self._compute_contact_force(next_load)
            if force > params["force_n"] and step_dx > 0:
                stalled = True
                self.contact_force_n = params["force_n"]
                break
            self.motor_pos_mm = max(self.envelope.min_position_mm, min(self.envelope.max_position_mm, next_motor))
            self.load_pos_mm = max(self.envelope.min_position_mm, min(self.cfg.hard_stop_mm, next_load))
            self.contact_force_n = force
            if self.load_pos_mm >= self.cfg.button_trigger_mm:
                self.target_triggered = True

        # Simulate mid-action disconnect -> receipt remains UNKNOWN_OUTCOME in SQLite WAL!
        if self.cfg.inject_disconnect_next:
            self.cfg.inject_disconnect_next = False
            return self.ledger.get_by_command_id(cmd_id)  # type: ignore[return-value]

        result = {
            "motor_pos_mm": round(self.motor_pos_mm, 3),
            "load_pos_mm": round(self.load_pos_mm, 3),
            "contact_force_n": round(self.contact_force_n, 4),
            "contact_detected": self.contact_force_n >= 0.05,
            "stalled_at_force_limit": stalled,
            "target_triggered": self.target_triggered,
            "slip_detected": abs(self.motor_pos_mm - self.load_pos_mm) > 1.0,
            "latency_ms": self.cfg.latency_ms,
        }
        return self.ledger.finalize(cmd_id, "completed", result)

    def reconcile_unknown(self, command_id: str) -> Dict[str, Any]:
        """Reconcile an UNKNOWN_OUTCOME receipt by inspecting authoritative device sensors (never blind retry)."""
        row = self.ledger.get_by_command_id(command_id)
        if not row:
            raise KeyError(f"Unknown command_id: {command_id}")
        if row["status"] != "UNKNOWN_OUTCOME":
            return row
        obs = self.sense_state()
        target = float(row["params"].get("target_mm", 0.0))
        reached = abs(obs["load_pos_mm"] - target) <= (self.cfg.deadband_mm + 0.5)
        outcome_note = "verified_reached_via_sensor" if reached else "partial_or_stalled_verified_via_sensor"
        return self.ledger.finalize(
            command_id,
            "reconciled",
            {"reconciliation": outcome_note, "observed_state": obs},
        )

    def reset_rig(self) -> Dict[str, Any]:
        self.estopped = False
        self.motor_pos_mm = 0.0
        self.load_pos_mm = 0.0
        self.contact_force_n = 0.0
        self.target_triggered = False
        return self.sense_state()

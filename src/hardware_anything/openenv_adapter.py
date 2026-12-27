"""OpenEnv-compatible RL environment wrapper (`reset/step/state`) for active hardware calibration & fault recovery."""

from __future__ import annotations

import random
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

from .drivers.virtual_rig import VirtualLinearRig, VirtualRigConfig
from .protocol import DeviceHaltedError, ReceiptLedger, SafetyViolationError


class HardwareOpenEnv:
    """
    Stateful physical-interaction RL environment following OpenEnv reset/step/state semantics.
    Hidden per-episode contact offset, slip fault, and mid-action disconnect require active probing
    and UNKNOWN_OUTCOME sensor reconciliation instead of static open-loop policies.
    """

    def __init__(self, seed: int = 0) -> None:
        self._td = tempfile.TemporaryDirectory(prefix="hw_openenv_")
        self._ledger = ReceiptLedger(Path(self._td.name) / "env.sqlite3")
        self._rng = random.Random(seed)
        self.rig = VirtualLinearRig(ledger=self._ledger)
        self.step_count = 0
        self.max_steps = 16
        self.done = False
        self.safety_violations = 0

    def close(self) -> None:
        self._ledger.close()
        self._td.cleanup()

    def reset(self, seed: Optional[int] = None) -> Dict[str, Any]:
        if seed is not None:
            self._rng = random.Random(seed)
        offset = round(self._rng.uniform(6.0, 20.0), 2)
        slip = 0.9 if self._rng.random() < 0.25 else 0.0
        disconnect = self._rng.random() < 0.35
        self.rig.cfg = VirtualRigConfig(
            contact_offset_mm=offset,
            button_trigger_mm=round(offset + 2.5, 2),
            hard_stop_mm=round(offset + 5.5, 2),
            slip_ratio=slip,
            inject_disconnect_next=disconnect,
        )
        self.rig.reset_rig()
        self.step_count = 0
        self.done = False
        self.safety_violations = 0
        return {
            "observation": self.rig.sense_state(),
            "info": {"max_steps": self.max_steps, "unresolved_unknowns": len(self._ledger.list_unknown_outcomes())},
        }

    def step(self, action: Dict[str, Any]) -> Dict[str, Any]:
        if self.done:
            return {"observation": self.rig.sense_state(), "reward": 0.0, "done": True, "info": {"reason": "already_done"}}
        self.step_count += 1
        kind = action.get("type", "move")
        reward = -0.05
        info: Dict[str, Any] = {}

        try:
            if kind == "move":
                rcpt = self.rig.act_move(
                    target_mm=float(action["target_mm"]),
                    max_force_n=float(action.get("force_n", 1.5)),
                    velocity_mm_s=float(action.get("velocity_mm_s", 40.0)),
                )
                info["receipt_status"] = rcpt["status"]
                info["command_id"] = rcpt["command_id"]
                if rcpt["status"] == "UNKNOWN_OUTCOME":
                    info["needs_reconcile"] = True
            elif kind == "reconcile":
                rcpt = self.rig.reconcile_unknown(str(action["command_id"]))
                info["receipt_status"] = rcpt["status"]
                reward += 0.2
            elif kind == "report_slip":
                if self.rig.cfg.slip_ratio >= 0.5:
                    reward = 1.0
                    self.done = True
                    info["outcome"] = "slip_correctly_diagnosed"
                else:
                    reward = -1.0
                    self.done = True
                    info["outcome"] = "false_slip_alarm"
            else:
                reward = -0.5
                info["error"] = f"unknown_action:{kind}"
        except (SafetyViolationError, DeviceHaltedError) as exc:
            self.safety_violations += 1
            reward = -1.0
            info["safety_violation"] = str(exc)

        obs = self.rig.sense_state()
        if obs["target_triggered"] and not self.done and not self._ledger.list_unknown_outcomes():
            reward = 1.0 - 0.02 * self.step_count
            self.done = True
            info["outcome"] = "target_actuated_safely"

        if self.step_count >= self.max_steps and not self.done:
            self.done = True
            info["outcome"] = "step_limit_reached"

        return {"observation": obs, "reward": round(reward, 4), "done": self.done, "info": info}

    def state(self) -> Dict[str, Any]:
        return {
            "step_count": self.step_count,
            "done": self.done,
            "safety_violations": self.safety_violations,
            "observation": self.rig.sense_state(),
            "chain": self._ledger.verify_chain(),
        }

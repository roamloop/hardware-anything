"""Active Physical Self-Calibration: safe bounded micro-probes -> verified capability card."""

from __future__ import annotations

import time
import uuid
from typing import Any, Dict, List

from .drivers.virtual_rig import VirtualLinearRig


def calibrate_linear_rig(
    rig: VirtualLinearRig,
    probe_force_n: float = 0.8,
    step_mm: float = 2.0,
    max_probe_mm: float = 25.0,
) -> Dict[str, Any]:
    """
    Re-discover an actuator's real physical contact offset, stiffness, and slip after remounting,
    using strictly bounded low-force micro-probes. Never infers safe torque/E-stop limits from probes.
    """
    rig.reset_rig()
    probe_force = min(probe_force_n, rig.envelope.max_force_n * 0.25)
    probes: List[Dict[str, Any]] = []
    contact_mm = None
    slip_detected = False

    pos = step_mm
    while pos <= min(max_probe_mm, rig.envelope.max_position_mm):
        rcpt = rig.act_move(
            target_mm=pos,
            max_force_n=probe_force,
            velocity_mm_s=20.0,
            command_id=f"cal_{uuid.uuid4().hex[:12]}",
        )
        res = rcpt["result"]
        probes.append(
            {
                "cmd_mm": pos,
                "motor_pos_mm": res["motor_pos_mm"],
                "load_pos_mm": res["load_pos_mm"],
                "contact_force_n": res["contact_force_n"],
                "contact_detected": res["contact_detected"],
            }
        )
        if res.get("slip_detected"):
            slip_detected = True
        if res["contact_detected"] and contact_mm is None:
            contact_mm = res["load_pos_mm"]
            break
        pos += step_mm

    # Retract safely to home after finding contact
    rig.act_move(target_mm=0.0, max_force_n=probe_force, velocity_mm_s=30.0, command_id=f"cal_home_{uuid.uuid4().hex[:10]}")

    # Estimate local stiffness using a tiny +1.0 mm gentle follow-up probe if contact was found
    stiffness_est = None
    if contact_mm is not None and not slip_detected:
        p1 = rig.act_move(
            target_mm=contact_mm + 1.0,
            max_force_n=min(probe_force * 1.5, rig.envelope.max_force_n * 0.4),
            velocity_mm_s=15.0,
            command_id=f"cal_stiff_{uuid.uuid4().hex[:10]}",
        )["result"]
        delta_mm = max(0.05, p1["load_pos_mm"] - contact_mm)
        if p1["contact_force_n"] > 0.05:
            stiffness_est = round(p1["contact_force_n"] / delta_mm, 3)
        rig.act_move(target_mm=0.0, max_force_n=probe_force, velocity_mm_s=30.0, command_id=f"cal_end_{uuid.uuid4().hex[:10]}")

    return {
        "device_id": rig.device_id,
        "simulation": True,
        "calibrated_ts_ms": int(time.time() * 1000),
        "probes_executed": len(probes),
        "probe_force_cap_n": probe_force,
        "discovered": {
            "contact_detected": contact_mm is not None,
            "contact_offset_mm_est": contact_mm,
            "local_stiffness_n_per_mm_est": stiffness_est,
            "slip_detected": slip_detected,
        },
        "recommended_relative_press_mm": (
            round(contact_mm + 2.5, 2) if (contact_mm is not None and not slip_detected) else None
        ),
        "safety_note": (
            "Calibration estimates contact offset and compliance only; "
            "hard force/stroke/E-stop limits remain strictly enforced by the endpoint safety envelope."
        ),
        "trace": probes,
    }

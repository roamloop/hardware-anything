"""Feetech STS3215 / LeRobot SO-101 serial bus packet builder & pre-move safety validator (zero external deps)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List

from ..protocol import SafetyViolationError

HEADER = bytes([0xFF, 0xFF])
INST_PING = 0x01
INST_READ = 0x02
INST_WRITE = 0x03
ADDR_TORQUE_ENABLE = 0x28
ADDR_GOAL_POSITION = 0x2A
ADDR_PRESENT_POSITION = 0x38


@dataclass(frozen=True)
class ServoLimits:
    """Per-joint soft & hard bounds to prevent unexpected first-move jumps (e.g., SO-101 calibration drift)."""

    min_tick: int = 512
    max_tick: int = 3584
    max_step_ticks: int = 400
    max_speed_ticks_s: int = 1200


def sts3215_checksum(body: bytes) -> int:
    return (~sum(body)) & 0xFF


def build_sts3215_packet(servo_id: int, instruction: int, params: List[int]) -> bytes:
    if not (0 <= servo_id <= 253):
        raise SafetyViolationError(f"Invalid STS3215 servo_id: {servo_id}")
    length = len(params) + 2
    body = bytes([servo_id, length, instruction, *params])
    return HEADER + body + bytes([sts3215_checksum(body)])


def build_safe_goal_position_packet(
    servo_id: int,
    present_tick: int,
    target_tick: int,
    speed_ticks_s: int = 400,
    limits: ServoLimits = ServoLimits(),
) -> Dict[str, object]:
    """
    Validate a Feetech STS3215 goal position against per-joint envelope and max single-step jump
    before emitting raw wire bytes (prevents dangerous first-move jumps after remount/recalibration).
    """
    if not (limits.min_tick <= target_tick <= limits.max_tick):
        raise SafetyViolationError(
            f"servo {servo_id}: target_tick={target_tick} outside [{limits.min_tick}, {limits.max_tick}]"
        )
    jump = abs(target_tick - present_tick)
    if jump > limits.max_step_ticks:
        raise SafetyViolationError(
            f"servo {servo_id}: single-step jump {jump} ticks exceeds max_step_ticks={limits.max_step_ticks} "
            "(re-check zero calibration before commanding large jump)"
        )
    if not (1 <= speed_ticks_s <= limits.max_speed_ticks_s):
        raise SafetyViolationError(
            f"servo {servo_id}: speed={speed_ticks_s} exceeds max_speed_ticks_s={limits.max_speed_ticks_s}"
        )
    params = [
        ADDR_GOAL_POSITION,
        target_tick & 0xFF,
        (target_tick >> 8) & 0xFF,
        0x00,
        0x00,
        speed_ticks_s & 0xFF,
        (speed_ticks_s >> 8) & 0xFF,
    ]
    raw = build_sts3215_packet(servo_id, INST_WRITE, params)
    return {
        "servo_id": servo_id,
        "present_tick": present_tick,
        "target_tick": target_tick,
        "delta_ticks": target_tick - present_tick,
        "speed_ticks_s": speed_ticks_s,
        "packet_hex": raw.hex(),
        "packet_len": len(raw),
    }


def build_torque_disable_packet(servo_id: int) -> bytes:
    """Emergency torque-off packet for STS3215."""
    return build_sts3215_packet(servo_id, INST_WRITE, [ADDR_TORQUE_ENABLE, 0x00])

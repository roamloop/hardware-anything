"""OpenMHS 0.9-aligned protocol primitives: safety envelopes, chained receipts, and UNKNOWN_OUTCOME recovery."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


class SafetyViolationError(ValueError):
    """Raised when a command violates an endpoint-enforced hardware safety limit."""


class DeviceHaltedError(RuntimeError):
    """Raised when an endpoint is latched in hardware/software E-STOP."""


@dataclass(frozen=True)
class SafetyEnvelope:
    """Hard endpoint-enforced physical limits. Models can request; endpoints decide."""

    max_force_n: float = 5.0
    max_torque_nm: float = 0.5
    max_velocity_mm_s: float = 100.0
    min_position_mm: float = 0.0
    max_position_mm: float = 50.0
    max_duration_ms: int = 2000
    max_current_ma: int = 1000
    require_fresh_sensor_ms: int = 5000
    enforced_by: str = "endpoint_runtime"

    def validate_actuation(self, params: Dict[str, Any]) -> None:
        if "force_n" in params:
            val = float(params["force_n"])
            if not (0.0 <= val <= self.max_force_n):
                raise SafetyViolationError(
                    f"force_n={val} exceeds envelope [0.0, {self.max_force_n}] N"
                )
        if "torque_nm" in params:
            val = float(params["torque_nm"])
            if not (-self.max_torque_nm <= val <= self.max_torque_nm):
                raise SafetyViolationError(
                    f"torque_nm={val} exceeds envelope [-{self.max_torque_nm}, {self.max_torque_nm}] N*m"
                )
        if "target_mm" in params:
            val = float(params["target_mm"])
            if not (self.min_position_mm <= val <= self.max_position_mm):
                raise SafetyViolationError(
                    f"target_mm={val} exceeds envelope [{self.min_position_mm}, {self.max_position_mm}] mm"
                )
        if "velocity_mm_s" in params:
            val = float(params["velocity_mm_s"])
            if not (0.0 < val <= self.max_velocity_mm_s):
                raise SafetyViolationError(
                    f"velocity_mm_s={val} exceeds envelope (0, {self.max_velocity_mm_s}] mm/s"
                )
        if "duration_ms" in params:
            val = int(params["duration_ms"])
            if not (1 <= val <= self.max_duration_ms):
                raise SafetyViolationError(
                    f"duration_ms={val} exceeds envelope [1, {self.max_duration_ms}] ms"
                )


@dataclass
class DeviceCapability:
    device_id: str
    name: str
    kind: str  # sensor.camera | sensor.audio | bus.serial | lan.device | actuator.virtual | actuator.servo
    transport: str  # local | avfoundation | v4l2 | serial | http | virtual
    simulation: bool
    address: str
    actions: List[str] = field(default_factory=list)
    safety: Dict[str, Any] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class ReceiptLedger:
    """SQLite write-ahead ledger for idempotent commands, chained SHA-256 receipts, and UNKNOWN_OUTCOME recovery."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = db_path or (Path.home() / ".hardware-anything" / "ledger.sqlite3")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=FULL;")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS receipts (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                receipt_id TEXT UNIQUE NOT NULL,
                command_id TEXT UNIQUE NOT NULL,
                device_id TEXT NOT NULL,
                action TEXT NOT NULL,
                status TEXT NOT NULL,
                ts_ms INTEGER NOT NULL,
                params_json TEXT NOT NULL,
                result_json TEXT NOT NULL,
                prev_hash TEXT NOT NULL,
                receipt_hash TEXT NOT NULL
            )
            """
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def _last_hash(self) -> str:
        row = self._conn.execute(
            "SELECT receipt_hash FROM receipts ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        return row[0] if row else "0" * 64

    def get_by_command_id(self, command_id: str) -> Optional[Dict[str, Any]]:
        row = self._conn.execute(
            """
            SELECT seq, receipt_id, command_id, device_id, action, status, ts_ms,
                   params_json, result_json, prev_hash, receipt_hash
            FROM receipts WHERE command_id = ?
            """,
            (command_id,),
        ).fetchone()
        if not row:
            return None
        return self._row_to_dict(row)

    def _row_to_dict(self, row: tuple) -> Dict[str, Any]:
        return {
            "seq": row[0],
            "receipt_id": row[1],
            "command_id": row[2],
            "device_id": row[3],
            "action": row[4],
            "status": row[5],
            "ts_ms": row[6],
            "params": json.loads(row[7]),
            "result": json.loads(row[8]),
            "prev_hash": row[9],
            "receipt_hash": row[10],
        }

    def begin_in_flight(
        self, command_id: str, device_id: str, action: str, params: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Write-ahead intent before touching physical hardware so crashes leave UNKNOWN_OUTCOME."""
        existing = self.get_by_command_id(command_id)
        if existing:
            return existing
        ts_ms = int(time.time() * 1000)
        receipt_id = f"rcpt_{uuid.uuid4().hex[:16]}"
        prev_hash = self._last_hash()
        params_json = canonical_json(params)
        result_json = canonical_json({"note": "command dispatched; awaiting hardware acknowledgement"})
        payload = canonical_json(
            {
                "receipt_id": receipt_id,
                "command_id": command_id,
                "device_id": device_id,
                "action": action,
                "status": "UNKNOWN_OUTCOME",
                "ts_ms": ts_ms,
                "params": params,
                "prev_hash": prev_hash,
            }
        )
        rhash = sha256_hex(payload)
        self._conn.execute(
            """
            INSERT INTO receipts
            (receipt_id, command_id, device_id, action, status, ts_ms,
             params_json, result_json, prev_hash, receipt_hash)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                receipt_id,
                command_id,
                device_id,
                action,
                "UNKNOWN_OUTCOME",
                ts_ms,
                params_json,
                result_json,
                prev_hash,
                rhash,
            ),
        )
        self._conn.commit()
        return self.get_by_command_id(command_id)  # type: ignore[return-value]

    def finalize(
        self, command_id: str, status: str, result: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Finalize an in-flight command with authoritative outcome and updated chain hash."""
        row = self.get_by_command_id(command_id)
        if not row:
            raise KeyError(f"Unknown command_id: {command_id}")
        result_json = canonical_json(result)
        payload = canonical_json(
            {
                "receipt_id": row["receipt_id"],
                "command_id": command_id,
                "device_id": row["device_id"],
                "action": row["action"],
                "status": status,
                "ts_ms": row["ts_ms"],
                "params": row["params"],
                "result": result,
                "prev_hash": row["prev_hash"],
            }
        )
        rhash = sha256_hex(payload)
        self._conn.execute(
            "UPDATE receipts SET status = ?, result_json = ?, receipt_hash = ? WHERE command_id = ?",
            (status, result_json, rhash, command_id),
        )
        self._conn.commit()
        return self.get_by_command_id(command_id)  # type: ignore[return-value]

    def list_unknown_outcomes(self, device_id: Optional[str] = None) -> List[Dict[str, Any]]:
        if device_id:
            rows = self._conn.execute(
                """
                SELECT seq, receipt_id, command_id, device_id, action, status, ts_ms,
                       params_json, result_json, prev_hash, receipt_hash
                FROM receipts WHERE status = 'UNKNOWN_OUTCOME' AND device_id = ? ORDER BY seq ASC
                """,
                (device_id,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT seq, receipt_id, command_id, device_id, action, status, ts_ms,
                       params_json, result_json, prev_hash, receipt_hash
                FROM receipts WHERE status = 'UNKNOWN_OUTCOME' ORDER BY seq ASC
                """
            ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def recent(self, limit: int = 20) -> List[Dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT seq, receipt_id, command_id, device_id, action, status, ts_ms,
                   params_json, result_json, prev_hash, receipt_hash
            FROM receipts ORDER BY seq DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def verify_chain(self) -> Dict[str, Any]:
        rows = self._conn.execute(
            """
            SELECT seq, receipt_id, command_id, device_id, action, status, ts_ms,
                   params_json, result_json, prev_hash, receipt_hash
            FROM receipts ORDER BY seq ASC
            """
        ).fetchall()
        prev = "0" * 64
        for idx, r in enumerate(rows):
            d = self._row_to_dict(r)
            if d["prev_hash"] != prev:
                return {"valid": False, "checked": idx, "broken_seq": d["seq"], "reason": "prev_hash_mismatch"}
            prev = d["receipt_hash"]
        return {"valid": True, "checked": len(rows)}

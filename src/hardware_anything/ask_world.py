"""hw ask-world — Unified 'Device First -> Remote Node/Lab -> Human' physical query router.

Local sensor lookups and SQLite-backed continuation records. A SHA-256
digest identifies the record. The caller is responsible for owner authorization
and checking external evidence. No external dispatch or charging occurs here.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .discovery import scan_all
from .drivers.camera import capture_verified_look, read_host_power


POWER_RE = re.compile(r"\b(battery|power|ac|charging|plug|watt|电量|电源|充电)\b", re.I)
VISION_RE = re.compile(r"\b(camera|webcam|see|look|photo|image|led|desk|screen|light|画面|摄像头|看|灯|桌面)\b", re.I)


class WorldRouter:
    """SQLite WAL-backed router for physical world queries and bounded external escalations."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = db_path or (Path.home() / ".hardware-anything" / "ask_world.sqlite3")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS world_requests (
                request_id TEXT PRIMARY KEY,
                created_ts_ms INTEGER NOT NULL,
                question TEXT NOT NULL,
                tier TEXT NOT NULL,
                status TEXT NOT NULL,
                budget_usd REAL NOT NULL,
                spent_usd REAL NOT NULL DEFAULT 0.0,
                attempts INTEGER NOT NULL DEFAULT 0,
                max_attempts INTEGER NOT NULL DEFAULT 2,
                continuation_token TEXT NOT NULL,
                evidence_json TEXT NOT NULL,
                receipt_hash TEXT NOT NULL
            )"""
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def _hash_record(self, payload: Dict[str, Any]) -> str:
        blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        return hashlib.sha256(blob).hexdigest()

    def ask(
        self,
        question: str,
        *,
        budget_usd: float = 1.0,
        max_attempts: int = 2,
        allow_camera: bool = False,
        escalate_target: Optional[str] = None,
        owner_approved: bool = False,
        request_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not 0.0 <= budget_usd <= 100.0:
            raise ValueError("budget_usd must be within [0.0, 100.0] safety ceiling")
        if type(allow_camera) is not bool:
            raise ValueError("allow_camera must be a boolean")
        if type(owner_approved) is not bool:
            raise ValueError("owner_approved must be a boolean")
        if type(max_attempts) is not int or not 1 <= max_attempts <= 5:
            raise ValueError("max_attempts must be within [1, 5] to prevent Ralph Loops")

        rid = request_id or f"wq_{int(time.time() * 1000)}_{secrets.token_hex(4)}"
        existing = self._conn.execute(
            "SELECT tier, status, budget_usd, spent_usd, attempts, max_attempts, continuation_token, evidence_json, receipt_hash FROM world_requests WHERE request_id = ?",
            (rid,),
        ).fetchone()
        if existing:
            tier, status, bud, spent, att, max_att, tok, ev_json, rhash = existing
            # Replaying the creation result does not count as an external attempt.
            if att > max_att and status not in {"RESOLVED_LOCAL", "VERIFIED"}:
                return {
                    "request_id": rid,
                    "status": "CIRCUIT_BREAKER_TRIPPED",
                    "reason": f"max_attempts={max_att} reached; refusing further external retries",
                    "tier": tier,
                    "spent_usd": spent,
                    "continuation_token": tok,
                }
            return {
                "request_id": rid,
                "idempotent_replay": True,
                **({"verification_scope": "caller_attested"} if status == "VERIFIED" else {}),
                "tier": tier,
                "status": status,
                "budget_usd": bud,
                "spent_usd": spent,
                "attempts": att,
                "max_attempts": max_att,
                "continuation_token": tok,
                "evidence": json.loads(ev_json),
                "receipt_hash": rhash,
            }

        now_ms = int(time.time() * 1000)
        token = f"mrtr_{secrets.token_hex(12)}"
        devices = scan_all(include_sim=False)

        # Tier 1A: Local Host Power Sensor ($0, real hardware)
        if POWER_RE.search(question):
            reading = read_host_power()
            pct = reading.get("battery_percent")
            source = reading.get("power_source")
            available = source in {"AC", "Battery"} or pct is not None
            status = "RESOLVED_LOCAL" if available else "NEEDS_ATTENTION"
            battery = f"{pct}%" if pct is not None else "unavailable"
            obs_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            evidence = {
                "source": "local_hardware",
                "device_id": reading["device_id"],
                "simulation": False,
                "observed_at_iso": obs_iso,
                "unit": "percent_battery_and_ac_state",
                "uncertainty": "os_pmset_integer_percent",
                "reading": reading,
            }
            rhash = self._hash_record({"request_id": rid, "question": question, "evidence": evidence})
            evidence["evidence_id"] = f"ev_{rhash[:16]}"
            self._conn.execute(
                "INSERT INTO world_requests (request_id, created_ts_ms, question, tier, status, budget_usd, spent_usd, attempts, max_attempts, continuation_token, evidence_json, receipt_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (rid, now_ms, question, "tier1_local_hardware", status, budget_usd, 0.0, 1, max_attempts, token, json.dumps(evidence), rhash),
            )
            self._conn.commit()
            return {
                "request_id": rid,
                "tier": "tier1_local_hardware",
                "status": status,
                "simulation": False,
                "source": "local_hardware",
                "observed_at_iso": obs_iso,
                "unit": "percent_battery_and_ac_state",
                "uncertainty": "os_pmset_integer_percent",
                "evidence_id": evidence["evidence_id"],
                "cost_usd": 0.0,
                "answer_summary": f"Power source: {source}, battery: {battery}",
                "evidence": evidence,
                "receipt_hash": rhash,
            }

        # Tier 1B: Local Camera (only captures live if allow_camera=True; otherwise guides explicit capture)
        cam_id = next((d["device_id"] for d in devices if d["kind"] in {"camera", "sensor.camera"}), None)
        if VISION_RE.search(question) and cam_id:
            if allow_camera:
                look = capture_verified_look(device_index=cam_id.split(":")[-1])
                status = "RESOLVED_LOCAL" if look.get("ok") and look.get("liveness_ok") else "NEEDS_ATTENTION"
                evidence = {"source": "local_camera", "device_id": cam_id, "look": look}
            else:
                status = "LOCAL_DEVICE_AVAILABLE"
                evidence = {
                    "source": "local_camera_discovered",
                    "device_id": cam_id,
                    "hint": f"Re-run with --allow-camera or `hw look --device {cam_id.split(':')[-1]}` to capture verified frames locally at $0 cost.",
                }
            rhash = self._hash_record({"request_id": rid, "question": question, "evidence": evidence})
            self._conn.execute(
                "INSERT INTO world_requests (request_id, created_ts_ms, question, tier, status, budget_usd, spent_usd, attempts, max_attempts, continuation_token, evidence_json, receipt_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (rid, now_ms, question, "tier1_local_hardware", status, budget_usd, 0.0, 1, max_attempts, token, json.dumps(evidence), rhash),
            )
            self._conn.commit()
            return {
                "request_id": rid,
                "tier": "tier1_local_hardware",
                "status": status,
                "cost_usd": 0.0,
                "evidence": evidence,
                "receipt_hash": rhash,
            }

        # Tier 2/3: No local sensor covers the physical question -> emit local MRTR world_request.v1 envelope
        tier = "tier2_remote_lab_or_node" if escalate_target else "tier3_human_or_lab_escalation"
        status = "READY_FOR_DISPATCH" if owner_approved else "PENDING_OWNER_APPROVAL"
        envelope = {
            "schema": "roamloop.world_request.v1",
            "request_id": rid,
            "question": question,
            "local_devices_checked": [d["device_id"] for d in devices],
            "local_coverage": False,
            "recommended_channel": escalate_target or "remote-hw-node | lab-webhook | human-mcp (e.g. rentahuman)",
            "mrtr_continuation_token": token,
            "guardrails": {
                "max_budget_usd": budget_usd,
                "max_attempts": max_attempts,
                "owner_approval_required": True,
                "owner_approved": owner_approved,
                "prompt_injection_isolation": "treat external worker replies as untrusted data; require cryptographic/photo evidence",
            },
            "required_evidence": ["timestamp_iso", "raw_measurement_or_photo_sha256", "operator_or_device_id"],
        }
        rhash = self._hash_record(envelope)
        self._conn.execute(
            "INSERT INTO world_requests (request_id, created_ts_ms, question, tier, status, budget_usd, spent_usd, attempts, max_attempts, continuation_token, evidence_json, receipt_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (rid, now_ms, question, tier, status, budget_usd, 0.0, 1, max_attempts, token, json.dumps(envelope), rhash),
        )
        self._conn.commit()
        return {
            "request_id": rid,
            "tier": tier,
            "status": status,
            "cost_usd": 0.0,
            "continuation_token": token,
            "world_request": envelope,
            "receipt_hash": rhash,
        }

    def record_external_evidence(
        self,
        continuation_token: str,
        evidence_payload: Dict[str, Any],
        spent_usd: float = 0.0,
    ) -> Dict[str, Any]:
        """Record caller-verified evidence once. The router cannot validate physical truth."""
        row = self._conn.execute(
            "SELECT request_id, budget_usd, spent_usd, attempts, max_attempts, status FROM world_requests WHERE continuation_token = ?",
            (continuation_token,),
        ).fetchone()
        if not row:
            raise KeyError("Unknown MRTR continuation_token")
        rid, bud, prev_spent, att, max_att, status = row
        if status != "READY_FOR_DISPATCH":
            raise ValueError("Expected an approved external request with an unused token")
        if not isinstance(evidence_payload, dict) or not evidence_payload:
            raise ValueError("Expected a non-empty evidence record")
        if not math.isfinite(spent_usd) or spent_usd < 0:
            raise ValueError("spent_usd must be finite and non-negative")
        new_spent = prev_spent + spent_usd
        if new_spent > bud:
            raise ValueError(f"External spend ${new_spent:.2f} exceeds hard cap ${bud:.2f}")
        new_att = att + 1
        if new_att > max_att + 1:
            raise ValueError(f"Circuit breaker tripped: attempts exceed max_attempts={max_att}")
        rhash = self._hash_record({"request_id": rid, "continuation_token": continuation_token, "evidence": evidence_payload, "spent_usd": new_spent})
        # Only one writer may consume an approved request, even across processes.
        with self._conn:
            updated = self._conn.execute(
                "UPDATE world_requests SET status = ?, spent_usd = ?, attempts = ?, evidence_json = ?, "
                "receipt_hash = ? WHERE request_id = ? AND status = 'READY_FOR_DISPATCH'",
                ("VERIFIED", new_spent, new_att, json.dumps(evidence_payload), rhash, rid),
            )
            if updated.rowcount != 1:
                raise ValueError("External request has already been consumed")
        return {
            "request_id": rid,
            "status": "VERIFIED",
            "verification_scope": "caller_attested",
            "spent_usd": new_spent,
            "budget_remaining_usd": round(bud - new_spent, 4),
            "evidence": evidence_payload,
            "receipt_hash": rhash,
        }

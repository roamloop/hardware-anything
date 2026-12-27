"""Real USB-Serial / ESP32 / Arduino / SCPI instrument driver with safety-first read/probe support."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List


def analyze_serial_log(log_path: Path, max_gap_ms: int = 2000) -> Dict[str, Any]:
    """Inspect a JSONL serial telemetry trace for reboots, clock regressions, and stale dropouts."""
    lines = [ln.strip() for ln in log_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    records: List[Dict[str, Any]] = [json.loads(ln) for ln in lines]
    anomalies: List[Dict[str, Any]] = []
    prev_seq = None
    prev_ts = None
    for idx, rec in enumerate(records):
        seq = rec.get("seq")
        ts = rec.get("ts_ms")
        if prev_seq is not None and isinstance(seq, int):
            if seq <= prev_seq:
                anomalies.append({"index": idx, "type": "reboot_or_seq_reset", "prev": prev_seq, "curr": seq})
            elif seq > prev_seq + 1:
                anomalies.append({"index": idx, "type": "dropped_frames", "missing": seq - prev_seq - 1})
        if prev_ts is not None and isinstance(ts, (int, float)):
            if ts < prev_ts:
                anomalies.append({"index": idx, "type": "clock_regression", "prev_ts": prev_ts, "curr_ts": ts})
            elif (ts - prev_ts) > max_gap_ms:
                anomalies.append({"index": idx, "type": "telemetry_dropout", "gap_ms": ts - prev_ts})
        prev_seq = seq if isinstance(seq, int) else prev_seq
        prev_ts = ts if isinstance(ts, (int, float)) else prev_ts
    return {
        "records": len(records),
        "healthy": len(anomalies) == 0,
        "anomalies": anomalies,
        "decision": "proceed" if not anomalies else "hold",
    }


def probe_serial_port(port: str, baudrate: int = 115200, query: str = "*IDN?\n", timeout_s: float = 1.0) -> Dict[str, Any]:
    """Safely query a serial/SCPI/ESP32 port if pyserial is installed; refuses blind writes otherwise."""
    ts_ms = int(time.time() * 1000)
    try:
        import serial  # type: ignore
    except ImportError:
        return {
            "ok": False,
            "port": port,
            "error": "pyserial_not_installed",
            "hint": "Install optional serial extra: pip install 'hardware-anything[serial]'",
            "captured_ts_ms": ts_ms,
        }
    try:
        with serial.Serial(port=port, baudrate=baudrate, timeout=timeout_s, dsrdtr=False, rtscts=False) as ser:
            ser.write(query.encode("ascii"))
            ser.flush()
            reply = ser.readline().decode("utf-8", errors="replace").strip()
            return {
                "ok": True,
                "port": port,
                "baudrate": baudrate,
                "query": query.strip(),
                "response": reply,
                "captured_ts_ms": int(time.time() * 1000),
            }
    except Exception as exc:
        return {
            "ok": False,
            "port": port,
            "error": str(exc),
            "captured_ts_ms": int(time.time() * 1000),
        }

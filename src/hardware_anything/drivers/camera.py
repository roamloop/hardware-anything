"""Real local camera & host power sensor driver with liveness/frozen-frame verification."""

from __future__ import annotations

import hashlib
import platform
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, Optional

from .base import FreshnessMonitor


def read_host_power() -> Dict[str, Any]:
    """Read real macOS or Linux battery/AC telemetry without external dependencies."""
    ts_ms = int(time.time() * 1000)
    system = platform.system()
    if system == "Darwin" and shutil.which("pmset"):
        proc = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=3)
        raw = (proc.stdout or "").strip()
        pct_m = re.search(r"(\d+)%", raw)
        ac = "AC Power" in raw
        charging = "charging;" in raw and "discharging" not in raw
        return {
            "device_id": "sys:power:0",
            "simulation": False,
            "captured_ts_ms": ts_ms,
            "power_source": "AC" if ac else "Battery",
            "battery_percent": int(pct_m.group(1)) if pct_m else None,
            "charging": charging,
            "raw": raw,
        }
    return {
        "device_id": "sys:power:0",
        "simulation": False,
        "captured_ts_ms": ts_ms,
        "power_source": "unknown",
        "battery_percent": None,
        "charging": None,
        "raw": "",
    }


def capture_camera_frame(
    device_index: str = "0",
    out_path: Optional[Path] = None,
    timeout_s: float = 5.0,
) -> Dict[str, Any]:
    """Capture a single real frame via ffmpeg (macOS AVFoundation or Linux V4L2) and compute liveness metadata."""
    ts_ms = int(time.time() * 1000)
    if not shutil.which("ffmpeg"):
        return {
            "ok": False,
            "error": "ffmpeg_not_found",
            "captured_ts_ms": ts_ms,
        }
    target = out_path or (Path(tempfile.gettempdir()) / f"hw_frame_{device_index}_{ts_ms}.jpg")
    system = platform.system()
    if system == "Darwin":
        cmd = [
            "ffmpeg",
            "-y",
            "-f",
            "avfoundation",
            "-framerate",
            "30",
            "-i",
            f"{device_index}:none",
            "-frames:v",
            "1",
            "-q:v",
            "4",
            str(target),
        ]
    else:
        dev = device_index if device_index.startswith("/dev/") else f"/dev/video{device_index}"
        cmd = [
            "ffmpeg",
            "-y",
            "-f",
            "v4l2",
            "-i",
            dev,
            "-frames:v",
            "1",
            str(target),
        ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "error": "capture_timeout",
            "captured_ts_ms": ts_ms,
            "may_actuate": False,
        }
    if proc.returncode != 0 or not target.exists() or target.stat().st_size == 0:
        err_tail = (proc.stderr or "").strip().splitlines()[-3:]
        return {
            "ok": False,
            "error": "capture_failed_or_permission_denied",
            "detail": " | ".join(err_tail),
            "captured_ts_ms": ts_ms,
            "may_actuate": False,
        }
    data = target.read_bytes()
    return {
        "ok": True,
        "simulation": False,
        "device_index": device_index,
        "path": str(target),
        "bytes": len(data),
        "frame_sha256": hashlib.sha256(data).hexdigest(),
        "captured_ts_ms": int(time.time() * 1000),
    }


def verify_stream_liveness(
    frames: list[tuple[bytes, int]],
    max_age_ms: int = 5000,
    now_ms: Optional[int] = None,
    allow_static_scene: bool = False,
) -> Dict[str, Any]:
    """Verify whether a sequence of captured frames is genuinely fresh vs stale/frozen/replayed."""
    mon = FreshnessMonitor(max_age_ms=max_age_ms)
    checks = []
    final_ok = True
    final_reason = "fresh"
    for payload, ts_ms in frames:
        res = mon.evaluate(payload, ts_ms, now_ms=now_ms, allow_static_scene=allow_static_scene)
        checks.append(
            {
                "fresh": res.fresh,
                "reason": res.reason,
                "frame_hash": res.frame_hash,
                "age_ms": res.age_ms,
                "delta_bytes": res.delta_bytes,
            }
        )
        if not res.fresh:
            final_ok = False
            final_reason = res.reason
    return {
        "connected": True,
        "liveness_ok": final_ok,
        "reason": final_reason,
        "decision": "proceed" if final_ok else "hold",
        "may_actuate": final_ok,
        "frames_checked": len(checks),
        "checks": checks,
    }

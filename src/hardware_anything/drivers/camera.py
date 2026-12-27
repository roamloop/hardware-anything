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
    """Read macOS battery/AC telemetry or mark the reading as unavailable."""
    ts_ms = int(time.time() * 1000)
    system = platform.system()
    if system == "Darwin" and shutil.which("pmset"):
        try:
            proc = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=3)
            raw = (proc.stdout or "").strip() if proc.returncode == 0 else ""
        except (OSError, subprocess.TimeoutExpired):
            raw = ""
        pct_m = re.search(r"(\d+)%", raw)
        ac = "AC Power" in raw
        if not (ac or "Battery Power" in raw):
            return {"device_id": "sys:power:0", "simulation": False, "captured_ts_ms": ts_ms,
                    "power_source": "unknown", "battery_percent": None, "charging": None, "raw": ""}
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
    if not frames:
        return {
            "connected": None,
            "liveness_ok": False,
            "reason": "no_frames",
            "decision": "hold",
            "may_actuate": False,
            "frames_checked": 0,
            "checks": [],
        }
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


def analyze_frame_sequence(
    frames: list[tuple[bytes, int]],
    *,
    max_age_ms: int = 5000,
    now_ms: Optional[int] = None,
    min_luma: float = 5.0,
    luma_values: Optional[list[float]] = None,
    device_alias: str = "cam:0",
) -> Dict[str, Any]:
    """Evaluate frame freshness, blackout/covered-lens status, and byte-level change across consecutive frames."""
    if not frames:
        return {
            "connected": None,
            "device_alias": device_alias,
            "observed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "monotonic_ns": time.monotonic_ns(),
            "liveness_ok": False,
            "reason": "no_frames",
            "decision": "hold",
            "may_actuate": False,
            "frames_checked": 0,
            "checks": [],
            "mean_luma": None,
            "motion_diff_score": 0.0,
        }
    mon = FreshnessMonitor(max_age_ms=max_age_ms, max_identical_frames=1)
    checks = []
    final_ok = True
    final_reason = "fresh"
    for payload, ts_ms in frames:
        res = mon.evaluate(payload, ts_ms, now_ms=now_ms, allow_static_scene=False)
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
    base: Dict[str, Any] = {
        "connected": True,
        "device_alias": device_alias,
        "observed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "monotonic_ns": time.monotonic_ns(),
        "liveness_ok": final_ok,
        "reason": final_reason,
        "decision": "proceed" if final_ok else "hold",
        "may_actuate": final_ok,
        "frames_checked": len(checks),
        "checks": checks,
    }
    mean_luma = None
    if luma_values is not None and len(luma_values) != len(frames):
        if final_ok:
            base.update(liveness_ok=False, reason="luma_unavailable", decision="hold", may_actuate=False)
    elif luma_values:
        mean_luma = round(sum(luma_values) / len(luma_values), 2)
        if mean_luma < min_luma:
            base["liveness_ok"] = False
            base["reason"] = "camera_covered_or_blackout"
            base["decision"] = "hold"
            base["may_actuate"] = False

    # Compute normalized byte-difference score between consecutive frames (0.0 = identical, >0 = live change)
    diff_ratios = []
    for i in range(1, len(frames)):
        a, b = frames[i - 1][0], frames[i][0]
        n = min(len(a), len(b))
        if n == 0:
            diff_ratios.append(0.0)
        else:
            step = max(1, n // 4096)
            sampled = range(0, n, step)
            diffs = sum(1 for k in sampled if a[k] != b[k])
            size_delta = abs(len(a) - len(b)) / max(len(a), len(b), 1)
            diff_ratios.append(round(min(1.0, (diffs / max(1, len(sampled))) + size_delta), 4))

    base["mean_luma"] = mean_luma
    base["motion_diff_score"] = round(sum(diff_ratios) / len(diff_ratios), 4) if diff_ratios else 0.0
    return base


def _probe_gray_luma(jpg_path: Path) -> Optional[float]:
    """Extract average grayscale luminance [0..255] via ffmpeg rawvideo without Pillow/OpenCV."""
    if not shutil.which("ffmpeg") or not jpg_path.exists():
        return None
    proc = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(jpg_path), "-vf", "scale=32:24,format=gray", "-f", "rawvideo", "-"],
        capture_output=True,
        timeout=4,
    )
    if proc.returncode != 0 or not proc.stdout:
        return None
    raw = proc.stdout
    return round(sum(raw) / len(raw), 2)


def capture_verified_look(
    device_index: str = "0",
    *,
    frames: int = 2,
    interval_ms: int = 350,
    out_dir: Optional[Path] = None,
    sim_fault: Optional[str] = None,
) -> Dict[str, Any]:
    """Capture consecutive frames from a local camera (or declared simulated fault) and verify liveness + brightness."""
    if sim_fault is not None:
        now = int(time.time() * 1000)
        if sim_fault == "frozen":
            seq = [(b"SIM_FRAME_STATIC_0001" * 64, now - interval_ms), (b"SIM_FRAME_STATIC_0001" * 64, now)]
            lumas = [118.0, 118.0]
        elif sim_fault == "blackout":
            seq = [(b"\x00" * 1024 + b"a", now - interval_ms), (b"\x00" * 1024 + b"b", now)]
            lumas = [1.2, 1.4]
        elif sim_fault == "none":
            seq = [(b"SIM_LIVE_A_" + bytes(range(64)), now - interval_ms), (b"SIM_LIVE_B_" + bytes(range(64, 128)), now)]
            lumas = [124.5, 126.1]
        else:
            raise ValueError(f"Unsupported sim_fault: {sim_fault}")
        analysis = analyze_frame_sequence(seq, now_ms=now, luma_values=lumas, device_alias=f"sim:cam:{device_index}")
        return {
            "ok": True,
            "simulation": True,
            "sim_fault": sim_fault,
            "device_id": f"sim:cam:{device_index}",
            "frames_retained": False,
            **analysis,
        }

    keep_frames = out_dir is not None
    tmp_ctx = None if keep_frames else tempfile.TemporaryDirectory(prefix="hw_look_")
    target_dir = out_dir if out_dir is not None else Path(tmp_ctx.name)  # type: ignore[union-attr]
    target_dir.mkdir(parents=True, exist_ok=True)
    captured_seq: list[tuple[bytes, int]] = []
    paths: list[str] = []
    lumas: list[float] = []
    try:
        for i in range(max(2, frames)):
            out_p = target_dir / f"look_{device_index}_{i}.jpg"
            res = capture_camera_frame(device_index=device_index, out_path=out_p)
            if not res.get("ok"):
                return {
                    "ok": False,
                    "simulation": False,
                    "device_id": f"cam:{device_index}",
                    "error": res.get("error", "capture_failed"),
                    "detail": res.get("detail", ""),
                    "may_actuate": False,
                }
            captured_seq.append((out_p.read_bytes(), int(res["captured_ts_ms"])))
            if keep_frames:
                paths.append(str(out_p))
            try:
                lv = _probe_gray_luma(out_p)
            except (OSError, subprocess.TimeoutExpired):
                lv = None
            if lv is not None:
                lumas.append(lv)
            if i + 1 < max(2, frames):
                time.sleep(max(0.05, interval_ms / 1000.0))

        analysis = analyze_frame_sequence(
            captured_seq, luma_values=lumas, device_alias=f"cam:{device_index}"
        )
        return {
            "ok": True,
            "simulation": False,
            "device_id": f"cam:{device_index}",
            "frames_retained": keep_frames,
            "latest_frame_path": paths[-1] if paths else None,
            "frame_paths": paths,
            **analysis,
        }
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()

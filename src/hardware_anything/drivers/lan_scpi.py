"""Real LAN/TCP drivers for SCPI/LXI lab instruments, Moonraker/Klipper 3D printers, and Shelly relays (stdlib only)."""

from __future__ import annotations

import json
import re
import socket
import time
import urllib.request
from typing import Any, Dict


def query_scpi_tcp(host: str, port: int = 5025, command: str = "*IDN?", timeout_s: float = 2.0) -> Dict[str, Any]:
    """Query a real SCPI/LXI lab instrument (oscilloscope, DMM, programmable PSU) over raw TCP socket."""
    ts_ms = int(time.time() * 1000)
    cmd_clean = command.strip()
    if not re.fullmatch(r"(?:\*[A-Za-z][A-Za-z0-9]*|:?[A-Za-z][A-Za-z0-9_]*(?::[A-Za-z][A-Za-z0-9_]*)*)\?", cmd_clean):
        return {
            "ok": False,
            "error": "read_only_query_required_unless_armed",
            "hint": "Use one SCPI query header without parameters (e.g., *IDN?).",
            "captured_ts_ms": ts_ms,
        }
    try:
        with socket.create_connection((host, port), timeout=timeout_s) as sock:
            sock.settimeout(timeout_s)
            sock.sendall((cmd_clean + "\n").encode("ascii"))
            data = sock.recv(4096).decode("utf-8", errors="replace").strip()
        return {
            "ok": True,
            "transport": "scpi-tcp",
            "host": host,
            "port": port,
            "command": cmd_clean,
            "response": data,
            "captured_ts_ms": int(time.time() * 1000),
        }
    except Exception as exc:
        return {"ok": False, "transport": "scpi-tcp", "host": host, "port": port, "error": str(exc), "captured_ts_ms": ts_ms}


def inspect_moonraker_printer(base_url: str, timeout_s: float = 2.5) -> Dict[str, Any]:
    """Read live status from a Klipper/Moonraker 3D printer (read-only telemetry)."""
    ts_ms = int(time.time() * 1000)
    url = base_url.rstrip("/") + "/printer/objects/query?heater_bed&extruder&print_stats"
    try:
        with urllib.request.urlopen(url, timeout=timeout_s) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        status = payload.get("result", {}).get("status", {})
        return {
            "ok": True,
            "transport": "moonraker-http",
            "base_url": base_url,
            "status": status,
            "captured_ts_ms": int(time.time() * 1000),
        }
    except Exception as exc:
        return {"ok": False, "transport": "moonraker-http", "base_url": base_url, "error": str(exc), "captured_ts_ms": ts_ms}


def inspect_shelly_relay(base_url: str, timeout_s: float = 2.5) -> Dict[str, Any]:
    """Read live power & switch state from a Shelly Gen2+ smart relay (read-only telemetry)."""
    ts_ms = int(time.time() * 1000)
    url = base_url.rstrip("/") + "/rpc/Switch.GetStatus?id=0"
    try:
        with urllib.request.urlopen(url, timeout=timeout_s) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        return {
            "ok": True,
            "transport": "shelly-rpc",
            "base_url": base_url,
            "output_on": payload.get("output"),
            "apower_w": payload.get("apower"),
            "voltage_v": payload.get("voltage"),
            "current_a": payload.get("current"),
            "captured_ts_ms": int(time.time() * 1000),
        }
    except Exception as exc:
        return {"ok": False, "transport": "shelly-rpc", "base_url": base_url, "error": str(exc), "captured_ts_ms": ts_ms}

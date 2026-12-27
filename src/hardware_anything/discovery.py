"""Zero-dependency real hardware auto-discovery for macOS and Linux (local + LAN mDNS)."""

from __future__ import annotations

import glob
import platform
import re
import shutil
import subprocess
import time
from typing import Any, Dict, List

from .protocol import DeviceCapability


def _run(cmd: List[str], timeout: float = 3.0) -> str:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return (proc.stdout or "") + "\n" + (proc.stderr or "")
    except Exception:
        return ""


def discover_cameras() -> List[DeviceCapability]:
    devices: List[DeviceCapability] = []
    system = platform.system()
    if system == "Darwin" and shutil.which("ffmpeg"):
        out = _run(["ffmpeg", "-f", "avfoundation", "-list_devices", "true", "-i", ""])
        in_video = False
        for line in out.splitlines():
            if "AVFoundation video devices:" in line:
                in_video = True
                continue
            if "AVFoundation audio devices:" in line:
                in_video = False
                continue
            if in_video:
                m = re.search(r"\[(\d+)\]\s+(.+)$", line)
                if m:
                    idx, label = m.group(1), m.group(2).strip()
                    if "Capture screen" in label:
                        continue
                    devices.append(
                        DeviceCapability(
                            device_id=f"cam:avfoundation:{idx}",
                            name=label,
                            kind="sensor.camera",
                            transport="avfoundation",
                            simulation=False,
                            address=idx,
                            actions=["sense.frame", "sense.liveness", "inspect"],
                            safety={"read_only": True, "require_fresh_sensor_ms": 5000},
                            metadata={"backend": "ffmpeg-avfoundation", "index": int(idx)},
                        )
                    )
    elif system == "Linux":
        for path in sorted(glob.glob("/dev/video*")):
            node = re.fullmatch(r"/dev/video([0-9]+)", path)
            if node is None:
                continue
            idx = node.group(1)
            devices.append(
                DeviceCapability(
                    device_id=f"cam:v4l2:{idx}",
                    name=f"V4L2 Camera ({path})",
                    kind="sensor.camera",
                    transport="v4l2",
                    simulation=False,
                    address=path,
                    actions=["sense.frame", "sense.liveness", "inspect"],
                    safety={"read_only": True, "require_fresh_sensor_ms": 5000},
                    metadata={"backend": "ffmpeg-v4l2", "device_path": path},
                )
            )
    return devices


def discover_audio() -> List[DeviceCapability]:
    devices: List[DeviceCapability] = []
    system = platform.system()
    if system == "Darwin" and shutil.which("ffmpeg"):
        out = _run(["ffmpeg", "-f", "avfoundation", "-list_devices", "true", "-i", ""])
        in_audio = False
        for line in out.splitlines():
            if "AVFoundation audio devices:" in line:
                in_audio = True
                continue
            if in_audio:
                m = re.search(r"\[(\d+)\]\s+(.+)$", line)
                if m:
                    idx, label = m.group(1), m.group(2).strip()
                    devices.append(
                        DeviceCapability(
                            device_id=f"mic:avfoundation:{idx}",
                            name=label,
                            kind="sensor.audio",
                            transport="avfoundation",
                            simulation=False,
                            address=idx,
                            actions=["sense.level_db", "inspect"],
                            safety={"read_only": True, "max_duration_ms": 5000},
                            metadata={"backend": "ffmpeg-avfoundation", "index": int(idx)},
                        )
                    )
    return devices


def discover_serial_ports() -> List[DeviceCapability]:
    devices: List[DeviceCapability] = []
    system = platform.system()
    patterns = (
        ["/dev/cu.usb*", "/dev/cu.SLAB*", "/dev/cu.wchusb*", "/dev/cu.ESP*"]
        if system == "Darwin"
        else ["/dev/ttyUSB*", "/dev/ttyACM*"]
    )
    paths: List[str] = []
    for pat in patterns:
        paths.extend(sorted(glob.glob(pat)))
    for path in paths:
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", path.split("/")[-1])
        devices.append(
            DeviceCapability(
                device_id=f"serial:{slug}",
                name=f"USB Serial Device ({path.split('/')[-1]})",
                kind="bus.serial",
                transport="serial",
                simulation=False,
                address=path,
                actions=["serial.probe_idn", "serial.command", "calibrate", "estop"],
                safety={
                    "max_duration_ms": 2000,
                    "allow_raw_write": False,
                    "enforced_by": "endpoint_runtime",
                },
                metadata={"port": path, "hint": "ESP32 / Arduino / Feetech STS3215 / SCPI"},
            )
        )
    return devices


def discover_system_sensors() -> List[DeviceCapability]:
    devices: List[DeviceCapability] = []
    if platform.system() == "Darwin" and shutil.which("pmset"):
        out = _run(["pmset", "-g", "batt"])
        if out.strip():
            devices.append(
                DeviceCapability(
                    device_id="sys:power:0",
                    name="Host Power & Battery Sensor",
                    kind="sensor.power",
                    transport="local",
                    simulation=False,
                    address="pmset",
                    actions=["sense.power", "inspect"],
                    safety={"read_only": True},
                    metadata={"os": "Darwin"},
                )
            )
    return devices


def virtual_rig_capability() -> DeviceCapability:
    return DeviceCapability(
        device_id="sim:linear-rig:0",
        name="Virtual Linear Actuator & Contact Bench (Physics Sim)",
        kind="actuator.virtual",
        transport="virtual",
        simulation=True,
        address="memory://sim/linear-rig/0",
        actions=["act.move", "act.push", "sense.state", "calibrate", "estop", "reset"],
        safety={
            "max_force_n": 5.0,
            "min_position_mm": 0.0,
            "max_position_mm": 50.0,
            "max_velocity_mm_s": 100.0,
            "max_duration_ms": 2000,
            "enforced_by": "endpoint_runtime",
        },
        metadata={
            "fidelity": "declared_simulation",
            "models": ["spring_contact", "deadband", "slip_fault", "disconnect_unknown_outcome"],
        },
    )


def discover_lan_mdns(timeout_s: float = 1.2) -> List[DeviceCapability]:
    """Bounded non-blocking mDNS/Bonjour scan for real LAN hardware (3D printers, ESPHome, LXI lab gear, printers)."""
    devices: List[DeviceCapability] = []
    services = [
        ("_esphomelib._tcp", "iot.esphome", "ESPHome / ESP32 Node"),
        ("_octoprint._tcp", "printer.3d", "OctoPrint 3D Printer"),
        ("_lxi._tcp", "instrument.scpi", "LXI / SCPI Lab Instrument"),
        ("_ipp._tcp", "printer.lan", "Network Printer (IPP)"),
    ]
    system = platform.system()
    if system == "Darwin" and shutil.which("dns-sd"):
        for svc, kind, label in services:
            try:
                proc = subprocess.Popen(
                    ["dns-sd", "-B", svc, "local."],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                time.sleep(max(0.2, min(timeout_s / len(services), 0.5)))
                proc.terminate()
                try:
                    out, _ = proc.communicate(timeout=0.5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    out, _ = proc.communicate()
            except Exception:
                out = ""
            seen_names: set[str] = set()
            for line in out.splitlines():
                if " Add " in line and svc in line:
                    inst = line.split(svc, 1)[-1].strip()
                    if inst and inst not in seen_names:
                        seen_names.add(inst)
                        slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", inst)[:48]
                        devices.append(
                            DeviceCapability(
                                device_id=f"lan:{kind}:{slug}",
                                name=f"{label}: {inst}",
                                kind=kind,
                                transport="mdns",
                                simulation=False,
                                address=f"{inst}.{svc}.local",
                                actions=["inspect"],
                                safety={"read_only": True},
                                metadata={"service": svc, "instance": inst},
                            )
                        )
    return devices


def scan_all(include_sim: bool = True, include_lan: bool = False) -> List[Dict[str, Any]]:
    found: List[DeviceCapability] = []
    found.extend(discover_cameras())
    found.extend(discover_audio())
    found.extend(discover_serial_ports())
    found.extend(discover_system_sensors())
    if include_lan:
        found.extend(discover_lan_mdns())
    if include_sim:
        found.append(virtual_rig_capability())
    return [d.to_dict() for d in found]

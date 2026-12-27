"""hw wrap — Compile any hardware protocol, OpenAPI/Markdown spec, or live LAN/SCPI probe
into a standalone, safety-enveloped agent-native CLI + lean MCP manifest + OpenMHS descriptor + AAIF SKILL.md.

Zero external runtime dependencies (Python 3.11+ stdlib only).
"""

from __future__ import annotations

import hashlib
import json
import re
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


@dataclass
class CommandSpec:
    name: str
    kind: str  # "read" or "actuate"
    transport: str  # "http", "scpi", "serial", "servo"
    summary: str
    wire_command: str
    method: str = "GET"
    parameters: List[Dict[str, Any]] = field(default_factory=list)
    safety_limits: Dict[str, Any] = field(default_factory=dict)


@dataclass
class HardwareWrapSpec:
    slug: str
    title: str
    transport: str  # "http", "scpi", "serial", "servo"
    endpoint: str
    source: str
    description: str
    commands: List[CommandSpec]
    default_safety: Dict[str, Any] = field(default_factory=dict)


PRESETS: Dict[str, Dict[str, Any]] = {
    "scpi-psu": {
        "title": "SCPI Programmable Bench Power Supply",
        "transport": "scpi",
        "endpoint": "192.168.1.50:5025",
        "description": "Read-only telemetry and voltage/current-clamped output control for LXI/SCPI lab power supplies (Rigol, Siglent, Keysight).",
        "default_safety": {
            "max_voltage_v": 12.0,
            "max_current_a": 2.0,
            "require_confirm_for_actuate": True,
            "read_timeout_s": 3.0,
        },
        "commands": [
            {
                "name": "identify",
                "kind": "read",
                "transport": "scpi",
                "summary": "Query manufacturer, model, serial, and firmware (*IDN?).",
                "wire_command": "*IDN?",
            },
            {
                "name": "measure_voltage",
                "kind": "read",
                "transport": "scpi",
                "summary": "Measure live output voltage in Volts.",
                "wire_command": ":MEAS:VOLT?",
            },
            {
                "name": "measure_current",
                "kind": "read",
                "transport": "scpi",
                "summary": "Measure live output current in Amperes.",
                "wire_command": ":MEAS:CURR?",
            },
            {
                "name": "set_voltage",
                "kind": "actuate",
                "transport": "scpi",
                "summary": "Set target voltage (clamped by endpoint max_voltage_v).",
                "wire_command": ":VOLT {volts}",
                "parameters": [{"name": "volts", "type": "number", "min": 0.0, "max": 12.0, "required": True}],
                "safety_limits": {"max_voltage_v": 12.0},
            },
            {
                "name": "set_output",
                "kind": "actuate",
                "transport": "scpi",
                "summary": "Enable or disable power output (ON or OFF).",
                "wire_command": ":OUTP {state}",
                "parameters": [{"name": "state", "type": "string", "enum": ["ON", "OFF"], "required": True}],
                "safety_limits": {"require_confirm": True},
            },
        ],
    },
    "shelly-relay": {
        "title": "Shelly LAN Smart Relay",
        "transport": "http",
        "endpoint": "http://192.168.1.60",
        "description": "Local-network power telemetry and guarded relay switching for Shelly Gen1/Gen2 smart plugs.",
        "default_safety": {
            "max_watts_warning": 1800.0,
            "max_toggle_rate_per_min": 6,
            "require_confirm_for_actuate": True,
        },
        "commands": [
            {
                "name": "status",
                "kind": "read",
                "transport": "http",
                "method": "GET",
                "summary": "Read live relay state, voltage, power, and temperature.",
                "wire_command": "/rpc/Shelly.GetStatus",
            },
            {
                "name": "set_switch",
                "kind": "actuate",
                "transport": "http",
                "method": "GET",
                "summary": "Turn relay channel on or off with dry-run & idempotency protection.",
                "wire_command": "/rpc/Switch.Set?id={channel}&on={on}",
                "parameters": [
                    {"name": "channel", "type": "integer", "min": 0, "max": 3, "required": True},
                    {"name": "on", "type": "string", "enum": ["true", "false"], "required": True},
                ],
                "safety_limits": {"require_confirm": True},
            },
        ],
    },
    "klipper-printer": {
        "title": "Klipper / Moonraker 3D Printer",
        "transport": "http",
        "endpoint": "http://192.168.1.70:7125",
        "description": "Live printer status, extruder/bed temperatures, and thermal-capped G-code control for Klipper/Moonraker.",
        "default_safety": {
            "max_nozzle_c": 260.0,
            "max_bed_c": 100.0,
            "require_confirm_for_actuate": True,
        },
        "commands": [
            {
                "name": "printer_info",
                "kind": "read",
                "transport": "http",
                "method": "GET",
                "summary": "Read Klipper printer state and firmware metadata.",
                "wire_command": "/printer/info",
            },
            {
                "name": "temperatures",
                "kind": "read",
                "transport": "http",
                "method": "GET",
                "summary": "Read extruder and heated bed temperature telemetry.",
                "wire_command": "/printer/objects/query?extruder&heater_bed&print_stats",
            },
            {
                "name": "emergency_stop",
                "kind": "actuate",
                "transport": "http",
                "method": "POST",
                "summary": "Immediately trigger Klipper M112 emergency stop.",
                "wire_command": "/printer/emergency_stop",
                "safety_limits": {"bypass_confirm_for_estop": True},
            },
        ],
    },
    "esp32-serial": {
        "title": "ESP32 / Arduino USB Serial Controller",
        "transport": "serial",
        "endpoint": "/dev/cu.usbserial-0001@115200",
        "description": "Line-delimited JSON/ASCII serial sensor and GPIO controller with boot-loop detection and bounded PWM actuation.",
        "default_safety": {
            "max_pwm": 255,
            "allowed_pins": [2, 4, 5, 12, 13, 14, 15, 18, 19],
            "require_confirm_for_actuate": True,
        },
        "commands": [
            {
                "name": "ping",
                "kind": "read",
                "transport": "serial",
                "summary": "Query firmware identity and monotonic uptime.",
                "wire_command": "PING",
            },
            {
                "name": "read_sensors",
                "kind": "read",
                "transport": "serial",
                "summary": "Read latest JSON sensor frame from the MCU.",
                "wire_command": "READ",
            },
            {
                "name": "set_pwm",
                "kind": "actuate",
                "transport": "serial",
                "summary": "Write bounded PWM duty cycle [0..255] to an allow-listed pin.",
                "wire_command": "PWM {pin} {duty}",
                "parameters": [
                    {"name": "pin", "type": "integer", "min": 0, "max": 39, "required": True},
                    {"name": "duty", "type": "integer", "min": 0, "max": 255, "required": True},
                ],
                "safety_limits": {"max_pwm": 255},
            },
        ],
    },
    "sts3215-arm": {
        "title": "Feetech STS3215 / LeRobot SO-101 Servo Bus",
        "transport": "servo",
        "endpoint": "/dev/cu.usbmodem-so101@1000000",
        "description": "Single-step jump-guarded servo control and position telemetry for Feetech STS3215 / SO-101 robot arms.",
        "default_safety": {
            "min_tick": 200,
            "max_tick": 3895,
            "max_step_ticks": 350,
            "max_speed_ticks_s": 1200,
            "require_confirm_for_actuate": True,
        },
        "commands": [
            {
                "name": "read_position",
                "kind": "read",
                "transport": "servo",
                "summary": "Read current encoder tick [0..4095] and load telemetry for a servo ID.",
                "wire_command": "READ_POS {servo_id}",
                "parameters": [{"name": "servo_id", "type": "integer", "min": 1, "max": 16, "required": True}],
            },
            {
                "name": "move_tick",
                "kind": "actuate",
                "transport": "servo",
                "summary": "Move servo toward target tick with mandatory max_step_ticks jump guard.",
                "wire_command": "GOAL_POS {servo_id} {present_tick} {target_tick} {speed}",
                "parameters": [
                    {"name": "servo_id", "type": "integer", "min": 1, "max": 16, "required": True},
                    {"name": "present_tick", "type": "integer", "min": 0, "max": 4095, "required": True},
                    {"name": "target_tick", "type": "integer", "min": 200, "max": 3895, "required": True},
                    {"name": "speed", "type": "integer", "min": 1, "max": 1200, "required": False},
                ],
                "safety_limits": {"max_step_ticks": 350, "min_tick": 200, "max_tick": 3895},
            },
        ],
    },
    "modbus-meter": {
        "title": "Modbus TCP Power & Environment Meter (Read-Only)",
        "transport": "modbus",
        "endpoint": "192.168.1.80:502",
        "description": "Read-only Modbus TCP FC03/FC04 register telemetry with explicit station ID, 0-based offset, dtype/word order, scale, and engineering unit.",
        "default_safety": {
            "read_only": True,
            "allowed_function_codes": [3, 4],
            "require_explicit_unit": True,
            "require_station_id_match": True,
        },
        "commands": [
            {
                "name": "read_input_register",
                "kind": "read",
                "transport": "modbus",
                "summary": "Read approved FC04 input register with explicit station ID, 0-based address, dtype, and unit.",
                "wire_command": "FC04 unit={unit_id} addr={address} dtype={dtype} scale={scale} unit_label={unit}",
                "parameters": [
                    {"name": "unit_id", "type": "integer", "min": 0, "max": 255, "required": True},
                    {"name": "address", "type": "integer", "min": 0, "max": 65535, "required": True},
                    {"name": "dtype", "type": "string", "enum": ["uint16", "int16", "uint32_be", "uint32_le", "int32_be", "int32_le", "float32_be", "float32_le", "float32_dcba", "float32_badc"], "required": True},
                    {"name": "scale", "type": "number", "required": True},
                    {"name": "unit", "type": "string", "required": True},
                ],
            },
        ],
    },
    "mqtt-sensor": {
        "title": "MQTT 3.1.1 Single-Topic Telemetry Sensor (Read-Only)",
        "transport": "mqtt",
        "endpoint": "mqtt://192.168.1.90:1883",
        "description": "Exact single-topic MQTT 3.1.1 read-only subscriber blocking wildcards (+/#) and rejecting stale retained messages by default.",
        "default_safety": {
            "read_only": True,
            "forbid_wildcards": True,
            "reject_retained_by_default": True,
            "max_age_ms": 15000,
        },
        "commands": [
            {
                "name": "read_topic",
                "kind": "read",
                "transport": "mqtt",
                "summary": "Read one fresh non-retained message from an approved exact MQTT topic.",
                "wire_command": "SUBSCRIBE {topic} field={json_field} timestamp={ts_field}",
                "parameters": [
                    {"name": "topic", "type": "string", "required": True},
                    {"name": "json_field", "type": "string", "required": True},
                    {"name": "ts_field", "type": "string", "required": True},
                ],
            },
        ],
    },
}


READ_VERB_RE = re.compile(
    r"^(get|read|list|show|status|info|ping|measure|query|inspect|describe|sense|check|identify|temp|volt|curr)",
    re.I,
)
ACTUATE_VERB_RE = re.compile(
    r"(set|write|move|act|run|start|stop|toggle|switch|relay|outp|volt|curr|heat|home|reboot|reset|delete|post|put|patch|unlock|pwm|gcode)",
    re.I,
)


def _slugify(name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", name.strip().lower()).strip("-")
    return s or "custom-hardware"


def _classify_command(name: str, wire: str, method: str = "GET") -> str:
    wire_s = wire.strip()
    if wire_s.endswith("?"):
        return "read"
    if method.upper() in {"POST", "PUT", "PATCH", "DELETE"}:
        return "actuate"
    if READ_VERB_RE.search(name) and not re.search(r"(turn=|on=|set_|write_|switch\.set)", wire_s, re.I):
        return "read"
    if ACTUATE_VERB_RE.search(name) or ACTUATE_VERB_RE.search(wire_s):
        return "actuate"
    return "read"


def spec_from_preset(preset_name: str, endpoint: Optional[str] = None, slug: Optional[str] = None) -> HardwareWrapSpec:
    if preset_name not in PRESETS:
        raise ValueError(f"Unknown preset '{preset_name}'. Available: {', '.join(sorted(PRESETS))}")
    p = PRESETS[preset_name]
    cmds = [CommandSpec(**c) for c in p["commands"]]
    return HardwareWrapSpec(
        slug=_slugify(slug or preset_name),
        title=p["title"],
        transport=p["transport"],
        endpoint=endpoint or p["endpoint"],
        source=f"preset:{preset_name}",
        description=p["description"],
        commands=cmds,
        default_safety=dict(p["default_safety"]),
    )


def spec_from_file(spec_path: Path, slug: Optional[str] = None, endpoint: Optional[str] = None) -> HardwareWrapSpec:
    """Parse an OpenAPI 3.x JSON, custom hardware JSON, or Markdown/SCPI protocol reference file."""
    raw = spec_path.read_text(encoding="utf-8")
    name_base = _slugify(slug or spec_path.stem)

    # 1. Try JSON (OpenAPI 3.x or Hardware-Anything JSON spec)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        data = None

    if isinstance(data, dict):
        # OpenAPI 3.x / Swagger
        if "paths" in data and isinstance(data["paths"], dict):
            info = data.get("info") or {}
            servers = data.get("servers") or []
            srv_url = endpoint or (servers[0].get("url") if servers and isinstance(servers[0], dict) else "http://127.0.0.1:8080")
            cmds: List[CommandSpec] = []
            for path_str, methods in data["paths"].items():
                if not isinstance(methods, dict):
                    continue
                for method, op in methods.items():
                    if method.lower() not in {"get", "post", "put", "patch", "delete"} or not isinstance(op, dict):
                        continue
                    op_id = op.get("operationId") or f"{method}_{path_str}"
                    cmd_name = re.sub(r"[^a-zA-Z0-9]+", "_", op_id).strip("_").lower()
                    kind = _classify_command(cmd_name, path_str, method=method.upper())
                    params = []
                    for prm in op.get("parameters") or []:
                        if not isinstance(prm, dict):
                            continue
                        schema = prm.get("schema") or {}
                        p_entry: Dict[str, Any] = {
                            "name": str(prm.get("name", "arg")),
                            "type": str(schema.get("type", "string")),
                            "required": bool(prm.get("required", False)),
                        }
                        if "minimum" in schema:
                            p_entry["min"] = schema["minimum"]
                        if "maximum" in schema:
                            p_entry["max"] = schema["maximum"]
                        if "enum" in schema:
                            p_entry["enum"] = schema["enum"]
                        params.append(p_entry)
                    cmds.append(
                        CommandSpec(
                            name=cmd_name,
                            kind=kind,
                            transport="http",
                            method=method.upper(),
                            summary=str(op.get("summary") or op.get("description") or f"{method.upper()} {path_str}")[:120],
                            wire_command=path_str,
                            parameters=params,
                            safety_limits={"require_confirm": True} if kind == "actuate" else {},
                        )
                    )
            if not cmds:
                raise ValueError(f"No HTTP operations found in OpenAPI spec {spec_path}")
            return HardwareWrapSpec(
                slug=name_base,
                title=str(info.get("title") or name_base),
                transport="http",
                endpoint=str(srv_url),
                source=f"openapi:{spec_path.name}",
                description=str(info.get("description") or f"Auto-wrapped HTTP hardware API from {spec_path.name}")[:160],
                commands=cmds,
                default_safety={"require_confirm_for_actuate": True, "read_timeout_s": 5.0},
            )

        # Custom hardware JSON spec
        if "commands" in data and isinstance(data["commands"], list):
            transport = str(data.get("transport", "serial"))
            cmds = []
            for item in data["commands"]:
                cname = re.sub(r"[^a-zA-Z0-9]+", "_", str(item["name"])).strip("_").lower()
                wire = str(item.get("wire_command") or item.get("command") or cname)
                method = str(item.get("method", "GET")).upper()
                kind = str(item.get("kind") or _classify_command(cname, wire, method))
                cmds.append(
                    CommandSpec(
                        name=cname,
                        kind=kind,
                        transport=str(item.get("transport") or transport),
                        method=method,
                        summary=str(item.get("summary") or f"Execute {wire}")[:120],
                        wire_command=wire,
                        parameters=list(item.get("parameters") or []),
                        safety_limits=dict(item.get("safety_limits") or ({"require_confirm": True} if kind == "actuate" else {})),
                    )
                )
            return HardwareWrapSpec(
                slug=name_base,
                title=str(data.get("title") or name_base),
                transport=transport,
                endpoint=endpoint or str(data.get("endpoint") or "local://device"),
                source=f"spec:{spec_path.name}",
                description=str(data.get("description") or f"Wrapped hardware spec {spec_path.name}")[:160],
                commands=cmds,
                default_safety=dict(data.get("default_safety") or {"require_confirm_for_actuate": True}),
            )

    # 2. Markdown / plain-text datasheet parser (extracts SCPI commands, HTTP endpoints, or serial commands)
    cmds = []
    seen_names: set[str] = set()
    transport = "scpi"

    # Match HTTP lines like: GET /status - Read device status
    http_re = re.compile(r"\b(GET|POST|PUT|PATCH|DELETE)\s+(/[A-Za-z0-9_./{}-]+(?:\?[^\s|`]+)?)(?:\s*[-–:|]\s*(.+))?")
    # Match SCPI commands like: `:MEAS:VOLT?` or `*IDN?` or `:VOLT <value>`
    scpi_re = re.compile(r"`?((?:\*[A-Z]{2,6}\??|:[A-Z0-9:]{2,40}\??)(?:\s+[<{\[]?[A-Za-z0-9_]+[>}\]]?)?)`?(?:\s*[-–:|]\s*(.+))?")

    for line in raw.splitlines():
        line_s = line.strip()
        if not line_s:
            continue
        hm = http_re.search(line_s)
        if hm:
            transport = "http"
            method, path_str, desc = hm.group(1), hm.group(2), (hm.group(3) or "").strip()
            cname = re.sub(r"[^a-zA-Z0-9]+", "_", f"{method}_{path_str.split('?')[0]}").strip("_").lower()
            if cname in seen_names:
                continue
            seen_names.add(cname)
            kind = _classify_command(cname, path_str, method)
            params = [
                {"name": p, "type": "string", "required": True}
                for p in re.findall(r"\{([a-zA-Z0-9_]+)\}", path_str)
            ]
            cmds.append(
                CommandSpec(
                    name=cname,
                    kind=kind,
                    transport="http",
                    method=method,
                    summary=(desc or f"{method} {path_str}")[:120],
                    wire_command=path_str,
                    parameters=params,
                    safety_limits={"require_confirm": True, "review_required": True} if kind == "actuate" else {},
                )
            )
            continue

        sm = scpi_re.search(line_s)
        if sm:
            if ";" in line_s:
                continue  # Reject lines with compound ';' SCPI chains for endpoint safety
            wire = sm.group(1).strip()
            desc = (sm.group(2) or "").strip()
            base_token = wire.split()[0]
            cname = re.sub(r"[^a-zA-Z0-9]+", "_", base_token.replace("*", "sys_").replace("?", "_query")).strip("_").lower()
            if not cname or cname in seen_names:
                continue
            seen_names.add(cname)
            # A loose manual cannot establish that a non-query command is safe to send.
            kind = "read" if wire.endswith("?") else "actuate"
            params = []
            parts = wire.split()
            if len(parts) > 1:
                arg_name = re.sub(r"[^a-zA-Z0-9_]", "", parts[1]).lower() or "value"
                wire = f"{parts[0]} {{{arg_name}}}"
                params.append({"name": arg_name, "type": "string", "required": True})
            cmds.append(
                CommandSpec(
                    name=cname,
                    kind=kind,
                    transport="scpi",
                    summary=(desc or f"SCPI command {wire}")[:120],
                    wire_command=wire,
                    parameters=params,
                    safety_limits={"require_confirm": True, "review_required": True} if kind == "actuate" else {},
                )
            )

    if not cmds:
        raise ValueError(f"Could not extract HTTP or SCPI commands from {spec_path}")

    return HardwareWrapSpec(
        slug=name_base,
        title=name_base.replace("-", " ").title(),
        transport=transport,
        endpoint=endpoint or ("http://127.0.0.1:8080" if transport == "http" else "192.168.1.50:5025"),
        source=f"datasheet:{spec_path.name}",
        description=f"Auto-compiled safety-enveloped hardware wrapper extracted from {spec_path.name}.",
        commands=cmds,
        default_safety={"require_confirm_for_actuate": True, "read_timeout_s": 3.0},
    )


def spec_from_live_http(base_url: str, slug: Optional[str] = None, timeout_s: float = 3.0) -> HardwareWrapSpec:
    """Safely probe a live LAN HTTP hardware endpoint (GET read-only) and compile a matching driver."""
    base = base_url.rstrip("/")
    probes = [
        ("openapi", "/openapi.json"),
        ("shelly", "/rpc/Shelly.GetStatus"),
        ("shelly_gen1", "/status"),
        ("klipper", "/printer/info"),
        ("tasmota", "/cm?cmnd=Status%200"),
    ]
    for kind, path in probes:
        try:
            req = urllib.request.Request(f"{base}{path}", headers={"User-Agent": "hardware-anything-wrap/0.3"})
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                if resp.status != 200:
                    continue
                body = resp.read().decode("utf-8", errors="replace")
                data = json.loads(body)
        except urllib.error.HTTPError as err:
            err.close()
            continue
        except Exception:
            continue

        if kind == "openapi" and isinstance(data, dict) and "paths" in data:
            tmp = Path("/tmp/_hw_wrap_openapi.json")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            try:
                spec = spec_from_file(tmp, slug=slug or "http-device", endpoint=base)
                spec.source = f"live-http:{base}/openapi.json"
                return spec
            finally:
                tmp.unlink(missing_ok=True)
        if kind in {"shelly", "shelly_gen1"}:
            spec = spec_from_preset("shelly-relay", endpoint=base, slug=slug or "shelly-relay")
            spec.source = f"live-http:{base}{path}"
            return spec
        if kind == "klipper":
            spec = spec_from_preset("klipper-printer", endpoint=base, slug=slug or "klipper-printer")
            spec.source = f"live-http:{base}{path}"
            return spec
        if kind == "tasmota":
            return HardwareWrapSpec(
                slug=_slugify(slug or "tasmota-device"),
                title="Tasmota Smart Device",
                transport="http",
                endpoint=base,
                source=f"live-http:{base}{path}",
                description="Auto-probed Tasmota HTTP smart device with safety-enveloped power switching.",
                commands=[
                    CommandSpec("status", "read", "http", "Read full Tasmota status JSON.", "/cm?cmnd=Status%200", "GET"),
                    CommandSpec(
                        "set_power",
                        "actuate",
                        "http",
                        "Toggle power output (ON or OFF).",
                        "/cm?cmnd=Power%20{state}",
                        "GET",
                        parameters=[{"name": "state", "type": "string", "enum": ["ON", "OFF"], "required": True}],
                        safety_limits={"require_confirm": True},
                    ),
                ],
                default_safety={"require_confirm_for_actuate": True, "read_timeout_s": 3.0},
            )

    raise RuntimeError(f"No recognized read-only hardware API responded at {base}")


def spec_from_live_scpi(host_port: str, slug: Optional[str] = None, timeout_s: float = 3.0) -> HardwareWrapSpec:
    """Send a read-only *IDN? probe to a LAN SCPI/LXI instrument and compile a safety-wrapped driver."""
    if ":" in host_port:
        host, port_s = host_port.rsplit(":", 1)
        port = int(port_s)
    else:
        host, port = host_port, 5025
    with socket.create_connection((host, port), timeout=timeout_s) as sock:
        sock.settimeout(timeout_s)
        sock.sendall(b"*IDN?\n")
        idn = sock.recv(1024).decode("utf-8", errors="replace").strip()
    if not idn:
        raise RuntimeError(f"Empty *IDN? response from {host}:{port}")
    spec = spec_from_preset("scpi-psu", endpoint=f"{host}:{port}", slug=slug or _slugify(idn.split(",")[1] if "," in idn else idn[:24]))
    spec.title = f"SCPI Instrument ({idn[:60]})"
    spec.source = f"live-scpi:{host}:{port}"
    return spec


def _render_driver_py(spec: HardwareWrapSpec) -> str:
    spec_json = json.dumps(asdict(spec), indent=2, ensure_ascii=False)
    return f'''#!/usr/bin/env python3
"""Auto-generated hardware CLI with simulated transport.

Generated by Hardware-Anything (`hw wrap`). Zero external dependencies (Python 3.11+ stdlib).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

SPEC: Dict[str, Any] = json.loads({spec_json!r})


class SafetyBlockedError(RuntimeError):
    """Raised when an actuation command violates endpoint limits, E-stop, or confirmation rules."""


class GuardedWrapper:
    def __init__(self, ledger_path: Optional[Path] = None) -> None:
        self.spec = SPEC
        self.commands = {{c["name"]: c for c in self.spec["commands"]}}
        self.estop_latched = False
        self.ledger_path = ledger_path or Path.home() / ".hardware-anything" / f"{{self.spec['slug']}}_ledger.sqlite3"
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.ledger_path))
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS receipts (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                ts_ms INTEGER NOT NULL,
                command_id TEXT UNIQUE,
                command_name TEXT NOT NULL,
                kind TEXT NOT NULL,
                status TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                prev_hash TEXT NOT NULL,
                receipt_hash TEXT NOT NULL
            )"""
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def _last_hash(self) -> str:
        row = self._conn.execute("SELECT receipt_hash FROM receipts ORDER BY seq DESC LIMIT 1").fetchone()
        return row[0] if row else "0" * 64

    def _record(self, command_id: str, command_name: str, kind: str, status: str, payload: Dict[str, Any]) -> str:
        prev = self._last_hash()
        ts_ms = int(time.time() * 1000)
        blob = json.dumps(
            {{"ts_ms": ts_ms, "command_id": command_id, "command_name": command_name, "kind": kind, "status": status, "payload": payload, "prev_hash": prev}},
            sort_keys=True,
            separators=(",", ":"),
        )
        rhash = hashlib.sha256(blob.encode("utf-8")).hexdigest()
        self._conn.execute(
            "INSERT INTO receipts (ts_ms, command_id, command_name, kind, status, payload_json, prev_hash, receipt_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (ts_ms, command_id, command_name, kind, status, json.dumps(payload, sort_keys=True), prev, rhash),
        )
        self._conn.commit()
        return rhash

    def verify_chain(self) -> Dict[str, Any]:
        rows = self._conn.execute("SELECT ts_ms, command_id, command_name, kind, status, payload_json, prev_hash, receipt_hash FROM receipts ORDER BY seq ASC").fetchall()
        expected_prev = "0" * 64
        for ts_ms, cid, cname, kind, status, pjson, prev, rhash in rows:
            if prev != expected_prev:
                return {{"valid": False, "checked": len(rows)}}
            blob = json.dumps(
                {{"ts_ms": ts_ms, "command_id": cid, "command_name": cname, "kind": kind, "status": status, "payload": json.loads(pjson), "prev_hash": prev}},
                sort_keys=True,
                separators=(",", ":"),
            )
            if hashlib.sha256(blob.encode("utf-8")).hexdigest() != rhash:
                return {{"valid": False, "checked": len(rows)}}
            expected_prev = rhash
        return {{"valid": True, "checked": len(rows)}}

    def estop(self, reason: str = "operator_estop") -> Dict[str, Any]:
        self.estop_latched = True
        cid = f"estop_{{int(time.time() * 1000)}}"
        rh = self._record(cid, "estop", "actuate", "ESTOP_LATCHED", {{"reason": reason}})
        return {{"estop_latched": True, "reason": reason, "receipt_hash": rh}}

    def validate_params(self, cmd: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        validated: Dict[str, Any] = {{}}
        for p in cmd.get("parameters", []):
            name = p["name"]
            if name not in args or args[name] is None:
                if p.get("required"):
                    raise SafetyBlockedError(f"Missing required parameter '{{name}}'")
                continue
            val = args[name]
            ptype = p.get("type", "string")
            if cmd.get("transport") in ("modbus", "mqtt"):
                if ptype == "integer" and type(val) is not int:
                    raise SafetyBlockedError("Expected integer")
                if ptype == "number" and (type(val) not in (int, float) or not 0 < abs(val) <= 1.7976931348623157e308):
                    raise SafetyBlockedError("Expected finite non-zero scale")
                if ptype == "string" and (not isinstance(val, str) or not val.strip()):
                    raise SafetyBlockedError("Expected nonempty string")
                if name == "unit_id" and 247 < val < 255:
                    raise SafetyBlockedError("Invalid Modbus station")
                if name == "topic" and (val.strip() != val or any(c in val for c in "+#\\x00")):
                    raise SafetyBlockedError("Exact topic required")
                if name in ("ts_field", "json_field") and any(not key.strip() for key in val.split(".")):
                    raise SafetyBlockedError("Expected a dotted JSON path")
            if ptype == "integer":
                val = int(val)
            elif ptype == "number":
                val = float(val)
            else:
                val = str(val)
            if "enum" in p and val not in p["enum"]:
                raise SafetyBlockedError(f"Parameter '{{name}}'={{val!r}} not in allowed set {{p['enum']}}")
            if "min" in p and val < p["min"]:
                raise SafetyBlockedError(f"Parameter '{{name}}'={{val}} below safety minimum {{p['min']}}")
            if "max" in p and val > p["max"]:
                raise SafetyBlockedError(f"Parameter '{{name}}'={{val}} exceeds safety maximum {{p['max']}}")
            validated[name] = val

        if cmd.get("transport") == "modbus" and "address" in validated and "dtype" in validated:
            if validated["address"] == 65535 and "32" in validated["dtype"]:
                raise SafetyBlockedError("Register range overflow")
        # Special servo single-step jump guard if present_tick & target_tick exist
        max_step = cmd.get("safety_limits", {{}}).get("max_step_ticks")
        if max_step is not None and "present_tick" in validated and "target_tick" in validated:
            delta = abs(int(validated["target_tick"]) - int(validated["present_tick"]))
            if delta > int(max_step):
                raise SafetyBlockedError(f"Servo step {{delta}} exceeds max_step_ticks={{max_step}}")
        return validated

    def invoke(
        self,
        command_name: str,
        params: Optional[Dict[str, Any]] = None,
        *,
        dry_run: bool = True,
        confirm: bool = False,
        command_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if command_name not in self.commands:
            raise SafetyBlockedError(f"Unknown command: {{command_name}}")
        cmd = self.commands[command_name]
        kind = cmd["kind"]

        if self.estop_latched and kind == "actuate" and not cmd.get("safety_limits", {{}}).get("bypass_confirm_for_estop"):
            raise SafetyBlockedError("Device E-STOP is latched; clear physical fault before actuation")

        cid = command_id or f"{{command_name}}_{{int(time.time() * 1000)}}"
        existing = self._conn.execute(
            "SELECT status, payload_json, receipt_hash FROM receipts WHERE command_id = ?", (cid,)
        ).fetchone()
        if existing:
            return {{
                "idempotent_replay": True,
                "command_id": cid,
                "status": existing[0],
                "payload": json.loads(existing[1]),
                "receipt_hash": existing[2],
            }}

        validated = self.validate_params(cmd, params or {{}})
        wire = cmd["wire_command"].format(**validated) if validated else cmd["wire_command"]
        if cmd["transport"] == "scpi" and any(sep in wire for sep in (";", "\\r", "\\n")):
            raise SafetyBlockedError("Compound SCPI command chains are forbidden at the endpoint")

        if kind == "actuate" and not dry_run:
            if cmd.get("safety_limits", {{}}).get("review_required"):
                raise SafetyBlockedError(
                    f"Actuation '{{command_name}}' extracted from unreviewed datasheet is blocked for live execution; inspect profile and remove review_required after verifying units/limits"
                )
            need_confirm = bool(self.spec.get("default_safety", {{}}).get("require_confirm_for_actuate", True))
            if need_confirm and not confirm and not cmd.get("safety_limits", {{}}).get("bypass_confirm_for_estop"):
                raise SafetyBlockedError(
                    f"Actuation '{{command_name}}' blocked: omit --live for dry-run or add --confirm for simulation"
                )

        status = "DRY_RUN" if dry_run else "EXECUTED_SIMULATED_TRANSPORT"
        payload = {{
            "slug": self.spec["slug"],
            "transport": cmd["transport"],
            "endpoint": self.spec["endpoint"],
            "method": cmd.get("method", "GET"),
            "wire_command": wire,
            "parameters": validated,
            "dry_run": dry_run,
            "kind": kind,
        }}
        rhash = self._record(cid, command_name, kind, status, payload)
        return {{"command_id": cid, "status": status, "payload": payload, "receipt_hash": rhash}}


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog=f"hw-{{SPEC['slug']}}", description=SPEC["description"])
    parser.add_argument("--ledger", type=Path, default=None, help="SQLite WAL receipt ledger path")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("list", help="List wrapped commands, safety envelopes, and wire specs")
    sub.add_parser("verify-receipts", help="Verify offline SHA-256 receipt chain")
    p_call = sub.add_parser("call", help="Invoke a wrapped hardware command")
    p_call.add_argument("command_name")
    p_call.add_argument("--params", default="{{}}", help="JSON object of command parameters")
    p_call.add_argument("--live", action="store_true", help="Test confirmation gates on simulated transport only")
    p_call.add_argument("--confirm", action="store_true", help="Confirm simulated actuation")
    p_call.add_argument("--command-id", default=None, help="Idempotency key")

    args = parser.parse_args(argv)
    drv = GuardedWrapper(ledger_path=args.ledger)
    try:
        if args.action == "list":
            print(json.dumps({{"slug": SPEC["slug"], "endpoint": SPEC["endpoint"], "commands": SPEC["commands"]}}, indent=2))
            return 0
        if args.action == "verify-receipts":
            print(json.dumps(drv.verify_chain(), indent=2))
            return 0
        if args.action == "call":
            try:
                res = drv.invoke(
                    args.command_name,
                    json.loads(args.params),
                    dry_run=not args.live,
                    confirm=args.confirm,
                    command_id=args.command_id,
                )
                print(json.dumps(res, indent=2))
                return 0
            except SafetyBlockedError as exc:
                print(json.dumps({{"blocked": True, "error": str(exc)}}, indent=2))
                return 2
    finally:
        drv.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''


def _render_mcp_tools(spec: HardwareWrapSpec) -> Dict[str, Any]:
    tools = []
    for c in spec.commands:
        props: Dict[str, Any] = {}
        req: List[str] = []
        for p in c.parameters:
            ps: Dict[str, Any] = {"type": p.get("type", "string")}
            if "min" in p:
                ps["minimum"] = p["min"]
            if "max" in p:
                ps["maximum"] = p["max"]
            if "enum" in p:
                ps["enum"] = p["enum"]
            props[p["name"]] = ps
            if p.get("required"):
                req.append(p["name"])
        if c.kind == "actuate":
            props["dry_run"] = {"type": "boolean", "default": True}
            props["confirm"] = {"type": "boolean", "default": False}
            props["command_id"] = {"type": "string"}
        tools.append(
            {
                "name": f"{spec.slug.replace('-', '_')}_{c.name}",
                "description": f"[{c.kind.upper()}] {c.summary}",
                "inputSchema": {
                    "type": "object",
                    "properties": props,
                    "required": req,
                    "additionalProperties": False,
                },
            }
        )
    raw = json.dumps(tools, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return {
        "server": f"hardware-anything/{spec.slug}",
        "schema_utf8_bytes": len(raw),
        "estimated_prompt_tokens": max(1, len(raw) // 4),
        "tools": tools,
    }


def _render_openmhs(spec: HardwareWrapSpec) -> Dict[str, Any]:
    return {
        "protocol": "openmhs-0.9-aligned",
        "device_id": f"{spec.transport}:{spec.slug}:0",
        "title": spec.title,
        "endpoint": spec.endpoint,
        "source": spec.source,
        "safety_envelope": spec.default_safety,
        "capabilities": [
            {
                "name": c.name,
                "kind": c.kind,
                "wire_command": c.wire_command,
                "safety_limits": c.safety_limits,
            }
            for c in spec.commands
        ],
    }


def _render_skill_md(spec: HardwareWrapSpec, driver_filename: str) -> str:
    read_cmds = [c for c in spec.commands if c.kind == "read"]
    act_cmds = [c for c in spec.commands if c.kind == "actuate"]
    lines = [
        "---",
        f"name: hw-{spec.slug}",
        f"description: Simulate {spec.title} via a safety-enveloped CLI ({driver_filename}) with dry-run defaults, hard bounds, and SHA-256 receipts.",
        "license: Apache-2.0",
        "metadata:",
        "  generated_by: hardware-anything-wrap",
        f"  transport: {spec.transport}",
        "---",
        "",
        f"# {spec.title}",
        "",
        "This wrapper only simulates transport. Even `--live` does not connect to a device.",
        "",
        "## Quick Commands",
        "",
        "```sh",
        f"python3 {driver_filename} list",
    ]
    if read_cmds:
        lines.append(f"python3 {driver_filename} call {read_cmds[0].name}")
    if act_cmds:
        lines.append("# Inspect required parameters before simulating an actuation.")
    lines.extend(
        [
            f"python3 {driver_filename} verify-receipts",
            "```",
            "",
            "## Safety Rules Enforced at the Endpoint",
            f"- Default safety envelope: `{json.dumps(spec.default_safety, sort_keys=True)}`",
            "- Omit `--live` to dry-run. Review parameter limits and confirmation requirements before simulating writes.",
            "- Always pass a unique `--command-id` so retries replay safely instead of double-actuating.",
            "",
        ]
    )
    return "\n".join(lines)


def _render_tests_py(spec: HardwareWrapSpec, driver_module: str) -> str:
    first_read = next((c for c in spec.commands if c.kind == "read"), None)
    first_act = next((c for c in spec.commands if c.kind == "actuate"), None)
    # Build safe valid sample params for first_read and first_act
    def _sample(c: Optional[CommandSpec]) -> Dict[str, Any]:
        if not c:
            return {}
        out: Dict[str, Any] = {}
        for p in c.parameters:
            if "enum" in p and p["enum"]:
                out[p["name"]] = p["enum"][0]
            elif p.get("type") in {"integer", "number"}:
                lo = p.get("min", 1)
                hi = p.get("max", lo + 10)
                val = lo if p.get("type") == "integer" else round((lo + min(hi, lo + 2)) / 2, 2)
                out[p["name"]] = int(val) if p.get("type") == "integer" else val
            else:
                out[p["name"]] = "sample"
        if "present_tick" in out and "target_tick" in out:
            out["present_tick"] = 2000
            out["target_tick"] = 2100
        return out

    read_name = first_read.name if first_read else ""
    read_params = json.dumps(_sample(first_read))
    act_name = first_act.name if first_act else ""
    act_params = json.dumps(_sample(first_act))
    # Find an out-of-bounds param test if any numeric max exists
    oob_param = None
    if first_act:
        for p in first_act.parameters:
            if "max" in p:
                oob_param = (p["name"], p["max"] + 999)
                break
    oob_json = json.dumps({**_sample(first_act), oob_param[0]: oob_param[1]}) if oob_param else "None"

    return f'''"""Auto-generated verification suite for a simulated wrapper."""

import tempfile
import unittest
from pathlib import Path

import {driver_module} as drv_mod


class TestWrappedDriver(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.drv = drv_mod.GuardedWrapper(ledger_path=Path(self._td.name) / "ledger.sqlite3")

    def tearDown(self) -> None:
        self.drv.close()
        self._td.cleanup()

    def test_read_and_idempotency(self) -> None:
        if {bool(read_name)!r}:
            r1 = self.drv.invoke({read_name!r}, {read_params}, command_id="read-1")
            r2 = self.drv.invoke({read_name!r}, {read_params}, command_id="read-1")
            self.assertEqual(r1["receipt_hash"], r2["receipt_hash"])
            self.assertTrue(r2.get("idempotent_replay"))
        self.assertTrue(self.drv.verify_chain()["valid"])

    def test_actuate_confirmation_and_estop(self) -> None:
        if not {bool(act_name)!r}:
            return
        # Dry-run succeeds
        dry = self.drv.invoke({act_name!r}, {act_params}, dry_run=True, command_id="act-dry")
        self.assertEqual(dry["status"], "DRY_RUN")
        # Live without --confirm is blocked if confirmation is required
        cmd_meta = self.drv.commands[{act_name!r}]
        if not cmd_meta.get("safety_limits", {{}}).get("bypass_confirm_for_estop"):
            with self.assertRaises(drv_mod.SafetyBlockedError):
                self.drv.invoke({act_name!r}, {act_params}, dry_run=False, confirm=False, command_id="act-noconf")
            # E-stop blocks live actuation even with confirm
            self.drv.estop("unit_test_estop")
            with self.assertRaises(drv_mod.SafetyBlockedError):
                self.drv.invoke({act_name!r}, {act_params}, dry_run=False, confirm=True, command_id="act-estop")

    def test_out_of_bounds_rejected(self) -> None:
        oob = {oob_json}
        if oob is None or not {bool(act_name)!r}:
            return
        with self.assertRaises(drv_mod.SafetyBlockedError):
            self.drv.invoke({act_name!r}, oob, dry_run=True, command_id="act-oob")


if __name__ == "__main__":
    unittest.main()
'''


def emit_wrapped_package(spec: HardwareWrapSpec, out_dir: Path, run_verify: bool = False) -> Dict[str, Any]:
    pkg_dir = out_dir / spec.slug
    pkg_dir.mkdir(parents=True, exist_ok=True)
    py_mod = f"{spec.slug.replace('-', '_')}_driver"
    driver_file = pkg_dir / f"{py_mod}.py"
    mcp_file = pkg_dir / "mcp_tools.json"
    mhs_file = pkg_dir / "openmhs.json"
    skill_file = pkg_dir / "SKILL.md"
    test_file = pkg_dir / f"test_{py_mod}.py"

    driver_file.write_text(_render_driver_py(spec), encoding="utf-8")
    driver_file.chmod(0o755)
    mcp_doc = _render_mcp_tools(spec)
    mcp_file.write_text(json.dumps(mcp_doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    mhs_file.write_text(json.dumps(_render_openmhs(spec), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    skill_file.write_text(_render_skill_md(spec, driver_file.name), encoding="utf-8")
    test_file.write_text(_render_tests_py(spec, py_mod), encoding="utf-8")

    verified = None
    verify_output = ""
    if run_verify:
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "unittest", test_file.name],
            cwd=str(pkg_dir),
            capture_output=True,
            text=True,
            timeout=30,
        )
        verified = proc.returncode == 0
        verify_output = (proc.stderr or proc.stdout or "").strip()

    return {
        "ok": True if verified is not False else False,
        "slug": spec.slug,
        "title": spec.title,
        "transport": spec.transport,
        "source": spec.source,
        "output_dir": str(pkg_dir),
        "generated_transport": "simulated",
        "commands_total": len(spec.commands),
        "read_commands": sum(1 for c in spec.commands if c.kind == "read"),
        "actuate_commands": sum(1 for c in spec.commands if c.kind == "actuate"),
        "mcp_schema_bytes": mcp_doc["schema_utf8_bytes"],
        "mcp_est_tokens": mcp_doc["estimated_prompt_tokens"],
        "skill_bytes": skill_file.stat().st_size,
        "files": [driver_file.name, mcp_file.name, mhs_file.name, skill_file.name, test_file.name],
        "tests_verified": verified,
        "test_summary": verify_output.splitlines()[-1] if verify_output else "",
    }

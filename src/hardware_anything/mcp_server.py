"""Native MCP stdio server exposing physical & virtual hardware capabilities to Claude Code, Codex, Cursor, OpenClaw."""

from __future__ import annotations

import json
import sys
from typing import Any, Dict, List, Optional

from . import __version__
from .ask_world import WorldRouter
from .calibrate import calibrate_linear_rig
from .discovery import scan_all
from .doctor import run_doctor
from .drivers.camera import capture_camera_frame, capture_verified_look, read_host_power
from .drivers.modbus_tcp import DTYPE_REGS, read_modbus_tcp
from .drivers.mqtt_client import read_mqtt_once
from .mhs_server import HardwareRuntime
from .protocol import DeviceHaltedError, SafetyViolationError


MCP_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "hw_scan",
        "description": "Discover real physical hardware connected to this machine (cameras, mics, USB serial/ESP32/servos, power sensors) plus the virtual test rig.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "include_sim": {"type": "boolean", "default": True},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "hw_sense",
        "description": "Read a live hardware sensor (host power, camera frame metadata, or virtual rig position/contact force).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "device_id": {"type": "string", "description": "Device ID returned by hw_scan (e.g., sys:power:0, cam:avfoundation:0, sim:linear-rig:0)."},
            },
            "required": ["device_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "hw_calibrate",
        "description": "Run bounded low-force micro-probes on the actuator to discover its real contact offset, stiffness, and slip after remounting.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "probe_force_n": {"type": "number", "minimum": 0.1, "maximum": 1.25, "default": 0.8},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "hw_act_move",
        "description": "Move the guarded linear actuator within endpoint-enforced safety limits. Returns a SHA-256 chained receipt; refuses unsafe force/travel or unresolved UNKNOWN_OUTCOME.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target_mm": {"type": "number", "minimum": 0.0, "maximum": 50.0},
                "force_n": {"type": "number", "minimum": 0.0, "maximum": 5.0, "default": 2.0},
                "velocity_mm_s": {"type": "number", "minimum": 1.0, "maximum": 100.0, "default": 40.0},
                "command_id": {"type": "string", "description": "Idempotency key so retries never double-actuate."},
            },
            "required": ["target_mm"],
            "additionalProperties": False,
        },
    },
    {
        "name": "hw_estop",
        "description": "Immediately latch emergency stop on the endpoint and cut actuation power.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "reason": {"type": "string", "default": "agent_requested_estop"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "hw_verify_receipts",
        "description": "Verify the offline SHA-256 receipt chain and inspect any unresolved UNKNOWN_OUTCOME commands.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "hw_look",
        "description": "Capture consecutive frames from a local camera (or declared simulation fault) and verify liveness, motion diff, and non-blackout before actuation.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "device_index": {"type": "string", "default": "0"},
                "sim_fault": {"type": "string", "enum": ["none", "frozen", "blackout"]},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "hw_ask_world",
        "description": "Route a physical-world query: answer locally from wired hardware ($0) first, or prepare a local MRTR request with budget limits. No external dispatch.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "question": {"type": "string"},
                "budget_usd": {"type": "number", "minimum": 0.0, "maximum": 100.0, "default": 1.0},
                "max_attempts": {"type": "integer", "minimum": 1, "maximum": 5, "default": 2},
                "owner_approved": {"type": "boolean", "default": False},
            },
            "required": ["question"],
            "additionalProperties": False,
        },
    },
    {
        "name": "hw_modbus_read",
        "description": "Read-only Modbus TCP register query (FC 03 holding / FC 04 input) enforcing station ID, dtype/byte order, scale, and physical unit.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string"},
                "port": {"type": "integer", "minimum": 1, "maximum": 65535, "default": 502},
                "unit_id": {"type": "integer", "minimum": 0, "maximum": 255},
                "address": {"type": "integer", "minimum": 0, "maximum": 65535},
                "function_code": {"type": "integer", "enum": [3, 4], "default": 4},
                "dtype": {"type": "string", "enum": sorted(DTYPE_REGS), "default": "uint16"},
                "scale": {"type": "number", "default": 1.0},
                "unit": {"type": "string", "minLength": 1},
                "mapping_version": {"type": "string"},
                "timeout_s": {"type": "number", "minimum": 0.1, "maximum": 10.0, "default": 3.0},
            },
            "required": ["host", "unit_id", "address", "unit"],
            "additionalProperties": False,
        },
    },
    {
        "name": "hw_mqtt_read",
        "description": "Read-only single-topic MQTT 3.1.1 telemetry reader. Hard-rejects '+'/'#' wildcards and skips stale retained messages unless allow_retained=True.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string"},
                "topic": {"type": "string", "minLength": 1},
                "port": {"type": "integer", "minimum": 1, "maximum": 65535, "default": 1883},
                "json_field": {"type": "string"},
                "ts_field": {"type": "string"},
                "unit": {"type": "string"},
                "max_age_ms": {"type": "integer", "minimum": 0, "default": 15000},
                "allow_retained": {"type": "boolean", "default": False},
                "timeout_s": {"type": "number", "minimum": 0.1, "maximum": 10.0, "default": 5.0},
            },
            "required": ["host", "topic"],
            "additionalProperties": False,
        },
    },
    {
        "name": "hw_doctor",
        "description": "Run local OS, Python, SQLite WAL, ffmpeg, MCP, and hardware discovery readiness diagnostics without actuating hardware.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
]


def handle_mcp_request(req: Dict[str, Any], runtime: HardwareRuntime) -> Optional[Dict[str, Any]]:
    rid = req.get("id")
    method = req.get("method")
    params = req.get("params") or {}

    if method == "notifications/initialized":
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": rid,
            "result": {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "hardware-anything", "version": __version__},
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": MCP_TOOLS}}
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        try:
            if name == "hw_scan":
                data: Any = {"devices": scan_all(include_sim=bool(args.get("include_sim", True)))}
            elif name == "hw_sense":
                dev_id = str(args["device_id"])
                if dev_id == "sys:power:0":
                    data = read_host_power()
                elif dev_id.startswith("cam:"):
                    idx = dev_id.split(":")[-1]
                    data = capture_camera_frame(device_index=idx)
                elif dev_id == runtime.rig.device_id:
                    data = runtime.rig.sense_state()
                else:
                    raise KeyError(f"Unknown device_id: {dev_id}")
            elif name == "hw_calibrate":
                data = calibrate_linear_rig(runtime.rig, probe_force_n=float(args.get("probe_force_n", 0.8)))
            elif name == "hw_act_move":
                data = runtime.rig.act_move(
                    target_mm=float(args["target_mm"]),
                    max_force_n=float(args.get("force_n", 2.0)),
                    velocity_mm_s=float(args.get("velocity_mm_s", 40.0)),
                    command_id=args.get("command_id"),
                )
            elif name == "hw_estop":
                data = runtime.rig.estop(command_id="mcp_estop", reason=str(args.get("reason", "mcp_estop")))
            elif name == "hw_verify_receipts":
                data = {
                    "chain": runtime.ledger.verify_chain(),
                    "unknown_outcomes": runtime.ledger.list_unknown_outcomes(),
                }
            elif name == "hw_look":
                data = capture_verified_look(
                    device_index=str(args.get("device_index", "0")),
                    sim_fault=args.get("sim_fault"),
                )
            elif name == "hw_ask_world":
                router = WorldRouter()
                try:
                    data = router.ask(
                        str(args["question"]),
                        budget_usd=float(args.get("budget_usd", 1.0)),
                        max_attempts=int(args.get("max_attempts", 2)),
                        owner_approved=args.get("owner_approved", False),
                    )
                finally:
                    router.close()
            elif name == "hw_modbus_read":
                data = read_modbus_tcp(
                    str(args["host"]),
                    port=args.get("port", 502),
                    unit_id=args["unit_id"],
                    address=args["address"],
                    function_code=args.get("function_code", 4),
                    dtype=str(args.get("dtype", "uint16")),
                    scale=args.get("scale", 1.0),
                    unit=str(args["unit"]),
                    mapping_version=args.get("mapping_version"),
                    timeout_s=min(float(args.get("timeout_s", 3.0)), 10.0),
                )
            elif name == "hw_mqtt_read":
                data = read_mqtt_once(
                    str(args["host"]),
                    str(args["topic"]),
                    port=args.get("port", 1883),
                    json_field=args.get("json_field"),
                    ts_field=args.get("ts_field"),
                    unit=args.get("unit"),
                    max_age_ms=args.get("max_age_ms", 15000),
                    allow_retained=bool(args.get("allow_retained", False)),
                    timeout_s=min(float(args.get("timeout_s", 5.0)), 10.0),
                )
            elif name == "hw_doctor":
                data = run_doctor()
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "error": {"code": -32601, "message": f"Unknown tool: {name}"},
                }
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}],
                    "isError": False,
                },
            }
        except (SafetyViolationError, DeviceHaltedError, KeyError, ValueError, TypeError) as exc:
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"error": str(exc)}, ensure_ascii=False)}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": rid,
        "error": {"code": -32601, "message": f"Unsupported MCP method: {method}"},
    }


def serve_mcp_stdio(runtime: Optional[HardwareRuntime] = None) -> None:
    rt = runtime or HardwareRuntime()
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        req = json.loads(line)
        resp = handle_mcp_request(req, rt)
        if resp is not None:
            print(json.dumps(resp, ensure_ascii=False), flush=True)

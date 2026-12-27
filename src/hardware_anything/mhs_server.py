"""OpenMHS 0.9-aligned JSON-RPC 2.0 HTTP & stdio server for physical and simulated endpoints."""

from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional

from .calibrate import calibrate_linear_rig
from .discovery import scan_all
from .drivers.camera import read_host_power
from .drivers.virtual_rig import VirtualLinearRig
from .protocol import DeviceHaltedError, ReceiptLedger, SafetyViolationError


class HardwareRuntime:
    """Shared runtime state for CLI, MCP stdio server, and OpenMHS JSON-RPC HTTP server."""

    def __init__(self, ledger: Optional[ReceiptLedger] = None) -> None:
        self.ledger = ledger or ReceiptLedger()
        self.rig = VirtualLinearRig(ledger=self.ledger)

    def handle_mhs_rpc(self, req: Dict[str, Any]) -> Dict[str, Any]:
        rid = req.get("id")
        if req.get("jsonrpc") != "2.0" or not isinstance(req.get("method"), str):
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "error": {"code": -32600, "message": "MHS.PROTOCOL.INVALID_REQUEST"},
            }
        method = req["method"]
        params = req.get("params") or {}
        try:
            if method == "mhs.devices.list":
                res: Any = {"devices": scan_all(include_sim=True)}
            elif method == "mhs.device.describe":
                dev_id = params.get("device_id", self.rig.device_id)
                devices = scan_all(include_sim=True)
                match = next((d for d in devices if d["device_id"] == dev_id), None)
                if not match:
                    raise KeyError(f"Unknown device_id: {dev_id}")
                res = match
            elif method == "mhs.sense":
                dev_id = params.get("device_id", self.rig.device_id)
                if dev_id == "sys:power:0":
                    res = read_host_power()
                elif dev_id == self.rig.device_id:
                    res = self.rig.sense_state()
                else:
                    raise KeyError(f"Unsupported sense target over RPC: {dev_id}")
            elif method == "mhs.command":
                action = params.get("action", "act.move")
                cmd_id = params.get("command_id")
                if action == "act.move":
                    res = self.rig.act_move(
                        target_mm=float(params["target_mm"]),
                        max_force_n=float(params.get("force_n", 2.0)),
                        velocity_mm_s=float(params.get("velocity_mm_s", 40.0)),
                        command_id=cmd_id,
                    )
                elif action == "calibrate":
                    res = calibrate_linear_rig(self.rig)
                elif action == "reconcile_unknown":
                    res = self.rig.reconcile_unknown(str(params["command_id"]))
                else:
                    raise ValueError(f"Unsupported action: {action}")
            elif method == "mhs.safety.estop":
                res = self.rig.estop(
                    command_id=str(params.get("command_id", "estop_now")),
                    reason=str(params.get("reason", "rpc_estop")),
                )
            elif method == "mhs.safety.reset":
                res = self.rig.reset_estop(
                    command_id=str(params.get("command_id", "reset_now")),
                    operator_confirm=bool(params.get("operator_confirm", False)),
                )
            elif method == "mhs.evidence.verify":
                res = self.ledger.verify_chain()
            elif method == "mhs.evidence.recent":
                res = {"receipts": self.ledger.recent(int(params.get("limit", 20)))}
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }
            return {"jsonrpc": "2.0", "id": rid, "result": res}
        except SafetyViolationError as exc:
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "error": {"code": -32001, "message": f"MHS.SAFETY.ENVELOPE_REJECTED: {exc}"},
            }
        except DeviceHaltedError as exc:
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "error": {"code": -32002, "message": f"MHS.SAFETY.ESTOPPED: {exc}"},
            }
        except (KeyError, ValueError, TypeError) as exc:
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "error": {"code": -32602, "message": f"Invalid params: {exc}"},
            }


def serve_mhs_http(host: str = "127.0.0.1", port: int = 7400, runtime: Optional[HardwareRuntime] = None) -> None:
    rt = runtime or HardwareRuntime()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/healthz":
                body = json.dumps({"ok": True, "protocol": "openmhs-0.9-projection", "estopped": rt.rig.estopped}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            try:
                req = json.loads(raw.decode("utf-8"))
            except Exception as exc:
                resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}
            else:
                resp = rt.handle_mhs_rpc(req)
            body = json.dumps(resp, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer((host, port), Handler)
    try:
        server.serve_forever()
    finally:
        server.server_close()


def serve_mhs_stdio(runtime: Optional[HardwareRuntime] = None) -> None:
    rt = runtime or HardwareRuntime()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req = json.loads(line)
        print(json.dumps(rt.handle_mhs_rpc(req), ensure_ascii=False), flush=True)

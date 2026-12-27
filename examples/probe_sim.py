#!/usr/bin/env python3
"""Run two synthetic MCP sessions. A completed command can still miss its goal."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Timer

RIG = "sim:linear-rig:0"
TRIGGER_MM = 15.0  # Default button threshold in VirtualRigConfig
SRC = Path(__file__).resolve().parents[1] / "src"

# Use the checkout's stdio server. Bind the virtual rig explicitly and refuse
# discovery, power reads and camera capture even if the request list changes.
SERVER = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from hardware_anything import mcp_server as mcp
from hardware_anything.drivers.virtual_rig import VirtualLinearRig
from hardware_anything.protocol import ReceiptLedger
def disabled(*args, **kwargs):
    raise RuntimeError("Simulation only")
mcp.scan_all = mcp.read_host_power = mcp.capture_camera_frame = disabled
ledger = ReceiptLedger(Path("session.sqlite3"))
try:
    runtime = mcp.HardwareRuntime(ledger=ledger)
    if type(runtime.rig) is not VirtualLinearRig:
        raise RuntimeError("Expected the virtual rig")
    mcp.serve_mcp_stdio(runtime)
finally:
    ledger.close()
"""


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def exchange(proc, force, expect_hit):
    def request(number, method, **params):
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        if number is not None:
            message["id"] = number
        print(json.dumps(message), file=proc.stdin, flush=True)
        if number is None:
            return
        line = proc.stdout.readline()
        require(line, "No reply from the local simulator")
        reply = json.loads(line)
        require(reply.get("jsonrpc") == "2.0" and reply.get("id") == number and "result" in reply,
                "Unexpected MCP response")
        return reply["result"]

    def tool(number, name, **args):
        result = request(number, "tools/call", name=name, arguments=args)
        require(not result.get("isError"), name + " failed")
        return json.loads(result["content"][0]["text"])

    version = "2025-03-26"
    hello = request(1, "initialize", protocolVersion=version, capabilities={},
                    clientInfo={"name": "simulation-probe", "version": "1"})
    require(hello["protocolVersion"] == version, "Unexpected protocol version")
    request(None, "notifications/initialized")
    names = {item["name"] for item in request(2, "tools/list")["tools"]}
    require({"hw_sense", "hw_act_move", "hw_verify_receipts"} <= names, "Missing tool")
    before = tool(3, "hw_sense", device_id=RIG)
    require(before["simulation"] is True and before["device_id"] == RIG
            and before["target_triggered"] is False and before["load_pos_mm"] == 0, "Expected a fresh virtual rig")
    command_id = f"trial-{force}"
    move = tool(4, "hw_act_move", command_id=command_id, target_mm=17, force_n=force)
    after = tool(5, "hw_sense", device_id=RIG)
    audit = tool(6, "hw_verify_receipts")
    require(move["status"] == "completed" and move["device_id"] == RIG
            and move["command_id"] == command_id
            and move["params"]["target_mm"] == 17 and move["params"]["force_n"] == force,
            "Receipt does not match the request")
    require(after["simulation"] is True and after["device_id"] == RIG
            and after["load_pos_mm"] == move["result"]["load_pos_mm"]
            and (after["load_pos_mm"] >= TRIGGER_MM) is expect_hit
            and after["target_triggered"] is expect_hit
            and move["result"]["target_triggered"] is expect_hit
            and move["result"]["stalled_at_force_limit"] is (not expect_hit),
            "Unexpected simulated outcome")
    require(audit["chain"] == {"valid": True, "checked": 1} and audit["unknown_outcomes"] == [],
            "Expected one resolved receipt in this session")
    return {"simulation": True, "target_mm": 17, "force_n": force, "status": move["status"],
            "load_mm": after["load_pos_mm"], "stalled": move["result"]["stalled_at_force_limit"],
            "target_triggered": after["target_triggered"], "receipts": audit["chain"]["checked"]}


def trial(force, expect_hit):
    with tempfile.TemporaryDirectory(prefix="sim-") as home:
        env = {"HOME": home, "USERPROFILE": home, "TMPDIR": home}
        with subprocess.Popen([sys.executable, "-IBSu", "-c", SERVER, str(SRC)],
                              cwd=home, env=env, text=True, encoding="utf-8",
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
            timeout = Timer(10, proc.kill)
            timeout.start()
            try:
                row = exchange(proc, force, expect_hit)
                proc.stdin.close()
                require(proc.wait() == 0, "Simulator exited early")
                return row
            finally:
                if proc.poll() is None:
                    proc.kill()
                timeout.cancel()


if __name__ == "__main__":
    require((SRC / "hardware_anything/mcp_server.py").is_file(), "Run from a source checkout")
    print(json.dumps([trial(0.8, False), trial(2.0, True)], indent=2))

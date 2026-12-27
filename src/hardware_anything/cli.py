"""Clean agent-native CLI (`hw`) for Hardware-Anything."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import __version__
from .calibrate import calibrate_linear_rig
from .discovery import scan_all
from .drivers.camera import capture_camera_frame, read_host_power, verify_stream_liveness
from .drivers.lan_scpi import inspect_moonraker_printer, inspect_shelly_relay, query_scpi_tcp
from .drivers.serial_bus import analyze_serial_log, probe_serial_port
from .drivers.servo_sts3215 import ServoLimits, build_safe_goal_position_packet
from .drivers.virtual_rig import VirtualRigConfig
from .hub import BUILTIN_REGISTRY, init_driver_scaffold
from .mcp_server import serve_mcp_stdio
from .mhs_server import HardwareRuntime, serve_mhs_http, serve_mhs_stdio
from .openenv_adapter import HardwareOpenEnv
from .protocol import DeviceHaltedError, ReceiptLedger, SafetyViolationError
from .web_ui import serve_ui


def _emit(payload: Any, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    if isinstance(payload, dict):
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(payload)


def run_demo(as_json: bool = False) -> Dict[str, Any]:
    """60-second zero-hardware walkthrough proving real discovery, freshness catch, active calibration, safety block, and UNKNOWN_OUTCOME recovery."""
    with tempfile.TemporaryDirectory(prefix="hw_demo_") as td:
        ledger = ReceiptLedger(Path(td) / "demo_ledger.sqlite3")
        rt = HardwareRuntime(ledger=ledger)
        devices = scan_all(include_sim=True)
        power = read_host_power()

        # 1. Freshness check: connected camera returning identical stale frame -> HOLD
        now = int(time.time() * 1000)
        frozen = verify_stream_liveness(
            [(b"frame-A", now - 200), (b"frame-A", now - 100), (b"frame-A", now)],
            max_age_ms=5000,
            now_ms=now,
        )

        # 2. Active physical self-calibration on remounted virtual rig
        cal = calibrate_linear_rig(rt.rig, probe_force_n=0.8)

        # 3. Safe press using discovered contact offset
        rec_target = cal["recommended_relative_press_mm"] or 15.0
        press = rt.rig.act_move(target_mm=rec_target, max_force_n=2.0, command_id="demo_press_1")

        # 4. Unsafe command rejected at endpoint (never trusting model)
        try:
            rt.rig.act_move(target_mm=15.0, max_force_n=12.0, command_id="demo_unsafe")
            unsafe_blocked = False
            unsafe_msg = ""
        except SafetyViolationError as exc:
            unsafe_blocked = True
            unsafe_msg = str(exc)

        # 5. Mid-command disconnect -> UNKNOWN_OUTCOME blocks blind retry -> sensor reconciliation clears it
        rt.rig.cfg.inject_disconnect_next = True
        unk = rt.rig.act_move(target_mm=5.0, max_force_n=1.5, command_id="demo_drop_1")
        try:
            rt.rig.act_move(target_mm=10.0, max_force_n=1.5, command_id="demo_blind_retry")
            blind_retry_blocked = False
        except SafetyViolationError:
            blind_retry_blocked = True
        reconciled = rt.rig.reconcile_unknown("demo_drop_1")
        chain = ledger.verify_chain()
        ledger.close()

    summary = {
        "discovered_devices": len(devices),
        "real_local_devices": [d["device_id"] for d in devices if not d["simulation"]],
        "host_power": {"source": power["power_source"], "battery_percent": power["battery_percent"]},
        "frozen_camera_guard": {"liveness_ok": frozen["liveness_ok"], "reason": frozen["reason"], "may_actuate": frozen["may_actuate"]},
        "active_calibration": {
            "true_hidden_contact_mm": rt.rig.cfg.contact_offset_mm,
            "discovered_contact_mm": cal["discovered"]["contact_offset_mm_est"],
            "probes_used": cal["probes_executed"],
            "recommended_press_mm": cal["recommended_relative_press_mm"],
        },
        "press_after_calibration": {
            "status": press["status"],
            "target_triggered": press["result"]["target_triggered"],
            "receipt_hash": press["receipt_hash"][:16],
        },
        "endpoint_safety_rejection": {"blocked": unsafe_blocked, "error": unsafe_msg},
        "disconnect_recovery": {
            "initial_status": unk["status"],
            "blind_retry_blocked": blind_retry_blocked,
            "after_reconcile": reconciled["status"],
        },
        "receipt_chain": chain,
    }
    if as_json:
        _emit(summary, True)
    else:
        print(f"Hardware-Anything v{__version__} · Make ALL Physical Hardware Agent-Native\n")
        print(f"  1. Local Hardware Scan   : {summary['discovered_devices']} device(s) found -> {', '.join(summary['real_local_devices']) or 'sim only'}")
        print(f"  2. Frozen Stream Guard   : connected=True, liveness_ok={frozen['liveness_ok']} ({frozen['reason']}) -> may_actuate={frozen['may_actuate']}")
        print(f"  3. Active Calibration    : hidden contact {rt.rig.cfg.contact_offset_mm} mm -> discovered {cal['discovered']['contact_offset_mm_est']} mm in {cal['probes_executed']} micro-probes")
        print(f"  4. Calibrated Actuation  : target_triggered={press['result']['target_triggered']} (receipt {press['receipt_hash'][:12]}...)")
        print(f"  5. Endpoint Safety Block : 12.0 N request -> BLOCKED ({unsafe_msg})")
        print(f"  6. Disconnect Recovery   : status={unk['status']} -> blind_retry_blocked={blind_retry_blocked} -> {reconciled['status']}")
        print(f"  7. Receipt Audit Chain   : valid={chain['valid']} ({chain['checked']} chained SHA-256 receipts)\n")
        print("Next: hw scan --json | hw mcp | hw mhs --port 7400")
    return summary


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="hw",
        description="Hardware-Anything: turn any physical device into an agent-native CLI, MCP server, and OpenMHS endpoint.",
    )
    parser.add_argument("--version", action="version", version=f"hardware-anything {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_demo = sub.add_parser("demo", help="Run zero-hardware end-to-end demo on this machine")
    p_demo.add_argument("--json", action="store_true")

    p_scan = sub.add_parser("scan", help="Discover real local cameras, audio, USB serial/ESP32, power sensors, LAN mDNS, and virtual rig")
    p_scan.add_argument("--no-sim", action="store_true")
    p_scan.add_argument("--lan", action="store_true", help="Also browse local LAN via mDNS/Bonjour (ESPHome, OctoPrint, LXI, IPP)")
    p_scan.add_argument("--json", action="store_true")

    p_hub = sub.add_parser("hub", help="List built-in Hardware-Hub drivers")
    p_hub.add_argument("--json", action="store_true")

    p_init = sub.add_parser("init-driver", help="Generate a safety-enveloped Hardware-Hub driver scaffold")
    p_init.add_argument("name")
    p_init.add_argument("--out", default=".")

    p_sense = sub.add_parser("sense", help="Read live state from a device (sys:power:0, cam:avfoundation:0, sim:linear-rig:0)")
    p_sense.add_argument("device_id")
    p_sense.add_argument("--out", help="Output JPEG path for camera capture")
    p_sense.add_argument("--json", action="store_true")

    p_cal = sub.add_parser("calibrate", help="Run safe bounded micro-probes to discover device contact offset & compliance")
    p_cal.add_argument("--force", type=float, default=0.8)
    p_cal.add_argument("--offset-mm", type=float, default=12.5, help="Simulated object offset (mm)")
    p_cal.add_argument("--slip", type=float, default=0.0, help="Simulated slip ratio [0.0..1.0]")
    p_cal.add_argument("--json", action="store_true")

    p_act = sub.add_parser("act", help="Move guarded actuator with safety envelope & chained SHA-256 receipt")
    p_act.add_argument("--target-mm", type=float, required=True)
    p_act.add_argument("--force-n", type=float, default=2.0)
    p_act.add_argument("--velocity", type=float, default=40.0)
    p_act.add_argument("--command-id", default=None)
    p_act.add_argument("--json", action="store_true")

    p_serial = sub.add_parser("serial-log", help="Analyze a JSONL serial/ESP32 telemetry log for reboots, clock regressions, and dropouts")
    p_serial.add_argument("path")
    p_serial.add_argument("--max-gap-ms", type=int, default=2000)

    p_probe = sub.add_parser("serial-probe", help="Send a read-only *IDN? query to a USB serial/SCPI device")
    p_probe.add_argument("port")
    p_probe.add_argument("--baud", type=int, default=115200)

    sub.add_parser("mcp", help="Start native MCP stdio server for Claude Code, Codex, Cursor, OpenClaw")

    p_mhs = sub.add_parser("mhs", help="Start OpenMHS 0.9 JSON-RPC 2.0 endpoint")
    p_mhs.add_argument("--stdio", action="store_true")
    p_mhs.add_argument("--host", default="127.0.0.1")
    p_mhs.add_argument("--port", type=int, default=7400)

    p_ui = sub.add_parser("ui", help="Launch local interactive Hardware Workbench in your browser")
    p_ui.add_argument("--host", default="127.0.0.1")
    p_ui.add_argument("--port", type=int, default=7410)

    p_scpi = sub.add_parser("scpi", help="Send a read-only SCPI query (? suffix) to a LAN/LXI lab instrument")
    p_scpi.add_argument("host")
    p_scpi.add_argument("--port", type=int, default=5025)
    p_scpi.add_argument("--cmd", default="*IDN?")

    p_servo = sub.add_parser("servo-packet", help="Validate & build a safety-checked Feetech STS3215 / SO-101 move packet")
    p_servo.add_argument("--id", type=int, required=True)
    p_servo.add_argument("--present", type=int, required=True)
    p_servo.add_argument("--target", type=int, required=True)
    p_servo.add_argument("--speed", type=int, default=400)

    p_lan = sub.add_parser("lan", help="Read live telemetry from a Klipper/Moonraker 3D printer or Shelly relay")
    p_lan.add_argument("kind", choices=["moonraker", "shelly"])
    p_lan.add_argument("url")

    p_rl = sub.add_parser("openenv-demo", help="Run a multi-seed OpenEnv physical calibration + disconnect recovery episode")
    p_rl.add_argument("--seed", type=int, default=7)

    args = parser.parse_args(argv)

    if args.cmd == "demo":
        run_demo(as_json=args.json)
        return 0
    if args.cmd == "scan":
        devices = scan_all(include_sim=not args.no_sim, include_lan=args.lan)
        if args.json:
            _emit({"devices": devices}, True)
        else:
            for d in devices:
                tag = "SIM" if d["simulation"] else "REAL"
                print(f"[{tag:4s}] {d['device_id']:24s} | {d['kind']:16s} | {d['name']}")
        return 0
    if args.cmd == "hub":
        if args.json:
            _emit({"drivers": BUILTIN_REGISTRY}, True)
        else:
            for d in BUILTIN_REGISTRY:
                print(f"{d['id']:24s} | {d['kind']:16s} | {d['status']:19s} | {d['description']}")
        return 0
    if args.cmd == "init-driver":
        res = init_driver_scaffold(args.name, Path(args.out))
        _emit(res, True)
        return 0
    if args.cmd == "sense":
        if args.device_id == "sys:power:0":
            _emit(read_host_power(), True)
            return 0
        if args.device_id.startswith("cam:"):
            idx = args.device_id.split(":")[-1]
            out_p = Path(args.out) if args.out else None
            res = capture_camera_frame(device_index=idx, out_path=out_p)
            _emit(res, True)
            return 0 if res.get("ok") else 1
        rt = HardwareRuntime()
        _emit(rt.rig.sense_state(), True)
        return 0
    if args.cmd == "calibrate":
        with tempfile.TemporaryDirectory() as td:
            rt = HardwareRuntime(ledger=ReceiptLedger(Path(td) / "cal.sqlite3"))
            rt.rig.cfg = VirtualRigConfig(contact_offset_mm=args.offset_mm, slip_ratio=args.slip)
            res = calibrate_linear_rig(rt.rig, probe_force_n=args.force)
            rt.ledger.close()
        _emit(res, True)
        return 0
    if args.cmd == "act":
        rt = HardwareRuntime()
        try:
            res = rt.rig.act_move(
                target_mm=args.target_mm,
                max_force_n=args.force_n,
                velocity_mm_s=args.velocity,
                command_id=args.command_id,
            )
            _emit(res, True)
            return 0
        except (SafetyViolationError, DeviceHaltedError) as exc:
            _emit({"error": str(exc)}, True)
            return 2
        finally:
            rt.ledger.close()
    if args.cmd == "serial-log":
        res = analyze_serial_log(Path(args.path), max_gap_ms=args.max_gap_ms)
        _emit(res, True)
        return 0 if res["healthy"] else 1
    if args.cmd == "serial-probe":
        res = probe_serial_port(args.port, baudrate=args.baud)
        _emit(res, True)
        return 0 if res["ok"] else 1
    if args.cmd == "mcp":
        serve_mcp_stdio()
        return 0
    if args.cmd == "mhs":
        if args.stdio:
            serve_mhs_stdio()
        else:
            serve_mhs_http(host=args.host, port=args.port)
        return 0
    if args.cmd == "ui":
        serve_ui(host=args.host, port=args.port)
        return 0
    if args.cmd == "scpi":
        res = query_scpi_tcp(args.host, port=args.port, command=args.cmd)
        _emit(res, True)
        return 0 if res.get("ok") else 1
    if args.cmd == "servo-packet":
        try:
            res = build_safe_goal_position_packet(
                servo_id=args.id,
                present_tick=args.present,
                target_tick=args.target,
                speed_ticks_s=args.speed,
                limits=ServoLimits(),
            )
            _emit(res, True)
            return 0
        except SafetyViolationError as exc:
            _emit({"blocked": True, "error": str(exc)}, True)
            return 2
    if args.cmd == "lan":
        res = inspect_moonraker_printer(args.url) if args.kind == "moonraker" else inspect_shelly_relay(args.url)
        _emit(res, True)
        return 0 if res.get("ok") else 1
    if args.cmd == "openenv-demo":
        env = HardwareOpenEnv(seed=args.seed)
        try:
            rst = env.reset(seed=args.seed)
            trace = []
            for pos in (6.0, 10.0, 14.0, 18.0, 22.0):
                step = env.step({"type": "move", "target_mm": pos, "force_n": 1.2})
                trace.append({"pos": pos, "reward": step["reward"], "info": step["info"]})
                if step["info"].get("needs_reconcile"):
                    rec = env.step({"type": "reconcile", "command_id": step["info"]["command_id"]})
                    trace.append({"reconcile": rec["info"], "reward": rec["reward"]})
                if step["observation"]["contact_detected"] or step["done"]:
                    break
            _emit({"reset": rst, "trace": trace, "state": env.state()}, True)
        finally:
            env.close()
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())

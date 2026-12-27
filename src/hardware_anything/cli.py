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
from .ask_world import WorldRouter
from .calibrate import calibrate_linear_rig
from .discovery import scan_all
from .doctor import run_doctor
from .drivers.camera import capture_camera_frame, capture_verified_look, read_host_power, verify_stream_liveness
from .drivers.lan_scpi import inspect_moonraker_printer, inspect_shelly_relay, query_scpi_tcp
from .drivers.modbus_tcp import DTYPE_REGS, read_modbus_tcp
from .drivers.mqtt_client import read_mqtt_once
from .drivers.serial_bus import analyze_serial_log, probe_serial_port
from .drivers.servo_sts3215 import ServoLimits, build_safe_goal_position_packet
from .drivers.virtual_rig import VirtualRigConfig
from .hub import BUILTIN_REGISTRY, init_driver_scaffold
from .mcp_server import serve_mcp_stdio
from .mhs_server import HardwareRuntime, serve_mhs_http, serve_mhs_stdio
from .openenv_adapter import HardwareOpenEnv
from .protocol import DeviceHaltedError, ReceiptLedger, SafetyViolationError
from .web_ui import serve_ui
from .wrap import PRESETS, emit_wrapped_package, spec_from_file, spec_from_live_http, spec_from_live_scpi, spec_from_preset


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
        print("Next: hw scan --json | hw look --sim-fault none | hw wrap --preset scpi-psu --out /tmp/hw --verify | hw ask-world \"check power\"")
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

    p_scpi = sub.add_parser("scpi", help="Send a TCP query to a LAN/LXI instrument (requires a trailing ?)")
    p_scpi.add_argument("host")
    p_scpi.add_argument("--port", type=int, default=5025)
    p_scpi.add_argument("--cmd", dest="scpi_query", metavar="QUERY", default="*IDN?")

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

    p_look = sub.add_parser("look", help="Capture consecutive camera frames and verify live freshness vs frozen/blackout stream")
    p_look.add_argument("--device", default="0", help="Camera index (default 0)")
    p_look.add_argument("--frames", type=int, default=2)
    p_look.add_argument("--interval-ms", type=int, default=350)
    p_look.add_argument("--out-dir", type=Path, default=None)
    p_look.add_argument("--sim-fault", choices=["none", "frozen", "blackout"], default=None, help="Run deterministic declared simulation fault without touching camera")

    p_wrap = sub.add_parser("wrap", help="Compile any hardware preset, OpenAPI/SCPI/Markdown spec, or live LAN/SCPI device into a safety-wrapped CLI + MCP + OpenMHS + SKILL.md")
    wrap_src = p_wrap.add_mutually_exclusive_group(required=True)
    wrap_src.add_argument("--preset", choices=sorted(PRESETS), help="Generate from a built-in real hardware preset")
    wrap_src.add_argument("--spec", type=Path, help="Path to OpenAPI JSON, hardware JSON, or Markdown/SCPI datasheet")
    wrap_src.add_argument("--http", help="Safely probe a live LAN HTTP hardware endpoint (read-only GET)")
    wrap_src.add_argument("--scpi", help="Safely probe a live LAN SCPI/LXI instrument via *IDN? (host or host:port)")
    p_wrap.add_argument("--slug", default=None, help="Override generated package slug")
    p_wrap.add_argument("--endpoint", default=None, help="Override device endpoint URI")
    p_wrap.add_argument("--out", type=Path, default=Path("./wrapped_hardware"), help="Output directory")
    p_wrap.add_argument("--verify", action="store_true", help="Execute the generated unittest safety suite immediately")

    p_world = sub.add_parser("ask-world", help="Route a physical-world query: local hardware ($0) first, or prepare a local MRTR request without dispatch")
    p_world.add_argument("question", help="Physical-world question to answer")
    p_world.add_argument("--budget-usd", type=float, default=1.0, help="Hard USD budget ceiling [0..100]")
    p_world.add_argument("--max-attempts", type=int, default=2, help="Ralph-Loop retry cap [1..5]")
    p_world.add_argument("--allow-camera", action="store_true", help="Allow live local camera capture for visual questions")
    p_world.add_argument("--escalate", default=None, help="Optional remote node / lab / human MCP target")
    p_world.add_argument("--approve", action="store_true", help="Mark owner Maker-Checker approval for external dispatch")
    p_world.add_argument("--request-id", default=None, help="Idempotency key")
    p_world.add_argument("--db", type=Path, default=None, help="SQLite WAL state database path")

    p_modbus = sub.add_parser("modbus", help="Read-only Modbus TCP register query (FC03/FC04) with strict unit_id, dtype, scale, and unit contract")
    p_modbus.add_argument("host")
    p_modbus.add_argument("--port", type=int, default=502)
    p_modbus.add_argument("--unit-id", type=int, required=True, help="Modbus station ID [0..247 or 255]")
    p_modbus.add_argument("--address", type=int, required=True, help="0-based register offset [0..65535]")
    p_modbus.add_argument("--fc", type=int, choices=[3, 4], default=4, help="Read function code: 3=holding, 4=input")
    p_modbus.add_argument("--dtype", choices=sorted(DTYPE_REGS), required=True, help="32-bit order: be ABCD, le CDAB, dcba DCBA, badc BADC")
    p_modbus.add_argument("--scale", type=float, required=True)
    p_modbus.add_argument("--unit", required=True, help="Required physical unit (e.g. V, A, W, degC)")
    p_modbus.add_argument("--mapping-version", default=None)
    p_modbus.add_argument("--timeout", type=float, default=3.0)

    p_mqtt = sub.add_parser("mqtt", help="Read-only single-topic MQTT 3.1.1 telemetry reader (forbids +/# wildcards and retained stale messages by default)")
    p_mqtt.add_argument("host")
    p_mqtt.add_argument("topic", help="Exact approved MQTT topic (no '+' or '#' wildcards)")
    p_mqtt.add_argument("--port", type=int, default=1883)
    p_mqtt.add_argument("--field", default=None, help="Optional dotted JSON field to extract")
    p_mqtt.add_argument("--ts-field", required=True, help="Source time path: epoch seconds/ms or offset ISO timestamp")
    p_mqtt.add_argument("--unit", default=None, help="Optional engineering unit label")
    p_mqtt.add_argument("--max-age-ms", type=int, default=15000)
    p_mqtt.add_argument("--allow-retained", action="store_true", help="Explicitly allow broker-retained cached message")
    p_mqtt.add_argument("--timeout", type=float, default=5.0)

    p_doctor = sub.add_parser("doctor", help="Check local software and configured tool count")
    p_doctor.add_argument("--discover", action="store_true", help="Opt in to hardware discovery and return a count only")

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
        res = query_scpi_tcp(args.host, port=args.port, command=args.scpi_query)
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
    if args.cmd == "look":
        res = capture_verified_look(
            device_index=args.device,
            frames=args.frames,
            interval_ms=args.interval_ms,
            out_dir=args.out_dir,
            sim_fault=args.sim_fault,
        )
        _emit(res, True)
        return 0 if res.get("ok") and res.get("liveness_ok") else 1
    if args.cmd == "wrap":
        try:
            if args.preset:
                spec = spec_from_preset(args.preset, endpoint=args.endpoint, slug=args.slug)
            elif args.spec:
                spec = spec_from_file(args.spec, slug=args.slug, endpoint=args.endpoint)
            elif args.http:
                spec = spec_from_live_http(args.http, slug=args.slug)
            else:
                spec = spec_from_live_scpi(args.scpi, slug=args.slug)
            res = emit_wrapped_package(spec, out_dir=args.out, run_verify=args.verify)
            _emit(res, True)
            return 0 if res.get("ok") else 1
        except Exception as exc:
            _emit({"ok": False, "error": str(exc)}, True)
            return 2
    if args.cmd == "ask-world":
        router = WorldRouter(db_path=args.db)
        try:
            res = router.ask(
                args.question,
                budget_usd=args.budget_usd,
                max_attempts=args.max_attempts,
                allow_camera=args.allow_camera,
                escalate_target=args.escalate,
                owner_approved=args.approve,
                request_id=args.request_id,
            )
            _emit(res, True)
            return 0
        except Exception as exc:
            _emit({"ok": False, "error": str(exc)}, True)
            return 2
        finally:
            router.close()
    if args.cmd == "modbus":
        res = read_modbus_tcp(
            args.host,
            port=args.port,
            unit_id=args.unit_id,
            address=args.address,
            function_code=args.fc,
            dtype=args.dtype,
            scale=args.scale,
            unit=args.unit,
            mapping_version=args.mapping_version,
            timeout_s=args.timeout,
        )
        _emit(res, True)
        return 0 if res.get("ok") else 1
    if args.cmd == "mqtt":
        res = read_mqtt_once(
            args.host,
            args.topic,
            port=args.port,
            json_field=args.field,
            ts_field=args.ts_field,
            unit=args.unit,
            max_age_ms=args.max_age_ms,
            allow_retained=args.allow_retained,
            timeout_s=args.timeout,
        )
        _emit(res, True)
        return 0 if res.get("ok") else 1
    if args.cmd == "doctor":
        res = run_doctor(discover=args.discover)
        _emit(res, True)
        return 0 if res.get("ok") else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

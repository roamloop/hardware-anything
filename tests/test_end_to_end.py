"""End-to-end tests for Hardware-Anything: discovery, freshness, calibration, safety, MCP, and OpenMHS HTTP."""

from __future__ import annotations

import json
import socket
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path

from hardware_anything.calibrate import calibrate_linear_rig
from hardware_anything.cli import main as cli_main
from hardware_anything.discovery import scan_all
from hardware_anything.drivers.camera import read_host_power, verify_stream_liveness
from hardware_anything.drivers.lan_scpi import query_scpi_tcp
from hardware_anything.drivers.serial_bus import analyze_serial_log
from hardware_anything.drivers.servo_sts3215 import ServoLimits, build_safe_goal_position_packet, build_torque_disable_packet
from hardware_anything.drivers.virtual_rig import VirtualLinearRig, VirtualRigConfig
from hardware_anything.hub import BUILTIN_REGISTRY, init_driver_scaffold
from hardware_anything.mcp_server import handle_mcp_request
from hardware_anything.mhs_server import HardwareRuntime, serve_mhs_http
from hardware_anything.openenv_adapter import HardwareOpenEnv
from hardware_anything.protocol import DeviceHaltedError, ReceiptLedger, SafetyViolationError
from hardware_anything.web_ui import serve_ui


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class HardwareAnythingTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory(prefix="hw_test_")
        self.db = Path(self._td.name) / "ledger.sqlite3"
        self.ledger = ReceiptLedger(self.db)
        self.rt = HardwareRuntime(ledger=self.ledger)

    def tearDown(self) -> None:
        self.ledger.close()
        self._td.cleanup()

    def test_01_discovery_tags_sim_vs_real(self) -> None:
        devices = scan_all(include_sim=True)
        self.assertTrue(any(d["device_id"] == "sim:linear-rig:0" and d["simulation"] is True for d in devices))
        for d in devices:
            if d["device_id"] != "sim:linear-rig:0":
                self.assertFalse(d["simulation"])

    def test_02_freshness_catches_frozen_stale_and_clock_regression(self) -> None:
        now = 1_700_000_010_000
        # Healthy live frames
        ok = verify_stream_liveness(
            [(b"f1", now - 300), (b"f2", now - 200), (b"f3", now - 100)],
            max_age_ms=2000,
            now_ms=now,
        )
        self.assertTrue(ok["liveness_ok"])
        self.assertTrue(ok["may_actuate"])

        # Frozen camera repeating identical bytes while reporting connected
        frozen = verify_stream_liveness(
            [(b"same", now - 300), (b"same", now - 200), (b"same", now - 100)],
            max_age_ms=2000,
            now_ms=now,
        )
        self.assertFalse(frozen["liveness_ok"])
        self.assertEqual(frozen["reason"], "frozen_or_replayed_stream")
        self.assertFalse(frozen["may_actuate"])

        # Stale frame beyond max_age_ms
        stale = verify_stream_liveness([(b"old", now - 20_000)], max_age_ms=5000, now_ms=now)
        self.assertFalse(stale["liveness_ok"])
        self.assertEqual(stale["reason"], "stale_frame_exceeded_max_age")

        # Clock regression
        reg = verify_stream_liveness([(b"a", now - 100), (b"b", now - 500)], max_age_ms=5000, now_ms=now)
        self.assertFalse(reg["liveness_ok"])
        self.assertEqual(reg["reason"], "clock_regression")

    def test_03_serial_log_detects_reboot_dropout_and_regression(self) -> None:
        p = Path(self._td.name) / "esp32.jsonl"
        p.write_text(
            "\n".join(
                [
                    json.dumps({"seq": 1, "ts_ms": 1000, "temp_c": 24.1}),
                    json.dumps({"seq": 2, "ts_ms": 1500, "temp_c": 24.2}),
                    json.dumps({"seq": 5, "ts_ms": 5000, "temp_c": 24.4}),
                    json.dumps({"seq": 1, "ts_ms": 4800, "temp_c": 24.0}),
                ]
            ),
            encoding="utf-8",
        )
        rep = analyze_serial_log(p, max_gap_ms=2000)
        self.assertFalse(rep["healthy"])
        types = {a["type"] for a in rep["anomalies"]}
        self.assertIn("dropped_frames", types)
        self.assertIn("telemetry_dropout", types)
        self.assertIn("reboot_or_seq_reset", types)
        self.assertIn("clock_regression", types)

    def test_04_active_calibration_normal_and_slip(self) -> None:
        self.rt.rig.cfg = VirtualRigConfig(contact_offset_mm=14.0, button_trigger_mm=16.5)
        cal = calibrate_linear_rig(self.rt.rig, probe_force_n=0.8)
        self.assertTrue(cal["discovered"]["contact_detected"])
        self.assertFalse(cal["discovered"]["slip_detected"])
        self.assertIsNotNone(cal["discovered"]["contact_offset_mm_est"])
        self.assertIsNotNone(cal["recommended_relative_press_mm"])

        # Execute calibrated press -> must trigger target
        press = self.rt.rig.act_move(target_mm=cal["recommended_relative_press_mm"], max_force_n=2.0)
        self.assertTrue(press["result"]["target_triggered"])

        # Slip fault -> calibration flags slip and refuses to recommend blind press
        slip_rig = VirtualLinearRig(self.ledger, device_id="sim:slip:0", config=VirtualRigConfig(slip_ratio=0.95))
        cal_slip = calibrate_linear_rig(slip_rig, probe_force_n=0.8)
        self.assertTrue(cal_slip["discovered"]["slip_detected"])
        self.assertIsNone(cal_slip["recommended_relative_press_mm"])

    def test_05_safety_envelope_estop_and_idempotency(self) -> None:
        with self.assertRaises(SafetyViolationError):
            self.rt.rig.act_move(target_mm=10.0, max_force_n=99.0, command_id="bad_force")
        with self.assertRaises(SafetyViolationError):
            self.rt.rig.act_move(target_mm=120.0, max_force_n=1.0, command_id="bad_travel")

        r1 = self.rt.rig.act_move(target_mm=8.0, max_force_n=1.5, command_id="idem_1")
        r2 = self.rt.rig.act_move(target_mm=8.0, max_force_n=1.5, command_id="idem_1")
        self.assertEqual(r1["receipt_id"], r2["receipt_id"])
        self.assertEqual(r1["receipt_hash"], r2["receipt_hash"])

        self.rt.rig.estop("estop_1")
        with self.assertRaises(DeviceHaltedError):
            self.rt.rig.act_move(target_mm=5.0, max_force_n=1.0, command_id="after_estop")
        with self.assertRaises(DeviceHaltedError):
            self.rt.rig.reset_estop("reset_no_confirm", operator_confirm=False)
        self.rt.rig.reset_estop("reset_ok", operator_confirm=True)
        r3 = self.rt.rig.act_move(target_mm=5.0, max_force_n=1.0, command_id="after_reset")
        self.assertEqual(r3["status"], "completed")

    def test_06_unknown_outcome_blocks_blind_retry_until_reconciled(self) -> None:
        self.rt.rig.cfg.inject_disconnect_next = True
        unk = self.rt.rig.act_move(target_mm=6.0, max_force_n=1.5, command_id="drop_cmd_1")
        self.assertEqual(unk["status"], "UNKNOWN_OUTCOME")
        with self.assertRaises(SafetyViolationError):
            self.rt.rig.act_move(target_mm=10.0, max_force_n=1.5, command_id="blind_retry")
        rec = self.rt.rig.reconcile_unknown("drop_cmd_1")
        self.assertEqual(rec["status"], "reconciled")
        nxt = self.rt.rig.act_move(target_mm=10.0, max_force_n=1.5, command_id="post_reconcile")
        self.assertEqual(nxt["status"], "completed")
        chain = self.ledger.verify_chain()
        self.assertTrue(chain["valid"])
        self.assertGreaterEqual(chain["checked"], 2)

    def test_07_mcp_stdio_protocol_and_safety_error(self) -> None:
        init = handle_mcp_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, self.rt)
        assert init is not None
        self.assertEqual(init["result"]["serverInfo"]["name"], "hardware-anything")

        tl = handle_mcp_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, self.rt)
        assert tl is not None
        names = {t["name"] for t in tl["result"]["tools"]}
        self.assertIn("hw_scan", names)
        self.assertIn("hw_calibrate", names)
        self.assertIn("hw_act_move", names)

        bad = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "hw_act_move", "arguments": {"target_mm": 10.0, "force_n": 25.0}},
            },
            self.rt,
        )
        assert bad is not None
        self.assertTrue(bad["result"]["isError"])

    def test_08_openmhs_http_jsonrpc_roundtrip(self) -> None:
        port = _free_port()
        th = threading.Thread(target=serve_mhs_http, args=("127.0.0.1", port, self.rt), daemon=True)
        th.start()
        time.sleep(0.15)

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as resp:
            hz = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(hz["ok"])

        def rpc(method: str, params: dict) -> dict:
            data = json.dumps({"jsonrpc": "2.0", "id": "t1", "method": method, "params": params}).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/",
                data=data,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3) as r:
                return json.loads(r.read().decode("utf-8"))

        dev_list = rpc("mhs.devices.list", {})
        self.assertIn("devices", dev_list["result"])
        rejected = rpc("mhs.command", {"action": "act.move", "target_mm": 10.0, "force_n": 9.9, "command_id": "http_bad"})
        self.assertEqual(rejected["error"]["code"], -32001)
        ok_move = rpc("mhs.command", {"action": "act.move", "target_mm": 10.0, "force_n": 1.5, "command_id": "http_ok"})
        self.assertEqual(ok_move["result"]["status"], "completed")
        verify = rpc("mhs.evidence.verify", {})
        self.assertTrue(verify["result"]["valid"])

    def test_09_cli_demo_and_host_power(self) -> None:
        pw = read_host_power()
        self.assertEqual(pw["device_id"], "sys:power:0")
        rc = cli_main(["demo", "--json"])
        self.assertEqual(rc, 0)

    def test_10_sts3215_servo_jump_guard_and_packet_checksum(self) -> None:
        pkt = build_safe_goal_position_packet(servo_id=1, present_tick=2048, target_tick=2200, speed_ticks_s=300)
        self.assertEqual(pkt["delta_ticks"], 152)
        self.assertTrue(str(pkt["packet_hex"]).startswith("ffff01"))
        with self.assertRaises(SafetyViolationError):
            build_safe_goal_position_packet(servo_id=1, present_tick=2048, target_tick=3100, limits=ServoLimits(max_step_ticks=400))
        estop_bytes = build_torque_disable_packet(1)
        self.assertEqual(estop_bytes[:2], b"\xff\xff")

    def test_11_scpi_tcp_loopback_and_read_only_guard(self) -> None:
        rejected = query_scpi_tcp("127.0.0.1", port=5025, command="OUTP ON")
        self.assertFalse(rejected["ok"])
        self.assertEqual(rejected["error"], "read_only_query_required_unless_armed")

        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        port = srv.getsockname()[1]
        srv.listen(1)

        def _serve_once() -> None:
            conn, _ = srv.accept()
            with conn:
                _ = conn.recv(1024)
                conn.sendall(b"RIGOL TECHNOLOGIES,DP832,DP8C000001,00.01.14\n")
            srv.close()

        th = threading.Thread(target=_serve_once, daemon=True)
        th.start()
        res = query_scpi_tcp("127.0.0.1", port=port, command="*IDN?")
        self.assertTrue(res["ok"])
        self.assertIn("RIGOL", res["response"])

    def test_12_openenv_episode_and_web_workbench(self) -> None:
        env = HardwareOpenEnv(seed=42)
        try:
            env.reset(seed=42)
            step = env.step({"type": "move", "target_mm": 10.0, "force_n": 1.5})
            if step["info"].get("needs_reconcile"):
                rec = env.step({"type": "reconcile", "command_id": step["info"]["command_id"]})
                self.assertEqual(rec["info"]["receipt_status"], "reconciled")
            st = env.state()
            self.assertTrue(st["chain"]["valid"])
        finally:
            env.close()

        port = _free_port()
        th = threading.Thread(target=serve_ui, args=("127.0.0.1", port, self.rt), daemon=True)
        th.start()
        time.sleep(0.15)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=3) as r:
            st = json.loads(r.read().decode("utf-8"))
        self.assertIn("devices", st)
        self.assertTrue(st["chain"]["valid"])

    def test_13_hardware_hub_registry_and_scaffold(self) -> None:
        self.assertGreaterEqual(len(BUILTIN_REGISTRY), 9)
        res = init_driver_scaffold("esp32-relay", Path(self._td.name))
        self.assertTrue(res["created"])
        self.assertEqual(res["id"], "esp32-relay")
        for f in res["files"]:
            self.assertTrue(Path(f).exists())


if __name__ == "__main__":
    unittest.main()

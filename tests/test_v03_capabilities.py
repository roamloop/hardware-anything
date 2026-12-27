"""End-to-end tests for Hardware-Anything v0.3.0: hw wrap, hw look, and hw ask-world."""

from __future__ import annotations

import http.server
import json
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch
from pathlib import Path

from hardware_anything.ask_world import WorldRouter
from hardware_anything.cli import main as cli_main
from hardware_anything.drivers.camera import capture_verified_look
from hardware_anything.mcp_server import handle_mcp_request
from hardware_anything.mhs_server import HardwareRuntime
from hardware_anything.protocol import ReceiptLedger
from hardware_anything.wrap import (
    PRESETS,
    emit_wrapped_package,
    spec_from_file,
    spec_from_live_http,
    spec_from_live_scpi,
    spec_from_preset,
)


class TestHardwareWrap(unittest.TestCase):
    def test_all_presets_compile_and_pass_generated_tests(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            for name in sorted(PRESETS):
                spec = spec_from_preset(name)
                res = emit_wrapped_package(spec, out_dir=out, run_verify=True)
                self.assertTrue(res["ok"], f"Preset {name} failed verification: {res}")
                self.assertTrue(res["tests_verified"])
                self.assertGreater(res["commands_total"], 0)
                self.assertLess(res["mcp_est_tokens"], 800, f"MCP schema bloated for {name}")
                pkg = Path(res["output_dir"])
                self.assertTrue((pkg / "SKILL.md").exists())
                self.assertTrue((pkg / "mcp_tools.json").exists())
                self.assertTrue((pkg / "openmhs.json").exists())

    def test_wrap_from_openapi_and_markdown_scpi_specs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 1. OpenAPI 3.0 hardware API
            openapi_file = root / "lamp_api.json"
            openapi_file.write_text(
                json.dumps(
                    {
                        "openapi": "3.0.3",
                        "info": {"title": "Lab Lamp Controller", "version": "1.0"},
                        "servers": [{"url": "http://192.168.1.99:8080"}],
                        "paths": {
                            "/status": {"get": {"operationId": "getStatus", "summary": "Read lamp status"}},
                            "/brightness": {
                                "post": {
                                    "operationId": "setBrightness",
                                    "summary": "Set lamp brightness",
                                    "parameters": [
                                        {
                                            "name": "pct",
                                            "in": "query",
                                            "required": True,
                                            "schema": {"type": "integer", "minimum": 0, "maximum": 100},
                                        }
                                    ],
                                }
                            },
                        },
                    }
                ),
                encoding="utf-8",
            )
            spec1 = spec_from_file(openapi_file)
            res1 = emit_wrapped_package(spec1, out_dir=root / "out1", run_verify=True)
            self.assertTrue(res1["ok"] and res1["tests_verified"])
            self.assertEqual(res1["read_commands"], 1)
            self.assertEqual(res1["actuate_commands"], 1)

            # 2. Markdown SCPI command manual (including compound ';' rejection & review_required gate!)
            md_file = root / "rigol_manual.md"
            md_file.write_text(
                "# Rigol Bench Meter\n"
                "- `*IDN?` - Query device identity\n"
                "- `:MEAS:VOLT:DC?` - Read DC voltage\n"
                "- `:OUTP:STAT <state>` - Toggle output relay\n"
                "- `:MEAS:VOLT?;:OUTP ON` - Dangerous compound chain must be ignored\n",
                encoding="utf-8",
            )
            spec2 = spec_from_file(md_file)
            res2 = emit_wrapped_package(spec2, out_dir=root / "out2", run_verify=True)
            self.assertTrue(res2["ok"] and res2["tests_verified"])
            self.assertEqual(res2["read_commands"], 2)
            self.assertEqual(res2["actuate_commands"], 1)
            # Confirm unreviewed Markdown actuation is hard-blocked even with --live --confirm!
            outp_cmd = [c for c in spec2.commands if c.kind == "actuate"][0]
            self.assertTrue(outp_cmd.safety_limits.get("review_required"))

    def test_wrap_live_loopback_http_and_scpi_probes(self) -> None:
        # Mock Shelly HTTP loopback server
        class _ShellyHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path == "/rpc/Shelly.GetStatus":
                    body = json.dumps({"switch:0": {"output": False, "apower": 0.0}}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                return

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _ShellyHandler)
        port_http = srv.server_address[1]
        t_http = threading.Thread(target=srv.serve_forever, daemon=True)
        t_http.start()

        # Mock SCPI TCP loopback server
        scpi_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        scpi_sock.bind(("127.0.0.1", 0))
        port_scpi = scpi_sock.getsockname()[1]
        scpi_sock.listen(1)

        def _serve_scpi() -> None:
            conn, _ = scpi_sock.accept()
            with conn:
                data = conn.recv(256)
                if b"*IDN?" in data:
                    conn.sendall(b"RIGOL TECHNOLOGIES,DP832,DP8C123456,00.01.16\n")

        t_scpi = threading.Thread(target=_serve_scpi, daemon=True)
        t_scpi.start()

        try:
            with tempfile.TemporaryDirectory() as td:
                out = Path(td)
                s_http = spec_from_live_http(f"http://127.0.0.1:{port_http}")
                r_http = emit_wrapped_package(s_http, out_dir=out, run_verify=True)
                self.assertTrue(r_http["ok"] and r_http["tests_verified"])
                self.assertIn("live-http:", r_http["source"])

                s_scpi = spec_from_live_scpi(f"127.0.0.1:{port_scpi}")
                r_scpi = emit_wrapped_package(s_scpi, out_dir=out, run_verify=True)
                self.assertTrue(r_scpi["ok"] and r_scpi["tests_verified"])
                self.assertEqual(r_scpi["slug"], "dp832")
        finally:
            srv.shutdown()
            srv.server_close()
            scpi_sock.close()


class TestHardwareLookAndAskWorld(unittest.TestCase):
    def test_look_sim_faults(self) -> None:
        live = capture_verified_look(sim_fault="none")
        self.assertTrue(live["ok"] and live["simulation"] and live["liveness_ok"] and live["may_actuate"])
        self.assertGreater(live["motion_diff_score"], 0.0)

        frozen = capture_verified_look(sim_fault="frozen")
        self.assertTrue(frozen["ok"] and frozen["simulation"])
        self.assertFalse(frozen["liveness_ok"])
        self.assertEqual(frozen["reason"], "frozen_or_replayed_stream")
        self.assertFalse(frozen["may_actuate"])

        black = capture_verified_look(sim_fault="blackout")
        self.assertTrue(black["ok"] and black["simulation"])
        self.assertFalse(black["liveness_ok"])
        self.assertEqual(black["reason"], "camera_covered_or_blackout")
        self.assertFalse(black["may_actuate"])

    @patch("hardware_anything.ask_world.scan_all", return_value=[])
    @patch("hardware_anything.ask_world.read_host_power",
           return_value={"device_id": "sys:power:0", "power_source": "AC", "battery_percent": 80})
    def test_ask_world_local_first_and_mrtr_escalation(self, power, scan) -> None:
        with tempfile.TemporaryDirectory() as td:
            router = WorldRouter(db_path=Path(td) / "world.sqlite3")
            try:
                # 1. Local hardware question resolves at $0 with full provenance
                p_res = router.ask("Check current laptop AC power and battery percent", request_id="req-pwr-1")
                self.assertEqual(p_res["tier"], "tier1_local_hardware")
                self.assertEqual(p_res["status"], "RESOLVED_LOCAL")
                self.assertEqual(p_res["cost_usd"], 0.0)
                self.assertFalse(p_res["simulation"])
                self.assertTrue(p_res["evidence_id"].startswith("ev_"))
                self.assertIn("observed_at_iso", p_res)
                self.assertIn("unit", p_res)
                self.assertIn("uncertainty", p_res)

                # Idempotent replay
                p_rep = router.ask("Check current laptop AC power and battery percent", request_id="req-pwr-1")
                self.assertTrue(p_rep.get("idempotent_replay"))

                # 2. Unwired physical question escalates with MRTR token & Maker-Checker gate
                ext = router.ask("Verify storefront opening hours at 123 Main St", budget_usd=2.0, max_attempts=2, request_id="req-ext-1")
                self.assertEqual(ext["status"], "PENDING_OWNER_APPROVAL")
                tok = ext["continuation_token"]
                self.assertTrue(tok.startswith("mrtr_"))

                with self.assertRaisesRegex(ValueError, "approved"):
                    router.record_external_evidence(tok, {"hours": "9-18"}, spent_usd=1.25)
                approved = router.ask("Verify storefront opening hours", owner_approved=True, budget_usd=2.0)
                tok = approved["continuation_token"]
                # 3. Budget ceiling rejects overspend
                with self.assertRaises(ValueError):
                    router.record_external_evidence(tok, {"photo_sha256": "abc"}, spent_usd=5.0)

                # 4. Valid evidence resumes and verifies within budget
                done = router.record_external_evidence(tok, {"photo_sha256": "abc", "hours": "9-18"}, spent_usd=1.25)
                self.assertEqual(done["status"], "VERIFIED")
                self.assertEqual(done["budget_remaining_usd"], 0.75)
                with self.assertRaises(ValueError):
                    router.record_external_evidence(tok, {"hours": "10-17"})
            finally:
                router.close()

    def test_mcp_and_cli_integration(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rt = HardwareRuntime(ledger=ReceiptLedger(Path(td) / "mcp.sqlite3"))
            try:
                resp = handle_mcp_request(
                    {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "hw_look", "arguments": {"sim_fault": "frozen"}}},
                    rt,
                )
                assert resp is not None
                payload = json.loads(resp["result"]["content"][0]["text"])
                self.assertFalse(payload["may_actuate"])
                self.assertEqual(payload["reason"], "frozen_or_replayed_stream")
            finally:
                rt.ledger.close()

            rc = cli_main(["wrap", "--preset", "esp32-serial", "--out", td, "--verify"])
            self.assertEqual(rc, 0)
            rc_frozen = cli_main(["look", "--sim-fault", "frozen"])
            self.assertEqual(rc_frozen, 1)


if __name__ == "__main__":
    unittest.main()

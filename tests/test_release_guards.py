"""Regression tests with fixtures only. No host inventory, camera or remote service."""
import contextlib
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from hardware_anything import ask_world, wrap
from hardware_anything.drivers import camera


class ReleaseGuards(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.router = ask_world.WorldRouter(self.root / "world.db")
        self.addCleanup(self.router.close)
        self.enterContext(patch.object(ask_world, "scan_all", return_value=[
            {"device_id": "cam:v4l2:10", "kind": "sensor.camera"}
        ]))

    def test_ambiguous_manual_command_requires_review(self):
        doc = self.root / "meter.md"
        doc.write_text("- `*IDN?` - Read ID\n- `:VOLT <value>` - Set voltage\n", encoding="utf-8")
        spec = wrap.spec_from_file(doc)
        self.assertEqual([c.kind for c in spec.commands], ["read", "actuate"])
        self.assertTrue(spec.commands[1].safety_limits["review_required"])
        pkg = wrap.emit_wrapped_package(spec, self.root, run_verify=True)
        self.assertTrue(pkg["tests_verified"])
        self.assertEqual(pkg["generated_transport"], "simulated")
        namespace = {"__name__": "meter_driver"}
        exec((self.root / "meter" / "meter_driver.py").read_text(encoding="utf-8"), namespace)
        with contextlib.closing(namespace["GuardedWrapper"](self.root / "meter.db")) as drv:
            with self.assertRaisesRegex(namespace["SafetyBlockedError"], "unreviewed"):
                drv.invoke("volt", {"value": "1"}, dry_run=False, confirm=True)
            with self.assertRaisesRegex(namespace["SafetyBlockedError"], "Compound"):
                drv.invoke("volt", {"value": "1\n2"})

    def test_luma_missing_or_timed_out_holds_and_cleans_up(self):
        seen = []
        def synthetic_capture(device_index, out_path):
            seen.append(out_path)
            out_path.write_bytes(bytes([len(seen)]))
            return {"ok": True, "captured_ts_ms": int(time.time() * 1000)}
        for luma in ([100, None], [None, None], [100, subprocess.TimeoutExpired("synthetic", 1)]):
            with self.subTest(luma=luma), patch.object(camera, "capture_camera_frame", synthetic_capture), \
                    patch.object(camera, "_probe_gray_luma", side_effect=luma):
                result = camera.capture_verified_look(interval_ms=1)
                self.assertEqual(result["decision"], "hold")
                self.assertEqual(result["reason"], "luma_unavailable")
                self.assertFalse(result["may_actuate"])
                self.assertFalse(any(p.exists() for p in seen))

    def test_camera_discovery_requires_explicit_capture(self):
        with patch.object(ask_world, "capture_verified_look", return_value={"ok": False}) as capture:
            self.assertEqual(self.router.ask("Find a camera")["status"], "LOCAL_DEVICE_AVAILABLE")
            capture.assert_not_called()
            result = self.router.ask("Use the camera", allow_camera=True)
            capture.assert_called_once_with(device_index="10")
            self.assertEqual(result["status"], "NEEDS_ATTENTION")

    def test_missing_power_reading_is_unknown(self):
        with patch.object(camera, "platform", SimpleNamespace(system=lambda: "Darwin")), \
                patch.object(camera.shutil, "which", return_value="fixture"), \
                patch.object(camera.subprocess, "run", side_effect=[
                    SimpleNamespace(returncode=1, stdout=""), subprocess.TimeoutExpired("fixture", 1)
                ]):
            for _ in range(2):
                self.assertEqual(camera.read_host_power()["power_source"], "unknown")

    def test_power_unavailable(self):
        reading = {"device_id": "sys:power:0", "power_source": "unknown", "battery_percent": None}
        with patch.object(ask_world, "read_host_power", return_value=reading):
            self.assertEqual(self.router.ask("Check power")["status"], "NEEDS_ATTENTION")

    def test_budget_and_approval_flags(self):
        for opts in ({"budget_usd": float("nan")}, {"owner_approved": "false"}, {"allow_camera": "false"}):
            with self.assertRaises(ValueError):
                self.router.ask("Check hours", **opts)
        req = self.router.ask("Check hours", owner_approved=True, budget_usd=0, request_id="one", max_attempts=1)
        self.assertEqual(self.router.ask("Check hours", request_id="one")["status"], "READY_FOR_DISPATCH")
        for cost in (-1, float("nan"), 0.00001):
            with self.assertRaises(ValueError):
                self.router.record_external_evidence(req["continuation_token"], {"hours": "fixture"}, cost)
        with self.assertRaises(ValueError):
            self.router.record_external_evidence(req["continuation_token"], {})

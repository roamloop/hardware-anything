"""End-to-end loopback tests for Hardware-Anything industrial protocols: Modbus TCP, MQTT 3.1.1, MCP tools, and hw doctor."""

from __future__ import annotations

import json
import socket
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path

from hardware_anything.cli import main as cli_main
from hardware_anything.doctor import run_doctor
from hardware_anything.drivers.modbus_tcp import decode_registers, read_modbus_tcp
from hardware_anything.drivers.mqtt_client import _encode_remaining_length, _encode_utf8, _read_packet, read_mqtt_once
from hardware_anything.mcp_server import MCP_TOOLS, handle_mcp_request
from hardware_anything.mhs_server import HardwareRuntime
from hardware_anything.protocol import ReceiptLedger
from hardware_anything.wrap import emit_wrapped_package, spec_from_preset


def _start_mock_modbus_server(handler_fn):
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    port = srv.getsockname()[1]
    srv.listen(4)
    stop = threading.Event()

    def _loop():
        srv.settimeout(0.2)
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                req = conn.recv(64)
                if len(req) >= 12:
                    tx, proto, length, unit_id, fc, addr, count = struct.unpack(">HHHBBHH", req[:12])
                    resp = handler_fn(tx, unit_id, fc, addr, count)
                    if resp:
                        conn.sendall(resp)

    t = threading.Thread(target=_loop, daemon=True)
    t.start()
    return port, stop, srv


def _start_mock_mqtt_broker(messages):
    """Serve a sequence of (pub_topic, payload_bytes, retained, delay_s, qos, truncate_pid) tuples after SUBACK."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    port = srv.getsockname()[1]
    srv.listen(4)
    stop = threading.Event()
    pubacks_seen = []

    def _loop():
        srv.settimeout(0.2)
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                conn.settimeout(2.0)
                try:
                    ptype, _, _ = _read_packet(conn)
                    if ptype != 1:
                        continue
                    conn.sendall(b"\x20\x02\x00\x00")  # CONNACK OK
                    ptype, _, body = _read_packet(conn)
                    if ptype != 8:
                        continue
                    pid = struct.unpack(">H", body[:2])[0]
                    granted = body[-1]  # honor the requested maximum for this topic
                    conn.sendall(b"\x90\x03" + struct.pack(">HB", pid, granted))
                    for item in messages:
                        pub_topic, payload, retained, delay_s, qos, truncate_pid = item
                        qos = min(qos, granted)
                        if delay_s > 0:
                            time.sleep(delay_s)
                        if qos > 0 and truncate_pid:
                            pub_body = _encode_utf8(pub_topic)  # intentionally missing 2-byte Packet ID
                        elif qos > 0:
                            pub_body = _encode_utf8(pub_topic) + struct.pack(">H", 7) + payload
                        else:
                            pub_body = _encode_utf8(pub_topic) + payload
                        hdr = 0x30 | ((qos & 0x03) << 1) | (1 if retained else 0)
                        conn.sendall(bytes([hdr]) + _encode_remaining_length(len(pub_body)) + pub_body)
                    try:
                        while True:
                            pt, _, bd = _read_packet(conn)
                            if pt == 4 and len(bd) == 2:
                                pubacks_seen.append(struct.unpack(">H", bd)[0])
                            elif pt == 14:
                                break
                    except Exception:
                        pass
                except Exception:
                    pass

    t = threading.Thread(target=_loop, daemon=True)
    t.start()
    return port, stop, srv, pubacks_seen


class TestModbusTcpDriver(unittest.TestCase):
    def test_register_decoders(self) -> None:
        self.assertEqual(decode_registers([2305], "uint16", 0.1), 230.5)
        self.assertEqual(decode_registers([0xFFCE], "int16", 0.1), -5.0)  # -50 * 0.1
        # Small scale must NOT be truncated to 0.0
        self.assertAlmostEqual(decode_registers([12], "uint16", 1e-7), 1.2e-6, places=12)
        # IEEE 754 float32 for 23.5 -> 0x41BC0000 (ABCD)
        self.assertEqual(decode_registers([0x41BC, 0x0000], "float32_be", 1.0), 23.5)
        self.assertEqual(decode_registers([0x0000, 0x41BC], "float32_le", 1.0), 23.5)
        self.assertEqual(decode_registers([0x0000, 0xBC41], "float32_dcba", 1.0), 23.5)
        self.assertEqual(decode_registers([0xBC41, 0x0000], "float32_badc", 1.0), 23.5)
        with self.assertRaises(ValueError):
            decode_registers([0x7FC0, 0x0000], "float32_be", 1.0)  # NaN rejected
        with self.assertRaises(ValueError):
            decode_registers([10], "uint16", 0.0)  # zero scale rejected

    def test_float_scaling_with_sign_and_adjacent_values(self) -> None:
        self.assertEqual(decode_registers([0x41BC, 0], "float32_be", -1.0), -23.5)
        self.assertEqual(decode_registers([0x3F80, 1], "float32_be", 2.0), 2.0 + 2.0**-22)

    def test_modbus_loopback_valid_and_faults(self) -> None:
        def _handler(tx: int, uid: int, fc: int, addr: int, count: int) -> bytes:
            if addr == 100:
                # Normal float32_be 230.25 V -> 0x43664000
                pdu = struct.pack(">BBHH", fc, 4, 0x4366, 0x4000)
                return struct.pack(">HHHB", tx, 0, len(pdu) + 1, uid) + pdu
            if addr == 200:
                # Wrong station ID (replies as unit 9 instead of requested unit)
                pdu = struct.pack(">BBH", fc, 2, 42)
                return struct.pack(">HHHB", tx, 0, len(pdu) + 1, 9) + pdu
            if addr == 300:
                # Modbus exception 0x02 ILLEGAL_DATA_ADDRESS
                pdu = struct.pack(">BB", fc | 0x80, 2)
                return struct.pack(">HHHB", tx, 0, len(pdu) + 1, uid) + pdu
            # NaN float32 at addr 400
            pdu = struct.pack(">BBHH", fc, 4, 0x7FC0, 0x0000)
            return struct.pack(">HHHB", tx, 0, len(pdu) + 1, uid) + pdu

        port, stop, srv = _start_mock_modbus_server(_handler)
        try:
            # 1. Valid float32_be read + direct TCP unit_id=255 accepted
            ok = read_modbus_tcp("127.0.0.1", port=port, unit_id=255, address=100, function_code=4, dtype="float32_be", scale=1.0, unit="V", mapping_version="v1")
            self.assertTrue(ok["ok"])
            self.assertEqual(ok["value"], 230.25)
            self.assertEqual(ok["unit"], "V")
            self.assertEqual(ok["byte_order"], "ABCD")
            self.assertIn("rtt_ms", ok)
            self.assertTrue(ok["evidence_id"].startswith("ev_mb_"))

            # 2. Wrong station ID rejected
            wrong_st = read_modbus_tcp("127.0.0.1", port=port, unit_id=1, address=200, function_code=4, dtype="uint16", scale=1.0, unit="W")
            self.assertFalse(wrong_st["ok"])
            self.assertEqual(wrong_st["error"], "wrong_station_id")

            # 3. Exception code handled
            exc = read_modbus_tcp("127.0.0.1", port=port, unit_id=1, address=300, function_code=4, dtype="uint16", scale=1.0, unit="W")
            self.assertFalse(exc["ok"])
            self.assertEqual(exc["exception_name"], "ILLEGAL_DATA_ADDRESS")

            # 4. NaN float rejected
            nan = read_modbus_tcp("127.0.0.1", port=port, unit_id=1, address=400, function_code=4, dtype="float32_be", scale=1.0, unit="V")
            self.assertFalse(nan["ok"])
            self.assertEqual(nan["error"], "non_finite_or_invalid_decode")

            # 5. Write FC, missing unit, zero scale, and bool traps hard-blocked before connecting
            self.assertEqual(read_modbus_tcp("127.0.0.1", port=port, unit_id=1, address=100, function_code=6, dtype="uint16", scale=1.0, unit="V")["error"], "read_only_function_code_required")
            self.assertEqual(read_modbus_tcp("127.0.0.1", port=port, unit_id=1, address=100, function_code=4, dtype="uint16", scale=1.0, unit="")["error"], "unit_required")
            self.assertEqual(read_modbus_tcp("127.0.0.1", port=port, unit_id=True, address=100, function_code=4, dtype="uint16", scale=1.0, unit="V")["error"], "invalid_unit_id")
            self.assertEqual(read_modbus_tcp("127.0.0.1", port=port, unit_id=1, address=100, function_code=4, dtype="uint16", scale=0.0, unit="V")["error"], "invalid_scale")

            # 6. CLI & MCP dispatch work end-to-end
            rc = cli_main(["modbus", "127.0.0.1", "--port", str(port), "--unit-id", "255", "--address", "100", "--dtype", "float32_be", "--scale", "1", "--unit", "V"])
            self.assertEqual(rc, 0)

            with tempfile.TemporaryDirectory() as td:
                rt = HardwareRuntime(ledger=ReceiptLedger(Path(td) / "mcp.sqlite3"))
                try:
                    resp = handle_mcp_request(
                        {
                            "jsonrpc": "2.0",
                            "id": 11,
                            "method": "tools/call",
                            "params": {
                                "name": "hw_modbus_read",
                                "arguments": {"host": "127.0.0.1", "port": port, "unit_id": 1, "address": 100, "dtype": "float32_be", "scale": 1.0, "unit": "V"},
                            },
                        },
                        rt,
                    )
                    payload = json.loads(resp["result"]["content"][0]["text"])
                    self.assertTrue(payload["ok"])
                    self.assertEqual(payload["value"], 230.25)
                finally:
                    rt.ledger.close()
        finally:
            stop.set()
            srv.close()


class TestMqttClientAndDoctor(unittest.TestCase):
    def test_mqtt_wildcard_retained_skip_qos1_and_freshness(self) -> None:
        # Wildcards & password-without-username forbidden before connecting
        self.assertEqual(read_mqtt_once("127.0.0.1", "lab/+/temp")["error"], "wildcard_topic_forbidden")
        self.assertEqual(read_mqtt_once("127.0.0.1", "lab/#")["error"], "wildcard_topic_forbidden")
        self.assertEqual(read_mqtt_once("127.0.0.1", "lab/temp", password="secret")["error"], "mqtt_password_requires_username")

        now_ms = int(time.time() * 1000)
        # 1. Retained-only broker rejected by default, accepted only with explicit opt-in
        p_ret, stop1, s1, _ = _start_mock_mqtt_broker(
            [("lab/rack1/temp", json.dumps({"temp_c": 24.8, "ts_ms": now_ms}).encode(), True, 0.0, 0, False)]
        )
        try:
            r_blk = read_mqtt_once("127.0.0.1", "lab/rack1/temp", port=p_ret, json_field="temp_c", ts_field="ts_ms", unit="degC", timeout_s=0.4, now_ms=now_ms)
            self.assertFalse(r_blk["ok"])
            self.assertEqual(r_blk["error"], "retained_message_rejected")
            self.assertEqual(r_blk["skipped_retained_count"], 1)

            r_opt = read_mqtt_once("127.0.0.1", "lab/rack1/temp", port=p_ret, json_field="temp_c", ts_field="ts_ms", unit="degC", allow_retained=True, now_ms=now_ms)
            self.assertTrue(r_opt["ok"])
            self.assertEqual(r_opt["value"], 24.8)
            self.assertTrue(r_opt["retained"])
        finally:
            stop1.set()
            s1.close()

        # 2. Broker sends RETAIN=1 immediately, then live RETAIN=0 QoS 1 50ms later -> skips retained & returns live!
        p_mixed, stop2, s2, pubacks = _start_mock_mqtt_broker(
            [
                ("lab/rack1/env", json.dumps({"sensor": {"temp_c": 99.9}, "ts_ms": now_ms - 999999}).encode(), True, 0.0, 0, False),
                ("lab/rack1/env", json.dumps({"sensor": {"temp_c": 22.1}, "ts_ms": now_ms - 1000}).encode(), False, 0.05, 1, False),
            ]
        )
        try:
            ok = read_mqtt_once("127.0.0.1", "lab/rack1/env", port=p_mixed, subscription_qos=1, json_field="sensor.temp_c", ts_field="ts_ms", unit="degC", max_age_ms=10000, now_ms=now_ms)
            self.assertTrue(ok["ok"])
            self.assertEqual(ok["value"], 22.1)
            self.assertFalse(ok["retained"])
            self.assertEqual(ok["skipped_retained_count"], 1)
            self.assertTrue(ok["evidence_id"].startswith("ev_mqtt_"))
            time.sleep(0.05)
            self.assertIn(7, pubacks)

            stale = read_mqtt_once("127.0.0.1", "lab/rack1/env", port=p_mixed, json_field="sensor.temp_c", ts_field="ts_ms", max_age_ms=500, now_ms=now_ms)
            self.assertFalse(stale["ok"])
            self.assertEqual(stale["error"], "stale_source_timestamp")

            rc = cli_main(["mqtt", "127.0.0.1", "lab/rack1/env", "--port", str(p_mixed), "--field", "sensor.temp_c", "--ts-field", "ts_ms", "--unit", "degC"])
            self.assertEqual(rc, 0)
        finally:
            stop2.set()
            s2.close()

        # 3. Non-finite JSON (NaN) and truncated QoS 1 packet rejected cleanly
        p_nan, stop3, s3, _ = _start_mock_mqtt_broker([("lab/nan", b'{"val": NaN}', False, 0.0, 0, False)])
        p_tr, stop4, s4, _ = _start_mock_mqtt_broker([("lab/trunc", b"", False, 0.0, 1, True)])
        try:
            self.assertEqual(read_mqtt_once("127.0.0.1", "lab/nan", port=p_nan, ts_field="ts_ms", json_field="val")["error"], "invalid_json_payload")
            self.assertEqual(read_mqtt_once("127.0.0.1", "lab/trunc", port=p_tr, subscription_qos=1, ts_field="ts_ms")["error"], "malformed_publish_packet_id")
        finally:
            stop3.set()
            s3.close()
            stop4.set()
            s4.close()

    def test_doctor_mcp_tools_and_industrial_wrap_presets(self) -> None:
        doc = run_doctor()
        self.assertTrue(doc["ok"])
        self.assertEqual(doc["mcp_tools_count"], 11)
        self.assertIn("modbus-meter", doc["wrap_presets"])
        self.assertIn("mqtt-sensor", doc["wrap_presets"])
        self.assertEqual(cli_main(["doctor"]), 0)

        tool_names = {t["name"] for t in MCP_TOOLS}
        self.assertTrue({"hw_modbus_read", "hw_mqtt_read", "hw_doctor"}.issubset(tool_names))

        with tempfile.TemporaryDirectory() as td:
            rt = HardwareRuntime(ledger=ReceiptLedger(Path(td) / "mcp_doc.sqlite3"))
            try:
                resp = handle_mcp_request({"jsonrpc": "2.0", "id": 12, "method": "tools/call", "params": {"name": "hw_doctor", "arguments": {}}}, rt)
                payload = json.loads(resp["result"]["content"][0]["text"])
                self.assertTrue(payload["ok"])
                resp_wild = handle_mcp_request(
                    {"jsonrpc": "2.0", "id": 13, "method": "tools/call", "params": {"name": "hw_mqtt_read", "arguments": {"host": "127.0.0.1", "topic": "lab/+/x"}}},
                    rt,
                )
                self.assertEqual(json.loads(resp_wild["result"]["content"][0]["text"])["error"], "wildcard_topic_forbidden")
            finally:
                rt.ledger.close()

            for preset in ("modbus-meter", "mqtt-sensor"):
                res = emit_wrapped_package(spec_from_preset(preset), out_dir=Path(td), run_verify=True)
                self.assertTrue(res["ok"] and res["tests_verified"], f"Preset {preset} failed: {res}")


if __name__ == "__main__":
    unittest.main()

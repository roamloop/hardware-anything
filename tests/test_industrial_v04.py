"""End-to-end loopback tests for Hardware-Anything industrial protocols: Modbus TCP, MQTT 3.1.1, and hw doctor."""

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


def _start_mock_mqtt_broker(pub_topic: str, payload: bytes, *, retained: bool = False):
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
                    conn.sendall(b"\x90\x03" + struct.pack(">H", pid) + b"\x00")  # SUBACK QoS 0
                    pub_body = _encode_utf8(pub_topic) + payload
                    hdr = 0x31 if retained else 0x30
                    conn.sendall(bytes([hdr]) + _encode_remaining_length(len(pub_body)) + pub_body)
                    try:
                        _read_packet(conn)  # optional DISCONNECT
                    except Exception:
                        pass
                except Exception:
                    pass

    t = threading.Thread(target=_loop, daemon=True)
    t.start()
    return port, stop, srv


class TestModbusTcpDriver(unittest.TestCase):
    def test_register_decoders(self) -> None:
        self.assertEqual(decode_registers([2305], "uint16", 0.1), 230.5)
        self.assertEqual(decode_registers([0xFFCE], "int16", 0.1), -5.0)  # -50 * 0.1
        # IEEE 754 float32 for 23.5 -> 0x41BC0000
        self.assertEqual(decode_registers([0x41BC, 0x0000], "float32_be", 1.0), 23.5)
        self.assertEqual(decode_registers([0x0000, 0x41BC], "float32_le", 1.0), 23.5)
        with self.assertRaises(ValueError):
            decode_registers([0x7FC0, 0x0000], "float32_be", 1.0)  # NaN rejected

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
            # 1. Valid float32_be read
            ok = read_modbus_tcp("127.0.0.1", port=port, unit_id=1, address=100, function_code=4, dtype="float32_be", scale=1.0, unit="V", mapping_version="v1")
            self.assertTrue(ok["ok"])
            self.assertEqual(ok["value"], 230.25)
            self.assertEqual(ok["unit"], "V")
            self.assertTrue(ok["evidence_id"].startswith("ev_mb_"))

            # 2. Wrong station ID rejected
            wrong_st = read_modbus_tcp("127.0.0.1", port=port, unit_id=1, address=200, function_code=4, dtype="uint16", unit="W")
            self.assertFalse(wrong_st["ok"])
            self.assertEqual(wrong_st["error"], "wrong_station_id")

            # 3. Exception code handled
            exc = read_modbus_tcp("127.0.0.1", port=port, unit_id=1, address=300, function_code=4, dtype="uint16", unit="W")
            self.assertFalse(exc["ok"])
            self.assertEqual(exc["exception_name"], "ILLEGAL_DATA_ADDRESS")

            # 4. NaN float rejected
            nan = read_modbus_tcp("127.0.0.1", port=port, unit_id=1, address=400, function_code=4, dtype="float32_be", unit="V")
            self.assertFalse(nan["ok"])
            self.assertEqual(nan["error"], "non_finite_or_invalid_decode")

            # 5. Write FC & missing unit hard-blocked before connecting
            w_blk = read_modbus_tcp("127.0.0.1", port=port, unit_id=1, address=100, function_code=6, dtype="uint16", unit="V")
            self.assertFalse(w_blk["ok"])
            self.assertEqual(w_blk["error"], "read_only_function_code_required")
            u_blk = read_modbus_tcp("127.0.0.1", port=port, unit_id=1, address=100, function_code=4, dtype="uint16", unit="")
            self.assertFalse(u_blk["ok"])
            self.assertEqual(u_blk["error"], "unit_required")

            # 6. CLI dispatch works end-to-end
            rc = cli_main(["modbus", "127.0.0.1", "--port", str(port), "--unit-id", "1", "--address", "100", "--dtype", "float32_be", "--unit", "V"])
            self.assertEqual(rc, 0)
        finally:
            stop.set()
            srv.close()


class TestMqttClientAndDoctor(unittest.TestCase):
    def test_mqtt_wildcard_retained_and_freshness(self) -> None:
        # Wildcards forbidden before connecting
        w1 = read_mqtt_once("127.0.0.1", "lab/+/temp")
        self.assertFalse(w1["ok"])
        self.assertEqual(w1["error"], "wildcard_topic_forbidden")
        w2 = read_mqtt_once("127.0.0.1", "lab/#")
        self.assertFalse(w2["ok"])
        self.assertEqual(w2["error"], "wildcard_topic_forbidden")

        now_ms = int(time.time() * 1000)
        # 1. Retained message rejected by default, accepted only with explicit opt-in
        p_ret, stop1, s1 = _start_mock_mqtt_broker("lab/rack1/temp", json.dumps({"temp_c": 24.8, "ts_ms": now_ms}).encode(), retained=True)
        try:
            r_blk = read_mqtt_once("127.0.0.1", "lab/rack1/temp", port=p_ret, json_field="temp_c", ts_field="ts_ms", unit="degC", now_ms=now_ms)
            self.assertFalse(r_blk["ok"])
            self.assertEqual(r_blk["error"], "retained_message_rejected")

            r_opt = read_mqtt_once("127.0.0.1", "lab/rack1/temp", port=p_ret, json_field="temp_c", ts_field="ts_ms", unit="degC", allow_retained=True, now_ms=now_ms)
            self.assertTrue(r_opt["ok"])
            self.assertEqual(r_opt["value"], 24.8)
            self.assertTrue(r_opt["retained"])
        finally:
            stop1.set()
            s1.close()

        # 2. Fresh live message passes; stale source timestamp rejected
        p_live, stop2, s2 = _start_mock_mqtt_broker("lab/rack1/env", json.dumps({"sensor": {"temp_c": 22.1}, "ts_ms": now_ms - 1000}).encode(), retained=False)
        try:
            ok = read_mqtt_once("127.0.0.1", "lab/rack1/env", port=p_live, json_field="sensor.temp_c", ts_field="ts_ms", unit="degC", max_age_ms=10000, now_ms=now_ms)
            self.assertTrue(ok["ok"])
            self.assertEqual(ok["value"], 22.1)
            self.assertTrue(ok["evidence_id"].startswith("ev_mqtt_"))

            stale = read_mqtt_once("127.0.0.1", "lab/rack1/env", port=p_live, json_field="sensor.temp_c", ts_field="ts_ms", max_age_ms=500, now_ms=now_ms)
            self.assertFalse(stale["ok"])
            self.assertEqual(stale["error"], "stale_source_timestamp")

            rc = cli_main(["mqtt", "127.0.0.1", "lab/rack1/env", "--port", str(p_live), "--field", "sensor.temp_c", "--ts-field", "ts_ms", "--unit", "degC"])
            self.assertEqual(rc, 0)
        finally:
            stop2.set()
            s2.close()

    def test_doctor_and_industrial_wrap_presets(self) -> None:
        doc = run_doctor()
        self.assertTrue(doc["ok"])
        self.assertIn("modbus-meter", doc["wrap_presets"])
        self.assertIn("mqtt-sensor", doc["wrap_presets"])
        self.assertEqual(cli_main(["doctor"]), 0)
        with tempfile.TemporaryDirectory() as td:
            for preset in ("modbus-meter", "mqtt-sensor"):
                res = emit_wrapped_package(spec_from_preset(preset), out_dir=Path(td), run_verify=True)
                self.assertTrue(res["ok"] and res["tests_verified"], f"Preset {preset} failed: {res}")


if __name__ == "__main__":
    unittest.main()

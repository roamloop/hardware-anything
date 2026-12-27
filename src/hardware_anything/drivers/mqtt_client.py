"""Pure-stdlib read-only MQTT 3.1.1 single-topic telemetry reader.

Enforces strict IoT telemetry invariants:
- Exact single topic only: hard-rejects '+' and '#' wildcards (prevents cross-tenant snooping).
- Retained-message guard: when allow_retained=False (default), skips broker-cached RETAIN=1 packets and waits for a live RETAIN=0 PUBLISH until timeout, distinguishing cached-only topics from silent topics.
- Strict JSON parsing (rejects NaN/Infinity constants), dotted field extraction, and source-timestamp freshness/future-clock checks.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import math
import secrets
import socket
import struct
import time
from typing import Any, Dict, Optional, Tuple


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _encode_remaining_length(length: int) -> bytes:
    out = bytearray()
    while True:
        byte = length % 128
        length //= 128
        if length > 0:
            byte |= 0x80
        out.append(byte)
        if length == 0:
            break
    return bytes(out)


def _encode_utf8(text: str) -> bytes:
    raw = text.encode("utf-8")
    if len(raw) > 65535:
        raise ValueError("MQTT UTF-8 string exceeds 65535 bytes")
    return struct.pack(">H", len(raw)) + raw


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError(f"MQTT socket closed after {len(buf)}/{n} bytes")
        buf.extend(chunk)
    return bytes(buf)


def _read_packet(sock: socket.socket) -> Tuple[int, int, bytes]:
    first = _recv_exact(sock, 1)[0]
    ptype = (first >> 4) & 0x0F
    flags = first & 0x0F
    multiplier = 1
    rem_len = 0
    for _ in range(4):
        b = _recv_exact(sock, 1)[0]
        rem_len += (b & 0x7F) * multiplier
        if (b & 0x80) == 0:
            break
        multiplier *= 128
    else:
        raise ValueError("Malformed MQTT remaining length")
    if rem_len > 1_048_576:
        raise ValueError(f"MQTT packet too large ({rem_len} bytes > 1 MiB safety limit)")
    payload = _recv_exact(sock, rem_len) if rem_len > 0 else b""
    return ptype, flags, payload


def _extract_dotted(obj: Any, dotted_path: str) -> Tuple[bool, Any]:
    cur = obj
    for part in dotted_path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return False, None
    return True, cur


def _reject_non_finite_json(constant: str) -> Any:
    raise ValueError(f"Non-finite JSON constant '{constant}' rejected")


def _parse_ts_ms(val: Any) -> Optional[int]:
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        if not math.isfinite(val):
            return None
        if val > 1e12:
            return int(val)
        if val > 1e9:
            return int(val * 1000)
        return None
    if isinstance(val, str):
        s = val.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            return int(dt.timestamp() * 1000)
        except ValueError:
            return None
    return None


def read_mqtt_once(
    host: str,
    topic: str,
    *,
    port: int = 1883,
    json_field: Optional[str] = None,
    ts_field: Optional[str] = None,
    unit: Optional[str] = None,
    max_age_ms: int = 15000,
    allow_retained: bool = False,
    timeout_s: float = 5.0,
    username: Optional[str] = None,
    password: Optional[str] = None,
    now_ms: Optional[int] = None,
) -> Dict[str, Any]:
    """Subscribe to one exact MQTT 3.1.1 topic, read a single PUBLISH message, and verify freshness."""
    err_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    if not host or not host.strip():
        return {"ok": False, "simulation": False, "error": "invalid_host", "observed_at_iso": err_iso}
    if not _is_strict_int(port) or not (1 <= port <= 65535):
        return {"ok": False, "simulation": False, "error": "invalid_port", "observed_at_iso": err_iso}
    if not _is_strict_int(max_age_ms) or max_age_ms < 0:
        return {"ok": False, "simulation": False, "error": "invalid_max_age_ms", "observed_at_iso": err_iso}
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or not math.isfinite(timeout_s) or not (0.1 <= timeout_s <= 15.0):
        return {"ok": False, "simulation": False, "error": "invalid_timeout", "detail": "timeout_s must be in [0.1, 15.0]", "observed_at_iso": err_iso}
    if password is not None and username is None:
        return {
            "ok": False,
            "simulation": False,
            "error": "mqtt_password_requires_username",
            "detail": "MQTT 3.1.1 §3.1.2.9 forbids setting Password without User Name.",
            "observed_at_iso": err_iso,
        }
    if not topic or not topic.strip() or topic != topic.strip() or "\x00" in topic:
        return {"ok": False, "simulation": False, "error": "invalid_topic", "observed_at_iso": err_iso}
    if "+" in topic or "#" in topic:
        return {
            "ok": False,
            "simulation": False,
            "error": "wildcard_topic_forbidden",
            "detail": "Single approved exact topic required; '+' and '#' wildcards are blocked to prevent cross-tenant snooping.",
            "topic": topic,
            "observed_at_iso": err_iso,
        }

    client_id = f"hw_ro_{secrets.token_hex(6)}"
    connect_flags = 0x02  # Clean Session
    connect_payload = _encode_utf8(client_id)
    if username is not None:
        connect_flags |= 0x80
        connect_payload += _encode_utf8(username)
        if password is not None:
            connect_flags |= 0x40
            connect_payload += _encode_utf8(password)
    connect_var = _encode_utf8("MQTT") + struct.pack(">BBH", 4, connect_flags, 15)
    connect_body = connect_var + connect_payload
    connect_pkt = bytes([0x10]) + _encode_remaining_length(len(connect_body)) + connect_body

    packet_id = 1
    sub_body = struct.pack(">H", packet_id) + _encode_utf8(topic) + bytes([0x00])  # QoS 0
    sub_pkt = bytes([0x82]) + _encode_remaining_length(len(sub_body)) + sub_body

    pub_topic = ""
    pub_payload = b""
    retained = False
    skipped_retained_count = 0
    sub_acked = False
    got_publish = False
    deadline = time.monotonic() + timeout_s

    try:
        with socket.create_connection((host.strip(), port), timeout=timeout_s) as sock:
            sock.settimeout(timeout_s)
            sock.sendall(connect_pkt)
            ptype, _, body = _read_packet(sock)
            if ptype != 2 or len(body) != 2 or body[1] != 0:
                return {
                    "ok": False,
                    "simulation": False,
                    "error": "mqtt_connack_rejected",
                    "return_code": body[1] if len(body) >= 2 else None,
                    "observed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                }

            sock.sendall(sub_pkt)

            while time.monotonic() < deadline and not got_publish:
                rem = max(0.05, deadline - time.monotonic())
                sock.settimeout(rem)
                try:
                    ptype, flags, body = _read_packet(sock)
                except (socket.timeout, TimeoutError, EOFError):
                    if skipped_retained_count > 0:
                        break
                    raise

                if ptype == 9:  # SUBACK
                    if len(body) != 3:
                        return {"ok": False, "simulation": False, "error": "malformed_suback", "topic": topic, "observed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
                    rx_pid = struct.unpack(">H", body[:2])[0]
                    if rx_pid != packet_id:
                        return {"ok": False, "simulation": False, "error": "suback_packet_id_mismatch", "expected_pid": packet_id, "received_pid": rx_pid, "observed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
                    if body[2] not in (0x00, 0x01, 0x02):
                        return {"ok": False, "simulation": False, "error": "mqtt_subscribe_rejected", "return_code": body[2], "topic": topic, "observed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
                    sub_acked = True
                elif ptype == 3:  # PUBLISH
                    qos = (flags >> 1) & 0x03
                    if qos == 3:
                        return {"ok": False, "simulation": False, "error": "malformed_publish_qos", "observed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
                    pkt_retained = bool(flags & 0x01)
                    if len(body) < 2:
                        return {"ok": False, "simulation": False, "error": "malformed_publish", "observed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
                    tlen = struct.unpack(">H", body[:2])[0]
                    idx = 2 + tlen
                    if idx > len(body):
                        return {"ok": False, "simulation": False, "error": "malformed_publish_topic", "observed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
                    pkt_topic = body[2:idx].decode("utf-8", errors="replace")
                    if qos > 0:
                        if idx + 2 > len(body):
                            return {"ok": False, "simulation": False, "error": "malformed_publish_packet_id", "observed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
                        pub_pid = body[idx : idx + 2]
                        idx += 2
                        if qos == 1:
                            try:
                                sock.sendall(b"\x40\x02" + pub_pid)  # PUBACK
                            except Exception:
                                pass
                    if pkt_topic != topic:
                        return {
                            "ok": False,
                            "simulation": False,
                            "error": "unexpected_topic",
                            "expected_topic": topic,
                            "received_topic": pkt_topic,
                            "observed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        }
                    if pkt_retained and not allow_retained:
                        # Skip cached retained state and keep waiting for a live RETAIN=0 message until deadline.
                        skipped_retained_count += 1
                        continue
                    pub_topic = pkt_topic
                    pub_payload = body[idx:]
                    retained = pkt_retained
                    got_publish = True

            try:
                sock.sendall(b"\xE0\x00")  # Clean DISCONNECT
            except Exception:
                pass
    except Exception as exc:
        return {
            "ok": False,
            "simulation": False,
            "error": "mqtt_io_failed",
            "detail": str(exc),
            "host": host.strip(),
            "port": port,
            "topic": topic,
            "observed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }

    obs_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    mono_ns = time.monotonic_ns()

    if not got_publish:
        if skipped_retained_count > 0:
            return {
                "ok": False,
                "simulation": False,
                "error": "retained_message_rejected",
                "detail": "Broker delivered only RETAINED (potentially stale) message(s) before timeout; pass allow_retained=True only if cached state is explicitly acceptable.",
                "topic": topic,
                "retained": True,
                "skipped_retained_count": skipped_retained_count,
                "observed_at_iso": obs_iso,
            }
        return {
            "ok": False,
            "simulation": False,
            "error": "mqtt_publish_timeout",
            "sub_acked": sub_acked,
            "topic": topic,
            "observed_at_iso": obs_iso,
        }

    text_payload = pub_payload.decode("utf-8", errors="replace")
    parsed_json: Any = None
    value: Any = text_payload
    source_ts_ms: Optional[int] = None
    age_ms: Optional[int] = None

    if json_field is not None or ts_field is not None:
        try:
            parsed_json = json.loads(text_payload, parse_constant=_reject_non_finite_json)
        except (json.JSONDecodeError, ValueError) as exc:
            return {
                "ok": False,
                "simulation": False,
                "error": "invalid_json_payload",
                "detail": str(exc),
                "topic": pub_topic,
                "observed_at_iso": obs_iso,
            }

    if json_field is not None:
        found, extracted = _extract_dotted(parsed_json, json_field)
        if not found:
            return {
                "ok": False,
                "simulation": False,
                "error": "json_field_missing",
                "json_field": json_field,
                "topic": pub_topic,
                "observed_at_iso": obs_iso,
            }
        value = extracted

    if ts_field is not None:
        found_ts, raw_ts = _extract_dotted(parsed_json, ts_field)
        if not found_ts:
            return {
                "ok": False,
                "simulation": False,
                "error": "missing_source_timestamp",
                "ts_field": ts_field,
                "topic": pub_topic,
                "observed_at_iso": obs_iso,
            }
        source_ts_ms = _parse_ts_ms(raw_ts)
        if source_ts_ms is None:
            return {
                "ok": False,
                "simulation": False,
                "error": "invalid_source_timestamp",
                "ts_field": ts_field,
                "observed_at_iso": obs_iso,
            }
        ref_now = now_ms if now_ms is not None else int(time.time() * 1000)
        if source_ts_ms > ref_now + 5000:
            return {
                "ok": False,
                "simulation": False,
                "error": "future_source_timestamp",
                "source_ts_ms": source_ts_ms,
                "now_ms": ref_now,
                "topic": pub_topic,
                "observed_at_iso": obs_iso,
            }
        age_ms = max(0, ref_now - source_ts_ms)
        if age_ms > max_age_ms:
            return {
                "ok": False,
                "simulation": False,
                "error": "stale_source_timestamp",
                "age_ms": age_ms,
                "max_age_ms": max_age_ms,
                "topic": pub_topic,
                "observed_at_iso": obs_iso,
            }

    record = {
        "source": "mqtt_3_1_1",
        "host": host.strip(),
        "port": port,
        "topic": pub_topic,
        "retained": retained,
        "skipped_retained_count": skipped_retained_count,
        "json_field": json_field,
        "value": value,
        "unit": unit,
        "source_ts_ms": source_ts_ms,
        "age_ms": age_ms,
        "observed_at_iso": obs_iso,
        "monotonic_ns": mono_ns,
    }
    ev_hash = hashlib.sha256(json.dumps(record, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")).hexdigest()[:16]
    return {
        "ok": True,
        "simulation": False,
        "evidence_id": f"ev_mqtt_{ev_hash}",
        "uncertainty": "broker_reported_telemetry",
        **record,
    }

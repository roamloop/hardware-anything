"""Pure-stdlib read-only MQTT 3.1.1 single-topic telemetry reader.

Enforces strict IoT telemetry invariants:
- Exact single topic only: hard-rejects '+' and '#' wildcards (prevents cross-tenant snooping).
- Retained-message guard: when allow_retained=False (default), skips broker-cached RETAIN=1 packets and waits for a live RETAIN=0 PUBLISH until timeout, distinguishing cached-only topics from silent topics.
- Wait for both an accepted subscription and one usable PUBLISH, in either order.
- Strict JSON parsing (rejects NaN/Infinity constants), dotted field extraction, and source-timestamp freshness/future-clock checks.
"""

from __future__ import annotations

import datetime
import hashlib
import json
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


def _time_left(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Telemetry deadline expired")
    return remaining


def _recv_exact(sock: socket.socket, n: int, deadline: Optional[float] = None) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        if deadline is not None:
            sock.settimeout(_time_left(deadline))
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError(f"MQTT socket closed after {len(buf)}/{n} bytes")
        buf.extend(chunk)
    return bytes(buf)


def _read_packet(sock: socket.socket, deadline: Optional[float] = None) -> Tuple[int, int, bytes]:
    first = _recv_exact(sock, 1, deadline)[0]
    ptype = (first >> 4) & 0x0F
    flags = first & 0x0F
    multiplier = 1
    rem_len = 0
    for _ in range(4):
        b = _recv_exact(sock, 1, deadline)[0]
        rem_len += (b & 0x7F) * multiplier
        if (b & 0x80) == 0:
            break
        multiplier *= 128
    else:
        raise ValueError("Malformed MQTT remaining length")
    if rem_len > 1_048_576:
        raise ValueError(f"MQTT packet too large ({rem_len} bytes > 1 MiB safety limit)")
    payload = _recv_exact(sock, rem_len, deadline) if rem_len > 0 else b""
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
        if not 0 < val < 1e15:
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
                return None  # No offset means the local clock is ambiguous.
            return int(dt.timestamp() * 1000)
        except (ValueError, OverflowError, OSError):
            return None
    return None


def _unique_fields(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("Ambiguous duplicate telemetry field")
        out[key] = value
    return out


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
    subscription_qos: int = 0,
    timeout_s: float = 5.0,
    username: Optional[str] = None,
    password: Optional[str] = None,
    now_ms: Optional[int] = None,
) -> Dict[str, Any]:
    """Subscribe to one exact MQTT 3.1.1 topic, read a single PUBLISH message, and verify freshness."""
    err_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    def fail(reason: str) -> Dict[str, Any]:
        return {"ok": False, "simulation": False, "error": reason, "observed_at_iso": err_iso}

    if not isinstance(host, str) or not host.strip():
        return {"ok": False, "simulation": False, "error": "invalid_host", "observed_at_iso": err_iso}
    if not _is_strict_int(port) or not (1 <= port <= 65535):
        return {"ok": False, "simulation": False, "error": "invalid_port", "observed_at_iso": err_iso}
    if not _is_strict_int(max_age_ms) or max_age_ms < 0:
        return {"ok": False, "simulation": False, "error": "invalid_max_age_ms", "observed_at_iso": err_iso}
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or not (0.1 <= timeout_s <= 15.0):
        return {"ok": False, "simulation": False, "error": "invalid_timeout", "detail": "timeout_s must be in [0.1, 15.0]", "observed_at_iso": err_iso}
    if password is not None and username is None:
        return {
            "ok": False,
            "simulation": False,
            "error": "mqtt_password_requires_username",
            "detail": "MQTT 3.1.1 §3.1.2.9 forbids setting Password without User Name.",
            "observed_at_iso": err_iso,
        }
    if not isinstance(topic, str) or not topic.strip() or topic != topic.strip() or "\x00" in topic:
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

    if not isinstance(ts_field, str) or any(not p.strip() for p in ts_field.split(".")):
        return fail("timestamp_path_required")
    if json_field is not None and (not isinstance(json_field, str) or any(not p.strip() for p in json_field.split("."))):
        return fail("invalid_value_path")
    if type(allow_retained) is not bool:
        return fail("invalid_retention_policy")
    if not _is_strict_int(subscription_qos) or subscription_qos not in (0, 1):
        return fail("unsupported_subscription_qos")
    if unit is not None and (not isinstance(unit, str) or not unit.strip()):
        return fail("invalid_unit")
    if now_ms is not None and (not _is_strict_int(now_ms) or now_ms <= 0):
        return fail("invalid_clock")
    try:
        for text in (topic, username, password):
            if text is not None and (not isinstance(text, str) or len(text.encode("utf-8")) > 65535):
                return fail("invalid_mqtt_string")
    except UnicodeError:
        return fail("invalid_mqtt_string")
    if username is not None and "\x00" in username:
        return fail("invalid_mqtt_string")
    client_id = f"hwro{secrets.token_hex(6)}"
    connect_flags = 0x02  # Clean Session
    connect_payload = _encode_utf8(client_id)
    if username is not None:
        connect_flags |= 0x80
        connect_payload += _encode_utf8(username)
        if password is not None:
            connect_flags |= 0x40
            connect_payload += _encode_utf8(password)
    connect_var = _encode_utf8("MQTT") + struct.pack(">BBH", 4, connect_flags, 0)  # bounded one-shot read
    connect_body = connect_var + connect_payload
    connect_pkt = bytes([0x10]) + _encode_remaining_length(len(connect_body)) + connect_body

    packet_id = 1
    sub_body = struct.pack(">H", packet_id) + _encode_utf8(topic) + bytes([subscription_qos])
    sub_pkt = bytes([0x82]) + _encode_remaining_length(len(sub_body)) + sub_body

    pub_topic = ""
    pub_payload = b""
    retained = False
    skipped_retained_count = 0
    received_qos = 0
    granted = subscription_qos
    sub_acked = False
    got_publish = False
    deadline = time.monotonic() + timeout_s

    try:
        with socket.create_connection((host.strip(), port), timeout=timeout_s) as sock:
            sock.settimeout(_time_left(deadline))
            sock.sendall(connect_pkt)
            ptype, flags, body = _read_packet(sock, deadline)
            if ptype != 2 or flags or body != b"\x00\x00":
                return {
                    "ok": False,
                    "simulation": False,
                    "error": "mqtt_connack_rejected",
                    "return_code": body[1] if len(body) >= 2 else None,
                    "observed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                }

            sock.settimeout(_time_left(deadline))
            sock.sendall(sub_pkt)

            # MQTT 3.1.1 sec 3.8.4 allows delivery before SUBACK. Buffer the
            # first eligible measurement but do not attest it until confirmed.
            while not (sub_acked and got_publish):
                try:
                    ptype, flags, body = _read_packet(sock, deadline)
                    _time_left(deadline)
                except (socket.timeout, TimeoutError, EOFError):
                    if sub_acked and skipped_retained_count and not got_publish:
                        break
                    if not sub_acked:
                        return fail("mqtt_subscription_unconfirmed")
                    raise

                if ptype == 9:  # SUBACK
                    if flags or sub_acked or len(body) != 3:
                        return {"ok": False, "simulation": False, "error": "malformed_suback", "topic": topic, "observed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
                    rx_pid = struct.unpack(">H", body[:2])[0]
                    if rx_pid != packet_id:
                        return {"ok": False, "simulation": False, "error": "suback_packet_id_mismatch", "expected_pid": packet_id, "received_pid": rx_pid, "observed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
                    if not received_qos <= body[2] <= subscription_qos:
                        return {"ok": False, "simulation": False, "error": "mqtt_subscribe_rejected", "return_code": body[2], "topic": topic, "observed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
                    granted = body[2]
                    sub_acked = True
                elif ptype == 3:  # PUBLISH
                    qos = (flags >> 1) & 0x03
                    if qos == 3 or (qos == 0 and flags & 0x08):
                        return {"ok": False, "simulation": False, "error": "malformed_publish_qos", "observed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
                    pkt_retained = bool(flags & 0x01)
                    if len(body) < 2:
                        return {"ok": False, "simulation": False, "error": "malformed_publish", "observed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
                    tlen = struct.unpack(">H", body[:2])[0]
                    idx = 2 + tlen
                    if idx > len(body):
                        return {"ok": False, "simulation": False, "error": "malformed_publish_topic", "observed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
                    pkt_topic = body[2:idx].decode("utf-8")
                    if qos > 0:
                        if idx + 2 > len(body):
                            return {"ok": False, "simulation": False, "error": "malformed_publish_packet_id", "observed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
                        pub_pid = body[idx : idx + 2]
                        idx += 2
                        if pub_pid == b"\x00\x00":
                            return fail("malformed_publish_packet_id")
                    if qos > granted:
                        return fail("unexpected_publish_qos")
                    received_qos = max(received_qos, qos)
                    if pkt_topic != topic:
                        return {
                            "ok": False,
                            "simulation": False,
                            "error": "unexpected_topic",
                            "expected_topic": topic,
                            "received_topic": pkt_topic,
                            "observed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        }
                    if qos == 1:
                        sock.settimeout(_time_left(deadline))
                        sock.sendall(b"\x40\x02" + pub_pid)
                    if got_publish:
                        continue
                    if pkt_retained and not allow_retained:
                        # Skip cached retained state and keep waiting for a live RETAIN=0 message until deadline.
                        skipped_retained_count += 1
                        continue
                    pub_topic = pkt_topic
                    pub_payload = body[idx:]
                    retained = pkt_retained
                    got_publish = True
                else:
                    return fail("unexpected_mqtt_packet")
            if got_publish:
                _time_left(deadline)

            try:
                sock.settimeout(_time_left(deadline))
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

    try:
        text_payload = pub_payload.decode("utf-8")
        parsed_json = json.loads(text_payload, parse_constant=_reject_non_finite_json, object_pairs_hook=_unique_fields)
        # Reject non-finite numbers including overflowing exponents, even in nested values.
        json.dumps(parsed_json, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, RecursionError, OverflowError):
        return fail("invalid_json_payload")
    value: Any = text_payload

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
        if extracted is None:
            return fail("missing_sensor_value")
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
        if source_ts_ms > ref_now:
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
        "subscription_acknowledged": True,
        "granted_qos": granted,
        "ts_field": ts_field,
        "max_age_ms": max_age_ms,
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

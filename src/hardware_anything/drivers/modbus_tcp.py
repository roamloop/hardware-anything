"""Pure-stdlib read-only Modbus TCP client (FC 03 Holding / FC 04 Input Registers).

Enforces strict industrial invariants:
- Read-only by construction (no write function codes implemented).
- Explicit station ID (unit_id in 0..247 or 255), 0-based register address, dtype/word order, scale, and physical unit.
- Rejects wrong station ID, transaction ID mismatch, Modbus exception codes, truncated PDUs, bool/zero-scale traps, and NaN/Inf.
"""

from __future__ import annotations

from decimal import Decimal
import hashlib
import json
import math
import secrets
import socket
import struct
import time
from typing import Any, Dict, List, Optional, Tuple


MODBUS_EXCEPTIONS: Dict[int, str] = {
    1: "ILLEGAL_FUNCTION",
    2: "ILLEGAL_DATA_ADDRESS",
    3: "ILLEGAL_DATA_VALUE",
    4: "SLAVE_DEVICE_FAILURE",
    5: "ACKNOWLEDGE",
    6: "SLAVE_DEVICE_BUSY",
    10: "GATEWAY_PATH_UNAVAILABLE",
    11: "GATEWAY_TARGET_FAILED_TO_RESPOND",
}

DTYPE_REGS: Dict[str, int] = {
    "uint16": 1,
    "int16": 1,
    "uint32_be": 2,
    "uint32_le": 2,
    "int32_be": 2,
    "int32_le": 2,
    "float32_be": 2,
    "float32_le": 2,
    "float32_dcba": 2,
    "float32_badc": 2,
}

DTYPE_BYTE_ORDER: Dict[str, str] = {
    "uint16": "AB",
    "int16": "AB",
    "uint32_be": "ABCD",
    "uint32_le": "CDAB",
    "int32_be": "ABCD",
    "int32_le": "CDAB",
    "float32_be": "ABCD",
    "float32_le": "CDAB",
    "float32_dcba": "DCBA",
    "float32_badc": "BADC",
}


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def decode_registers(regs: List[int], dtype: str, scale: float = 1.0) -> float:
    """Decode raw 16-bit Modbus registers according to explicit signedness and byte/word order."""
    if not isinstance(dtype, str) or dtype not in DTYPE_REGS:
        raise ValueError(f"Unsupported dtype '{dtype}'. Allowed: {', '.join(sorted(DTYPE_REGS))}")
    if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not -1.7976931348623157e308 <= scale <= 1.7976931348623157e308 or scale == 0:
        raise ValueError("scale must be a finite non-zero number")
    expected = DTYPE_REGS[dtype]
    if any(type(word) is not int or not 0 <= word <= 65535 for word in regs):
        raise ValueError("Expected unsigned 16-bit register words")
    if len(regs) != expected:
        raise ValueError(f"dtype '{dtype}' requires {expected} register(s), got {len(regs)}")

    is_int_raw = True
    if dtype == "uint16":
        raw_int = regs[0] & 0xFFFF
        raw_val: float = float(raw_int)
    elif dtype == "int16":
        raw_int = struct.unpack(">h", struct.pack(">H", regs[0] & 0xFFFF))[0]
        raw_val = float(raw_int)
    else:
        hi, lo = regs[0] & 0xFFFF, regs[1] & 0xFFFF
        a, b = (hi >> 8) & 0xFF, hi & 0xFF
        c, d = (lo >> 8) & 0xFF, lo & 0xFF
        order = DTYPE_BYTE_ORDER[dtype]
        if order == "ABCD":
            raw_bytes = bytes([a, b, c, d])
        elif order == "CDAB":
            raw_bytes = bytes([c, d, a, b])
        elif order == "DCBA":
            raw_bytes = bytes([d, c, b, a])
        else:  # BADC
            raw_bytes = bytes([b, a, d, c])
        if dtype.startswith("uint32"):
            raw_int = struct.unpack(">I", raw_bytes)[0]
            raw_val = float(raw_int)
        elif dtype.startswith("int32"):
            raw_int = struct.unpack(">i", raw_bytes)[0]
            raw_val = float(raw_int)
        else:
            is_int_raw = False
            raw_int = 0
            raw_val = float(struct.unpack(">f", raw_bytes)[0])

    if not math.isfinite(raw_val):
        raise ValueError("Decoded register value is non-finite (NaN or Inf)")

    if is_int_raw:
        # Exact decimal scaling prevents IEEE-754 drift (2305 * 0.1 -> 230.5) without truncating tiny scales like 1e-7.
        scaled = float(Decimal(raw_int) * Decimal(str(scale)))
    else:
        # Binary32 converts exactly to Python float. Scale before formatting, including -1.
        scaled = raw_val * scale

    if scaled == 0 and raw_val != 0:
        raise ValueError("Scaled observation underflow")
    if not math.isfinite(scaled):
        raise ValueError("Scaled value is non-finite")
    return scaled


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
            raise EOFError(f"Connection closed after {len(buf)}/{n} bytes")
        buf.extend(chunk)
    return bytes(buf)


def read_modbus_tcp(
    host: str,
    *,
    port: int = 502,
    unit_id: Optional[int] = None,
    address: Optional[int] = None,
    function_code: int = 4,
    dtype: Optional[str] = None,
    scale: Optional[float] = None,
    unit: str = "",
    mapping_version: Optional[str] = None,
    timeout_s: float = 3.0,
) -> Dict[str, Any]:
    """Perform a single read-only Modbus TCP register query (FC 03 or FC 04) with strict header verification."""
    err_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    if not isinstance(host, str) or not host.strip():
        return {"ok": False, "simulation": False, "error": "invalid_host", "observed_at_iso": err_iso}
    if not _is_strict_int(port) or not (1 <= port <= 65535):
        return {"ok": False, "simulation": False, "error": "invalid_port", "observed_at_iso": err_iso}
    if not _is_strict_int(function_code) or function_code not in (3, 4):
        return {
            "ok": False,
            "simulation": False,
            "error": "read_only_function_code_required",
            "detail": "Only FC 3 (holding) and FC 4 (input) read registers are permitted.",
            "observed_at_iso": err_iso,
        }
    if not _is_strict_int(unit_id) or not ((0 <= unit_id <= 247) or unit_id == 255):
        return {
            "ok": False,
            "simulation": False,
            "error": "invalid_unit_id",
            "detail": "unit_id must be in [0..247] or 255 (0xFF direct Modbus TCP)",
            "observed_at_iso": err_iso,
        }
    if not _is_strict_int(address) or not (0 <= address <= 65535):
        return {
            "ok": False,
            "simulation": False,
            "error": "invalid_register_address",
            "detail": "0-based register address must be in [0, 65535]",
            "observed_at_iso": err_iso,
        }
    if not isinstance(dtype, str) or dtype not in DTYPE_REGS:
        return {
            "ok": False,
            "simulation": False,
            "error": "unsupported_dtype",
            "detail": f"Allowed dtypes: {', '.join(sorted(DTYPE_REGS))}",
            "observed_at_iso": err_iso,
        }
    if not isinstance(unit, str) or not unit.strip():
        return {
            "ok": False,
            "simulation": False,
            "error": "unit_required",
            "detail": "Explicit engineering unit (e.g. 'V', 'A', 'W', 'degC') is required by register contract.",
            "observed_at_iso": err_iso,
        }
    if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not -1.7976931348623157e308 <= scale <= 1.7976931348623157e308 or scale == 0:
        return {
            "ok": False,
            "simulation": False,
            "error": "invalid_scale",
            "detail": "scale must be a finite non-zero number",
            "observed_at_iso": err_iso,
        }
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or not (0.1 <= timeout_s <= 15.0):
        return {
            "ok": False,
            "simulation": False,
            "error": "invalid_timeout",
            "detail": "timeout_s must be in [0.1, 15.0]",
            "observed_at_iso": err_iso,
        }

    reg_count = DTYPE_REGS[dtype]
    if address + reg_count > 65536:
        return {
            "ok": False,
            "simulation": False,
            "error": "address_range_overflow",
            "observed_at_iso": err_iso,
        }

    if mapping_version is not None and (not isinstance(mapping_version, str) or not mapping_version.strip()):
        return {"ok": False, "simulation": False, "error": "invalid_mapping_version", "observed_at_iso": err_iso}
    deadline = time.monotonic() + timeout_s
    tx_id = secrets.randbelow(65535) + 1
    req_frame = struct.pack(">HHHBBHH", tx_id, 0, 6, unit_id, function_code, address, reg_count)
    t0 = time.monotonic()

    try:
        with socket.create_connection((host.strip(), port), timeout=timeout_s) as sock:
            sock.settimeout(_time_left(deadline))
            sock.sendall(req_frame)
            mbap = _recv_exact(sock, 7, deadline)
            rx_tx, rx_proto, rx_len, rx_unit = struct.unpack(">HHHB", mbap)
            if rx_proto != 0:
                return {"ok": False, "simulation": False, "error": "invalid_protocol_id", "protocol_id": rx_proto, "observed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
            if rx_tx != tx_id:
                return {"ok": False, "simulation": False, "error": "tx_id_mismatch", "expected_tx": tx_id, "received_tx": rx_tx, "observed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
            if rx_unit != unit_id:
                return {"ok": False, "simulation": False, "error": "wrong_station_id", "expected_unit_id": unit_id, "received_unit_id": rx_unit, "observed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
            if rx_len < 2 or rx_len > 254:
                return {"ok": False, "simulation": False, "error": "invalid_pdu_length", "length": rx_len, "observed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
            pdu = _recv_exact(sock, rx_len - 1, deadline)
            _time_left(deadline)
    except Exception as exc:
        return {
            "ok": False,
            "simulation": False,
            "error": "modbus_tcp_io_failed",
            "detail": str(exc),
            "host": host.strip(),
            "port": port,
            "unit_id": unit_id,
            "observed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }

    obs_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    mono_ns = time.monotonic_ns()
    rtt_ms = round((time.monotonic() - t0) * 1000.0, 2)

    rx_fc = pdu[0]
    if rx_fc == (function_code | 0x80):
        if len(pdu) != 2:
            return {"ok": False, "simulation": False, "error": "malformed_exception", "observed_at_iso": obs_iso}
        exc_code = pdu[1]
        return {
            "ok": False,
            "simulation": False,
            "error": "modbus_exception",
            "exception_code": exc_code,
            "exception_name": MODBUS_EXCEPTIONS.get(exc_code, "UNKNOWN_EXCEPTION"),
            "host": host.strip(),
            "port": port,
            "unit_id": unit_id,
            "address": address,
            "observed_at_iso": obs_iso,
        }
    if rx_fc != function_code:
        return {
            "ok": False,
            "simulation": False,
            "error": "unexpected_function_code",
            "expected_fc": function_code,
            "received_fc": rx_fc,
            "observed_at_iso": obs_iso,
        }
    expected_bytes = reg_count * 2
    if len(pdu) != 2 + expected_bytes or pdu[1] != expected_bytes:
        return {
            "ok": False,
            "simulation": False,
            "error": "truncated_or_malformed_pdu",
            "expected_bytes": expected_bytes,
            "received_pdu_len": len(pdu),
            "observed_at_iso": obs_iso,
        }

    raw_regs = list(struct.unpack(f">{reg_count}H", pdu[2:]))
    try:
        value = decode_registers(raw_regs, dtype=dtype, scale=scale)
    except ValueError as exc:
        return {
            "ok": False,
            "simulation": False,
            "error": "non_finite_or_invalid_decode",
            "detail": str(exc),
            "raw_registers": raw_regs,
            "observed_at_iso": obs_iso,
        }

    record = {
        "source": "modbus_tcp",
        "host": host.strip(),
        "port": port,
        "unit_id": unit_id,
        "function_code": function_code,
        "address": address,
        "dtype": dtype,
        "byte_order": DTYPE_BYTE_ORDER[dtype],
        "scale": scale,
        "unit": unit.strip(),
        "mapping_version": mapping_version,
        "raw_registers": raw_regs,
        "value": value,
        "rtt_ms": rtt_ms,
        "observed_at_iso": obs_iso,
        "monotonic_ns": mono_ns,
    }
    ev_hash = hashlib.sha256(json.dumps(record, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]
    return {
        "ok": True,
        "simulation": False,
        "evidence_id": f"ev_mb_{ev_hash}",
        "uncertainty": f"register_lsb_scale_{scale}",
        **record,
    }

"""Pure-stdlib read-only Modbus TCP client (FC 03 Holding / FC 04 Input Registers).

Enforces strict industrial invariants:
- Read-only by construction (no write function codes implemented).
- Explicit station ID (unit_id), 0-based register address, dtype/word order, scale, and physical unit.
- Rejects wrong station ID, transaction ID mismatch, Modbus exception codes, truncated PDUs, and NaN/Inf.
"""

from __future__ import annotations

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
}


def decode_registers(regs: List[int], dtype: str, scale: float = 1.0) -> float:
    """Decode raw 16-bit Modbus registers according to explicit signedness and word order."""
    if dtype not in DTYPE_REGS:
        raise ValueError(f"Unsupported dtype '{dtype}'. Allowed: {', '.join(sorted(DTYPE_REGS))}")
    if not math.isfinite(scale):
        raise ValueError("scale must be a finite number")
    expected = DTYPE_REGS[dtype]
    if len(regs) != expected:
        raise ValueError(f"dtype '{dtype}' requires {expected} register(s), got {len(regs)}")

    if dtype == "uint16":
        raw_val: float = float(regs[0] & 0xFFFF)
    elif dtype == "int16":
        raw_val = float(struct.unpack(">h", struct.pack(">H", regs[0] & 0xFFFF))[0])
    else:
        hi, lo = regs[0] & 0xFFFF, regs[1] & 0xFFFF
        # *_be = high word first (ABCD); *_le = low word first (CDAB, common on industrial meters)
        raw_bytes = struct.pack(">HH", hi, lo) if dtype.endswith("_be") else struct.pack(">HH", lo, hi)
        if dtype.startswith("uint32"):
            raw_val = float(struct.unpack(">I", raw_bytes)[0])
        elif dtype.startswith("int32"):
            raw_val = float(struct.unpack(">i", raw_bytes)[0])
        else:
            raw_val = float(struct.unpack(">f", raw_bytes)[0])

    if not math.isfinite(raw_val):
        raise ValueError("Decoded register value is non-finite (NaN or Inf)")
    scaled = raw_val * scale
    if not math.isfinite(scaled):
        raise ValueError("Scaled value is non-finite")
    return round(scaled, 6)


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError(f"Connection closed after {len(buf)}/{n} bytes")
        buf.extend(chunk)
    return bytes(buf)


def read_modbus_tcp(
    host: str,
    *,
    port: int = 502,
    unit_id: int = 1,
    address: int = 0,
    function_code: int = 4,
    dtype: str = "uint16",
    scale: float = 1.0,
    unit: str = "",
    mapping_version: Optional[str] = None,
    timeout_s: float = 3.0,
) -> Dict[str, Any]:
    """Perform a single read-only Modbus TCP register query (FC 03 or FC 04) with strict header verification."""
    obs_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    mono_ns = time.monotonic_ns()

    if function_code not in (3, 4):
        return {
            "ok": False,
            "simulation": False,
            "error": "read_only_function_code_required",
            "detail": "Only FC 3 (holding) and FC 4 (input) read registers are permitted.",
            "observed_at_iso": obs_iso,
        }
    if not (1 <= unit_id <= 247):
        return {
            "ok": False,
            "simulation": False,
            "error": "invalid_unit_id",
            "detail": "unit_id must be in [1, 247]",
            "observed_at_iso": obs_iso,
        }
    if not (0 <= address <= 65535):
        return {
            "ok": False,
            "simulation": False,
            "error": "invalid_register_address",
            "detail": "0-based register address must be in [0, 65535]",
            "observed_at_iso": obs_iso,
        }
    if dtype not in DTYPE_REGS:
        return {
            "ok": False,
            "simulation": False,
            "error": "unsupported_dtype",
            "detail": f"Allowed dtypes: {', '.join(sorted(DTYPE_REGS))}",
            "observed_at_iso": obs_iso,
        }
    if not unit or not unit.strip():
        return {
            "ok": False,
            "simulation": False,
            "error": "unit_required",
            "detail": "Explicit engineering unit (e.g. 'V', 'A', 'W', 'degC') is required by register contract.",
            "observed_at_iso": obs_iso,
        }
    if not math.isfinite(scale):
        return {
            "ok": False,
            "simulation": False,
            "error": "invalid_scale",
            "observed_at_iso": obs_iso,
        }

    reg_count = DTYPE_REGS[dtype]
    if address + reg_count > 65536:
        return {
            "ok": False,
            "simulation": False,
            "error": "address_range_overflow",
            "observed_at_iso": obs_iso,
        }

    tx_id = secrets.randbelow(65535) + 1
    req_frame = struct.pack(">HHHBBHH", tx_id, 0, 6, unit_id, function_code, address, reg_count)

    try:
        with socket.create_connection((host, port), timeout=timeout_s) as sock:
            sock.settimeout(timeout_s)
            sock.sendall(req_frame)
            mbap = _recv_exact(sock, 7)
            rx_tx, rx_proto, rx_len, rx_unit = struct.unpack(">HHHB", mbap)
            if rx_proto != 0:
                return {"ok": False, "simulation": False, "error": "invalid_protocol_id", "protocol_id": rx_proto, "observed_at_iso": obs_iso}
            if rx_tx != tx_id:
                return {"ok": False, "simulation": False, "error": "tx_id_mismatch", "expected_tx": tx_id, "received_tx": rx_tx, "observed_at_iso": obs_iso}
            if rx_unit != unit_id:
                return {"ok": False, "simulation": False, "error": "wrong_station_id", "expected_unit_id": unit_id, "received_unit_id": rx_unit, "observed_at_iso": obs_iso}
            if rx_len < 2 or rx_len > 255:
                return {"ok": False, "simulation": False, "error": "invalid_pdu_length", "length": rx_len, "observed_at_iso": obs_iso}
            pdu = _recv_exact(sock, rx_len - 1)
    except Exception as exc:
        return {
            "ok": False,
            "simulation": False,
            "error": "modbus_tcp_io_failed",
            "detail": str(exc),
            "host": host,
            "port": port,
            "unit_id": unit_id,
            "observed_at_iso": obs_iso,
        }

    rx_fc = pdu[0]
    if rx_fc == (function_code | 0x80):
        exc_code = pdu[1] if len(pdu) >= 2 else -1
        return {
            "ok": False,
            "simulation": False,
            "error": "modbus_exception",
            "exception_code": exc_code,
            "exception_name": MODBUS_EXCEPTIONS.get(exc_code, "UNKNOWN_EXCEPTION"),
            "host": host,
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
        "host": host,
        "port": port,
        "unit_id": unit_id,
        "function_code": function_code,
        "address": address,
        "dtype": dtype,
        "scale": scale,
        "unit": unit.strip(),
        "mapping_version": mapping_version,
        "raw_registers": raw_regs,
        "value": value,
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

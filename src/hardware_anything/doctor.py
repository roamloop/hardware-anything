"""hw doctor — Local software checks with optional hardware discovery."""

from __future__ import annotations

import importlib.util
import platform
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict

from . import __version__
from .discovery import scan_all
from .wrap import PRESETS


def run_doctor(*, discover: bool = False) -> Dict[str, Any]:
    """Inspect local OS/Python/tooling/WAL/MCP readiness without actuating hardware or capturing camera frames."""
    from .mcp_server import MCP_TOOLS
    py_ok = sys.version_info >= (3, 11)
    ffmpeg_path = shutil.which("ffmpeg")
    pmset_path = shutil.which("pmset")
    dns_sd_path = shutil.which("dns-sd")
    uvx_path = shutil.which("uvx")
    pyserial_ok = importlib.util.find_spec("serial") is not None

    wal_ok = False
    try:
        with tempfile.TemporaryDirectory(prefix="hw_doc_") as td:
            db = Path(td) / "wal_check.sqlite3"
            conn = sqlite3.connect(str(db))
            mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            conn.close()
            wal_ok = str(mode).lower() == "wal"
    except Exception:
        wal_ok = False

    real_count = None
    if discover:
        real_count = sum(not d["simulation"] for d in scan_all(include_sim=True))

    checks = {
        "python_3_11_plus": py_ok,
        "sqlite_wal_writable": wal_ok,
        "ffmpeg_available_for_hw_look": bool(ffmpeg_path),
        "pyserial_optional_extra": pyserial_ok,
        "uvx_available_for_mcp": bool(uvx_path),
        "host_power_tool": bool(pmset_path) if platform.system() == "Darwin" else Path("/sys/class/power_supply").exists(),
        "lan_mdns_tool": bool(dns_sd_path) if platform.system() == "Darwin" else bool(shutil.which("avahi-browse")),
    }
    return {
        "ok": py_ok and wal_ok,
        "version": __version__,
        "platform": f"{platform.system()} {platform.machine()}",
        "python": platform.python_version(),
        "checks": checks,
        "discovered_real_device_count": real_count,
        "mcp_status": "static_tool_count_only",
        "mcp_tools_count": len(MCP_TOOLS),
        "wrap_presets": sorted(PRESETS),
        "zero_hardware_quickstart": "hw look --sim-fault none",
    }

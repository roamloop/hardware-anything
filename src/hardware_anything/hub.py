"""Hardware-Hub driver scaffold generator & registry (`hw init-driver <name>`)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict

BUILTIN_REGISTRY = [
    {
        "id": "avfoundation-camera",
        "kind": "sensor.camera",
        "os": ["darwin"],
        "transport": "avfoundation",
        "status": "real_tested",
        "description": "macOS built-in & USB cameras with frame-hash liveness guard",
    },
    {
        "id": "v4l2-camera",
        "kind": "sensor.camera",
        "os": ["linux"],
        "transport": "v4l2",
        "status": "real_ready",
        "description": "Linux Video4Linux2 USB/CSI cameras",
    },
    {
        "id": "host-power",
        "kind": "sensor.power",
        "os": ["darwin"],
        "transport": "local",
        "status": "real_tested",
        "description": "Host AC/battery power telemetry",
    },
    {
        "id": "usb-serial-scpi-esp32",
        "kind": "bus.serial",
        "os": ["darwin", "linux"],
        "transport": "serial",
        "status": "real_ready",
        "description": "ESP32, Arduino, SCPI UART instruments + JSONL trace anomaly analyzer",
    },
    {
        "id": "feetech-sts3215-so101",
        "kind": "actuator.servo",
        "os": ["darwin", "linux"],
        "transport": "serial",
        "status": "protocol_verified",
        "description": "Feetech STS3215 / LeRobot SO-101 packet builder with single-step jump guard & torque-off E-stop",
    },
    {
        "id": "scpi-lxi-tcp",
        "kind": "instrument.scpi",
        "os": ["darwin", "linux", "windows"],
        "transport": "tcp",
        "status": "protocol_verified",
        "description": "Rigol / Keysight / Tektronix LXI/SCPI lab instruments over TCP 5025",
    },
    {
        "id": "modbus-tcp-meter",
        "kind": "sensor.modbus",
        "os": ["darwin", "linux", "windows"],
        "transport": "modbus-tcp",
        "status": "protocol_verified",
        "description": "Read-only Modbus TCP (FC03/FC04) industrial meters & sensors with strict unit_id, dtype, scale, and engineering unit validation",
    },
    {
        "id": "mqtt-311-telemetry",
        "kind": "sensor.mqtt",
        "os": ["darwin", "linux", "windows"],
        "transport": "mqtt-3.1.1",
        "status": "protocol_verified",
        "description": "Read-only exact-topic MQTT 3.1.1 telemetry reader forbidding wildcards (+/#) and rejecting stale retained messages by default",
    },
    {
        "id": "klipper-moonraker",
        "kind": "printer.3d",
        "os": ["darwin", "linux", "windows"],
        "transport": "http",
        "status": "protocol_verified",
        "description": "Klipper / Moonraker 3D printer telemetry",
    },
    {
        "id": "shelly-gen2-relay",
        "kind": "actuator.relay",
        "os": ["darwin", "linux", "windows"],
        "transport": "http",
        "status": "protocol_verified",
        "description": "Shelly Gen2+ smart relay telemetry",
    },
    {
        "id": "virtual-linear-rig",
        "kind": "actuator.virtual",
        "os": ["darwin", "linux", "windows"],
        "transport": "virtual",
        "status": "declared_simulation",
        "description": "Declared-simulation contact bench with active calibration, slip fault, and UNKNOWN_OUTCOME disconnect recovery",
    },
]

DRIVER_TEMPLATE = '''"""Hardware-Anything community driver scaffold: {slug}."""

from __future__ import annotations

import time
from typing import Any, Dict

from hardware_anything.drivers.base import GuardedDevice
from hardware_anything.protocol import ReceiptLedger, SafetyEnvelope


class {cls_name}(GuardedDevice):
    """Safety-enveloped driver for {slug}."""

    def __init__(self, ledger: ReceiptLedger, address: str, device_id: str = "custom:{slug}:0") -> None:
        super().__init__(
            device_id=device_id,
            envelope=SafetyEnvelope(max_force_n=2.0, max_duration_ms=1000),
            ledger=ledger,
        )
        self.address = address

    def describe(self) -> Dict[str, Any]:
        return {{
            "device_id": self.device_id,
            "driver": "{slug}",
            "address": self.address,
            "simulation": False,
            "estopped": self.estopped,
        }}

    def sense(self) -> Dict[str, Any]:
        return {{
            "device_id": self.device_id,
            "captured_ts_ms": int(time.time() * 1000),
            "status": "implement_real_sensor_read",
        }}
'''


def init_driver_scaffold(name: str, out_dir: Path) -> Dict[str, Any]:
    slug = re.sub(r"[^a-z0-9-]+", "-", name.strip().lower()).strip("-")
    if not slug:
        raise ValueError("Driver name must contain at least one alphanumeric character.")
    cls_name = "".join(part.capitalize() for part in slug.split("-")) + "Driver"
    target_dir = out_dir / f"driver-{slug}"
    target_dir.mkdir(parents=True, exist_ok=True)
    driver_py = target_dir / f"{slug.replace('-', '_')}.py"
    manifest_json = target_dir / "driver.json"
    driver_py.write_text(DRIVER_TEMPLATE.format(slug=slug, cls_name=cls_name), encoding="utf-8")
    manifest = {
        "id": slug,
        "class": cls_name,
        "protocol": "hardware-anything/0.2",
        "simulation": False,
        "safety_enforced_by": "endpoint_runtime",
    }
    manifest_json.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return {
        "created": True,
        "id": slug,
        "directory": str(target_dir),
        "files": [str(driver_py), str(manifest_json)],
    }

---
name: hardware-anything
description: Discover, verify freshness of, safely calibrate, and control real physical hardware (cameras, microphones, USB serial/ESP32/servos, power sensors, or virtual physics benches) via CLI, MCP, and OpenMHS endpoints with hard endpoint-enforced safety limits. Use when an AI agent needs to inspect or act in the physical world.
license: Apache-2.0
metadata:
  version: "0.1.0"
  openclaw:
    requires:
      bins:
        - python3
    os:
      - darwin
      - linux
---

# Hardware-Anything Skill

Use `hw` (or the `hardware-anything` MCP server) whenever a task requires observing or actuating real physical hardware.

## Workflow

1. **Discover first**: Run `hw scan --json` (or `hw_scan`) to inspect real local devices (`REAL`) versus declared simulation benches (`SIM`). Never assume a device exists or treat a simulator as real hardware.
2. **Verify sensor freshness before acting**: Never trust a camera or serial feed just because the device reports connected. Check timestamps, frame hashes, and `liveness_ok` (`may_actuate: true`).
3. **Calibrate before moving after remounting**: Run `hw calibrate --json` (or `hw_calibrate`) to discover physical contact offset, compliance, and mechanical slip via low-force micro-probes.
4. **Act idempotently within endpoint limits**: Always pass a deterministic `command_id` to `hw act` / `hw_act_move`. Safety envelopes (`max_force_n`, travel bounds, latching E-stop) are enforced by the device endpoint.
5. **Never blind-retry `UNKNOWN_OUTCOME`**: If a USB/Wi-Fi drop leaves a receipt in `UNKNOWN_OUTCOME`, read authoritative device sensors (`hw sense`) and reconcile before issuing new motion.
6. **Verify receipts**: Run `hw_verify_receipts` to confirm the SHA-256 receipt chain is intact.

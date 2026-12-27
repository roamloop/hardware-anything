---
name: hardware-anything
description: Discover, verify freshness of, safely calibrate, and control real physical hardware (cameras, microphones, USB serial/ESP32/servos, power sensors, or virtual physics benches) via CLI, MCP, and OpenMHS endpoints with hard endpoint-enforced safety limits. Use when an AI agent needs to inspect or act in the physical world.
license: Apache-2.0
metadata:
  version: "0.3.1"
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
2. **Verify sensor freshness before acting**: Run `hw look --device 0` (or `hw_look`) to capture consecutive frames and verify `liveness_ok: true` (catching frozen/replayed streams and covered/blackout cameras).
3. **Wrap any new device in 1 command**: Run `hw wrap --preset <scpi-psu|shelly-relay|klipper-printer|esp32-serial|sts3215-arm>`, `--spec <openapi-or-datasheet>`, `--http <url>`, or `--scpi <host:port>` with `--verify` to generate a standalone CLI with simulated transport (even with `--live`) + lean MCP manifest + OpenMHS descriptor + `SKILL.md`.
4. **Route physical queries (`hw ask-world`)**: Keep the local MRTR request, token and digest private. There is no external dispatch or digital signature. Only record caller-verified evidence on an approved request.
5. **Calibrate before moving after remounting**: Run `hw calibrate --json` (or `hw_calibrate`) to discover physical contact offset, compliance, and mechanical slip via low-force micro-probes.
6. **Act idempotently & never blind-retry `UNKNOWN_OUTCOME`**: Always pass `--command-id`. If transport drops mid-motion, reconcile authoritative sensors before retrying. Run `hw_verify_receipts` to audit the SHA-256 chain.

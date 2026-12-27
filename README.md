# Hardware-Anything (`hw`)

**English** · [简体中文](README.zh-CN.md) · [Releases](https://github.com/roamloop/hardware-anything/releases)

<p align="center">
  <img src="assets/hero.svg" alt="Hardware-Anything architecture" width="920">
</p>

**Today's hardware serves humans. Tomorrow's users will be agents.**

`Hardware-Anything` turns any physical device connected to your machine — cameras, microphones, USB serial boards (ESP32, Arduino, Feetech servos, SCPI lab gear), power sensors, or a built-in physics bench — into four clean agent interfaces from one runtime:

- **JSON CLI (`hw`)** — zero-bloat commands any coding agent can call from bash
- **Native MCP Server (`hw mcp`)** — plug straight into Claude Code, Codex, Cursor, and OpenClaw
- **OpenMHS JSON-RPC Endpoint (`hw mhs`)** — endpoint-enforced safety limits, latching E-stop, and SHA-256 chained receipts
- **AAIF Agent Skill (`skills/hardware-anything/SKILL.md`)** — works across 70+ skill-compatible agent harnesses

Zero external Python dependencies required (Python 3.11+ stdlib). Works in 10 seconds even without an external robot arm.

---

## Try it in 10 seconds

Install directly from GitHub in one command (Python 3.11+, zero external runtime dependencies):

```sh
pip install git+https://github.com/roamloop/hardware-anything.git
hw demo
```

Or run straight from a source checkout without installing:

```sh
git clone https://github.com/roamloop/hardware-anything.git
cd hardware-anything
PYTHONPATH=src python3 -B -m hardware_anything.cli demo
```

What you see immediately on your own machine:
1. **Real local device scan** — finds your built-in/USB cameras, microphones, USB serial ports, and host power sensor (`REAL`) alongside the declared virtual bench (`SIM`).
2. **Frozen stream guard** — catches a camera that still reports `connected: true` while repeating a stuck frame (`may_actuate: false`).
3. **Active physical self-calibration** — uses bounded low-force micro-probes to discover an unknown contact offset after remounting, then actuates reliably.
4. **Hard endpoint safety block** — rejects an out-of-envelope `12.0 N` request before touching the actuator.
5. **`UNKNOWN_OUTCOME` disconnect recovery** — writes intent to a SQLite WAL ledger before moving; if transport drops mid-command, blind retries are blocked until sensors reconcile real physical state.
6. **Offline SHA-256 receipt chain** — every physical action produces a hash-chained receipt you can audit offline.

---

## Core commands

```sh
# 1. Discover real hardware on macOS / Linux (+ declared simulator)
PYTHONPATH=src python3 -B -m hardware_anything.cli scan

# 2. Read real host power telemetry or capture a verified camera frame
PYTHONPATH=src python3 -B -m hardware_anything.cli sense sys:power:0
PYTHONPATH=src python3 -B -m hardware_anything.cli sense cam:avfoundation:0 --out /tmp/frame.jpg

# 3. Discover contact offset, compliance, and mechanical slip via low-force micro-probes
PYTHONPATH=src python3 -B -m hardware_anything.cli calibrate --offset-mm 14.0 --force 0.8

# 4. Run guarded actuation with an idempotency key (rejects unsafe force/travel)
PYTHONPATH=src python3 -B -m hardware_anything.cli act --target-mm 16.5 --force-n 2.0 --command-id press-001

# 5. Inspect a JSONL serial/ESP32 log for reboots, clock regressions, and telemetry dropouts
PYTHONPATH=src python3 -B -m hardware_anything.cli serial-log trace.jsonl

# 6. Start the native MCP stdio server (Claude Code / Codex / Cursor / OpenClaw)
PYTHONPATH=src python3 -B -m hardware_anything.cli mcp

# 7. Start the OpenMHS-aligned HTTP JSON-RPC 2.0 endpoint
PYTHONPATH=src python3 -B -m hardware_anything.cli mhs --port 7400

# 8. Launch the interactive local Hardware Workbench in your browser
PYTHONPATH=src python3 -B -m hardware_anything.cli ui --port 7410

# 9. Validate a Feetech STS3215 / LeRobot SO-101 move packet against jump limits
PYTHONPATH=src python3 -B -m hardware_anything.cli servo-packet --id 1 --present 2048 --target 2200

# 10. Query a real LAN SCPI/LXI instrument or Klipper/Shelly device (read-only)
PYTHONPATH=src python3 -B -m hardware_anything.cli scpi 192.168.1.50 --port 5025 --cmd "*IDN?"
PYTHONPATH=src python3 -B -m hardware_anything.cli lan shelly http://192.168.1.60

# 11. Run an OpenEnv-compatible stateful physical calibration & disconnect-recovery episode
PYTHONPATH=src python3 -B -m hardware_anything.cli openenv-demo --seed 7

# 12. Scan LAN mDNS devices (ESPHome, OctoPrint, LXI, IPP) & browse/scaffold Hardware-Hub drivers
PYTHONPATH=src python3 -B -m hardware_anything.cli scan --lan
PYTHONPATH=src python3 -B -m hardware_anything.cli hub
PYTHONPATH=src python3 -B -m hardware_anything.cli init-driver esp32-relay --out /tmp
```

---

## Connect to Claude Code, Codex, Cursor, or OpenClaw

Add to `.mcp.json`, `.cursor/mcp.json`, or your agent host config:

```json
{
  "mcpServers": {
    "hardware-anything": {
      "command": "python3",
      "args": ["-m", "hardware_anything.cli", "mcp"],
      "env": {
        "PYTHONPATH": "/ABSOLUTE/PATH/TO/hardware-anything/src"
      }
    }
  }
}
```

Or install cleanly with `pip`:

```sh
pip install -e .
hw demo
```

For live USB serial / ESP32 / SCPI probing (`hw serial-probe /dev/cu.usbserial-...`), install the optional serial extra:

```sh
pip install -e ".[serial]"
```

---

## Design principles

1. **The endpoint enforces safety, never the model.** Force, velocity, stroke, duration, and latching emergency stop live in `SafetyEnvelope` and `GuardedDevice`, outside LLM control.
2. **Simulation is always declared.** Real hardware is tagged `simulation: false`; virtual rigs are explicitly tagged `simulation: true`.
3. **Connected does not mean fresh.** Sensor streams are checked for clock regressions, max age, and frozen/replayed frame hashes before actuation is allowed.
4. **Never blind-retry physical side effects.** Every motion writes an `UNKNOWN_OUTCOME` intent to SQLite WAL first. If comms drop mid-motion, subsequent commands are blocked until physical sensors reconcile what actually happened.

---

## Run the test suite

```sh
PYTHONPATH=src python3 -B -m unittest discover -s tests -v
```

Licensed under [Apache-2.0](LICENSE).

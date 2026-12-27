<!-- mcp-name: io.github.roamloop/hardware-anything -->
# Hardware-Anything (`hw`)

**English** · [简体中文](README.zh-CN.md) · [PyPI](https://pypi.org/project/hardware-anything/) · [Releases](https://github.com/roamloop/hardware-anything/releases)

<p align="center">
  <img src="assets/hero.svg" alt="Hardware-Anything architecture" width="920">
</p>

**Today's hardware serves humans. Tomorrow's users will be agents.**

`Hardware-Anything` is the **CLI-Anything for the physical world**. It turns any device attached to your laptop, LAN, or lab bench — cameras, microphones, USB serial boards (ESP32, Arduino, Feetech STS3215/SO-101 servos), Klipper 3D printers, Shelly smart relays, SCPI/LXI instruments, or any OpenAPI/Markdown datasheet — into four clean agent surfaces from one zero-dependency runtime:

- **Hardware Driver Compiler (`hw wrap`)** — turn any OpenAPI spec, SCPI/Markdown datasheet, live LAN HTTP/SCPI probe, or hardware preset into a tested, safety-enveloped standalone CLI + lean MCP manifest + OpenMHS descriptor + `SKILL.md` in 1 second
- **Live Vision & Freshness Guard (`hw look`)** — capture consecutive frames and verify real pixel/byte change and luminance before actuation (catches frozen/replayed streams and covered lenses)
- **Physical Query Router (`hw ask-world`)** — answers from local wired hardware ($0) first, or emits a signed MRTR `world_request.v1` escalation envelope with Owner Approval and anti-"Ralph Loop" budget/retry caps
- **JSON CLI (`hw`) + Native MCP (`hw mcp`) + OpenMHS (`hw mhs`) + AAIF Skill** — shell-first zero token bloat, registered on PyPI and the Official MCP Registry (`io.github.roamloop/hardware-anything`)

Zero external Python dependencies required (Python 3.11+ stdlib). Works in 10 seconds even without an external robot arm.

---

## Try it in 10 seconds

Install from PyPI in one command (Python 3.11+, zero external runtime dependencies):

```sh
pip install hardware-anything
hw demo

# Compile a safety-wrapped CLI + MCP + OpenMHS + SKILL.md driver and run its generated tests:
hw wrap --preset scpi-psu --out /tmp/my-psu --verify

# Verify live camera freshness (or test deterministic fault modes without touching a webcam):
hw look --sim-fault frozen

# Route a physical-world question (wired hardware first at $0, or signed MRTR escalation):
hw ask-world "Check host AC power and battery level"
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

Install directly as an Agent Skill (works across Claude Code, Codex, Cursor, OpenClaw, Gemini CLI):

```sh
npx skills add roamloop/hardware-anything
```

Or add the RoamLoop Claude Code Plugin Marketplace:

```text
/plugin marketplace add roamloop/roamloop
/plugin install hardware-anything@roamloop
```

Or add the native MCP stdio server to `.mcp.json` / `.cursor/mcp.json`:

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

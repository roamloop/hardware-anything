<!-- mcp-name: io.github.roamloop/hardware-anything -->
# Hardware-Anything (`hw`)

**English** · [简体中文](https://github.com/roamloop/hardware-anything/blob/main/README.zh-CN.md) · [PyPI](https://pypi.org/project/hardware-anything/) · [Releases](https://github.com/roamloop/hardware-anything/releases)

<p align="center">
  <img src="https://raw.githubusercontent.com/roamloop/hardware-anything/main/assets/hero.svg" alt="Hardware-Anything architecture" width="920">
</p>

Test an agent's hardware decisions without connecting a device. Compile a simulated CLI from a preset, inspect its receipts and see how fresh, frozen and dark frames change the decision. Python 3.11+ with no required runtime dependencies.

## First run without devices

Use a new directory. The install needs PyPI access. The remaining commands use only synthetic inputs.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install hardware-anything
.venv/bin/hw wrap --preset scpi-psu --out out --verify
.venv/bin/python out/scpi-psu/scpi_psu_driver.py call identify
.venv/bin/hw look --sim-fault none
.venv/bin/hw look --sim-fault frozen || test "$?" = 1
```

Expect `tests_verified: true` and a `DRY_RUN` receipt for `*IDN?`. The fresh simulation exits 0. The frozen simulation exits 1 with `decision: hold` and `may_actuate: false`. This last exit is intentional. On Windows use `.venv\Scripts` in place of `.venv/bin`.

## What is live?

- **Wrap** generates a CLI, tests, manifests and a skill. The generated transport is simulated, including `--live`, which exercises confirmation checks. Use trusted inputs and a fresh output directory for `--verify`. The optional `wrap --http` and `wrap --scpi` discovery probes do contact the requested host.
- **Look** without a simulation flag requests camera access. The default capture directory is temporary. Use `--out-dir` only to retain images. Byte differences and brightness are heuristics. Never authorize motion from these flags alone.
- **Ask-world** scans local devices. Camera capture requires `--allow-camera`. The fallback writes a local request with a continuation token and SHA-256 digest. There is no network dispatch, payment or digital signature. Keep the token and database private. `--approve` records the caller's assertion at creation. SDK status `VERIFIED` records caller-attested evidence once per approved request. It provides no independent check of the measurement.
- **Demo** reads local device inventory and power status. Calibration, motion, disconnection recovery and the receipt chain run on a virtual bench. The stdio MCP server starts with `hardware-anything mcp`.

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

# 10. Query a real LAN SCPI/LXI instrument, Modbus TCP register, MQTT topic, or Klipper/Shelly device (read-only)
PYTHONPATH=src python3 -B -m hardware_anything.cli scpi 192.168.1.50 --port 5025 --cmd "*IDN?"
PYTHONPATH=src python3 -B -m hardware_anything.cli modbus 192.168.1.51 --unit-id 1 --address 100 --dtype float32_be --unit V
PYTHONPATH=src python3 -B -m hardware_anything.cli mqtt 192.168.1.52 lab/rack1/env --field sensor.temp_c --ts-field ts_ms --unit degC
PYTHONPATH=src python3 -B -m hardware_anything.cli lan shelly http://192.168.1.60

# 11. Run local environment & hardware readiness diagnostics (no actuation)
PYTHONPATH=src python3 -B -m hardware_anything.cli doctor

# 12. Run an OpenEnv-compatible stateful physical calibration & disconnect-recovery episode
PYTHONPATH=src python3 -B -m hardware_anything.cli openenv-demo --seed 7

# 13. Scan LAN mDNS devices (ESPHome, OctoPrint, LXI, IPP) & browse/scaffold Hardware-Hub drivers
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

Licensed under [Apache-2.0](https://github.com/roamloop/hardware-anything/blob/main/LICENSE).

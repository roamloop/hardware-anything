<!-- mcp-name: io.github.roamloop/hardware-anything -->
# Hardware-Anything (`hw`)

**English** · [简体中文](https://github.com/roamloop/hardware-anything/blob/main/README.zh-CN.md) · [PyPI](https://pypi.org/project/hardware-anything/) · [Glama MCP](https://glama.ai/mcp/servers/roamloop/hardware-anything) · [Releases](https://github.com/roamloop/hardware-anything/releases)

<p align="center">
  <img src="https://raw.githubusercontent.com/roamloop/hardware-anything/main/assets/hero.svg" alt="Hardware-Anything architecture" width="920">
</p>

Give Claude Code, Codex, Cursor, or OpenClaw direct access to real physical hardware in one command — local cameras, host power, USB serial/ESP32, LAN SCPI lab instruments, Modbus TCP meters/PLCs, MQTT 3.1.1 sensors, Klipper printers, Shelly relays, and guarded robotic actuators — over CLI, native MCP (11 tools), OpenMHS, and Agent Skills. Pure Python 3.11+, zero required runtime dependencies.

## 30-second quickstart

```sh
pip install hardware-anything
hw doctor
hw scan --json
```

No lab hardware attached right now? Run the zero-hardware compile & check flow in a clean directory:

```sh
hw wrap --preset scpi-psu --out /tmp/hw-psu --verify
python3 /tmp/hw-psu/scpi-psu/scpi_psu_driver.py call identify
hw look --sim-fault none
hw look --sim-fault frozen || test "$?" = 1
```

## Connect to real hardware

```sh
# Discover local cameras, mics, power sensors, USB serial, and LAN mDNS devices
hw scan --lan

# Read live industrial & lab instruments (read-only by construction)
hw scpi 192.168.1.50 --port 5025 --cmd "*IDN?"
hw modbus 192.168.1.51 --unit-id 1 --address 100 --dtype float32_be --scale 1 --unit V
hw mqtt 192.168.1.52 lab/rack1/env --field sensor.temp_c --ts-field ts_ms --unit degC
hw lan shelly http://192.168.1.60
hw lan moonraker http://192.168.1.61:7125

# Read host power or capture a freshness-checked camera look (local capture on demand)
hw sense sys:power:0
hw look --device 0

# Compile any device preset, OpenAPI/SCPI/Markdown datasheet, or live LAN endpoint
# into a standalone CLI + MCP tool schema + OpenMHS descriptor + SKILL.md
hw wrap --preset modbus-meter --out ./drivers --verify
hw wrap --spec ./device_datasheet.md --out ./drivers --verify
hw wrap --http http://192.168.1.60 --out ./drivers --verify
hw wrap --scpi 192.168.1.50:5025 --out ./drivers --verify

# Route a physical-world query to local hardware first ($0), with local MRTR escalation fallback
hw ask-world "check local battery power"
```

## Connect to Claude Code, Codex, Cursor, or OpenClaw

Install as an Agent Skill:

```sh
npx skills add roamloop/hardware-anything
```

Install from the RoamLoop Claude Code Plugin Marketplace:

```text
/plugin marketplace add roamloop/roamloop
/plugin install hardware-anything@roamloop
```

Or register the native MCP stdio server (`11` tools: `hw_scan`, `hw_sense`, `hw_look`, `hw_modbus_read`, `hw_mqtt_read`, `hw_calibrate`, `hw_act_move`, `hw_estop`, `hw_verify_receipts`, `hw_ask_world`, `hw_doctor` — inspect online via [Glama MCP Directory](https://glama.ai/mcp/servers/roamloop/hardware-anything)):

[![roamloop/hardware-anything MCP server](https://glama.ai/mcp/servers/roamloop/hardware-anything/badges/score.svg)](https://glama.ai/mcp/servers/roamloop/hardware-anything)
[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-roamloop-hardware-anything-5f67500f/badge.svg)](https://www.tensorblock.co/mcp/servers/github-roamloop-hardware-anything-5f67500f)


```json
{
  "mcpServers": {
    "hardware-anything": {
      "command": "hw",
      "args": ["mcp"]
    }
  }
}
```

Optional extras and additional tools:

```sh
pip install "hardware-anything[serial]"   # live USB serial / ESP32 probing
hw mhs --port 7400                        # OpenMHS 0.9 JSON-RPC 2.0 endpoint
hw ui --port 7410                         # local browser workbench
hw calibrate --offset-mm 14.0 --force 0.8 # active micro-probe calibration bench
hw openenv-demo --seed 7                  # OpenEnv physical calibration & recovery rollout
hw servo-packet --id 1 --present 2048 --target 2200
hw serial-log trace.jsonl
```

## Boundaries & reliability built in

- **Real vs simulated is always explicit**: live hardware returns `simulation: false`; generated `hw wrap` packages and virtual benches declare `simulation: true` (including generated `--live`, which exercises confirmation gates without sending real write traffic).
- **Industrial read-only contracts**: `hw scpi` enforces single-query `?` commands; `hw modbus` allows FC 03/04 only and checks station ID, transaction ID, byte order, and engineering unit; `hw mqtt` blocks `+`/`#` wildcards and skips retained packets by default. Supply a source timestamp (epoch seconds/milliseconds or ISO with offset). A reading needs both a matching SUBACK and a fresh message. The CLI and MCP request QoS 0. Use an explicitly approved local broker only. The driver does not negotiate TLS.
- **Freshness & crash recovery under the hood**: `hw look` checks consecutive frame differences and brightness before acting (default temp directory is cleaned up unless `--out-dir` is set; heuristics alone never authorize motion). `hw act` enforces endpoint force/stroke envelopes and writes `UNKNOWN_OUTCOME` to SQLite WAL so dropped links are reconciled before retrying.
- **Local-only `ask-world` fallback**: `hw ask-world` never dispatches over the network or charges funds; keep generated local MRTR tokens and SQLite files private.

## Test suite

```sh
PYTHONPATH=src python3 -B -m unittest discover -s tests -v
```

Licensed under [Apache-2.0](https://github.com/roamloop/hardware-anything/blob/main/LICENSE).

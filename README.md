<!-- mcp-name: io.github.roamloop/hardware-anything -->
# Hardware-Anything (`hw`)

**English** · [简体中文](https://github.com/roamloop/hardware-anything/blob/main/README.zh-CN.md) · [Live Meter Decoder](https://roamloop.github.io/meter/) · [PyPI](https://pypi.org/project/hardware-anything/) · [Glama MCP](https://glama.ai/mcp/servers/roamloop/hardware-anything) · [Releases](https://github.com/roamloop/hardware-anything/releases)

Give Claude Code, Codex, Cursor, or OpenClaw direct access to real physical hardware in one command — local cameras, host power, USB serial/ESP32, LAN SCPI lab instruments, Modbus TCP meters/PLCs, MQTT 3.1.1 sensors, Klipper printers, Shelly relays, and guarded robotic actuators — over CLI, native MCP (11 tools), OpenMHS, and Agent Skills. Pure Python 3.11+, zero required runtime dependencies.

[**Give an agent its next meter reading →**](https://roamloop.github.io/meter/)

The log says **229.80 V**. Nine minutes later the meter sends `43 66 19 9A`.
Read that frame in your browser, then copy the matching CLI or MCP parameters.

[![Replay a public Modbus trace, decode 230.10 V and inspect the MCP call](https://roamloop.github.io/meter/read.gif)](https://roamloop.github.io/meter/)

Have a trace? Paste a read request, its reply and the number on the display.
The decoder runs locally. A serial device needs a compatible gateway for the TCP command.

## 30-second quickstart

Can an agent press a virtual switch? Try these two runs with uvx and Python 3.11+. No camera, sensor or device scan.

```sh
uvx hardware-anything==0.4.0 openenv-demo --seed 7
uvx hardware-anything==0.4.0 openenv-demo --seed 2594
```

Check `state.observation`. At the same 10.53 mm contact point, the first motor travels 21.4 mm but the load moves just 2.14 mm. All five commands complete. The switch stays open. In the second run the load reaches 13.1 mm and `target_triggered` becomes true. The difference is drive slip.

To keep `hw` installed, run the following in a Python environment of your choice. Run `hw scan --json` separately if you want to enumerate local devices.

```sh
python3 -m pip install hardware-anything==0.4.0
hw doctor
```

No lab hardware attached right now? Run the zero-hardware compile & check flow in a clean directory:

```sh
hw wrap --preset scpi-psu --out /tmp/hw-psu --verify
python3 /tmp/hw-psu/scpi-psu/scpi_psu_driver.py call identify
hw look --sim-fault none
hw look --sim-fault frozen || test "$?" = 1
```

## Connect to real hardware

<p align="center">
  <img src="https://raw.githubusercontent.com/roamloop/hardware-anything/main/assets/hero.svg" alt="Hardware-Anything architecture" width="920">
</p>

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

**Start with a software check.** With uvx and Python 3.11+, run `uvx hardware-anything==0.4.0 doctor`. For standalone MCP clients, use `uvx hardware-anything==0.4.0 mcp` over stdio.

The Skill adds instructions. The Marketplace plugin launches `python3 -m hardware_anything.cli mcp`. Install the Python package into the interpreter your client launches, then check it in that environment. A separate uvx run does not install it there.

```sh
python3 -m hardware_anything.cli doctor
```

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

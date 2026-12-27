# Hardware-Anything (`hw`)
[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-roamloop-hardware-anything-5f67500f/badge.svg)](https://www.tensorblock.co/mcp/servers/github-roamloop-hardware-anything-5f67500f)


[English](README.md) · **简体中文** · [PyPI](https://pypi.org/project/hardware-anything/) · [Releases](https://github.com/roamloop/hardware-anything/releases)

一条命令把真实物理硬件接入 Claude Code、Codex、Cursor 或 OpenClaw——覆盖本机摄像头与电源、USB 串口 / ESP32、局域网 SCPI 仪器、Modbus TCP 仪表与 PLC、MQTT 3.1.1 传感器、Klipper 打印机、Shelly 继电器与受保护执行器，原生提供 CLI、MCP（11 个工具）、OpenMHS 与 Agent Skills。纯 Python 3.11+，零必需第三方运行时依赖。

## 30 秒快速上手

```sh
pip install hardware-anything
hw doctor
hw scan --json
```

手边暂时没有外接仪器？可在空目录直接体验零硬件编译与自检：

```sh
hw wrap --preset scpi-psu --out /tmp/hw-psu --verify
python3 /tmp/hw-psu/scpi-psu/scpi_psu_driver.py call identify
hw look --sim-fault none
hw look --sim-fault frozen || test "$?" = 1
```

## 连接真实物理硬件

```sh
# 扫描本机摄像头、麦克风、电源、USB 串口与局域网 mDNS 设备
hw scan --lan

# 只读查询真实实验室仪器与工业现场设备
hw scpi 192.168.1.50 --port 5025 --cmd "*IDN?"
hw modbus 192.168.1.51 --unit-id 1 --address 100 --dtype float32_be --scale 1 --unit V
hw mqtt 192.168.1.52 lab/rack1/env --field sensor.temp_c --ts-field ts_ms --unit degC
hw lan shelly http://192.168.1.60
hw lan moonraker http://192.168.1.61:7125

# 读取本机电源或按需抓拍鲜活度校验帧
hw sense sys:power:0
hw look --device 0

# 从内置预设、OpenAPI / SCPI / Markdown 手册或局域网实机一键编译 CLI + MCP + OpenMHS + SKILL.md
hw wrap --preset modbus-meter --out ./drivers --verify
hw wrap --spec ./device_datasheet.md --out ./drivers --verify
hw wrap --http http://192.168.1.60 --out ./drivers --verify
hw wrap --scpi 192.168.1.50:5025 --out ./drivers --verify

# 优先用本机硬件免费（$0）回答物理世界问题，未覆盖时生成本地 MRTR 升级请求
hw ask-world "check local battery power"
```

## 接入 Claude Code / Codex / Cursor / OpenClaw

安装为跨框架 Agent Skill：

```sh
npx skills add roamloop/hardware-anything
```

或配置原生 MCP stdio 服务（提供 `hw_scan`、`hw_sense`、`hw_look`、`hw_modbus_read`、`hw_mqtt_read`、`hw_calibrate`、`hw_act_move`、`hw_estop`、`hw_verify_receipts`、`hw_ask_world`、`hw_doctor` 共 11 个工具）：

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

扩展命令：

```sh
pip install "hardware-anything[serial]"   # 启用 USB 串口 / ESP32 实机探测
hw mhs --port 7400                        # 启动 OpenMHS 0.9 JSON-RPC 2.0 端点
hw ui --port 7410                         # 启动本机浏览器工作台
hw calibrate --offset-mm 14.0 --force 0.8 # 主动低力探针自标定仿真台
hw openenv-demo --seed 7                  # 运行 OpenEnv 物理标定与断连恢复幕
hw servo-packet --id 1 --present 2048 --target 2200
hw serial-log trace.jsonl
```

## 内置边界与可靠性

- **实机与仿真严格区分**：实机返回 `simulation: false`；`hw wrap` 生成包与虚拟测试台明确标注 `simulation: true`（生成驱动中的 `--live` 仅演练确认链路，不发真实写指令）。
- **工业协议只读契约**：`hw scpi` 仅允许单条 `?` 查询；`hw modbus` 仅支持 FC 03/04 并强制校验站号、事务号、字节序与物理单位；`hw mqtt` 禁用 `+`/`#` 通配符并默认跳过留存包。订阅确认与新鲜消息均到达才返回读数，时间戳用秒、毫秒或带时区的 ISO 时间。CLI 和 MCP 请求 QoS 0。仅连接获准使用的本地代理，驱动不协商 TLS。
- **底层鲜活度与断连恢复**：`hw look` 检查连续帧差异与亮度（默认临时目录自动清理，仅 `--out-dir` 留图；启发式指标不单独构成动作授权）；`hw act` 在端点强制力/行程包络并将 `UNKNOWN_OUTCOME` 写入 SQLite WAL，断连后须先核对传感器再重试。
- **本地 `ask-world` 回退**：不自动外发网络或扣款；本地生成的 MRTR 令牌与数据库需妥善保管。

## 运行测试

```sh
PYTHONPATH=src python3 -B -m unittest discover -s tests -v
```

开源协议：[Apache-2.0](LICENSE)。

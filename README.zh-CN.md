# Hardware-Anything (`hw`)

[English](README.md) · **简体中文** · [在线 Modbus 读表工具](https://roamloop.github.io/meter/index.html#zh) · [PyPI](https://pypi.org/project/hardware-anything/) · [Glama MCP](https://glama.ai/mcp/servers/roamloop/hardware-anything) · [Releases](https://github.com/roamloop/hardware-anything/releases)

一条命令把真实物理硬件接入 Claude Code、Codex、Cursor 或 OpenClaw——覆盖本机摄像头与电源、USB 串口 / ESP32、局域网 SCPI 仪器、Modbus TCP 仪表与 PLC、MQTT 3.1.1 传感器、Klipper 打印机、Shelly 继电器与受保护执行器，原生提供 CLI、MCP（11 个工具）、OpenMHS 与 Agent Skills。纯 Python 3.11+，零必需第三方运行时依赖。

[**输入一次已知电压，读懂下一帧 →**](https://roamloop.github.io/meter/index.html#zh)

第一条记录是 **229.80 V**。九分钟后，电表回了 `43 66 19 9A`。
点一次，读出电压，再把这条读法交给你的 Agent。

[![从公开记录解出 230.10 V，查看 MCP 参数](https://roamloop.github.io/meter/read.gif)](https://roamloop.github.io/meter/index.html#zh)

也可以贴自己的请求、响应和表显。数据只在本页处理。
生成的是 TCP 模板，串口电表需通过映射相同的网关使用。

## 30 秒快速上手

让 Agent 按一次虚拟开关。用 uvx 和 Python 3.11+ 跑下面两条命令，无需外设，也不扫描本机设备。

```sh
uvx hardware-anything==0.4.0 openenv-demo --seed 7
uvx hardware-anything==0.4.0 openenv-demo --seed 2594
```

看 `state.observation`。接触点都是 10.53 毫米。第一组五条命令都完成了，电机走了 21.4 毫米，打滑使负载只动了 2.14 毫米，开关没按到。第二组负载走到 13.1 毫米，`target_triggered` 变成 true。

要保留 `hw` 命令，在选定的 Python 环境执行以下安装和自检。想列出本机设备时再单独运行 `hw scan --json`。

```sh
python3 -m pip install hardware-anything==0.4.0
hw doctor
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

**先跑软件自检。** 有 uvx 和 Python 3.11+，可运行 `uvx hardware-anything==0.4.0 doctor`。独立 MCP 客户端通过 stdio 启动 `uvx hardware-anything==0.4.0 mcp`。

Skill 提供使用说明。市场插件会调用 `python3 -m hardware_anything.cli mcp`。请在客户端实际使用的 Python 环境中安装和自检。uvx 使用单独的环境。

```sh
python3 -m hardware_anything.cli doctor
```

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

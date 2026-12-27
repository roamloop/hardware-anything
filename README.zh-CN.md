# Hardware-Anything (`hw`)

[English](README.md) · **简体中文**

**今天的硬件是为人设计的，明天的第一用户将是 AI Agent。**

`Hardware-Anything` 是**物理世界的 CLI-Anything**。它用一套零外部依赖的 Python 3.11+ 标准库运行时，把连在你电脑、局域网或实验台上的任意物理设备——摄像头、麦克风、USB 串口板（ESP32 / Arduino / 飞特 STS3215 / SO-101 舵机）、Klipper 3D 打印机、Shelly 智能继电器、SCPI/LXI 实验仪器，甚至一份 OpenAPI / Markdown 协议文档——一键变成四种标准 Agent 接口：

- **通用硬件驱动编译器 (`hw wrap`)**：输入任意协议文档、实时局域网 HTTP/SCPI 探测或内置硬件模板，1 秒生成带端侧硬安全限幅、dry-run 保护、SQLite WAL 回执与自动化单测的独立 CLI + 精简 MCP + OpenMHS + `SKILL.md`
- **实机视觉活体守卫 (`hw look`)**：连续多帧校验画面新鲜度、帧差变化与黑屏/遮挡，拦截“在线但画面卡死”的假连接
- **现实世界查询路由 (`hw ask-world`)**：优先调本机/局域网真实硬件（\$0 零成本），无连线时自动签发带 MRTR 续传令牌、防死循环熔断与预算上限的 `world_request.v1` 委托单
- **JSON CLI (`hw`) + 原生 MCP (`hw mcp`) + OpenMHS (`hw mhs`) + AAIF Skill**：已上架 PyPI 与官方 MCP Registry（`io.github.roamloop/hardware-anything`）

仅需 Python 3.11+ 标准库，无需昂贵机械臂，10 秒即可在本机跑通。

---

## 10 秒上手

直接从 PyPI 一行安装（Python 3.11+，零外部运行时依赖）：

```sh
pip install hardware-anything
hw demo

# 1 秒编译任意硬件的安全 CLI + MCP + OpenMHS + SKILL.md 并自跑单测：
hw wrap --preset scpi-psu --out /tmp/my-psu --verify

# 连续帧活体检测（或无摄像头时的确定性故障演练）：
hw look --sim-fault frozen

# 物理世界查询路由（本机硬件 $0 优先，否则签发带熔断的外部委托单）：
hw ask-world "Check host AC power and battery level"
```

或免安装直接从源码运行：

```sh
git clone https://github.com/roamloop/hardware-anything.git
cd hardware-anything
PYTHONPATH=src python3 -B -m hardware_anything.cli demo
```

在本机立刻可以看到 6 项完整闭环：
1. **真实设备自动扫描**：自动识别本机真实摄像头、麦克风、USB 串口与电源传感器（标记 `REAL`），并与内置物理仿真台（标记 `SIM`）严格区分。
2. **断流/卡死画面拦截**：即使摄像头仍报 `connected: true`，只要连续吐出重复冻结帧或时钟回退，立即置为 `may_actuate: false`。
3. **换体主动微探自标定**：用受限低力微探自动找出未知接触偏移与刚度，并识别机械打滑，随后精准完成按压动作。
4. **端侧硬安全拒绝**：模型请求超限 `12.0 N` 推力时，在触碰执行器之前直接硬拦截。
5. **断连 `UNKNOWN_OUTCOME` 恢复**：动作前先写 SQLite WAL 意图日志；传输中途掉线时禁止盲目重发，必须先读取传感器状态完成对账。
6. **离线 SHA-256 链式回执校验**：每次物理执行生成防篡改哈希链，可离线逐笔核验。

---

## 常用命令

```sh
# 扫描本机真实硬件 + 内置仿真台
PYTHONPATH=src python3 -B -m hardware_anything.cli scan

# 读取本机真实电源状态 / 拍摄一帧实机图像
PYTHONPATH=src python3 -B -m hardware_anything.cli sense sys:power:0
PYTHONPATH=src python3 -B -m hardware_anything.cli sense cam:avfoundation:0 --out /tmp/frame.jpg

# 低力微探自标定（支持自定义偏移与打滑故障）
PYTHONPATH=src python3 -B -m hardware_anything.cli calibrate --offset-mm 14.0 --force 0.8

# 带幂等键的安全执行
PYTHONPATH=src python3 -B -m hardware_anything.cli act --target-mm 16.5 --force-n 2.0 --command-id press-001

# 诊断 ESP32 / 串口 JSONL 日志中的重启、时钟回退与采样丢帧
PYTHONPATH=src python3 -B -m hardware_anything.cli serial-log trace.jsonl

# 启动 MCP stdio 服务端（供 Claude Code / Codex / Cursor / OpenClaw 调用）
PYTHONPATH=src python3 -B -m hardware_anything.cli mcp

# 启动 OpenMHS 风格 HTTP JSON-RPC 2.0 端点
PYTHONPATH=src python3 -B -m hardware_anything.cli mhs --port 7400
```

---

## 运行测试

```sh
PYTHONPATH=src python3 -B -m unittest discover -s tests -v
```

开源协议：[Apache-2.0](LICENSE)。

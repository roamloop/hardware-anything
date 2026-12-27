# Hardware-Anything (`hw`)

[English](README.md) · **简体中文**

**今天的硬件是为人设计的，明天的第一用户将是 AI Agent。**

`Hardware-Anything` 用一套零外部依赖的运行时，把连在你电脑或边缘节点上的任何物理设备——摄像头、麦克风、USB 串口板（ESP32、Arduino、飞特舵机、SCPI 实验仪器）、电源传感器或内置物理仿真台——直接变成四种标准 Agent 接口：

- **JSON 命令行 (`hw`)**：零上下文膨胀，任何编程 Agent 都能直接从终端调用
- **原生 MCP 服务端 (`hw mcp`)**：直连 Claude Code、Codex、Cursor 与 OpenClaw
- **OpenMHS 风格 JSON-RPC 端点 (`hw mhs`)**：端侧硬安全限幅、锁存急停与 SHA-256 链式回执
- **AAIF Agent Skill (`skills/hardware-anything/SKILL.md`)**：直接接入支持 `SKILL.md` 的 70+ 主流 Agent 宿主

仅需 Python 3.11+ 标准库，无需昂贵机械臂，10 秒即可在本机跑通。

---

## 10 秒上手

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

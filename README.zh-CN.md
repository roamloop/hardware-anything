# Hardware-Anything (`hw`)

[English](README.md) · **简体中文**

用模拟设备验证智能体的判断。先生成台式电源的命令行工具并检查回执，再观察画面冻结时程序如何拦截。运行需要 Python 3.11 或更高版本，无必装的第三方运行时依赖。

## 无设备首跑

在新目录执行。安装需要访问 PyPI，其余命令只使用合成输入。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install hardware-anything
.venv/bin/hw wrap --preset scpi-psu --out out --verify
.venv/bin/python out/scpi-psu/scpi_psu_driver.py call identify
.venv/bin/hw look --sim-fault none
.venv/bin/hw look --sim-fault frozen || test "$?" = 1
```

预期看到 `tests_verified: true` 和 `*IDN?` 的 `DRY_RUN` 回执。正常模拟退出码为 0。冻结模拟预期退出码为 1，并返回 `decision: hold` 和 `may_actuate: false`。

## 能力边界

- **wrap** 生成 CLI、测试、清单和技能。生成的驱动仅模拟传输，`--live` 用于演练确认流程。用可信输入和新的输出目录运行 `--verify`。可选探测参数 `wrap --http` 和 `wrap --scpi` 会连接指定主机。
- **look** 省略模拟参数时请求摄像头访问权限。默认清理临时目录，要求留图时才用 `--out-dir`。亮度与字节变化只是线索，不能单独作为动作授权。
- **ask-world** 枚举本机设备。只有显式使用 `--allow-camera` 才可取帧。未覆盖的问题会生成带续传令牌和 SHA-256 摘要的本地请求，不会自动外发、付款或进行数字签名。请保护令牌和数据库。`--approve` 记录调用方在创建请求时声明的批准。每个获批请求只能登记一次外部凭据，SDK 的 `VERIFIED` 仅表示调用方已确认，程序无法鉴别测量真伪。
- **demo** 读取本机设备清单与电源状态，校准、运动、断连恢复和回执链均使用仿真台。用 `hardware-anything mcp` 启动标准输入输出 MCP 服务。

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

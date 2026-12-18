# Agent 接入

上位机提供两种接入方式，agent 做的设置会实时同步到网页界面：

1. **MCP 服务器**（推荐）：`mcp_server.py`，给 Claude Code / Codex / Cursor 等支持 MCP 的 agent 用。
2. **HTTP 接口**：`/api/agent/*`，给脚本或不支持 MCP 的 agent 用。

两种方式都要求上位机 `app.py` 正在运行。MCP 服务器只是把工具调用转成 HTTP 请求，不直接占用串口。

## MCP 服务器

只用 Python 标准库，不需要额外安装依赖。

**Claude Code**：项目根目录已带 `.mcp.json`，在项目目录里启动 `claude` 时会提示启用 `dmm7461a`。也可以手动注册：

```bash
claude mcp add dmm7461a -e DMM_URL=http://127.0.0.1:7461 -- python3 /home/yuki/project/controler_7461A/mcp_server.py
```

**其他客户端**（Cursor、Claude Desktop 等）的 `mcpServers` 配置：

```json
{
  "dmm7461a": {
    "command": "python3",
    "args": ["/home/yuki/project/controler_7461A/mcp_server.py"],
    "env": { "DMM_URL": "http://127.0.0.1:7461" }
  }
}
```

**Codex**（`~/.codex/config.toml`）：

```toml
[mcp_servers.dmm7461a]
command = "python3"
args = ["/home/yuki/project/controler_7461A/mcp_server.py"]
env = { DMM_URL = "http://127.0.0.1:7461" }
```

### 工具一览

| 工具 | 作用 |
|---|---|
| `dmm_status` | 在线状态、功能/量程/速率/触发、NULL、显示模式、报警、记录、最新读数、累计统计 |
| `dmm_options` | 可用的功能/量程/速率/触发代码；`include_advanced` 时附带高级设置项 |
| `dmm_read` | 最新读数；`fresh=true` 时等待一个新样本 |
| `dmm_measure` | 采集 `count` 个样本或 `seconds` 秒，返回 mean/std/min/max/pp/rms |
| `dmm_setup` | 设置 function/range/rate/trigger/display_mode/shunt_ohm；`settle` 秒后回读一次 |
| `dmm_history` | 最近一段时间的历史读数（抽稀到 `max_points`） |
| `dmm_set_limits` | 上下限报警 |
| `dmm_null` | NULL 相对测量：on / off / from_latest / set_const |
| `dmm_reset_stats` | 重置累计统计 |
| `dmm_log` | CSV 记录：start / stop / list |
| `dmm_log_read` | 读 CSV 记录文件的最后若干行 |
| `dmm_log_analyze` | 分析记录文件：概况、时间段统计、降采样曲线 |
| `dmm_panel_control` | `release` 完全释放控制给仪器面板 / `resume` 恢复控制 |
| `dmm_advanced_read` / `dmm_advanced_set` / `dmm_advanced_action` | 高级设置（积分时间、显示位数、自动调零、触发参数等） |
| `dmm_reconnect` | 强制重连仪器 |

agent 可以直接这样用：「把万用表切到四线电阻，等 1 秒，测 50 个点告诉我平均值和标准差」。

## HTTP 接口

所有接口都返回 JSON。出错时返回 `{"ok": false, "error": "...", "code": "..."}`，`code` 可能是 `offline`、`busy`、`timeout`、`local_mode`、`bad_value`、`bad_request`、`mode_conflict` 或 `no_data`。

### `GET /api/agent`

自描述清单：列出所有接口、可选参数值和注意事项。agent 第一次接入时先读这个。

### `GET /api/agent/status`

返回设备、设置、报警、记录状态、最新读数和累计统计。

### `GET /api/agent/reading?fresh=1&timeout=5`

返回最新读数。`fresh=1` 时等待一个新样本。

```json
{"ok": true, "reading": {"value": 0.0248, "unit": "V", "overload": false,
  "function": "DCV", "range": "AUTO", "rate": "PR3", "alarm": "off", "age_s": 0.03, "...": "..."}}
```

`value` 是显示值：分流电流模式下是电流（A）。过载时 `overload=true`，`value=null`。

### `POST /api/agent/setup`

只修改请求里给出的字段，顺序为显示模式 → 功能 → 量程 → 速率 → 触发。

```json
{"function": "RES4W", "range": "AUTO", "rate": "PR4", "settle": 1.0}
```

- `display_mode` 取 `voltage` 或 `current`。`current` 会强制切到 DCV，此时请求非 DCV 的 `function` 会返回 409。
- `shunt_ohm` 是分流电阻，范围 1e-6 到 1e6 Ω。
- `range` 可选值因功能而异：电压 R3–R7（100 mV–1000 V），电阻 R3–R9（100 Ω–100 MΩ），电流 R4–R8（1000 µA–3 A）。DCV Bch、二极管、通断为固定量程。`GET /api/meta` 的 `functions[].ranges` 列出每个功能的可选量程，传入不适用的量程会返回 400。
- `cont_threshold` 是通断阈值（1–1000 Ω 的整数），只能在 CONT 功能下设置。CONT 下的读数会带 `continuity`（是否导通）和 `cont_threshold`。
- `settle` 大于 0 时，等待该秒数后在 `reading` 里返回一个新读数。

### `POST /api/agent/measure`

采集新样本并返回统计。

```json
{"count": 50, "settle": 0.5, "include_samples": false}
```

- `count` 为 1 到 5000 个样本。也可以改用 `seconds`（0.05 到 120 秒）。两者都不给时，默认采 10 个样本。
- `timeout` 是最长等待时间。超时会返回已收到的样本，同时 `complete=false` 并带上 `warning`。
- 如果采集途中功能或单位发生变化，只统计变化后的样本。
- 返回内容包括 `summary`（n、n_ol、mean、std、min、max、pp、rms、unit）、`sample_rate_hz` 和 `last`；`include_samples=true` 时还会返回 `samples`。

### 其他接口

网页使用的接口同样可以调用：

- `/api/history`、`/api/limits`、`/api/stats/reset`
- `/api/log/start`、`/api/log/stop`、`/api/logs`、`/api/logs/<name>/download`
- `/api/advanced`、`/api/advanced/read`、`/api/advanced/set`、`/api/advanced/action`
- `/api/device/reconnect`
- `/api/stream`（SSE 实时推送）

### 记录分析

`GET /api/logs/<name>/analysis?unit=&start=&end=&max_points=2000`

- `start`、`end` 为 epoch 秒，可省略。文件含多个单位时用 `unit` 选择，默认取行数最多的单位。
- 返回 `meta`（行数、时长、单位、功能分段）、`stats`（该时间段的统计）和 `points`（降采样曲线，每点 `[t, min, max, mean, ol, alarm]`，降采样时保留每段的极值）。
- `GET /api/logs/<name>/download?start=&end=` 只导出该时间段的原始行。

### 完全释放控制

`POST /api/device/release` 把仪器完全交给面板：上位机不再发送任何命令和查询，只被动接收测量数据，记录、测量、统计照常可用。此时设置类接口返回 409 `local_mode`。`POST /api/device/resume` 恢复控制。释放状态会保存，服务重启后仍保持释放。

### curl 示例

```bash
curl -s localhost:7461/api/agent/setup -H 'Content-Type: application/json' \
     -d '{"function":"DCV","range":"AUTO","settle":0.5}'
curl -s localhost:7461/api/agent/measure -H 'Content-Type: application/json' -d '{"count":20}'
```

## 安全

这些接口**没有鉴权**。默认只监听 127.0.0.1，只有本机能访问。如果用 `HOST=0.0.0.0` 开放到局域网，同一网络里的任何人都能控制仪器，包括复位仪器（`rst`）。

## 调试中心接口（示波器 / 信号源 / 逻辑分析仪 / 联合测量）

调试中心的其它仪器目前只提供 HTTP 接口（MCP 工具仍只覆盖万用表）。所有接口返回 JSON，
失败时为 `{"ok": false, "error": "...", "code": "..."}`；仪器被联合测量占用时返回 409。

| 接口 | 说明 |
| --- | --- |
| `GET /api/center/devices` | 所有仪器状态（含万用表）与当前联合测量状态 |
| `POST /api/center/devices/<id>/config` | 连接设置：`{"type": "lan"|"usb"|"sim", "host", "port", "usb_path", "autoconnect"}` |
| `POST /api/center/devices/<id>/connect` · `/disconnect` | 连接 / 断开（id：`scope`、`awg`、`logic`；`dmm` 只支持 connect=重连） |
| `POST /api/center/devices/<id>/scpi` | `{"command": ":TIMebase:SCALe?"}`，含 `?` 时返回 `reply` |
| `GET /api/center/stream` | SSE 事件流：`devices`、`device`、`scope_settings`、`awg_settings`、`logic_capture`、`joint_*` |
| `GET /api/scope/settings[?refresh=1]` · `POST /api/scope/settings` | 读 / 改示波器设置，如 `{"channels": {"1": {"scale": 0.5}}, "timebase": {"scale": 1e-3}}` |
| `POST /api/scope/action` | `{"name": "run"|"stop"|"single"|"auto"|"normal"|"force"|"autoset"}` |
| `GET /api/scope/waveform?channels=1,2&points=2000` | 波形（`t0`、`dt`、`values`）与软件测量值 |
| `GET /api/scope/screenshot` | PNG 截图 |
| `GET /api/awg/settings` · `POST /api/awg/channel/<1|2>` | 读 / 改信号源，如 `{"func": "SIN", "freq": 1000, "amp": 2, "output": true}` |
| `POST /api/awg/sweep` · `/api/awg/burst` · `/api/awg/action` | 扫频、脉冲串、`align`/`trigger`/`all_off`/`local` |
| `POST /api/logic/capture` · `GET /api/logic/capture` · `POST /api/logic/decode` | 逻辑分析仪采集、读取窗口、协议解码 |
| `POST /api/joint/start` | `{"type": "bode"|"sweep"|"monitor", "params": {...}}` |
| `GET /api/joint/state` · `POST /api/joint/stop` · `GET /api/joint/files` | 任务状态（含全部数据点）、停止、历史结果 |

### CAN 分析仪（`can`）

| 接口 | 说明 |
| --- | --- |
| `GET /api/can/scan` | 扫描 CANable / SocketCAN 设备，按自动识别的优先级排序（`kind`：`slcan`、`socketcan`、`hint`） |
| `POST /api/can/use` | 使用某个设备并连接：`{"kind": "slcan", "path": "/dev/ttyACM0"}`、`{"kind": "socketcan", "iface": "can0"}`、`{"kind": "auto"}` 或 `{"kind": "sim"}` |
| `GET /api/can/status` | 设备状态、统计（帧数、帧率、总线负载、控制器状态）、能力（可选比特率、是否支持 FD）、周期发送与记录状态 |
| `POST /api/can/bus` | `{"bitrate": 500000, "fd": true, "data_bitrate": 2000000, "listen_only": false}`，重新打开接口 |
| `POST /api/can/send` | `{"id": "123", "data": "11 22 33", "ext": false, "rtr": false, "dlc": 8, "fd": false, "brs": false, "repeat": 1}`，或 `{"frame": "123#112233"}` |
| `GET /api/can/frames?since=<seq>&limit=5000` | 最近的帧，每帧 `[seq, t, dir, id, flags, dlc, data_hex, note]`；flags：1 扩展、2 远程、4 FD、8 BRS、16 ESI、32 错误帧 |
| `GET /api/can/ids` | 按 ID 汇总：次数、平均周期、最新数据、各字节最近变化时刻 |
| `POST /api/can/periodic` | 周期发送：`{"action": "add", "id": "100", "data": "01 02", "period_ms": 100, "counter": 0}`；`update`（`pid`、`enabled`、`period_ms`、`data`）、`remove`（`pid`）、`clear` |
| `POST /api/can/record/start` · `/stop` · `GET /api/can/logs` | 记录为 candump `-l` 格式（`data/can/`） |
| `GET /api/can/logs/<name>/download` · `POST /api/can/logs/<name>/delete` | 下载 / 删除记录 |
| `POST /api/can/replay/start` · `/stop` | `{"name": "can_….log", "loop": false, "speed": 1, "dir": ""}`，`dir` 为 `R` 或 `T` 时只回放接收帧或只回放发送帧 |
| `GET /api/can/export.csv` · `POST /api/can/clear` | 导出 / 清空内存中的帧 |

SSE 事件：`can_frames`（每 0.15 s 推送一批新帧，每批最多 400 帧，超出的计入 `dropped`）、`can_stats`（每 0.5 s 一次）、`can_cleared`。
终端接口 `POST /api/center/devices/can/scpi` 接受 `123#1122` 这样的帧；slcan 设备还接受原始命令，例如 `V`。

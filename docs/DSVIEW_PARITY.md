# 逻辑分析仪：与 DSView 功能对照

目标：DSView（DreamSourceLab 官方软件，逻辑分析仪模式）里有的功能，本软件都要有，只能多不能少。
DSView 的示波器（DSCope）专属功能——FFT、数学运算、李萨如、校准——不适用于 DSLogic Plus，不在此列。

状态：✅ 已实现　⚠ 已实现但需接上实物确认

## 1. 设备与采集

| DSView 功能 | 状态 | 说明 |
|---|---|---|
| 设备列表、热插拔切换、演示设备 | ✅ | 连接设置里列出扫描到的所有设备（含演示设备）供选择 |
| 运行模式：缓冲 / 流 | ✅ | |
| 运行模式：测试模式 | ✅ | 按设备列出；所用 DSView 版本只保留「内部测试」（外部测试、回环测试已被 DSView 删除） |
| 通道模式（100 MHz×16 / 200 MHz×8 / 400 MHz×4，流模式各档） | ✅ | |
| 采样率、采样深度 | ✅ | 深度列表按设备上限给出（流模式可到更大深度） |
| 阈值电压 | ✅ | |
| 毛刺滤波（无 / 1T） | ⚠ | 设备声明支持时出现；演示设备不提供，需接 DSLogic Plus 确认 |
| RLE 硬件压缩 | ⚠ | 同上 |
| 时钟：内部 / 外部，外部时钟边沿 | ⚠ | 同上 |
| 缓冲模式提前停止：停止 / 上传已采数据 | ⚠ | 同上 |
| 通道启用、全部启用、全部禁用 | ✅ | |
| 采集方式：单次 | ✅ | |
| 采集方式：重复（间隔可设） | ✅ | |
| 采集方式：循环（流模式滚动） | ✅ | |
| 立即采集（忽略触发） | ✅ | |
| 采集进度、等待触发 / 已触发状态、中途停止 | ✅ | |
| 中止后保留已采数据（Used abort data） | ✅ | |

## 2. 触发

| DSView 功能 | 状态 | 说明 |
|---|---|---|
| 简单触发：每通道 X / 0 / 1 / R / F / C，多通道组合 | ✅ | |
| 触发位置 | ✅ | |
| 高级触发：多级（最多 16 级），每级两组条件，与/或、取反、计数、连续 | ✅ | 语义与 DSView triggerdock 相同 |
| 串行触发：起始 / 停止 / 时钟标志、数据通道、位数、数据值 | ✅⚠ | DSLogic 上与 DSView 编码一致；软件触发（模拟器/导入数据）的位序按高位在前，未与硬件对比 |
| 清除触发 | ✅ | |
| 模拟器 / sigrok / 导入文件也能用触发 | ✅ | 软件触发（在采到的数据上找触发点） |

## 3. 显示

| DSView 功能 | 状态 | 说明 |
|---|---|---|
| 缩放 / 平移 / 全部显示 | ✅ | |
| 时间 / 采样点刻度切换 | ✅ | |
| 多光标：添加、删除、拖动、编号 | ✅ | 原来只有 A/B 两个 |
| 触发位置标记、跳到触发点 | ✅ | |
| 通道改名 | ✅ | |
| 通道颜色 | ✅ | |
| 通道拖动排序、隐藏 | ✅ | |
| 通道分组（总线，按十六/十/二进制显示数值） | ✅ | |
| 深 / 浅主题 | ✅ | |
| 字号、触发位置居中、流模式自动滚动到最新 | ✅ | 显示选项 |

## 4. 测量

| DSView 功能 | 状态 | 说明 |
|---|---|---|
| 鼠标悬停测量：脉宽、周期、频率、占空比 | ✅ | |
| 光标距离（任意两光标，时间 / 采样点） | ✅ | |
| 两光标间边沿计数（上升 / 下降 / 全部，每通道） | ✅ | |
| 通道统计（频率 / 占空比 / 边沿 / 脉宽） | ✅ | 比 DSView 多 |

## 5. 搜索

| DSView 功能 | 状态 | 说明 |
|---|---|---|
| 按通道 X / 0 / 1 / R / F / C 模式搜索，上一个 / 下一个 | ✅ | 在服务器端对整段数据搜索 |

## 6. 协议解码

| DSView 功能 | 状态 | 说明 |
|---|---|---|
| 全部 DSView 解码器、叠加解码、解码选项 | ✅ | 150 个 + 3 个内置 |
| 选项名称中文翻译 | ✅ | 用 DSView 自带的中文翻译 |
| 解码区间（两光标之间） | ✅ | |
| 注释行显示 / 隐藏 | ✅ | |
| 协议列表查看器、搜索 | ✅ | |
| 协议结果导出 | ✅ | CSV，另加 TXT |

## 7. 文件

| DSView 功能 | 状态 | 说明 |
|---|---|---|
| 打开 / 保存会话（.dsl） | ✅ | 与 DSView 互通 |
| 导出 CSV / VCD / sigrok(.sr) / gnuplot | ✅ | |
| 导入 CSV / VCD / .sr | ✅ | 另加 .dsl |
| 保存 / 加载 / 恢复默认配置（设备设置 + 解码器） | ✅ | |
| 截图 | ✅ | 导出波形 PNG |

## 8. 快捷键（与 DSView 相同）

S 开始/停止，I 立即采集，T 触发面板，D 协议解码，M 测量，R 搜索，O 设备选项，
PageUp/PageDown 翻页，←/→ 平移，↑/↓ 缩放。　🔧

## 9. 比 DSView 多的

网页访问（局域网内任意电脑）、与万用表/示波器/信号源联合测量、示波器同样可用全部解码器、
通道统计、导入 sigrok/VCD/CSV、HTTP 接口。

---

## 接口（以代码为准）

设备 / 采集 / 触发（`api_logic.py`）
- `settings.trigger`：`{mode: none|simple|advanced|serial, position, simple: {"<通道>": "X|0|1|R|F|C"},
  advanced: {stages, list: [{value0, value1, logic: and|or, inv0, inv1, count0, count1, contiguous}]},
  serial: {start, stop, clock: {"<通道>": 条件}, data_channel, bits(≤16), value}}`；兼容旧的 `{type, channel}`。
- `settings.capture_mode`：single | repeat | loop；`repeat_interval`；`instant`。
- `device_options`：samplerate、samples、op_mode、ch_mode、vth、filter、rle（开关）、clock_type、clock_edge、buffer_option（设备声明支持时才有）。
- `POST /api/logic/capture {"async": true}`；`GET /api/logic/capture/status`；`POST /api/logic/capture/stop {"keep": true}`；
  事件 `logic_state`、`logic_capture`。
- 解码区间：每个解码器栈写成 `{layers, start, end}`（采样点）。

查询 / 文件（`api_logic_query.py`，通道号均为硬件编号 Dn）
- `GET /api/logic/pulse?ch=&sample=`、`GET /api/logic/edges?start=&end=`、`GET /api/logic/search?pattern=&from=&dir=`
- `GET /api/logic/export?format=csv|vcd|sr|dsl|gnuplot&start=&end=`；`POST /api/logic/import` 与 `POST /api/logic/import_dsl` 支持 .dsl
- `GET/POST /api/logic/profile`、`POST /api/logic/profile/default`（命名配置，保存在 data/logic_profiles/）
- `GET /api/logic/decoders_zh`（DSView 自带中文翻译）

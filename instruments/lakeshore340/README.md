# Lake Shore Model 340

Hardware validation (2026-11-05): the operator confirmed a completed
temperature-control test on the connected Lake Shore 340. This covers the
tested configuration, not all loop or sensor combinations.

Version `0.2.2.dev1` supports OpenLab Control 0.20.6+, adds on-demand sensor
curve query/switching via **Instrument Setup**, and keeps a numeric
`old reading` available while treating unused invalid inputs as unavailable.

This System Instrument controls a Lake Shore Model 340 through a PyVISA
GPIB resource. It reads both A/B temperatures freshly for status and
measurement requests. The core controller value, target and stability follow
the configured primary loop; target and ramp writes are sent once to both
enabled loops.

The driver only verifies loop input, kelvin units and the physical loop-enable
state during `open()`. It does not change CSET, PID, heater range, output mode
or power-up settings.

The Model 340 `old reading` status alone retains its numeric value; the manual
documents that status on every other reading for some thermally compensated
sensors. Other input-status flags are fatal only when that reading belongs to an
enabled controller whose role is `sample_temp` or `field`. Other displayed
readings are returned as unavailable, so an unused or out-of-range auxiliary
sensor does not disconnect the whole physical instance. `hold()` remains
stricter: every active control-loop input must have a usable reading before any
setpoint is written.

Install this folder as `system_instruments/lakeshore340`, then select the GPIB
resource in Instrument Scanner. The template defines one `control` panel, plus
`temperatures`, `loop_1`, and `loop_2` readout grids. They all share one physical
instance and one GPIB session. The final preview can enable/disable and globally
reorder these fixed panels; it cannot create extra panels.

The single controller can use `temp_a` or `temp_b` as its reading. Scanner also
collects `loop1_input`, `loop2_input`, `loop2_enabled`, and `visa_timeout_ms`
from the manifest defaults. `visa_timeout_ms` is limited to 1–9999 ms and must
be shorter than the core's instrument-operation timeout (30 s since
OpenLab Control v0.20.4.dev4). The
chosen controller reading must belong to exactly one enabled physical control
loop.

`loop2_enabled = false` prevents Loop 2 queries and writes. Disabling only the
`loop_2` readout panel hides that panel but does not change physical control
behavior. Neither setting sends a CSET command. Confirm all safety limits and
stability values in the scanner preview for the actual cryostat before saving.

For kelvin control, manual and SEQ setpoints accept up to four decimal places
below 10 K and three at or above 10 K. Ramp rates accept one decimal place
(0.1 K/min resolution). This follows sections 6.10–6.11 of the
[Model 340 user manual](https://www.lakeshore.com/docs/default-source/product-downloads/340_manual.pdf).
Use a matching OpenLab Control build that supports the controller precision
fields in this manifest; the already-published v0.20.5 build does not.
OpenLab rejects excess digits before writing; it does not round user-entered
setpoints or ramps. Hold Current uses the nearest supported setpoint.


<!-- sequence-guide:start -->
<a id="sequence-guide"></a>
## 运行总图与指令分图

总图先定位 A—D 阶段，分图按当前代码列出指令、读回条件、等待和异常去向。图中的参数来自现场配置或本次 Apply；长指令换行只为排版，垂直距离不表示真实耗时。

![运行总图](docs/sequence-overview.svg)

| 入口 | 分图 | 重点 |
| --- | --- | --- |
| A | [只读连接](#sequence-a) | 确认身份、回路输入与 kelvin 配置 |
| B | [轮询与即时读数](#sequence-b) | 状态快照与测量读取走不同查询链 |
| C | [设温与 Hold](#sequence-c) | 所有活动回路的写入顺序与即时保持 |
| D | [故障与关闭](#sequence-d) | 通信恢复由框架管理，关闭不改实验目标 |

### 时间与连接边界

| 类型 | 当前值或来源 | 检查含义 |
| --- | --- | --- |
| I/O 超时 | visa_timeout_ms，默认 1000 ms | 必须小于核心 operation_timeout_seconds。 |
| 轮询 / 判稳 | 核心 poll / control_poll 配置 | 状态采样间隔与判稳窗口由框架调度，不是驱动中的 sleep。 |
| 设置间隔 | 无额外固定 sleep | RAMP / SETP 是顺序写入，本驱动 set_target 不附加写后查询。 |

同一 Model 340 的多面板、A/B 输入与两个控制回路共用一进程一会话。默认两回路启用；禁用 Loop 2 时不查询或写入其控制状态。SEQ Stop、完成和关闭连接不会自动发送 Set/Hold 或切断加热输出。

除明确标出的等待外，不假定驱动存在统一命令间隔；未增加 sleep 不表示 I/O 耗时为零。

<a id="sequence-a"></a>
### A：只读连接

![A：只读连接](docs/sequence-a.svg)

确认身份、回路输入与 kelvin 配置。

- **A01 · open**：身份不符立即关闭，不发送温控写命令。
- **A02 · 每个活动回路**：这里只读现有设置，不擅自启用回路或修改单位。

<a id="sequence-b"></a>
### B：轮询与即时读数

![B：轮询与即时读数](docs/sequence-b.svg)

状态快照与测量读取走不同查询链。

- **B01 · 温度与输入状态**：所需角色输入故障为 SafetyViolation；非必需输入可为 None；旧读数标志按代码单独处理。
- **B02 · 完整状态剩余字段**：测量专用读取只取需要的温度与输入状态，不把旧辅助字段混入本次即时结果。

<a id="sequence-c"></a>
### C：设温与 Hold

![C：设温与 Hold](docs/sequence-c.svg)

所有活动回路的写入顺序与即时保持。

- **C01 · set_target**：先发所有速率，再发所有目标；驱动没有在本函数中逐条读回，随后轮询提供状态。
- **C02 · hold**：不用缓存或猜测的零值；健康回路先保持，再报告故障输入的 SafetyViolation。
- **C03 · 操作者曲线设置（可选）**：由设置面板显式操作触发，不属于普通 open 或后台轮询。

<a id="sequence-d"></a>
### D：故障与关闭

![D：故障与关闭](docs/sequence-d.svg)

通信恢复由框架管理，关闭不改实验目标。

- **D01 · 错误分类**：重连不能掩盖协议或安全错误；同一端口操作仍经核心串行队列。
- **D02 · close**：不发送 SETP、RAMP、Hold 或加热关闭命令；硬件保持自己的控制状态。

### 代码与离线核对

协议与流程来源：[backend.py](backend.py)、[instrument.toml](instrument.toml)。

对应测试：[test_lakeshore340.py](../../tests/test_lakeshore340.py)。现有断言示例：

- `test_hold_holds_healthy_loops_before_raising_input_status_safety_error`

2026-12-02，以本仓库 `main` 的 `02d17f5` 和配套核心 `9748c93` 核对；device 仓库全套离线测试 **62 项通过**。这是全仓库的代码/假通讯验证结果，不是本型号的实机认证，也不是每条现场指令已验证的承诺。

<!-- sequence-guide:end -->

## Sensor Calibration Curves (Instrument Setup)

Open **Instrument → Instrument Setup…** (or right-click any Lake Shore 340 panel)
to view and switch Input A / Input B sensor curves on demand without polling
curves during normal monitoring. The setup dialog queries `CRVHDR?` and
`INCRV? A/B` when opened or refreshed, writes changed assignments via `INCRV`,
and confirms each channel with an `INCRV?` readback while the SEQ is idle.

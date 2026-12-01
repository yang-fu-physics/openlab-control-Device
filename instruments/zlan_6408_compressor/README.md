# ZLAN Compressor I/O

Hardware validation (2026-11-05): the operator confirmed a completed
compressor-control test on the installed hardware. This does not establish
coverage for both controller models or every relay sequence.

This System Instrument controls either a four-output ZLAN 6408I or an eight-output
ZLAN 6842 over Modbus TCP. Add DI and DO channels to the same **Status Conditions**
list in the scanner. The status is On only when every selected bit is 1,
Off if any bit is 0, and blank when the list is empty. A failed read is never
reported as Off. Socket failures trigger communication recovery; invalid Modbus
responses are reported directly as `ZLAN_INVALID_RESPONSE` without reconnecting. The condition
is used for display and logging, never as an interlock or a condition on a write.
DO readback alone does not indicate that the compressor is running.
For the four-channel model, choose only channels 1–4. The driver rejects
out-of-range conditions before contacting the instrument.

ZLAN does not participate in generic VISA or TCP resource discovery. Its
`instrument.toml` declares `host`, `port`, I/O timeout, and Modbus unit ID as
instrument-specific fields. Instrument Scanner presents them on the ZLAN page and
writes them into the generated instance configuration. Select the physical
output count, then add/reorder the two independent step lists. Use DO1 in both
lists for a four-output unit wired to DO1. For an eight-output unit wired to
DO7 and DO8, an example configuration is:

```toml
host = "192.168.1.20"
port = 502
io_timeout_seconds = 0.5
unit_id = 1
output_count = "8"
on_channels = ["DO7", "DO8"]
off_channels = ["DO8", "DO7"]
step_delay_seconds = 0.3
status_conditions = ["DI1", "DO7"]
```

The ZLAN network module must be configured for Modbus TCP. The manual's standard
server port is 502. `unit_id` is the Modbus station address and defaults to 1. Before
use, turn off unsolicited reports and verify that writes return their echo.
Check that no device-side hold timer or DI-to-DO mapping can override these actions.
The fixed delay is applied between steps, never after the last step. If a write
cannot be confirmed due to a socket failure, its connection is closed and the failed write is not retried
or rolled back. For `compressor_on`, execution stops immediately after the first
unconfirmed step so later startup relays are not energized when a prerequisite step
failed. For `compressor_off`, remaining shutdown steps continue on a fresh
connection as best effort, and any unconfirmed steps are reported as an error. A sequence whose
I/O timeouts and delays do not fit the framework's operation budget is rejected
before connecting with `INSTRUMENT_IO_TIMEOUT_TOO_HIGH`. Reduce the I/O timeout
or step delay shown in the error; do not treat this as a network failure.
An invalid Modbus write response stops the command and reports the protocol error
directly, preserving the connection and never replaying the write.

Scanning, connecting, polling and closing OpenLab Control never write DOs.
This driver works with the existing core v0.20.4.dev3 (or newer below v0.21).
Copy the `zlan_6408_compressor/` folder into `system_instruments/`. If upgrading
from the two-list version, select the desired status conditions again and save
with the existing scanner. Validate the configured order
without the compressor load connected before using it on the equipment.

<!-- sequence-guide:start -->
<a id="sequence-guide"></a>
## 运行总图与指令分图

总图先定位 A—D 阶段，分图按当前代码列出指令、读回条件、等待和异常去向。图中的参数来自现场配置或本次 Apply；长指令换行只为排版，垂直距离不表示真实耗时。

![运行总图](docs/sequence-overview.svg)

| 入口 | 分图 | 重点 |
| --- | --- | --- |
| A | [TCP 连接与首读](#sequence-a) | 地址、帧格式和初始状态验证 |
| B | [状态轮询](#sequence-b) | 按配置依次读取 DI / DO 条件 |
| C | [启动与停止步骤](#sequence-c) | 按明确的通道列表依次执行 |
| D | [故障与关闭](#sequence-d) | 丢弃迟到回包，关闭连接不改变继电器 |

### 时间与连接边界

| 类型 | 当前值或来源 | 检查含义 |
| --- | --- | --- |
| 配置等待 | step_delay_seconds，默认 0.0 s | 只在第二个及后续继电器步骤之前等待。 |
| I/O 上限 | io_timeout_seconds，默认 0.5 s | 一次请求有单调时钟 deadline，分段接收不能各自重新获得完整时限。 |
| 操作预算 | (2N−1)×I/O + (N−1)×delay | 启动/停止步数按较长列表计；启动前即校验，混合 DI/DO 轮询还需覆盖两次读取。 |

本驱动以 Modbus TCP 功能码 0x01 读 DI 和 DO，不能照搬常见的 0x02 读 DI。写回显确认请求被接受，不代表继电器外接设备已经完成物理动作；配置的状态条件才决定 On/Off 显示。

除明确标出的等待外，不假定驱动存在统一命令间隔；未增加 sleep 不表示 I/O 耗时为零。

<a id="sequence-a"></a>
### A：TCP 连接与首读

![A：TCP 连接与首读](docs/sequence-a.svg)

地址、帧格式和初始状态验证。

- **A01 · open**：open 只读，不自动执行 compressor_on 或 compressor_off。
- **A02 · 每次 Modbus 事务**：不把分包当作完整回包，不接受旧事务或错误地址的回包。

<a id="sequence-b"></a>
### B：状态轮询

![B：状态轮询](docs/sequence-b.svg)

按配置依次读取 DI / DO 条件。

- **B01 · 读取位状态**：两类条件同时存在时先读 DI，再读 DO，所有所选条件 AND 后决定状态。
- **B02 · 未配置条件或读失败**：即使另一组条件已 false，也不能用 false 掩盖当前组读失败。

<a id="sequence-c"></a>
### C：启动与停止步骤

![C：启动与停止步骤](docs/sequence-c.svg)

按明确的通道列表依次执行。

- **C01 · 通道写入**：写入不会在本函数里自动增加 DI/DO 物理状态轮询；写后状态由后续 B 读取。
- **C02 · 启动失败与停止失败不同**：协议错误直接终止；停止继续尝试其余关闭步骤，不声称失败步骤已经关闭。

<a id="sequence-d"></a>
### D：故障与关闭

![D：故障与关闭](docs/sequence-d.svg)

丢弃迟到回包，关闭连接不改变继电器。

- **D01 · 通信 / 协议失败**：迟到回包不能被下一次事务接受；重新连接不是补发当前命令。
- **D02 · close / 应用退出**：应用退出或 SEQ Stop 本身不等于停止压缩机；需要显式关闭指令或已注册事件响应。

### 代码与离线核对

协议与流程来源：[backend.py](backend.py)、[zlan_6408.py](zlan_6408.py)、[instrument.toml](instrument.toml)。

对应测试：[test_zlan_6408_compressor.py](../../tests/test_zlan_6408_compressor.py)。现有断言示例：

- `test_unconfigured_status_checks_connection_without_showing_on_or_off`
- `test_actions_run_in_configured_order_with_delay_between_steps`
- `test_closed_socket_is_a_communication_error`

2026-12-02，以本仓库 `main` 的 `02d17f5` 和配套核心 `9748c93` 核对；device 仓库全套离线测试 **62 项通过**。这是全仓库的代码/假通讯验证结果，不是本型号的实机认证，也不是每条现场指令已验证的承诺。

<!-- sequence-guide:end -->

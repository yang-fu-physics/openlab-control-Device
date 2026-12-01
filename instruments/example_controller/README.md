# System Controller 教学骨架

本目录是系统仪表教学骨架；真实通讯尚未实现，不能连接真机。

<!-- sequence-guide:start -->
<a id="sequence-guide"></a>
## 运行总图与指令分图

总图先定位 A—D 阶段，分图按当前代码列出指令、读回条件、等待和异常去向。图中的参数来自现场配置或本次 Apply；长指令换行只为排版，垂直距离不表示真实耗时。

![运行总图](docs/sequence-overview.svg)

| 入口 | 分图 | 重点 |
| --- | --- | --- |
| A | [连接入口](#sequence-a) | 明确拒绝未实现的真实硬件连接 |
| B | [读取接口](#sequence-b) | 当前没有可用的实际读数实现 |
| C | [控制接口](#sequence-c) | 尚未实现的控制入口 |
| D | [错误与资源接口](#sequence-d) | 只说明实际可达的状态 |

### 时间与连接边界

| 类型 | 当前值或来源 | 检查含义 |
| --- | --- | --- |
| 实际等待 / I/O | 尚未实现 | 没有可据此检查的真实仪表命令、间隔或硬件超时；不能把代码注释当成已执行操作。 |

这是开发骨架，不是已经实现的驱动。open() 明确抛出 DRIVER_NOT_IMPLEMENTED；后续轮询和控制在当前实现的正常启动链上不可达。图中只标注真实的拒绝路径和待实现接口，不虚构协议。

除明确标出的等待外，不假定驱动存在统一命令间隔；未增加 sleep 不表示 I/O 耗时为零。

<a id="sequence-a"></a>
### A：连接入口

![A：连接入口](docs/sequence-a.svg)

明确拒绝未实现的真实硬件连接。

- **A01 · 构造与 open**：没有建立 transport，不发送 *IDN? 或其他物理指令。

<a id="sequence-b"></a>
### B：读取接口

![B：读取接口](docs/sequence-b.svg)

当前没有可用的实际读数实现。

- **B01 · read_status**：不能把占位值作为测量成功，也不能把“建议读取”画成真实查询。

<a id="sequence-c"></a>
### C：控制接口

![C：控制接口](docs/sequence-c.svg)

尚未实现的控制入口。

- **C01 · 当前接口**：开发者必须依据真实手册实现，再补指令、读回和故障测试。

<a id="sequence-d"></a>
### D：错误与资源接口

![D：错误与资源接口](docs/sequence-d.svg)

只说明实际可达的状态。

- **D01 · close**：当前没有已打开的真实句柄；不宣称已经完成硬件输出收尾。

### 代码与离线核对

协议与流程来源：[backend.py](backend.py)、[instrument.toml](instrument.toml)。

对应测试：[test_repository_layout.py](../../tests/test_repository_layout.py)。现有断言示例：

- `test_every_instrument_has_manifest_and_backend`
- `test_every_manifest_uses_named_api_v4_templates`

2026-12-02，以本仓库 `main` 的 `02d17f5` 和配套核心 `9748c93` 核对；device 仓库全套离线测试 **62 项通过**。这是全仓库的代码/假通讯验证结果，不是本型号的实机认证，也不是每条现场指令已验证的承诺。

教学骨架测试只覆盖清单/目录等已有契约；没有可执行的真实仪表协议验证。

<!-- sequence-guide:end -->

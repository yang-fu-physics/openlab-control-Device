# Quantum Design MultiVu 系统仪表

开发版，已在 Windows 做离线测试，未接实机。支持传统 PPMS（Model 6000）和 MPMS 3（SVSM）。不适用于 MPMS XL、DynaCool 或 MultiPyVu Server。

| 面板 | 角色 | 单位和速率 | PPMS | MPMS 3 |
| --- | --- | --- | --- | --- |
| temperature | sample_temp | K、K/min | 读、设、保持 | 读、设、保持 |
| field | field | Oe、Oe/min | 读、设、保持 | 读、设、保持 |
| angle | none | deg、deg/min | 水平转角读、设、保持 | 必须禁用 |

## 接入

1. 在运行 OpenLab Control 的 Windows Python 环境执行 `python -m pip install "pythonnet>=3,<4"`，使用 .NET Framework 和厂商提供的可信 `QDInstrument.dll`。已核对 DLL 1.0.6.28368 的接口。仓库不分发厂商文件。打包版若未带 pythonnet，请使用源码环境。
2. 在仪器电脑启动对应的 MultiVu。远程模式下再启动同权限的 `QDInstrument_Server.exe`，仅向受信任的控制主机开放对应端口。使用同机 OLE 时取消 `remote`。
3. 复制整个目录到 `system_instruments/quantum_design`。在 Instrument Scanner 中每台物理仪器添加一个实例，设置平台、DLL 绝对路径、远程 IP 和端口（默认 11000）。选择与 MultiVu 一致的平台。温度和磁场可独立启用。MPMS 3 选 MultiVu 温度和 Driven，在扫描器中关闭 angle。
4. 按现场磁体、电源、探头和电机规格核对各面板的上下限、默认速率、最大速率、稳定判据和接近方式。清单数值仅为起始配置。温度和磁场使用框架现有 Set/Scan，转角用独立面板手动设定或 Hold，当前 SEQ 没有角度扫描角色。若要在每条测量记录内保留磁场及角度，请在 general.toml 的 logging 下设置 `compact_measurement_data = false`。精简记录只保留样品温度和测量模块列，建议配合[框架 #29](https://github.com/yang-fu-physics/openlab-control/pull/29)。
5. 连接后先比较 MultiVu、控制器与各面板的实时值和单位，再按实验室规程验证各轴。打开连接不会修改目标、温度计配置、零点或电机索引。Hold 使用本次实读值和面板默认速率，磁场 Hold 使用 NoOvershoot。软件不能替代本机联锁和急停。

## PPMS 转角探头温度

安装转角探头时先按其序列号、接线及校准文件配置 Model 6000 的 UserTemp，确认用户温度计已参与控制。即使暂时不动电机也要选对温度来源。

- 普通样品使用 `MultiVu`。同时启用温度和转角时驱动拒绝此默认选项，因为普通 GetTemperature 可能报告底座温度。
- `PPMS probe item` 通过 GetPPMSItem 读取现场配置中已校准为 K 的探头数据项。把 `probe_item` 设为实际数据项的位编号，不能填位掩码、电桥通道号或原始电阻。温控状态仍由 GetTemperature 提供。轮询、测量、设温前检查和 Hold 都读取同一探头，探头无效报错，不回退到底座读数。
- `PPMS verified $ALT_TEMP` 仅在已按厂商要求配置 CFG 且实测 GetTemperature 与 UserTemp 一致时使用。驱动无法从这一路数值判断传感器来源。更换探头或修改 CFG 后须重新核对。

## PPMS 转角

在 MultiVu 中先确认角度单位为度、零点与行程正确。驱动通过 MOVECFG? 取每计数对应的角度，用 $MOVE? 的当前计数和目标计数计算位置及运动状态。只发送 MOVE 到指定位置，不执行回零或重定义位置。

Model 6000 使用离散减速码。按实际电机配置填写 `motor_rates`，每项写成 `度每分钟:减速码`，多项用英文逗号分隔。将 MultiVu 的度每秒乘 60 再填，减速码取 0 至 14。必须包含面板默认速率，未映射的速度会被拒绝。不同电机的换算表不能混用。面板上显示的转速来自本会话发出的命令。

## 回读与连接

PPMS 与 MPMS 3 的温度和磁场目标、速率由[框架 #30](https://github.com/yang-fu-physics/openlab-control/pull/30)按通道记录。请先更新至包含该改动的框架。首次设定前目标留空，Wait For 对未设目标的通道只执行延时。设定或 Hold 成功后，记录在本次程序运行内跨 SEQ 和自动重连保留，关闭程序后清空。磁场速率仅在写入 QD 时换算为 Oe/s。

实际温度、磁场读数和稳定状态仍由 MultiVu 提供。框架不查询温度或磁场设定值，无法发现其他客户端改写目标，也不会在重连时自动重发设定。请避免多处同时控制。PPMS 转角仍使用电机位置和目标计数核对。

设备状态故障、完整但非法的回读和写入结果不一致均单独报错。通信中断由框架处理，写入中断标记为结果未知。不要盲目重新操作，先在 MultiVu 确认现场状态。

## 参考

- [QD 应用说明 1070-210，第 5–7 页](https://qdusa.com/siteDocs/appNotes/1070-210.pdf)介绍了平台选择、探头 CFG 和 PPMS 的底层接口。
- [QD 水平转角手册](https://www.nanophys.kth.se/nanolab/ppms/4307-004%20Dynacool%20Digital%20User%20Manual%20Set/15%201384-100%20Rev%20C0%20Horizontal%20Rotator%20Option%20User%27s%20Manual.pdf)第 2 章及附录 A 说明了探头接线和运动控制。
- [QD MultiPyVu 3.8.1](https://pypi.org/project/MultiPyVu/3.8.1/) 的 CommandRotator 用于核对 Model 6000 转角回包格式，运行时无需安装此包。

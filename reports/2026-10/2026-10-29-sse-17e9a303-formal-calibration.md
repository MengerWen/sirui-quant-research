# 沪市 601 日正式定参运行

本任务使用已发布的 `17e9a30313398c4799b308644e207b0b60343889`，于北京时间 2026-10-29 23:57:07 在 wenjie 启动。范围为 2024-01-02 至 2026-06-30 的 601 个交易日、逐日点时点沪市普通 A 股池。先完成全期核参数采集与冻结，再运行结构参数和 F40 四阶段，最后签收两个运行包。任务止于参数交付。

## 代码、配置与验收来源

业务入口为原版 `scripts/run_sse_public340_calibration.py --formal-run`。未指定日期子集、测速模式或工程六核。日级六日在途、16 核共享账本、原始内存总预算 16 GiB、解析单线程、账户 SQL 并发 3；F40 四阶段均六日在途，买卖侧共享借核，准备表关闭字典编码。批量输入身份开启，页负载目标 1.0，结构归约 16 worker，配对沿用该版 Python 路径。

版本与配置依据为 [原版完整性能验收](2026-10-27-sse-h2-h3-speed-gate.md) 及 [SH7 原始签收](2026-10-29-wenjie-preformal-cleanup-evidence/selected17-sh7-anchor.json)。完整三日、日周期与 F40 周期分别有 18、36、72 项逐位比较；SH7 覆盖全 2,296 股五核、独立订单支持，以及七只重股的进程数和逆序检查。相同路径已有验收，本次直接复用，不重跑测速。

原版全期外推为 12.609719 小时，是历史外推，不能当作此次实际工期。启动身份 `ebaeabbbbff1bc1e8bc5eca537e2631965b7e132f6edd5be94f29f0a59df0efa`，正式身份的 `timing_only=false`；原始凭证见 [启动证据](2026-10-29-sse-17e9a303-formal-calibration-evidence/startup.json)。

## 直接复用的公共能力

| 入口 | 本次用途 |
| --- | --- |
| `Calibration.references / run / iter_days` | 核对 601 日日历、逐日股票池与科学身份；先核后结构，按已签收断点恢复 |
| `load_memory_day / QueryPlan.for_research` | 单日分页取数、公共 SQL 额度、原始 L2 只驻留内存 |
| `DayPipeline / ResourceLedger / SharedByteBudget` | 六日在途与统一 CPU、内存准入 |
| `Calibration.capacity / incremental_capacity` | 启动及日级容量检查、五日空间外推 |
| `Calibration.publish / ObjectPublication` | 签名收据、持久发布和完整回读 |
| `run_guarded.py` | 16 核、100 GiB、swap 0、交易窗口冻结及无进展保护 |

没有修改业务源码。为固定用户指定的历史版本，使用独立 detached worktree；规范 main 检出及其他任务目录保留。该临时检出在计算结束和恢复材料签收前仍有运行依赖。

## 运行位置与容量

- 运行源码：`/tmp/wenjie-sse-formal-17e9a303-20261029-01a1885a`。
- 持久结果：`/home/wenjie/hdd-store/outputs/sirui/sse-public340-calibration-20261029-17e9a303-01a1885a`。
- 控制与日志：`/home/wenjie/.local/state/sirui/sse-public340-calibration-20261029-17e9a303-01a1885a`。
- 热暂存：`/tmp/wenjie-sse-public340-calibration-20261029-17e9a303-01a1885a`。
- 计算 scope：`guard-sse-formal17-01a1885a-c494d526.scope`。

启动时账户后台摘要为 169,054,572,307 字节；该摘要未及时反映此前清理，按较保守的原值计量。核阶段包络 5 GB、结构阶段 320 GB，另留 8 GB 辅助和 64 GB 故障余量。程序准入峰值为 566,054,690,559 字节，低于硬上限 644,245,094,400 字节。系统盘可用配额 3,721,236,480 字节，满足至少 1 GiB 余量及控制写入预算。启动前没有其他研究计算任务。

持久保留冻结参数、运行包、必要支持与签收/恢复凭证；原始 L2 不落盘。按完整单日和阶段检查实际空间；支持材料在归约、验收和恢复义务结束后复核保留，最迟于 2026-11-01 复查。工作树、热暂存和控制数据在运行引用结束前保护，不将其视为可删缓存。

## 运行状态与监控方式

23:58:08 的现场记录确认 scope 活动、CPU 上限 16 核、内存上限 100 GiB、swap 0；内存峰值约 2.73 GiB，OOM 计数为零。启动身份、账户 SQL 额度及容量准入已发布并回读，当前处于初始化阶段，尚未报告连续日签收稳定。

监控在本会话的活动执行中进行，稳定后间隔 30 分钟；不创建 heartbeat、cron 或其他定时监控任务。服务器交易日 08:50 冻结、09:35 解冻保护保持启用。后续检查记录阶段/日期进度、CPU 与内存、错误、存储和冻结状态。

本地选版与 GitHub 发布已经核对；服务器独立检出精确匹配目标 SHA，业务已经启动。规范 main 保留在其既有 `f70803d2`，不将报告提交或其他会话的 main 变化视为运行版本升级。当前主会话运行记录为 `gpt-6.1-sol / xhigh`，没有子代理或辅助模型调用。

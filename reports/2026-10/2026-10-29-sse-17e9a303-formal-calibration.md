# 沪市 601 日正式定参运行

本任务已于北京时间 2026-10-31 03:18:22 完成，以已发布的 `17e9a30313398c4799b308644e207b0b60343889` 为科学计算基线。2024-01-02 至 2026-06-30 的 601 个交易日全部签收，覆盖 1,370,521 个股票日；六核参数、八组结构参数和 F40 四个全期阶段均通过正式验收。任务止于参数交付。最终收尾执行版本为 `9d0ce34670362b28454d26d5db68a18424768f5b`，只调整恢复流程与资源预留，科学源码及协调器科学 AST 继续与基线相同。

交付文件为 [runtime_parameters.json](2026-10-29-sse-17e9a303-formal-calibration-evidence/runtime_parameters.json)，1,626,530 字节，SHA-256 为 `36a3f59383eaabe00e088cc4eca9d50b7bc30ca1c1cbe1a29ff34d873b1dffb9`；内含冻结核包、结构包及源文件引用。[独立最终验收](2026-10-29-sse-17e9a303-formal-calibration-evidence/final-acceptance.json)已通过官方 `validate_sse_runtime` 和源包回读校验，30 个月 D9 全部通过，D8 的全期 P75 为第 451/601 日、2024-10-29，601 份匹配日收据的原生 HEAD 均存在且属主正确。未使用工程核，正式完成收据的 `timing_only=false`。

从最初 guard 启动到最终 guard 结束的自然历时为 27.354 小时；11 个正式及单日恢复 scope 的墙钟合计 22.080 小时、CPU 合计 179.569 小时，包含失败轮次与恢复核验，排除有界诊断和测试。首轮真正的 601 日核计算耗时 4.224 小时，平均 12.92 核、142.29 日/小时。历史 12.61 小时外推不能代替本次工期；完整口径与各轮来源见 [累计运行成本](2026-10-29-sse-17e9a303-formal-calibration-evidence/cumulative-run-timing.json)。

超时原因、逐轮中断、恢复成本及后续准入要求见[正式定参超时复盘](2026-10-31-sse-calibration-overrun-retrospective.md)。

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

计算库、科学函数和配置保持基线版本。为固定用户指定的历史版本，使用独立 detached worktree；执行层负责内存准入、容量核对、错误记录和阶段恢复，详见 [运行准入报告](2026-10-30-sse-formal-memory-admission.md)。源码成果已进入并推送本地 main，验收后的两份任务临时检出均已清理；规范 main 检出及其他任务目录保留。

## 运行位置与容量

- 历史运行源码：`/tmp/wenjie-sse-formal-17e9a303-20261029-01a1885a`，已清理，源码由已发布的 Git commit 恢复。
- 持久结果：`/home/wenjie/hdd-store/outputs/sirui/sse-public340-calibration-20261029-17e9a303-01a1885a`。
- 历史控制与日志：`/home/wenjie/.local/state/sirui/sse-public340-calibration-20261029-17e9a303-01a1885a`，已归档清理。
- 历史热暂存：`/tmp/wenjie-sse-public340-calibration-20261029-17e9a303-01a1885a`，已归档清理。
- 首轮计算 scope：`guard-sse-formal17-01a1885a-c494d526.scope`。

续跑 scope 为 `guard-sse-formal17-r02-1af6c75f.scope`，日志为控制根下的 `resume-02-run.log`。首轮 scope 及日志保留真实历史。

启动时账户后台摘要为 169,054,572,307 字节；该摘要未及时反映此前清理，按较保守的原值计量。核阶段包络 5 GB、结构阶段 320 GB，另留 8 GB 辅助和 64 GB 故障余量。程序准入峰值为 566,054,690,559 字节，低于硬上限 644,245,094,400 字节。系统盘可用配额 3,721,236,480 字节，满足至少 1 GiB 余量及控制写入预算。启动前没有其他研究计算任务。

持久保留冻结参数、运行包、必要支持与签收/恢复凭证；原始 L2 不落盘。按完整单日和阶段检查实际空间；支持材料在归约、验收和恢复义务结束后复核保留，最迟于 2026-11-01 复查。工作树、热暂存和控制数据在运行引用结束前保护，不将其视为可删缓存。

## 运行状态与监控方式

2026-10-30 00:02:11 确认运行稳定：核阶段已签收前 6 日，至 2024-01-09。六份压缩收据逐份回读，执行 SHA 与启动身份一致，错误数均为零。最近约 47 秒平均使用约 15.9 核；scope 内存峰值 32,033,751,040 字节，约 29.83 GiB，OOM 为零。首批日级核材料外推约 3.85 GB，低于 5 GB 包络；系统盘余量约 3.72 GB，控制与热暂存均在限额内。详情见 [稳定性核验](2026-10-29-sse-17e9a303-formal-calibration-evidence/stability.json)。

监控在本会话的活动执行中完成，按阶段变化和异常风险调整间隔；恢复核验、匹配及最终冻结优先检查，稳定运行时适当拉开。没有创建 heartbeat、cron 或其他定时监控任务。计算期间保留交易日 08:50 冻结、09:35 解冻保护，每次检查记录阶段/日期进度、CPU 与内存、错误、存储和冻结状态。计算完成后结束监控。

本地选版与 GitHub 发布已经核对；计算期间服务器独立检出精确匹配每轮执行 SHA，业务现已完成。规范 main 保留在其既有 `f70803d2`，不将报告提交或其他会话的 main 变化视为运行版本升级。主会话运行记录为 `gpt-6.1-sol / xhigh`，没有子代理或辅助模型调用。

## 现场检查记录

时间均为北京时间。平均核数由相邻现场的 cgroup 累计 CPU 差除以实际时间差计算；内存为本次 scope 累计峰值。无支持股票按 `no_evidence` 记录，不计为程序错误。

| 检查时间 | 阶段与已签收日数 | 最近签收日期 | 区间平均核数 | 内存峰值 GiB | 错误 / OOM | 存储检查 |
| --- | --- | --- | ---: | ---: | --- | --- |
| 2026-10-30 00:33:42 | kernel 98/601 | 2024-05-31 | 13.56 | 36.90 | 0 / 0 | 核材料全期约 3.77 GB，低于 5 GB；系统盘余量约 3.72 GB |
| [2026-10-30 01:04:06](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-0104.json) | kernel 197/601 | 2024-10-29 | 13.76 | 54.58 | 0 / 0 | 核材料全期约 3.62 GB，低于 5 GB；系统盘余量约 3.71 GB |
| [2026-10-30 01:34:07](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-0134.json) | kernel 271/601 | 2025-02-19 | 13.07 | 57.29 | 0 / 0 | 本阶段全期约 3.56 GB，包络 5 GB；系统盘余量约 3.71 GB |
| [2026-10-30 02:04:08](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-0204.json) | kernel 352/601 | 2025-06-19 | 12.58 | 57.29 | 0 / 0 | 本阶段全期约 3.48 GB，包络 5 GB；系统盘余量约 3.71 GB |
| [2026-10-30 02:34:01](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-0234.json) | kernel 423/601 | 2025-09-26 | 13.29 | 57.29 | 0 / 0 | 本阶段全期约 3.41 GB，包络 5 GB；系统盘余量约 3.71 GB |
| [2026-10-30 03:04:05](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-0304.json) | kernel 484/601 | 2025-12-30 | 13.02 | 57.29 | 0 / 0 | 本阶段全期约 3.35 GB，包络 5 GB；系统盘余量约 3.70 GB |
| [2026-10-30 03:35:02](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-0335.json) | kernel 541/601 | 2026-03-31 | 11.78 | 63.10 | 0 / 0 | 本阶段全期约 3.30 GB，包络 5 GB；系统盘余量约 3.70 GB |
| [2026-10-30 04:05:05](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-0405.json) | kernel 590/601 | 2026-06-12 | 12.56 | 63.10 | 0 / 0 | 本阶段全期约 3.26 GB，包络 5 GB；系统盘余量约 3.70 GB |
| [2026-10-30 05:21:43](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-0521.json) | structural 6/601 | 2024-01-09 | 12.38 | 56.06 | 0 / 0 | 本阶段全期约 90.72 GB，包络 320 GB；系统盘余量约 3.68 GB |
| [2026-10-30 05:52:15](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-0552.json) | structural 64/601 | 2024-04-10 | 14.25 | 63.66 | 0 / 0 | 本阶段全期约 98.04 GB，包络 320 GB；系统盘余量约 3.68 GB |
| [2026-10-30 06:22:42](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-0622.json) | structural 125/601 | 2024-07-10 | 14.53 | 63.66 | 0 / 0 | 本阶段全期约 92.18 GB，包络 320 GB；系统盘余量约 3.67 GB |
| [2026-10-30 06:53:01](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-0653.json) | structural 184/601 | 2024-10-10 | 13.44 | 73.03 | 0 / 0 | 本阶段全期约 88.28 GB，包络 320 GB；系统盘余量约 3.67 GB |
| [2026-10-30 08:08:09](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-0808.json) | structural 202/601 | 2024-11-05 | 12.20 | 78.48 | 0 / 0 | 本阶段全期约 91.04 GB，包络 320 GB；系统盘余量约 3.67 GB |
| [2026-10-30 08:38:15](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-0838.json) | structural 254/601 | 2025-01-17 | 14.33 | 78.48 | 0 / 0 | 本阶段全期约 94.42 GB，包络 320 GB；系统盘余量约 3.67 GB |
| [2026-10-30 08:57:56](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-0857.json) | structural 273/601 | 2025-02-21 | 8.02 | 78.48 | 0 / 0 | 本阶段全期约 94.75 GB，包络 320 GB；系统盘余量约 3.66 GB；交易窗口已冻结 |
| [2026-10-30 09:08:28](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-0908.json) | structural 273/601 | 2025-02-21 | 0.00 | 78.48 | 0 / 0 | 本阶段全期约 94.75 GB，包络 320 GB；系统盘余量约 3.66 GB；交易窗口已冻结 |
| [2026-10-30 09:38:28](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-0938.json) | structural 277/601 | 2025-02-27 | 1.56 | 78.48 | 0 / 0 | 本阶段全期约 95.11 GB，包络 320 GB；系统盘余量约 3.66 GB |
| [2026-10-30 10:08:34](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1008.json) | structural 335/601 | 2025-05-26 | 14.03 | 78.48 | 0 / 0 | 本阶段全期约 95.74 GB，包络 320 GB；系统盘余量约 3.66 GB |
| [2026-10-30 10:38:34](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1038.json) | structural 350/601，已停 | 2025-06-17 | 4.40（含停止） | 78.48 | 2 / 0 | 容量准入退出后两日在途取消；旧峰值投影 645.66 GB，硬限 644.25 GB |
| [2026-10-30 11:40:22](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1140.json) | structural 393/601 | 2025-08-15 | 7.15 | 77.72 | 0 / 0 | 本阶段全期约 95.67 GB，包络 320 GB；系统盘余量约 3.66 GB |
| [2026-10-30 12:10:24](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1210.json) | structural 400/601，已停 | 2025-08-26 | 2.60（含停止） | 77.72 | 2 / 0 | 未签收日归档重建后，容量快照身份不一致；随后两日在途取消 |
| [2026-10-30 12:51:55](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1251.json) | structural 401/601 | 2025-08-27 | 2.42 | 75.09 | 0 / 0 | 本阶段全期约 96.40 GB，包络 320 GB；系统盘余量约 3.65 GB |
| [2026-10-30 13:21:46](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1321.json) | structural 440/601 | 2025-10-29 | 13.16 | 79.23 | 0 / 0 | 本阶段全期约 98.65 GB，包络 320 GB；系统盘余量约 3.65 GB |
| [2026-10-30 13:51:42](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1351.json) | structural 485/601 | 2025-12-31 | 14.36 | 79.23 | 0 / 0 | 本阶段全期约 99.18 GB，包络 320 GB；系统盘余量约 3.65 GB |
| [2026-10-30 14:21:41](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1421.json) | structural 525/601 | 2026-03-09 | 13.51 | 80.80 | 0 / 0 | 本阶段全期约 101.36 GB，包络 320 GB；系统盘余量约 3.65 GB |
| [2026-10-30 14:51:42](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1451.json) | structural 563/601 | 2026-05-06 | 13.77 | 80.80 | 0 / 0 | 本阶段全期约 102.81 GB，包络 320 GB；系统盘余量约 3.65 GB |
| [2026-10-30 15:21:53](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1521.json) | structural 595/601 | 2026-06-22 | 13.70 | 80.80 | 0 / 0 | 本阶段全期约 104.57 GB，包络 320 GB；系统盘余量约 3.64 GB |
| [2026-10-30 15:51:46](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1551.json) | F40 f40_prepare_episodes；结构 601/601 | 2025-04-16 | 10.82 | 80.80 | 0 / 0 | 结构采集材料 104.95 GB，包络 320 GB；当前日 1344/2276 股；系统盘余量约 3.64 GB |
| [2026-10-30 16:21:33](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1621.json) | F40 cost；结构 601/601 | 2025-09-24 | 11.50 | 80.80 | 0 / 0 | 结构采集材料 104.95 GB，包络 320 GB；当前日 2272/2280 股；系统盘余量约 3.64 GB |
| [2026-10-30 16:51:29](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1651.json) | F40 match_1，guard 已停；结构 601/601 | 2024-10-28 在途 | 11.25 | 100.00 | 0 / 0 | 触及 memory.max，guard 退出码 137；此前三阶段已完成 |
| [2026-10-30 17:43:05](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1743.json) | kernel核验 476/601 | 2025-12-18 | 0.50 | 7.49 | 0 / 0 | 本阶段全期约 3.36 GB，包络 5 GB；系统盘余量约 3.70 GB |
| [2026-10-30 18:01:10](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1801.json) | kernel核验 601/601 | 2026-06-30 | 0.33 | 14.16 | 0 / 0 | 本阶段全期约 3.25 GB，包络 5 GB；系统盘余量约 3.70 GB |
| [2026-10-30 18:10:46](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1810.json) | structural核验 2/601 | 2024-01-03 | 0.13 | 14.16 | 0 / 0 | 本轮已交接 0.13 GB，未满五日；包络 320 GB；系统盘余量约 3.70 GB |
| [2026-10-30 18:18:11](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1818.json) | structural核验 146/601 | 2024-08-08 | 0.50 | 14.16 | 0 / 0 | 本阶段全期约 90.08 GB，包络 320 GB；系统盘余量约 3.70 GB |
| [2026-10-30 18:27:02](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1827.json) | structural核验 320/601 | 2025-04-30 | 0.52 | 14.16 | 0 / 0 | 本阶段全期约 95.97 GB，包络 320 GB；系统盘余量约 3.70 GB |
| [2026-10-30 18:36:02](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1836.json) | structural核验 496/601 | 2026-01-19 | 0.49 | 14.16 | 0 / 0 | 本阶段全期约 99.83 GB，包络 320 GB；系统盘余量约 3.70 GB |
| [2026-10-30 18:41:48](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1841.json) | structural核验 600/601 | 2026-06-29 | 0.49 | 14.16 | 0 / 0 | 本阶段全期约 104.91 GB，包络 320 GB；系统盘余量约 3.70 GB |
| [2026-10-30 18:46:22](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1846.json) | F40 cost；结构 601/601 | 缓存核验/归约 | 1.22 | 18.81 | 0 / 0 | 结构采集材料 104.95 GB，包络 320 GB；系统盘余量约 3.70 GB |
| [2026-10-30 18:49:51](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1849.json) | F40 cost；结构 601/601 | 缓存核验/归约 | 1.00 | 23.44 | 0 / 0 | 结构采集材料 104.95 GB，包络 320 GB；系统盘余量约 3.70 GB |
| [2026-10-30 18:54:27](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1854.json) | F40 match_1；结构 601/601 | 2024-11-05 | 8.31 | 66.45 | 0 / 0 | 结构采集材料 104.95 GB，包络 320 GB；当前日 800/2259 股；系统盘余量约 3.70 GB |
| [2026-10-30 19:38:20](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1938.json) | 启动检查；原轮structural 601/601 | 签收材料核验 | 0.01 | 2.68 | 0 / 0 | 已保留structural材料 104.95 GB；系统盘余量约 3.70 GB |
| [2026-10-30 19:41:07](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1941.json) | 启动检查；原轮structural 601/601 | 签收材料核验 | 0.05 | 2.68 | 0 / 0 | 已保留structural材料 104.95 GB；系统盘余量约 3.70 GB |
| [2026-10-30 19:45:05](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1945.json) | 启动检查；原轮structural 601/601 | 签收材料核验 | 0.29 | 2.69 | 0 / 0 | 已保留structural材料 104.95 GB；系统盘余量约 3.70 GB |
| [2026-10-30 19:48:55](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1948.json) | kernel核验 5/601 | 2024-01-08 | 0.15 | 5.48 | 0 / 0 | 本阶段全期约 3.86 GB，包络 5 GB；系统盘余量约 3.67 GB |
| [2026-10-30 19:51:35](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1951.json) | kernel核验 130/601 | 2024-07-17 | 0.23 | 5.92 | 0 / 0 | 本阶段全期约 3.71 GB，包络 5 GB；系统盘余量约 3.67 GB |
| [2026-10-30 19:53:07](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1953.json) | kernel核验 328/601 | 2025-05-15 | 0.65 | 7.15 | 0 / 0 | 本阶段全期约 3.50 GB，包络 5 GB；系统盘余量约 3.67 GB |
| [2026-10-30 19:55:52](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1955.json) | kernel核验 596/601 | 2026-06-23 | 0.47 | 7.72 | 0 / 0 | 本阶段全期约 3.26 GB，包络 5 GB；系统盘余量约 3.67 GB |
| [2026-10-30 19:57:16](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-1957.json) | kernel核验 601/601 | 2026-06-30 | 0.96 | 14.07 | 0 / 0 | 本阶段全期约 3.25 GB，包络 5 GB；系统盘余量约 3.67 GB |
| [2026-10-30 20:02:28](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-2002.json) | 结构收据交接；内核 601/601 | 首批结构日核验 | 0.17 | 14.07 | 0 / 0 | 本阶段全期约 3.25 GB，包络 5 GB；系统盘余量约 3.67 GB |
| [2026-10-30 20:07:33](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-2007.json) | 结构收据交接；内核 601/601 | 首批结构日核验 | 0.16 | 14.07 | 0 / 0 | 核冻结完成，结构签收材料逐日核验中；系统盘余量约 3.67 GB |
| [2026-10-30 20:10:39](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-2010.json) | structural核验 19/601 | 2024-01-26 | 0.22 | 14.07 | 0 / 0 | 本阶段全期约 94.50 GB，包络 320 GB；系统盘余量约 3.66 GB |
| [2026-10-30 20:13:56](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-2013.json) | structural核验 300/601 | 2025-04-01 | 0.30 | 14.07 | 0 / 0 | 本阶段全期约 95.52 GB，包络 320 GB；系统盘余量约 3.66 GB |
| [2026-10-30 20:17:18](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-2017.json) | structural核验 521/601 | 2026-03-03 | 0.24 | 14.07 | 0 / 0 | 本阶段全期约 101.01 GB，包络 320 GB；系统盘余量约 3.66 GB |
| [2026-10-30 20:20:02](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-2020.json) | F40 episode；结构 601/601 | 缓存核验/归约 | 0.42 | 14.07 | 0 / 0 | 结构采集材料 104.95 GB，包络 320 GB；系统盘余量约 3.66 GB |
| [2026-10-30 20:23:55](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-2023.json) | F40 cost；结构 601/601 | 缓存核验/归约 | 1.66 | 21.01 | 0 / 0 | 结构采集材料 104.95 GB，包络 320 GB；系统盘余量约 3.66 GB |
| [2026-10-30 20:28:44](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-2028.json) | F40 match_1；结构 601/601 | 缓存核验/归约 | 1.06 | 29.40 | 0 / 0 | 结构采集材料 104.95 GB，包络 320 GB；系统盘余量约 3.66 GB |
| [2026-10-30 20:32:14](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-2032.json) | F40 match_1；结构 601/601 | 2025-01-06 | 14.41 | 46.53 | 0 / 0 | 结构采集材料 104.95 GB，包络 320 GB；当前日 208/2269 股；系统盘余量约 3.66 GB |
| [2026-10-30 20:35:24](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-2035.json) | F40 match_1；结构 601/601 | 2025-02-18 | 14.32 | 63.66 | 0 / 0 | 结构采集材料 104.95 GB，包络 320 GB；当前日 1424/2271 股；系统盘余量约 3.66 GB |
| [2026-10-30 20:39:26](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-2039.json) | F40 match_1；结构 601/601 | 2025-04-15 | 14.30 | 63.66 | 0 / 0 | 结构采集材料 104.95 GB，包络 320 GB；当前日 96/2274 股；系统盘余量约 3.66 GB |
| [2026-10-30 20:44:11](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-2044.json) | F40 match_1；结构 601/601 | 2025-07-01 | 14.12 | 63.66 | 0 / 0 | 结构采集材料 104.95 GB，包络 320 GB；当前日 128/2274 股；系统盘余量约 3.66 GB |
| [2026-10-30 22:05:48](2026-10-29-sse-17e9a303-formal-calibration-evidence/exclusive-monitor-20261030-2205.json) | F40 match_1 单日独占 | 2025-07-16 / 600930 | 1.00 | 7.73 | 0 / 0 | 独占准入后构建CSR；1 worker，100 GiB guard |
| [2026-10-30 22:10:17](2026-10-29-sse-17e9a303-formal-calibration-evidence/exclusive-monitor-20261030-2210.json) | F40 match_1 单日独占 | 2025-07-16 / 600930 | 1.00 | 34.22 | 0 / 0 | 独占准入后构建CSR；1 worker，100 GiB guard |
| [2026-10-30 22:12:57](2026-10-29-sse-17e9a303-formal-calibration-evidence/exclusive-monitor-20261030-2212.json) | F40 match_1 单日独占 | 2025-07-16 / 600930 | 0.99 | 55.09 | 0 / 0 | 原版组件求解中；1 worker，100 GiB guard |
| [2026-10-30 22:17:01](2026-10-29-sse-17e9a303-formal-calibration-evidence/exclusive-monitor-20261030-2217.json) | F40 match_1 单日独占 | 2025-07-16 / 600930 | 1.00 | 95.21 | 0 / 0 | 原版组件求解中；1 worker，100 GiB guard |
| [2026-10-30 22:29:53](2026-10-29-sse-17e9a303-formal-calibration-evidence/exclusive-monitor-20261030-2229.json) | F40 match_1 单日独占 | 2025-07-16 / 600930 | 1.00 | 95.21 | 0 / 0 | 原版组件求解中；1 worker，100 GiB guard |
| [2026-10-30 22:38:02](2026-10-29-sse-17e9a303-formal-calibration-evidence/exclusive-monitor-20261030-2238.json) | F40 match_1 单日独占 | 2025-07-16 / 600930 | 1.00 | 95.21 | 0 / 0 | 原版组件求解中；1 worker，100 GiB guard |
| [2026-10-30 22:50:25](2026-10-29-sse-17e9a303-formal-calibration-evidence/exclusive-monitor-20261030-2250.json) | F40 match_1 单日独占 | 2025-07-16 / 600930 | 1.00 | 95.21 | 0 / 0 | 原版组件求解中；1 worker，100 GiB guard |
| [2026-10-30 23:08:04](2026-10-29-sse-17e9a303-formal-calibration-evidence/exclusive-monitor-20261030-2308.json) | F40 match_1 单日独占 | 2025-07-16 / 600930 | 1.00 | 95.21 | 0 / 0 | 原版组件求解中；1 worker，100 GiB guard |
| [2026-10-30 23:12:44](2026-10-29-sse-17e9a303-formal-calibration-evidence/exclusive-monitor-20261030-2312.json) | F40 match_1 单日独占 | 2025-07-16 / 600930 | 1.00 | 95.21 | 0 / 0 | 单日收据与支持SHA回读通过；1 worker，100 GiB guard |
| [2026-10-30 23:15:39](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-2315.json) | 启动检查；原轮structural 601/601 | 签收材料核验 | 0.10 | 2.67 | 0 / 0 | 已保留structural材料 104.95 GB；系统盘余量约 3.66 GB |
| [2026-10-30 23:23:08](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-2323.json) | 启动检查；原轮structural 601/601 | 签收材料核验 | 0.30 | 4.47 | 0 / 0 | 已保留structural材料 104.95 GB；系统盘余量约 3.66 GB |
| [2026-10-30 23:34:29](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-2334.json) | kernel核验 538/601 | 2026-03-26 | 0.20 | 7.58 | 0 / 0 | 本阶段全期约 3.31 GB，包络 5 GB；系统盘余量约 3.66 GB |
| [2026-10-30 23:44:09](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-2344.json) | kernel核验 601/601 | 2026-06-30 | 0.14 | 7.72 | 0 / 0 | 本阶段全期约 3.25 GB，包络 5 GB；系统盘余量约 3.66 GB |
| [2026-10-30 23:53:50](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-2353.json) | 结构收据交接；内核 601/601 | 首批结构日核验 | 0.09 | 14.07 | 0 / 0 | 核冻结完成，结构签收材料逐日核验中；系统盘余量约 3.66 GB |
| [2026-10-31 00:01:26](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261031-0001.json) | 结构收据交接；内核 601/601 | 2025-07-28（归档回读） | 0.07 | 14.07 | 0 / 0 | 核冻结完成，结构签收材料逐日核验中；系统盘余量约 3.66 GB |
| [2026-10-31 00:11:26](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261031-0011.json) | 结构收据交接；内核 601/601 | 首批结构日核验 | 0.08 | 14.07 | 0 / 0 | 核冻结完成，结构签收材料逐日核验中；系统盘余量约 3.66 GB |
| [2026-10-31 00:21:32](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261031-0021.json) | structural核验 73/601 | 2024-04-23 | 0.07 | 14.07 | 0 / 0 | 本阶段全期约 98.59 GB，包络 320 GB；系统盘余量约 3.66 GB |
| [2026-10-31 00:30:03](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261031-0030.json) | structural核验 250/601 | 2025-01-13 | 0.07 | 14.07 | 0 / 0 | 本阶段全期约 94.56 GB，包络 320 GB；系统盘余量约 3.66 GB |
| [2026-10-31 00:44:18](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261031-0044.json) | structural核验 450/601 | 2025-11-12 | 0.06 | 14.07 | 0 / 0 | 本阶段全期约 99.06 GB，包络 320 GB；系统盘余量约 3.66 GB |
| [2026-10-31 00:51:52](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261031-0051.json) | structural核验 528/601 | 2026-03-12 | 0.08 | 14.07 | 0 / 0 | 本阶段全期约 101.50 GB，包络 320 GB；系统盘余量约 3.66 GB |
| [2026-10-31 00:59:34](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261031-0059.json) | structural核验 601/601 | 2026-06-30 | 0.14 | 14.07 | 0 / 0 | 本阶段全期约 104.95 GB，包络 320 GB；系统盘余量约 3.66 GB |
| [2026-10-31 01:07:19](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261031-0107.json) | F40 cost；结构 601/601 | 缓存核验/归约 | 1.18 | 18.66 | 0 / 0 | 结构采集材料 104.95 GB，包络 320 GB；系统盘余量约 3.66 GB |
| [2026-10-31 01:16:08](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261031-0116.json) | F40 match_1；结构 601/601 | 2025-09-03 | 13.62 | 45.70 | 0 / 0 | 结构采集材料 104.95 GB，包络 320 GB；当前日 240/2277 股；日收据 395/601（01:14原生HEAD）；系统盘余量约 3.66 GB |
| [2026-10-31 01:26:07](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261031-0126.json) | F40 match_1；结构 601/601 | 2025-12-12 | 12.85 | 56.73 | 0 / 0 | 结构采集材料 104.95 GB，包络 320 GB；当前日 1696/2289 股；日收据 473/601（01:26原生HEAD）；系统盘余量约 3.66 GB |
| [2026-10-31 01:36:25](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261031-0136.json) | F40 match_1；结构 601/601 | 2026-03-13 | 12.97 | 62.86 | 0 / 0 | 结构采集材料 104.95 GB，包络 320 GB；当前日 144/2303 股；日收据 503/601（01:32原生HEAD）；系统盘余量约 3.66 GB |
| [2026-10-31 01:44:40](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261031-0144.json) | F40 match_1；结构 601/601 | 2026-05-25 | 13.22 | 69.27 | 0 / 0 | 结构采集材料 104.95 GB，包络 320 GB；当前日 80/2305 股；系统盘余量约 3.66 GB |
| [2026-10-31 01:50:13](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261031-0150.json) | F40 match_1；结构 601/601 | 2026-06-26 | 11.96 | 69.27 | 0 / 0 | 结构采集材料 104.95 GB，包络 320 GB；当前日 2304/2304 股；日收据 601/601（01:50原生HEAD）；系统盘余量约 3.66 GB |
| [2026-10-31 01:56:43](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261031-0156.json) | 结构参数归约 | 核、结构与F40均覆盖601日 | 0.10 | 69.27 | 0 / 0 | F40四阶段已完成；核对参数包与正式签收；系统盘余量约 3.66 GB |
| [2026-10-31 02:05:36](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261031-0205.json) | 结构参数归约 | 核、结构与F40均覆盖601日 | 0.11 | 69.27 | 0 / 0 | F40四阶段已完成；核对参数包与正式签收；系统盘余量约 3.66 GB |
| [2026-10-31 02:08:16](2026-10-29-sse-17e9a303-formal-calibration-evidence/resume-09-final.json) | 结构归约准入拒绝 | 四个F40阶段各601日 | 2.92 | 69.27 | 1 / 0 | 单项支持的预留超过72 GiB；CPU列为本轮合计均值，日级材料全部保留 |

该次 [现场凭证](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-0033.json) 包含进度、日级容量、最新压缩收据的文件 SHA 与执行版本、cgroup 资源和错误检查。

## 核阶段签收与结构阶段续跑

首轮于 2026-10-30 04:16:28 以退出码 1 结束，04:35 的半小时检查发现停止。核阶段 601 日均已签收，墙钟 15,205.987826 秒，CPU 196,460.640825 秒，平均 12.92 核；冻结另用 127.327775 秒。冻结包文件 SHA 为 `495d86bcb4e391652f8fbbb4b3581300aecf8e6d11d2168afabbbfcf9662aaf8`。全期核材料约 3.25 GB，低于 5 GB 包络。原始冻结包、阶段计时及 guard 的完整回读见 [首轮终态凭证](2026-10-29-sse-17e9a303-formal-calibration-evidence/first-attempt-final.json)。

结构阶段首批六日在途期间，scope 峰值为 81,610,199,040 字节，约 76.01 GiB，触及运行池 76 GiB 派发线；guard 记录为命令自行非零退出。首轮没有结构日签收，日志中的 4,914 条错误消息均为后续取消，不能当成 4,914 个独立科学错误。原始触发异常被顺序交接中的取消消息掩盖；暂态准入问题已在实际调用链复现并修正，现场关联及限制见 [准入报告](2026-10-30-sse-formal-memory-admission.md)。[04:35 停止快照](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-0435.json) 保留原貌。

续跑版本 `8d774eba2517932ce80c12e8e099429d56eb6831` 是 `17e9a303` 的直接子提交，只含运行准入、错误日志和相关测试文档；已经合入并推送 main。wenjie 从 GitHub 拉取后，核对精确 SHA、清洁检出，以及与原版相同的科学源码身份和协调器科学 AST。Linux 上 81 项相关检查全部通过。

2026-10-30 04:49:37 在原正式结果根续跑，逐份核验并复用 601 日核收据；未修改日期、参数、计算配置、76 GiB 派发线或 100 GiB 上限。原轮次 `STOPPED.json` 保留为历史，活动状态以续跑 scope、`resume-02-run.log` 及本轮签收为准。[续跑启动与服务器验收凭证](2026-10-29-sse-17e9a303-formal-calibration-evidence/resume-02-startup.json) 保存实际 argv、版本及 Linux guard。续跑稳定后继续每半小时现场监控。

04:54:37，恢复核验触发旧容量外推的误报，未重新采集核数据：目录已经保留 601 日，原函数却将其全部字节按本轮刚交接的 5 日外推。[该轮终态](2026-10-29-sse-17e9a303-formal-calibration-evidence/resume-02-final.json) 保留原错误。修正仅使用已保留收据覆盖日期作为外推分母，未签收文件只计字节，不计日期；既有空间限额均保留。

05:01 的续跑版本为 `0ba257978ad65cb3cc5e446a70852212ec8365f1`，是 `17e9a303` 加两项运行恢复修正；科学源码身份和协调器科学 SHA 未变。Linux 85 项检查通过，05:01:06 在原结果根恢复。启动准入已经以 601 日覆盖核对约 3.25 GB 核材料，全账户保守峰值约 572.93 GB。[该轮启动凭证](2026-10-29-sse-17e9a303-formal-calibration-evidence/resume-03-startup.json) 保存版本、argv 和 Linux 验收。该轮 scope 为 `guard-sse-formal17-r03-1d14007e.scope`，日志为 `resume-03-run.log`。

05:21:43 确认结构阶段连续六日签收，至 2024-01-09，首批原停止范围已经通过。错误与 OOM 均为零，最近约 123 秒平均 12.38 核，scope 峰值 60,195,233,792 字节，约 56.06 GiB。结构材料全期外推约 90.72 GB，低于 320 GB 包络。后续恢复半小时现场检查。

复核新旧冻结核包，六核数值、观测计数、日期范围和市场性绑定均完全相同；变化仅为 `run_revision` 及随之更新的 `bundle_sha256`。比较凭证见 [核包复核](2026-10-29-sse-17e9a303-formal-calibration-evidence/kernel-refreeze-check.json)。[初始核包](2026-10-29-sse-17e9a303-formal-calibration-evidence/first-frozen-kernel.json) 按原始字节 SHA `495d86bcb4e391652f8fbbb4b3581300aecf8e6d11d2168afabbbfcf9662aaf8` 保留，后续运行身份与原参数值分别可追溯。

06:56:46，结构日期已签收至 2024-10-18、共 190 日时，原始 `MemoryError` 被日级日志完整捕获。scope 峰值约 76.96 GiB，系统 OOM 为零；共享账本没有在途任务时，空闲子进程仍保留内存。07:23 的检查发现停止，[该轮终态](2026-10-29-sse-17e9a303-formal-calibration-evidence/resume-03-final.json) 和 [现场快照](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-0723.json) 保留完整证据。

该轮版本 `03d0213eaa01786bbd6540caf351c4e0000072aa` 增加空闲池释放、同配置重建及替换池的退出管理；科学源码、参数及协调器身份仍与基线相同，76 GiB 派发线与 100 GiB 上限不变。Linux 87 项检查通过，07:38:12 从原目录恢复，逐份核验并复用 601 个核日期及 190 个结构日期。[07:38 启动凭证](2026-10-29-sse-17e9a303-formal-calibration-evidence/resume-04-startup.json) 保存原始 argv、精确 SHA 和验收 guard。活动 scope 为 `guard-sse-formal17-r04-260c57d2.scope`，该轮日志为 `resume-04-run.log`。

10:18:35，结构阶段 350 日已签收时，旧账户峰值公式触发空间准入退出；10:38 检查发现停止。[终态凭证](2026-10-29-sse-17e9a303-formal-calibration-evidence/resume-04-final.json) 确认退出码 1、OOM 为零、内存峰值约 78.48 GiB。该轮 CPU 81,048.153177 秒，有效墙钟 6,922.966567 秒，包含断点核验；交易冻结另为 2,699.998330 秒，实际冻结和解冻分别发生于 08:50:00、09:35:00。

该轮运行版本为 `5118eddfed9be94a12c447aa4f123e4043dbabaf`，在原版科学代码上使用既有共享空间投影，按实际保留量和剩余待写包络计量。122 项 Linux 检查通过；GitHub 发布、服务器精确检出及无运行引用均已核对。[同步凭证](2026-10-29-sse-17e9a303-formal-calibration-evidence/resume-05-synchronization.json)和[Linux 验收](2026-10-29-sse-17e9a303-formal-calibration-evidence/resume-05-linux-validation.json)保存原始证据。

10:42:23 在原结果根恢复，启动准入峰值为 576,330,507,887 字节，低于原硬限 644,245,094,400 字节。账户基数 179,330,507,887 字节与原准入绑定，已保留约 54.15 GB、剩余包络约 270.85 GB；325 GB 全期包络及 72 GB 辅助与故障余量均保留。科学源码、协调器与运行身份相同，601 个核日期和 350 个结构日期逐份核验复用。[10:42 启动凭证](2026-10-29-sse-17e9a303-formal-calibration-evidence/resume-05-startup.json)包含签名基数和实际 argv，活动 scope 为 `guard-sse-formal17-r05-7dd64150.scope`，日志为 `resume-05-run.log`。

11:46:15，结构阶段签收 400 日后，容量快照因 2025-06-18 的未签收日归档已重建而拒绝，12:10 检查发现退出。[终态凭证](2026-10-29-sse-17e9a303-formal-calibration-evidence/resume-05-final.json) 确认 OOM 为零；两条 `day_failed` 是停止信号后的在途取消。80,564,694 字节的归档在服务器完整回读，其 SHA-256 与本轮签名日收据一致，[归档核验](2026-10-29-sse-17e9a303-formal-calibration-evidence/resume-05-archive-proof.json) 未发现载荷不一致。

该轮运行版本为 `a41de8182af16fac1320525e7c62139ffda23848`，在相同科学源码上按日级签收状态核对容量快照。未签收日期的实际增长完整计入容量，收据进入快照后恢复对象不可变检查；新载荷的 SHA 回读、属主、类型、目录边界和硬配额均保留。本地原版回归 122 项通过、4 项平台跳过，Linux 126 项通过；[服务器同步与检查](2026-10-29-sse-17e9a303-formal-calibration-evidence/resume-06-validation.json) 保存精确版本和结果。12:21:55 在原结果根恢复，复用 601 个核日期和 400 个结构日期，账户基数继续沿用签名侧车。[12:21 启动凭证](2026-10-29-sse-17e9a303-formal-calibration-evidence/resume-06-startup.json) 保存实际 argv，活动 scope 为 `guard-sse-formal17-r06-b075ca7d.scope`，日志为 `resume-06-run.log`。

16:51:14，F40 最后的 `match_1` 阶段触及 100 GiB 上限，guard 结束整个 scope，退出码 137、OOM 计数为零。[该轮终态](2026-10-29-sse-17e9a303-formal-calibration-evidence/resume-06-final.json) 保存 `memory_max_guard_cleanup`。601 日核与结构采集均完成，F40 的 `episode`、`anchor`、`cost` 全期阶段已经签收；匹配已签收 192 日，至 2024-10-22。[内存分类证据](2026-10-29-sse-17e9a303-formal-calibration-evidence/f40-memory-classification.json) 确认其支持文件合计 166,400 字节，进程 RSS 包含继承共享页，不能相加作为物理内存。

第七轮运行版本为 `5f371e43df90f7b8fc41b89bde52d45e5a400907`，在核冻结后释放内存中已无消费者的逐股摘要，仅保留最终容量核对所需的日期和产物引用。F40 使用既有阶段准入接口，在建池前回收空闲内存，并在首个阶段冻结共享常驻对象；回收后 scope 超过预留预算时拒绝派发。原始签名收据、科学源码和协调器身份均保持不变，100 GiB 上限保留。本地原版回归 124 项通过、4 项平台跳过，Linux 128 项通过。

17:13:06 在原结果根恢复，复用 601 日核与结构收据、前三个 F40 全期阶段及 192 日匹配材料。[服务器同步与验收](2026-10-29-sse-17e9a303-formal-calibration-evidence/resume-07-validation.json)和[第七轮启动凭证](2026-10-29-sse-17e9a303-formal-calibration-evidence/resume-07-startup.json)保存实际版本、argv 与 guard。该轮 scope 为 `guard-sse-formal17-r07-412c8c4b.scope`，日志为 `resume-07-run.log`；阶段回收记录保存在结果根 `f40_memory_admission/`。

18:58:36，第七轮匹配推进至 2024-11-29 在途后再次触及 100 GiB，guard 退出码 137，OOM 为零；19:00:58 现场检查发现停止。[终态](2026-10-29-sse-17e9a303-formal-calibration-evidence/resume-07-final.json)记录峰值 107,374,284,800 字节及 memory.max 事件 98 次。父进程阶段回收有效，匹配建池前 scope 从 17.50 GiB 降至 2.46 GiB；后续工作池仍增长，[worker 抽样](2026-10-29-sse-17e9a303-formal-calibration-evidence/f40-worker-growth.json)显示 RSS 高水位上升，尚需任务结束后的实际驻留对照。已签收材料保留，正式全期尚未完成。

旧轮解压输入目录 `sirui-f40-inputs-1qay851f` 已按来源、签收材料与运行引用核对后清理，释放实际分配约 9.13 GB；该目录仅为持久归档的可恢复解压副本。[清理前核查](2026-10-29-sse-17e9a303-formal-calibration-evidence/prior-f40-input-cache-preflight.json)与[删除核验](2026-10-29-sse-17e9a303-formal-calibration-evidence/prior-f40-input-cache-cleanup.json)保留精确路径及边界，正式输出与第七轮解压目录保留。

19:31 的有界分配器对照读取 2024-11-20 已签收事实，在 4 个 worker 中对 16 只代表股重复四轮，每配置 64 项任务。所有支持值与权重哈希、观测计数、匹配身份和科学统计逐项一致；任务后 RSS 中位数从 782,522,368 降至 487,235,584 字节，最大值从 1,197,113,344 降至 641,261,568 字节；池内计算 22.629 秒降至 17.316 秒，两配置实际均约 4 核。该对照只验证分配器的数值等价和有界驻留效果，不作为全期速度或内存保证。[对照证据](2026-10-29-sse-17e9a303-formal-calibration-evidence/allocator-comparison-result.json)绑定两个 S3 原始结果及 guard 哈希。

第八轮运行版本为 `54f0d32b32ba337664847b612db658e8fd84201f`，在第七轮正式控制代码上增加单日诊断入口；科学源码与协调器身份保持原值。诊断入口直接复用既有阶段绑定及 prepared source 校验，Windows 和 Linux 各 16 项检查通过。[服务器验证](2026-10-29-sse-17e9a303-formal-calibration-evidence/allocator-profile-validation.json)核对 GitHub 精确提交及无活动引用；服务器只拉取已发布的执行提交，保留常规 main 检出的原版本。

19:35:48 在原根恢复，复用 601 日核、601 日结构、前三个全期 F40 阶段与至 2024-11-28 的 215 日匹配签收。仅本轮进程设置 `MALLOC_ARENA_MAX=2`、`MALLOC_MMAP_THRESHOLD_=131072`、`MALLOC_TRIM_THRESHOLD_=131072`；16 核、借用两侧、48 GiB 图预算及 100 GiB scope 上限不变。[启动凭证](2026-10-29-sse-17e9a303-formal-calibration-evidence/resume-08-startup.json)与[实际执行记录](2026-10-29-sse-17e9a303-formal-calibration-evidence/resume-08-effective-plan.json)保存版本、实际进程环境、已签收数量和验证结果。启动父计划沿用早期创建时间及早期测试说明，当前恢复以实际执行记录为准。该轮 scope 为 `guard-sse-formal17-r08-3bae1ced.scope`，日志为 `resume-08-run.log`。

第七轮的解压输入副本已在 guard 退出、无引用且恢复源完整后清理，释放实际分配 2,746,572,800 字节；持久事实及阶段签收均保留。[前置核查](2026-10-29-sse-17e9a303-formal-calibration-evidence/run07-input-cache-preflight.json)和[删除确认](2026-10-29-sse-17e9a303-formal-calibration-evidence/run07-input-cache-cleanup.json)记录精确路径、inode 和 63,289 个文件。

第八轮核阶段计时于 19:56:07 发布，冻结于 19:57:10 完成。逐日进度文件在首个结构日返回前仍显示 `kernel 601/601`；20:00 起的阶段识别按本轮冻结凭证记为结构收据交接。[20:07 现场证据](2026-10-29-sse-17e9a303-formal-calibration-evidence/monitor-20261030-2007.json)同时保存冻结计时的内容、哈希与发布时间，监控据此区分进度文件和实际阶段。

第八轮于 20:29:35 发布 2024-11-29 的完整匹配收据，完成 2266 只股票；该日期是上一轮停止时的在途日，启动前 215 份收据仅覆盖至 11-28。本次支持文件已完整回读，SHA 与新收据一致。20:31 的 [现场证据](2026-10-29-sse-17e9a303-formal-calibration-evidence/f40-allocator-live.json)绑定原生对象发布时间、完整收据及支持 SHA，并记录 scope 约 40.50 GiB、16 个 worker 的 PSS 合计约 37.00 GiB；共享 RSS 不相加作为物理内存。原失败日期已签收，后续全期内存趋势仍待观察。

20:51:09，第八轮因 `weighted file slots require 1..64 slots and a feasible request` 退出，20:52:58 现场确认已停。[终态证据](2026-10-29-sse-17e9a303-formal-calibration-evidence/resume-08-final.json)记录退出码 1、scope 峰值 68,350,214,144 字节（63.66 GiB）、CPU 19,156.778789 秒和墙钟 4,520.627747 秒；OOM 与 memory.max 事件均为零。分配器控制已使匹配持续通过原停止日期，单图槽位准入是本轮新的终止原因。逐日原生对象检查确认收据已保存至 2025-08-12；全期匹配尚未完成。

全量 601 个预期匹配收据路径的原生 HEAD 核对确认实际保留 389 日，较早缺口为 2025-07-16，最新签收日期为 08-12；最新日期不能代表此前已连续完成。[覆盖凭证](2026-10-29-sse-17e9a303-formal-calibration-evidence/f40-match-coverage-after-r08.json)保留所有存在对象的身份及缺失日列表。07-16 的 `600930` S 侧有 2,523,898,249 条保留边，正式调用捕获 151/48 槽申请，两个参数均为 Python int；[实际计数与调用证据](2026-10-29-sse-17e9a303-formal-calibration-evidence/admission-real-result.json)绑定源、阶段参数与完整计数结果。

22:00:14 启动该日的单 worker 独占恢复，使用原版的独占文件锁、候选、CSR 与赋值求解函数，原库科学源码保持 B9。执行提交为 `f0396042fd4048d1758f84ac7f5abae5d3828062`，Windows 与 Linux 各 24 项检查通过。主要数组的源码分配模型约 94.02 GiB，加 4 GiB 输入与运行时余量后约 98.02 GiB，100 GiB guard 与 swap 0 保留；实际准入回读见 [22:00 快照](2026-10-29-sse-17e9a303-formal-calibration-evidence/exclusive-monitor-20261030-2200.json)。单 worker 用于容纳这个大图；此日签收后，全期入口继续按原 16 核配置恢复，其余 389 日直接复用。

[服务器验收](2026-10-29-sse-17e9a303-formal-calibration-evidence/exclusive-day-validation.json)和[启动凭证](2026-10-29-sse-17e9a303-formal-calibration-evidence/exclusive-day-startup.json)记录实际版本、argv、guard、分配器环境与数组模型。活动 scope 为 `guard-sse17-exclusive-20250716-r01-2b380174.scope`。此阶段只发布该日 F40 收据，不代表全期定参完成。

23:12，单日独占恢复完成全部 2275 只股票，日收据、支持文件和审计文件均完整回读通过；guard 退出码 0，墙钟 4319.601590 秒、CPU 4312.563294 秒，实际约 1.00 核，峰值 102,232,887,296 字节（95.21 GiB），swap、OOM 和 memory.max 事件均为零。[终态快照](2026-10-29-sse-17e9a303-formal-calibration-evidence/exclusive-monitor-20261030-2312.json)保存完整签名结果与 guard；[600930 完整遥测](2026-10-29-sse-17e9a303-formal-calibration-evidence/exclusive-600930-telemetry-proof.json)记录 S 侧 CSR 构建 404.939 秒、目标构建 222.976 秒、最大组件求解 3353.413 秒，最终匹配 183,694 条。

23:13:35 在原结果根恢复第九轮全期流程，执行提交仍为 `f0396042fd4048d1758f84ac7f5abae5d3828062`，原 16 worker、6 日并发、两侧借用及分配器设置保持原配置。启动前重新核对该日的事实绑定与三个产物哈希，601 个预期收据的原生 HEAD 确认已有 390 日匹配结果，较早缺口已补齐，余下日期从 2025-08-13 开始。[启动计划与回执](2026-10-29-sse-17e9a303-formal-calibration-evidence/resume-09-launch.json)和[活动 scope 核查](2026-10-29-sse-17e9a303-formal-calibration-evidence/resume-09-startup.json)记录 PID、精确 argv、科学身份及 `guard-sse-formal17-r09-3a63a48b.scope`。当前先核验已有签收材料，再计算剩余匹配日期；正式全期尚未完成。

2026-10-31 01:50 的 [601 路径原生 HEAD 覆盖凭证](2026-10-29-sse-17e9a303-formal-calibration-evidence/match-coverage-20261031-015017.json)确认匹配日收据全部存在，最后缺口已补齐。第九轮 `episode`、`anchor`、`cost`、`match_1` 分别耗时 70.689、76.237、469.818、2251.558 秒，包含已签收阶段复核及余下 211 个匹配日期的新计算。

该轮于 02:08:16 在结构归约的 72 GiB 准入检查处退出，02:11 现场确认；尚未创建归约 worker。[终态与四阶段覆盖](2026-10-29-sse-17e9a303-formal-calibration-evidence/resume-09-final.json)记录退出码 1、墙钟 10,478.109869 秒、CPU 30,559.605195 秒、峰值 74,373,255,168 字节（69.27 GiB），OOM、swap 与 memory.max 事件均为零。601 日核、结构和四个 F40 阶段均已保留，后续恢复只需完成最后的结构冻结与运行参数验收。资源诊断直接复用原版支持描述符和准入函数，保存每类支持的规模与估计。

2026-10-31 02:54:30 从 GitHub 已发布的 `9d0ce34670362b28454d26d5db68a18424768f5b` 启动独立收尾。Windows、Linux 各 10 项相关检查通过，服务器核对科学源码 B9 与协调器科学 SHA 不变。首日、2025-07-16、末日的实际支持对照用时 10.213 秒，全部分位数、质量哈希及 F85 层级结果逐位相同；随后直接调用原冻结、解析验收和容量核对函数，复用全部已签收日包及四阶段结果，没有重算日级计算。

结构冻结用时 1125.346 秒、CPU 3317.779 秒，平均约 2.95 核；十类独立归约由原共享账本管理，实际最高 6 项并发，峰值预留 77,307,301,952 字节，低于 72 GiB 预算。F85 深度层级任务的 CPU 为 881.771 秒、墙钟 921.124 秒，是原版单任务函数的主要尾部；没有把 16 核配置称为实际使用 16 核。运行包构建及全股票日解析验收用时 4.423 秒。收尾 guard 墙钟 1432.258 秒、CPU 3455.519 秒、平均 2.41 核、物理峰值 31,691,231,232 字节（29.51 GiB），swap、OOM、memory.max 事件均为零。

最终容量盘点覆盖 14,518 个对象，正式根已知写入 188,615,535,615 字节，低于 325 GB 包络；沿用签名账户基数的保守当前量为 367,946,043,502 字节，保守峰值仍为 576,330,507,887 字节，低于 644,245,094,400 字节硬限。该时刻后台账户摘要可能滞后，不以其较小数值替代保守准入。正式根的冻结参数、必要支持与恢复证据沿用 2026-11-01 的复核保留期，不自动删除。

所有现场检查均在本回话主动执行。用户放宽间隔后按计算阶段检查，未创建定时监控、cron 或自动化任务。正式计算已经结束。

## 验收后的留存与清理

正式参数和验收证据已进入并推送 main，交付提交为 `d77d7e5b8b4cc4ec0ab7452f199401ada28a8b80`。运行期间使用的科学源码身份仍为 `b9d1dbf73ece562681f1ffada6ee2fef3effd4da3aa7355dd7b89cda5bc8c854`，协调器科学 SHA 为 `845f8ea37ae1565ebf71b448bc0155288f446dd0b8f9d8f2c6f664e62d78ffff`。最终会话运行记录核对为 `gpt-6.1-sol / xhigh`，没有创建附加模型调用或定时监控。

控制日志、测试现场和热文件共 3163 个普通文件、218,627,059 字节，已归档为正式结果根下的 `closeout-20261031/control-hot.tar.gz`。归档为 99,709,293 字节，SHA-256 `ee86c8c6edac7cebde6b79a3d3aace44faf39a33b7c5d48f2a84298d36c500ea`，配套 `manifest.json` 和 `RESTORE.md`。S3 原生完整回读、所有普通文件成员 SHA、链接元数据及无运行引用均核对通过后，单独删除 13 个明确归属本任务的控制/热目录，释放实际分配 242,475,008 字节。[归档凭证](2026-10-29-sse-17e9a303-formal-calibration-evidence/closeout-archive-proof.json)与[删除回执](2026-10-29-sse-17e9a303-formal-calibration-evidence/closeout-cleanup-proof.json)保留具体路径和恢复位置。

任务的服务器与本地 detached worktree 均经清洁状态、已发布源码和运行引用核查后，使用默认 `git worktree remove` 移除；未使用 force。本地 228 个可重建测试文件先与清单逐一核对，再以 PowerShell `Remove-Item -LiteralPath` 普通删除，相关测试日志已经发布。服务器三份本任务失败 fetch 产生的不完整下载文件已核对原始工具记录、Git garbage 报告、完整源码可用性、内容 SHA 及无引用后清理，释放 5,373,952 字节；两份其他来源的下载文件保留，未扩大清理范围。

[服务器最终核对](2026-10-29-sse-17e9a303-formal-calibration-evidence/closeout-server-final.json)确认正式参数和 COMPLETE 的 SHA 未变，guard 已退出、相关安全定时器已结束，其他任务检出 `01a18845` 保留。常规 wenjie main 保持 `f70803d2990bbb8acc8d33bae3eaa95df1bff23f`，常规 wangly main 为 `afb6f96dd0d422c5104b38d131f4e38143d90050`，两者均清洁、未同步本次交付提交；本任务只在 wenjie 的独立检出中同步并完成业务运行。本地其他 `pair-native-engine-20261027` worktree 及无关未提交材料保留。

正式根约 188.62 GB 的容量数字来自完成时盘点；归档与最终验收收据随后另有约 0.11 GB 的已知新增。冻结参数继续供下游读取，必要支持和恢复证据按原计划于 2026-11-01 复查保留义务，本次没有删除正式科学产物，也未设立后续自动清理任务。

收尾新增的 8 个已登记对象另以原生 HEAD 核对，共 107,683,145 字节；与完成时盘点相加，正式根保守保留量为 188,723,218,760 字节，仍低于 325 GB 包络，详见 [收尾容量核对](2026-10-29-sse-17e9a303-formal-calibration-evidence/closeout-retained-capacity.json)。

# 六核 601 日计算恢复与效率验收

优化后的正式任务于 **2026-10-21 13:55:42（北京时间）**在 wangly 启动，输出为 `kernel-601-v6-throughput-r01`。601 日中，本次同一科学身份验收的 4 日可导入，其余 597 日重新计算。该轮尚在运行；逐日签收和终态以 `kernel-601-v6-throughput-control-r01/progress.json` 为准。本会话通过前台 SSH 事件监听跟踪进度，没有设置 Codex 定时监控。[启动凭证](2026-10-21-kernel-throughput-recovery-evidence/launch.json)

## 停止原因与恢复边界

上一轮 v6 在 22/601 日签收后，于 12:24:12 退出。触发点是日期边界的对象存储容量清单请求：`Campaign.check_storage → Objects.page` 抛出 HTTP 0、`TimeoutError`。这次退出没有 OOM，scope 内存峰值约 5.7 GiB、swap 峰值为零。外部 collector 将具体业务异常覆盖为 `command_nonzero_exit`，使最终进度缺少根因。已签收日期保留。[原始日志核查](2026-10-21-kernel-throughput-recovery-evidence/old-failure-proof.json) / [旧终态与资源](2026-10-21-kernel-throughput-recovery-evidence/old-terminal-progress.json)

容量请求现对暂时传输或服务错误最多尝试三次，保留页游标，只累计成功读取的页；权限错误、内容错误、预算超限直接失败。Doris SQL 不增加重试。collector 保留具体业务异常，将 guard 退出原因单列。取数、账本或消费者失败后，调度器停止加载后续日期；进程及 guard 退出继续写终态，已发布收据不丢失。

公共回放仍使用 `szse-matching-episodes-v6` 和 `szse-observable-immediate-residual-v1`。即时撤余的可观测定义、训练与实盘一致的投影、严格数量账及反例要求沿用 [合同与九股影响验收](2026-10-21-observable-immediate-residual.md)。旧 v5 的 29 日不导入。上一轮 22 日也不能越过源码及输入身份检查直接签收为本轮成果。

## 实测耗时

单位为秒。优化前数据来自同一 v6 合同的完整日验收；普通连续日取第二日发布收据时的间隔，包含该日取数、计算和业务发布，不含整个调用末尾的收尾。其余两项为完整单日业务端到端时间。

| 日期与口径 | 优化前完整日 | 当前测量 | 当前实际平均核数 | scope 内存峰值 |
| --- | ---: | ---: | ---: | ---: |
| 2025-04-02，跨日复用进程池的第二日 | 131.65 | 55.13 | 10.02，该日间隔 | 9.21 GiB，两日 scope |
| 2024-12-30，压力日独立调用 | 213.09 | 101.86 | 10.21，完整 guard | 29.25 GiB |
| 2024-02-08，原 R_b 停机日期独立调用 | 152.87 | 94.28 | 6.52，完整 guard | 6.20 GiB |

2025-04-01、04-02 两日一次调用的业务总耗时为 171.49 秒，首日签收间隔为 114.63 秒。单独启动的 04-02 在 64 GiB 配置下曾测得 73.46 秒。数据库、发布及启动耗时存在波动；55.13 秒证明普通连续日可进入一分钟，不能据此保证所有日期低于一分钟。三组最终 scope 均未使用 swap。[完整验收与逐日计时](2026-10-21-kernel-throughput-recovery-evidence/admission.json)

旧 `4c95ae1e05dbb31b6aec5a61754378fa6d66642e` 的普通/压力日业务耗时为 25.504/55.895 秒；新增公共回放校验和准备有实际成本，不能用旧语义替代新合同。旧全期 guard 17,798.203 秒包含 242 个复用日和 359 个新算日，不作为 601 个冷计算日的平均值。

对 601 日历史约 104.14 亿原始事件、237.27 亿候选，用普通日与压力日建立非负双锚工程模型，估算计算约 10.77 小时，再留发布和收尾余量；较慢场景按 1.5 倍计算，启动前向用户报告 **约 11–17 小时**。这不是统计置信区间，交易窗口冻结或新的故障等待另计。正式任务的实际签收间隔用于继续校正估计。

## 函数级复用与资源选择

| 复用入口 | 本次实现与依据 |
| --- | --- |
| `ReplayPlan.from_events/from_tables`、`szse_visible_tables` | 共用同源规范事件，减少两次三表重建；首个撤单索引从现有表一次生成，避免逐单 pandas 索引。盘口状态机及数量校验继续使用公共实现。 |
| `event_prestate_accel._prepare_episodes` | 固定的开盘时刻在循环外解析。原压力股剖析发现约 68.4 万次时间解析与 23.7 万次 pandas 索引调用。 |
| `event_windows.attach_numeric_events` | 将已有紧凑只读数组能力放在公共模块，保留原模块导入接口；六核直接使用，避免再次解释字符串和对象。 |
| `DailyScheduler._run_streaming_plans`、历史六核 runner | 单次全期调用复用现有跨日进程池；逐日观察收据并执行原容量检查，避免每天重启 Python、进程池及全期归约入口。 |
| `SchedulerSettings`、股票内共享候选分片、CPU 名额 | 取数与解析仍为单流和 4 线程，混合阶段最多 12 计算进程；单日频道证据完整取回后用 16 进程，队列 32，工作估计预算 64 GiB，所有排队和运行任务计入。总 guard 为 16 核/100 GiB，swap 为零。 |
| `QueryPlan.for_research`、`iter_channel_closed_inputs` | 沿用单日条件、范围页、账户 SQL 锁和显式窗口闭合证据，原始行留在服务器内存。 |
| `ObjectPublication`、日期 receipt、外部 collector | 沿用原生对象发布、内容哈希、日级恢复边界及不可捕获退出的收尾。 |

压力股的原准备剖析为 80.27 秒、平均约 1 核；该值含 cProfile 开销，不能直接与无剖析耗时相除。候选内核已有 4/8/16 进程实测：75.19/42.85/25.73 秒，平均 3.93/7.69/15.08 核，16 进程约每秒 2,693 万候选。该内核、分片及精确归约直接复用；整日平均核数另行报告，不将纯候选的核利用率套用到整日。[准备剖析](2026-10-21-kernel-throughput-recovery-evidence/preparation-profile.json) / [候选并行验收](2026-10-21-kernel-throughput-recovery-evidence/candidate-parallel-benchmark.json)

## 正确性与身份

最终普通、压力及 02-08 日期与原 v6 基准对齐核对 **29 个字段，逐项精确相同**：日期、股票、候选/撤单先行/换单先行三项计数，以及六核各自的中位数、正支持数、零支持数、缺失数。候选指纹清单哈希也相同。Windows 相关测试 85 项通过；Linux 同批 85 项通过，覆盖日期取数/消费者失败即停、单次全期调用、容量检查失败保留签收及所有退出路径。测试批次存在重叠，不累加为总测试数。[Linux 测试](2026-10-21-kernel-throughput-recovery-evidence/linux-tests.txt)

输入身份采用 `open5m-native-sequence-input-v2`：绑定实际列、类型、值及频道闭合证据，以原生序号稳定排序，忽略传输行序与 DataFrame 索引。合成测试证明，单纯行序及索引变化身份不变，数量或序号变化则身份改变。

2024-12-30/000721 的旧输入身份与本次重取不同；排序后仍不匹配，因此不能认定原因已经查明。旧原始行没有保留，不能据旧统计相同就越过身份检查。为核验准备逻辑，在同一份当前内存输入上直接执行已发布参考版本的五个函数；普通股、该股及压力大股的规范事件、前态和生命周期均精确一致。这些诊断不承担生产缓存准入。[同输入参考证明](2026-10-21-kernel-throughput-recovery-evidence/fresh-preparation-pressure.json)

正式计算版本为 `d2bbe5bc8a4cf7e5155963a3b3aa36daede4838c`，科学源码身份为 `1b69a7f7ab323dd1e6e2c8316a8d3768963b4ba18887f22ce11181943bb62fa9`。本地提交、GitHub main 推送、wangly main 同步及实际启动分别核对；服务器同步时无运行引用，历史证据文件哈希校验通过。长跑期间不修改运行检出。[同步证明](2026-10-21-kernel-throughput-recovery-evidence/server-sync.json)

当前主会话的配置与实际 turn_context 均为 `gpt-6.1-sol / xhigh`，本次未启动子代理。[模型核对](2026-10-21-kernel-throughput-recovery-evidence/model-audit.json)

任务沿用持久 16 GiB、热暂存 8 GiB、系统盘 50 MiB 预算，另留 64 GiB 故障余量。诊断材料在 2026-10-28 复查；阶段结束按生命周期规则核对和处理无后续用途的自有暂存。这里只执行六核 601 日采集及全期归约，结构/F40、因子生产和模型训练不能据此视为已完成。导出证据均核对原生读取字节及 SHA-256，见 [证据清单](2026-10-21-kernel-throughput-recovery-evidence/manifest.json)。

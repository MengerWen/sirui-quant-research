# 六核 601 日计算恢复、代表日与效率验收

本轮于 **2026-10-21 15:49:37（北京时间）按用户要求暂停**，已签收40/601日：35日为正式新算，5日为同版完整验收结果导入。最新新算日为2024-02-28，下一个未完成日为2024-02-29。40份日期收据及产物字节数已逐一核验，结果与版本身份保留；业务、控制、current及终态收据均为 `status=paused, terminal=true, exit_code=130, error=user_requested_pause`。计算scope、guard、collector及对应交易保护timer/service均已退出或停用，原始guard退出凭证单独保留。用户明确要求恢复前不重启。[暂停与恢复凭证](2026-10-21-kernel-throughput-recovery-evidence/user-pause.json)

优化版于15:04:22在wangly启动，输出为 `kernel-601-v6-throughput-r02`。35个新算日的签收间隔日均73.91秒、中位数69.25秒，范围59.53–108.14秒，最后5日日均97.46秒；这些是已跑区间的观测，不代表全期或冷启动代表日。逐次前台事件按完成日数去重计算，包含取数、计算及日级发布。[事件记录](2026-10-21-kernel-throughput-recovery-evidence/signed-date-events.jsonl) / [启动凭证](2026-10-21-kernel-throughput-recovery-evidence/current-launch.json)。全期尚未完成；权威进度为 `kernel-601-v6-throughput-control-r02/progress.json`。未设置Codex定时监控，前台监听已结束。

## 代表日怎样选择

历史规则由 `select_open5m_calibration_benchmark_day.select_benchmark_day` 实现：在完整日期母集中，分别对股票数、L1事件数、订单数、成交数、原始字节数计算真实百分位秩，取五项均值，选择最接近0.75且数据完整的日期；同分取较早日。日期在优化前固定，后续使用相同股票池、窗口及输入身份比较。原计划固定2026-04-22，见 [P75选择合同](../../PLAN/2026-09-03-open5m-nine-parameter-calibration-60s-gate.md#33-代表日冻结)。

本次2025-04-02来自10月20日计划指定的历史对照锚点，适合同日数值与代码比较。按旧版601日已签收六核收据的候选量，该日仅P20.3；2026-04-22为P84.9，2024-12-30为最大负载日。候选量分位不等于五项指标的综合得分。04-02曾测得55.13秒，不能据此宣布P75代表日达到一分钟。[参照审计](2026-10-21-kernel-throughput-recovery-evidence/benchmark-reference-audit.json)

本轮使用2026-04-22作为**历史P75参照日**，补做当前合同的完整冷启动计时；没有重新生成本轮五指标全期选择清单。当前P75参照日完整命令为131.85秒，仍未达到60秒。

## 当前实测

普通对照的第二日签收间隔包含取数、计算及日级业务发布，不含整个调用末尾收尾；压力及02-08使用单日业务端到端；P75使用包括解释器启动、首次JIT和进程退出的完整guard命令。原始行均驻服务器内存，未复用日级计算结果。

| 日期与口径 | 本次优化前 | 当前秒数 | 实际平均核数 | scope内存峰值 |
| --- | ---: | ---: | ---: | ---: |
| 2025-04-02，连续运行第二日 | 131.65，原单日业务 | 66.63 | 8.27，该日间隔 | 7.40 GiB，两日scope |
| 2024-12-30，压力日业务端到端 | 213.09 | 128.81 | 8.28，完整guard | 29.43 GiB |
| 2024-02-08，业务端到端 | 152.87 | 78.97 | 7.38，完整guard | 4.90 GiB |
| 2026-04-22，完整命令冷启动 | 212.03 | 131.85 | 8.37，完整guard | 13.41 GiB |

04-01、04-02两日一次调用的业务总耗时151.71秒，前次同合同测得171.49秒；当前两日完整guard为157.37秒。P75业务主体为128.37秒，完整命令为131.85秒。所有最终scope均未使用swap。取数及对象服务时延有波动，整日差值不能全部归因于单项代码修改。[最终验收与资源](2026-10-21-kernel-throughput-recovery-evidence/final-admission.json)

旧 `4c95ae1e05dbb31b6aec5a61754378fa6d66642e` 的普通/压力日业务为25.504/55.895秒。公共回放验证增加了实际工作；旧全期guard 17,798.203秒包含242个复用日和359个新算日，不能除以601作为冷计算日均值。[旧601日完成进度](2026-10-21-kernel-throughput-recovery-evidence/historical-601-progress.json)记录约104.14亿原始事件和237.27亿候选；完整进度原文件现已回读，SHA-256为 `cf72fc2531171369a54b2a33017e163eb5085426fae437c0a6f68c0a40f7b320`，并非将359日查询遥测当作全期总量。

用本版普通连续日、压力日及历史全期工作量建立非负双锚工程模型，名义约13.07小时，加发布与收尾余量后13.62小时；较慢情景显式使用1.5倍，为20.16小时。P75独立校验为128.37秒，模型预测114.94秒。重启前向用户报告 **约14–21小时**，不是置信区间；可能经过的早盘保护冻结另计。正式日期的实际签收继续用于校正。[工期公式与输入](2026-10-21-kernel-throughput-recovery-evidence/final-admission.json)

## 停机原因与容量修复

早一轮v6在22/601日签收后，于12:24:12退出：日期边界 `Campaign.check_storage → Objects.page` 抛出HTTP 0、TimeoutError；scope峰值约5.7 GiB、swap为零，没有OOM。collector曾将具体异常覆盖为 `command_nonzero_exit`，现保留具体业务错误并单列guard原因。[日志核查](2026-10-21-kernel-throughput-recovery-evidence/old-failure-proof.json)

`throughput-r01`又在14日签收后遇到相同目录清单超时，三次只读重试耗尽；业务及控制终态均正确写为failed，收据保留。探针显示，已知对象HEAD约2毫秒，而32/1000对象的LIST及原生客户端列目录均可能超时，不能只增加重试。[该轮终态](2026-10-21-kernel-throughput-recovery-evidence/first-throughput-terminal.json)

容量合同现为 `signed-date-artifact-heads-v1`：复用日期收据已有的summary、date-median及收据对象路径和字节数，以HEAD核对，禁止越出本轮前缀或改变归档策略。每日期最多16 MiB；固定控制及全期归约留4 GiB，覆盖已核对输出白名单和控制热镜像，全601日上界13.40 GiB，小于16 GiB任务预算。热目录8 GiB限制、账户配额检查和80 GiB账户余量继续执行。暂时HEAD/账户读取至多三次；权限、内容、字节或预算错误失败。Doris SQL不增加重试。

现场核对已有14日的产物及预算只需 **0.15秒**，0次LIST、0次SQL、0个新股票计算。签收观察先发布完成事实，再核空间；读取错误也保留该日期。取数或消费者失败后，公共调度器停止加载后续日期，guard外collector补写不可捕获退出的终态。[空间核账证明](2026-10-21-kernel-throughput-recovery-evidence/point-storage-proof.json)

## 函数级复用与准备阶段提速

| 入口 | 最终实现 |
| --- | --- |
| `ReplayPlan.from_events/from_tables`、`szse_visible_tables` | 共用规范事件；首撤索引一次生成，避免逐单pandas索引。继续使用原盘口状态机和数量账。 |
| `event_prestate_accel._prepare_episodes` | 固定开盘时刻在循环外解析。原压力股剖析发现约68.4万次时间解析及23.7万次pandas索引。 |
| `event_windows.attach_numeric_events` | 将已有紧凑只读数组能力放在公共模块，保留原导入接口；六核直接使用。 |
| `ChannelClosureEvidence.from_frame_groups`、`iter_channel_closed_inputs` | 直接接收逐股原输入块，唯一原生身份只组合频道、序号及成交双方引用的整数数组，稳定排序生成只读证据；共用窗口检查。重复身份或跨块类型不一致时，调用原完整表校验，保留逐字段冲突拒绝及相同重复计数。 |
| `DailyScheduler._run_streaming_plans`、历史六核runner | 单次全期调用复用跨日进程池；逐日观察收据、记录间隔和核账。 |
| 既有股票内共享分片及CPU名额 | 混合阶段最多12计算进程、parser4；单日频道证据完整后16计算进程、队列32、64 GiB工作估计。总guard16核/100 GiB，swap0。 |
| `QueryPlan.for_research`、`ObjectPublication` | 沿用单日范围页、账户SQL锁、显式闭合窗口、原生发布和日期收据恢复。 |

P75第一次冷跑三表取数65.54秒，73条分页SQL，返回1.88 GB；解析约1.69秒。每条SQL仍受单日条件、100万行/64 MiB边界及账户锁约束。整日输入剖析定位到DataFrame构建、复制及分组，闭合证据累计53.55秒；该值含剖析开销，不直接换算加速倍数。[输入剖析](2026-10-21-kernel-throughput-recovery-evidence/input-profile.json)

同一份真实内存输入的独立对照中，已发布参考函数的证据构造69.24秒，紧凑实现26.09秒；前者未计额外拼接完整三表的时间。全频道证据哈希、诊断和2889只股票的紧凑证明逐项精确一致，覆盖25,851,605行。原始行不持久化。[同输入证明](2026-10-21-kernel-throughput-recovery-evidence/closure-reference.json)

候选内核仍直接复用已验收的4/8/16进程分片与精确归约：压力股692,866,228候选，75.19/42.85/25.73秒，平均3.93/7.69/15.08核，16进程约每秒2693万候选。整日平均核数另行报告，不将局部满核套用到整日。[候选并行证据](2026-10-21-kernel-throughput-recovery-evidence/candidate-parallel-benchmark.json)

## 正确性、版本与恢复

最终普通、压力、02-08、P75日期按股票对齐后，**30个字段精确相同**：日期、股票、候选/撤单先行/换单先行三项计数、六核各自的中位数和正/零/缺失支持数，以及输入身份。候选指纹清单哈希相同。Linux最终相关回归164项通过；Windows对应本地批次113项通过。批次范围及平台不同，不相加。[Linux回归](2026-10-21-kernel-throughput-recovery-evidence/final-linux-tests.txt)

公共回放保持 `szse-matching-episodes-v6` 与 `szse-observable-immediate-residual-v1`，只依赖可观测消息。即时全额撤余投影及数量、引用、参考簿、排他截止等失败条件沿用 [合同与九股影响验收](2026-10-21-observable-immediate-residual.md)。历史v5的来源歧义拒绝回归显式绑定v5，v6仍覆盖不确定形态拒绝。

输入身份为 `open5m-native-sequence-input-v2`，绑定列、类型、值及闭合证据，按原生序号稳定排序，忽略传输行序和DataFrame索引。旧2024-12-30/000721输入身份差异未被证明仅由排序引起；旧原始行未保存，不越过签收检查。此前同一当前内存输入的参考准备对照、以及本次完整日输入身份对照分别保留证据。[准备参考](2026-10-21-kernel-throughput-recovery-evidence/fresh-preparation-pressure.json)

正式计算版本为 **`f11761af82e4f84feb83feddfe613e5cb736942f`**，科学源码身份为 **`cbde04994ea7c09b032bad4850b6b48af5e7a7ee1d362fd5b2a6e72b0a762e0e`**。本地提交、GitHub main推送、wangly main同步及实际启动分别核对。服务器同步时无运行引用，历史证据哈希通过；长跑期间不修改运行检出。本轮只导入同科学身份的新5日，旧v5的29日、早先v6的22日和前版15日材料保留，不跨科学身份签收。[同步](2026-10-21-kernel-throughput-recovery-evidence/current-server-sync.json) / [启动](2026-10-21-kernel-throughput-recovery-evidence/current-launch.json)

[配置及实际主会话记录](2026-10-21-kernel-throughput-recovery-evidence/current-model-audit.json)均为 `gpt-6.1-sol / xhigh`，本次没有子代理。任务沿用持久16 GiB、热8 GiB、系统盘50 MiB预算和64 GiB故障余量。诊断材料于2026-10-28复查；阶段结束核对实际保留量和自有暂存。六核全期归约、结构/F40、因子生产及模型训练不能据当前进度视为已完成。汇总证据的来源和字节SHA-256见 [证据清单](2026-10-21-kernel-throughput-recovery-evidence/manifest.json)。

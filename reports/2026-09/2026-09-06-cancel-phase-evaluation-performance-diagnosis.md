# 2024—2026Q2 撤单相位任务：评价进度与性能诊断

诊断日期：2026-09-06。范围为运行现场审计、代码追踪和有界合成探针。全历史业务计算保持暂停；未修改或部署业务代码，未同步两账户的研究结果。原始证据及可复现探针保存在同目录的 `2026-09-06-cancel-phase-evaluation-diagnosis-evidence/`。

当前延迟由任务选择和实现问题造成：启动了与研究合同不符的九类跨日标签构建；该入口将高频进度写入 S3FS，复现了显著的写入与锁等待；它还要等整个日期区间处理完成后才写标签分片。IC/Rank IC 评价尚未开始。另有独立阻塞：因子计算已支持 601 日，但评价、报告和封存链仍有 H1 限定。

用户记忆中的快速评价有原始证据支持：wenjie 的旧 5 分钟因子任务，354 日、495 列的评价成功运行耗时 226.587 秒。它与这次 9 个多小时的标签构建不是同一个阶段。

## 1. 当前进度

| 项目 | 已查证状态 |
|---|---|
| 撤单相位因子 | 601 日分片，1,719,612 个股票日；guard exit 0 |
| 因子任务 wall time | 8,504.379 秒，约 2 小时 21 分钟 44 秒 |
| 因子平均每日摊销 | 14.15 秒；这是完整运行的平均值，不是每一天都小于 30 秒的证明 |
| 因子资源 | 平均有效核 6.726；峰值内存约 5.17 GiB；scope/parent OOM 增量为 0 |
| 当前标签构建 | 已停止；第二次运行历时 34,613.011 秒，约 9 小时 36 分钟 53 秒 |
| 标签进度日志 | 60,693 条事件，13,292 个不同股票日有 stock_task_complete |
| 标签失败日志 | 0 条；不代表任务成功 |
| 标签日分片 | 0 |
| IC / Rank IC、完整标签对齐 | 尚未执行 |
| 报告、notebook、完整业务验收 | 尚未完成 |
| 最终封存 | RUN_SEAL.json 不存在；未同步到 wenjie |
| 暂存和进程 | 因子 scratch 为空；已停止标签构建，无匹配业务进程 |

本次检查读取了因子总 manifest、guard、目录清单和首尾等日分片样本，没有重新计算 601 日因子或重新执行全部逐值验收。601 日分片存在与最终研究任务验收完成是不同状态。

标签 guard 结束后记录 `guard_infrastructure_error`，原因为 scope 被停止后 `memory.events` 不再存在。这个退出记录是停止过程的结果，不能据此解释此前九小时的缓慢；也不能把它写成成功退出。

## 2. 首要错误：标签入口与研究合同不符

计划第 2.2 节及全历史配置要求：

`ret_intraday_vwap_0944_0945_from_d1_0935_last`

其含义为同日严格早于 09:35 的最后一笔有效成交价格，至 [09:44,09:45) 成交 VWAP 的收益。

实际执行命令中的入口是：

`scripts/build_labels_d1_1030.py --start 2024-01-02 --end 2026-06-30 --config 因子/algobench/configs/labels_d1_1030.yaml --extract-workers 8 --compute-workers 8 --parser-threads 1`

这个脚本的输出是 D1 10:30 到 D2/D3/D4 开盘、收盘和全天 VWAP 的九类跨日收益。其 FORMAL_RETURN_COLUMNS 不包含目标日内标签。因此，即使它成功跑完，产物也不能满足本任务的评价输入合同。

代码位置：

- `PLAN/2026-09-04-cancel-phase-2026h1-evaluation.md:34`：指定日内标签。
- `因子/algobench/configs/open5m_cancel_phase_2024_2026q2_v1.yaml`：全历史配置继续指定同一标签。
- `scripts/build_labels_d1_1030.py:27`：入口描述及配置。
- `因子/algobench/src/algobench/formal_labels.py:29`：九类跨日收益字段。
- `scripts/evaluate_open5m_cancel_phase_2026h1.py:95`：评价读取 LABEL 所指定的日内收益列。

RQData 日线 VWAP 审计通过，只能说明对应日线缓存的单位检查通过；不能证明本次日内标签已准备好。继续扩大这个任务或仅调整 worker，都会继续消耗时间计算错误的对象。

## 3. 已复现的性能问题：共享 S3FS 进度文件

两账户的 `hdd-store` 均为 `fuse.s3fs`，不是本地块设备文件系统。正式标签入口只传 `manifest_path` 调用 scheduler，没有传 `progress_hot_path`：

- `formal_label_pipeline.py:485`：`scheduler.run(plans, manifest_path=scheduler_manifest)`。
- `snapshot/scheduler.py:726`：没有 hot path 时，worker 直接使用持久化 progress 路径。
- `snapshot/scheduler.py:2346` 起：每次进度事件构造 JSON 并写盘。
- `snapshot/scheduler.py:2391` 起：取得同一个兄弟 lock 文件的排他锁，再打开进度文件、seek、write、close。
- `snapshot/scheduler.py:2437`：`flock(..., LOCK_EX)`。

每个股票日正常至少写 stock_task_start、consumer_start、consumer_complete、stock_task_complete 四次。8 个 worker 争用同一个锁；S3FS 写入和关闭发生在锁内。增加 worker 不会使这段临界区并行。

### 3.1 同一个真实写入函数的合成复现

探针直接调用部署代码的 `_append_jsonl_payload`，没有另写一套模拟文件写入逻辑。使用新诊断文件，不修改原进度。以下是 8 个线程各写 4 条、共 32 条的结果；线程探针测试同一排他锁路径，不声称完全模拟进程调度与数据库负载。

| 文件位置及初始大小 | 32 次写入 wall time | 单次调用中位数（含等待） |
|---|---:|---:|
| 本地 /tmp，原进度大小副本 | 0.002784 秒 | 0.000223 秒 |
| S3FS，新小文件 | 1.533208 秒 | 0.258551 秒 |
| S3FS，21,535,824 字节进度副本 | 14.689648 秒 | 3.435898 秒 |

这证明当前写入路径在 S3FS 上显著变慢，并且本次大文件样本明显慢于小文件样本。具体底层上传/缓存机制没有抓取 S3FS 网络 trace，不将“每次必然全量重传”列为已证实结论。

另一个串行 12 条小文件探针：wangly 的 S3FS 用时 0.416 秒，wenjie 用时 0.510 秒；两台本地 /tmp 分别约 0.00020 和 0.00023 秒。小样本不能代表整机性能，但没有支持“wangly 特有的数值计算退化”，反而显示两台都会受相同路径影响。

### 3.2 调用真实 consumer，分开计算与进度

使用 20,000 行合成成交，直接调用当前 `FormalLabelPriceConsumer` 与 `_run_code_consumers`，在内存中包裹计时；没有数据库查询。

| 模式 | 总耗时 | 价格 consumer 耗时 | 进度写入耗时 |
|---|---:|---:|---:|
| 不写进度 | 0.009836 秒 | 0.009276 秒 | 0 |
| 本地进度 | 0.006241 秒 | 0.005480 秒 | 0.000173 秒 |
| S3FS 大文件进度 | 1.173741 秒 | 0.006689 秒 | 1.166375 秒 |

最后一行约 99.4% 的总时间落在四次进度写入中。这是有界合成探针的比例，不是对完整九小时任务的 CPU/等待时间分解。

日志中的 `consumer_complete.elapsed_seconds` 也不能直接当作纯标签算法耗时：计时在 `consumer_start` 进度写入之前开始。因此此前观察到的几秒级 consumer 耗时，包含进度锁和文件操作；仅凭该字段归因到 pandas 或价格公式会误判。

### 3.3 原运行中的恶化趋势

以下只统计第二次启动后的事件，排除了第一次尝试的重复记录。时间范围为当日首个事件到最后一个事件，不等同于完整数据库提取加计算的单日端到端计时。

| 日期 | 已完成股票日 | 成交行数 | 当日事件跨度 | stock_task 耗时中位数 |
|---|---:|---:|---:|---:|
| 2024-01-02 | 2,834 | 45,292,131 | 64.02 分钟 | 6.28 秒 |
| 2024-01-03 | 2,834 | 43,760,450 | 86.03 分钟 | 8.49 秒 |
| 2024-01-04 | 2,834 | 39,880,434 | 133.50 分钟 | 14.64 秒 |
| 2024-01-05 | 2,835 | 42,721,024 | 168.21 分钟 | 17.95 秒 |
| 2024-01-08（未完成） | 1,955 | 37,290,026 | 121.24 分钟 | 19.11 秒 |

股票数和成交行数相近，耗时随累积进度文件增长而上升，与写入探针相符。整个慢任务已停止，原 guard 未保住完整资源时间序列，不能进一步声称九小时中精确多少百分比属于 I/O、数据库或计算。

主因子任务已经把 progress 放在 `/tmp/open5m-cancel-phase.7koGfD/progress.json`，结束后才复制到持久输出。相同账户中因子计算快而标签入口慢，在代码路径上有明确区别。

## 4. 额外开销与无效恢复

### 4.1 全天成交读取和多余 VWAP

`formal_label_pipeline.py:449` 创建 `QueryPlan.create(day, ..., tables=("trade",))`，没有传时间上界或分段区间，因此走全天成交提取。

`FormalLabelPriceConsumer.include_full_day_vwap` 默认 True，实际实例化没有根据 `vwap_source="rqdata"` 关闭它。每只股票既提取 10:30 前最后价，又聚合 Doris 全天 VWAP；但结果装配在 rqdata 模式不使用 Doris VWAP。两项操作还分别调用去重函数，重复构造 DataFrame。

这部分是可由代码证明的多余工作，但不将它的耗时占比与 S3FS 锁等待混为一谈。本任务本来就不需要九类跨日标签，因此应先纠正入口。

已有日内标签构建器能够下推两个成交区间：严格早于 09:35，以及 [09:44,09:45)。锚点可能需要早于 09:30 的合法上下文，不能简单为了速度把下界硬改为 09:30。

### 4.2 进度日志没有保存计算 payload

`run_formal_label_build` 要先等 `scheduler.run` 返回全部日期的结果，再收集 task.payload，最后才逐日写 parquet 和 manifest。没有使用 scheduler 已有的 `on_day_complete` 回调。

因此，即使前四天已经有股票级完成日志，磁盘仍然没有四天的完整标签分片。暂停后备份的 JSONL 字段只有日期、代码、状态、行数、计时及少量 details，不含提取出的价格或收益。它是运行证据，不是可恢复价格结果的检查点。新增恢复代码无法从缺少数值的日志中还原已经退出进程的内存。

本次因子日分片不受影响。错误标签任务的日志也仍有诊断价值，但 13,292 不应再汇报成“可直接接着算的标签结果数”。

### 4.3 已有公共能力没有被入口采用

当前 `DailyScheduler.run` 已提供：

- `progress_hot_path` 和低频持久化 checkpoint。
- `on_day_complete`。
- 成功 payload 的相关保留选项。

`formal_panel.py:149` 的调度适配已传本地进度路径；其日完成逻辑调用标签 finalizer 并写当日分片。独立正式标签入口没有采用这些能力。

独立 `intraday_label_pipeline.py` 虽然使用正确时间窗，但仍有“只传 manifest_path、整段 run 返回后再装配”的结构。后续不能仅替换脚本名就直接重启全历史。

## 5. 两台服务器的实际差异

| 检查项 | wangly | wenjie |
|---|---|---|
| 主机 | dataserver-2 | dataserver-1 |
| CPU 型号 | AMD EPYC 9335 | AMD EPYC 9335 |
| 系统逻辑 CPU / 当前 affinity | 128 / 128 | 128 / 128 |
| 账户 cpu.max | 1600000 / 100000，即 16 核配额 | 相同 |
| memory.high / memory.max | 120 / 128 GiB | 相同 |
| Python | 3.14.4 | 3.14.4 |
| numpy / pandas | 2.4.6 / 2.3.3 | 相同 |
| pyarrow / numba / scipy | 25.0.0 / 0.66.0 / 1.18.0 | 相同 |
| output、scratch 文件系统 | fuse.s3fs | fuse.s3fs |
| 当前 checkout | 104450fe7f4cf56aa316ca268e6dd681f6239c49，clean | 567bbb037e5b83065419ce58936f11ef953f93fa，clean |
| 当前 scheduler、正式标签核心、server-env.sh 哈希 | 与 wenjie 相同 | 与 wangly 相同 |

两台当前完整 Git revision 不同；不能说代码完全相同。但与本次瓶颈直接相关的四个文件哈希一致，脚本差异是增加 `--output-root` 参数。没有发现足以解释数小时延迟的 Python 主版本或核心依赖版本差异。

这里没有进行完整依赖锁审计、同日期同数据的数据库吞吐比较、长期宿主机竞争采样，也没有恢复重任务。当前证据足以证明入口和进度写入问题，不能据此宣称两机所有性能特征完全一致。

## 6. wenjie 的快速评价如何实现

历史正式任务业务 revision：

`f2bd015f7b72fb6162d4c113b6163c25827061f2`

历史 EVALUATION_RESULT.json：日期 2025-01-02 至 2026-06-30，354 日、495 列、175,230 条 daily_ic，标签为本任务指定的 09:35→09:44–09:45 日内收益。

评价 guard：exit 0，wall 226.5873097917065 秒，平均有效核 0.878，峰值内存约 9.31 GiB，无 OOM。

历史标签 manifest 记录 `raw_extraction_shared=true`，consumer 顺序为因子 consumer、日内标签 consumer；标签按日存成 parquet，评价入口只读取因子和标签日表并计算相关及汇总。这解释了用户看到的短评价时间：准备标签的工作已在之前完成。

本次 phase-only 因子链严格只读取因子所需信息，主输出是 date、code、24 个因子值，不包含标签需要的 09:44–09:45 成交价格。因子完工之后还要补标签或验证复用标签；这个依赖在启动之前应当列清。

不能根据旧任务的 226.6 秒承诺新任务全流程必然在 30 秒完成。本次 601×24=14,424 个因子日相关统计量，比旧任务 354×495=175,230 少，但读盘、校验、补充相关矩阵和报告并不严格按此比例缩放。本报告不提供新的全历史完成时间机械外推。

## 7. 可复用历史结果的范围

已定位旧任务的 354 个日内标签分片。它们全部属于本次 601 日范围。

抽查 2025-01-02、2026-06-30：

- label family、return column 与本任务一致。
- 旧标签股票集合与本次因子日 manifest 的 codes 一致。
- Parquet SHA-256 与历史 manifest 记录一致。
- 标签时间窗、锚点、目标和源字段在 manifest 中有记录。

这属于候选结果的抽样核验，没有把 354 日全部验收通过。复用前仍须逐日验证代码/标签语义、输入身份、去重及缺失规则、股票集合和哈希；只看同名列不够。

相对于这批已定位历史文件，日期差集为：

- 2024 年 242 日。
- 2026-03-23 至 2026-03-27，共 5 日。

旧任务缺少这 5 日，本任务明确要求纳入。不能从旧评价复制日期排除规则。差集不代表已经穷尽 wenjie 所有其他运行目录，其他合约一致的产物仍可另行审计。

遵守用户要求，本次没有把旧标签跨账户同步到 wangly。后续若选择同步候选标签，需要用户明确授权结果同步；在获得授权前也可在 wangly 只补建正确合同的标签。

## 8. 601 日评价链尚未适配完成

直接对当前真实 factor run manifest 调用 `evaluate_run`，在 0.026854 秒内得到：

`ValueError: H1 requires all 116 accepted L1 trading dates including March 23-27`

异常发生于读取标签和创建评价输出之前，没有运行评价计算。

已定位的问题：

1. `evaluate_open5m_cancel_phase_2026h1.py:85` 调用 `validate_dates(run["dates"])`，没有传 full_history，仍要求 116 日。
2. 同文件 `evaluate_frames` 只生成 2026H1、2026Q1、2026Q2 和 2026 年 1—6 月汇总。只绕过日期校验会让 2024、2025 数据缺少相应期间汇总。
3. `build_open5m_cancel_phase_report.py` 的标题、116 日描述、报告文件名和 notebook 文案写死 H1。
4. `build_open5m_cancel_phase_result.py` 函数部分接受 full_history_evaluation，但 CLI choices 没有该值；schema、结果文件名和若干字段仍沿用 H1。
5. `finalize_open5m_cancel_phase_run.py` 的 RUN_SEAL 及 formal-results 入口分支只对 h1_evaluation 生效，并校验 H1 项目路径。把 full-history mode 传入函数也不会自动得到完整全历史封存合同。

这是一组正确性与完成度问题，不是已执行评价“算得慢”。应该先用真实 601 日 manifest 做入口预检，再处理期间汇总、结果元数据和封存，不能等重标签任务结束后才发现这些阻塞。

## 9. 修复顺序与验收要求

1. **固定业务入口**：从同一个运行合同取得 label、dates、universe；在调度和数据库查询前断言标签构建器确实输出目标列。错误标签必须立即失败。
2. **确定标签来源**：先生成已有标签验收清单及缺失日期；复用满足合同的产物，缺失部分只查询必要成交区间。
3. **修复高频进度**：本地独占 hot root、单写入者或有界事件归并、低频持久化；不能简单去掉 flock 后继续让多个 worker 写 S3FS。
4. **实现真正恢复**：成功日立即原子提交 parquet、manifest、完成标记；长日如需股票级恢复，要持久化带身份和合同指纹的价格 payload。状态日志不代替数据。
5. **补齐全历史评价和产物合同**：601 日、全区间/年度/季度/月度结果、notebook、result schema、封存路径和同步状态一致。
6. **分别测量标签与评价**：先做单日全 universe 的正确性和性能验收，再进入全区间。要拆开数据库、解析、价格计算、排队、progress、分片提交及 IC 统计计时。
7. **端到端验证**：不得改标签含义、减少股票、排除 2026-03-23 至 03-27、填零或复用未经验证的结果来取得速度。

不优先增加 worker、不调整 100G 资源合同、不因版本差异就重装环境。这些动作没有针对已复现的入口和文件锁问题。

## 10. 版本、默认值与证据路径

版本应分别记录：

- 因子业务运行 revision：`e4f11f94037461d26be50554cebed2b7938f181c`。
- 慢标签业务运行 revision：`104450fe7f4cf56aa316ca268e6dd681f6239c49`。
- 诊断时 wangly HEAD：`104450fe7f4cf56aa316ca268e6dd681f6239c49`，clean。
- 诊断时 wenjie HEAD：`567bbb037e5b83065419ce58936f11ef953f93fa`，clean。
- 分析开始时本地 HEAD：`104450fe7f4cf56aa316ca268e6dd681f6239c49`，branch main；CONTEXT.md 及已有未跟踪材料保留。
- 历史评价业务 revision：`f2bd015f7b72fb6162d4c113b6163c25827061f2`。
- 本报告和诊断证据的提交只更新文档，不改变上述业务 revision，也不部署到服务器。

本地规范路径 `D:\MG\！Internship\26 Summer\❗思瑞投资` 是指向当前 `D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资` 的 Junction，两种路径访问同一工作副本。

慢任务由执行端采用的参数包括 extract-workers=8、compute-workers=8、parser-threads=1、stock-day-progress=True、include_full_day_vwap=True、watchdog=3600 秒；没有看到用户逐项批准这些实现默认值的记录。100G、全时段和暂停要求来自用户。诊断探针的 20,000 合成行、8 线程和 4 次写入是诊断规模，不是正式研究配置。

定义以下路径简写，便于核查：

- W：`/home/wangly/hdd-store/outputs/sirui`
- F：`W/published/open5m-cancel-phase-2024-2026q2/open5m-cancel-phase-2024-2026q2-e4f11f940374-20260905T122117Z`
- L：`W/algobench/labels_d1_1030`
- D：`W/diagnostics/2026-09-06-label-performance`
- H：`/home/wenjie/hdd-store/outputs/sirui/open5m_count_proxy_bank/open5m_full_history_20250102_20260630_20260808T205904CST_f80a443`

| 证据 | 路径 |
|---|---|
| 因子日分片、总 manifest | F/panel/days；F/panel/run_manifest.json |
| 因子 launcher、日志、guard | F/launcher.sh；F/launcher.log；F/formal.log；F/guard_manifest.json |
| 因子 scratch | /home/wangly/hdd-store/scratch/sirui/open5m-cancel-phase-2024-2026q2-e4f11f940374-20260905T122117Z |
| 标签日志 | L/build.formal.log；L/build-fast.formal.log；L/build-fast.launcher.log |
| 原始标签进度 | L/scheduler/scheduler_manifest_2024-01-02_2026-06-30_05ad3e357dcb.progress.jsonl |
| 暂停备份 | L/checkpoints/paused-20260906T015834Z/pause_checkpoint.json |
| 标签实际 guard JSON | W/algobench/reports/guard/label-build-2024-2026q2-fast_20260905T162141Z_275c739c88e6443c8d18d7f2eb3ac73d.json |
| 大文件写入探针 | D/sized-probe-1788673143297421424.json |
| consumer 分解探针 | D/consumer-probe-1788673266124688235.json |
| 评价日期合同探针 | D/evaluator-contract-probe.json |
| 历史评价结果 | H/evaluation/EVALUATION_RESULT.json |
| 历史评价 guard | /home/wenjie/hdd-store/outputs/sirui/algobench/reports/guard/open5m_proxy_bank_evaluation_resume_f2bd015f7b72_20260809T154627Z_09f199e17e0c464f85d211f027782ec8.json |
| 历史标签 | H/output/intraday_labels/intraday_vwap_0944_0945_from_0935_v1/shards |
| 本地证据 | 2026-09-06-cancel-phase-evaluation-diagnosis-evidence/snapshot.json、probe_*.py、SHA256SUMS |

小文件探针在两台主机各有独立诊断目录；准确文件名、哈希、完整版本和抽样 manifest 见 snapshot.json。SHA256SUMS 用于证据完整性检查，不替代标签合同与业务正确性验证。

复现脚本须从对应服务器 clean checkout 运行，先加载 scripts/server-env.sh。代码在本地保存，通过单引号 PowerShell here-string 或标准输入送入服务器 Python；不写服务器 checkout。探针只创建独立诊断数据。原始输出、scratch、guard、暂停备份均保留；业务计算和自动监控保持停止。

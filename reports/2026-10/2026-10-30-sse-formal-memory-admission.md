# 沪市正式定参的共享内存准入

任务使用 `17e9a30313398c4799b308644e207b0b60343889` 完成 601 日核采集，核阶段墙钟 15,205.987826 秒、CPU 196,460.640825 秒，冻结耗时 127.327775 秒。结构阶段首批六日在途时退出，guard 退出码 1、原因 `command_nonzero_exit`，scope 内存峰值 81,610,199,040 字节，约 76.01 GiB。最终参数包尚未签收，已签收的核参数及 601 日收据保留。

原始入口 `run_sse_adapter_acceptance.pool_run` 在 scope 达到 76 GiB 时暂停派发；当本日没有在途 future 时直接抛出 `MemoryError`。多个日期共用 scope 时，本日没有 future 不代表账户没有其他计算可以释放内存。首批五份失败明细只有后续取消，未记录实际股票异常；第六日已经生成 1,488 份 F40 派生源，但没有日级失败收据。共享停止信号使后续取消消息掩盖了最先退出的日期。这些现场证据支持优先验证瞬时内存准入问题，不能仅凭峰值声称已完整捕获原始异常。

## 开发前复用评核

| 函数或接口 | 实现、调用及决定 |
| --- | --- |
| `run_sse_adapter_acceptance.pool_run` | `Calibration.collect_day` 和频道、身份计算共用的有界工作池；保留 76 GiB 派发线、预算与专用池拒绝规则，只修正借用共享池时的暂态处理 |
| `StockExecutor.shared` | 已有 `SharedCompute`，统一记录并限制 16 核、64 GiB 计算预留；继续复用，不增加另一套调度器 |
| `ResourceLedger.snapshot` | 当前任务所有日期使用同一账本；检查是否确有其他活动租约，作为等待可能释放内存的依据 |
| `SharedCompute.wait_change` | 已有有界条件等待；复用等待行为，预算继续由 `pool_run` 控制 |
| `Calibration.accepted / references` | 续跑逐份验证核收据和载荷，科学身份相同才允许复用；不得重算已通过的 601 日核采集 |

验收在实际 `pool_run → StockExecutor → SharedCompute → ResourceLedger` 调用边界构造 76 GiB 暂态，确认等待后继续完成；同时核对专用池在无可释放工作时仍拒绝、长期占用受原预算限制。科学函数、参数、股票池、76 GiB 派发线和 100 GiB guard 均不调整。真实恢复还需在原正式根核对身份与日级签收。

## 验证

实际调用链的暂态准入与预算检查在修正前分别触发 `MemoryError`；四项定向回归通过。在 `17e9a303` 独立检出上，沪市校准、适配器和日流水线相关检查为 **77 项通过、4 项按平台跳过**。专用池保留拒绝；共享池等待受原阶段预算限制，并按下文的生命周期释放空闲进程。日进程在设置共享停止信号前记录日期、原始异常和堆栈，便于按原始原因恢复。

业务库的科学源码 SHA 仍为 `b9d1dbf73ece562681f1ffada6ee2fef3effd4da3aa7355dd7b89cda5bc8c854`；同一 Python 解释器下，协调器科学 AST 与 `17e9a303` 相同。没有修改参数、打分或匹配选择规则。验收日志见 [定向失败复现](2026-10-30-sse-memory-admission-evidence/red.log) 和 [原版回归](2026-10-30-sse-memory-admission-evidence/regression.log)。跨 Python 版本的 AST 文本摘要由服务器当前解释器另行核对。

wenjie 的 Python 3.14 已确认科学源码身份不变，协调器科学 SHA 仍为 `845f8ea37ae1565ebf71b448bc0155288f446dd0b8f9d8f2c6f664e62d78ffff`。同组 Linux 验收为 81 项通过，测试 guard 正常退出。修正提交 `8d774eba2517932ce80c12e8e099429d56eb6831` 已从 GitHub 分发，并于 2026-10-30 04:49:37 在原正式目录续跑；核阶段使用既有签收材料恢复，验收详见 [续跑凭证](2026-10-29-sse-17e9a303-formal-calibration-evidence/resume-02-startup.json)。

## 续跑容量口径

容量准入使用同一结果根中实际保留的字节，以及对应收据覆盖的日期数进行外推。续跑本轮刚交接的日期数可以小于已经保留的日期数，不能将全目录 601 日字节除以本轮刚交接的 5 日。未签收的支持或失败载荷继续计入占用，但不能增加日期覆盖。5 GB 核包络、320 GB 结构包络及全账户保守余量保持不变。

直接复用 `Calibration.capacity` 的既有盘点与准入、`reconcile_capacity_inventory` 的身份核对和 `storage_forecast` 的外推公式；仅将外推分母改为当前日历与 codec 下的已保留收据日期数，并保存 `forecast_coverage_dates`。没有新增另一套存储扫描器，也未调整输出契约。

完整 `Calibration.capacity` 的回归覆盖 5、42、601 日已保留材料但本轮只交接 5 日，以及未签收材料不能充作覆盖日期的情形。修正前 42、601 日场景触发与正式恢复相同的空间误报，修正后通过；本地相关检查 60 项通过、2 项平台跳过，Linux 85 项全部通过。[失败复现](2026-10-30-sse-memory-admission-evidence/capacity-red.log)及[原版回归](2026-10-30-sse-memory-admission-evidence/capacity-regression.log)保存验收结果。

提交 `0ba257978ad65cb3cc5e446a70852212ec8365f1` 在前一运行修正上增加容量恢复处理，仍保持 `17e9a303` 的科学源码与协调器身份。GitHub 发布、wenjie 拉取和精确 SHA 已核对。2026-10-30 05:01:06 再次恢复，实际启动准入以 601 个已保留收据日期计量，核材料外推 3,254,719,958 字节，低于 5 GB 包络；全账户保守峰值 572,934,636,514 字节，低于硬限。参数和核数据没有重算。

## 空闲工作池的内存释放

结构阶段已经签收 190 日后，2024-10-21 起的在途日记录了完整 `MemoryError`。2026-10-30 06:56:46 退出，scope 峰值 82,636,124,160 字节，约 76.96 GiB，没有系统 OOM。仅等待活动租约不足以覆盖空闲子进程仍保留分配器内存的情况。

复用 `StockExecutor` 的资源账本、原 `ProcessPoolExecutor` 配置及 `SharedCompute` 准入。在本日没有在途 future、共享账本也没有活动租约时，关闭本日空闲工作池；后续任务从同一父进程的 `STATE` 按原 worker 数、进程上下文与 initializer 重建。已经返回父进程的结果保留。临时替换池在本次借用结束时关闭，原创建者仍负责原池的生命周期。该路径不得越过 76 GiB 派发线和 100 GiB 上限；等待仍受原阶段预算限制。

回归在实际 `pool_run → StockExecutor` 调用处覆盖同一日先完成一项任务、内存阻塞后重建并完成后续任务；真实子进程身份（PID 与创建时间）必须改变，旧池和替换池均退出，initializer 传入值、结果值和资源租约不变。同时验证没有进展时不会反复创建子进程，专用池仍直接拒绝超额输入。

`03d0213eaa01786bbd6540caf351c4e0000072aa` 已合入 GitHub main，wenjie 检出并核对该 SHA。原版科学源码及协调器科学 SHA 保持不变。本地原版回归 83 项通过、4 项平台跳过，Linux 87 项全部通过；[失败复现](2026-10-30-sse-memory-admission-evidence/idle-pool-red.log)和[回归](2026-10-30-sse-memory-admission-evidence/idle-pool-regression.log)包含真实子进程检查。07:38:12 在原目录恢复，复用 601 个核日期和 190 个结构日期；后续日级 timing 保存 `memory_pool_recycles` 和 `memory_admission_wait_seconds`，用于核对实际回收及成本。

原失败范围的六份正式结构收据已逐份回读，程序错误均为零。2024-10-23 的 `timing.compute` 实际记录一次工作池回收，内存准入等待 0.558549 秒；同组其他日期等待约 4.06–35.49 秒后完成。[现场回收证据](2026-10-29-sse-17e9a303-formal-calibration-evidence/idle-pool-live-recovery.json)保存日期、版本、收据哈希、计数与原始 timing 字段。

## 全期包络与剩余待写量

全期包络已经包含本任务保留量，不能在账户占用上同时追加“已写量＋完整包络”。`_open5m_t1_storage.capacity` 和 `run_corrected344_factor_production.capacity` 已使用固定账户基数、实际保留量及剩余待写量：`max(账户摘要, 基数＋本任务保留量)＋全期包络－本任务保留量＋临时与故障余量`。复用这一既有计算，统一 T1 与沪市的账户峰值投影；各流程仍保留自己的包络及停止条件。

沪市的账户基数从原准入记录获取，保存为绑定账户、配额、结果根和运行身份的签名侧车。后续核验及续跑复用这份基数；实时账户摘要增长仍进入 `max`。侧车缺失、身份改变或配额变化均拒绝，而非重置基数。325 GB 全期包络、8 GB 临时预算和 64 GB 故障余量不变。该修正按离线回归与发布流程准备，活动检出在运行引用结束前保持其版本。

`5118eddf` 已合入并推送 GitHub main，本地原版回归 118 项通过、4 项按平台跳过，科学源码和协调器科学 AST 与 `17e9a303` 相同。检查覆盖约 100 GB 已保留材料、不同实时账户摘要、外部增长仍拒绝，以及侧车的续跑、身份、配额、内容和缺失检查。[容量误报复现](2026-10-30-sse-memory-admission-evidence/account-envelope-red.log)及[原版回归](2026-10-30-sse-memory-admission-evidence/account-envelope-regression.log)保存结果。截至发布时，服务器活动版本仍为 `03d0213e`，该项修正尚未在服务器运行。

10:18:35 的正式终态复现同一重复计量：账户摘要 194,910,794,364 字节、保留量 53,750,056,448 字节，旧投影 645,660,850,812 字节触发硬限。版本 `5118eddfed9be94a12c447aa4f123e4043dbabaf` 已从 GitHub 同步至任务检出，122 项 Linux 检查通过，科学身份不变。10:42:23 在原根续跑，签名基数沿用 179,330,507,887 字节，准入峰值 576,330,507,887 字节；限额与故障余量保持原值。

## 日级签收与容量快照

容量盘点复用 `Calibration.capacity → reconcile_capacity_inventory → measure_registered_artifacts`。逐日发布继续使用 `publish_file` 的 SHA 回读和 `iter_days` 的日级签收；子进程的发布登记不共享给父进程。续跑时，原快照中的未签收日文件可以被重新生成，在首份新收据进入快照前属于在途材料；已签收日文件的身份保持不可变。容量检查需计入这两类材料的实际字节，同时保留账户、路径、属主、文件类型及已签收对象身份校验。

实现范围限定在容量快照的状态分类与既有核对入口：以快照中的日收据识别已签收日期，只允许当前日历内未签收日的原有文件更新；新快照出现收据后恢复不可变检查。回归覆盖未签收日的归档重建、其他在途日继续增长、实际总量计入，以及签收后再次改变身份必须失败。科学计算、日级载荷 SHA、已签收结果、包络和硬配额均不改动。

本次独立验证检出为 `D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资\.artifacts\sse17-capacity-publication-01a1885a`，用于固定 `5118eddf` 的原版依赖，归属本定参启动与监控任务；成果进入 main 并发布后清理。

正式归档已在服务器完整回读，80,564,694 字节的 SHA-256 与签名收据一致；[证据](2026-10-29-sse-17e9a303-formal-calibration-evidence/resume-05-archive-proof.json) 绑定日期、执行版本和原始引用。控制修正 `a41de8182af16fac1320525e7c62139ffda23848` 已发布并同步，本地原版回归 122 项通过、4 项平台跳过，Linux 126 项通过，科学身份保持不变。[失败复现](2026-10-30-sse-memory-admission-evidence/unaccepted-capacity-red.log)和[原版回归](2026-10-30-sse-memory-admission-evidence/unaccepted-capacity-regression.log)覆盖签收前增长与签收后不可变检查。12:21:55 在原目录恢复，复用 601 个核日期和 400 个结构日期。

## F40 阶段间的父进程回收

F40 的 `episode`、`anchor`、`cost` 已完成，`match_1` 在 2026-10-30 16:51:14 达到 100 GiB，被 guard 结束，退出码 137，`memory.max` 事件增加 7，OOM 事件为零。已签收 192 日匹配结果，支持文件合计 166,400 字节。抽查首日与 2024-09-30 的进程 RSS 高水位均约 24.5–24.8 GiB，包含 fork 共享页，不能相加作为物理占用。

复用 `calibrate_f40_stages` 现有 `stage_admission` 接口及 `formal_worker_memory.reclaim_worker_memory`：阶段结束已释放支持数组并关闭工作池，后续池创建前在父进程回收 GC、Arrow 池和 glibc 空闲页。该入口只回收无引用内存，不更改参数、阶段支持、分位数、进程预算或 100 GiB 上限。按正式续跑直接复用已签收阶段，每个池创建前保存 RSS、scope 内存和实际回收量，避免另跑一遍全期诊断。回收后 scope 须低于 32 GiB，为既有 48 GiB 图预算、16×512 MiB 候选缓存、8 GiB 输入缓存和至少 4 GiB 辅助空间留位；否则停止派发。回归核对四阶段参数及分位数不变、回收发生在建池之前，并验证超额时不创建工作池。

首个 F40 池创建前另复用同模块的 `freeze_shared_runtime`，只执行一次。父进程的 601 日核与结构收据、源清单会跨阶段保留，worker 不消费这些常驻对象；冻结 GC 常驻代避免子进程遍历这些继承对象而触发写时复制。后续各阶段仍使用正常 GC 与空闲页回收，不重复冻结新业务对象。该机制与 RSS 包含大量共享页、匹配支持仅 166 KB 的现场一致；实际效果由正式阶段准入记录及后续 scope 占用核对。

核收据的逐股摘要在 `freeze_kernels` 后已无计算消费者；后续只有 `capacity` 读取其 `phase/date/artifacts`。进入 F40 前保留这三项引用并释放内存中的完整核收据，原签名文件仍在结果根完整保留。`profile_daily_only` 在此之前返回，日剖析所需收据哈希保持原样；结构冻结继续使用完整结构收据。该依赖核对使内存释放发生在最终消费者之后。

## 匹配 worker 的任务后驻留

父进程回收已实测：匹配建池前 scope 从 17.50 GiB 降至 2.46 GiB，但工作池在 2024-11-29 再次触及 100 GiB。新 worker 的抽样 RSS 高水位中位数从 2024-11-01 的约 4.7 GiB 升至 11-27 的约 7.3 GiB，单进程峰值约 14.6 GiB；此高水位不能直接证明当前驻留，需补测任务完成后的 RSS。

有界对照复用 `profile_sse_f40_stocks.profile_stock`、`_matching_pool`、`_bounded_map`、`local_f40_sources` 及 `benchmark_sse_f40_encoding.prepared_source`，不重新查询 L2。现有 profiler 要求全期 COMPLETE，当前任务只有完整的单日匹配收据，因此增加显式单日证据入口：通过既有 `sse_f40_exactness.validate_stage_binding` 验证运行身份、日级事实与阶段身份、支持和审计哈希、prepared manifest 与归档；不把未完成全期声明为 COMPLETE。已有全期入口保持其验证。对照固定单日代表股及重股，在同一 worker 中重复，记录真实 RSS、CPU 和支持哈希；默认分配器与有界 arena/mmap/trim 设置必须逐项数值一致，才用于正式恢复。

`5f371e43df90f7b8fc41b89bde52d45e5a400907` 已合入并推送 main，服务器已核对该版本。原版回归为本地 124 项通过、4 项平台跳过，Linux 128 项通过；[回归](2026-10-30-sse-memory-admission-evidence/f40-stage-memory-regression.log)覆盖四阶段参数与分位数一致、首池前一次常驻冻结、后续阶段回收及超额不建池。17:13:06 从原根恢复，实际回收与物理占用继续通过阶段准入记录及 scope 核对。

`54f0d32b` 已发布并同步至任务检出，Windows 原版和合入检查、Linux 检查各 16 项通过；科学身份不变。实际 64 项任务对照的支持值、权重、计数、匹配身份及科学统计全部相同，任务后 RSS 中位数降低约 37.7%，最大值降低约 46.4%。本次仅需诊断入口回归和一次有界实际对照，正式计算代码与上一轮 128 项 Linux 验证相同，按检查比例规约不重复全套。19:35:48 正式续跑采用实测分配器环境，实际进程环境已回读核实；全期表现继续由正式 guard 和签收监控验收。

## 单图槽位申请的定位

第八轮的 48 GiB 图预算拒绝了不可行槽位请求，实际 scope 峰值仅 63.66 GiB。调用链为 `collect_f40_stage → _bind_f40_parameters/read_f40_prepared_source → _f40_side_groups → build_f40_candidates → _memory_slot → weighted_file_slots`。最小调用以 801,112,065 条边复现 49 槽请求对 48 槽容量的相同 ValueError；实际输入已由下文的正式 worker 探针确认，预算调整须先核对实际数组占用。

有界诊断复用已签收的 2025-08-12 匹配收据作为全期阶段参数凭证，目标 07-16 的事实仍由自己的完整日级事实收据绑定；复用 `validate_signed_day_stage`、`_load_sources`、`prepared_source`、`local_f40_sources`、`_bind_f40_parameters`、`read_f40_prepared_source`、`_f40_side_groups` 和 `build_f40_candidates`。只用既有候选 sink 计数并断言与 streamed_candidate_count 相同，不分配完整图、不发布匹配结果。用 `_memory_slot` 的实际调用捕获 required/capacity，不复制其估算公式。默认最多 16 只按输入规模选出的重股、16 个 CPU worker，单日解压上限 1 GiB、诊断输出上限 50 MiB；不查询 L2。既有 profiler 的入口要求目标日已有匹配收据，不能表示尚未签收日的独立计数，因此新增专用的计数诊断入口。

## 大图交易日的独占恢复

601 份预期日收据以原生 HEAD 核对后，匹配实际保留 389 日；2025-07-16 是较早的缺口，后面的日期已可先签收到 08-12。实际调用探针确认 `600930` 的 S 侧有 2,523,898,249 条保留边，原函数申请 151 个 1 GiB 槽，容量 48，required/capacity 均为 Python int；参数类型和 worker 预算读取不是原因。

复用原版 `F40Execution.matching_memory_bytes=0` 的独占文件锁模式，以及 `_initialize_f40_worker`、`_day_stage` 和全部原始候选、CSR、组件及赋值求解函数，在单 worker 中单独签收该日。全期主流程仍保留 16 worker 和原预算，随后只读取该日签收材料，不重复大图。原版没有外存 CSR 求解开关；候选外存只控制候选回放，不能降低最终 CSR 及目标数组的同时占用。

源码分配链显示，最坏同时持有图 CSR 的 float64/int64 两数组、目标 CSR 的 float64/int64 两数组、最大化时的负成本一数组，共每边 40 字节；该图约需 94.02 GiB。恢复准入另留 4 GiB 给输入、节点数组和运行时，合计约 98.02 GiB，仍由 100 GiB、swap 0 的 guard 约束。执行前须确认日级解压输入不超过 512 MiB、父 scope 回收后不超过 1 GiB，并验证计数探针的源身份、参数收据、prepared 身份及未探测股票的边数上界均覆盖本次输入；不能满足便拒绝。采用单 worker 是由这个实测大图的内存占用决定，其余日期继续使用原 16 核配置。

恢复脚本与计数诊断共用同一个已核验输入加载器，逐日签收仍直接调用原版 `_day_stage`。不修改科学库、不放宽候选门、不截断图，也不另写匹配器。正式 worker 调用探针会在加权准入前终止大图；低于加权阈值的小图可按原函数完成，但其匹配结果不发布。

恢复入口 `f0396042fd4048d1758f84ac7f5abae5d3828062` 已从 GitHub 同步至任务检出，Windows 与 Linux 各 24 项检查通过，科学源码 B9 与协调器科学 AST 均不变。22:00:14 启动单日恢复，实际准入的父 scope 为 172,662,784 字节、日级 prepared 文件合计 88,409,853 字节；预估峰值 105,250,897,256 字节（约 98.02 GiB），低于 100 GiB 上限。数组模型与实际资源分别保存，由独占 guard 和日收据核对。

23:12 完成单日签收，全部 2275 只股票的收据、支持与审计 SHA 回读通过；guard 正常退出，实际物理峰值 102,232,887,296 字节（95.21 GiB），低于 98.02 GiB 的含余量模型及 100 GiB 上限。独占任务墙钟 4319.602 秒、CPU 4312.563 秒，约 1.00 核；最大组件原赋值求解耗时 3353.413 秒。swap、OOM 和 memory.max 事件均为零，完整遥测及终态见正式运行报告中的签收证据。全期流程已于 23:13:35 按原 16 核配置恢复，直接复用该日签收材料。

## 全期结构支持的归约准入

第九轮在 2026-10-31 02:08:16 完成四个 F40 全期阶段后，因 `structural support exceeds shared reduction admission` 退出，命令退出码 1。每个阶段的日期哈希均覆盖 601 日；该轮 scope 峰值 74,373,255,168 字节，OOM、swap 和 memory.max 事件均为零。最后的结构冻结与运行参数验收尚待完成。

资源诊断复用 `read_day_receipt`、`check_signed`、`_archive_reader`、Arrow schema 元数据和原版 `support_memory_admission`，对全部 601 个已签收日包并行回读、校验 SHA 后提取描述符。16 个并行读取的输入上界限定为最大的 16 个日包合计小于 8 GiB，仍由 16 核、100 GiB、swap 0 的 guard 管理。原归约入口只报告整体拒绝，没有输出各支持的估计，因此以独立诊断入口保存逐日计数、逐支持原估算、源身份和实际资源记录。

F85 的原版 `_depth_statistics(include_stock_scales=False)` 每日读取股票支持，随后只保留归约后的组支持；相同成员的层级复用同一份日归约数组。资源模型需区分当日股票支持与全期已归约组支持，不能直接把全期股票支持计为同时驻留。具体超限项和模型取舍以完整描述符诊断结果验收。

收尾入口复用评核：直接使用 Calibration.references/freeze_structural/publish/capacity、build_sse_runtime、verify_sse_resolvers，读取已签收的核、结构与 F40 结果。cache_structural_calibration_runtime 只缓存安装依赖；既有 benchmark 的 same_bits 用于数值对照。新增脚本只承担阶段恢复和资源预留。

F85 601 日诊断原预留 131.91 GiB，股票支持总项数 1,093,811,788，日全市场支持合计 187,784,822。原 _depth_statistics 每天只保留 Main、STAR、全市场三份归约支持；相同成员层级共用数组。三份支持值域均为当日全市场支持的子集。因此预留回调仍调用原 support_memory_admission，只替换 128×全期股票项数为 128×日全市场项数之和；其余最大原始日、股票元数据、解码批次和固定余量全部保留，约 23.91 GiB。48 字节/项覆盖三份值和权重数组，其余预留覆盖最终精确合并与累计权重缓冲。回调消费原描述符生成器，保留完整 SHA 与固定 SSE 分组校验，退出上下文即恢复原函数。72 GiB 共享 ledger、100 GiB guard、科学库和协调器科学 AST 均不改动。

收尾前在首日、最大匹配日和末日比较原预留与新预留下的全部分位数、质量哈希及 F85 层级结果，要求逐位一致。全期收尾记录实际资源与源身份，不重算核、结构日包或 F40。新增比较及控制材料合计预算 50 MiB，冻结参数和验收收据作为持久消费者；日包沿用正式计划的复核保留期。

正式收尾验证通过：三日原版/候选对照 10.213 秒，全部分位数、质量哈希、F85 层级结果逐位相同。全期实际预留 `__depth__=25,668,337,664` 字节（23.91 GiB），其余九类与原函数完全相同；结构冻结 1125.346 秒、CPU 3317.779 秒，深度层级任务 CPU 881.771 秒。原版十类任务在 72 GiB ledger 下最高并发 6 项，深度层级的单任务尾部决定了本阶段约 2.95 核的平均利用率。100 GiB guard 的收尾实测峰值 29.51 GiB，正常退出且无 max/OOM/swap 事件。601 日、1,370,521 个股票日及四个 F40 全期阶段的正式验收全部通过，详见正式运行报告的最终验收收据。

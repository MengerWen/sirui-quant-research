# 2026-10-15 wangly 存储用途与审计保留核查

模型运算不需要把全部订单级审计明细长期保存。长期必需的是最终因子矩阵、冻结参数、数据与代码身份、科学验收凭证和仍在使用的恢复输入。逐订单明细用于重做细粒度审计及定位异常，应有明确保留范围和期限。当前实现把几乎所有日期的完整明细及大清单长期累积，持久输出预算没有随暂存上限一起约束。

本轮已确认并回收 **550 个 S3 对象、109,477,086,052 字节，约 109.48 GB**：可重建预测导出约 3.13 GB，F40 加工缓存约 106.35 GB。另清理约 3.43 GB tmpfs 诊断副本，二者不混计。**12:27:37 的 1 KiB 写入仍报 `XMinioAdminBucketQuotaExceeded`，存储尚未恢复。** 该结论来自普通对象实际写入，不是配额管理接口。原始 601 日任务继续暂停；2025-11-18 的完整持久化四分钟性能验收仍未通过。

## 已回收的导出

固定目录为 `outputs/sirui/published/grouped-calibration-precheck/szse-601d-01c7e85b-p8-20261008T174326Z/`。预测表包含 **42,990,300 行、六列**。

| 材料 | 字节 | 处置与依据 |
| --- | ---: | --- |
| `tables/predictions.csv` | 2,731,295,277 | 删除；从完整 checkpoint 重建后的字节数、SHA-256 与原文件完全相同 |
| `tables/predictions.parquet` | 400,052,535 | 删除；完整 SHA-256 与 checkpoint 相同 |
| `analysis_checkpoints/predictions/predictions.parquet` | 400,052,535 | 保留；恢复程序读取的完整预测表 |
| checkpoint manifest、RESULT、selected_predictions、输入 panel | — | 保留；未修改任务结果或恢复契约 |

预测 Parquet SHA-256 为 `83ffd3bbb27c79cde70577d80b866845889eb5be494da0b70f3ee7321ee52f6d`，CSV 为 `581b68eaed891dcdb804de46136b73bc76e95d85f6ac0e5749868f78c01e062e`。重建使用 pandas 2.3.3、PyArrow 25.0.0，每批 65,536 行，保留列序、UTF-8、LF 和浮点文本。恢复配方见 [保留方案](../../PLAN/2026-10-15-wangly-audit-retention.md)。

删除前核对任务完成状态、恢复清单、原文件与保留源的完整内容、普通 S3 版本状态、属主、固定白名单及整个任务目录的进程引用。删除使用 If-Match，逐对象检查缺失，最后再次完整回读保留源和控制记录。删除和最终保留验收分别记录，后置验收失败不会显示整体完成。

[重建证明](2026-10-15-wangly-audit-retention-evidence/prediction-exports-proof.json)、[最终回执](2026-10-15-wangly-audit-retention-evidence/prediction-exports-cleanup.json)、[删除清单](2026-10-15-wangly-audit-retention-evidence/prediction-exports-cleanup.plan.json)及[写入探针](2026-10-15-wangly-audit-retention-evidence/write-probe-after-prediction-exports.json)已保存。行情与预测明细没有导出公司服务器。

## 按用途确定保留条件

| 材料 | 用途 | 保留条件 |
| --- | --- | --- |
| 328 列矩阵、四源面板与小型来源审计 | 模型输入、来源和缺失值复核 | 长期保留；当前最终验收仍逐源检查 |
| 冻结参数、报价参考、证券范围、代码与数据身份 | 复现科学定义 | 长期保留；不能因文件旧或体积大就删除 |
| 已签收的逐日验收、COMMIT、来源哈希及科学比较 | 证明计算和发布完成 | 长期保留；不改写既有凭证 |
| 四类逐订单审计组件 | 重做逐订单验收、匹配追溯和异常定位 | 完整日签收后到期；正在使用的压力/基准对照及异常日暂存 |
| 大型 day manifest 与 telemetry | 深度验收、明细索引、排错 | 评估压缩及摘要契约；现有读取器仍依赖时不能直接删 |
| 校准的充分统计量、原始来源包及 episode 缓存 | 科学复核、重估参数、恢复计算 | 分开分析；充分统计量与缓存不能按相同目录名一并删除 |
| 已完成诊断的订单副本、导出及暂存 | 性能对照和临时传递 | 保存必要比较结果、配置与身份后回收；唯一基准和待用结果继续保护 |

`ReceiptStore.load/validate_receipt`、`ModelSources.merge`、模型数据读取器使用已提交面板及来源凭证。当前完整日最终验收还检查 old256 的 `FACTOR_BANK_RESULT.json`。因此，清理旧运行中间数据时必须保留这个被指针引用的验收文件。`verify_published_order_audits` 和 `day_bucket_committed` 的深度重验仍需要原始组件；删除唯一明细后，这项复核需要从原始数据重算，不能宣称复核能力毫无变化。

## 盘点口径

本轮复用另一存储扫描任务已保存的分页结果，按对象键合并、核对身份冲突，并扣除已经确认的删除回执。2026-10-15 11:18 的快照覆盖 **71,962 个对象、约 128.07 GB**，没有身份冲突；生产 old256 的 **72 个日期目录已完整列举**。这仍是观察下界，不能当作桶总量或全期预测。

该快照中，72 个生产日期的四类审计 Parquet 共 **71.42 GB**，日桶大清单约 **7.37 GB**。另有体积显著的压缩 telemetry；例如 2024-02-27 单份为 **157,721,034 字节**，不应在“其他文件”中忽略。

全部 273 个已发现日期的凭证核对已完成：271 日通过，2024-04-02、2025-02-17 未验收，继续保护。271 日凭证记录的四类审计组件合计 **300,064,813,550 字节**，其中响应模板约 174.44 GB、原始共识订单约 74.64 GB、F63 尺度比较约 33.56 GB、F40 匹配边约 17.43 GB。这里是通过完整哈希绑定的历史验收容量，不能冒充当前全部组件逐对象盘点。

另对这 271 日的两个大型控制对象逐项做当前 S3 HEAD：日桶 manifest 合计 **27,690,380,812 字节**，telemetry 合计 **42,564,174,674 字节**，无缺失或身份归属错误。[对象身份清单](2026-10-15-wangly-audit-retention-evidence/accepted-day-control-object-heads.json)区分当前大小与验收时的内容 SHA；本次容量统计未重新读取这些大对象的全部内容。三类材料合计约 370.32 GB，不能把其中的大清单与遥测算作模型数值矩阵。

完整明细可在日级验收后到期，正在使用的对照样本、异常或未验收日期另行保护。五个压力日和两个已验收基准日构成一个可选对照集合，共 13.47 GB；保留该集合时，其余 264 日的组件记录约 **286.59 GB**。固定保留这七个日期不是模型运行要求。唯一订单明细尚未删除，自动释放机制尚未接入。因子矩阵、全部参数、来源哈希、COMMIT、最终验收，以及 old256 的 `FACTOR_BANK_RESULT.json` 均在保护范围。[逐日核算](2026-10-15-wangly-audit-retention-evidence/accepted-audit-accounting.json)与[可选保留集合对应的候选范围](2026-10-15-wangly-audit-retention-evidence/audit-retention-candidates.json)已保存。

其他清理任务的删除属于其自己的回执，本轮没有重复计入 109.48 GB。生产输入记录包含 607 条引用，参数、报价参考、环境及续跑材料继续保护。生产前缀普通 `ListMultipartUploads` 返回空清单，没有据此推断整个桶都不存在未完成上传。

12:17 再次合并已保存分页、601 日缓存身份和最新删除回执后，[观察清单](2026-10-15-wangly-audit-retention-evidence/inventory-reconciliation-with-f40.json)覆盖 **112,442 个对象、461.94 GB**，334 个前缀完成，24 个前缀仍不完整，没有身份冲突。这包含约 202.62 GB 订单组件、147.75 GB 原始 F40 来源包、32.04 GB 尚存 episode 缓存、31.59 GB 遥测及 20.35 GB 日桶清单。缓存清理仍在进行；这份带时间的观察下界不能用于判断桶已降至任何配额以下。其他任务的删除只用于扣除观察值，不计入本任务新增回收。

## 代码、验证和临时材料

工具代码 `7a65861c1eec9f4245490f5adeccdd1fd6c28258` 已提交并在 GitHub main 核对；重建证明另以 `8dc7de91c3dbbbf233cf1b393e342451cb1fbaaa` 保存。Windows 与服务器 Linux 各通过 **32 项**相关检查，双代理只读审阅的阻断均已处理。证明进程耗时 **138.02 秒**、内存峰值 **968,110,080 字节**、swap 为零；这是大导出的完整内容校验，不是因子计算计时。

服务器主检出仍被既有扫描进程引用，未更新该检出。清理使用同一 Git 仓库的临时 detached 检出，运行前核对为已发布代码；任务完成后已删除该检出、测试数据和无用缓存。证明的 400 MB 暂存也已自动移除并复查。本轮最终系统盘 `quota -s` 为 **3693M / 9766M**，不代表 S3 用量。

上一轮 r16 临时计算已完成独立比较：2875 行、328 列的值和 NaN 位置与 r15 完全一致，科学证据 SHA-256 仍为 `c7cfbce2ad359680d97ec5a390bb0a6e6cf31b35141f62069848747ef61e6335`。完整命令计时 **321.31 秒**，未持久发布，不能用作四分钟验收成绩。[比较记录](2026-10-15-wangly-audit-retention-evidence/temporary-full-day-r16-comparison.json)已保存。

r15、r16 已完成比较的 business/work 目录共 340 个临时文件已回收：逻辑大小 **3,426,015,392 字节**，tmpfs 实际分配 **3,426,930,688 字节**。配置、日志、小型比较凭证及正式基准继续保留。[逐文件清单](2026-10-15-wangly-audit-retention-evidence/temporary-diagnostic-cleanup-plan.json)及[删除回执](2026-10-15-wangly-audit-retention-evidence/temporary-diagnostic-cleanup.json)保留完整哈希和路径检查。这项释放的是 tmpfs，不能计入 S3 回收。

## F40 加工缓存的生命周期

601 日现存身份和来源清单已逐项核对：加工 episode 归档 **116,870,471,680 字节**，对应原始来源归档 **147,503,298,560 字节**。前者从后者确定性生成；保留原始包和门槛即可恢复，不需要重新查询 Doris。2024-01-02 全部 2,834 个成员及 140,513,280 字节完整归档已逐字节重建，耗时 18.81 秒，[证明](2026-10-15-wangly-audit-retention-evidence/f40-cache-rebuild-canary.json)记录运行版本、依赖版本和完整 SHA。

已删除 **548 个缓存归档、106,345,738,240 字节**，计划 SHA-256 为 `0bc96c307c0c330bfb168dbfa75f67e66429b56bb90e71e7ffdfc0a9a3822e6d`。另外 53 日、10,524,733,440 字节缓存保留，覆盖既有恢复链的 45 个完整归档、压力日和基准日，包括正式普通日基准 2026-04-22。原始归档、prepared manifest、raw manifest、复用凭证、充分统计量、冻结参数及最终验收全部保留。[封存检查](2026-10-15-wangly-audit-retention-evidence/f40-seal-cache-reference-check.json)确认封存索引不直接列入 episode 归档。

[清理计划](2026-10-15-wangly-audit-retention-evidence/f40-cache-retirement-plan.json)先于执行保存；执行前逐归档完整检查原始包和目标 SHA、四份保留身份、两个 run 根目录的引用及封存状态，条件删除后记录回执，最后再次检查保留对象。[最终回执](2026-10-15-wangly-audit-retention-evidence/f40-cache-cleanup.json)的 `complete` 与 `retained_verified` 均为 true，全部目标缺失、保留来源身份及封存状态通过后置检查；[额外保留检查](2026-10-15-wangly-audit-retention-evidence/f40-cache-preserved-inputs.json)确认全部 53 日的五类对象身份匹配。

工具代码 `ce285ac19a764f72aadd5c95dcaf9c5ffa6a274c` 的 Windows、Linux 各 **53 项**相关检查通过。最多四路完整回读，删除及断点回执串行；预取后重新检查全部保留身份。[最终执行 scope](2026-10-15-wangly-audit-retention-evidence/f40-cache-cleanup-guard-metadata.json)正常退出，内存峰值 **141,873,152 字节**、swap 为零。此阶段以网络读回为主，平均有效 CPU 约 0.18 核，不将进程 IO 计数误当作网络吞吐。

[最终小写入探针](2026-10-15-wangly-audit-retention-evidence/write-probe-after-f40-final-verification.json)仍被桶配额拒绝，探针对象已确认不存在。用于执行的[临时检出](2026-10-15-wangly-audit-retention-evidence/f40-cache-worktree-cleanup.json)、两套 Linux 测试目录及四套 Windows 测试目录已移除。临时 guard 目录的 16 份原始 JSON 已按完整 SHA 复制至公司账户的持久元数据目录，再删除临时运行目录及 68 份字节码；[迁移回执](2026-10-15-wangly-audit-retention-evidence/guard-runtime-cleanup.json)保留原路径、归档路径和每份 SHA。原始行情、订单和预测明细均未导出公司服务器。

需要历史深度重跑时，先按保留方案中的配方恢复过期归档、核对原 SHA，再重新启用历史不可变复用入口。模型读取冻结参数和既有充分统计量不需要恢复缓存。

## 无损压缩与后续输出预算

对 2024-02-27 的一份正式 telemetry 做了有界无损对照，原 gzip 为 **157,721,034 字节**，解压后 **947,477,815 字节**。所有候选都完整解压并核对相同的正文 SHA-256，原对象未修改或删除，临时副本自动回收，未查询 Doris。

| 编码 | 输出字节 | 相对原 gzip 减少 | 编码线程 CPU 秒 |
| --- | ---: | ---: | ---: |
| gzip level 6 | 120,359,465 | 23.69% | 10.87 |
| zstd level 1 | 88,157,915 | 44.11% | 2.64 |
| zstd level 3 | 83,438,945 | 47.10% | 3.06 |

[样本记录](2026-10-15-wangly-audit-retention-evidence/telemetry-lossless-compression-sample.json)保留原文件身份、完整 SHA、正文 SHA、编码设置和校验结果。CPU 秒包含源 gzip 解压；三个候选在四核 guard 内并行运行，不能当作完整日流水线提速证明。单个普通日样本也不能直接外推全期节省量。

现有公共读取入口 `formal_panel.resolve_day_manifest`、`_read_json`、`formal_quote_tick_cache.load_cached_quote_tick_validations` 与 `build_open5m_raw_bank_acceptance.factor_diagnostics_identity` 只识别原 JSON/gzip 契约；启动身份也绑定 gzip。推广 zstd 需要一并扩展公共读取、压缩身份、启动配置及恢复测试，不能只改文件后缀。既有验收绑定原压缩文件 SHA，新正文编码即使无损也不能直接替换原文件。

后续优先级为：先恢复持久写入，再为新运行统一公共压缩入口；普通日完整逐订单明细先完成独立审计，再按保留策略到期，实际占用的对照/研究样本、异常及未验收日期继续保护。业务层长期保留因子矩阵、参数与科学凭证；充分统计量和原始校准来源包承担复现、重估与恢复职责，不能随订单明细一并清除。每个新日期应同时预留持久输出和暂存预算，记录实际发布字节；没有配额读取权限时，不能据系统盘或小写入成功推断整批输出容量充足。

## 日级验收后释放的可行性

**按当前 328 列因子使用链路，日级验收后释放逐订单明细可行，适合作为普通日的默认策略。** 验收完成指四个来源全部签收、完整 328 列合并签收，以及 COMMIT 和完成计时凭证持久回读成功；不必等 601 日全部完成。单个来源计算结束或局部检查通过，还不满足释放条件。

已在公司服务器对普通日 2024-02-27 和压力日 2026-01-13 做只读验证：拒绝访问 `derived_day_buckets/**` 与大型 `*.telemetry.json.gz`，沿用现有 `ReceiptStore.load`、`validate_source_science` 和 `validate_day_frames`。两日分别为 2,843、2,883 行，四来源签收、科学凭证检查、328 列数值及 NaN 精确对照全部通过，没有尝试读取被禁用的材料。共读取 71 个对象、55,277,230 字节，未发 SQL，未修改或删除 S3 对象。[验证记录](2026-10-15-wangly-audit-retention-evidence/audit-release-readonly-feasibility.json)与[guard 记录](2026-10-15-wangly-audit-retention-evidence/audit-release-feasibility-guard-metadata.json)已保存；scope 正常退出、内存峰值 260,677,632 字节、swap 为零，临时数据及运行目录已回收。

此验证覆盖两个已验收日期的核心读取与日级验收辅助函数，不代表完成整期验收。整期入口仍检查全日历覆盖、原始输入凭证、`universe_accounting.parquet`、源码身份和各 attempt 的资源与终态；这些材料继续保留。

| 调用链 | 释放订单组件后的影响 | 处理要求 |
| --- | --- | --- |
| `ReceiptStore.load`、`FactorController.run`、四来源面板合并 | 使用签收制品和来源凭证；完整已签收日期可直接跳过计算 | 保留四来源及最终面板、audit、manifest、COMMIT、计时凭证；逐对象 SHA 仍检查 |
| `validate_source_science`、`validate_day_frames` | 两日只读验证通过 | 保留 old256 完整科学验收 JSON 及小型人口统计、原始输入凭证，不能只保留 `passed=true` |
| `verify_published_order_audits`、`build_open5m_raw_bank_acceptance.build` | 深度重验需要真实订单组件 | 识别独立的释放凭证；报告历史验收已完成、明细已到期，不冒充重新验收通过 |
| `_completed_day_matches`、`day_bucket_committed` 的本地路径检查 | 旧的原始库续跑会将缺失组件判为未完成 | 对已签收且已释放的日期明确处理，避免静默触发整日重算 |
| `evaluate_order_distributions`、原始库年度分布评估 | 直接读取订单观测，释放后不能直接重做 | 有实际研究依赖时暂存；已有必要分布统计可单独保留，新增逐订单研究需重算 |
| `compare_formal_window_outputs.collect_evidence` | 当前比较还使用大遥测、清单及科学身份 | 本次组件释放不删除这些控制文件；精简它们需要另外适配公共读取和比较合同 |

释放规则需要区分业务结果和验收载荷：因子矩阵、参数、完整来源身份、独立审计结论和关键统计长期保存；四类逐订单 Parquet 在完整日签收后到期。正在用于代码优化的对照样本只在实际使用期间保留，不要求所有压力日或固定七个日期永久保留。科学验证失败、日期未完整签收或仍有消费者读取时，不自动释放。

实施应复用已有签收、完整哈希、条件删除和原子回执能力，新增按日期绑定的释放凭证，记录原验收 SHA、日期及股票范围、组件行数、完整哈希、代码身份和删除状态。凭证先持久保存并回读，再按明确对象白名单删除；删除后检查目标缺失和所有保留制品不变。原 COMMIT 与验收 JSON 不改写。运行中的逐日自动释放须由已完成所有该日消费者的收尾阶段负责，不能直接套用只允许整个 run 停用后清理的引用检查。

该策略主要控制持久输出增长：逐订单证据仍须生成、完整发布并独立回读验收，释放成本继续计入完整业务测量。它本身不能证明 2025-11-18 已达到 240 秒。

## 验收后释放的实现与首日实物验证

`14de5d97b17efc535196b2d487e79db16fe30a77` 已提交、推送并在 wangly 的临时隔离检出运行。生产调度和单日 benchmark 默认在完整日签收后释放订单组件；首次完成计时标记收尾待完成，释放和最终计时持久回读成功后才认可完整性能。中断续跑补齐释放，但不把修复计时当作新的完整性能成绩。源 COMMIT 和科学验收保持原字节。

释放凭证保存在服务器持久磁盘 `.local/state/sirui/order-audit-releases/<日桶路径身份>/`，使用原子写入、fsync 和回读；允许历史清理在桶拒写时使用该凭证，空间恢复后补存同一 S3 侧车文件。新计算的默认自动释放要求 S3 凭证先回读成功。每项删除前复查进程引用与 `KEEP_ORDER_AUDITS.json`，核对内容完整 SHA 和对象身份，再按 If-Match 删除；断点只接受已有准备记录的缺失对象。

2024-01-02 已释放 256 个订单组件、959,512,402 字节，全部目标缺失，保留结果完整哈希通过后置核对。完整命令 66.29 秒、CPU 15.04 秒、内存峰值 451,301,376 字节、swap 0，guard 和业务退出码均为 0。此时 S3 凭证仍未能上传，服务器持久凭证与断点完整。代码相关测试 Windows 最新回归 45 项、服务器 45 项均通过；此前扩展检查 103 项通过、8 项按平台跳过。证据见[首日记录](2026-10-15-wangly-audit-retention-evidence/order-release-canary-evidence.json)。

旧续跑对释放凭证、原始面板、完整科学遥测及 availability 文件做哈希绑定；逐订单读取和深度重验明确要求在新目录重新计算。历史日期流水线最多推进四日，总组件读取最多四路；每日日志及删除串行，`mc` 发布和引用扫描共用锁，退出时等待已启动日期结束。控制文件通过已有普通 S3 客户端读取。`--verify-only` 提供独立的释放后签收、缺失及真实旧 runner 续跑核验。

释放日的旧 runner 同时保留原有单日范围分页的真实查询记账。首日为 cancel 14、order 16、trade 14，共 44 次；逐表计数须为正整数，并与 availability 的逐表和总计一致。该检查依赖已完整核对的原始遥测 SHA，不增加查询，也不把历史验收变成本次重新验收订单。

随后四个日期 2024-01-03、01-04、01-05、01-08 均完成释放，共 1,024 对象、3,611,529,196 字节；完整命令 116.89 秒、CPU 58.98 秒、内存峰值 1,027,805,184 字节、swap 0。累计五日 1,280 对象、4,571,041,598 字节。原始矩阵、科学凭证与控制文件保留哈希通过；S3 凭证上传仍待写入恢复。2024-01-02 的独立四源/合并签收、256 对象缺失及旧 runner 正常续跑已在 `edd66835` 实物验证通过。

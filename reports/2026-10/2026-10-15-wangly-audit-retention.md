# 2026-10-15 wangly 审计释放与存储清理结果

**已完成 271 个已验收日期的订单明细释放，共 69,376 个对象、300,064,813,550 字节（约 300.06 GB）。** 独立逐键 HEAD 确认全部目标缺失、10,570 个保留对象存在；271 日的四来源及合并签收制品通过完整 SHA-256 回读。未验收的 2024-04-02、2025-02-17 未进入删除集合。

| 本任务已回收的 S3 材料 | 对象数 | 字节 |
| --- | ---: | ---: |
| 可重建预测导出 | 2 | 3,131,347,812 |
| 可重建 F40 加工缓存 | 548 | 106,345,738,240 |
| 已验收且无在用消费者的订单明细 | 69,376 | 300,064,813,550 |
| **合计** | **69,926** | **409,541,899,602** |

上述合计不包含其他清理任务的删除，也不把约 3.43 GB tmpfs 诊断副本计入 S3 回收。因子矩阵、冻结参数、原始输入身份、充分统计量、恢复来源及科学凭证继续保留。订单明细承担当次独立核验和排错职责，完整验收且不再使用后释放。

**持久写入仍未恢复。** 2026-10-15 16:18:21（北京时间）的普通 1 KiB PUT 返回 `XMinioAdminBucketQuotaExceeded`，目标已确认缺失，未留下探针对象。该错误来自普通上传响应，本轮没有读取配额或管理员接口。完整释放凭证和逐对象断点均保存在服务器持久 ext4；271 日的 S3 侧车凭证及完成摘要尚待补存。原 601 日生产保持暂停，2025-11-18 的全新持久化四分钟验收尚未完成。[最新上传响应及探针暂存清理](2026-10-15-wangly-audit-retention-evidence/order-release-closing-evidence.json)已保存。

固定历史清单及 SHA 见[验收清单](2026-10-15-wangly-audit-retention-evidence/accepted-audit-accounting.json)。逐日证书身份、完成断点及独立对象检查见[全量回查](2026-10-15-wangly-audit-retention-evidence/order-release-final-verification.json)；guard、旧续跑及清理结果见[收尾证据](2026-10-15-wangly-audit-retention-evidence/order-release-final-evidence.json)。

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

完整明细在日级验收后到期，正在使用的对照样本、异常或未验收日期另行保护。执行范围是已签收且无使用引用的全部 271 日，组件预算 **300,064,813,550 字节**。因子矩阵、全部参数、来源哈希、COMMIT、最终验收，以及 old256 的 `FACTOR_BANK_RESULT.json` 均在保护范围。[逐日核算](2026-10-15-wangly-audit-retention-evidence/accepted-audit-accounting.json)绑定固定 SHA，执行和完成字节由逐日持久回执记录；未验收的两日不参与删除。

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

## 已验收订单的保留边界

| 组件 | 已释放字节 |
| --- | ---: |
| response_template_winners | 174,437,333,547 |
| raw_consensus_orders | 74,643,202,484 |
| f63_scale_comparison | 33,558,773,480 |
| f40_matching_edges | 17,425,504,039 |

日桶大清单约 27.69 GB、完整 gzip 遥测约 42.56 GB 继续保留。旧 runner、完整科学比较和来源身份仍使用这些材料。所有日期使用同一释放条件：完整日已验收、没有在用消费者、没有 `KEEP_ORDER_AUDITS.json` 研究保留标记。

前置验证沿用 `validate_source_science`、`validate_day_frames`，对普通日 2024-02-27 和压力日 2026-01-13 的 328 列数值及 NaN 位置做精确对照；两日分别为 2,843、2,883 行，均通过，未读取订单组件或大型遥测。该结果与本次 271 日的签收制品哈希回查分别记录；本次没有重新深度验收历史订单。原始证据见[可行性验证](2026-10-15-wangly-audit-retention-evidence/audit-release-readonly-feasibility.json)。

## 自动释放与中断恢复

生产 `FactorController` 与单日 benchmark 使用同一 `finalize_accepted_day` → `release_day` 链路。四来源、完整 328 列合并、COMMIT 及初始计时凭证持久回读后执行释放；最终计时在释放及回读完成后提交，全部收尾计入业务耗时。失败或中断不能形成完整性能成绩，续跑修复也不作为新的全新性能样本。

释放函数复用既有普通对象客户端、完整 SHA、签收校验和 If-Match 删除：

1. 核对日期、attempt、窗口、generation、原订单验收、组件行数及全部保留依赖，固定唯一对象键和删除预算。
2. 在私有持久目录 `.local/state/sirui/order-audit-releases/<日桶路径身份>/` 原子写入凭证、fsync 并回读。新计算还要求同一 S3 凭证先回读成功；本次已授权的历史回收允许在桶拒写时使用 ext4 凭证。
3. 每个组件先完整哈希，再持久写准备记录；复查进程引用及研究保留标记，核对对象身份，以 If-Match 删除并验证缺失，然后持久写完成断点。
4. 崩溃恢复只接受已有准备记录的缺失对象。已完成组件重新出现、未知缺失、哈希变化、实际引用或持续不可读进程均停止。对无实际引用的瞬时不可读进程，最多三次完整扫描，两次间隔各 0.1 秒。
5. 全部目标缺失且所有保留依赖再次通过完整 SHA 后，才提交完整释放状态。S3 完成摘要绑定证书、完整删除键集合、数量、字节及完成时间。

历史执行最多同时推进四日，总组件读取最多四路；每日日志和删除串行。完整哈希预取与条件删除重叠，`mc` 发布和引用扫描共用锁，所有已启动任务在退出前结束。持久目录核对账户归属、私有权限、无符号链接及与 home 相同设备。桶版本状态只使用标准 GetBucketVersioning。

`--publish-certificates-only` 仅补存原不可变凭证及完成摘要，不删除对象；不完整断点或已有不同证书会被拒绝。存储恢复后，可在已部署环境和 guard 内执行：

```bash
python3 -B scripts/run_guarded.py --name order-release-certificate-backfill \
  --memory-max 8G --memory-swap-max 0 --cpu-quota 400% \
  --lock-name order-audit-release -- \
  python3 -B scripts/release_model328_order_audits.py \
  --root /home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/full-601d-20261012T1420Z/factor-bank \
  --feature-manifest 因子/algobench/configs/szse_model328_feature_manifest_v1.json \
  --accepted-accounting /home/wangly/.cache/sirui-audit-retention-20261015/accepted-audit-accounting.json \
  --accounting-sha256 0abcdfb902af1acf2b31183bbc1aab9c2d14e42e3b37c41094aaf4bea601ee0e \
  --publish-certificates-only
```

## 旧续跑与科学复核

`_completed_day_matches` 识别绑定原验收、原清单和所有保留文件完整 SHA 的释放凭证，继续复用已经验收的因子面板。已释放日的逐表分页查询记账仍须为正整数，并与 availability 的逐表及合计一致；例如 2024-01-02 原记录为 cancel 14、order 16、trade 14，共 44 次。不会因为订单组件到期而静默触发整日重算。

`--verify-only` 已对 2024-01-02、2024-12-30、2025-02-14、2026-01-13 四日验证原签收、保留文件、每日期 256 个目标缺失，以及真实旧 runner 的完成判断；均通过。核验使用原始运行身份与原始指纹，未发 SQL、未重算因子。整期 CLI 继续执行源码与输入身份合同，跨代码版本的整期统计评估不在本次实物验证范围。

逐订单读取、重新深度验收及新增订单分布研究会收到明确的“明细已释放，需要新目录重新计算”错误。`evaluate_retained_order_distributions` 仅复用身份和文件哈希完整的既有日级、年度统计；缺少必要交付时在创建输出前拒绝。原科学统计模块及整体评估 CLI 保持原字节身份。

## 验证、版本与运行材料

历史释放执行版本为 `2053570fbf74ceb33696c11fb8ff7ceed689c849`，全量回查和四日旧续跑使用 wangly 主目录的 `c1b6250b0b0883018b0f7967f99a9a487434d253`。相关代码均已进入 `main` 并推送 GitHub；服务器经引用检查后同步，版本与运行证据分别验收。

最终集成版本 `ef812de953197080607f80f940a75020b6192a79` 已同步 wangly；订单释放、调度、清单编解码、四来源及重算入口相关回归共 191 项通过，pytest 10.14 秒，完整 guard 11.53 秒、CPU 11.18 秒、内存峰值 347,660,288 字节、swap 0，guard 与业务退出码均为零。原记录归档后清理测试及 guard 暂存 24,787,213 字节。[最终集成证据](2026-10-15-wangly-audit-retention-evidence/order-release-integration-evidence.json)保留实际版本、命令和资源；该回归没有查询 Doris 或重算因子。

订单生命周期相关回归：Windows 85 项通过、5 项平台跳过，服务器 90 项通过；此前扩展合同检查 103 项通过、8 项平台跳过。四来源辅助发布与订单验收重叠的回归：Windows、服务器各 101 项通过。两次只读代码审阅未发现阻断，完整日提速尚待实测。[流水线回归](2026-10-15-wangly-audit-retention-evidence/order-release-pipeline-evidence.json)与[发布重叠验证](2026-10-14-szse-model328-four-minute-performance-evidence/publication-overlap-validation.json)保留完整记录。

| 实物验证 | guard 秒 | CPU 秒 | 内存峰值字节 | swap |
| --- | ---: | ---: | ---: | ---: |
| 完整历史断点遍历 | 4,803.78 | 1,541.59 | 1,166,725,120 | 0 |
| 固定对象键及 271 日签收回读 | 70.60 | 59.64 | 201,125,888 | 0 |
| 四日旧 runner 续跑核验 | 100.16 | 80.98 | 6,779,731,968 | 0 |

三项 guard 及业务退出码均为零，无 guard 异常或内存事件。历史遍历包含已完成日的断点复核；释放量按唯一对象计数，不用该次壁钟反推全部历史吞吐。该阶段以对象 IO 为主，历史 guard 平均使用 0.321 核。四日旧续跑按日期顺序验证大型科学遥测，保持内存有界。

目标前缀的分页列表首请求超时、零页完成，未作为完整扫描证据。最终独立验证按固定对象键逐项 HEAD，并对全部签收制品完整回读；所有 69,376 个删除目标和 10,570 个保留键均有明确核验结果。[逐日结果](2026-10-15-wangly-audit-retention-evidence/order-release-final-verification.json)保存证书及断点 SHA。

完整 guard 原记录已归档至 `/home/wangly/.cache/sirui-audit-retention-20261015/order-release-guard-evidence/`。本任务的两个临时隔离检出均已移除，已退出的 guard、测试暂存及隔离检出内 190,108 字节的可再生测试/JIT 缓存已清理；没有未保存独有提交。逐日持久凭证和断点继续保留。收尾 `quota -s` 输出为系统盘 `3977M / 9766M`，与 S3 拒写分别记录。

本机 `D:\.pt\order-release-20261015-r01` 至 `r16` 及 `D:\.pt\model328-publication-overlap-20261015-r01` 共 23,532,908 字节仍在。自动审批以 “blocked by policy” 拒绝本机测试目录删除，没有改用其他方式绕过。[遗留清单](2026-10-15-wangly-audit-retention-evidence/local-test-cleanup-residue.json)记录逐目录大小。

本轮主会话及两次审阅的最近原始运行记录均为 `gpt-6.1-sol / xhigh`，实际字段与配置字段一致，历史记录未改写。应用内部上下文压缩未暴露模型、强度或关闭接口，无法纳入强制核验范围。[模型核对](2026-10-15-wangly-audit-retention-evidence/codex-model-runtime.json)保留记录来源。

## 待完成边界

271 日的 ext4 释放状态完整，S3 侧车凭证及完成摘要发布数均为零，补存入口已实现并测试。普通对象写入恢复后才能补存并开始全新持久化单日实测。当前不声明存储恢复、不声明 2025-11-18 达到 240 秒，也不恢复 601 日生产。

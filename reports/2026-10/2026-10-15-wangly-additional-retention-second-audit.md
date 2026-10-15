# 2026-10-15 wangly 补充保留审查

**12.906 GB 机械撤单旧日包可以按完整内容去重处理，优先保留最终历史根内的自包含副本。另有约 0.762 GB 的旧分析对照导出，可作为下一批较小的字节去重集合。** 两项都须在删除时完整回读目标与保留来源，不能仅凭本轮元数据检查删除。本笔记只记录审查结果和实施条件，没有执行删除、SQL、业务计算、代码修改或 Git 操作。

盘点口径沿用 [完整对象清单证据包](2026-10-15-wangly-s3-inventory-cleanup-evidence/metadata.tar.gz) 内的 `analysis/objects.json`：193,538 个对象，成员 SHA-256 为 `38951fecde6aba9d235b359a21761fda4ba43cba6d1dbdd3f0720bebb16df1e5`。本轮在内存中按用途重新分组，并读取明确指定的服务器小型控制文件。此清单形成于 10 月 15 日 13:50 前后，原订单释放仍在独立任务中推进；下文容量是分时清单中的逻辑字节，不能当作当前桶用量或已释放空间。

**机械撤单 118 日：本轮补齐了哪些证据**

共同前缀为 `outputs/sirui/published/mechanical-cancel-prescreen/`：

- 旧执行根：`history-20240102-20260630-8e448a69d12c-20260910T012642Z/`。
- 最终保留根：`history-20240102-20260630-5c17a7db6b54-20260910T031937Z/`。
- 目标仅为旧根 `output/runs/<date>/<relative>` 中，已经复制到最终根 `reused_days/<date>/<relative>` 的 118 日文件。

本轮通过 wangly 的直接对象接口读取最终 `TRANSFER_MANIFEST.json`、`_SUCCESS` 和 118 份 `acceptance/days/<date>.json`，GET 使用 `If-Match`，回读前后重查对象身份：

| 检查 | 本轮结果 |
| --- | --- |
| 最终 transfer 正文 | 2,893,833 字节，17,629 个文件条目 |
| transfer SHA-256 | `c88e8f39c70027aac03eabb10b75ce3a64e5e5c44148babf49c28a1cf0fb1d42` |
| `_SUCCESS.manifest_sha256` | 与上述 SHA 完全一致 |
| reused 日期 | 118 日，2024-01-02 至 2024-07-01 |
| 每日 acceptance 自身 SHA | 118 份均与 transfer 中的对应条目一致 |
| `archive_files` 对应副本 SHA | 3,198 个条目均与 transfer 的 `reused_days` 条目一致，无不符 |
| 非空目标 | 3,080 个，12,905,970,926 字节 |
| 零字节文件 | 118 个；上轮 3,080 个的口径不含这些文件 |
| 大载荷当前 SHA 重验 | 本轮未执行；须由删除执行器逐对象完成 |

旧根的 `output/completed_days.json` 只记录这 118 日；最终根记录 601 日，并把前 118 日标为 `reused=true`。旧根的 `output/history_completion.json`、`RUN_SEAL.json`、`PRESCREEN_RESULT.json` 均返回 404。最终根则为 complete/sealed，研究、正确性和既定单日性能验收均通过。没有把旧根的失败尾日及其他独有内容算入副本收益，其清单口径为 97,978,990 字节。

原复制入口 [copy_verified_tree](../../scripts/audit_cancel_phase_prescreen_history.py#L23) 对复制过程及目标完整回读计算 SHA；[audit_day](../../scripts/audit_cancel_phase_prescreen_history.py#L118) 保存 `execution_root`、`artifact_root`、`archive_files` 和独立验收。最终研究读取 [acceptance/day_inventory.json 的 artifact_root](../../scripts/collect_cancel_phase_history_research.py#L42)，数值模型参考同样读取 [根内 artifact_root](../../scripts/reference_cancel_phase_history_models.py#L63)。它们指向最终根的实际副本，不要求继续保留原旧日包。

最终 `output/completed_days.json` 的历史 `run_root`、approval 的 `reuse_history_root`、acceptance 的 `execution_root` 仍指向旧执行位置。这些字段记录真实来源，保留原值。审计脚本的重新执行会检查旧执行根，但它同时拒绝对 sealed 根再写入；不能把完成后的原始审计脚本描述为无需恢复就可再次执行。日后需要重做该原始入口时，先按去重回执把目标恢复到独立目录并核对合同。

主助手追加要求后，本轮把小型证明保存到服务器：

`/home/wangly/.cache/sirui-retention-second-audit-20261015/mechanical-copy-metadata-proof.json`

该文件为 1,982,989 字节，SHA-256 为 `b6c47e549614ea2d01ddc575fd4649ac280103f7ff0ac5396e6ff525fcd4388a`。`pairs[]` 含 `date/relative/target_key/retained_key/bytes/sha256`；`acceptance[]` 含原文键、SHA 和当前 HEAD 身份。原始小文件保存在同目录的 `mechanical-final-TRANSFER_MANIFEST.json`、`mechanical-final-_SUCCESS.json` 和 `mechanical-acceptance-days/`。没有把公司研究载荷传到本机。

实施时的最小完整集合是：固定这组映射与 SHA、重查当前对象身份和进程引用、逐项完整比较目标/保留来源并核对已发布 SHA、持久保存 prepared 回执、条件删除旧目标、确认目标不存在、最终再完整回读保留来源。保留源不得出现在本批或其他并行批次的删除集合中。现有库存证据中的 r01–r04 去重计划及回执，没有以这组旧机械根为 `retained_source`；实施前仍应合并核对之后新增的全部回执。

旧根约 98 MB 的独有内容、approval、已完成日期、失败记录和配置继续保留。恢复说明、固定计划及执行回执放在外部清理证据目录；不覆盖最终 sealed 根的 transfer、`_SUCCESS`、acceptance 或历史 SHA，也不需要为去重重新封存最终结果。旧目录应明确说明载荷已按映射去重，不能假装原旧执行目录仍完整。

**六项大候选之外，哪些材料还值得处理**

| 材料 | 清单逻辑大小 | 实际用途与建议 |
| --- | ---: | --- |
| precheck 两日 canary/提速对照中的相同输出 | 全组元数据候选 927,629,739 字节 | 89 组、371 份冗余；优先完整 SHA 去重，正式 601 日成果和恢复点保留 |
| 旧 binding regression 的 derived 日桶 | 1,999,664,902 字节 | 单日 288 列精确绑定回归已验收；保存回归面板、参数及核对证据后，可建立验收后到期合同 |
| 当前生产 F40 matching cache | 1,103,961,600 字节 | 真实恢复依赖；现有入口完整检查 matching references，当前保留 |
| 当前 cancel-buy24/sell24 的相同 telemetry | 单边 819,922,232 字节 | 272 个日期/attempt 配对全部同大小、同 ETag；同一 measured 被写两次。先迁移共享路径及来源回执合同，再删除一边 |
| 性能任务全部剩余目录 | 6,162,203,041 字节 | 基线、最佳 r12、旧对照及诊断混在一起；不能整根删除或再次把此前已删除大表计为收益 |
| 8 次旧 model328 preflight | 136,006,768 字节 | 其中 input-preflight 合计 133,032,648 字节，各对象 ETag 不同；保留执行身份，适合无损压缩或后续迁移，当前不当作相同副本 |
| 生产 old256 进度 JSONL | 3,276,050,335 字节 | 274 个 `.progress.jsonl`；已验收日期可保存终态/错误/资源摘要后到期，须避开仍使用的运行与日期 |
| 旧 depth telemetry | 883,684,622 字节 | 605 个文件，属于已封存历史诊断，不能仅因现行 328 存在而删除；先明确摘要及历史包验证合同 |
| published/open5m-cancel-phase-directions 旧研究 telemetry | 343,943 字节 | 1,202 个文件；收益很小，无需为清理而改合同 |

这些集合部分与上轮附加候选重叠，不能相加为新增空间承诺。F40 校准目录的 3,190,651,289 字节“其他实验”也混有仍保护的完整性能对照；本轮没有找到足以把整个集合直接到期的新证据。

**先做 precheck 的 14 个相同 CSV，范围最清楚**

根为 `outputs/sirui/published/grouped-calibration-precheck/szse-601d-01c7e85b-p8-20261008T174326Z/`。`canary_serial`、`canary_parallel`，以及 `performance/analysis-speedup-{accepted-20261009T110100Z,benchmark-20261009T110500Z,validation-20261009T110000Z}/{reference,optimized}` 共 8 个输出根，分别有同大小、同 ETag 的两类 CSV：

| 文件 | 单份字节 | 留一份后去除 7 份的字节 |
| --- | ---: | ---: |
| `tables/stock_errors.csv` | 92,992,644 | 650,948,508 |
| `tables/cell_support.csv` | 15,859,544 | 111,016,808 |
| 合计 |  | **761,965,316** |

可保留 `canary_serial/tables/` 的两份文件，用 `duplicate` 计划去掉其他 14 份。这里的等长和 ETag 只负责筛选；本轮没有读取这些大 CSV 的内容，实施时仍须完整 SHA 核验。保留的具体根也可由实施者按已有依赖选择，前提是一份真实来源覆盖全部删除项，且不删除比较报告或来源证明。

本轮现场读取确认 `RESULT.json.status=complete`、601 日、1,719,612 股票日，全部 checks 为 true；其 SHA 为 `b23d957b53f2d5c23b7a53bf3042dbfd4f3140e0754a3081dc64d116db4c678c`，`SEALED.json.result_sha256` 相符。accepted 两日对照 `RESULT.json.status=passed`，覆盖 5,711 股票日、21 张表；该结果 SHA 为 `4a8c4748335967fc75a5136721b9858498e7075ba3d2b15ec3992d2581e2a6e2`。正式 full-period 表与这些两日对照不是同一结果。

[分析写出入口](../../scripts/run_grouped_calibration_precheck_analysis.py#L478) 把同一分析表导出为 Parquet 与 CSV；[AnalysisCheckpoints](../../scripts/_grouped_calibration_checkpoints.py#L45) 的续跑读取自己目录下的 Parquet 和 manifest，不读取这些两日 CSV。已经保存的 [完整验收](2026-10-09-grouped-calibration-analysis-speedup-evidence/final-validation.json) 和 [科学对照报告](2026-10-09-grouped-calibration-analysis-speedup.md) 说明了对照用途。应保留正式 `tables/`、`analysis_checkpoints/`、`panel/`、输入、对照结果、参数、源码身份、计时及 guard。

该根此前由 `protected-prefixes-current.json` 整体保护，所以完整盘点的 `analysis/candidates.json=[]` 不等于其内部没有相同副本。root 的 `SEALED.json` 声明封存后不变，原 SHA 清单的事实须保留。若本轮实施字节去重，必须额外保存明确的迁移/恢复说明；删除后的旧两日目录不能声称仍能按原目录完整验收。全组 0.928 GB 中还包含其他表图与部分恢复点的相同副本，先做上述 14 项，不把恢复点一并纳入。

**需要先改保留合同的材料**

binding regression 的本轮 `binding_summary.json` 明确为 2,889 股票日、288 列全部精确一致，NaN 和超容差单元为零；独立业务正确性通过，通用 300 秒性能标记为 false。保留两份面板、`registered-comparison/`、参数表、`inputs/`、binding summary、guard 和代码身份即可继续检查这项“参数绑定与 R19 等价”的结论。该测试不能因此被称为生产性能通过。

但 [现有启动脚本](../../scripts/run_open5m_structural_resume.sh#L31) 仍实际引用 `inputs/runtime_parameters.json`，现有 post-exit acceptance 也绑定原日桶 SHA。若让 2.000 GB 桶到期，应保留旧验收，新增明确记录到期范围的凭证；之后不能把旧完整订单验收入口仍可直接通过当作合同。11.486 MB 的 matching cache 也有自身 references，避免无计划一起删除。

生产 F40 cache 中有 1,276 份 Parquet（971,871,423 字节）和 1,276 份 JSON（132,090,177 字节），目录标记为零字节。[_load](../../因子/algobench/src/algobench/formal_f40_cache.py#L61) 读取并完整核对匹配边的 SHA、计数、参数及身份；[validate_matching_references](../../因子/algobench/src/algobench/formal_f40_cache.py#L89) 由 [raw-bank 启动入口](../../scripts/run_open5m_raw_bank.py#L297) 及计算后检查调用。即使当前因子已输出，删除这些边仍会破坏现有续跑合同。可另设计“完成日已有签收可复用、需要重算时显式重建匹配”的合同，但当前不能直接删。

当前生产根的 `factor-bank/cancel-buy24/days/<date>/<attempt>/telemetry.json` 与 `cancel-sell24` 对应文件各有 272 个、819,922,232 字节，272 组的大小和 ETag 全部一致，没有缺失或不同组。本轮只做元数据核对，没有重读其大载荷。[ModelSources.cancel](../../因子/algobench/src/algobench/formal_model328_sources.py#L384) 同次计算取得一个 `measured`，然后给两个方向的 [publish_source](../../因子/algobench/src/algobench/formal_model328_sources.py#L86) 各写一次。因此未来每次发布保留一个共享 telemetry 可避免重复增长，历史日期也有去重价值。

但它们属于当前四来源生产合同：[ReceiptStore.validate_receipt](../../因子/algobench/src/algobench/formal_factor_run_schedule.py#L111) 核对每份 artifact 的路径和 SHA，合并面板又绑定四来源 receipt 的 SHA；直接删除 sell 文件会让 receipt 验证失败。应在验收日期边界内设计共享遥测或明确的迁移凭证，并核对所有依赖该 receipt 的签收，不能只改 telemetry 路径。272 个文件对中可能包含尚未完全验收的日期，不能把 0.820 GB 直接列为本轮删除预算。通用清理器也把此生产根列为硬保护，当前不绕过。

性能任务在 10 月 14、15 日已按逐项规则删过日桶和重复副本，历史删除量不能再次计入。现有基线、r12 最佳完整结果及仍用于四分钟诊断的材料有明确用途；其他试验可保留比较与资源摘要后到期，但应先核对 [此前保留政策](2026-10-14-szse-model328-benchmark-storage-cleanup.md) 与全部恢复来源。该根剩余 6.162 GB 不是一个可直接删除预算。

另外要更正上轮的一个统计名称：**4,415,283,405 字节为 old256 下全部 1,095 个 JSONL，其中包括调度 manifest；真正 `.progress.jsonl` 是 274 个、3,276,050,335 字节。** 调度 manifest 和进度事件不能一起笼统列为 progress 到期。[现有调度包装器](../../因子/algobench/src/algobench/formal_panel.py#L154) 分别保存 manifest 与 progress；本轮没有变更它们。

旧 `published/open5m-cancel-phase-directions` 的大头为因子 838,684,643 字节和 diagnostics 121,676,978 字节，telemetry 约 0.344 MB；这与当前四来源的 0.820 GB 单边遥测是两组材料。两份旧 label_alignment 文件的同元数据冗余合计 67,741 字节，收益不足以优先修改封存合同。旧 depth telemetry 的 0.884 GB 则属于真实逐股诊断；[transfer 验证器](../../scripts/result_transfer_contract.py#L340) 会核对全部文件集合及哈希，删掉它们需要单独保留策略。

**函数级复用决定**

| 现有入口 | 覆盖能力、限制及决定 |
| --- | --- |
| `cleanup_wangly_s3.Objects.head/hash/delete` | 重查大小、ETag、mtime、UID、mode；带 If-Match 的流式完整 SHA 和删除后不存在检查。机械旧副本及 precheck 字节副本直接复用，不新增第二套对象删除器 |
| `cleanup_wangly_s3.allowed_target/apply` | 固定计划 SHA、显式任务范围、源不可同时删除、prepared/removed 持久回执、引用复查、最终源重 hash；直接复用。它不自动理解 archive_files、sealed 历史或其他清理批次的依赖，计划构造前补齐这些证明 |
| `cleanup_precheck_prediction_exports.VersioningObjects` | 用普通 GetBucketVersioning 提供 apply 所需版本状态，避免调用配额/管理接口；直接复用 |
| `cleanup_calibration_storage.no_references` | 检查当前账户 cmdline、cwd、exe、maps、fd；直接复用，对读不到且无法确认角色的进程失败退出。静态 receipt/配置引用须另做检查，不能用进程扫描替代 |
| `audit_cancel_phase_prescreen_history.copy_verified_tree/audit_day` | 证明原复制与验收合同；读取其 archive_files 构造固定映射。无需重新运行会复制/改写原研究根的业务审计 |
| `result_transfer_contract.verify` | 原包全量恢复后严格验收；保留最终机械根完整性。不能拿它掩盖已被精简的旧对照目录，也不应改原 manifest 让删除看起来从未发生 |
| `AnalysisCheckpoints.load/_manifest` | 已有阶段数值恢复点的身份、列、行数和哈希核对，继续保护；不新增平行恢复格式 |
| `formal_f40_cache.validate_matching_references/_load` | 当前实际依赖，继续使用；若以后让 cache 到期，须先修改完成日复用合同并验收，当前不绕过 |

现有测试覆盖内容不同不删、源不能是目标、对象归属、保护范围、版本桶拒绝、prepared 回执、删除拒绝后的可恢复状态、签名条件与最终源双次核对，见 [清理工具测试](../../scripts/tests/test_cleanup_wangly_s3.py#L124)。既有真实批次 [9.455 GB 去重](2026-10-15-wangly-s3-duplicate-cleanup.md) 记录了完整流水线 305.91 秒、约 30.9 MB/s、平均 0.193 核；这是 IO 密集的历史实测，不是本批时长承诺。直接对象流式读取无需在系统盘暂存 12.906 GB 大载荷，也无须为小元数据核对启动 16 核计算。

本轮可控制模型在本子代理实际 rollout 的 `turn_context` 核对为 `gpt-6.1-sol`、`effort=xhigh`，子代理会话 `01a13e77-df1a-7730-b417-4a44ba413f9f`。源码审查使用主助手提供的 main 基线 `c1b6250b0b0883018b0f7967f99a9a487434d253` 所在工作目录；本子代理未操作 Git，也未触碰其他任务的未提交文件。删除、源完整重 hash、服务器源码同步及业务运行状态由实施任务另外记录，本笔记不把它们记为已完成。

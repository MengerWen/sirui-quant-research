# 2026-10-15 F40、机械撤单 uncertainty 与 episode 缓存复核

**继续保留 147.503 GB F40 事实和 57.314 GB uncertainty；uncertainty 两日无损压缩样本可减少约17%–19%，值得迁移编码。剩余 10.525 GB episode 需要迁移恢复合同后再处理。** 三者的主要用途不同，不能用“当前评分不读取”直接推出可以删除。

依赖审查读取源码和指定控制文件；无损对照在公司服务器读取两个完整 uncertainty 日文件，未替换正式对象。压缩试验保持原值，不重新运行 bootstrap 或 F40。

**证据范围**

2026-10-15 15:30–15:37（北京时间），读取本地源码、已有证据及 wangly 指定小型控制文件；服务器账户为 `wangly`，运行仓库为 `/home/wangly/src/sirui-quant-research`，现场 `main` 为 `c1b6250b0b0883018b0f7967f99a9a487434d253`。未操作独立 worktree 中的订单释放任务。按 `AGENT.md`、`AGENTS.md` 和 `docs/agents/compute-efficiency.md` 执行只读、有界检查。

容量 147,503,298,560、57,313,848,325、10,524,733,440 字节来自[先前完整清单与保留审查](2026-10-15-wangly-retention-review.md)，本轮没有重新盘点全部 601 日，不能把这组容量称为新时点全量快照。GB 均为十进制。

本轮新读到的 `calibration/final_acceptance.json` SHA 为 `2ae40c234127304ad38134c6e250fb48f3833ec04807d79e0955aa66f2f9373d`，记载 `passed=true`、601 日、业务版本 `dba0d3a01b1548e81fc247c7560d3c40896a3fe3`；`SEALED.json` SHA 为 `783289276023960a4340d9f584592fb57d5fc063f4d41b45010137afbd9a41a2`，记载 `sealed`、writers 已退出。这确认当前控制文件仍保留相同验收事实，没有重新验收 601 日数值载荷。

本子代理配置与实际 rollout 的 `turn_context` 均核对为 `gpt-6.1-sol / xhigh`，运行记录为 `01a13e77-921e-7b33-980d-c375b212f67e`。仅按 `shuorenhua` 调整叙述，不改变术语和数字口径。

**57.314 GB uncertainty 保存什么，以及仍有什么用**

每行键为日期、股票、方向、描述符和块长；三个方向、三个块长和 106 个描述符合计每股票 954 行。内容包括 128 次 bootstrap 的有效次数、标准误、数值区间、共同样本秩区间、点值秩、五组概率、迁移率及块支持信息。它没有保存全股票的完整 128 次 draw。生成入口为 [`materialize_day`](../../scripts/run_cancel_phase_prescreen.py#L194) 和 [`summarize_uncertainty`](../../scripts/evaluate_cancel_phase_prescreen.py#L147)。

它能直接回答某股票的峰形强弱是否稳定、入组概率多高、不同块长是否敏感、低支持股票是否主导结论，以及这些误差指标与后续收益或市场状态的关系。现有年度 `support_diagnostics` 摘要不能重建任意新增分层、逐股票 CI 或新的筛选规则。当前评分与收益模型不使用这些逐股列，只说明当前生产读集较小；原机械撤单研究的误差分析仍有独立价值。

统计解释也有边界：原实现是股票内按时间层分块的条件重采样，单块层固定，不包含跨股票共同钟点冲击。保留 uncertainty 不等于已经拥有跨股票联合误差或完整 draw 数据；未来改用共同市场冲击 bootstrap，需要新的统计输入与实验。

依赖审查先用 `pyarrow.parquet.read_metadata` 检查下列两日 footer，随后无损对照完整读取数据页；原始表未传出服务器。共同前缀为：

`outputs/sirui/published/mechanical-cancel-prescreen/history-20240102-20260630-5c17a7db6b54-20260910T031937Z/output/runs/`

| 日期 | 相对上述前缀的对象 | 文件字节 | 行数 | row groups |
| --- | --- | ---: | ---: | ---: |
| 普通日 2025-04-02 | `2025-04-02/output/day=2025-04-02/uncertainty.parquet` | 93,271,315 | 2,731,302 | 63 |
| 压力日 2024-12-30 | `2024-12-30/output/day=2024-12-30/uncertainty.parquet` | 96,255,798 | 2,716,992 | 63 |

两日均为 PyArrow 25.0.0 创建的 24 列 Parquet，所有列均为 **SNAPPY**，均已使用 `PLAIN/RLE/RLE_DICTIONARY`。这与 [`start_parquet_stream`](../../因子/algobench/src/algobench/cancel_phase_prescreen_output.py#L120) 一致。不能把“已经是 Parquet”视为“已经采用较强压缩”。

| 列或列组的压缩 chunk 字节 | 普通日 | 压力日 |
| --- | ---: | ---: |
| `standard_error` | 16,948,479 | 18,081,643 |
| `interval_low`、`interval_high` | 23,928,032 | 25,710,341 |
| `rank_low`、`rank_high` | 26,553,220 | 29,599,576 |
| `point_rank` | 6,085,192 | 6,565,561 |
| 上述六个 DOUBLE 合计 | 73,514,923 | 79,957,121 |
| `code` | 4,840,623 | 1,983,537 |
| 五个组概率与迁移率合计 | 11,872,872 | 12,878,168 |
| `date`、`direction`、`block_seconds`、`singleton_strata_count` 合计 | 55,458 | 55,458 |

chunk 字节不包括全部文件 footer 与其他元数据。六个 DOUBLE 已占文件的约 78.8% / 83.1%；常量字段很小。`direction`、块长、singleton 数量只是各 row group 内为常量，全日并非一个值。footer 不能证明任何两列逐值相等。

无损优化的顺序应为：先保持全部列、float64、行序、null mask 和原 schema，比较 Zstd 不同等级及适用数值列的 byte stream split；再考虑改变物理表示。字典已经存在，重复“开启字典”不是新收益。CI、标准误和秩值不能统一改 float32，也不能为提高压缩率舍入。

概率列由 128 个布尔结果取均值，按现合同是 `0..128` 的整数计数除以 128，可设计“计数 + 固定分母 + null mask”的可逆表示。块计数可按经验证的范围缩窄，`code` 可用保留前导零的股票表索引；`rank_common_count` 可按描述符、方向、块长保存一次，支持计数可按股票、方向、块长保存一次。是否省空间仍需实测，因为原 RLE/字典已压缩相当一部分重复值。任何新表示都需恢复原列顺序、类型、字符串、null 与有效浮点位模式；不能只比 `allclose`。

重写 Parquet 会改变原文件 SHA，即使全部逻辑值相等。应保留原 SHA 和原 completion/transfer 证据，新增编码迁移凭证及完整回读结果；不能直接替换旧清单中的 SHA 并继续称原完整包逐字节可验。

**3.931 GB blocks 对恢复 uncertainty 的能力**

[`compact_blocks`](../../因子/algobench/src/algobench/cancel_phase_prescreen.py#L99) 与 [`write_blocks`](../../因子/algobench/src/algobench/cancel_phase_prescreen_output.py#L238) 的持久合同包括：

| 计算需要的内容 | 持久字段或恢复方法 |
| --- | --- |
| 买卖两侧全部块及顺序 | `direction`、`block_seconds`、`block_index`，以及开始、结束、layer、width |
| 分母与撤单年龄分布 | `eligible_orders`、稀疏 `age_bin_index/age_bin_count`，每块恢复为 900 个整数 bin |
| 订单自配对修正 | `order_count_square_sum` |
| 两种周期的订单自功率修正 | `self_power_500`、`self_power_1000` 的原 float64 列表 |
| 被撤订单数量 | `cancel_orders`，原 factor 支持诊断使用 |
| total 方向 | buy/sell 对齐后相加，原实现也是这样归约 |
| 点估计 | 按原 10 秒块单行归约，并补原 time descriptors |
| estimable / singleton | 按原 layout、固定层及有效订单块计算 |

**对原描述符和原抽样合同，未发现必须从原订单重新取得而 blocks 没有保存的统计量。** 这里可比“保存了部分结构”说得更明确：它们足以设计同合同的恢复算法。不能据此声称现有程序已经能够恢复，或本轮已证明全 601 日恢复相同。

恢复还必须保留原合同、原业务代码及数值环境。seed 不在块表里：[`draw_weights`](../../因子/algobench/src/algobench/cancel_phase_prescreen.py#L70) 使用 `seed=20260909`、`repeats=128`，股票字符串 SHA256 的前八字节按 little endian 转 salt，经 `SeedSequence([seed,salt,block_seconds])` 建立 RNG，再按原 `sampling_strata` 顺序调用 multinomial。同股票三个方向共用同一组抽样权重；代码没有另加日期 salt。更换随机生成器、NumPy、层顺序、股票字符串表示或调用顺序都可能改变 draw。

恢复器还需复用 [`measure_orders`](../../因子/algobench/src/algobench/cancel_phase_prescreen.py#L291) 的矩阵、FFT、核与描述符顺序，并保留点值单行归约行为。仓库已有专门测试保护极近值的点值舍入与秩并列；仅把公式写成代数等价形式不足以证明秩结果完全相同。NumPy、SciPy `rankdata`、BLAS、原 registry hash、配置与科学版本应写入恢复收据。

秩与组概率需要**同日完整股票池**：共同样本要求点值有限且全部 128 次 draw 有限，按该集合同时计算秩和分组。单股票恢复能够核对其 draw、标准误和数值区间，不能独立恢复全市场秩区间、组概率、迁移率。旧表本身也不足以恢复新的共同样本或新的抽样规则。

当前搜索只找到 blocks 的写入、直方图守恒检查与审阅入口，没有从持久 blocks 重建全日 uncertainty 的正式入口。现有 verifier 的浮点 `rtol/atol=1e-12` 属于科学容差，不是新增无损编码或原字节恢复证明。删除前至少需完成：实际普通/压力日全股票全描述符恢复；逐键、列、null、计数和承诺精度核对；性能与恢复环境留存；对其他日期执行可恢复性检查并明确误差合同。完整 draw 的有限 reference NPZ 可作独立核对材料，但它每天仅覆盖少量股票，不能替代全日恢复验收。

若选择结束这项误差研究，也可在保留现有最终研究结论、点估计、市场状态、标签、支持摘要和真实到期凭证后删除。但那是放弃逐股误差结果，不属于无损压缩。

**147.503 GB F40 事实应优先保留，仍可检查可逆编码**

这些包保存生命周期回放之后的限价订单与已判定被动成交事实。订单字段为 identity、类型、方向、价格、数量、提交时间和序号；成交字段为订单 identity、方向、价格、时间、序号、成交 identity 和数量。[构造与读取](../../因子/algobench/src/algobench/formal_f40_stages.py#L249)均按显式字段保存，没有把 pandas 索引写入文件。

它们支持修改 episode 门槛、候选搜索门、代价或核尺度、匹配与路径参数，再从当时事实重新计算。精确支持数组已归约掉部分股票与订单结构，不能替代这项能力。事实包也不是完整 L2：它已经选择限价订单、作出被动腿判断并投影字段；若修改事件规范化、主动/被动判断、引入被排除订单或新的盘口变量，可能仍须更上游原始数据。

本轮对普通日和压力日各读取 tar 的首个 `000001.parquet` footer，不读取全日成员数据页。

| 指标 | 2025-04-02 | 2024-12-30 |
| --- | ---: | ---: |
| 全日 tar 的清单字节 | 180,889,600 | 242,114,560 |
| 全日 manifest 字节 | 1,738,731 | 1,727,191 |
| manifest 成员数 | 2,858 | 2,837 |
| `000001.parquet` 字节 | 96,897 | 220,838 |
| 该成员订单 / 被动成交行数 | 4,779 / 1,496 | 9,487 / 5,025 |
| `order_ord_type` 压缩字节，非空值 L | 82 | 85 |
| `kind` 压缩字节 | 102 | 105 |
| `order_order_id` / `order_submit_seq` 各自压缩字节 | 16,888 / 16,888 | 34,137 / 34,137 |
| `trade_trade_identity` 压缩字节 | 11,076 | 38,933 |

两成员均为一组、15 列，所有列已经 **ZSTD + RLE_DICTIONARY**。时间戳为无时区 ns，成交价格、成交数量为 DOUBLE，订单整数仍为 INT64。两张异构表拼接产生的 null 块已经压缩；拆表不等于必然有显著收益。没有发现可删除的持久 pandas 索引。

manifest 新读 SHA 分别为 `a1d36910467a8d423d4dfb04acffe5d4d0fc9e7ce9675ce53d09481cbdb150cc`、`a8f30c7f40d5064fbc9205da828da2d3995fd5537c18ae2e1d7c0fadd25790a3`，均与现场日 receipt 的 `f40_sources_sha256` 相同。manifest 记载 tar SHA 分别为 `eabb4f645314f2ce729139fb23ed30fad431981eddf4a83696c6c51a08220e20`、`a32d1139d1be4e4cad2617ad1e93ad6f521dfab6c60b841307874a08ebf94675`。本轮未完整回读 tar，不把这两个清单 SHA 当作新载荷完整校验。

可研究的无损方向有：

- **先保原字节。** 对日 tar 外层压缩并在解压后核对原 tar SHA，能够保留原成员、所有事实与原引用。成员已有 Zstd，实际收益可能有限，必须测量；当前读取入口并不透明支持新的压缩封装，需要明确恢复路径。
- **检查真实重复列。** 两样本的订单 identity 与提交序号 footer 相同，尚不能证明逐值相同。只有逐成员验证、保留例外并可恢复原列后才可共享存储；不能由“深市通常如此”推及全期。
- **可逆编码成交 identity。** 当前 canonical 构造为 `order_id:sequence:position`，其中 position 是原成交表行号，见[原构造](../../因子/algobench/src/algobench/formal_structural_calibration.py#L643)。可按原行序重建这类字符串；但 lifecycle fallback 允许原 `trade_id`，不能对所有成员直接删列。需逐行验证构造规则，不符合者原样保留。成交 identity 参与去重与稳定排序，不能只保存“看起来等价”的新 identity。
- **保留精确类型与序列。** 可比较整数 delta 编码、ns 时间戳相对当日基准的整数偏移、更合适的 Zstd 等级，以及确定性拆表。不得把时间降到秒或毫秒、浮点降精度、以错误“重复”判据丢记录，或改变原行序。可逆编码恢复后要重建原逻辑表，另存新旧身份映射。

支持 NPZ 不在这 147.503 GB raw tar 内。[阶段写入](../../scripts/calibrate_open5m_f40_stages.py#L235)目前使用 `np.savez`，可单独测量 ZIP 压缩并验证数组 dtype、shape、原值与 weights；不能把这项潜在节省重复计入 raw tar。当前精确支持仍值得保留。这里也不能保证重写 NPZ 后原文件 SHA 相同。

**剩余 53 日 episode 的实际约束**

既有[保留对象检查](2026-10-15-wangly-audit-retention-evidence/f40-cache-preserved-inputs.json)保存 53 日、10,524,733,440 字节；其中[45 日恢复引用](2026-10-15-wangly-audit-retention-evidence/f40-cache-recovery-protections.json)为 8,625,448,960 字节，其余八日为 1,899,284,480 字节。两组不重叠，2024-12-30 同时属于 45 日和 KEEP_DATES，因此 KEEP_DATES 的九日只额外增加八日。

45 日是 2024-12-26 至 2025-03-07 之间的指定日期集合，不是这个区间的任意日期。旧临时材料清理把 128,080 份文件的恢复源指向持久归档成员；其 `retained_source` 记录归档路径、归档 SHA、成员名和成员 SHA。实际恢复说明为[旧 RESTORE.md](2026-10-12-calibration-storage-cleanup-evidence/RESTORE.md)，原始压缩 plan 及其哈希也需要保留。[`cache_sources`](../../scripts/cleanup_completed_calibration_hot.py#L181)先核对持久归档，再用这套映射替代热文件副本。删掉这 45 个归档后，旧说明所要求的直接提取路径就不再成立。

| 其余八个日期 | episode 字节 | 目前可确认的用途边界 |
| --- | ---: | --- |
| 2024-01-02 | 140,513,280 | 已有完整成员及原 tar SHA 重建金丝雀 |
| 2024-04-22 | 166,963,200 | 固定保留集中的历史基准日期；未发现独占的生产读取入口 |
| 2025-04-02 | 147,353,600 | 结构研究普通日对照输入 |
| 2026-01-07 | 280,698,880 | 正式压力日期之一；日期身份不能证明评分在读此缓存 |
| 2026-01-08 | 255,539,200 | 同上 |
| 2026-01-13 | 365,670,400 | 同上 |
| 2026-01-14 | 295,434,240 | 同上 |
| 2026-04-22 | 247,111,680 | 正式普通日基准；是否需热缓存由实际对照任务决定 |

确实读取 episode 的代码是 [`_prepared_day`](../../scripts/calibrate_open5m_f40_stages.py#L109)、[`benchmark_open5m_f40_matching.py`](../../scripts/benchmark_open5m_f40_matching.py#L82) 和 [`benchmark_open5m_remaining_stages.py`](../../scripts/benchmark_open5m_remaining_stages.py#L44)。后两者显式要求完成的 prepared manifest/archive，并不按日期自动降级到 raw。当前评分读取冻结参数，不以这些日期的 episode 为生产输入。本轮没有执行当前进程、open-file、全部外部脚本与恢复引用的最终扫描；因此不声称八日“现在无人使用”。

**现有复用代码有一个必须处理的恢复边界：** 当 `reuse_root` 中已有 prepared manifest、archive 却缺失时，`_prepared_day` 会直接抛错，并不会自动从 raw 重建。自身 root 下缺 archive 可以走重建分支，但不能把这一行为套用到不可变 reuse_root。保留旧 manifest 和 raw 之后，还要提供可执行的恢复入口或先在独立目录恢复，未来才能再运行原基准命令。

完整重建至少需要：同日 raw tar 及其清单/成员 SHA、原股票池和无证据范围、prepared manifest 中的两个 episode 门槛、每股票 kernel 参数及参数表身份、原构造代码、原行序、schema 与依赖版本。prepared key 绑定 raw facts、门槛、schema 和 universe，**没有独立绑定 prepared 算法代码 SHA 或包版本**；`source_business_revision` 主要描述 raw 来源，不能替代这两项。原 tar 字节恢复还涉及 Parquet writer 版本与设置、归档顺序和 tar header 文件 mode 等细节。

已有[2024-01-02 金丝雀](2026-10-15-wangly-audit-retention-evidence/f40-cache-rebuild-canary.json)覆盖全部 2,834 个成员、prepared 身份及 140,513,280 字节 tar，成员与原 tar SHA 相同；使用 Python 3.14.4、pandas 2.3.3、PyArrow 25.0.0、NumPy 2.4.6，运行版本 `420c8a11a5d12335e7c7c528313681a52ef9bec1`。这是一个日期的真实证明，不是 45 或 53 日的实测恢复承诺。

最稳妥的后续路径是：保留旧 plan、receipt、RESTORE 与 SHA；新增“旧 archive/member identity → 已保留 raw identity、门槛、代码与环境”的恢复迁移凭证；先在独立受限目录恢复并逐成员核对，再核对原 tar SHA。45 日逐日通过后，才能把原直接恢复义务转为已验收的再生恢复义务。八个额外基准日先确认实际任务和引用已结束，再用同一入口处理。对已结束基准，也可保留少量有明确用途的样本，但不能未经授权缩减原临时材料恢复合同。

删除实施还要重查终态、对象身份、属主、固定路径白名单、运行引用及仍被原任务使用的 worktree；逐项保存持久且回读通过的迁移凭证，再进行条件删除。先前 548 日清理脚本把这 45 日及 KEEP_DATES 列为硬保护，现有代码不能直接拿来删除剩余 53 日。若环境不能重建原 SHA，继续保留对应原归档；不能用新清单覆盖旧哈希来绕过失败。

**两日无损压缩实测**

2026-10-15 15:45，在 guard 内使用 PyArrow 25.0.0 对普通日与压力日测试 Zstd 3、Zstd 9，以及浮点 byte-stream-split。原始对象前后HEAD相同，完整原SHA存入[对照证据](2026-10-15-wangly-retention-optimization-evidence/uncertainty-lossless-parquet-sample.json)。原始数据和试验文件都只在公司服务器，试验暂存已自动移除。

| 日期 | 原Snappy字节 | Zstd 3字节 | Zstd 9字节 | Zstd 9节省 |
| --- | ---: | ---: | ---: | ---: |
| 2025-04-02 | 93,271,315 | 77,186,638 | 75,308,562 | 19.26% |
| 2024-12-30 | 96,255,798 | 81,488,810 | 79,515,197 | 17.39% |

六个候选均逐列完整回读：schema及metadata、行序、row-group大小、null mask和全部值保持一致；有效浮点按uint64底层位比较，避免把NaN、符号零或精度差异掩盖为数值相等。Zstd 9两日编码与完整验证分别约2.59、2.35秒。byte-stream-split候选分别98,156,687与102,008,880字节，均比原文件更大，不采用。

整个guard墙钟9.52秒、CPU16.34秒、平均1.72核、内存峰值0.985 GB，未发生swap或CPU限流，见[资源记录](2026-10-15-wangly-retention-optimization-evidence/uncertainty-lossless-parquet-sample.guard.json)。这是两个小样本的有界对照，不能据此宣称全期57.314 GB已节省某个确定容量。

正式历史包的transfer、日验收和后续引用绑定原Parquet字节SHA。将原路径直接换成Zstd会改变SHA，即使全部数值相同也不符合原合同。全期替换需新旧编码身份映射、可执行恢复/读取入口、所有文件完整验收及引用迁移；原验收清单和SHA保持历史原值。本轮未替换正式uncertainty，也未删除F40事实或剩余episode。

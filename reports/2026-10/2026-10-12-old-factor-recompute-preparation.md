# 深市全期结构参数 v2 发布与交接

601 日结构定标、正式运行参数 v2、最终验收和正式入口发布均已完成。计算于北京时间 2026-10-12 02:36:46 结束，02:38:16 完成结果与证据封存。范围为 2024-01-02 至 2026-06-30 的全部 601 个交易日、1,719,612 个股票日，其中 1,714,613 个有事实、4,999 个无 L2 事实；无事实状态仍纳入完整日期和股票集合的验收。

六组依赖核尺度的结构参数及 f85 使用 601 日重估，z12、λRV 完整保留 R19 组。两日就绪试算已取消，601 日正式因子库重算、模型训练、收益评价及沪市计算均未启动。会话内监控已随任务完成结束，没有创建监控 automation、heartbeat 或定时任务。

## 结果入口与版本

正式入口：

`/home/wangly/hdd-store/outputs/sirui/formal-results/structural-parameters-grouped-v1`

该链接指向运行根目录 `/home/wangly/hdd-store/outputs/sirui/published/structural-calibration-grouped-v1/full-601d-exact-20261011T1209Z`。正式参数位于入口下的 `calibration/runtime_parameters_v2.json`，交接清单为根目录的 `handoff.json`。

| 身份 | 值 |
|---|---|
| 最终业务版本、wangly main | `dba0d3a01b1548e81fc247c7560d3c40896a3fe3`，服务器检出清洁 |
| 原采集业务版本 | `3efd51f8b62ad304a797ae20cb9ce2b84251228e` |
| 追加 cost 来源版本 | `0c468105d805a572b0667a7da16ac9831b28fe5e` |
| runtime 文件 SHA-256 | `b9571e893fe92a514731dcfbd73c2ac9a976391122b62a63777d59959fcd5461` |
| runtime 内容身份 | `aad67bc31b68cc580408913526bbdb9209bc08138263c0b372b9e29bcd11db29` |
| 601 日清单 SHA-256 | `1f270570e942e41441d6182a68bb0122703fbffcf6052255e440f90c8c1a68b1` |
| 六核参数表 manifest | `ee9d01e99e606e946c00f28e7bceef98a4efcee300ccfd3367310017b512d6f7` |
| 核参数包 SHA-256 | `34a71f477c1087471dab61c972866c359a3139c138033178f32e1f75b91ffcf5` |
| R19 输入文件 / 内容身份 | `d7d50a0d5535ba8ef4536720985e468b7f721bc439ba8b3a21f04e94580637cc` / `40513893b34f31abf82ea5c7e54aa5d3be15456169e05ef0a52cd84f68826f27` |

参数表实际目录为 `/home/wangly/hdd-store/outputs/sirui/published/grouped-kernel-parameter-table/full-601d-b1e88253-20261010T0145Z/table`。正式 v2 使用逐股票日的六核 θ，执行策略为 `score_only_frozen_parameters_no_calibration`。

## 验收

[result.json](2026-10-12-old-factor-recompute-preparation-evidence/result.json)、[业务正确性](2026-10-12-old-factor-recompute-preparation-evidence/business_correctness.json)、[最终验收](2026-10-12-old-factor-recompute-preparation-evidence/final_acceptance.json) 和 [参数合同](2026-10-12-old-factor-recompute-preparation-evidence/parameter_conformance.json) 均通过。601 日观测包全部通过内容校验，九组参数齐全，日期与股票集合正确，没有读取收益标签、未来信息或合成数据。

发布检查覆盖 69 个注册规格、288 个注册输出、2,948 个已知股票的结构尺度和未见股票回退。仅 z12、λRV 的来源日期仍为原 R19 的 200 日，组字典与 R19 完全相同；六组核相关参数的来源为 `grouped_v1_estimate`，f85 为 `601d_kernel_independent_estimate`，说明为“601 日重估、与核尺度无关”。

[合并回执](2026-10-12-old-factor-recompute-preparation-evidence/determinism_check.json) 记录一次规范合并；输入顺序和批次不变性由已通过的回归覆盖，没有为了检查再重复全期归约。大支持集保留 float64、事件→股票日→日期等权、相同值精确合并、原两次归一化与右连续分位边界；实测的三个完整真实日期及 601 路算法压力分区边界逐位相同，见[精确归约验收](2026-10-11-f40-exact-quantile-reduction.md)。

Task 0 的[消费点与依赖预检](2026-10-10-old-factor-recompute-preflight.md)、Task 1 的[601 日参数表](2026-10-10-grouped-kernel-parameter-table.md)、Task 2 的[股票日绑定回归](2026-10-10-old-factor-stock-day-binding.md) 均已完成。2026-04-22 回归包含 2,889 个股票日，全部 288 个注册输出逐值精确相等，NaN 位置相同，见[回归比对结果](2026-10-12-old-factor-recompute-preparation-evidence/binding_comparison.json)。该回归验证绑定机制；本次未另行计算新参数下的因子面板。

## 参数新旧对照

| 参数 | R19 | 新值 | 变化 |
|---|---:|---:|---:|
| f16 c_priceprio | 4.3280851227 | 4.3280851227 | 0% |
| f16 c_queue | 0.6557704731 | 0.6557704731 | 0% |
| f16 q0 | 0 | 0 | 值不变，零分母比例不定义 |
| f31 τ_hc | 0.6121891264 | 0.5920880963 | −3.2835% |
| F40 episode 事件门限 | 350734 | 353717 | +0.8505% |
| F40 episode 秒门限 | 40.92 | 41.45 | +1.2952% |
| F40 search 事件门限 | 230672 | 229293 | −0.5978% |
| F40 search 秒门限 | 22.42 | 22.59 | +0.7583% |
| F40 价格上限，ticks | 936 | 940 | +0.4274% |
| θ40_L | 1 | 1 | 0% |
| λ40 | 0.0345394611 | 0.0301159432 | −12.8071% |
| λ42 | 0.0030952369 | 0.0029371806 | −5.1064% |
| p03 θ_D | 600 | 600 | 0% |
| f85 主板 θ_D | 20000 | 19900 | −0.5% |
| f85 创业板 θ_D | 5100 | 5100 | 0% |
| λRV | 0.0003396687 | 0.0003396687 | 原 R19 组完整保留 |
| z12 | 全部原 R19 值 | 全部原 R19 值 | 原 R19 组完整保留 |

完整数值、组内尺度和诊断分位数的对照见 [parameter_comparison.csv](2026-10-12-old-factor-recompute-preparation-evidence/parameter_comparison.csv)，共 11,834 个数值字段；股票元数据不作为参数数值参与比例计算。重估后值相同不代表复用 R19，新的支持与质量统计仍来自 601 日。变化同时反映日期集合和核参数的变化，不单独归因。

f85 保留正值加权中位数、至少 50 股票日及 R19 回退顺序。两个板块组均取 `exchange_board` 层，未继续回退到交易所或全局层；使用当日板块信息。

## 支持数量

下表为合格观测数，各支持有自己的资格条件；它们不能相加作为互不重叠的事件总数。R19 为 200 日，本次为 601 日。

| 支持 | R19 合格观测 | 本次合格观测 |
|---|---:|---:|
| f16 价格优先 | 227326746 | 677283241 |
| f16 队列改善 | 2993845 | 8998792 |
| f31 瓶颈质量 | 3208682 | 9817706 |
| F40 episode 事件间隔 | 475470526 | 1421434317 |
| F40 episode 秒间隔 | 340318124 | 1019649527 |
| F40 anchor 价格距离 | 498375949 | 1491624880 |
| F40 anchor 搜索事件间隔 | 643091104 | 1923377377 |
| F40 anchor 搜索秒间隔 | 643091104 | 1923377377 |
| λ40 cost W | 643040720 | 1923225611 |
| θ40_L 匹配链长 | 339333743 | 1026652211 |
| λ42 best_R | 137630112 | 412495372 |
| p03 耗尽 | 1053887942 | 3156860648 |
| f85 两侧最佳档深度 | 1913582302 | 5734898253 |

各支持的合格股票日、合并后支持值数量、支持哈希、分组数量及回退统计见 [support_count_comparison.json](2026-10-12-old-factor-recompute-preparation-evidence/support_count_comparison.json)。F40 数量来自逐日回执：[R19 的 200 日汇总](2026-10-12-old-factor-recompute-preparation-evidence/r19_f40_receipt_counts.json)及[本次 601 日汇总](2026-10-12-old-factor-recompute-preparation-evidence/full_601_f40_receipt_counts.json)，四阶段分别核对全部回执的规范内容哈希。此补充核对读取元数据，没有再次读取原始支持数组；支持数组及股票审计哈希由业务计算验证。

## 实际耗时与资源

最终续跑从北京时间 2026-10-11 20:09:32 到 2026-10-12 02:36:46，guard 墙钟为 23,233.33 秒，约 6 小时 27 分 13 秒。它复用了原 601 日日观测、episode、anchor，以及两处来源的 601 日 cost，不能作为从头完成全期定标的耗时。

| 最终续跑阶段 | 实测秒 | 边界 |
|---|---:|---|
| episode | 342.56 | 601 日支持读取、哈希校验和精确归约 |
| anchor | 456.93 | 601 日支持读取、哈希校验和精确归约 |
| cost | 1185.02 | 601 日支持读取、校验、工作池结束和精确分位数 |
| match_1 | 18350.11 | 601 日匹配、日发布、工作池结束和跨日归约 |
| F40 完整阶段调用 | 20548.18 | 含阶段之间的初始化与缓存准备，不能再与上四行相加 |
| 结构合并及写出 | 1261.69 | 全局支持、f85、九组参数和汇总 |
| runtime v2 构造、校验、发布 | 3.85 | 正式参数文件与注册合同 |
| 最终 guard | 23233.33 | 含日观测复用校验及上述全部业务 |

首次启动至正式 v2 完成约 29 小时 12 分钟，包含暂停、优化验证及多次复用校验。原日观测完整发布约耗时 13 小时 49 分钟；完整支持、运行阶段和失败后的成果保留过程见[全期执行记录](2026-10-10-grouped-formal-calculation.md)。历史两日测速和外推见[准备报告](2026-10-10-old-factor-recompute-preparation.md)与[剩余阶段优化](2026-10-11-f40-remaining-stage-optimization.md)，不把小样本或局部优化写成全期提速证明。本次没有外推正式因子库耗时。

guard 峰值为 36,287,033,344 字节（33.79 GiB），累计 CPU 92,434.68 秒，平均有效核数 3.9785。scope 与账户 slice 的 OOM、OOM kill、memory max 增量均为零，swap 峰值、CPU 配额节流均为零，看门狗未触发。launcher、业务、guard 均退出 0，scope 和对应的交易窗口 timer/helper 已消失；scratch orphan 与日期重试清单均为空。详见 [guard](2026-10-12-old-factor-recompute-preparation-evidence/guard_manifest.json)及[退出检查](2026-10-12-old-factor-recompute-preparation-evidence/post_exit_checks.json)。

资源配置为 guard 100G / 1600%、heavy_task、600 秒看门狗 / 30 秒检查、CPU 进展检测及默认交易窗口 freeze。日采集 14 个计算进程、14 个共享名额、28 项队列、1 个解析线程、1 个日期槽；F40 12 进程、最多 2 日并行、每个分量 1 线程，anchor 为 1 日槽，输入缓存 8 GiB，跨日数组预算 72 GiB，每日期尝试 1 次。科学资格、分位合同及 f85 门槛按既有配置，未因资源或运行时间放宽。完整配置和来源见 [handoff.json](2026-10-12-old-factor-recompute-preparation-evidence/handoff.json)。

## 封存与分发

封存清单覆盖正式参数、验收、来源及回执元数据共 2,433 个文件、6,004,951 字节，全部回读核验通过。清单 SHA-256 为 `75b491a12d8cc5292647081fd0e89b585c0904be08da0c4641e82e7d6f15633d`，见 [SEALED.json](2026-10-12-old-factor-recompute-preparation-evidence/SEALED.json) 和 [服务器清单](2026-10-12-old-factor-recompute-preparation-evidence/server-SHA256SUMS)。日包、F40 支持和股票审计通过计算时已验证的内容清单及回执哈希链关联，原始数组保留在服务器。

本地回传的 30 份服务器汇总共 5,233,907 字节，运输哈希逐项一致；额外保存已验收绑定回归的汇总及数量对照，完整本地清单为 [SHA256SUMS](2026-10-12-old-factor-recompute-preparation-evidence/SHA256SUMS)。不回传面板、原始 L2、逐股票日六核表或因子值。

| 状态 | 结果 |
|---|---|
| 本地提交 | 代码修复、运行证据和完成报告按各项完整改动分别进入 main |
| GitHub | 业务版本和已完成的证据提交均已核对在 origin/main；本报告及完整汇总由最终交付提交保存 |
| wangly 同步 | 已部署并实际运行精确业务版本 dba0d3a0；服务器保留该清洁版本，报告提交与运行版本分开记录 |
| 业务运行 | 全期结构定标和 v2 验收、封存、正式入口发布完成 |

成果未同步到 wenjie；本轮 wenjie 仅供 R19 历史汇总的只读核对。两处不可变日包及 F40 来源、参数表和 R19 输入必须保留，路径、版本及哈希均在交接清单中。后续正式因子库计算需要另行授权。

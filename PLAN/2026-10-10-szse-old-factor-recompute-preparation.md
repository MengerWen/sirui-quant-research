# 深市老因子重算的准备工作 Implementation Plan

**Goal：** 为在分组核尺度下重算深市老因子做好全部准备：按股票日绑定 θ、在新核下重估依赖核尺度的结构参数、生成新的运行参数，并用新参数完成因子计算的就绪试算和测速。本计划**不启动 601 日正式因子计算**，正式计算另起计划。

**Architecture：** ① 由参数包生成“股票日 → 六核 θ”参数表；② 因子引擎和结构定标在每个股票日开始前绑定该股票日的 θ，原公式里凡用到核尺度的地方（权重、回看窗口、候选上限）都随之变化，并用一天真实数据回归确认绑定无误；③ 在 601 个交易日上重建结构观测，重估六组核相关结构参数及核无关的 f85，与 R19 的 z12、λ_RV 合成运行参数 v2；④ 用 v2 在普通日和压力日上试算因子库并测速，形成正式计算的交接材料。每个重计算阶段之前都有测速关卡。

**Tech Stack：** Python 3.14.4、pandas、NumPy、PyArrow、`snapshot.query_plan.QueryPlan.for_research`、`scripts/run_guarded.py`、pytest。

---

## 1. 已定事项

| 事项 | 规定 |
|---|---|
| 核尺度 | 参数包 `grouped_kernel_scales_szse_v1`：本地 `reports/2026-10/2026-10-10-grouped-kernel-calibration-v1-evidence/pack/`，服务器 `/home/wangly/hdd-store/outputs/sirui/formal-results/grouped-kernel-scales-szse-v1`。使用前核对参数包清单中的文件哈希 |
| θ 联动 | 每个股票日的 θ 代入原公式中所有用到核尺度的地方，包括回看窗口 `(−ln 0.01)^(1/p) × θ_wall`（p=1 时约 4.6 倍）、F40 候选上限中的 θ_price、θ_qty 倍数，以及配对、评分、响应、链条中的全部核尺度。不保留旧窗口，覆盖率变化如实报告 |
| 结构参数 | 在新核下重估 `f16_priority_scales`、`f31_bottleneck_threshold`、`f40_matching_gates`（含 θ40_L）、`lambda40`、`lambda42`、`p03_depletion_scale`。`f85_depth_scale` 不依赖核尺度，按研究者 2026-10-10 决定在 601 日重估，沿用 R19 的正值加权中位数、exchange_board_liquidity 分组、50 股票日门槛和回退顺序；板块使用当日信息，覆盖全期全部股票。`z12_depth_scales`、`lambda_RV` 原样沿用 R19 并校验来源哈希。其余六组仍不分组，估计合同、口径和顺序与 R19 相同 |
| 依赖依据 | `collect_structural_calibration_observations`：f16 的 priority edges 与 f31 的 edges 由核评分选出；F40 候选上限与匹配、λ40 的 W、λ42 的 BBO 响应、p03 的耗尽都直接使用 θ；f85、z12、λ_RV 只用盘口深度或事件状态 |
| 结构定标日期 | 全部 601 个交易日：`因子/algobench/configs/open5m_calibration_dates_full_2024_2026q2_v1.txt`，SHA-256 `1f270570…68b1`。R19 用 200 个选定日纯属当时的算力限制；改用全期后与核尺度、因子全期一致，F40 的高分位门限有三倍数据支撑。测速外推未达标且优化后仍不达标时，由研究者决定是否改回 200 日清单（`open5m_calibration_dates_l1_regime_2024_2026q2_v1.txt`） |
| R19 来源 | 本地 `reports/2026-09/2026-09-21-end-to-end-leakage-audit-evidence/runtime_parameters.json`，内容身份 `40513893b34f31abf82ea5c7e54aa5d3be15456169e05ef0a52cd84f68826f27` |
| 因子范围 | `PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml` 注册表全部输出（R19 全期运行为 284 个正式列、4 个诊断列及合同订单审计）。本计划只在就绪试算中计算两天 |
| 不做 | 601 日正式因子计算、模型重训、标签与收益评价、沪市、参数包修改 |
| 服务器 | wangly（参数包、预检面板都在这里）。不使用 `/home/wenjie/...` 路径；需要 wenjie 上的旧因子日分片时，按 `AGENT.md` 经本机中转 |
| 取数 | 结构定标和因子库都按 [`docs/agents/compute-efficiency.md`](../docs/agents/compute-efficiency.md) 使用 `QueryPlan.for_research`；guard 默认 `--trading-window freeze`，交易日 08:50–09:35 自动冻结 |

## 2. 运行环境与通用规则

- 代码分发、服务器检出更新、存储位置按根目录 [`AGENT.md`](../AGENT.md)；launcher、监控、证据哈希和汇报格式按 [`docs/prompts/wangly-compute-task.md`](../docs/prompts/wangly-compute-task.md)。两者不一致时以 `AGENT.md` 为准。
- 每项代码改动在本地测试后单独 commit、push；仓库有其他任务的未提交修改，只暂存本任务文件，用 `git commit -- <paths>` 提交。
- 重任务一律在 guard 下运行：`--memory-max 100G`、`--lock-name heavy_task`、watchdog、`--trading-window freeze`（默认）。
- 长任务在当前会话里约每 20 分钟检查一次进度，不创建定时监控、heartbeat 或 automation。
- 正确性检查优先使用计算本身的副产品；只有 Task 2 的真实数据回归是专门为验证增加的一天计算。
- 任何阶段：验收失败、OOM、watchdog 触发、测速优化后仍未达标、可能违反 Doris 或交易时段规则时，停下来保存证据并报告，不自动重试，不改变科学口径。

## 3. 产物位置

| 阶段 | 服务器运行目录（`/home/wangly/hdd-store/outputs/sirui/published/` 下） | 正式入口 |
|---|---|---|
| 参数表 | `grouped-kernel-parameter-table/<RUN_ID>/`：601 个 `date=YYYY-MM-DD.parquet` 与 `manifest.json` | `formal-results/grouped-kernel-parameter-table-szse-v1` |
| 绑定回归 | `old-factor-binding-regression/<RUN_ID>/`：2026-04-22 整库分片及比对结果 | — |
| 结构定标 | `structural-calibration-grouped-v1/<RUN_ID>/`：日观测包、跨日估计、`runtime_parameters_v2.json` | `formal-results/structural-parameters-grouped-v1` |
| 就绪试算 | `old-factor-readiness-grouped-v1/<RUN_ID>/`：两天整库分片、测速记录、交接清单 | — |

scratch 放在 `$SIRUI_SCRATCH_ROOT/<阶段名>/<RUN_ID>`，热文件和高频进度按 `compute-efficiency.md` 第 7 条放内存或经检查的本地暂存。每个运行目录保存 launcher、guard manifest、运行身份（代码 revision、参数表哈希、运行参数哈希、日期哈希）、进度和 `evidence/SHA256SUMS`，封存后不再修改。

## 4. 实施任务

### Task 0：只读核对

1. 按 `AGENT.md` 记录本地、GitHub、wangly、wenjie 的版本与工作区状态。
2. **核尺度消费点清单。** 在 `因子/algobench/src/algobench/` 中列出所有使用 `theta_wall_seconds`、`theta_events`、`theta_qty`、`theta_price_ticks`、`theta_bbo_ticks`、`theta_marketability_ticks`（及别名 `theta_price`、`c_price`、`theta_wall`）的位置。至少包括 `formal_pairing`、`formal_scorers`（回看窗口）、`formal_pair_reducers`（两处回看窗口）、`formal_f40_candidates`、`formal_bbo_matching`、`formal_chains`、`formal_aggregation`、`formal_response_*`、`formal_primitives`、`formal_scoring_workspace`、`formal_engine`、`formal_structural_calibration`、`formal_structural_binding`、`formal_real_data_calibration`。逐处标明用途：权重、窗口或上限、缓存身份、跨股票汇总。**若发现某处把多只股票放在一起、使用同一个 θ 计算**，停下来报告，等研究者决定这种情形用哪只股票的 θ。
3. **结构参数依赖。** 核实第 1 节的依赖结论；与源码不符时停下报告。
4. **取数入口。** `scripts/run_open5m_raw_bank.py` 目前没有向 `run_formal_windows` 传 `research_queries`，默认走 `QueryPlan.create`，需在 Task 2 接上；核实 `scripts/run_open5m_selected_date_calibration.py` 已传 `research_queries=True`，并确认它接受 601 日的日期文件（日期数、哈希由参数传入，没有写死 200）。
5. **旧因子对照分片。** 只读确认 wenjie 上 R19 全期因子库（`/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02` 或其后续完成目录）中 2026-04-22 的面板分片存在，记录路径、大小和哈希。

核对结果写入 `reports/2026-10/<日期>-old-factor-recompute-preflight.md`，提交、推送。

### Task 1：股票日参数表（wangly，轻量）

**Files：** Create `scripts/build_grouped_kernel_parameter_table.py`；新增对应测试。

1. 输入：参数包清单和单元表、wangly 上的预检面板（核对哈希 `1c1700c3…9ee9e`）。
2. 只用参数包中的信息重建归档：三个模型用原始尺度系数计算预测值；股票层、市场层按参数包里的边界归档（等于边界归低档）；按参数包的回退规则确定级别。这正是以后正式运行时的做法，因此也检验了参数包能否单独使用。
3. 输出 601 个按日期分开的 parquet，每行 `date, code`，以及六个核各自的 `theta`、`level`、`stock_bucket`、`market_bucket`；另写 `manifest.json`，记录参数包哈希、面板哈希、每个文件的行数和哈希。
4. 验收（都是副产品）：总行数 1,719,612；各核各级回退的股票日数与参数包 `fallback_usage` 相同；每个 θ 都能在参数包单元表中找到对应单元。
5. 先跑 2 天确认耗时和输出，再跑全部 601 天。预计在分钟级，超过 30 分钟时停下来报告。

### Task 2：按股票日绑定 θ（本地代码 + 一天真实数据回归）

**Files：** 视 Task 0 清单修改 `formal_engine`、`formal_structural_binding`、`formal_structural_calibration`、`formal_panel` 及相关消费模块，`scripts/run_open5m_raw_bank.py`、`scripts/run_open5m_selected_date_calibration.py`；新增对应测试。

1. **运行参数合同 v2。** 新增 `validate_runtime_parameters_v2`：核尺度部分引用参数表（目录、manifest 哈希、参数包哈希），不再是六个全局数值；结构部分九组参数逐组记录来源（六组核相关参数为 `grouped_v1_estimate`，f85 为 `601d_kernel_independent_estimate`，说明“601 日重估、与核尺度无关”；z12、λ_RV 为 `r19`）和估计所用日期集合及哈希。原有 v1 合同和校验保留不变，历史运行仍可复核。
2. **绑定。** 每个股票日开始计算前，从参数表查出该股票日的六个 θ，用它构造该股票日的评分、配对、上下文、响应、F40、p03 等参数对象。不能在跨股票共享的对象上原地修改。参数表缺少宇宙中的某个股票日时直接报错，不使用默认值。
3. **缓存身份。** F40 匹配缓存、评分工作区等的缓存键包含该股票日 θ 组合或参数表哈希；旧缓存不得复用。
4. **取数切换。** `run_open5m_raw_bank.py` 改为通过 `research_queries=True` 走 `QueryPlan.for_research`，取数参数按 `compute-efficiency.md` 的默认值。
5. **单元测试**（本地，按 `AGENTS.md` 用 `scripts/run_windows_pytest.py`）：
   - θ 不同的两只股票得到不同的回看窗口和权重；
   - 参数表缺行时报错；
   - v2 合同校验能拒绝哈希不符和缺组；
   - 参数表所有行都填 R19 共用 θ 时，v2 路径在合成回放上的输出与 v1 路径逐值相同。
6. **真实数据回归（wangly，一天）。** 生成一张“所有股票日都取 R19 共用 θ”的常数参数表，与 R19 结构参数组成 v2 运行参数；用新代码、`for_research` 取数计算 2026-04-22 整库。把这一天的面板分片与 wenjie 上 R19 全期因子库的同日分片比较（经本机中转，只传这一个分片），全部注册列逐值相等，NaN 位置也相同；只有不超过 1e-12 的相对浮点末位差异时，记录后可接受。不一致时，先用当前代码的 v1 路径（全局 R19 θ、同样的 `for_research` 取数）再算这一天，区分差异来自本任务的绑定，还是来自 R19 全期运行（`2c5cc452`）之后的其他代码改动，然后停下报告。这一天同时作为新代码在旧参数下的耗时基准。

### Task 3：结构参数重估（wangly，601 个交易日）

1. **测速关卡。** 用 `--collection-only-date` 依次只算 2025-04-02（普通日）和 2024-12-30（极端日），分阶段记录墙钟、峰值内存和每天写出的观测包大小。结合 R19 的逐日耗时分布（单日墙钟中位数 94 秒、均值 155 秒、p90 277 秒、最大 2,236 秒；200 日总墙钟 11,623 秒，日期之间有重叠）估算 601 日总时长和存储量，写明估算方法。门槛（计划默认值，研究者另有要求时以研究者为准）：601 日总时长外推 ≤ 15 小时；峰值内存 ≤ 90 GiB 且无 OOM。存储量只报告，不设门槛。未达标时先优化代码再复测，优化前后同一天的观测包须逐值相同；不得抽样、改日期或改估计合同。优化后仍未达标则停下报告，由研究者决定继续 601 日还是改回 200 日。
2. **全量采集。** 同一 revision、同一组运行参数采集全部 601 天的结构观测，按日恢复。运行会跨过交易日早盘，guard 自动冻结、解冻。
3. **跨日估计。** 按 R19 的合同与顺序重估第 1 节列出的六组参数（包括 F40 分阶段估计），f85 按原分组合同在 601 日重估，z12、λ_RV 直接取 R19 值，生成 `runtime_parameters_v2.json`，并通过 v2 合同校验。
4. **验收（副产品）。** 估计流程自带的合同与一致性检查全部通过；输出一张“参数名 / R19 值 / 新值 / 变化比例”的对照表，以及各支持的观测数与 R19 的对照。只报告，不按变化幅度判定失败。

### Task 4：因子计算就绪试算（wangly，两天）

1. 用 `runtime_parameters_v2.json` 分别计算 2026-04-22（普通日）和 2026-01-13（压力日）整库，二者是 R19 全期运行前的两个验收日。资源配置从 `compute-efficiency.md` 的默认值起步，可在账户 16 核、100G 内调整并记录。
2. 记录两天的提取、计算、日提交耗时和 guard 峰值内存，外推 601 日正式计算的总时长。R19 全期运行开头两天，每天约为提取 12–16 秒、计算 137–142 秒、日提交 67–71 秒，仅作参考。这一步只测量和记录，不设门槛；正式计算的测速门槛由下一份计划规定。
3. 验收（副产品）：运行器自带的逐日检查全部通过（成功清单、完整股票集合、无重复股票日、全部注册列、有限值范围、因子规格状态计数）。另给出 2026-04-22 新旧因子对照：Task 2 的回归分片（旧参数）与本任务的分片（新参数）逐列比较，列出相关系数、发生变化的股票日比例和变化幅度的中位数。两份分片都已存在，不需要额外计算。
4. **交接清单** `handoff.json`：代码 revision、参数表目录与哈希、`runtime_parameters_v2.json` 路径与哈希、两天的耗时与资源记录、已验证的资源配置，以及正式计算可直接使用的完整启动命令。不启动 601 日计算。

### Task 5：回传与报告

1. 回传到本地 `reports/2026-10/<日期>-old-factor-recompute-preparation-evidence/` 的只有汇总材料：参数表 manifest、`runtime_parameters_v2.json`、结构参数对照表、各阶段测速与资源记录、回归比对结果、新旧因子对照统计、`handoff.json`、`SHA256SUMS`。不回传面板、逐股票日参数表或因子值。
2. 写 `reports/2026-10/<日期>-old-factor-recompute-preparation.md`：各阶段结果位置和版本、绑定回归结论、结构参数新旧对照、就绪试算的耗时与新旧对照、正式计算的外推时长和遗留问题。
3. 提交、推送。601 日正式因子计算和之后的模型重训另起任务。

## 5. 汇报要求

每个阶段结束时按 `docs/prompts/wangly-compute-task.md` 的十项汇报，并分别写明本地提交、GitHub 推送、服务器同步、业务运行四项状态。另外单列：

- Task 0 的核尺度消费点清单和结构依赖核实结果；
- Task 2 回归日全部注册列的比对结果；
- 结构定标测速关卡的分阶段耗时、外推值与估算方法，以及是否做过优化、优化前后的对比；
- 结构参数新旧对照表；
- 就绪试算的耗时、新旧因子对照统计和正式计算外推时长；
- 计划没有写明、由执行者选定的全部默认值。

研究者 2026-10-10 补充：两日就绪试算的新旧因子差异同时包含新核、六组核相关结构参数和 f85 的变化。可独立关闭 z12 与 λ_RV 日支持时，以两日金丝雀证明其余支持数组哈希和计数逐值相同；不能分离则继续采集但不参与估计。

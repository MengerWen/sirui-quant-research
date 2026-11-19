# R06 重做 · 沪深 12 列滚动因子小型预检实施计划

**执行状态。** 固定样本按批进行预检。首轮数值和凭证见[预检报告](../reports/2026-11/2026-11-19-r06-rolling-factor-preflight.md)。沪市频道补跑及两市时效原件见[沪市频道时钟重建与 PIT 核查](../reports/2026-11/2026-11-19-r06-shanghai-clock-and-pit.md)。收益评估、训练、全市场扩样和全历史生产另行决定。

**目标。** 对 12 个已有列定义回答三个问题：移到后续五分钟窗后，能否逐值复现定义；每个决策点实际能知道什么；行情读入、共享回放和各因子组分别花多少钱。输出供 R11 判断哪些列值得进入开发期验证。

**实现。** Python、NumPy、pandas、既有盘口回放和评分器、Parquet、项目 guard。沪深分别沿用正式订单定义。逐股逐日读取有界行情前缀，复用同一可见事件流；生命周期、盘口、逐单分数和最终列分层计时。首版保留独立截断重算作为正确性对照。后续实施者按本计划逐项执行，适用时使用 `executing-plans`。源码核对基线为 `db1b8bdb311f`；实施时记录实际运行 SHA 与基线差异。

## 1. 股票、日期、截点与列名

时区为 Asia/Shanghai。`T` 是预定决策时刻，逐笔统计窗为 `[T−5分钟, T)`；窗首计入，窗尾留给下一窗。开盘前及窗首前的行情用于恢复盘口、频道顺序和在途订单；每列分子、分母照其正式窗口归属计算。GAINMASS 使用昨日完整交易日和 T 点最新允许的本分钟端点，昨日成本分布在所有截点间共用。第一轮只用五分钟窗。

| 批次 | 交易日 | 交易所及股票 | 截点（含首尾） | 目的 |
|---|---|---|---|---|
| A | 2024-07-02 | XSHG 600000、603586；XSHE 000001、300941 | 09:35–10:30，每分钟，共 56 个 | 旧 R06 首日，开盘对账和连续滚动 |
| A | 2026-06-30 | XSHG 600000、603586；XSHE 000001、300941 | 09:35–10:30，每分钟，共 56 个 | 同名证券、另一交易日，复查迟到、稀疏窗和覆盖 |
| B 常规对照 | 2024-07-02 | XSHG 603586；XSHE 300941 | 09:35、09:36、09:40、10:00、10:30 | 复用 A 的输入身份；首窗、重叠窗、不相交窗和较晚时段 |
| B 重股 | 2024-10-23 | XSHG 600839 | 09:35、09:36、09:40 | 既有完整路径 4,238.99 万候选，成功单股 17.04 分钟；逐窗检查 F40 匹配和内存 |
| B 重股 | 2026-03-19 | XSHE 000988 | 09:35、09:36、09:40 | 深市 P75 输入日有该重股的独立性能剖析；核对深市尾部负担 |

常规对照指用于对账的指定股票，未假定其负载等于市场中位数。重股按历史计算负担选择，日期与截点均在读取本轮结果前固定。缺行情、缺参数、不可识别或资源不足时保留原位置和原因；不得用别的股票、时点或零值补齐。[旧 R06 工程样本](../reports/2026-11/2026-11-18-intraday-roadmap-r06-cancel-gap.md) · [沪市重股](../reports/2026-11/2026-11-01-sse-factor-production.md) · [深市重股与日期](../reports/2026-10/2026-10-24-corrected344-p75-factor-benchmark.md)

| 批次 | 正式列定义与方向 | 市场 | 本次核对的含义 |
|---|---|---|---|
| A | CPH01 卖、CPH04 卖、CPH01 买，均为周期 1,000 ms、热核 20 ms，年龄带 `[1,10)` 秒 | 沪、深 | 同一订单申报到撤单的寿命；CPH01 按方向内合格事件对数归一，CPH04 按该方向全部合格订单数平方归一。买卖分开选事件。 |
| A | `dm01_exact_sell`、`dm04_price_cap_sell`、`dm07_fresh_match_sell`、`dm11_recent_sell` | 深 | 基础精确匹配；只够对手一档；同价但一档量比严格早于一秒前的状态改变；临近 T 的 60 秒半衰期加权。四列共用双边经济订单分母。 |
| A | `VAR-TPLUSONE-GAINMASS-001-01`、`VAR-TPLUSONE-GAINMASS-001-04` | 沪、深 | 昨日成交量加权的正浮盈幅度、昨日成交成本严格低于当前价的量占比。 |
| B | `f13_refresh_c` 卖、`f40_iceberg_c` 卖、`f99_maker_refresh` 卖 | 沪、深 | 同价刷新、成交后补量、两者的逐单最大值乘下单前的被动近最优报价指标；各按正式方向和分母归约。 |

A 共 8 个股票日、448 个股票截点；每种数据口径应有沪市 `4×56×5=1,120`、深市 `4×56×9=2,016`，合计 **3,136 个值位**。B 共 4 个股票日、16 个股票截点，每种行情／参数组合 **48 个值位**。一个值位对应一个确定的因子、股票和截点，状态可以是有效、正式定义缺失或预检未通过。对照实现、计时重复、不同口径分别记账。全案 12 个定义，沪市 8 列、深市 12 列。

## 2. 实现任务与函数复用

- [ ] **建立固定清单及单入口。** 拟新增 `scripts/probe_intraday_r06_rolling_factors.py`、`scripts/tests/test_intraday_r06_rolling_factors.py`。入口按 `A` 或 `B` 选取上表；`--scope-only` 离线列出股票、截点、正式列名、来源版本及预计格数，发现重复键、错方向、跨市场映射或格数不符即退出。禁止从列名前缀猜参数。沪市用[正式 340 列集合](../reports/2026-11/2026-11-05-sse683-factor-atlas.md)，深市用[正式 344 列集合](../reports/2026-11/2026-11-01-szse-incremental-production.md)，成本两列用[GAINMASS 第 15 轮签收](../research/factor-candidates/reviews/2026-11-05-batch2-tplusone-acceptance-r3.md)。从原值分片按市场、交易日、代码、完整列 ID 取 09:35 锚点，核对集合、分片和参数哈希；网页聚合值不能逐股对账。
- [ ] **按以下顺序适配共享路径。** 保留正式入口的开盘默认参数与输出，给预检使用的底层调用显式传 `window_start`、`cutoff` 和输入口径。仅拟新增预检编排、独立参考检查、计时与收据；算法细节优先复用原函数。绝对时钟有市场语义，例如早盘开市、集合竞价和交易日边界，要同滚动统计窗分别传递。

| 部分 | 复用入口与适配点 | 必须核对的中间结果 |
|---|---|---|
| 取数、顺序和窗口 | 复用 `snapshot.query_plan.QueryPlan.for_research`、`DataTimeInterval`、`iter_raw_day_by_code`。参考[原预检](../scripts/probe_intraday_rolling_cancel_gap.py)的逐日有界读取、检查点和回读。`order/trade/cancel` 都读取 `data_time`、`received_time` 及正式 ID、频道、序号、价量、买卖引用等字段；持有所有截点需要的前置状态，页间续接。复用 [canonicalize_event_block / split_event_windows](../因子/algobench/src/algobench/event_windows.py)。 | 页范围和边界、表别行数与字节、重复与冲突、两种时钟、最后可见序号、窗首前存量单。历史标签和 B0 分数不是输入。 |
| 沪市公开订单与频道时钟 | 以[正式单股路径](../因子/algobench/src/algobench/formal_sse_production.py)的 `reconstruct_eligible → build_public_input` 为准。复用 [stock_clock_part / StreamingEquityClock](../因子/algobench/src/algobench/formal_sse_clock_stream.py) 及 [public_order_facts](../因子/algobench/src/algobench/sse_public_adapter.py)。核对 [stock_event_stream](../因子/algobench/src/algobench/formal_sse_inputs.py) 的 09:35 过滤、排除接收时间的字段表、频道凭证的截止点，以及[数值重建](../因子/algobench/src/algobench/sse_reconstruction.py)和公开订单事实里的 09:30。 | 按相同数据口径证明 `Q_equity` 频道背景及鲁棒的股票日身份；优先复用有相同覆盖、时钟和截点身份的来源。需要读取的背景证券计入 I/O，背景证券不扩成评分样本。只读目标股票时若无法重建频道顺序，将依赖它的输出标为缺证。正式公开输入与旧预检的 `phase_lifecycle` 分别核对。 |
| CPH | 深市复用 `build_cancel_phase_lifecycle`；沪市使用正式 `public.lifecycle / public.events`。[compute_phase_from_lifecycle](../因子/algobench/src/algobench/cancel_phase_panel.py) 显式传 `direction=buy/sell`。其下[build_cancel_phase_event_table / compute_cancel_phase_bank](../因子/algobench/src/algobench/cancel_phase_factors.py)共用卖侧寿命表及 FFT 分子，输出 CPH01 和 CPH04；买侧复用生命周期并单独归约。 | 频道＋订单号、同方向、申报和撤销均在窗内、10 ms 网格、年龄带、数量守恒、未知来源、合格订单数和事件对数。CPH04 分母保留未撤销的合格订单。原 R06 的 `total`、500 ms 和相邻撤单间隔不作正式数值锚点。 |
| 深市 DM | 沿正式 `project_depth_match_events → score_depth_match → aggregate_depth_match`。复用 [ReplayPlan 与逐单盘口投影](../因子/algobench/src/algobench/depth_match_panel.py)及[打分、归约](../因子/algobench/src/algobench/depth_match_factors.py)。投影入口、`_canonical`、DM11 衰减终点均要传实际截点。[SharedDepthReplay](../因子/algobench/src/algobench/formal_shared_depth_replay.py) 原命中条件锁定开盘窗；拓展缓存身份，或先走逐窗参考实现。全组归约若经过未入选的 DM12，连带处理其写死的开盘分钟箱，或只调用已验等的选列路径。 | 逐单 `Q,D1,D2,p1,p2,A,B1`、滞后一秒盘口、提交时间、经济订单资格、未知掩码；遇到锁盘、单边、同毫秒及跨频道不确定时沿用正式规则。记录每窗回放次数、复用次数及双边分母。 |
| 昨日成本 | [minutes / references](../scripts/run_factor_candidates_tplusone_round15.py) 追溯封存的分钟线、交易日历、昨收及当天生效的参考昨收。[minute_grid / reduce_day / scalar_cost](../scripts/factor_candidates_tplusone_round15.py) 分别用于昨日 240 根校验、正式公式和独立复算。把今日固定 09:35 选线改成传入当时可用端点；只取 `mass` 和 `winning_fraction`。 | 昨日零量分钟剔除、正量无有效金额留缺、成本仅按 `k=当日有效前收/昨日收盘` 调价、股数不调。今日端点零成交或缺价留缺。若做前缀加速，将昨日成本排序，缓存成交量及“量／成本”的前缀和，用严格小于现价的同一切点生成两列；以标量版逐窗核验。 |
| 卖侧刷新 | F13 复用 [score_same_level_refresh](../因子/algobench/src/algobench/formal_scorers.py) 的配对候选、同价变换、局部最优与订单归属。F40 沿同文件 `_score_f40_staged_paths` 调用 `build_f40_trade_episodes → match_f40_sources → score_f40_paths`。F99 复用[订单上下文](../因子/algobench/src/algobench/formal_contexts.py)的 `x06_passive_neartouch`、[逐单组合](../因子/algobench/src/algobench/algorithm_purpose_factors.py)的 `p02_maker_refresh` 和[方向归约](../因子/algobench/src/algobench/formal_aggregation.py)的 `reduce_count_directional_matrix`。保留市场特定的公开订单、纯成交处理、观察期、双边订单分母。 | 输出逐单顺序、有效掩码、F13 匹配端点、F40 成交片段／匹配／路径、被动近档贡献与卖侧分子。不得从已聚合的 F13、F40 两个股票值重构 F99。处理用途函数明确的 09:35 截止；对照所选贡献与全引擎输出后再跳过其他用途计算。 |

## 3. 行情 PIT 与参数 PIT 分开验收

### 3.1 同一截点保留三种对照

| 对照口径 | 输入及用途 | 验收方式 |
|---|---|---|
| **E：正式事件时间对照** | 行情按 `data_time < T`，使用原正式参数与原市场定义；从可用前缀恢复盘口。 | 09:35 与正式股票原值对账；随后各截点与从头截断重算比较。用于识别实现或窗口归属偏差。 |
| **R：当时收到的行情，同一参数** | 逐笔必须同时满足 `data_time < T`、`received_time < T`；在可见前缀内按市场认可的频道顺序应用。固定 E 的参数，计算 `R−E`。 | 逐表记录迟到笔数、序号缺口、覆盖状态、分母和数值差。单列“行情可证／不可证”。晚到数据可以影响之后的截点，已经发出的值保持不变。 |
| **P：行情与参数均按当时可得** | R 的行情，配合同一市场、来源截至日及可用时间均合格的参数。对照 `P−R`；定义常数相同的 CPH、DM 可按身份复用 R。GAINMASS 另核参考价与昨日分钟版本。 | 分列登记 `market_pit`、`parameter_pit`、`formula_match`。仅当依赖均可证且实现对账通过时，标为可交 R11 的工程样本。R 或 P 缺证时保留 E；依赖相同的 R、P 引用同一结果。 |

- [ ] **核接收时间的含义。** 查字段来源和时区、精度、是否为当时行情接收或事后入库、各表是否共用可比时钟，保存版本与来源凭证。按日／表统计空值、接收早于业务时钟、跨分钟、重复、乱序。异常逐条归因至影响的股票、频道和截点；不能界定时保留不可判状态。去重使用正式消息键；完全相同的重传以可证明的最早到达为准，同键不同载荷不得任取一个。批次间不得复用不同到达口径的盘口或 F40 匹配缓存。
- [ ] **核逐笔完整性。** 分别检查盘口初始化、连续竞价开始、窗首前挂单以及 T 前最后可证的频道前缀。按市场数据协议或签收的完整性水位解释序号跳跃；跨证券频道需有规定的背景，看到某股票自身序号不连续不等于行情丢包。发现不可解释的前缀缺口，受影响的盘口／生命周期输出留缺并记原因。`l2.snapshot` 可用于独立对碰和心跳，9 秒快照覆盖单独列示。
- [ ] **核分钟线的可用时间。** 历史标签写 `09:45` 只能识别结束区间。要求来源证明该版本在决策时实际可见，确认发布精度及边界；与迟到逐笔聚合的比对只作诊断。分辨不出“恰好 T 发布”与“先决策”时按严格先到处理；可另报首次可用时间和延迟。不能用上根价格冒充本根，不能读入 09:46 线修正 09:45 的值。昨日完整成本分布、公司行动和参考昨收也记录 as-of 与修订版本。
- [ ] **核冻结参数的血缘。** 清单逐项列参数名、值或内容 SHA、适用市场／因子、校准起止日、最晚输入可用时间、版本冻结或可重建时间、版本来源及回退链。F13 查其消费的时间／事件、价量等配对核与候选门；F40 加查 `f40_matching_gates`、`theta40_L` 和 `lambda40`；F99 继承两者并核 x06 及分母配置。[沪市 runtime](../因子/algobench/src/algobench/formal_sse_runtime.py)、[深市 runtime](../因子/algobench/src/algobench/formal_runtime_corrected344.py)及[核校验](../因子/algobench/src/algobench/formal_structural_binding.py)绑定的完整 601 日样本截至 **2026-06-30**。B 的所有日期均在其内，旧包只能给 E／R 用。P 优先找可追溯的历史版本，估计数据上限取研究日的前一交易日，连同实际可用性验证；既无当时版本又缺足够证据时，状态为“参数 PIT 未证”。由当时可得资料事后因果重建的版本须单列，不能声称当年实际部署。额外定参需单列成本并另定运行范围。CPH 热核、年龄带、DM 衰减等事先固定的定义常数登记为研究设定，区别于在历史区间估出来的参数。
- [ ] **做反证。** 在固定已收前缀下加入、删除或打乱 T 后消息，修改 T 后成交及撤单、延迟一条窗内消息的到达，使之跨过 T，再打乱未来分钟和未来参数版本。前一类变化应保持原输出、计数和掩码；跨 T 的消息应从当前前缀消失，在下一合格前缀才可用。至少覆盖窗首、恰好 T、同毫秒不同序号、晚到原委托、零分母、无成交分钟、DM 的精确一秒边界、F40 的后续补单。已接受的检查点附前缀哈希和参数哈希。

**例：09:45 的决定。** 09:44:59 成交、09:45:01 才到达的消息进入 E，不进入该点的 R 或 P。在 09:46 计算中，它可以更新盘口；计入哪些分子由该列的五分钟窗归属决定。09:45:00 整发生的逐笔同样留给后续窗。若 09:45 分钟线实际在 09:45:02 才发布，09:45 的 GAINMASS 记“端点尚不可用”，原价另存作事后对照。记录每点的预定 T、最后依赖到达时间、完整性水位确认时间、计算完成时间。离线重放的耗时单列为处理延迟估计；未来交易评估以真实可用且完成计算后的首个执行窗口为起点。

## 4. 执行顺序和数值对账

1. **离线实现与回归。** 先用小事件夹具固定上一节的期望值，再参数化截止点。运行现有 [CPH 方向](../因子/algobench/tests/test_cancel_phase_directions.py)、[DM 逐单参考](../因子/algobench/tests/test_depth_match_factors.py)、[共享盘口](../因子/algobench/tests/test_formal_shared_depth_replay.py)、[F40 匹配](../因子/algobench/tests/test_formal_f40_stages.py)、[GAINMASS 截断](../scripts/tests/test_factor_candidates_tplusone_round15.py) 和新增预检测试。Windows 用 `scripts/run_windows_pytest.py`、本任务专属日志与 `--basetemp`。验收产物为固定清单、测试退出码和命名断言。
2. **A 先对开盘、再跑 56 点。** 先用 E 复现 8 个股票日的开盘锚点；随即对同一股票逐分钟生成 E、R、有证据的 P。以同一份内存原料做慢参考：每个 T 物理裁掉未来及未到记录，从有效起始状态重建；CPH 用独立相位格计数／直接核求和，DM 独立取订单提交前的盘口并作标量打分，GAINMASS 用 `scalar_cost`。全 448 个股票截点核对，尤其记录 09:35 过渡到 09:36 时哪些申报移出、哪些订单仍留在盘口。
3. **B 先常规、再重股。** 每个股票日以相同 E／R／可用 P 身份从头截断作参考，检查三列全部计划截点。优先回读已签完整引擎的 09:35 原值；缺少逐单证据时仅针对所需股票的开盘做正式路径对照。滚动参考每窗重新生成配对和 F40 匹配，与共享版对比，保存匹配 ID／权重／归属的摘要与首个差异实例。两只重股分别在独立 scope 中串行，从 09:35 的内存／候选规模准入后再做后两窗。
4. **数值门槛。** 订单键、方向、可观察订单数、计数组成、布尔值和 NaN 位置逐项完全一致。同代码同输入的确定性输出比较原始值；独立算法浮点归约，CPH 绝对误差 ≤`2e-12`，DM 用 `rtol=1e-12, atol=1e-14`，GAINMASS 沿签收尺度 `rtol=1e-6, atol=1e-8`。F13／F40／F99 同订单轴与匹配身份须一致，拟用 `rtol=1e-12, atol=1e-12` 比较独立归约，单报最大误差。原值若为低精度储存，先按正式存储精度对齐并记录类型。跨行情口径或参数版本的差值单报。真实样本若全缺或全零，只签收对应分支；有效分支用有预期值的夹具验证并标明实际样本覆盖。
5. **恢复。** 以 `批次/市场/股票日/行情口径/参数SHA/截点清单` 为身份，连同实现与原料版本原子写入。参考[旧预检 validate_checkpoint](../scripts/probe_intraday_rolling_cancel_gap.py)和[durable_bytes / durable_json](../因子/algobench/src/algobench/durable_control.py)。用一个已完成的常规股票日重启并记录命中、零重复取数及下一未签收单元；未完成或哈希不符的记录不算完成。

## 5. 如何量出共享成本与因子增量

所有比较固定股票日、截点、行情前缀、市场规则、参数与 worker 配置。用单调墙钟 `perf_counter_ns`，并采集 worker／子进程 CPU 与 guard 的 cgroup 计数。先作串行阶段剖析以明确归属；允许并行的端到端路径另作整段实测。

| 计时项 | 起止范围 | 一并记录 |
|---|---|---|
| 取数与规范化 | 从首个读取请求到原料可消费，分 L2、沪市频道背景、分钟和参考表；页解析、去重与排序单列 | SQL 数、页／行／字节、等待、校验失败、热缓存命中 |
| 共享回放 `S` | 已规范化的内存事件 → 截点可见前缀 → 生命周期、订单轴、入场前盘口及检查点。各下游使用同一份不可变输入 | 每股日、截点、实际回放次数、事件数、两档／额外前态、内存峰值。沪深分开；A、B 若需不同深度或字段，分别测各自的 S |
| CPH 增量 | 共享生命周期 → 卖侧事件表及核 → 两个卖侧值，另测买侧事件表及核 | 买卖订单／撤单数、相位格数、缺失；完整 bank 如有附带计算一并计入 |
| DM 增量 | 共享盘口 → 尚未生成的 DM 专属投影及一秒滞后查找 → 四个方向值 | 投影成本和四列归约分列；只在深市计。回退重放的次数和时间单列，归入实际总成本 |
| GAINMASS 增量 | 昨日分钟校验、调价、成本准备单列；再从今天各端点查价到两列输出 | 昨日分钟数、准备时间、每点查询、可用端点数。该组独立跑时共享 L2 回放成本为零 |
| F13／F40／F99 增量 | F13 候选→匹配→归约；F40 成交片段→候选→精确匹配→路径归约；F99 在两列逐单分数就绪后计算 x06 中尚未准备的部分、乘积与方向归约 | 候选边、保留边、匹配数、最重单侧图、匹配工作内存／缓存、F99 额外耗时；同时报独立取得 F99 的全依赖成本 |
| 审计与输出 | 参考重算、未来扰动、写入、回读、恢复检查分别计时 | 业务命令墙钟、guard 总墙钟、CPU 秒／有效墙钟、峰值 RSS／cgroup 内存、swap、冻结和等待 |

**两种相互校验的测法。** ① 在同一只股票、同一内存原料上，按阶段直接计时。② 用同一前缀作配对运行：`S`；`S+CPH`；深市 `S+DM`；单独 `GAINMASS`；A 全组合。B 用 `S`、`S+F13`、`S+F40`、`S+F13+F40`、`S+F13+F40+F99`。最后两次之差衡量 **已有逐单分数后新增 F99** 的成本，最后一次减 S 衡量 **为取得 F99 所需的整组增量**；不把 F13/F40 记两遍。组合差与直接阶段计时有偏差时检查缓存、分配、通道重放和并行重叠，保留原始结果。

常规样本取一次首次端到端测量，注明数据库／操作系统缓存是否可知；同一原料在内存预热 1 次，交替上述组合顺序测 3 轮，报中位数和逐轮值。每轮清空不属于 S 的派生结果，缓存命中另表，不重新发 SQL。**重股只跑一次逐阶段插桩的完整路径及必要的独立正确性比对**；配对消融和三次重复限常规样本。重股两条路径分别标注缓存命中，不用一次峰值冒充稳定分位数。端到端跑给出每股票日时间、每截点增量、有效核和吞吐；共享阶段只记一次，重叠的 worker CPU 秒和 I/O 墙钟不得相加为总墙钟。

计时以 E 的全矩阵作为可复核的性能基线；R 另报按接收时间建立前缀、处理缺口和生成因子的实际成本，P 仅在参数与 R 不同且可证时另算。固定输入快照、前一交易日分钟分布、JIT 首次编译及参数加载分别标记是否计入。阶段锁定同一市场、股票、截点和口径再求差，报告单位用秒／股票日、毫秒／截点以及事件／秒。普通股票的 56 点之间可报告中位数和最慢点；不从一个重股时点估市场尾部概率。

## 6. 运行入口、资源和交付

下列为**实施后拟提供的接口**。当前审阅对象只有本计划。`--scope-only` 仅读取本地登记，不访问行情；数据模式需要独立的批次参数，不能因 A 结束自动启动 B。业务命令通过仓库的 `scripts/run_guarded.py` 启动；账号、代码 SHA、预算、唯一控制目录及正式来源清单在运行前填入并验签。示例中的 B 子集在上表内进一步限界。

```text
python scripts/probe_intraday_r06_rolling_factors.py --batch A --scope-only
python scripts/probe_intraday_r06_rolling_factors.py --batch B --scope-only
python scripts/probe_intraday_r06_rolling_factors.py --batch A --revision <sha> --control <A-dir> --sources <approved-source-manifest>
python scripts/probe_intraday_r06_rolling_factors.py --batch B --subset ordinary --revision <sha> --control <B1-dir> --sources <approved-source-manifest>
python scripts/probe_intraday_r06_rolling_factors.py --batch B --subset heavy-sh --revision <sha> --control <B2-dir> --sources <approved-source-manifest>
python scripts/probe_intraday_r06_rolling_factors.py --batch B --subset heavy-sz --revision <sha> --control <B3-dir> --sources <approved-source-manifest>
```

- [ ] **资源准入。** 执行前按[服务器规约](../AGENT.md)、[计算效率规约](../docs/agents/compute-efficiency.md)和[存储规约](../docs/agents/storage-lifecycle.md)核对账号空闲、GitHub／服务器精确 SHA、交易窗口、共享锁、账户及对象存储余量。复用分页 SQL，账户合计默认并发 2。常规样本优先按股票日并行，原生线程避免嵌套；同股对照串行。重股先确认候选规模、匹配工作集与当前可用内存；每次只放行一个重股，guard 上限遵循账户 16 核、100 GiB、swap 0。预测将触及内存门、持续内存压力或出现 OOM 时，停该单元，记录最后阶段、输入规模及遗留截点。资源额度是上限，实际核数、吞吐及峰值须实测。已有开盘重股工时、旧撤单代理的 TB 读量都不作本轮预算。
- [ ] **保留结果。** 公司端一个唯一任务根，保存 `manifest.json`（计划、源码、来源、参数、样本身份）、`values.parquet`（原值／固定 09:35 值、分子分母或适用诊断、有效性与可用时点）、`pit-audit`、`timing`、逐单元检查点和 guard 凭证。收尾报告按批、市场、组列出应有／实际／有效／缺失／受阻格数，并给首次差异及原因。无须复制公司逐笔到本机；本地只保留计划与必要聚合收据。拟定本地聚合留存上限 10 个文件、20 MiB；实施者先按样本和频道背景估计服务器热峰值／输出字节，按准入结果登记。校验回读及恢复通过、最后消费者确认后按[本地生命周期规约](../docs/agents/local-artifacts.md)处理临时载荷，复查点为预检交付日。
- [ ] **停止与移交。** 同口径对账差异、未来扰动改变前缀结果、正式来源冲突时暂停受影响路径，保留首例；独立组可完成自己的检查。行情或参数时效缺证时仅报告已验证层级。A、B 分别交付“可进入后续开发期验证／仅公式或性能通过／待补哪项证据”的逐列结论。小样本只回答计算正确性、可用时点、覆盖与成本；是否扩大股票池、估计参数或检验滚动值相对 09:35 固定值的收益，由研究负责人审阅结果后决定。

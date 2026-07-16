# 《最初构建因子》现有实现对齐与状态化更新 Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 只修改 `PLAN/最初构建因子.md`，把服务器 Doris Level-2 的真实字段与访问架构、当前代码已经实现的能力、当前近似实现与正式 09:30—10:30 因子口径之间的缺口写清楚，使文档同时成为研究定义和可审计的实施状态说明。

**Architecture:** 采用“证据优先 + 三态标注”的文档结构：服务器实测与当前代码/测试决定“已实现”，语义相近但窗口、分母、打分或因果口径不同的能力标为“已有基础，需适配”，其余保留为“待实现”。物理数据抽取与逻辑因子窗口严格分层：Doris 仍按当前生产架构整日抽取并在内存按 code 分发，但本因子消费者只允许使用开盘前上下文和 `[09:30,10:30)` 证据，绝不把 10:30 后事件传入生命周期、配对或打分逻辑。

**Tech Stack:** Markdown、Apache Doris Level-2 `order`/`trade`/`cancel` 字段契约、Python/pandas、`snapshot.OrderBook`、lowlat、ClusterLOB、AlgoBench、pytest。

---

## 0. 本次研究后应冻结的事实

### 0.1 证据优先级

按以下顺序判断文档中的“已完成”，后级材料不得覆盖前级事实：

1. 当前提交 `9e4260f` 的代码与通过的单元测试；
2. `PLAN/服务器Doris实测结果_2026-07-15.md` 中明确标记为真实服务器实测的内容；
3. 各项目 `RUN_NOTES.md` 中记录的历史真实数据运行结果；
4. 旧 PLAN、README 中的目标、估算或历史口径。

本次没有连接 Doris，也没有补跑真实数据 benchmark；不能把 dry-run、估算或代码可支持的能力写成新增服务器实测。

### 0.2 统一状态标签

目标 PLAN 增加并只使用三种状态：

- **已实现并验证**：当前代码已满足本节语义，且有测试或已记录的真实数据证据；
- **已有基础，需按本 PLAN 适配**：已有可复用模块，但至少一项正式口径不同；
- **待实现**：当前代码没有对应产物或关键语义缺失。

“已有同名列”“能从现有字段算出”“历史上跑过近似因子”都不能单独升级为“已实现并验证”。

### 0.3 当前能力与正式 PLAN 的总览

| 主题 | 当前事实 | 在目标 PLAN 中的状态 |
| --- | --- | --- |
| Doris 网关 | 唯一入口、单日单表一条 SQL、明确列、`ORDER BY code, channel_no, seq`、pyarrow 流式、按 code 内存分发 | 已实现并验证 |
| 原始字段 | `order` 10 列、`trade` 9 列、`cancel` 7 列；盘口与生命周期字段均为派生量 | 已实现并验证 |
| 事件顺序 | 交易所 `seq` 是 channel 内权威顺序；单票 channel 恒定的证据来自本地样本验证（非服务器实测），生产路径以运行时逐票校验兜底 | 已实现并验证（证据为本地样本 + 运行时校验），但需改写旧的 `seq` 同值再看 `data_time` 说法 |
| 订单簿 | 全深度价位量与订单 remaining 可回放，M/U 已特殊处理，深沪差异已有测试 | 已实现并验证 |
| 生命周期 | lowlat/ClusterLOB 已有提交、成交、撤单聚合、remaining、fill ratio、守恒检查 | 已有基础；缺逐事件前剩余量、首末事件完整字段、严格终态、窗口删失状态 |
| 动作前盘口 | ClusterLOB 六特征和 lowlat BBO before/after 已因果实现并测试 | 已有基础；尚无统一全字段 pre-state 表，也无订单前方排队量 |
| 因子窗口 | 当前 AlgoBench attention 使用全天连续竞价，不是 `[09:30,10:30)` | 需适配，不能标为正式完成 |
| 三种聚合 | 9 组 binary trace × count/qty/amount = 27 列已经实现并跑过真实数据 | 已有基础；不是本 PLAN 的 soft score、coverage 和正式命名口径 |
| 撤单—重挂与链 | lowlat 有 first-candidate 一对一贪心连接、SRuns、敏感性网格与合成恢复 | 已有基础；不是软边权、mutual/global matching、拆分/合并图 |
| 响应 | lowlat hazard 与 CCP SRESP 存在；SRESP 历史运行因耗时被推迟 | 已有基础；不是本 PLAN 的条件基准超额响应因子 |
| 未来收益 | 已有复权 open/close、停牌标记和 9 个 1/2/3 日 cc/co/oc 标签 | 已有基础；基准不是 D1 10:30，且没有 D2/D3/D4 VWAP |

## Task 1：给目标 PLAN 增加“当前实现状态”入口

**Files:**

- Modify: `PLAN/最初构建因子.md:1-8`
- Reference: `README.md:47-89`
- Reference: `PLAN/服务器Doris实测结果_2026-07-15.md`
- Reference: `docs/storage-boundary.md`

**Step 1: 更新文档定位**

保留“研究假设与因子定义说明书”的定位，但补充：本文同时记录与当前工程的对应关系；状态截至 2026-07-16、代码基线 `9e4260f`。

**Step 2: 增加证据与状态规则**

把 §0.1—§0.2 的证据优先级和三态标签压缩为目标 PLAN 开头的“阅读说明”。明确历史 `attn__*` 列不因名称相近而自动等于新正式因子。

**Step 3: 增加服务器架构边界**

写明本因子不新增 Doris 访问路径，直接复用唯一网关与日级调度；原始行只驻留内存，允许落盘的是 lifecycle、feature、panel、manifest、report 等派生产物。

**Step 4: 检查定位没有变成工程实施清单**

PLAN 仍以定义“算什么”为主，代码路径只作为“当前证据/复用点”，不把服务器迁移总计划复制进本文。

## Task 2：重写 §2.1 事件顺序与 §2.2 订单键

**Files:**

- Modify: `PLAN/最初构建因子.md:297-331`
- Reference: `lv2_snapshot_workspace/src/snapshot/io.py:28-60`
- Reference: `lv2_snapshot_workspace/src/snapshot/io.py:174-191`
- Reference: `lv2_snapshot_workspace/src/snapshot/events.py:22-30`
- Reference: `因子/lowlat/src/lowlat/events.py:26-61`

**Step 1: 用服务器字段事实替换旧排序描述**

正式写成：物理查询按 `(code, channel_no, seq)` 排序；股票—日消费者先验证单票 channel 恒定，再以 `seq` 为因果顺序。`data_time` 用于时间窗和自然时间差，不作为合法重复 `seq` 的兜底排序；若同一 channel 出现重复/倒退 `seq`，应记数据质量异常。

**Step 2: 明确 `received_time` 的用途**

仅保留链路延迟诊断用途，不参与因果顺序、撤单—重挂时差或参与者反应时间。

**Step 3: 对齐代码内键与落盘键**

说明回放器在已经切成单股票—日后用 `order_id` 作内存键是安全的；跨产物正式主键仍为 `(date, code, order_id)`。`channel_no` 既不进入身份键，也不进入因子证据；配置中的 same-channel 条件在单票深市数据内是冗余校验，不得解释成参与者信息。

**Step 4: 加入深市适用条件**

trade 通过 `bid_id`/`ask_id` 回填两边订单，cancel 通过 `order_id` 回填；只把深市引用完整性作为本版正式前提，不把沪市缺失主动方订单的宽松路径混入本因子版本。

## Task 3：详细改写 §2.3 生命周期，区分现有表与正式表

**Files:**

- Modify: `PLAN/最初构建因子.md:332-365`
- Reference: `因子/lowlat/src/lowlat/lifecycle.py:8-84`
- Reference: `因子/clusterlob/src/clusterlob/lifecycle.py:6-49`
- Reference: `因子/algobench/src/algobench/data.py:77-157`
- Reference: `lv2_snapshot_workspace/src/snapshot/orderbook.py:19-124`
- Test reference: `因子/lowlat/tests/test_lowlat_runs.py`

**Step 1: 先列出服务器原生字段与派生字段**

明确 `submit_qty/price/side/ord_type` 来自 order，成交序列来自 trade 的 `bid_id/ask_id`，撤单序列来自 cancel 的 `order_id`；`remaining_before`、终态、taker/maker、删失标记都不是 Doris 原生字段，必须在顺序回放中派生。

**Step 2: 如实记录当前 lifecycle 已有字段**

写明 lowlat 当前已有 `submit_ts/seq/pos/price/qty`、trade 列表与序号、累计 traded/cancel qty、remaining、fill ratio、首撤时间、启发式 taker、守恒报告；ClusterLOB 另有 `cancel_ratio`、`n_child_events`、`last_event_time`；AlgoBench extension 另补了 pre-order BBO 距离、depth rank、end_state 与 life_s。

**Step 3: 明确当前字段不能直接当正式完成**

指出 lowlat 当前 `terminal_ts` 是“首撤，否则首成交，否则提交”，attention 又直接调用 lowlat 基础 lifecycle；这不等于本 PLAN 所需的最后相关事件或严格终态。当前 `is_taker` 也只是“首成交距提交不超过 3 个事件”的启发式，尚未结合 pre-state、ord_type 和双方 submit seq。

**Step 4: 冻结正式 lifecycle schema**

目标 PLAN 至少要求：

- `date, code, channel_no, order_id, submit_seq, submit_ts, side, ord_type, submit_price_tick, submit_qty`；
- 有序 `trade_events` 与 `cancel_events`，以及 first/last trade、first/last cancel 的 ts/seq；
- 每个子事件的 `remaining_before`、`remaining_after`；
- `traded_qty, cancelled_qty, live_qty, fill_ratio, cancel_ratio`；
- `terminal_seq, terminal_ts, terminal_reason`；
- `end_state ∈ {filled, partial_cancelled, unfilled_cancelled, live_at_1030}`，只描述订单在窗口终点的物理终态；
- `conservation_ok, ref_complete` 等质量标记：守恒失败、引用缺失不进入 `end_state`，而是靠这些标记把订单从相关分母剔除；
- `observable_for_<factor>` 逐因子可判定标记：右删失依赖各因子自己的 $H_k(state)$，同一张订单可以对快撤因子可判定、对重挂因子删失，因此删失只出现在逐因子标记中，不作为订单级终态枚举值。

**Step 5: 改写主动方判定**

深市正式规则优先比较同一 trade 两边订单的 `submit_seq`，再用订单进入前对手 BBO、ord_type、是否 marketable 和 seq 邻接校验；冲突或引用缺失时标为不可判定，不回退为 maker。

**Step 6: 把数量守恒从近似式改成带状态的严格检查**

整数股口径使用 `Q0 = traded + cancelled + live`；若超减、负 remaining、引用缺失或重复终结，记录异常原因并从依赖生命周期的因子分母剔除，而不是 clip 后继续当正常订单。

## Task 4：协调 §2.4、§8.1 与服务器“整日抽取、内存计算”

**Files:**

- Modify: `PLAN/最初构建因子.md:366-414`
- Modify: `PLAN/最初构建因子.md:1977-1990`
- Reference: `lv2_snapshot_workspace/src/snapshot/scheduler.py`
- Reference: `因子/algobench/src/algobench/attention_panel.py:52-99`
- Reference: `因子/lowlat/src/lowlat/events.py:64-140`

**Step 1: 区分物理读取范围和逻辑证据范围**

把“10:30 后不读取”改成“10:30 后事件不得进入本因子消费者”。Doris 仍按服务器最优架构整日抽取一次，以便同一内存日切片服务 snapshot/lowlat/clusterlob/algobench；禁止为了文档窗口把同一天重新拆成多条小时 SQL。

**Step 2: 定义三个逻辑视图**

- `context_events`: 09:30 前，仅用于恢复 09:30 初始簿；
- `evidence_events`: `[09:30,10:30)`，唯一允许用于生命周期、配对、链和评分的事件；
- `future_forbidden`: `>=10:30`，虽然可能存在于共享日内存中，但不得传给本因子构建函数。

**Step 3: 修正“当前已实现”判断**

明确现有 `continuous_only=true` 覆盖上午与下午连续竞价，不能标成正式窗口实现；现有历史 27 列属于全连续竞价基线。后续正式产物必须使用独立 window/version 名，不能覆盖历史列。

**Step 4: 定义窗口内目标订单与上下文订单**

只有 `submit_ts ∈ [09:30,10:30)` 的订单进分母。开盘前订单可留在 OrderBook 中供 BBO/深度/成交对手引用，但不能得到本因子分数，也不能作为窗口内链的起点。

**Step 5: 保留右删失而不偷看未来**

`live_at_1030` 与 `right_censored` 分开：前者是窗口终点仍有剩余量的观测状态，后者表示某个依赖未来动作的因子没有足够观察期。任何 10:30 后成交/撤单都不能反写当前因子。

## Task 5：把 §2.5 改成“已有因果回放基础 + 待统一 pre-state schema”

**Files:**

- Modify: `PLAN/最初构建因子.md:415-430`
- Reference: `因子/lowlat/src/lowlat/book_replay.py:11-44`
- Reference: `因子/clusterlob/src/clusterlob/book_state.py:47-120`
- Reference: `因子/clusterlob/src/clusterlob/features.py:120-158`
- Reference: `因子/algobench/src/algobench/data.py:91-131`
- Test: `因子/clusterlob/tests/test_features_causal.py:17-35`
- Test: `因子/clusterlob/tests/test_synthetic_replay.py:42-77`

**Step 1: 记录已经验证的 pre-state 行为**

写明 ClusterLOB 在 apply_order 前计算 V/Tm/T1/Tprev/SBS/OBS，在 apply_trade/apply_cancel 前记录事件属性；lowlat 可同时保存 best bid/ask before/after；AlgoBench extension 可在下单前记录本方 BBO、BBO 距离与 depth rank。

**Step 2: 区分网格快照与事件 pre-state**

`snapshot.build_snapshots` 表示网格时点已消费 `<= t` 事件后的状态，适合快照与对账，但不能直接当某个动作的 `t^-` 状态。正式因子应从同一个 OrderBook 回放器在 apply 前即时取值。

**Step 3: 冻结统一 pre-state 字段**

对每个 order/trade/cancel 动作至少保存：BBO、top-N/所需全深度摘要、spread、same/opposite depth、imbalance、microprice、订单价所在档位量、最近成交方向/量/强度。所有字段加 `_pre` 后缀，必要时另存 `_post` 仅用于诊断，评分代码不得读取 `_post`。

**Step 4: 如实标记尚未实现的队列位置**

当前 OrderBook 维护价位总量和订单 remaining，但没有价位 FIFO 队列/`qty_ahead` 的正式派生产物。因此“订单前方排队量”“queue improving/optimizing”标为待实现，不得因已有 `depth_rank` 就宣称完成。

**Step 5: 明确 M/U 的 pre-state 参考价**

amount 与 marketability 的正式口径：M 使用进入前对手方最优价，U 使用进入前本方最优价；没有可信 pre-state 时 amount 口径不可判定。当前 attention 对零价单使用首笔成交价回退属于已有近似实现，不作为正式无泄漏定义。

## Task 6：更新 §1 的三种聚合、coverage、命名与历史 27 列关系

**Files:**

- Modify: `PLAN/最初构建因子.md:55-296`
- Reference: `因子/algobench/src/algobench/attention.py:18-59`
- Reference: `因子/algobench/src/algobench/attention.py:119-186`
- Test: `因子/algobench/tests/test_attention.py`
- Reference: `因子/algobench/RUN_NOTES.md` 的 “PLAN 13 Task 2”

**Step 1: 增加现有 27 列 crosswalk**

列出 9 个历史 trace：`ee`、四个 fast-cancel、`cancel_any`、`taker`、`sruns`、`core_union`，每个都有 count/qty/amount。记录 9 股票日 old/new bit-identical、范围与嵌套关系检查已经通过，但这些列是 binary mask、全天连续竞价、旧命名。

**Step 2: 保留正式 soft-score 定义**

正式 PLAN 继续以 `S_i,k ∈ [0,1]` 为核心。历史 binary mask 可以作为 `score_v0_binary` 基线；只有公式、窗口、可判定集合和命名全部对齐的新版本才称正式 `score_v1`。

**Step 3: 修正分母与 coverage 状态**

当前 attention 只有 amount-weight 的可用性摘要，没有 factor-specific count/qty/amount coverage；无后续证据的订单通常直接落入 False。目标 PLAN 保留“三种 coverage 分别计算、低覆盖则 NaN”，并标为待适配。

**Step 4: 修正 amount 权重说明**

限价单用 submit price；M/U 用动作前可见参考价；不可得则只从 amount 分母剔除。不得把当前首笔成交价 fallback 写成已经满足正式定义。

**Step 5: 设计历史列到正式列的非破坏迁移**

历史 `attn__*` 列保持可复现，不改名、不回填；新正式列使用完整的 market/window/clock/scale/sequence/matching/calibration/decomposition/params/score/aggregation 版本。文档增加 legacy-to-formal crosswalk，而不是覆盖旧产物。

## Task 7：给 §3 公共积木增加逐项实现映射

**Files:**

- Modify: `PLAN/最初构建因子.md:432-762`
- Reference: `因子/lowlat/src/lowlat/lifecycle.py`
- Reference: `因子/lowlat/src/lowlat/runs.py`
- Reference: `因子/lowlat/src/lowlat/hazard.py`
- Reference: `因子/clusterlob/src/clusterlob/features.py`
- Reference: `因子/algobench/src/algobench/methods/`

**Step 1: 在每个积木末尾加入短状态块**

状态映射固定如下：

- 连续饱和函数：待实现；当前 attention 多为硬 mask；
- 自然时间、事件位置：已实现；历史活动率归一化时间：待实现；
- fill/cancel ratio：已实现基础；逐事件 remaining：待适配；
- 数量/价格距离：lowlat link 已有 hard tolerance 与 `d_price_ticks`，soft kernel 待实现；
- 盘口接近：pre-order BBO/depth rank 已有，统一 pre-state 与 queue ahead 待实现；
- 可成交与速度：taker/首成交启发式已有，正式 pre-state 判定待适配；
- 撤单—替代连接：first-candidate + used-set 一对一贪心已有，软边权和全局/互选匹配待实现；
- 链：SRuns 已有，拆分/合并图与软链质量待实现；
- 事件响应：hazard/SRESP 已有基础，条件基准超额响应待实现。

**Step 2: 防止算法名称偷换**

明确当前 `_first_link_candidate` 是“找到第一个满足硬条件的未用候选”，不是 §3.9 目标中的 `mutual_best` 或 `global1to1`。只有实现并登记新 matching version 后才能使用对应正式列名。

**Step 3: 记录性能事实但不改变研究定义**

SRESP 历史基准因运行增幅下界超过 131% 而推迟；这只说明当前实现不适合本轮生产，不证明响应类因子无效。服务器新架构可减少重复抽取，但不能把未补测的计算耗时写成已解决。

## Task 8：给 §4 候选因子库与 §5 对照因子增加分层状态表

**Files:**

- Modify: `PLAN/最初构建因子.md:763-1719`
- Reference: `因子/algobench/src/algobench/attention.py`
- Reference: `因子/algobench/src/algobench/litepanel.py`
- Reference: `因子/algobench/src/algobench/methods/m1_ee.py`
- Reference: `因子/algobench/src/algobench/methods/m2_kx.py`
- Reference: `因子/algobench/src/algobench/methods/m3_ccp.py`
- Reference: `因子/algobench/src/algobench/methods/m4_kkst.py`
- Reference: `因子/lowlat/src/lowlat/runs.py`

**Step 1: 不逐个删除研究候选**

保留 53 个主因子和 5 个对照因子的研究定义；在每一层开头增加“当前实现映射表”，避免把尚未实现的因子从研究空间中删掉。

**Step 2: 第一层映射**

`cancel_presence`、固定时间 fast cancel、taker 等已有 binary 基线；fill/cancel ratio、life、部分成交信息已在 lifecycle；连续 urgency、near-touch、burst membership、条件异常寿命仍需正式打分与窗口适配。

**Step 3: 第二至第四层映射**

lowlat `run_links/runs` 已提供 cancel→repost/active execution、lag、数量差、价格差、链 order_ids 与长度；可支持 soft_repost、same-level、price direction、cancel-to-marketable、soft-run 等候选的基础字段。拆分、合并、队列改善、高置信最弱边、完整执行闭环均不得标为完成。

**Step 4: 第五至第六层映射**

best-quote response/hazard 与 SRESP 属已有基础；queue dilution、spread regime、imbalance flip、volatility jump、历史条件超额响应、placebo 校准、idiosyncratic 分解仍待实现。

**Step 5: 对照因子映射**

periodicity、round/fixed quantity、message/volume、one-shot taker 所需底层统计已有；ClusterLOB 有 TWAP/VWAP/POV 合成原型用于恢复测试。但 5 个正式 control share 列及其相同 count/qty/amount/coverage 口径尚未产出，统一标为“已有诊断基础，正式对照因子待实现”。

## Task 9：更新 §6 参数、敏感性与预注册状态

**Files:**

- Modify: `PLAN/最初构建因子.md:1720-1841`
- Reference: `因子/lowlat/src/lowlat/runs_metric.py`
- Reference: `因子/algobench/configs/attention13_m202507.yaml`
- Reference: `因子/algobench/configs/factor_registry.yaml`
- Reference: `因子/algobench/src/algobench/attention.py:40-70`

**Step 1: 记录已有配置冻结与敏感性能力**

当前配置已经冻结 fast-cancel、link window、qty tolerance、price band、run length；lowlat 已跑过 link-window × qty-tolerance 网格；attention 有 config hash、factor registry hash 和 shard fingerprint。

**Step 2: 区分现有 registry 与目标 preregister**

当前 `factor_registry.yaml` 与 attention 内部 registry hash 不是目标 `PLAN/factor_preregister.yaml`，也没有覆盖 53 因子的全版本维度、coverage、raw/idiosyncratic 配对、训练/验证/留出状态。目标清单仍标为待建立。

**Step 3: 保留非择优纪律**

历史阈值因子作为明确的 binary baselines 全部保留；新 soft-score/多尺度版本必须新列名、新参数集 ID，不根据 IC 回写旧版本。

## Task 10：重写 §7 与现有评价框架的关系

**Files:**

- Modify: `PLAN/最初构建因子.md:1842-1976`
- Reference: `因子/algobench/configs/attention13_m202507.yaml:33-52`
- Reference: `因子/algobench/src/algobench/anchors/rqdata_fetch.py`
- Reference: `因子/algobench/research/factor_lab.py:68-107`
- Reference: `因子/factor_lab/src/factor_lab/evaluate.py`

**Step 1: 记录可复用部分**

已有 RQData 交易日历、复权 open/close、停牌状态、1/2/3 交易日推进、日截面 RankIC/分组/缺失值框架可复用。

**Step 2: 明确现有 9 标签不是本 PLAN 的 9 标签**

当前 `ret_cc/co/oc_1d..3d` 以 D1 日收盘或 D2 开盘为基准，没有 D1 10:30 基准，也没有 VWAP。它们只能作为历史评价基线，不能在文档中写成 §7 已完成。

**Step 3: 冻结拟采用的数据源组合**

- D1 10:30 raw close：Doris `trade` 中 `data_time < 10:30` 的最后一笔有效成交；
- D2/D3/D4 open/close：复用现有 RQData pre-adjusted 日线缓存；
- D2/D3/D4 raw VWAP：复用现有 RQData `total_turnover / volume` 日线口径，在字段单位审计通过后计算；
- 调整一致性：以当日 `close_adj / close_raw` 生成 adjustment factor，同时调整 D1 10:30 close 与当日 VWAP；停牌/无有效成交保持 NaN，不前向填充。
- 同批次纪律：前复权价格锚定最新交易日，每逢新除权除息整档历史会重算。收益率是同锚定价格之比，锚定本身不影响结果，但前提是同一股票—日标签的 D1 10:30 close、各日 VWAP 与 D2/D3/D4 open/close 必须在同一次计算中使用同一锚定日生成的同一批 RQData 缓存；禁止混用两个不同时间点生成的缓存文件，重算标签时整批重算。

如果字段单位审计不能证明 `total_turnover/volume` 与日线价格同口径，则目标 PLAN 将 VWAP 数据源回退为当日 Doris trade 聚合，并明确额外日级读取/复用策略；不能静默混用。

**Step 4: 明确尚待实现的十个价格字段和九个收益字段**

保留当前目标列名，但标为“评价基础已有，目标价格构建待实现”。因子与标签的数据边界继续隔离，D2—D4 价格不得参与评分、参数和可判定集合。

## Task 11：逐项更新 §8 边界情况的实现状态

**Files:**

- Modify: `PLAN/最初构建因子.md:1977-2073`
- Reference: `lv2_snapshot_workspace/src/snapshot/orderbook.py`
- Reference: `lv2_snapshot_workspace/src/snapshot/snapshot.py`
- Reference: `因子/lowlat/src/lowlat/events.py`
- Reference: `因子/lowlat/src/lowlat/lifecycle.py`

**Step 1: 已有且可标记验证的边界**

集合竞价/连续竞价状态、M/U 零价不污染盘口、同毫秒以 seq 排序、channel 不是身份、深沪引用差异、价位量超减 strict 检查已有代码/测试。

**Step 2: 只能标记部分实现的边界**

多次部分撤单目前累计 qty，但正式逐事件 remaining 与首末撤单仍缺；涨跌停只有样本 metadata/标志基础；尾部右删失尚未进入三种 coverage；热门股条件 placebo 与因子重叠诊断尚未形成正式产物。

**Step 3: 修正 strict=False 的解释**

某些探索路径为了沪市缺引用使用 `strict=False` 并统计 missing refs；深市正式因子不得把宽松 clip/忽略引用当作正常完成，必须把异常订单标为不可判定。

## Task 12：做一次全文一致性与术语审计

**Files:**

- Modify: `PLAN/最初构建因子.md`

**Step 1: 统一四组容易混淆的术语**

- `整日抽取` vs `09:30—10:30 逻辑证据窗口`；
- `网格 post-state snapshot` vs `动作前 event pre-state`；
- `历史 binary baseline` vs `正式 soft-score factor`；
- `代码可推导` vs `正式产物已实现并验证`。

**Step 2: 检查状态声明都有证据路径**

每个“已实现并验证”至少附一个当前函数/测试或服务器实测文档；没有证据的降级为“已有基础”或“待实现”。

**Step 3: 检查不复制过时数据访问口径**

目标 PLAN 只引用当前唯一 Doris 网关和服务器实测文档，不重复旧的单股 SQL、固定 code batch、范围 SQL、原始 Parquet 缓存或数据库背压设计。

**Step 4: 检查历史产物不可被新定义污染**

明确新窗口、新 score、新 matching、新 calibration 都生成新列名和新 fingerprint；不改写历史 27 列及其运行记录。

## Task 13：验证文档更改

**Files:**

- Test: `PLAN/最初构建因子.md`
- Test: current source/test references above

**Step 1: Markdown 与 diff 检查**

Run:

```powershell
git diff --check -- PLAN/最初构建因子.md
rg -n '已实现并验证|已有基础，需按本 PLAN 适配|待实现' PLAN/最初构建因子.md
rg -n '整日抽取|future_forbidden|pre-state|score_v0_binary|score_v1' PLAN/最初构建因子.md
```

Expected: `git diff --check` 无输出；三态标签覆盖关键章节；五个关键边界词均有明确说明。

**Step 2: 反向搜索易误导表述**

Run:

```powershell
rg -n '当前已实现.*09:30.*10:30|当前已实现.*soft|当前已实现.*coverage|SRESP.*已完成' PLAN/最初构建因子.md
```

Expected: 无把现有全天 binary attention、coverage 或 SRESP 写成正式完成的命中。

**Step 3: 复核支撑性测试**

按各子项目自己的环境运行，避免 Windows 全局 pytest temp 权限问题：

```powershell
python -m pytest tests/test_orderbook.py tests/test_doris_io.py tests/test_scheduler.py -q --basetemp=.pytest-tmp/snapshot
python -m pytest tests/test_lowlat_runs.py -q --basetemp=.pytest-tmp/lowlat
python -m pytest tests/test_features_causal.py tests/test_synthetic_replay.py tests/test_query_scope.py -q
python -m pytest tests/test_attention.py tests/test_attention_panel.py tests/test_attention_parallel.py -q --basetemp=.pytest-tmp/algobench
```

Expected on the current baseline: snapshot `37 passed`；lowlat `22 passed`；ClusterLOB selected tests `7 passed`；AlgoBench selected tests `14 passed`。文档修改不应改变这些结果。

**Step 4: 人工审阅清单**

- §2.3 能一眼区分 Doris 原生字段、当前 lifecycle 字段与目标正式字段；
- §2.5 明确指出 snapshot 是网格 post-state，ClusterLOB/lowlat 才提供动作前基础；
- §2.4/§8.1 不再与整日 Doris 抽取架构冲突；
- §1 明确历史 27 列与新 soft-score/coverage/命名的差异；
- §4/§5 的每一层都有状态映射，但保留完整研究候选；
- §7 不把现有 close/open 标签错写成 10:30/VWAP 标签；
- 全文没有新增真实服务器实测结论。

**Step 5: 交付审阅 diff**

只提交 `PLAN/最初构建因子.md` 的工作区 diff 给用户审阅；未得到明确授权前不修改代码、不运行真实 Doris、不提交 Git、不推送远端。

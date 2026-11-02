# P1a 审核意见

审核对象：commit `25c67214`（报告和 prompt）、`ec37cb88`（README 截止规则）、`80be627d`（数据入口与出处核对）、`7dd182c6`（族文件与整合材料）。审核人 Claude，2026-11-02。

**用户决定（2026-11-02）：第 7 节 6 项全部按本意见执行。**
- 第 2 节统一规则和第 3 节逐族修改落实后，18 个族 `pass`、推进到 `reviewed`；
- README 补"`scope: industry` 不能用 `industry_relative`"；
- TPLUSONE、CLOSE-CONCENTRATION 改用分钟线；
- 授权第 4.2 节的两项期指数据下载；
- 按第 5 节安排批次；
- 做第 4.6 节的静默期委托小核对。

## 1. 结论

- **整合本身没有问题。** 40 个提案都有去向：35 个并成 20 个新族，4 个作为已有族的补充，1 个停在对照表。09:35 截止的 8 处改写和 README 一致。已有族一个没改。
- **18 个 `specified` 族的逻辑都成立**，按第 2 节的统一规则和第 3、4 节的逐族修改落实后，建议全部 `pass`，状态推进到 `reviewed`。两个 `idea`（STYLE-EXPOSURE、LIMIT-CAGE）保持 `idea`。没有建议否决的族。
- **最需要处理的三件事：**
  - 两份报告对用途和方向经常一份给方向、一份不预设，需要一条统一规则（第 2 节）；
  - TPLUSONE、CLOSE-CONCENTRATION 现在写的是从 Doris 拉 T−1 全天逐笔，改用米筐全期取数里已有的分钟线就能算，成本低得多（第 4.1 节）；
  - 全期取数只有期指主力合约的分钟线，已登记的 FAM-BASIS-IM-001 的换月规则需要具体合约的数据，这是现有取数计划的缺口（第 4.2 节）。

## 2. 统一规则（本轮起适用）

### 2.1 用途 `role`

- 个股层、量的是"算法单信号是否在押某种暴露"的族，记 `control`。
- `market`、`industry` 层的状态量记 `conditioner`。它们同一天对所有股票（或同一行业）取值相同，不能单独控制个股暴露，只能改变信号或收益成立的条件。
- 据此改为 `conditioner`：BREADTH-SECTOR、FUT-EXPIRYCLOCK、FUT-OIMIGRATION、FUT-CURVESTATE、STYLE-ROTATION。
- 已登记的族不回改，例如 MARKET-GAP-001 仍记 `control`。`role` 只影响事后诊断，不影响模型输入。

### 2.2 方向冲突

- 最终用途是 `predictor` 或 `conditioner` 时：一份报告给出方向、另一份写"不预设"的，`direction` 取给出方向的一方，"不预设"的理由写进 `direction.note`。`direction` 只用于事后诊断，有方向才有东西可核对。两份方向相反才交审核。
- 最终用途是 `control` 时：`direction` 保持 `none/unknown`，另一份报告的方向假设写进 `note`。

本轮的结果：

| 族 | `role` | `direction` | 依据 |
|---|---|---|---|
| FAM-FUT-EXPIRYCLOCK-001 | conditioner | algo_signal_strength / negative | 报告 b；a 的"不预设"写进 note |
| FAM-FUT-OIMIGRATION-001 | conditioner | algo_signal_strength / negative | 同上 |
| FAM-FUT-CURVESTATE-001 | conditioner | algo_signal_strength / negative | 同上 |
| FAM-STYLE-ROTATION-001 | conditioner | algo_signal_strength / negative | 同上 |
| FAM-BREADTH-SECTOR-001 | conditioner | algo_signal_strength / unknown | 只有报告 a，未给方向 |
| FAM-TPLUSONE-GAINMASS-001 | predictor | return / negative | 报告 a；b 的"买向信号减弱"写进 note，两份同向 |
| FAM-CLOSE-CONCENTRATION-001 | control | none / unknown | 报告 a；b 的"知情解释减弱"写进 note |

### 2.3 路线 `route`

控制类族统一记 A 路线，`a_question` 至少含 Q4（原有的 Q2、Q3 保留）。报告 b 写的"B、无直接关系"记进 note。适用于 FLOAT-SUPPLY、TICK-DISCRETENESS、三个 REGIME 族，以及 STYLE-EXPOSURE（由 B 改为 A / Q4）。

### 2.4 `industry` 层不用 `industry_relative`

同一行业内取值相同，减去行业中位数恒为 0。建议在 README 第 4 节 `computed_forms` 一行补上：`scope: industry` 不能用 `industry_relative`。这是改 README，需要用户同意。FAM-LIQCOMMON-INDUSTRY-002 的 `computed_forms` 删去 `industry_relative`。

### 2.5 报告 a 第 0 节的实现细节

线性插值分位数、`cs_rank` 并列取平均名次再映射到 [0, 1]、3 秒网格最多前填 2 个正常发布间隔、市场和行业聚合覆盖至少 90%、`industry_relative` 至少 5 个其他成员：作为登记变体时的默认实现写进预注册，不写进 README。

另外两条沿用已定规则：

- 行业成员用第 4 轮的月末快照规则（快照日期早于 D−1），月中变更不另处理；
- 历史窗口按第 3 轮统一规则：20 日、至少 15 个有效日；`ts_zscore_own_history` 用 60 个观测、至少 40 个。

## 3. 合并与构造

1. **FAM-BREADTH-CONSTRAINT-001**：合并可以接受。主量用 a 的"跌停阻塞股票占比"，它的机制只涉及卖不掉的持仓，方向只针对算法买向信号。b 的涨停触板率、跌停触板率、两者之差、双边合计作为变体，不和 a 的主量相加或相减。
2. **FAM-STYLE-ROTATION-001**：合并可以接受，两份量的都是开盘时大小盘风格的相对涨跌。主量用 a 的"行业内小盘减大盘"；变体为 a 的"近期赢家减输家"，以及 b 的"等权收益减流通市值加权收益"（有符号、绝对值各一）。b 的"上涨家数宽度减市值加权收益"两边单位不同，不登记。
3. **FAM-LIQUIDITY-COMMON-001**：不做合成分数。主量用 a 的"深度低于自身历史 10% 分位的股票占比"；a 的"价差高于 90% 分位的股票占比"，以及 b 的相对价差比、深度比的截面中位数，作为变体。历史窗口用 20 日、至少 15 个有效日，不用 a 写的 10 日。
4. **FAM-LIQCOMMON-INDUSTRY-002** 和 LIQUIDITY-COMMON-001 分开登记：README 规定一个族只有一个 `scope`。
5. **FAM-CLOSEAUC-RESID-002**：主量改为"15:00 撮合后快照上的最后可见残余"，即买一减卖一的挂单量，除以收盘竞价成交量；封涨停或跌停的股票，这个量就是限价队列（b 的 LIMIT-QUEUE）。名称和定义写明"最后可见"，不称最终残余。本轮核对显示 15:00 及以后有快照（深市 1 帧、沪市 11 帧），它们是不是撮合后的状态，开算前核对；这一版是 C2。按订单生命周期重建的最终残余是 C3 变体，放第 4 批。
6. **四项已有族补充都接受**，作为这些族的变体候选，等各族下一次登记变体时一起登记：
   - FUTLEAD-RESIDUAL → FAM-BASIS-LEAD-002；
   - LEADER-ALGO → FAM-INDUSTRY-ALGOFLOW-001；
   - LEADER-AUCTION → FAM-INDUSTRY-LEADLAG-001；
   - LIMIT-BREAK → FAM-PREV-LIMIT-001。

   已冻结的 1a、1b 预注册不改，这些新变体排在之后的批次。
7. **FAM-BREADTH-ONESIDED-001**：保留。它和 MARKET-ABSORB-001 的截面中位收益、MARKET-GAP-001 很可能高度相关，算出来后按相关超过 0.95 只留一个的规则核对。主量用"相对开盘"；"相对昨收"和 MARKET-GAP 重叠更多，只作变体。它的数据项备注里"非主力合约另需补取"是抄错的，删掉。

## 4. 数据与成本

### 4.1 TPLUSONE、CLOSE-CONCENTRATION 先用分钟线

- 两族现在写的是 T−1 全天逐笔（C2）：每只股票、每天都要从 Doris 拉全天成交，数据量比现在只取开盘 5 分钟大一个数量级以上。
- 米筐全期取数里已有 T−1 全天 1 分钟线：
  - TPLUSONE 用每根线的成交量和该线均价（成交额 ÷ 成交量）近似昨日成交成本分布，每天 240 个价位；
  - CLOSE-CONCENTRATION 用标为 15:00 那根线的成交额除以全天成交额。
- 开算前核对两点：
  - 标为 15:00 的线是否只含收盘竞价撮合：14:58、14:59 两根线应没有成交，沪市 600000 那天 272 笔收盘成交全在 15:00:00.170；
  - 标为 09:31 的线是否含开盘竞价成交：第 2 轮发现 09:31 线和逐笔的成交量差 218,300 股，可能和竞价成交的归属有关。
- 全天逐笔版留作以后的变体，需要更细的价位时再算。两族 `cost` 改为 C1。

### 4.2 期指数据缺口

- 全期取数只取 IF、IH、IC、IM 主力合约的 1 分钟线。报告 a 指出，已登记的 FAM-BASIS-IM-001 规定"距最后交易日不足 5 个交易日改用下一合约"；米筐的主力规则是其他合约持仓超过 1.1 倍后次日切换，不保证到这个时点已经切过去，所以需要具体合约的分钟线。
- 建议补两项小下载，都在 wenjie、米筐全期取数结束后进行，和它共用每日额度和单连接：
  1. 四个品种全部挂牌合约的日线（开高低收、成交量、持仓量、结算价），2023-12 至 2026-10，约 10–20 MB。供 OIMIGRATION、CURVESTATE 和 EXPIRYCLOCK 的合约属性使用。
  2. 四个品种当月、下月合约的 1 分钟线（含持仓量），同一区间，约 0.1–0.25 GB。供 BASIS-IM-001 的换月规则，以及 b 的盘中迁移和期限斜率变体使用。
- OIMIGRATION、CURVESTATE 的主量用 a 的日线口径（T−1、T−2）；b 的盘中口径作为变体。

### 4.3 TICK-DISCRETENESS-001

沪深 A 股的最小报价单位都是 0.01 元，主量就是 100 ÷ 有效参考前收，即每跳多少 bp。不必建规则版本表；开算前用交易所规则原文核对一次。

### 4.4 STYLE-EXPOSURE-001 保持 `idea`

米筐风险模型的历史暴露是否按当时口径（PIT），目前没有证据，暂不下载。规模已由 FLOAT-SUPPLY 覆盖，动量由 PREV-PATH 覆盖。价值、成长以后可以用米筐的 PIT 财务数据自己算，另立基本面族。

### 4.5 LIMIT-CAGE-003 保持 `idea`

需要逐笔重建每笔委托的申报基准价，放第 4 批。

### 4.6 AUCCARRY-SILENT 补一项小核对

[09:25, 09:30) 查不到委托，可能是这段时间提交的委托在数据里记成 09:30 或之后才出现。核对：深市按通道序号、沪市按已重建的通道序号，看最后一笔开盘竞价成交和第一笔连续竞价事件之间有没有委托；每个市场 2 只股票、1 天。能识别就登记这个族；识别不了就记 `parked`，写明原因。

### 4.7 出处

报告 b 有一个 DOI 写错，`10.1016/S1386-4181(03)00044-2` 应为 `10.1016/j.finmar.2003.11.003`。在该族 `sources` 的 note 里注明正确编号，原报告不改。

## 5. 计算批次

| 批 | 族 | 数据 | 前提 |
|---|---|---|---|
| 1c（日线，复用 1a 流程） | FLOAT-SUPPLY、TICK-DISCRETENESS、REGIME-RULESET、REGIME-LISTINGAGE、REGIME-REOPEN、FUT-EXPIRYCLOCK；FUT-OIMIGRATION、FUT-CURVESTATE 的日线主量 | Doris L1 日线、股本、ST、涨跌停价；米筐期指合约日线 | 1a 验收后；后两族等 4.2 第 1 项 |
| 2（分钟线） | BREADTH-ONESIDED、BREADTH-SECTOR、STYLE-ROTATION、FUTLEAD-DOMINANCE、TPLUSONE-GAINMASS、CLOSE-CONCENTRATION | 米筐全期分钟线 | 全期取数封存；4.1 两项核对 |
| 3（快照聚合） | BREADTH-CONSTRAINT、LIQUIDITY-COMMON、LIQCOMMON-INDUSTRY、CLOSEAUC-RESID（最后可见版） | Doris 官方快照 | 和原第 3 批一起 |
| 4（逐笔重建） | CLOSEAUC-RESID 的最终残余变体、LIMIT-CAGE | Doris 逐笔 | 和原第 4 批一起 |

## 6. 逐族结论

| 族 | 结论 | 要改的 |
|---|---|---|
| FAM-BREADTH-CONSTRAINT-001 | pass | 3.1 |
| FAM-BREADTH-ONESIDED-001 | pass | 3.7 |
| FAM-BREADTH-SECTOR-001 | pass | 2.1、2.2 |
| FAM-LIQUIDITY-COMMON-001 | pass | 3.3 |
| FAM-LIQCOMMON-INDUSTRY-002 | pass | 2.4 |
| FAM-FUTLEAD-DOMINANCE-001 | pass | 历史窗口按 2.5 |
| FAM-FUT-EXPIRYCLOCK-001 | pass | 2.1、2.2 |
| FAM-FUT-OIMIGRATION-001 | pass | 2.1、2.2、4.2 |
| FAM-FUT-CURVESTATE-001 | pass | 2.1、2.2、4.2 |
| FAM-TPLUSONE-GAINMASS-001 | pass | 2.2、4.1 |
| FAM-CLOSE-CONCENTRATION-001 | pass | 2.2、4.1 |
| FAM-CLOSEAUC-RESID-002 | pass | 3.5 |
| FAM-STYLE-ROTATION-001 | pass | 2.1、2.2、3.2 |
| FAM-FLOAT-SUPPLY-001 | pass | 2.3 |
| FAM-TICK-DISCRETENESS-001 | pass | 2.3、4.3 |
| FAM-REGIME-RULESET-001 | pass | 2.3 |
| FAM-REGIME-LISTINGAGE-001 | pass | 2.3 |
| FAM-REGIME-REOPEN-001 | pass | 2.3 |
| FAM-STYLE-EXPOSURE-001 | 保持 idea | 2.3、4.4 |
| FAM-LIMIT-CAGE-003 | 保持 idea | 4.5 |

## 7. 需要用户决定

1. 第 2 节的统一规则和第 3 节的逐族修改；落实后 18 个族 `pass`、推进到 `reviewed`。
2. README 补一条：`scope: industry` 不能用 `industry_relative`（2.4）。
3. TPLUSONE、CLOSE-CONCENTRATION 改用分钟线（4.1）。
4. 授权 4.2 的两项期指数据下载，合计约 0.11–0.27 GB。
5. 第 5 节的批次安排。
6. 4.6 的静默期委托小核对，每个市场 2 只股票、1 天。

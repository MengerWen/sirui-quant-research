# China A-Share Level-2 Algorithmic-Order Attention Research

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](LICENSE)

> **English Overview** (Full Chinese documentation & research log below)

Production-grade quantitative research and high-performance market-microstructure pipeline built during a quantitative research internship at GROW Investment Group (Sirui Investment, started June 2026).

> **Interactive Case Study**: Explore the deterministic synthetic `09:30:00–09:35:00` order-book replay and engineering ledger at **[mengerwen.github.io/l2-window](https://mengerwen.github.io/l2-window/)**. Using China A-share (SZSE & SSE) Level-2 tick-by-tick order, execution, and cancellation streams, the system reconstructs full order books, detects behavioral proxies for algorithmic execution in the 09:30–09:35 opening window, constructs **328–344 cross-sectional "algorithmic-order attention" factors**, and evaluates post-09:35 short-horizon return predictability.

### System & Research Highlights

- **Scale & Coverage**: Main sample spans **601 trading days** (`2024-01-02` to `2026-06-30`, ~**1.72M SZSE stock-days**), with separate exchange-rule handling for SZSE raw submissions and SSE order reconstruction.
- **Native C++ / Python Pipeline**:
  - [`lv2_snapshot_workspace/native`](lv2_snapshot_workspace/native) & [`lv2_snapshot_workspace/src/snapshot`](lv2_snapshot_workspace/src/snapshot): Native C++ Doris streaming gateway (adaptive code-range pagination, MySQL binary page parsing, bounded SQL concurrency), exchange-rule-verified L2 order-book replay, and daily resumable schedulers.
  - [`因子/algobench`](因子/algobench), [`因子/lowlat`](因子/lowlat), [`因子/clusterlob`](因子/clusterlob): Behavioral evidence extraction, two-pass frozen calibration (fit once over 601 days, freeze read-only parameter bundles), formal daily factor generation, and LightGBM 15-fold expanding-window causal evaluation.
- **Engineering Rigor**:
  - **5,596 passing regression tests** (full remediation suite verified Oct 2026), hash-verified daily checkpoints for crash recovery, and trading-hours execution guards (`scripts/run_guarded.py`).
  - Extensive design & audit trail: ~220 dated task plans ([`PLAN/`](PLAN)), ~350 monthly research & verification reports ([`reports/`](reports)), decision logs ([`decisions/`](decisions)), and human/AI-agent operational specs ([`AGENTS.md`](AGENTS.md)).
- **Note on Data**: Raw Level-2 tick data belongs to the firm and is processed exclusively on internal servers; this repository contains source code, C++/Python engines, plans, reports, and verification artifacts.

---

# 思瑞投资：L2 算法单关注度研究

2026 年 6 月起在思瑞投资实习期间的研究代码。研究用沪深 A 股 Level-2 逐笔数据，从订单的挂单、撤单、补单和成交行为里找出呈现算法化执行特征的订单，把这类订单在一只股票上的占比构造成“算法单关注度”因子，检验它对开盘后短期收益的预测能力。

本仓库是 [Quant_Research-Trading](https://github.com/MengerWen/Quant_Research-Trading) 的子模块。L2 数据属于公司，只在公司服务器上读取和计算；仓库里是代码、计划、报告和运行证据。每日汇报和展示页在 [internship-dashboard](https://github.com/MengerWen/internship-dashboard)。

## 研究问题

- **研究对象**：不识别真实账户，只用 L2 能观察到的行为，给订单定义一个可复现的“算法化”判定（算法单行为代理），再统计代理订单占全部订单的比例。
- **经济含义**：呈现算法化行为的参与者里可能有较多机构。代理订单占比高，说明这类参与者更关注这只股票。
- **决策时点**：09:35。因子只用当日 09:30–09:35 的逐笔数据，收益从 09:35 起算。
- **检验方式**：单因子 IC、Rank IC 和分组收益，LightGBM 截面模型，以及不同持有周期的毛收益。

术语的完整定义见 [CONTEXT.md](CONTEXT.md)。

## 数据

| 来源 | 内容 | 用途 |
| --- | --- | --- |
| 公司 Doris `l2` 库 | 沪深逐笔委托、成交、撤单（2020 年起），官方 3 秒快照 | 回放订单簿、计算因子 |
| 公司 Doris `l1` 库 | 交易日历、日线、复权、ST、行业 | 股票池与参考数据 |
| 米筐 RQData | 股票、指数和股指期货分钟线等 | 收益核对、持有周期测量、新因子候选 |

主样本为 2024-01-02 至 2026-06-30 的 601 个交易日，深市约 172 万个股票日。

两市的逐笔数据发布方式不同。深市逐笔委托记录每笔原始申报；沪市逐笔委托只记录进入订单簿的剩余数量，立即成交的部分只出现在成交记录里。因此沪市要先还原原始委托，再逐个判断哪些因子只靠公开可见的信息就能算出。

## 计算流程

同一套回放和行为评分要跑两遍：先在 601 日数据上定标，得到冻结参数包；正式计算再逐日运行，只读引用这个包。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/pipeline-dark.svg">
  <img alt="计算流程：Doris 逐笔数据经订单簿回放得到行为证据；定标用 601 日行为证据估计一次参数并冻结；正式因子按冻结参数逐日计算，再结合 L1 与 RQData 的收益标签做评价。" src="docs/assets/readme/pipeline.svg">
</picture>

| 代码 | 负责 |
| --- | --- |
| [`lv2_snapshot_workspace/src/snapshot`](lv2_snapshot_workspace/src/snapshot) | Doris 取数网关、订单簿原生回放、快照、按日调度 |
| [`因子/algobench`](因子/algobench) | 主研究包：行为证据、定标、正式因子、评价、模型、审计 |
| [`因子/lowlat`](因子/lowlat) | 低延迟与策略性订单流证据，被 algobench 复用 |
| [`因子/clusterlob`](因子/clusterlob) | 订单流聚类 |
| [`因子/factor_lab`](因子/factor_lab) | 早期的短周期因子评价 |

模块职责和调用关系见 [docs/project-architecture.md](docs/project-architecture.md)。

三条基本做法：

- **参数估一次就冻结。** 因子里的时间、数量、价格尺度和结构参数，用 601 日全期数据估计，冻结成参数包。正式计算和以后补算新日期都引用同一个参数包，下游不重新估计；只有回放等上游改变时才整体重新定参。
- **定义只用可观察信息。** 每个因子在训练和实盘中都要能按同一口径算出。公开数据无法确定的属性不去拟合，例如沪市被隐藏的委托属性。
- **回放先核验再使用。** 回放按交易所规则逐项核对撮合、成交价和快照。10 月 19 日起修正后的回放成为默认，旧参数随之重新估计。

## 研究进展

### 时间线（2026 年）

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/timeline-dark.svg">
  <img alt="研究时间线：2026 年 6 月下旬到 10 月底的 12 条研究工作线及其起止；深市 344 列正式计算和沪市 340 列定参截至 10 月 30 日仍在运行。" src="docs/assets/readme/timeline.svg">
</picture>

按看板任务链记录的起止日期绘制，蓝色是截至 10 月 30 日仍在运行的正式计算。

| 时间 | 工作 | 结果 |
| --- | --- | --- |
| 6 月下旬–7 月中 | 熟悉米筐和沪深交易规则；复现订单流失衡、低延迟交易、订单簿聚类等论文；用逐笔数据重建 100ms 和 3 秒快照 | 样本股票与米筐 3 秒行情核对一致；复现的方法并入 algobench |
| 7 月中–8 月初 | 迁到公司服务器和 Doris；搭正式因子计算：订单配对、队列与价格冲击评分、收益标签和评价 | 统一取数入口、按日调度和断点续算；价格改为连续评分，保留 10% 数量门 |
| 8 月 | 研究窗口改为开盘五分钟，建新因子库（490 个正式候选）；用 127 个因子比较多个模型族 | 导师复核后，模型只保留 LightGBM |
| 8 月下旬–9 月中 | 旧因子全期定标；新增撤单相位、机械撤单、盘口深度匹配等因子；旧因子修改后重算 601 日 | 形成 328 列因子集：256 列旧因子、48 列撤单相位、24 列深度匹配 |
| 9 月中下旬 | 328 列因子的 LightGBM 试跑与因果复算 | 见结论 1 |
| 9 月下旬–10 月下旬 | 沪市委托还原与可见性判定；深市回放正确性复核；按修正回放重新定参 | 修正回放成为默认；深市 344 列参数包交付；沪市 340 列独立定参 |
| 10 月下旬 | 深市 344 列正式计算；信号持有周期测量；建立因子候选表 | 见“正在进行” |

### 目前的结论

除特别说明外，收益都是毛收益，未扣交易成本。

1. **信号存在，但单独使用时扣费后所剩不多。** 328 列 LightGBM 在 2025-10-09 至 2026-06-30 的 176 个测试日上 Rank IC 为 0.0231。这是 9 月 21 日的因果复算，只跑了第 15 折，测试期之后又被看过多次。10 月 27 日导师用自己的完整回测复测：头尾 20% 每个来回毛收益约 15bp，扣掉约 7bp 的佣金和印花税后只剩很少。下一步因此先把每笔预期收益提高到 30bp 左右，成交假设暂不细化。复算设置见 [PLAN](PLAN/2026-09-21-causal-single-fit-recompute.md)，结果见看板的[模型报告](https://github.com/MengerWen/internship-dashboard/blob/main/content/daily/2026-09-18.md)。
2. **持有到收盘，每笔收益翻倍以上，可靠性不变。** 用同一个模型分数，在同样的 176 个测试日上选头尾各 20%，每笔收益（多空两边的平均）从持有 10 分钟的 4.84bp 升到收盘的 11.09bp；选头尾各 5% 时，收盘为 17.21bp。各周期的 Rank IC 都约为 0.02，t 值都在 6 左右。把分数对市值、板块、前一日涨跌、开盘跳空、开盘成交额和行业做中性化后，延长周期带来的提升仍然在。只有头尾各 1% 的组合超过 30bp，出现在 11:29 及以后的多数出场时点（13:30 为 29.7bp）。见[持有周期报告](reports/2026-10/2026-10-29-signal-horizon-decay.md)和[补充测量](reports/2026-10/2026-10-29-signal-horizon-followup.md)。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/horizon-dark.svg">
  <img alt="持有周期与每笔收益：176 个测试日上，头尾各 1%、5%、10%、20% 四种选股的每笔毛收益都随持有时间上升；只有头尾各 1% 在 11:29 之后的多数出场时点超过 30bp。" src="docs/assets/readme/horizon.svg">
</picture>

结论 2 的数据。13:00 出场点的 VWAP 越界率偏高，报告已标注，图中未画。

3. **2026Q2 的高 IC 主要来自风格。** 多数活动类因子对高价、高流动性股票有很强的正暴露。2026Q2 恰好是样本里唯一一段这类股票明显跑赢的时期，7 月风格反转后 IC 随即转负。单独加入高价股相对收益，就能解释约 87% 的 Q2 异常。见[根因报告](reports/2026-08/2026Q2_attention_regime_root_cause.md)。
4. **单列因子都很弱，信息分散在很多列里。** 在 601 日、约 172 万个股票日上，328 列都有有效 IC（修正回放之前的版本）。最强的是被动挂单被吃掉后补单（f100）的卖侧，日均 Rank IC 为 −0.027（NW t −8.2）；159 列 |t| ≥ 2，未做多重比较调整。见[601 日评价](reports/2026-10/2026-10-18-szse-model328-factor-performance.md)。
5. **只换定标参数，旧因子没有整体变强。** 256 列旧因子按新参数重算后，平均 |Rank IC| 从 0.009231 变为 0.009221，111 列上升、141 列下降。卖侧刷新、补单和近盘口被动行为值得保留为候选。见[新旧比较](reports/2026-10/2026-10-19-old-factor-performance-comparison.md)。
6. **回放细节会改变因子值。** 深市旧回放在主动限价单入簿时点、市价单剩余量挂单等撮合细节上与交易所规则不符。修正后旧参数包不能直接使用，因此按修正回放重新定参。见[深市规则核验](reports/2026-10/2026-10-17-szse-replay-rule-verification.md)。沪市原生回放的认证样本里，剩下的 4 个不一致股票日都是盘中临时停牌，这类股票日整日排除。见[沪市认证收尾](reports/2026-10/2026-10-22-sse-native-replay-certification-closeout.md)。

### 正在进行（截至 2026-10-30）

本节只写阶段，逐日进度看各运行记录。

- **深市 344 列正式因子**：按修正回放和冻结参数计算 601 日，完成后补算 2026-07-01 以后的新数据。见[运行记录](reports/2026-10/2026-10-29-szse-v6-production.md)。
- **沪市 340 列定参**：为沪深共有的 340 列独立估计沪市参数，完成后进入正式因子计算。见[运行记录](reports/2026-10/2026-10-29-sse-17e9a303-formal-calibration.md)。
- **新因子**：在[因子候选表](research/factor-candidates/README.md)里，按“和算法单信号的关系”整理日频、行业、指数、ETF、股指期货基差等新信息。每个候选先写逻辑和预期方向，再看数据。
- **模型**：新因子值到位后重新训练。训练和验证沿用 2024-01 至 2025-09 的 15 折扩张窗口。测试期从 2025-10 延到最新交易日，2026-07 以后从未看过的部分单独报告。

### 还没回答的问题

- 每个来回的预期收益能否到 30bp 左右，靠更长的持有、更集中的选股，还是新的正交信息。
- 沪深分开建模还是合并建模。
- 成交方式（主动吃档还是被动挂单）和资金容量。等信号幅度上来后再细化。

## 工程

- **Doris 取数网关**：每条查询只取一天，按股票代码区间分页，超出页预算时自动二分；账户内的 SQL 并发共用一个上限。取数、解析和计算按页衔接，不把整日数据一次读进内存。
- **交易时段保护**：交易日 08:50 自动冻结研究任务，09:35 恢复，长任务从原处继续。见 `scripts/run_guarded.py`。
- **逐日签收与恢复**：每个交易日的结果单独验收并记录哈希。任务中断后从已签收的日期继续，不重复取数。
- **测试**：2026-10-20 的全量回归通过 5,596 项。见[整改验收](reports/2026-10/2026-10-20-remediation-acceptance.md)。

## 仓库结构

| 位置 | 内容 |
| --- | --- |
| [`CONTEXT.md`](CONTEXT.md) | 术语表 |
| [`PLAN/`](PLAN) | 每项任务的计划书，按日期命名，约 220 份 |
| [`decisions/`](decisions) | 方法决定记录 |
| [`reports/`](reports) | 按月归档的研究、验收和运行报告，附证据目录，约 350 份 |
| [`research/`](research) | 因子候选表 |
| [`docs/`](docs) | 项目结构、正式运行配置和专题方法文档 |
| [`docs/agents/`](docs/agents) | 计算效率、存储、服务器环境等运行规约 |
| [`docs/assets/readme/`](docs/assets/readme) | README 配图的生成脚本、HTML 源文件和导出的 SVG |
| [`AGENT.md`](AGENT.md)、[`AGENTS.md`](AGENTS.md) | 公司服务器、Doris 和代码分发规则，人和 AI agent 共用 |
| [`scripts/`](scripts) | 运行入口、审计、测速和运维脚本 |
| [`requirements/`](requirements) | 服务器 Python 环境锁文件 |
| [`third_party/`](third_party) | LightGBM 补丁 |

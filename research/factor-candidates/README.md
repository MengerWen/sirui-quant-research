# 因子候选表

这张表登记所有候选因子：为什么存在、能不能算、是不是新的、有多贵、走到了哪一步、谁在什么时候决定了什么。它分轮完善，是信号研究阶段的主线工作。

规则由用户在 2026-10-28 至 10-30 定下，修改须经用户同意。

- **入库**看逻辑：能写清它和算法单信号的关系（A 路线），或者写清它在我们的周期上推动价格的渠道（B 路线），计算正确，不与已有因子重复。入库不看 IC 高低。
- **入模**按因子族判断：有逻辑的族默认进入模型；只有在 Development 上让结果变差、且变差幅度超过同一配置只换随机种子时的波动，才拿掉。因子之间的交互交给树模型学。
- 本表只登记和描述因子，不负责计算。进入计算时，变体用同一个 ID 写进 `PLAN/factor_preregister_*.yaml`。

## 1. 结构

| 层 | 内容 | 填写时机 |
|---|---|---|
| 维度（dimension） | 一类信息，比如"期现关系""开盘集合竞价""同行业联动" | 第 1 轮 |
| 因子族（family） | 共用同一条逻辑的一组因子 | 第 2 轮起 |
| 变体（variant） | 族里具体要算的列：窗口、买卖方向、标准化方式 | 进入计算前 |

逻辑写在族这一层，入模也按族判断。变体在计算前一次登记完，看到结果后不再增加；确实要加，写明理由并经审核。

## 2. 文件

```text
research/factor-candidates/
  README.md                  本文件
  data-inventory-20261027.md 10-27 的数据探测清单
  dimensions.yaml            全部维度
  families/<family_id>.yaml  一个族一个文件（含参照族）
  sources/                   外部研究报告原文（如 GPT 深度研究），收到后不改
  reviews/                   每轮的整合说明和审核意见
  OVERVIEW.md                由脚本生成，不手改
```

- 字段名、ID、可选值用英文，内容用中文。
- ID 只用大写 ASCII 字母、数字和连字符，一经使用不再复用，被否的条目也保留 ID：
  - 维度 `DIM-<KEY>`，例如 `DIM-FUT-BASIS`；
  - 族 `FAM-<KEY>-<NNN>`，例如 `FAM-BASIS-IM-001`；
  - 变体 `VAR-<族的 KEY>-<NNN>-<NN>`。
- 校验和生成总览用 `scripts/validate_factor_candidates.py` 与 `scripts/render_factor_candidates.py`（第 0 轮由 Codex 实现）。

## 3. 维度层字段

| 字段 | 必填 | 内容 |
|---|---|---|
| `dimension_id`、`name` | 是 | |
| `data_domains` | 是 | 列表，取值：`stock_l2`、`stock_daily`、`auction`、`index`、`futures`、`etf`、`cb`、`options`、`hk`、`us`、`macro`、`fundamentals`、`events`、`flows`、`other` |
| `mechanism` | 是 | 这类信息在 10 分钟到收盘的周期上，可能通过什么渠道影响价格或算法单信号 |
| `routes` | 是 | 涉及 A 路线的哪几个问题和/或 B，取值 `Q1`–`Q4`、`B` |
| `data_availability` | 是 | 数据从哪来、历史多长；`status` 取 `verified`、`per_inventory_1027`、`to_check`、`unavailable` |
| `literature` | 否 | 出处列表，格式见第 8 节 |
| `priority` | 是 | `P0`、`P1`、`P2`，附 `priority_reason` |
| `open_questions` | 否 | 待解决的问题 |
| `status` | 是 | `idea`、`specified`、`parked`、`rejected`（后两者写原因） |

A 路线的四个问题：

- **Q1 母单还剩多少**：已执行的量占日均成交额的比例、时段、前几天是否同向执行等。
- **Q2 剩下的部分能把价格推多远**：盘口深度、价差、流通市值、波动率等。
- **Q3 这笔资金是不是知情的**：知情资金推动的价格会留下来，流动性资金推动的价格会回吐。线索包括公告和财报时点、ETF 申赎、指数成分调整等。
- **Q4 什么状态下信号整体失效**：基差、开盘时大盘涨跌、量化交易的拥挤程度等。

新增第五个问题须经审核和用户同意。

## 4. 因子族层字段

| 字段 | 内容 |
|---|---|
| `family_id`、`dimension_id`、`name` | |
| `route` | `A`、`B`，或现有因子库的参照族 `reference` |
| `a_question` | `route: A` 时必填，取 `Q1`–`Q4`，可多选；`route: B` 时不填 |
| `role` | `predictor`（直接预测收益）、`conditioner`（调节算法单信号的强弱）、`control`（控制暴露，例如检查算法单信号是否在变相押风格） |
| `scope` | `stock`、`industry`、`market`。`market` 表示同一天所有股票取值相同，模型预处理不能对它做截面标准化 |
| `logic` | 按第 5 节的六段写，必须在看数据之前写好 |
| `direction` | `target` 取 `return`、`algo_signal_strength`、`none`；`sign` 取 `positive`、`negative`、`nonmonotonic`、`unknown`，`nonmonotonic` 要用文字说明形状。只用于事后诊断 |
| `availability` | `decision_time` 固定为 `"09:35"`；`inputs` 逐项写最晚用到的时刻，例如"前一交易日收盘""09:30–09:35 的 1 分钟线""按公告日，公告不晚于前一交易日" |
| `data` | 列表，每项写 `source`（Doris 表或米筐接口）、`fields`、`frequency`、`history_from`、`coverage`（覆盖全部股票还是子集）、`point_in_time`（是否按当时口径，是否含退市股票）、`status`（同第 3 节） |
| `computed_forms` | 列表，取值：`raw`、`ratio_to_adv`、`ratio_to_depth`、`ratio_to_float_cap`、`cs_rank`、`industry_relative`、`vs_prior_window`、`ts_zscore_own_history`、`change_vs_prev_day`、`other`（须说明）。`scope: market` 不能用 `cs_rank`、`industry_relative`；`scope: industry` 不能用 `industry_relative`：同一行业内取值相同，减去行业中位数恒为 0（用户 2026-11-02 确定） |
| `overlap` | `nearest_existing`：最接近的现有族或列，以及区别；算出来后填 `measured_max_abs_corr`。相关系数在 0.95 以上的只留一个 |
| `cost` | `C0` 日线和参考数据；`C1` 分钟线；`C2` L2 聚合，不需要回放；`C3` L2 回放或订单重建。另写 `download_estimate`（需要新下载的数据量） |
| `sources` | 格式见第 8 节 |
| `status` | 见第 6 节 |
| `review` | 列表，每条写 `round`、`reviewer`、`date`、`verdict`（`pass`、`revise`、`reject`）、`comments`、`commit` |
| `results` | 只放链接：单因子诊断、因子族在 Development 上的比较、模型实际用到的方向是否和 `direction` 一致。存档用，不作为入库依据 |

参照族（`route: reference`）只写 `family_id`、`name`、`source_registry`（现有因子库的权威清单位置）、`columns`、`column_count`、`markets`、`status: in_model`，逻辑不重写。

**09:35 的信息截止**（用户 2026-11-02 确定）：特征只用 09:35:00 之前发生的信息，各类数据截止时刻相同，不对某一类数据单独截短。

- 米筐 1 分钟线按结束时刻打标签。09:35 决策最晚用标为 09:35 的线（对应 09:34–09:35 的成交），和 L2 因子的 [09:30:00, 09:35:00) 窗口一致。标为 09:36 及以后的线不进特征：09:35–09:36 是进场评价价格。
- 同一族里的股票、指数、期货用同一个终点，不各自取最后一根。
- 实盘的数据到达和计算延迟不在研究口径里处理，到实盘或成交阶段对所有数据源统一处理。不以"某根线或某帧可能还没到"为由，把某类数据的默认终点提前；例如不采用"分钟线只用到 09:34"。

## 5. 逻辑的写法

`logic` 固定分六段：

1. `mechanism`：谁在交易、受什么约束或摩擦；
2. `observation`：因子量的是什么；
3. `prediction`：取值高或低时，收益或算法单信号会怎样，写出方向；
4. `horizon`：作用应在 10 分钟内、上午还是到收盘出现；只在几天以上起作用的，注明超出我们的周期；
5. `link_to_algo`：回答 Q1–Q4 中哪一个、怎么回答；B 路线写"无直接关系"，并说明它在我们的周期上推动价格的渠道；
6. `falsifier`：什么结果说明这条逻辑错了。只用于事后诊断，不作入库或入模门槛。

写得具体、带方向。"盘口越深，同样的算法单净买入推动的价格越小，后续延续越弱"是合格的写法；"盘口深度反映流动性，和算法单有关"太泛，几乎任何因子都能这样套上。

**以交易规则为基础**（用户 2026-11-02 确定）：
- 涉及交易时段、申报、撤单、撮合、涨跌幅限制、有效申报价格范围、停复牌、盘后固定价格交易、T+1 的逻辑和数据口径，先对照 [`docs/trading-rules.md`](../../docs/trading-rules.md)，在 `logic` 或 `data` 的 `note` 里引用条款号。
- 交易阶段和行情字段用规则原文的名称；规则没有命名的时段按时间写，例如"9:25–9:30"，不另起名称。
- 和交易规则冲突的提案不登记；已登记的记 `rejected`，写明条款。
- 数据早于 2026-07-06 的，按当时施行的 2023 修订版核对。

## 6. 状态与必填要求

| 状态 | 含义 | 必填 |
|---|---|---|
| `idea` | 想法 | `family_id`、`dimension_id`、`name`、`route`、一句话的 `logic.prediction`、`data` 的初步判断 |
| `specified` | 已具体化 | 第 4 节除 `results`、`overlap.measured_max_abs_corr` 外的全部字段 |
| `reviewed` | 审核通过，可以排进计算 | 同上，且 `review` 中最新一条为 `pass` |
| `computed` | 已计算 | 加上全部变体，以及预注册文件的链接 |
| `in_model` | 已进入模型 | 加上入模所在的模型版本 |
| `parked` | 逻辑成立，暂不做 | 写原因 |
| `rejected` | 否决 | 写原因；保留条目，免得以后被重复提出 |

## 7. 谁改什么

| 角色 | 可以做 |
|---|---|
| GPT（深度研究） | 起草 `idea` 和 `specified` 的内容；报告原文放进 `sources/` |
| Codex | 把外部报告整合进 YAML，校验格式，核对数据可得性，查重，抽查出处，生成总览；不改 `logic` 的判断，只修格式；把状态推进到 `specified` |
| Claude | 写审核结论（`review`），把状态推进到 `reviewed`，或给出 `revise`、`reject` 的建议 |
| 用户 | 定优先级，最终决定 `parked` 和 `rejected` |

## 8. 出处

- 论文：作者、年份、标题、期刊或会议、DOI 或链接。
- 券商研报：机构、日期、标题；公开的附链接。
- 自己的想法或口头意见：写明是谁、哪天提出的，例如"邹哥 2026-10-27"。
- 外部研究给的出处由 Codex 抽查，每条记 `checked`：`yes`（链接可访问，作者和标题一致）、`failed`（对不上）、`no`（未查）。查不到或对不上的出处，不能作为条目的唯一依据。
- 引用实证结论时，写明市场、样本期和频率；来自美股等其他市场的结论要注明。

## 9. 族条目示例

```yaml
family_id: FAM-BASIS-IM-001
dimension_id: DIM-FUT-BASIS
name: 中证 1000 期指年化基差
route: A
a_question: [Q4]
role: conditioner
scope: market
logic:
  mechanism: 量化中性产品用 IM 空头对冲。贴水加深、快速走阔，说明对冲成本上升，中性产品承压，可能被动减仓。
  observation: IM 主力合约相对中证 1000 的年化基差，看水平和相对前一日的变化。
  prediction: 基差越深、走阔越快，当天算法单信号的多空收益越小，甚至反向。
  horizon: 当日到收盘
  link_to_algo: 算法单资金里有一部分来自中性产品调仓；这部分资金变成被动交易时，算法单信号的含义会变。
  falsifier: 按基差分档后，算法单信号的多空收益不随基差变化。
direction: {target: algo_signal_strength, sign: negative}
availability:
  decision_time: "09:35"
  inputs: [IM 主力合约 09:30–09:35 的 1 分钟线, 中证 1000 同时段的 1 分钟线, 前一交易日收盘基差]
data:
  - {source: "rqdata get_price 1m（期货、指数）", fields: [close, volume], frequency: 1m, history_from: "2022-07-22", coverage: market, point_in_time: true, status: to_check}
computed_forms: [raw, change_vs_prev_day, ts_zscore_own_history]
overlap: {nearest_existing: none, note: 现有因子库里没有期货信息}
cost: C1
sources:
  - {type: oral, who: 邹哥, date: "2026-10-27", note: 今年 7–8 月 alpha crash 期间，年化基差从 7–8 扩大到十几二十，算法单信号反向, checked: no}
status: idea
review: []
```

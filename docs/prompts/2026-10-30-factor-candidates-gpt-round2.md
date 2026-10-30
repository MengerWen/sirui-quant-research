# GPT 深度研究 prompt：因子候选表第 2 轮（P0 维度的因子族）

用法：Codex 完成 `PLAN/2026-10-30-factor-candidates-round2.md` 的 A 部分后，把下面两条分隔线之间的全部内容发给 GPT 深度研究，同时上传 `research/factor-candidates/reviews/<日期>-round2-inputs/` 里的三个文件（拆分过的就全部上传）。可以像第 1 轮一样发给多家，报告原文存为 `research/factor-candidates/sources/<日期>-round2-<编号>.md`，再让 Codex 执行 B 部分。

---

## 背景

我在做 A 股日内选股研究。上一轮我们把"可能有用的信息"整理成了 72 个信息维度；这一轮请你为其中 15 个优先维度设计因子族，要具体到我们能照着写代码的程度。

**交易设定**
- 每个交易日 09:35 打分选股，只能用 09:35 之前拿得到的信息。
- 持有周期在 10 分钟到当天收盘之间，目前比较三个出场时点：10 分钟后、11:29、收盘。
- 用每笔毛收益（bp）评价，暂不考虑手续费、税和冲击成本。
- 股票范围是沪深 A 股全市场，含主板、创业板、科创板。
- A 股的制度约束：开盘集合竞价、09:30 开始连续竞价、T+1、涨跌停限制、融券受限、11:30–13:00 午休。

**现有的核心信号：算法单因子**
用 09:30–09:35 的逐笔委托、成交、撤单数据，识别机构算法拆单（一笔母单拆成很多子单执行）留下的痕迹，计算算法单的占比、买卖方向、撤单节奏、和盘口深度的匹配等。深市 344 列，沪市 340 列，分组和含义见附件 `existing-factors.md`。现有因子里没有日线、隔夜、集合竞价、跨市场的信息。

**已有的测量结果**（方向参考，不需要评价）
- 持有期从 10 分钟拉长到收盘，信号的每笔收益翻了一倍多，RankIC 一直在 0.02 左右。
- 开盘成交活跃、前一日上涨的股票上，信号更强。
- 开盘时大盘低开的日子，信号的准确度明显更高。

**研究路线**
- **A 路线（主线）**：新因子要和算法单资金有逻辑关系，回答下面四个问题中的至少一个：
  - **Q1 母单还剩多少**；
  - **Q2 剩下的部分能把价格推多远**；
  - **Q3 这笔资金是不是知情的**：知情资金推动的价格会留下来，流动性资金推动的价格会回吐；
  - **Q4 什么状态下信号整体失效**。
- **B 路线**：和算法单没有直接关系，但能写清它在我们的周期上推动价格的渠道。

因子之间的交互交给树模型去学。因子入库只看逻辑说不说得通，不看单因子 IC 高低，所以不要用"IC 高""收益显著"作为理由。

## 这一轮的 15 个维度

| 维度 ID | 名称 |
|---|---|
| DIM-FUT-BASIS | 期现关系（股指期货基差） |
| DIM-MARKET-OPEN | 大盘开盘、共同方向与开盘吸收 |
| DIM-ALGO-CROWDING | 算法交易同步、共同撤退与拥挤代理 |
| DIM-EXEC-PROGRESS | 执行进度与正常成交容量 |
| DIM-EXEC-CROSSDAY | 前几日同向执行与持续交易 |
| DIM-PREV-RETURNS | 前一日及前几日收益路径 |
| DIM-PREV-ACTIVITY | 历史换手、成交额与成交笔数结构 |
| DIM-AUCTION-PRICE | 集合竞价价格路径与最终定价 |
| DIM-AUCTION-DEMAND | 竞价匹配量、未匹配量与方向 |
| DIM-OVERNIGHT-GAP | 隔夜跳空与开盘后的吸收路径 |
| DIM-PRICE-RESPONSE | 已发生订单流的价格响应与吸收 |
| DIM-VOLATILITY-STATE | 历史与开盘波动、跳跃及不确定性 |
| DIM-INDUSTRY-FLOW | 同行业、同板块价格与订单共振 |
| DIM-ETF-ORDERFLOW | ETF 自身逐笔压力与同向股票篮子交易 |
| DIM-EVENT-CLOCK | 公告时点、信息年龄与第一可交易窗口 |

**附件**
1. `p0-dimensions.md`：这 15 个维度的登记内容，包括上一轮各报告写的作用机制、需要的数据、我们核对的结果和待解决的问题。开头的"数据说明"写了我们有哪些数据、集合竞价数据从哪里取、1 分钟线的时间标签，以及 09:35 决策时最晚能用到哪根分钟线。
2. `p0-report-leads.md`：上一轮三份报告对这些维度提过的具体因子线索，原文摘录。可以采用、改写，也可以不用。
3. `existing-factors.md`：现有因子的分组和含义。

`DIM-FUT-BASIS` 已经有一个族 `FAM-BASIS-IM-001`，见下面的格式模板。可以补充逻辑不同的族。

## 要你做的

为每个维度提出因子族。**族**是共用同一条逻辑的一组因子；同一个量只是窗口、买卖方向或标准化方式不同，算同一个族的不同变体，不要拆成多个族，变体下一轮再登记。每个维度的族数量不设上下限，但每个族要有自己的一条逻辑；写不清逻辑的就不写，在维度末尾说明原因。

每个族的要求：

1. **逻辑分六段**：
   - `mechanism`：谁在交易、受什么约束或摩擦；
   - `observation`：因子量的是什么。用文字或简单的比值写清楚，例如"09:30–09:35 算法单净买入金额除以过去 20 个交易日的日均成交额"，不要写代码；
   - `prediction`：取值高或低时，收益或算法单信号会怎样，必须写出方向；
   - `horizon`：作用应在 10 分钟内、上午还是到收盘出现；只在几天以上起作用的，注明超出我们的周期；
   - `link_to_algo`：回答 Q1–Q4 中哪一个、怎么回答；B 路线写"无直接关系"，再写它在我们的周期上推动价格的渠道；
   - `falsifier`：什么结果说明这条逻辑错了。

   写得具体、带方向。"盘口越深，同样的算法单净买入推动的价格越小，后续延续越弱"是合格的写法；"盘口深度反映流动性，和算法单有关"太泛，几乎任何因子都能这样套上。
2. **方向** `direction`：`target` 取 `return`（直接预测收益）、`algo_signal_strength`（调节算法单信号的强弱）或 `none`；`sign` 取 `positive`、`negative`、`nonmonotonic`（用文字说明形状）或 `unknown`（说明为什么判断不了）。
3. **作用** `role`：`predictor`（直接预测收益）、`conditioner`（调节算法单信号）、`control`（控制暴露，例如检查算法单信号是不是在变相押风格）。
4. **作用层级** `scope`：`stock`、`industry` 或 `market`。`market` 表示同一天所有股票取值相同。
5. **可得性** `availability`：`decision_time` 固定为 `"09:35"`；`inputs` 逐项写最晚用到的时刻，例如"前一交易日收盘""09:30–09:35 的逐笔成交""按公告时间，公告不晚于 09:35"。当日收盘价、当日总成交量、09:35 以后的公告都不能用。
6. **数据** `data`：只用附件里列出的数据；需要我们没有的数据时，注明缺什么，并说明这个族为什么仍然值得列。
7. **计算形式** `computed_forms`：从 `raw`、`ratio_to_adv`、`ratio_to_depth`、`ratio_to_float_cap`、`cs_rank`、`industry_relative`、`vs_prior_window`、`ts_zscore_own_history`、`change_vs_prev_day`、`other`（须说明）中选，可多选。`scope: market` 的族不能用 `cs_rank` 和 `industry_relative`。
8. **和现有因子的关系** `overlap`：写出 `existing-factors.md` 里最接近的列或基础因子，以及区别在哪。如果只是现有某列换个分母或换个尺度，直接说明。
9. **成本** `cost`：`C0` 日线和参考数据；`C1` 分钟线；`C2` 逐笔数据聚合，不需要回放；`C3` 逐笔回放或订单重建。另写 `download_estimate`：需要新下载的数据，没有就写"无"。
10. **出处** `sources`：
    - 论文写作者、年份、标题、期刊或会议、DOI 或链接；券商研报写机构、日期、标题；
    - 不要编造出处，记不清的写"不确定"；
    - 引用实证结论时写明市场、样本期和数据频率，注明是不是来自美股等其他市场；
    - 没有文献支持的推理，标"推测"。

**不要做的**：不写代码；不给回测数字；不对我们自己数据上的表现做判断；不用 IC 高低作为理由。

## 输出格式（Markdown）

1. **总表**：建议的族 ID（格式 `FAM-<英文大写关键词>-<三位编号>`，例如 `FAM-BASIS-IM-001`）、所属维度、名称、`route`、`a_question`、`role`、`scope`、`cost`。
2. **按维度分节**。每个族一个 YAML 代码块，字段名和可选值照下面的模板，内容用中文；需要补充说明的，写在代码块后面。
3. **每个维度末尾**：还有哪些想法没写成族，为什么（例如缺数据、逻辑说不清、和现有因子重复）。
4. **参考文献总表**。

**格式模板**（我们已登记的族）：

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
  - {source: "rqdata get_price 1m（期货、指数）", fields: [close, volume], frequency: 1m, history_from: "2022-07-22", coverage: market, point_in_time: true}
computed_forms: [raw, change_vs_prev_day, ts_zscore_own_history]
overlap: {nearest_existing: none, note: 现有因子库里没有期货信息}
cost: C1
download_estimate: 无（随米筐全期取数一起拉）
sources:
  - {type: oral, who: 邹哥, date: "2026-10-27", note: 今年 7–8 月 alpha crash 期间，年化基差从 7–8 扩大到十几二十，算法单信号反向}
```

B 路线的族把 `route` 写成 `B`，不写 `a_question`。

---

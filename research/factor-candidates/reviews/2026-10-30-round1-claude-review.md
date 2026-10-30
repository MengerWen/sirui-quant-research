# 第 1 轮审核意见与用户决定

审核对象：commit `f5446a741828b9d3e2b8429cb27fa7e5f6c755e8`（三份报告整合，72 个维度）。审核人 Claude，2026-10-30。下文第 2 节的优先级和第 3 至 5 节的处理方式，用户在 2026-10-30 全部确认。

## 1. 结论

第 1 轮验收通过。对照表覆盖了全部 128 行报告维度，出处做了逐条核查，事实分歧表和制度说法表可以直接用。以下四处在第 2 轮处理：

1. 暂定 P0 有 33 个。第 2 轮要为每个 P0 维度写因子族，33 个太多，按第 2 节收到 15 个。
2. `routes` 取并集后，多数维度都挂了 Q1–Q4 和 B，维度层的覆盖统计没有区分度。处理方式见第 3 节。
3. 18 个维度的"现有参照族重叠"写的是同一段通用说明，没有指到具体的列。第 2 轮在族层逐列对照。
4. 竞价价格、竞价未匹配量还是 `to_check`。研究网关 `lv2_snapshot_workspace/src/snapshot/io.py` 的 `TableName` 只有 `order`、`trade`、`cancel`。第 2 轮按 PLAN 的候选路径核对。

另有一条测试 `test_seed_preserves_readme_example_and_user_priority` 没通过：它写死了 `DIM-FUT-BASIS` 的 `routes == ["Q4"]`，和第 1 轮的并集规则冲突。改成检查 ID、`P0` 和用户写的 `priority_reason` 不变。

## 2. 优先级（用户 2026-10-30 确认）

### P0：15 个

| 维度 | 理由 |
|---|---|
| DIM-FUT-BASIS | 用户已定，理由不变 |
| DIM-MARKET-OPEN | 10-29 已测到：大盘低开的日子，算法单信号的准确度更高 |
| DIM-ALGO-CROWDING | Q4：全市场算法单的同步程度，用现有因子库做截面汇总就能算 |
| DIM-EXEC-PROGRESS | Q1 最直接：开盘已执行的量占历史成交容量的比例 |
| DIM-EXEC-CROSSDAY | Q1、Q3：前几天是否同向执行；因子库里有前几天开盘 5 分钟的值 |
| DIM-PREV-RETURNS | 10-29 已测到：前一日上涨的股票上信号更强 |
| DIM-PREV-ACTIVITY | 10-29 已测到：成交活跃的股票上信号更强；也是 DIM-EXEC-PROGRESS 的分母 |
| DIM-AUCTION-PRICE | 三份报告都建议 P0；算法单常参与开盘集合竞价。数据路径先核 |
| DIM-AUCTION-DEMAND | 同上 |
| DIM-OVERNIGHT-GAP | 三份报告都建议 P0；日线即可计算 |
| DIM-PRICE-RESPONSE | Q2 最直接：开盘 5 分钟里，同样多的算法单把价格推动了多少。只有报告 a 提出，但用现有因子和分钟线就能算 |
| DIM-VOLATILITY-STATE | Q2；三份报告都建议 P0；成本低 |
| DIM-INDUSTRY-FLOW | 邹哥 10-27 提过同行业联动；三份报告都建议 P0 |
| DIM-ETF-ORDERFLOW | 邹哥 10-27 提过 ETF 盘口压力；回答 Q3：和 ETF 篮子同向的股票流，更可能是流动性资金 |
| DIM-EVENT-CLOCK | 由 P1 升为 P0。P0 里需要一个直接回答 Q3 的维度；公告数据第 1 轮已核到，财报季样本多。指数调样也回答 Q3，但一年两次，Development 期里约 4 次，样本太少 |

### 由 P0 降为 P1：17 个

| 维度 | 理由 |
|---|---|
| DIM-LOB-DEPTH、DIM-LOB-RESILIENCE、DIM-CANCEL-SUPPLY | 和现有 depth、cancel 参照族重叠多，先弄清现有列覆盖了什么 |
| DIM-AUCTION-CARRY | 和 DIM-AUCTION-DEMAND 用同一份数据，跟在它后面做 |
| DIM-MARKET-BREADTH、DIM-LIQUIDITY-COMMON | 和 DIM-MARKET-OPEN 用同一份数据，跟在它后面做 |
| DIM-FUT-LEAD、DIM-FUT-TERM | 和 DIM-FUT-BASIS 用同一份数据，跟在它后面做 |
| DIM-LEADER-OPEN | 和 DIM-INDUSTRY-FLOW 用同一份数据，跟在它后面做 |
| DIM-TPLUSONE-INVENTORY、DIM-HIST-TRDSIZE | 和 DIM-PREV-ACTIVITY 用同一份数据，跟在它后面做 |
| DIM-FLOAT-CAPACITY、DIM-STYLE-STATE、DIM-TRADING-REGIME、DIM-PRICE-LIMIT | 主要起控制作用，都是日线数据，计算 P0 的日线维度时可以一起算 |
| DIM-ETF-PREMIUM | 分钟级折溢价要 ETF 分钟线，米筐全期取数 PLAN 里没有 |
| DIM-ETF-CREATION | 拿不到盘中申赎，只有日终份额 |

### 其他调整

| 维度 | 决定 | 理由 |
|---|---|---|
| DIM-NEWS-ATTENTION | 由 P0 降为 P2 | 单只股票的新闻历史还没有来源 |
| DIM-MKT-CROWD | `status: parked`，优先级记 P1 | 它用信号自己最近几天的收益，模型每次重训都会变。用哪个固定的参照信号、怎样避免用到未来信息，属于模型层面的问题，移到模型 PLAN 讨论 |

其余 38 个维度按暂定档确认，不变。

## 3. `routes` 的含义

不改 README。维度层的 `routes` 记的是各报告的说法（并集），只作参考；一个因子到底回答哪个问题，以第 2 轮族的 `a_question` 为准。覆盖空白按族层的覆盖矩阵判断，不按维度层的计数。

## 4. 可能可以合并的五对维度

整合说明列的五对（LOB-RESILIENCE / CANCEL-SUPPLY、EXEC-PROGRESS / PREV-ACTIVITY、STYLE-STATE / VALUATION-QUALITY、HIST-TRDSIZE / PREV-ACTIVITY、MKT-CROWD / ALGO-CROWDING）都先分开，到写族时如果发现观测对象相同再合并。

## 5. 竞价数据的核对方向

以下是待核的候选路径，不预设哪条可行：

- 开盘价和竞价匹配量：取 `trade` 表 09:25 的竞价成交记录，和日线开盘价对照。
- 竞价未匹配量：
  - 现有回放在 09:30 之前的盘口状态，是否由 09:15–09:25 的委托和撤单重建；如果是，09:25 撮合后剩下的挂单量可以直接从中取；
  - 否则核对 `order`、`cancel` 表是否有 09:15–09:25 的记录，能否回放出未匹配量。
- 官方快照：`lv2_snapshot_workspace/src/snapshot/external_snapshot.py` 的 `external_gateway` 已经在研究网关上做了快照的有界投影（目前只用于沪市阶段码），评估能否复用来读竞价时段的快照字段，用于对照。

上述路径都走不通时，扩展研究网关读 `l2.snapshot` 是另一项代码任务，另行提出，不在第 2 轮里做。

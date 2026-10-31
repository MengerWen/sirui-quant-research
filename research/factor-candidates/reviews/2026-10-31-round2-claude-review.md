# 第 2 轮审核意见与用户决定

审核对象：commit `0008f568`（48 个新族）和 `47f55de2`（验收）。审核人 Claude，2026-10-31。第 2 节的合并、第 3 节的维度归属、第 4.6 节的主口径调整、第 4.7 节对既有基差族的修改、第 5 节对 XDAY-RETENTION 主定义的修改和第 6 节的计算顺序，用户在 2026-10-31 全部确认。

## 1. 结论

B 部分验收通过：两份报告的 52 条建议都在对照表里有去向；校验和测试通过；查重落到了具体列；可得性逐项核对过；成本和下载量都有估算。

- 23 个 `specified` 族的逻辑全部可以通过：具体、有方向，A 路线族都写清了回答 Q1–Q4 中的哪一个。
- 25 个 `idea` 族多数只缺 `data` 的元数据（`frequency`、`history_from`、`coverage`、`point_in_time`），逻辑本身可以审。缺的项按数据清单补齐即可，不涉及逻辑判断。
- Codex 把方向不同、分母不同的相近族都留给审核。按 README 第 4 节，同一个量只是买卖方向、分母或标准化方式不同，算同一族的变体；`direction` 只用于事后诊断，交互交给树。据此建议再合并 14 组，族数从 48 降到 34（第 2 节）。

## 2. 建议合并（14 组）

合并后的族保留报告 a 的 ID 和主定义（报告 a 的写法更具体，多数已是 `specified`）；被并入族的逻辑按"报告 b："的格式逐段保留，独有的观测写成变体候选。两份报告方向判断不同的，`sign` 改为 `nonmonotonic` 或保留 `unknown`，在 `direction.note` 里写明两种假说。被并入的族文件删除，对照表补上去向。

| 保留 | 并入 | 理由 | 合并后的 `direction` |
|---|---|---|---|
| FAM-EXEC-LOAD-001 | FAM-PROGRESS-CAP-001 | 同一个量：已识别算法成交额 ÷ 正常容量。a 带符号，b 看大小 | `nonmonotonic`：a 有符号单调为正；b 按大小呈倒 U |
| FAM-EXEC-PACE-001 | FAM-PROGRESS-PACE-002 | 同一个量：后段参与强度减前段。分母不同（当段全部成交额 vs 历史同分钟成交额），算变体 | `positive` |
| FAM-EXEC-CROSSDAY-001 | FAM-XDAY-PERSIST-001 | 同一机制：多日母单。"与今日方向一致"是交互，由树学；b 的金额/ADV、节奏相似度依赖逐单识别（第 4.1 节），作变体 | `positive` |
| FAM-AUCTION-INSTABILITY-001 | FAM-AUCPRICE-STABILITY-001 | 同一观测：09:20–09:25 虚拟价路径的反复程度，两边只是正反标度，经济方向一致。b 中"单向漂移"的部分并入 FAM-AUCTION-REVISION-001 作变体 | `negative` |
| FAM-AUCTION-IMBALANCE-001 | FAM-AUCDEMAND-IMB-001 | 同一个量：09:25 带符号未匹配量。b 的"与算法方向一致程度"是交互；09:20–09:25 方向持续性作变体 | `positive` |
| FAM-GAP-REJECTION-001 | FAM-GAP-ABSORB-001 | a 已写明"跳空回补比例是同一逻辑的连续变体"；b 正是这个比例，另扣市场和行业跳空 | `positive` |
| FAM-RESPONSE-SLOPE-001 | FAM-IMPACT-ELASTICITY-001 | 同一观测：单位算法流对应的价格变化。a 用 10 秒箱回归斜率，b 用整窗比值，另有以深度为分母的变体 | `nonmonotonic`：a 单调为正；b 极端段透支 |
| FAM-VOL-STATE-001 | FAM-VOL-REGIME-001 | 同一观测：历史波动水平，加上开盘波动相对历史的倍数 | `unknown`，note 写 b 的"极端时减弱" |
| FAM-CROWD-WITHDRAWAL-001 | FAM-CROWD-RETREAT-002 | 同一机制：全市场流动性共同撤退。a 用现有 f126 做广度；b 另加深度下降、续单率下降，作变体 | `unknown`，note 写 b 的 `negative` |
| FAM-EVENT-AGE-001 | FAM-EVENT-FIRSTWINDOW-001 | 同一观测：09:35 时最近公告的信息年龄。b 的"是否第一个可交易窗口"在 A 股基本由公告发布时段决定，是年龄的离散化；b 的全部公告口径作变体 | 主分支 `negative`；note 写 b 的 `unknown` |
| FAM-ETF-PRESSURE-001 | FAM-ETF-BASKET-001 | 同一底层量：ETF 主动压力按权重映射到个股。b 的"与个股算法方向一致程度"是交互 | `positive` |
| FAM-PREV-PATH-001 | FAM-PREVPATH-SHAPE-001 | a 已把"前日连续竞价内的趋势与回撤"列为本族变体；b 正是路径分解 | `unknown`，note 写 b 的非单调形状 |
| FAM-MARKET-GAP-001、FAM-MARKET-ABSORB-001 | FAM-MKTOPEN-REGIME-001 | b 是市场跳空、开盘 5 分钟共同收益、上涨家数占比、跳空回补比例的组合；前两项就是 a 的两个族，回补比例由树从两者学出。上涨家数占比属于 DIM-MARKET-BREADTH（P1），留到下一轮 | 不变 |
| FAM-INDUSTRY-ALGOFLOW-001 | FAM-IND-FLOW-001 | 同一观测：剔除本股后的行业算法流。剔除本股以后各股取值不同，`scope` 记 `stock`；b 的广度、同步启动比例作变体 | `positive` |

保留分开的相近族：

- CROWD-COMMONFLOW 和 CROWD-SYNC：一个是带符号的共同流水平，一个是同步程度和集中度，观测不同。
- ETF-ARB 和 ETF-PRESSURE：折溢价套利腿和主动压力是两个机制。
- ETF-LEAD 和 ETF-PRESSURE：ETF-LEAD 是价格先后，B 路线。
- PREV-CLOSE 和 PREV-PATH：PREV-CLOSE 测的是收盘竞价的临时压力，机制不同。
- XDAY-RETENTION 和 EXEC-CROSSDAY：XDAY-RETENTION 测的是历史上价格留没留住，回答 Q3。

## 3. 维度归属调整

- FAM-BASIS-LEAD-002 改归 DIM-FUT-LEAD（P1，"期现同步方向与领先滞后状态"）。它测的是期货相对现货先动，和那个维度的定义一致；DIM-FUT-BASIS 测的是基差水平。
- FAM-VOL-LIMITROOM-001、FAM-PREV-LIMIT-001 改归 DIM-PRICE-LIMIT（P1，"涨跌停距离、封板历史与供需截断"），免得下一轮给这个维度写族时重复提出。
- 改归不改优先级的含义：这三个族已经写好，照常审核、照常排计算。

## 4. 跨族问题

### 4.1 逐单识别结果是最大的共同依赖

以下族的主定义都要用到逐单的算法识别结果：每笔成交关联到主动方订单，带上该订单 09:35 前已经成熟的 union 证据、时间戳和金额。

- EXEC-LOAD（并入 PROGRESS-CAP）
- EXEC-PACE（并入 PROGRESS-PACE）
- RESPONSE-SLOPE（并入 IMPACT-ELASTICITY）
- RESPONSE-RETENTION
- RESPONSE-REFILL
- CROWD-COMMONFLOW 的金额版
- CROWD-SYNC 的分钟启动时刻
- INDUSTRY-ALGOFLOW 的金额版
- EXEC-CROSSDAY 并入的金额/ADV 变体

现有 344/340 列是按股票汇总后的值，从这些列恢复不出成交金额和事件时间（整合说明第 4 节已核对）。这些族能不能算、要花多少，取决于现有因子引擎里有没有逐单的 union 证据和成交关联：

- 有的话，最省的做法是把这些族写成引擎里的新因子函数，和下次因子计算一起跑，不另存逐单数据；
- 没有的话，成本按 C3 计，并且要单独估算。

下一步先由 Codex 读代码确认，不跑计算。

还有一个识别上的问题要一起核：识别证据要看到足够多的子单才成熟，越靠近 09:35 的订单越不成熟。EXEC-PACE 用"后段减前段"，这个偏差正好落在主量上；报告 a 已经写了"无法形成可比成熟口径时整族缺失"。Codex 读代码时要写明引擎里的证据怎样随时间成熟。

### 4.2 先用现有列做低成本版本

第 1 轮定 DIM-ALGO-CROWDING 为 P0 的理由，就是"用现有因子库做截面汇总就能算"。报告把这几族都写成了逐单金额版，成本变成 C3。建议每族先登记一个用现有列汇总的变体，当作第一个计算的版本；金额版等 4.1 有结论再说：

| 族 | 低成本变体 |
|---|---|
| CROWD-COMMONFLOW | 全市场 f54（或 f133）买侧减卖侧的等权均值；买向股票数减卖向股票数，除以有效股票数 |
| CROWD-SYNC | 同号股票占比、截面集中度，都用现有方向列 |
| INDUSTRY-ALGOFLOW | 剔除本股后的行业内 f54 买卖差均值，减行业外均值 |
| CROWD-WITHDRAWAL | 本来就是 f126，不变 |
| EXEC-CROSSDAY | 本来就是 T-5 至 T-1 的 f54，不变 |

### 4.3 市场层的收益预测族和截面标签

CROWD-COMMONFLOW、MARKET-ABSORB、BASIS-LEAD 的 `scope` 是 `market`，预测的是全市场共同收益。08-06 设计的标签是每日截面的中位数/MAD 标准化，全市场共同收益在标签里被减掉了，所以这些族没有主效应，只能通过和个股变量的交互起作用；09-20 预处理的截面 z-score 还会把它们抹成 0（模型 PLAN 已记）。

族本身不用改。要不要保留市场收益，是模型 PLAN 里标签和组合形式的问题，比如只做多、不对冲时，市场方向本身就影响每笔收益。移到模型 PLAN 讨论。

### 4.4 ETF 成分权重

ETF-PRESSURE、ETF-LEAD、ETF-ARB 都要按当时的权重把 ETF 映射到个股。ETF 自己披露的持仓频率低，按时点取不全。建议主口径改用 ETF 跟踪指数的历史权重（米筐 `index_weights`），ETF 披露持仓作变体。要先核：

1. 主要 ETF 的跟踪指数是否都有历史权重；
2. 权重的生效日期能否按时点取。

### 4.5 IOPV 先查公司库

ETF-ARB 需要 ETF 盘中 IOPV。整合说明按米筐下载估了 0.2–13 GiB。交易所 L2 的基金快照本来就带 IOPV 字段，先查 `l2.snapshot` 里 ETF 的记录有没有这一列、09:30–09:35 是否有值。有的话不需要下载。

### 4.6 两个族的主口径改用日线（C0）

- **FAM-MARKET-GAP-001**：中证全指不在米筐取数 PLAN 的六个指数里，报告的退路沪深 300 只代表大盘股。建议主口径改为全部股票机械调整后跳空的等权中位数，日线即可算，和 MARKET-ABSORB 的中位数口径一致；指数跳空作变体。
- **FAM-GAP-STATE-001**：日线开盘价就是竞价成交价（A 部分深市已核对一致），成本从 C2 改为 C0。沪市 L2 竞价成交还没核到，但日线开盘价不受影响。

### 4.7 既有族 FAM-BASIS-IM-001

报告 a 对这个族提了三点，建议采纳。这个族是按你和邹哥的口述写的，所以需要你确认：

1. 用实际持有的合约算基差，不用连续合约拼接；
2. 临近到期时年化基差会被放大，要定换月规则，例如到期前 N 个交易日改用下一合约；
3. 改机制的措辞：贴水加深时，已有的期货空头按市值计是盈利的，承压的是新开对冲和移仓的成本。

方向（`negative`）、证伪条件和口述出处都不变。

## 5. 逐族结论（合并后 34 个）

"通过"表示逻辑可以排进计算，状态改为 `reviewed`；数据项还是 `to_check` 的，要等对应数据核对通过才能算。`idea` 族补齐 `data` 元数据、校验通过后，直接按本表的结论记 `reviewed`，不再送审。

| 族 | 结论 | 意见 |
|---|---|---|
| FAM-ACTIVITY-ATTENTION-001 | 通过 | |
| FAM-ACTIVITY-CAPACITY-001 | 通过 | |
| FAM-ACTIVITY-GRAIN-001 | 通过 | control；和 P1 的 DIM-HIST-TRDSIZE 相近，下一轮注意别重复 |
| FAM-AUCTION-IMBALANCE-001 | 通过（等数据） | 最终清算时刻的未匹配量语义 `to_check` |
| FAM-AUCTION-INSTABILITY-001 | 通过（等数据） | 虚拟参考价字段的语义 `to_check` |
| FAM-AUCTION-REVISION-001 | 通过（等数据） | 同上；并入 AUCPRICE-STABILITY 的单向漂移变体 |
| FAM-AUCTION-WITHDRAWAL-001 | 通过（排最后） | 要从 09:15 回放，C3；正式计算目前从 09:30 才开始读数据 |
| FAM-BASIS-LEAD-002 | 通过 | 改归 DIM-FUT-LEAD；见 4.3 |
| FAM-CROWD-COMMONFLOW-001 | 通过 | 先算 4.2 的低成本变体；见 4.3 |
| FAM-CROWD-SYNC-001 | 通过 | 先算 4.2 的低成本变体 |
| FAM-CROWD-WITHDRAWAL-001 | 通过 | |
| FAM-ETF-ARB-002 | 通过（等数据） | 4.4、4.5 |
| FAM-ETF-LEAD-001 | 通过（等数据） | 4.4 |
| FAM-ETF-PRESSURE-001 | 通过（等数据） | 4.4；Doris 有 ETF 逐笔 |
| FAM-EVENT-AGE-001 | 通过（等数据） | 公告首次公开时间的合同 `to_check`；入库时间不能代替 |
| FAM-EVENT-CONGESTION-001 | 通过（等数据） | 同上 |
| FAM-EXEC-CROSSDAY-001 | 通过 | |
| FAM-EXEC-LOAD-001 | 通过（等 4.1） | |
| FAM-EXEC-PACE-001 | 通过（等 4.1） | 识别证据成熟度的偏差，见 4.1 |
| FAM-GAP-REJECTION-001 | 通过 | |
| FAM-GAP-STATE-001 | 通过 | 成本改 C0，见 4.6 |
| FAM-INDUSTRY-ALGOFLOW-001 | 通过 | 先算 4.2 的低成本变体 |
| FAM-INDUSTRY-LEADLAG-001 | 通过 | 主定义用报告 a 的固定同业篮子（按 T-1 成交额选，不按当天涨幅选）；b 的按当日相对收益选龙头作变体 |
| FAM-MARKET-ABSORB-001 | 通过 | 见 4.3 |
| FAM-MARKET-GAP-001 | 通过 | 主口径改用截面中位数，见 4.6 |
| FAM-PREV-CLOSE-001 | 通过 | |
| FAM-PREV-LIMIT-001 | 通过 | 改归 DIM-PRICE-LIMIT |
| FAM-PREV-PATH-001 | 通过 | |
| FAM-RESPONSE-REFILL-001 | 通过（排最后） | 和 f132（深度恢复减撤退的归一化净值）、f100、f123–f125 很接近，区别只在按算法冲击事件取样；成本是 C3。先测和 f132 的相关，超过 0.95 只留一个 |
| FAM-RESPONSE-RETENTION-001 | 通过（等 4.1） | |
| FAM-RESPONSE-SLOPE-001 | 通过（等 4.1） | |
| FAM-VOL-LIMITROOM-001 | 通过 | 改归 DIM-PRICE-LIMIT；09:35 前最后成交价也可用 09:35 标签的分钟线收盘价（C1） |
| FAM-VOL-STATE-001 | 通过 | |
| FAM-XDAY-RETENTION-002 | 通过，主定义要改 | 历史留存率按买向、卖向分别算，不按"与今日方向相同"筛选（那是交互，由树学）；只用已有因子值和日线、分钟线价格，成本改为 C1 |

## 6. 计算顺序

按数据是否就绪和成本分四批。每批开算前登记变体、写预注册，计算另立 PLAN。

| 批次 | 族 | 数据 |
|---|---|---|
| 1 | ACTIVITY-CAPACITY、ACTIVITY-ATTENTION、ACTIVITY-GRAIN、PREV-PATH（日线部分）、PREV-LIMIT、GAP-STATE、MARKET-GAP、VOL-STATE（历史部分）、EXEC-CROSSDAY、CROWD-WITHDRAWAL，以及 4.2 的三个低成本变体 | 日线和已有因子值，现在就能算 |
| 2 | PREV-CLOSE、MARKET-ABSORB、VOL-LIMITROOM、GAP-REJECTION、VOL-STATE（开盘部分）、BASIS-LEAD、INDUSTRY-LEADLAG、XDAY-RETENTION、PREV-PATH 的分钟路径变体 | 分钟线和简单的 L2 聚合；米筐全期取数完成后 |
| 3 | AUCTION-IMBALANCE、AUCTION-INSTABILITY、AUCTION-REVISION、ETF-PRESSURE、ETF-LEAD、ETF-ARB、EVENT-AGE、EVENT-CONGESTION | 竞价语义、ETF 权重、IOPV、公告首发时间核对通过后 |
| 4 | EXEC-LOAD、EXEC-PACE、RESPONSE-SLOPE、RESPONSE-RETENTION、CROWD-COMMONFLOW 和 INDUSTRY-ALGOFLOW 的金额版，最后是 RESPONSE-REFILL、AUCTION-WITHDRAWAL | 4.1 有结论后 |

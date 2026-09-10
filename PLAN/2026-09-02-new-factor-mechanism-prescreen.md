# 新因子机制预查 Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 在不读取 09:35 后收益标签、不登记正式因子的前提下，用原始形状、约束空模型和跨日稳定性，判断 C1–C7 的行为机制在 L2 数据中是否真实可见，并据此决定哪些候选值得进入正式因子实现。

**Architecture:** 预查分为四条数据路径：订单字段路径负责 C1，市场级时间扫描路径负责 C3，规范化生命周期与逐事件盘口路径负责 C2/C4/C6/C7，消息序列路径负责 C5。四条路径只输出诊断充分统计量、空模型对照、覆盖率和图表，不输出正式 `buy`/`sell` 因子，也不接入收益评价器。所有候选共用一套“原始形状 → actual/null → 跨日持续性 → 混淆分层 → 继续/停止”的证据模板。

**Tech Stack:** Python、NumPy、pandas/Polars（沿用仓库现有选择）、现有 `algobench` lifecycle/event-prestate 组件、Parquet/JSON、HTML/Canvas 或现有报告渲染工具、pytest。

---

## 1. 本轮到底检查什么

这一步只回答三个问题：

1. proposal 描述的行为结构在数据里是否出现；
2. 它是否超出时间戳、交易制度、订单量和盘口状态自然形成的结构；
3. 它是否稳定到值得为订单归属、软分数、正式分母和 IC 评价投入工程成本。

本轮不回答“这个因子是否预测收益”。预查程序禁止加载正式 forward-return 标签，输出 schema 里也不允许出现 IC、Rank IC、分组收益或收益方向。预查通过只表示行为机制值得继续研究，不表示因子有效。

`2026-08-24.show.html` 的方法可抽象为五步：

1. 保留原生分辨率展示原始频数，不先平滑；
2. 对每日总量标准化，排除活动度变化；
3. 用逐日热力图检查尖峰是不是少数日期造成；
4. 用月度或分时期图检查结构是否迁移；
5. 报告数据质量和解释边界。

新候选继续使用这套骨架，但多加一层约束空模型。C1、C3、C6、C7 中的很多形状即使肉眼可见，也可能只是整手规则、热门数量、tick 网格、共同开盘放量或盘口机械约束。只有 raw 图，没有 actual/null，不能作为继续实现的依据。

## 2. 先修正 proposal 中四个识别问题

### 2.1 C1.1 的股数项在当前置换下恒定

proposal 在股票日内置换 `qty` 与 `price`。该操作会改变名义金额取整率，但不会改变任何只由 `qty` 决定的股数取整率。因此：

\[
\rho^{share}-\widetilde\rho^{share}=0
\]

恒成立。现公式表面上是“金额超额减股数超额”，实际只剩金额取整超额。

预查时分开报告：

- `notional_grid_excess = actual_notional_grid_mass - permuted_notional_grid_mass`；
- `share_grid_mass` 作为股票日描述量和分层变量；
- `notional_only / share_only / both / neither` 四格构成；
- 四格构成相对同一 `qty–price` 置换的变化。

在看到真实四格结构前，不注册名为“金额取整减股数取整”的正式标量。

### 2.2 C1.2/C1.3 不能直接从原经验数量分布重抽

如果空模型从股票日当天的经验 `qty` 分布独立重抽，原有固定数量尖峰、整除结构和低熵本身也会被带入空模型。它可以估计有限样本碰撞，却不能回答尖峰为什么出现。

预查至少并列两个基线：

- `occupancy null`：保留平滑后的对数数量分布、订单数、方向、板块申报规则和数量上下界，再重抽数量；
- `matched-stock-day null`：在同板块、同方向、相近价格/订单数/数量中位数的股票日中比较固定刀口、整除质量和熵。

原经验分布重抽只能作为“给定已观察离散分布后的有限样本碰撞”诊断，不能作为固定刀口或特殊整除结构的唯一零假设。

### 2.3 C2 的正向统计量需要重新写清

proposal 写作 `max[1-z_F(Δ)]_+`，但没有定义 `z_F` 是 Fano 比率、标准化值还是空模型分位数。正式预查统一使用下尾偏离：

\[
Z_{under}(\Delta)
=
\frac{E_{null}[D(\Delta)]-D_{actual}(\Delta)}
{sd_{null}[D(\Delta)]},
\]

其中 `D(Δ)` 是在非齐次强度下的 Pearson dispersion，值越低表示越欠离散。多尺度最大值必须在每个 null replicate 中重复同样的尺度搜索，再比较 `max_Δ Z_under(Δ)`，不能先挑最优尺度再用单尺度空分布。

### 2.4 C6 不使用价格水平回归 R² 作为前门

`order_price ~ best_price` 和 `order_price ~ microprice` 的价格水平 `R²` 会因共同价格水平天然很高。预查的主对象改为：

- `δ = (order_price - same_side_best_pre) / tick` 的条件分布；
- 非零 `δ` 模态相对局部时间平移 null 的超额质量；
- `δ × spread_ticks` 二维热力图；
- `δ` 对价差、波动和盘口移动的条件稳定性。

价格水平 `R²` 只保留为审计列，不作为 C6 是否继续的判定依据。

## 3. 候选分级

| 候选 | 能否先预查 | 预查类型 | 第一轮优先级 | 主要原因 |
|---|---|---|---:|---|
| C1.1 金额/股数坐标 | 可以 | 原始分布 + 置换空模型 | P0 | 只需新委托的 `qty/price/side`，成本最低 |
| C1.2 固定刀口 | 有条件可以 | multiplicity/rank-frequency + 平滑数量 null | P1 | 能直接看重复刀口，但研究范围尚待裁决，且原 null 需修正 |
| C1.3 整除、熵、首位数 | 可以 | 整除谱、熵分布、跨日热力图 | P0 | 适合做 canary；首位数只用于诊断 |
| C1.4 远价末位数字 | 可以 | 末位圆周直方图 + 价格分层 null | P0 | 形状清楚，但要先排除 tick/价格/板块制度 |
| C2 欠离散节拍 | 可以，但不是纯肉眼图 | 多尺度 dispersion 曲线 + NHPP null | P1 | 聚合流会冲掉信号，必须先冻结子流和强度估计 |
| C3.1 市场级同步 | 可以 | 每格股票数分布 + 独立循环平移 | P1 | 图形直观，工程上需要全市场时间扫描 |
| C3.2 通道相邻序号 | 可以 | 单日 actual/null gate | P0 | proposal 已给出明确的一日停止实验 |
| C3.3 跨股票同量 | 可以 | 同步同量 pair excess + 数量分层 | P0 | 能快速排除“只有 100 股热门数量”的伪同步 |
| C3.4 同步范围/方向 | 后置 | 市场/指数/行业分解 | P2 | 只有 C3.1/C3.2 有信号后才有解释价值 |
| C4 风险集响应 | 可以做机制预查 | 响应时延事件研究 + 风险集基线 | P1 | 不能只画延迟直方图，必须按暴露时长和机会归一化 |
| C5 可压缩性 | 只适合诊断预查 | LZ 比率 + k-gram/Markov excess | P2 | C5 本来就是模式发现工具，预查结果已是其主要产物 |
| C6 报价几何 | 可以做机制预查 | `δ` 分布、二维热力图、局部平移 null | P1 | 不适合一张原始图定结论，但没有必要等到 IC 才看 |
| C7.1 精确吃档 | 可以 | `ratio` 原生直方图 + 重配对 null | P0 | 1.00 附近尖峰能直接观察，且可落回订单 |
| C7.2 成交碎片超额 | 后置 | 条件残差图 | P2 | 先要建正常碎片数基线，原始碎片数会退化成规模 |
| C7.3 零头清理 | 可以做机制预查 | competing-risk/hazard 曲线 | P1 | 需要完整生命周期，并按买卖侧和制度分层 |
| C8 聚合方式 | 不属于机制预查 | 已有分子的分布/变换诊断 | 独立任务 | 没有 scorer 就没有 C8.1/C8.2；C8.3 可直接在旧因子上评价 |
| C9 分析组合 | 不属于机制预查 | 收益分析 | 正式评价阶段 | 必须等正式 `buy/sell` 因子和冻结方向信号 |

第一轮只做 P0：C1.1、C1.3、C1.4、C3.2、C3.3、C7.1。它们覆盖数量、价格末位、跨股票同步和成交深度四种不同信息源，且最容易用真实数据快速淘汰。

## 4. 共用预查模板

每个候选都生成同一组页面和机器表，页面顺序固定。

### 4.1 Page A：数据口径与质量门

至少报告：

- 日期、市场、股票日和消息数；
- `[09:30:00,09:35:00)` 边界；
- 数据时间精度、off-grid、重复消息、孤儿订单/成交、盘口不可重建数量；
- 候选资格数量、可判定数量、右截断数量；
- 交易所、板块、方向、订单类型覆盖。

### 4.2 Page B：原生形状

先展示未平滑的原生网格或原始类别频数。尖峰位置、堆积、空洞和边界值保留，不用 KDE 把格点结构抹平。只有类别过多时，附一张聚合图帮助阅读，但原生表仍保存。

### 4.3 Page C：actual/null 超额

同一横坐标叠加 actual、null 均值和 99% simultaneous envelope，并展示：

\[
excess(x)=actual(x)-E_{null}[x],
\qquad
ratio(x)=\frac{actual(x)}{E_{null}[x]}.
\]

空模型也必须经过与 actual 完全相同的候选筛选、多尺度搜索、最大值选择和聚合，避免选择后偏差。

### 4.4 Page D：逐日持续性

横轴为候选的自然坐标，纵轴按交易日排列；每日先用本日候选总量标准化。同步候选使用“日期 × 时间格/同步强度”，数量候选使用“日期 × 数量格/末位”，响应候选使用“日期 × 时延”。持续竖纹或同位置超额才表示可重复结构。

### 4.5 Page E：分时期与混淆分层

固定展示 2024、2025、2026H1，并按候选选择最少的必要分层：

- 交易所/板块与当时有效申报制度；
- buy/sell；
- 价格和订单数量级；
- 活跃度/流动性分层；
- channel 或订单类型；
- 盘口可动性与价差。

分层用于排除混淆，不用收益标签挑选最“好看”的子样本。

### 4.6 Page F：Top 模态与停止结论

列出贡献最大的格点、数量、时延、`δ` 或 motif，包含 actual、null、excess、ratio、覆盖率和跨期方向。结论只能是：

- `advance`：进入订单归属和正式 scorer 设计；
- `revise_null`：原始结构存在，但现空模型不能区分制度/数据管道解释；
- `diagnostic_only`：结构存在但不能可靠落回订单；
- `stop`：actual 与 null 无稳定差异，或覆盖不足；
- `not_run`：依赖前置候选尚未通过。

## 5. 每项候选的具体预查

### 5.1 C1 数字指纹

#### C1.1

输出四组图：

1. `qty` 原始频数和前 50 个数量值；
2. 名义金额到最近冻结金额格的相对距离分布；
3. `notional_only/share_only/both/neither` 四格构成，按价格十等分、方向、板块拆分；
4. `notional_grid_excess` 的逐日和月度序列。

置换在股票日、方向、订单类型内进行；`qty` 与提交价格重新配对。金额格和容差在运行前冻结。`share_grid_mass` 不伪装成置换超额。

继续条件：金额网格超额在多个时期同号，且不是低价股、某板块或极少数金额格单独贡献。若只见股数格、没有金额配对超额，C1.1 不继续，但 C1.2/C1.3 仍可独立判断。

#### C1.2

先等待“固定数量是否仍属研究范围”的裁决。若允许预查，展示非整数量的 multiplicity CCDF、rank-frequency、top clip 跨日出现率和同一数量在多少股票中同时流行。与 occupancy null、matched-stock-day null 并列。

如果所谓固定刀口主要是全市场共同热门数量，或只在单股票日重复而不跨日，降为诊断。不能用原经验数量分布重抽得出“没有超额”的循环结论。

#### C1.3

对冻结的除数集合输出 `divisibility spectrum`：横轴为除数 `d`，纵轴为 actual/null excess。高熵和低熵分别报告，不取绝对值合并。首位数字只输出 omnibus 距离和逐日稳定性，不进入正式候选。

#### C1.4

只纳入离同侧最优价至少 3 tick、提交前盘口可观测的被动限价新单。输出 tick 编号末位 `0..9` 的圆周直方图、价格分层热力图、逐日热力图和局部时间平移 null。必须按交易所、板块和价格层分开，避免把 tick 的经济含义和申报规则混在一起。

### 5.2 C2 到达过程欠离散

首版只在提前冻结的同侧同价档子流上做，不使用 C2 结果反向挑子流。对每个子流拟合平滑的非齐次强度，输出：

- `{50ms,100ms,200ms,500ms,1s,2s}` 的 Pearson dispersion 曲线；
- `max Z_under` 的 actual/null 分布；
- 产生最大值的尺度分布，而不是只展示最优尺度；
- 极短间隔质量和零时间格堆积；
- 按子流事件数分层的覆盖和有限样本偏差。

继续条件：欠离散同时出现在多个日期和多个子流事件数层，且在完整 NHPP 模拟、多尺度最大值修正和 10ms 时间量化对照后仍存在。只在 pooled 股票流上出现或只在零时间格出现，不继续。

### 5.3 C3 跨股票同步

#### C3.2 前门

先跑 1 个冻结交易日全市场。对 `k=5`、`k=20` 分别输出邻居数分布和 actual/null。空模型至少并列：

- proposal 的 channel-day-window 标签置换；
- 保留局部开盘强度的短时间块内置换。

若两种 null 下 actual/null 均接近 1，停止 channel 路线。若只对全窗口置换显著、局部块置换不显著，说明结果主要来自共同开盘强度，不继续解释为相邻序号结构。

#### C3.3

按 10ms/20ms 时间差、数量值和 `round/non-round qty` 分解跨股票同量订单对。特别单列 100、200、500、1000 股等全市场热门数量。零假设使用每只股票独立循环平移，并保持数量标签随订单一起移动。

继续条件：超额不能只由最热门整数量贡献，并且在多个日期同方向出现。

#### C3.1/C3.4

只有 C3.2 或 C3.3 通过后再构造完整市场级同步格。先检查 `m(b,s)` 的原始分布和独立循环平移超额，再做全市场/指数/行业分解。行业分解是解释层，不是第一轮前门。

### 5.4 C4 风险集响应

对每类触发和动作绘制完整 `[0,2s]` 响应时延曲线，机器带和慢带按单位风险集暴露换算成强度，不比较未经时长归一的计数。另画：

- 真实触发与伪触发/循环平移触发的差；
- 有机会响应的订单数和覆盖率；
- 重叠触发数量；
- `[0,50ms)`、`[50,200ms)`、`[200ms,2s)` 三段强度；
- 触发订单与响应订单重合排除前后的差异。

报告用“快响应带/慢响应带”，不用“机器/人类时间带”给参与者贴身份。只有快响应超额在风险集归一后稳定存在，才进入订单级匹配设计。

### 5.5 C5 序列可压缩性

C5 不靠一张 LZ 比率图下结论。预查输出：

- 按消息数和字母表大小分层的 `C_actual/C_null`；
- 随机打乱、一阶 Markov 和保留局部时段的 block null 三套对照；
- top k-gram 的 actual、Markov expected、excess 和跨日出现率；
- motif 对应的原始消息片段样例，只展示已去身份的事件类型/桶，不展示未来收益。

若只有全随机打乱显著，而 Markov/block null 不显著，说明结果来自一阶依赖或开盘非平稳，不继续设计新因子。C5 即使通过，也先保持 `diagnostic_only`，由稳定 motif 另立可落回订单的候选。

### 5.6 C6 报价几何

使用每张被动新单提交前、且不由该订单自身造成的盘口状态。输出：

1. `δ` 原始直方图，突出非零 tick 模态；
2. `δ × spread_ticks` 二维热力图；
3. 各非零 `δ` 的 actual/null excess；
4. `δ` 模态在盘口移动次数、价格层和活跃度层中的稳定性；
5. 固定偏移与随价差缩放两类股票日的占比。

null 使用局部时间块内的盘口循环平移或匹配盘口快照，不使用跨越整个五分钟的任意平移，以免价格趋势制造虚假失配。若非零模态在局部 null 后消失，停止；若只剩 `δ=0`，也停止。

### 5.7 C7 成交侧

#### C7.1

按主动订单重建提交前最优档深度、该订单在最优档的实际成交量、是否耗尽最优档和是否穿透下一档。主图使用 `ratio` 的原生细网格直方图，在 1.00 附近单独放大，并叠加同股票日、方向、局部时段内重配对 null。

继续条件：1.00 附近存在窄超额峰，且事件确实耗完整档、没有穿到下一档。若峰由取整、深度上限、快照更新或“被该档挡住”解释，停止。

#### C7.2

后置到 C7.1 完成生命周期核验之后。先画碎片数对订单量、触价深度和实际成交量的二维条件表，再用冻结的分层基线计算残差。原始碎片数图只能做数据理解，不能作为机制通过证据。

#### C7.3

对部分成交后的剩余量建立风险集，按非整手/整手、buy/sell、板块和历史制度分层，画 cause-specific cancel hazard 和成交完成的 competing-risk 曲线。A 股奇数股交易规则会使买卖侧含义不同，不能混合后再解释。若非整手和整手在同等剩余量、盘口和时间暴露下没有差异，停止。

## 6. 样本安排

预查不读取收益，但仍需要防止反复看图后把机制阈值调到全历史。

1. `schema canary + performance gate`：每条数据路径先跑固定交易日 `2026-04-01`，检查字段、时间、覆盖、null、输出和单日端到端性能；
2. 在读取全时间结果前，冻结候选、筛选、null、尺度、随机种子、replicate 数和图表坐标；
3. 单日性能达标后立即停止，提交单日结果和性能证据供人工审核；只有取得明确人工批准后，才直接计算 2024-01-01 至 2026-06-30 的全部有效交易日，不另设重负载日、2—5 日 canary、按月 discovery 或留出 confirmation 日期；
4. 全时间样本按 2024、2025、2026H1 分栏检查持续性，但不据此回头修改已经冻结的结构参数；
5. 收益评价使用另行冻结的日期切分，本预查不读取收益，也不占用或改变其标签合同。

C1、C3、C7.1 先合并执行单日性能门，达标后停止并等待人工批准，再扩到 2024-01-01 至 2026-06-30 全时间样本。C2/C4/C5/C6/C7 共享规范化 lifecycle/event-prestate artifact；进入 P1 后也先过同口径单日性能门并等待人工批准，再计算对应全时间样本，避免每个候选重复重建盘口。

### 6.1 单日性能预检

P0 在扩大到全时间样本前，必须通过固定交易日的冷启动端到端性能门。首版 benchmark 日固定为 `2026-04-01`；若该日缺少任一 P0 必需数据，必须在读因子结果和运行时间之前另发 registry 版本更换日期，不得根据速度挑日。

单日任务的硬门为：

```text
cold_end_to_end_wall_seconds <= 60.0
```

这 60 秒覆盖 C1.1/C1.3/C1.4、C3.2/C3.3 和 C7.1 的完整 P0 包，不是每个候选各有 60 秒。计时从首次 L2 查询之前开始，到质量检查、候选统计量、完整 research null、机器表、HTML、`PRESCREEN_RESULT.json` 和证据哈希全部写完并通过校验为止。Notebook 不进入正式任务，但绘图和报告渲染必须计入端到端总时间。

正式 benchmark 必须同时满足：

- 使用新的空输出根目录，禁止 resume，禁止复用同一运行产生的预查中间件；
- 固定 git revision、registry/config hash、交易日、universe、09:30—09:35 窗口、L2 数据版本、null 类型、随机种子和 replicate 数；
- 固定 CPU quota、内存 quota、worker 数和单 worker 内部线程数；
- 候选、null、数值精度、输出 schema 和校验工作量与正式预查一致，不得通过减工作量过门；
- 正确性、覆盖、查询次数、内存和产物完整性先通过，再判断 60 秒门；
- 两次独立 cold run 均不超过 60 秒，且端到端时间差不超过 5%；超过 5% 时追加第三次，使用中位数做诊断，但三次中只要有一次超过 60 秒，就不启动全时间任务。

性能迭代保留两种模式：

| 模式 | 计时范围 | 用途 | 能否证明 60 秒达标 |
| --- | --- | --- | --- |
| `compute_profile` | 冻结的单日物化输入；只测共享中间件、候选统计量和 null | 快速定位计算热点 | 否 |
| `cold_e2e` | 从 L2 查询到结果校验和证据哈希 | 单日正式性能门 | 是 |

null 另分 `dev_profile` 和 `research_gate`。`dev_profile` 可以使用较少但固定的 replicate，只用于优化代码；`research_gate` 使用 registry 预注册的完整 replicate。只有 `cold_e2e + research_gate` 可以进入 60 秒验收。

每次运行至少记录以下阶段：

1. `l2_query_extract`：order/trade/cancel 查询与抽取；
2. `parse_normalize`：解析、排序和字段规范化；
3. `shared_lifecycle_prestate`：共享 lifecycle/event-prestate；
4. `c1_order_fingerprint`：C1.1/C1.3/C1.4；
5. `c3_cross_stock_scan`：C3.2/C3.3；
6. `c7_execution_geometry`：C7.1；
7. `research_nulls`：完整 null/重配对；
8. `write_render_validate_hash`：机器表、HTML、校验和证据哈希。

除各阶段 wall time 外，还要记录 CPU seconds、平均 CPU 利用率、peak RSS、memory events/PSI、读写字节、三张 L2 表的查询次数和行数、stock-days、候选列数、null replicate 数，以及 rows/second、stock-days/hour、factor columns/second、null replicates/second。C1、C3、C7.1 分别记录相对共享路径的增量时间，避免合并总时间掩盖某一条慢路径。

单日超过 60 秒时，候选的机制判断保持 `not_run` 或已有研究状态，只把任务标为 `performance_blocked`。根据阶段计时修改最大瓶颈，通过本地测试和正确性回归后提交、推送、部署新的精确 revision，再跑 fresh cold benchmark。这个循环持续到两次独立 cold run 均不超过 60 秒；不得放宽时限、缩短计时边界、减少正式工作量，也不得把性能失败改写成 `stop`。

单日达标后必须把任务状态写为 `awaiting_human_approval` 并立即停止，汇报单日业务结果、正确性证据、两次 cold run 的实测性能、资源峰值、revision 和全部产物路径。在获得用户明确批准之前，不得创建或启动 2024-01-01 至 2026-06-30 全时间任务的 launcher，也不得提前占用 `heavy_task` lock。

人工批准且未要求修改代码或配置后，才使用通过审核的同一业务 revision 直接运行 2024-01-01 至 2026-06-30 全部有效交易日，不另设重负载日或 2—5 日 canary。若人工审核要求修改代码、数据口径、registry、null 或输出合同，修改后必须重新经过本地测试、精确 revision 部署和 60 秒单日性能门，再次停下等待审核。全时间性能只报告真实运行 wall time、CPU、RSS、完成 stock-days 和吞吐；60 秒单日结果不机械外推成全时间实测。

单日达标时，`single_day_benchmark.json` 至少写入：

```json
{
  "gate_status": "pass",
  "workflow_status": "awaiting_human_approval",
  "full_history_authorized": false
}
```

人工批准是外部审批动作，runner 不得自行把 `full_history_authorized` 改为 `true`。批准前，本任务的正常终态就是 `awaiting_human_approval`，不是未完成或失败。

### 6.2 本地修改与公司服务器执行合同

#### 固定位置

| 用途 | 路径 |
| --- | --- |
| 本地仓库 | `D:\MG\！Internship\26 Summer\❗思瑞投资\sirui-quant-research` |
| SSH | `sirui-server` |
| 服务器 checkout | `/home/wenjie/src/sirui-quant-research` |
| output root | `/home/wenjie/hdd-store/outputs/sirui` |
| scratch root | `/home/wenjie/hdd-store/scratch/sirui` |
| 正式结果入口 | `/home/wenjie/hdd-store/outputs/sirui/formal-results` |
| 历史源码归档 | `/home/wenjie/src/sirui-quant-research-archive-open3m-derived-20260806` |

所有代码修改、测试、commit 和 push 只在本地原仓库完成。可以创建额外本地 worktree；使用后必须合并进 `main` 并清除该 worktree。服务器 checkout 只用于 pull 和运行，不修改、不 commit、不 push。历史源码归档只用于审计，禁止修改，也禁止从中运行新任务。

不得自动 reset、clean、stash 或删除已有修改。`formal-results` 不直接存放计算结果；全时间任务成功后，只在其中创建指向实际 `RUN_ROOT` 易读结果的符号链接。

#### 本地记录、提交与推送

开始修改前记录：

```powershell
git -C 'D:\MG\！Internship\26 Summer\❗思瑞投资\sirui-quant-research' rev-parse HEAD
git -C 'D:\MG\！Internship\26 Summer\❗思瑞投资\sirui-quant-research' branch --show-current
git -C 'D:\MG\！Internship\26 Summer\❗思瑞投资\sirui-quant-research' status --short
```

保留输出，区分任务修改和原有无关修改。每轮代码调整均在本地完成测试，只提交本任务文件，push 到 `main` 后记录：

```powershell
$expectedRevision = git -C 'D:\MG\！Internship\26 Summer\❗思瑞投资\sirui-quant-research' rev-parse HEAD
$expectedRevision
```

服务器运行的业务 revision 必须等于这个 `EXPECTED_REVISION`。若使用额外 worktree，先将任务分支合并进本地 `main`、测试并 push，再清除 worktree；不得直接在未合并分支上启动正式服务器任务。

#### 服务器部署前检查

先执行：

```bash
cd /home/wenjie/src/sirui-quant-research
git ls-remote --exit-code origin refs/heads/main
git status --short
```

GitHub 认证失败或服务器 checkout 不 clean 时立即停止。不得用 `scp`、bundle、reset、手工复制文件或其他旁路部署方式绕过。

检查通过后部署：

```bash
git fetch --prune origin
git switch main
git pull --ff-only origin main
test "$(git rev-parse HEAD)" = "<EXPECTED_REVISION>"
test -z "$(git status --porcelain=v1)"
```

部署后检查是否已经有重任务：

```bash
pgrep -af 'run_guarded.py|run_formal_panel|<TASK_PATTERN>' || true
```

检测到冲突重任务时不抢 `heavy_task` lock，也不启动第二个同类任务；记录进程信息并停止本轮启动。

PowerShell 调用远程 Bash 时，包含 Bash `$变量`、`$!` 或 `$(...)` 的多行命令必须使用单引号 here-string：

```powershell
$remoteScript = @'
set -euo pipefail
cd /home/wenjie/src/sirui-quant-research
source scripts/server-env.sh
<COMMAND>
'@
$remoteScript | ssh sirui-server bash -s
```

不得把这类远程脚本放在 PowerShell 双引号字符串中。

#### 受控重任务与 launcher

单日 benchmark 和全时间任务都必须通过同一 guard 入口运行：

每个 `RUN_ROOT` 必须位于 `/home/wenjie/hdd-store/outputs/sirui` 下，每个 scratch 目录必须位于 `/home/wenjie/hdd-store/scratch/sirui` 下；不得把计算结果或 scratch 写进服务器 checkout。

```bash
python scripts/run_guarded.py \
  --name "<RUN_ID>" \
  --memory-max 100G \
  --manifest-out "<RUN_ROOT>/guard_manifest.json" \
  --log "<RUN_ROOT>/formal.log" \
  --lock-name heavy_task \
  --watchdog-timeout "<TIMEOUT>" \
  --watchdog-check-interval 30 \
  --watchdog-path "<PROGRESS_PATH>" \
  --watchdog-cpu-progress \
  -- <BUSINESS_COMMAND>
```

`--memory-max 100G` 保持不变。服务器 `memory.high` 为 120 GiB，需要为系统和其他服务至少预留 20 GiB。`TIMEOUT` 和 `PROGRESS_PATH` 必须在任务配置中明确给出，不使用未经记录的默认值。

launcher 保存到 `<RUN_ROOT>/launcher.sh`，不得只写入 `/tmp`。启动方式固定为：

```bash
nohup bash "<RUN_ROOT>/launcher.sh" \
  > "<RUN_ROOT>/launcher.log" 2>&1 < /dev/null &
printf '%s\n' "$!" > "<RUN_ROOT>/launcher.pid"
```

启动后立即返回 PID、`RUN_ROOT`、output、scratch、`launcher.log`、`formal.log`、guard manifest、result JSON 和运行 revision。

全时间任务成功后，使用未占用的新链接名登记结果，不覆盖已有入口：

```bash
FORMAL_LINK="/home/wenjie/hdd-store/outputs/sirui/formal-results/<RUN_ID>"
test ! -e "$FORMAL_LINK"
ln -s "<RUN_ROOT>" "$FORMAL_LINK"
test -L "$FORMAL_LINK"
```

#### 监控、失败恢复与完成验收

运行中每 30—50 秒使用短 SSH 检查 launcher PID、guard/business 子进程、CPU/RSS、`formal.log`、guard manifest 和真实进度路径。日志短暂无新增不等于失败；只有 watchdog triggered、OOM、非零退出或 CPU 与进度路径长期均无变化时才判失败。

任务失败后，先核对已完成结果的 revision、日期、universe、资源配置、schema、registry/config hash 和业务完整性。满足当前任务 resume 合同的部分必须复用，并在新 manifest 中记录来源；合同不一致或校验失败的部分不得复用。代码修改仍然只在本地完成，形成新的 commit 和 `EXPECTED_REVISION` 后重新部署。

完成后按实际任务合同检查 result JSON、guard exit code、OOM、资源峰值、输出文件、scratch orphan 和业务正确性。多模式任务必须使用相同 revision、日期、universe 和资源配置分别运行，保存 comparison JSON；观察性比较不得写成因果 A/B。

证据哈希保存为文件，只加入实际存在且属于本次合同的文件：

```bash
EVIDENCE_FILES=(
  "<RUN_ROOT>/launcher.sh"
  "<RUN_ROOT>/guard_manifest.json"
  "<RESULT_JSON>"
  # 多模式任务再加入 <COMPARISON_JSON>
  # 确实存在时再加入 evidence.tar.gz
)

mkdir -p "<RUN_ROOT>/evidence"
for f in "${EVIDENCE_FILES[@]}"; do test -f "$f"; done
sha256sum "${EVIDENCE_FILES[@]}" > "<RUN_ROOT>/evidence/SHA256SUMS"
sha256sum --check "<RUN_ROOT>/evidence/SHA256SUMS"
```

SHA-256 只证明文件未被改动，不替代业务正确性验证。不得无条件写死 `single_day_benchmark_evidence.tar.gz`。

最后必须确认：

- launcher 和重任务均已退出；
- 服务器 checkout clean 且仍为业务 revision；
- 本地任务改动已 commit、push；
- 本地原有无关修改保持不变；
- output、scratch 比较结果、launcher、guard、result JSON 和 `SHA256SUMS` 均保留。

最终汇报必须分开列出：

1. 业务运行 revision；
2. 当前服务器 HEAD；
3. 当前本地 HEAD；
4. 正确性证据；
5. 实测性能；
6. 未执行或证据不足项；
7. 机械外推；
8. 未经人工批准的默认值；
9. 所有结果和证据路径。

## 7. 统一通过与停止规则

候选进入正式 scorer 设计，需要同时满足：

- actual 在冻结的约束 null 下出现稳定超额，不能只靠大样本得到极小 p-value；
- 2024、2025、2026H1 至少两个时期方向一致，第三个时期若反转必须能由制度或覆盖变化解释；
- 排除最直接的制度、时间戳、channel、价格、活动度和盘口混淆后仍存在；
- 覆盖率足以形成股票横截面，且不是少数股票贡献全部超额；
- 对拟登记的正式候选，证据能够落回实际订单；不能落回订单的只保留诊断定位；
- 结构参数能在不看收益的情况下冻结。

任一项满足以下条件就停止或降级：

- 只有 raw 图有尖峰，actual/null 无差异；
- 只对最宽松的 null 显著，保留局部强度或制度结构后消失；
- 图形由一个日期、一个 channel、一个板块、一个热门数量或极少数股票驱动；
- 多尺度/多阈值搜索未在 null 中复现；
- 低覆盖样本产生极端统计量；
- 只能给股票日打分，却无法说明哪些订单贡献了正式分子。

预查只决定 `advance/revise_null/diagnostic_only/stop/not_run`，不设置任何基于 IC 或收益方向的通过条件。

## 8. 输出合同

每次运行根目录至少包含：

```text
RUN_ROOT/
  launcher.sh
  run_manifest.json
  quality.json
  candidate_summary.parquet
  shape_bins.parquet
  null_summary.parquet
  daily_persistence.parquet
  top_modes.parquet
  PRESCREEN_RESULT.json
  mechanism_prescreen.html
  performance/
    single_day_benchmark.json
    stage_metrics.parquet
  evidence/SHA256SUMS
```

`PRESCREEN_RESULT.json` 对每个候选保存：

```json
{
  "candidate_id": "C7.1",
  "status": "advance",
  "data_path": "lifecycle_book",
  "raw_structure_observed": true,
  "null_excess_observed": true,
  "cross_period_stable": true,
  "order_attributable": true,
  "coverage": null,
  "main_confound_checks": [],
  "artifacts": []
}
```

预查产物不得写入正式因子 block、正式 registry 或正式 evaluation panel，也不得把实体结果直接写进 `formal-results`。全时间预查成功后，`formal-results` 只创建指向实际 `RUN_ROOT` 易读结果的符号链接。只有人工确认 `advance` 后，才另写正式因子预注册和实现计划。

## 9. 实施任务

### Task 1: 冻结预查 registry 与无标签门禁

**Files:**

- Create: `PLAN/factor_preregister_intraday_open5m_new_factor_prescreen_v1.yaml`
- Create: `因子/algobench/src/algobench/new_factor_prescreen_registry.py`
- Create: `因子/algobench/tests/test_new_factor_prescreen_registry.py`

**Steps:**

1. 写失败测试，断言 registry 只包含 C1–C7 诊断、固定日期清单、候选筛选、null、尺度和图表坐标。
2. 写失败测试，拒绝 `forward_return_id`、IC、Rank IC、收益阈值、正式 factor column 和自动修改正式 registry 的配置。
3. 实现 typed registry loader 和 canonical hash。
4. 运行 `pytest 因子/algobench/tests/test_new_factor_prescreen_registry.py -q`，预期全部通过。
5. 人工核对四个 proposal 修正已经体现在 registry，而不是只写在报告里。

### Task 2: 建立统一充分统计量和结果 schema

**Files:**

- Create: `因子/algobench/src/algobench/new_factor_prescreen.py`
- Create: `因子/algobench/tests/test_new_factor_prescreen.py`

**Steps:**

1. 为 raw bins、null envelope、daily persistence、top modes、coverage 和 decision enum 写 schema 测试。
2. 用小型已知答案样本验证每个有限 observation 恰好进入一个原生格或类别。
3. 验证 null replicate 经过与 actual 相同的候选筛选和最大值搜索。
4. 实现 `advance/revise_null/diagnostic_only/stop/not_run`，不实现收益逻辑。
5. 运行测试并检查确定性 seed、列顺序和 JSON canonicalization。

### Task 3: 实现 P0 订单字段预查 C1.1/C1.3/C1.4

**Files:**

- Modify: `因子/algobench/src/algobench/new_factor_prescreen.py`
- Modify: `因子/algobench/tests/test_new_factor_prescreen.py`
- Reference only: `因子/algobench/src/algobench/formal_lifecycle.py`

**Steps:**

1. 为 qty-price 置换写已知答案测试，明确 `share_grid_mass` 不变、`notional_grid_mass` 可变。
2. 为四格构成、整除谱、高/低熵、远价订单资格和末位分布写边界测试。
3. 实现 occupancy null 和 matched-stock-day 所需充分统计量；暂不实现 C1.2 正式决策。
4. 验证板块、方向、价格层和订单类型分层数量守恒。
5. 在本地合成数据运行，不得写任何预测结论。

### Task 4: 实现 P0 单日市场扫描 C3.2/C3.3

**Files:**

- Create: `因子/algobench/src/algobench/cross_stock_prescreen.py`
- Create: `因子/algobench/tests/test_cross_stock_prescreen.py`

**Steps:**

1. 构造两个 channel、多个股票、重复 `seq` 邻域和热门整数量的合成流。
2. 验证跨 channel 不比较 `seq`，同股票邻居不计入跨股票簇。
3. 实现全窗口置换、局部时间块置换和独立股票循环平移。
4. 验证 C3.3 可以单列热门整数量贡献，避免 100 股主导总结果。
5. 输出 1 日 gate 所需的 actual/null、coverage 和 top quantities。

### Task 5: 实现 P0 C7.1 精确吃档预查

**Files:**

- Create: `因子/algobench/src/algobench/execution_geometry_prescreen.py`
- Create: `因子/algobench/tests/test_execution_geometry_prescreen.py`
- Reference only: `因子/algobench/src/algobench/event_prestate.py`
- Reference only: `因子/algobench/src/algobench/formal_lifecycle.py`

**Steps:**

1. 构造“恰好耗尽最优档”“被最优档挡住”“穿透下一档”“盘口不可观测”四类已知答案。
2. 验证只使用提交前深度，并把多条成交回报归回一张主动订单。
3. 实现 ratio 原生分箱、1.00 邻域放大和局部重配对 null。
4. 输出耗尽、穿透、不可判定和方向覆盖率。
5. 确认一张订单无论有多少成交消息都只贡献一个候选观察。

### Task 6: 生成统一报告

**Files:**

- Create: `scripts/render_open5m_new_factor_prescreen_report.py`
- Create: `因子/algobench/tests/test_render_open5m_new_factor_prescreen_report.py`

**Steps:**

1. 用合成结果写失败测试，锁定 Page A–F、共享横坐标、99% null envelope 和质量表。
2. 实现原生形状、actual/null、逐日热力图、跨期分层和 top modes 页面。
3. 页面明确标注 `NO FORWARD-RETURN LABELS USED`。
4. 验证所有页面数据可以回指机器表，图中数字与 JSON/Parquet 守恒。
5. 禁止渲染器根据图形自动写“算法单已识别”或“因子有效”。

### Task 7: 运行 P0 单日性能门和全时间样本

**Files:**

- Create: `因子/algobench/configs/intraday_open5m_new_factor_prescreen_single_day_performance_v1.yaml`
- Create: `scripts/run_open5m_new_factor_prescreen.py`
- Create: `scripts/run_open5m_new_factor_prescreen_server_task.sh`
- Create: `scripts/build_open5m_new_factor_prescreen_performance_result.py`
- Create: `因子/algobench/tests/test_open5m_new_factor_prescreen_server_task.py`
- Create: `因子/algobench/tests/test_open5m_new_factor_prescreen_performance_contract.py`

**Steps:**

1. 写失败测试，断言性能配置固定 `2026-04-01`、`cold_end_to_end_wall_seconds: 60.0`、fresh output root、禁止 resume、完整阶段清单和 `research_gate` null。
2. 写失败测试，断言少阶段、少候选、少 replicate、复用输出、中间件缓存、任一正确性失败、任一 cold run 超过 60 秒或运行差超过 5% 时，性能结果 fail closed；断言单日达标后状态为 `awaiting_human_approval`，没有人工批准时拒绝创建或启动全时间 launcher。
3. 在 runner 中使用 monotonic clock 记录八个阶段的 wall/CPU/RSS/I/O/吞吐和 L2 查询计数；result builder 同时检查正确性、资源和时间门。
4. 运行 `pytest 因子/algobench/tests/test_open5m_new_factor_prescreen_server_task.py 因子/algobench/tests/test_open5m_new_factor_prescreen_performance_contract.py -q`；Expected: PASS。
5. 在本地记录 HEAD、branch 和 `git status --short`，保留原有无关修改；只提交并 push 本任务文件，记录精确 `EXPECTED_REVISION`。
6. 按 6.2 的服务器前置检查和 ff-only 部署流程，将服务器 checkout 部署到 `EXPECTED_REVISION`；GitHub 认证失败、checkout 不 clean 或存在冲突重任务时停止。
7. 用 guard 和保存在 `RUN_ROOT` 的 launcher 跑 `compute_profile`，建立分阶段基线；该结果只用于找热点，不作为性能验收。
8. 对 `2026-04-01` 使用两个独立空输出目录，通过 guard 执行 `cold_e2e + research_gate`；两次都不超过 60 秒且差异不超过 5% 后，写出 `single_day_benchmark.json` 和 `stage_metrics.parquet`，将 workflow 状态设为 `awaiting_human_approval`。
9. 任一次超过 60 秒时，不进入全时间计算。根据 stage metrics 修改最慢代码路径，在本地测试、commit、push，部署新的 `EXPECTED_REVISION` 并重复第 6—8 步，直到性能门通过；不得降低正式工作量或放宽门槛。
10. 单日性能和正确性通过后立即停止，确认 launcher、guard 和业务进程均已退出；汇报单日结果、正确性证据、两次 cold run、资源峰值、业务/服务器/本地 revision 和全部路径，等待人工审核。此时不得准备或启动全时间 launcher。
11. 只有收到用户明确批准，且审核没有要求修改代码或配置时，才使用同一业务 revision、registry、universe、资源配置和 guard，直接运行 2024-01-01 至 2026-06-30 的全部有效交易日；不另跑重负载日或 2—5 日 canary。审核要求任何修改时，回到第 4—10 步重新测试、部署、跑单日门并等待审核。
12. 全时间任务失败时，按 resume 合同核验并复用合格的已完成部分；不一致或损坏的部分重新计算，不删除已有证据和比较结果。
13. 生成 `PRESCREEN_RESULT.json` 和 HTML；人工填写最终 decision，不让程序依据 p-value 自动晋级，也不得在同一运行里顺手计算 IC。
14. 在 `formal-results` 只创建易读符号链接，完成 SHA-256 文件校验和服务器/local revision、checkout clean、orphan、guard、业务正确性验收。
15. 按 6.2 的九项口径汇报 revision、证据、实测性能、未执行项、机械外推、默认值和全部路径。

### Task 8: 按 P0 结果实施 P1

**Files:**

- Create: `PLAN/factor_preregister_intraday_open5m_new_factor_prescreen_v2.yaml`
- Modify: `因子/algobench/src/algobench/new_factor_prescreen.py`
- Modify: `因子/algobench/tests/test_new_factor_prescreen.py`
- Modify: `因子/algobench/src/algobench/cross_stock_prescreen.py`
- Modify: `因子/algobench/src/algobench/execution_geometry_prescreen.py`

**Steps:**

1. 只有 P0 结果支持相应路线时，另建 v2 registry 登记 C2、C3.1、C4、C6、C7.3；P0 已运行的 v1 保持不可变。
2. 为 NHPP、多尺度最大值、风险集暴露、局部盘口平移和 competing risk 分别写已知答案测试。
3. 复用一次 lifecycle/event-prestate 构建，不为每个候选重复扫描原始数据。
4. 使用同一 Page A–F 报告合同，不新造一套判断语言。
5. P1 通过后再讨论正式订单级 scorer；C5 和 C7.2 仍留在 P2。

### Task 9: 形成正式候选清单

**Files:**

- Create: `reports/2026-09/YYYY-MM-DD-新因子机制预查结果.md`

**Steps:**

1. 逐候选记录 `advance/revise_null/diagnostic_only/stop/not_run`。
2. 对 `advance` 候选写清可观察单元、订单归属、分子、公共分母、不可判定和结构参数。
3. 对停止候选只记录最终识别结论和证据，不保留被否定的实现草案。
4. 分开列出机制存在性和收益预测验证，未跑收益时明确写未评价。
5. 另起正式因子实现计划；本计划到这里结束。

## 10. 推荐执行顺序

建议先完成一个很小的 P0 包：

```text
C1.1/C1.3/C1.4
        +
C3.2/C3.3 单日门
        +
C7.1 ratio 尖峰
```

这组候选能用较少工程量覆盖四种互相不同的算法行为证据。P0 没有任何机制通过时，先检查数据口径和 proposal 假说，不应直接投入 C5/C6 这类更重的诊断。P0 有稳定结构后，再复用同一套预查框架扩到 C2、C3.1、C4、C6、C7.3。

正式收益评价仍按项目现有 IC、Rank IC、10/40 组日期等权和风格控制合同执行，但它属于后续任务，不进入这份预查计划。

# L3 订单上下文因子逐项审计（x01–x28 / f58–f85）

## 1. 结论先行

当前 L3 不是 28 个新的“算法单行为代理”，而是同一个订单级算法证据并集强度与 28 个上下文或结果变量的交互。设订单 $i$ 的四类机制证据分别为 $L_i,P_i,C_i,R_i$，正式实现先在每类内部取 scorer 最大值，再跨四类取最大值得到

\[
A_i=\max(L_i,P_i,C_i,R_i),
\]

随后构造 $A_i x_{ki}$，最后按全体有效去重新订单数 $N$ 做 total、buy、sell、net、absnet 五种投影。源码明确把 L3 注册为 `order_context_interaction`，其 `source_scorer` 是 `algo_union`；实现也直接计算 `mechanisms.union[:, None] * order_contexts.values`。因此，$x_k$ 只能回答“算法证据较强的订单处于什么环境或出现了什么结果”，不能单独证明订单更像算法单。证据：`因子/algobench/src/algobench/formal_proxy_bank.py:161-185,217-224`；`因子/algobench/src/algobench/formal_preregister_loader.py:221-233`。

本轮审计的最终判断如下。

1. **可以保留但必须改造的提交前上下文**：x01、x02、x04/x05、x06、x07/x08、x09–x15、x19–x28。主要改造不是“换个名字”而是拆开覆盖率、订单自身规模、市场状态和事件活跃度，并减少确定性冗余。
2. **必须移出 L3 提交时上下文的变量**：x16、x17、x18。它们分别复用 `f24_depth_c`、`f25_sweep_c`、`f23_instfill_c`，而三个 scorer 都使用提交后的成交事件。它们可在 09:35 截止后作为“生命周期结果交互”研究，但不能再解释为提交时上下文；若用于提交时在线判断，则构成时点穿越。
3. **已确认的实现缺陷**：x06 对 `U` 类订单的 marketability 使用同侧 BBO 替代价，但 near-touch 仍读取原始 `submit_price_tick`。仓库测试显示 `U` 类原始价格可以为 0；于是本应位于同侧最优价的 `U` 单被系统性记为“不近触价”。
4. **最严重的统计契约缺陷**：每个上下文都有独立 `coverage`，但聚合完全不用它。不可判定值先被写成 0，再进入全订单公共分母。于是“真实上下文为 0”和“数据缺失/历史不足/不适用”不可区分，因子同时承载算法关注度、上下文强度和数据覆盖率。
5. **列数远大于独立信息量**：每个上下文的五个投影满足 `total=buy+sell`、`net=buy-sell`、`absnet=abs(net)`。在线性模型中 total、buy、sell、net 存在精确线性关系，absnet 也是确定性派生值；28 个上下文生成 140 列并不等于 140 个独立假设。证据：`因子/algobench/src/algobench/formal_aggregation.py:465-526`；注册表列数见 `PLAN/factor_preregister_intraday_open5m_count_proxy_v2.yaml:169-176`。
6. **x27/x28 不是两个独立厚度因子**：有效时它们满足

   \[
   x27_i+x28_i=\frac{Q^{same}_i+Q^{opp}_i}{Q^{same}_i+Q^{opp}_i+\varepsilon}
   =1-\frac{\varepsilon}{Q^{same}_i+Q^{opp}_i+\varepsilon},
   \]

   所以数学上因 `EPSILON` 并非严格等于 1，但在正常数量尺度上近似到机器精度。相应交互在 order、total、buy、sell、net 层近似还原 $A_i$ 或其投影；**absnet 层不成立**，因为 $|n_{27}|+|n_{28}|\neq|n_{27}+n_{28}|$ 一般不成立。

建议不要直接在现有 140 列上继续做无约束筛选。应先修复 x06，移层 x16–x18，建立“值 + 可判定掩码 + 覆盖率”契约，再把五投影缩减为一组无冗余基底。之后再用冻结样本外协议比较旧版与改造版。

## 2. 审计口径与时点边界

### 2.1 三类对象必须分开

本报告使用以下三层语义。

- **算法证据 $A_i$**：由已注册算法单行为代理的 scorer 组成。当前代码对 L/P/C/R 四族分别取最大值，再取四族最大值；它是 $[0,1]$ 强度，不是算法账户概率。`因子/algobench/src/algobench/formal_proxy_bank.py:23-90,161-185`
- **提交前或历史上下文 $x_i^{pre}$**：订单提交前盘口、队列、历史 OFI、历史成交流、历史微价格等。它描述算法证据出现的环境，不增加一条独立算法行为证据。
- **提交后结果 $y_i^{outcome}$**：订单后续成交速度、成交深度、跨价位扫单等。它可以用于窗口结束后的行为刻画，但必须标为 outcome interaction，并服从统一可观测时长和右删失规则。

预注册把因子窗口定为 09:30–09:35，并把预测标签放在 09:35 之后；上下文构建器也拒绝任何 09:35:00 及之后的输入。因此 x01–x15、x19–x28 的因果 pre-state/历史读取没有发现跨越 09:35 标签窗口的证据。证据：`PLAN/factor_preregister_intraday_open5m_count_proxy_v2.yaml:6-14`；`因子/algobench/src/algobench/formal_contexts.py:980-994`；`因子/algobench/tests/test_formal_contexts.py:158-169`。

这并不等于 x16–x18 是“提交时可得”。它们虽然可在 09:35 统一截止后计算，但读取了每张订单提交后的成交路径；对订单提交时决策而言是未来信息，对 09:35 后股票收益预测而言则不是标签泄漏，而是**层级错置、后处理变量和右删失问题**。

### 2.2 当前聚合量究竟是什么

对上下文 $k$，当前 buy/sell 原始基底为

\[
F^{buy}_k=\frac{1}{N}\sum_i \mathbf 1(side_i=B)A_i x_{ki},\qquad
F^{sell}_k=\frac{1}{N}\sum_i \mathbf 1(side_i=S)A_i x_{ki}.
\]

这里 $N$ 始终是全窗口有效去重新订单数，不是买单数、卖单数，也不是该上下文可判定订单数。源码注释明确要求 missing context 在进入 reducer 前变为 0。`因子/algobench/src/algobench/formal_aggregation.py:465-499,512-533`

所以一个 L3 值同时随以下四项变化：

1. 算法证据总体水平 $A_i$；
2. 上下文水平 $x_{ki}$；
3. 买卖单占全体订单的构成；
4. 上下文可判定覆盖率。

它不是“算法订单中的平均上下文”，也不是“控制算法关注度后的边际上下文效应”。例如 buy 列上升，可能只是买单占比上升，并非买侧算法订单更偏好该上下文。

建议同时产出并区分：

\[
U=\frac{\sum_i A_i}{N},\quad
C_k=\frac{\sum_i m_{ki}}{N},\quad
\mu^A_k=\frac{\sum_i A_i m_{ki}x_{ki}}{\sum_i A_i m_{ki}},
\]

其中 $m_{ki}$ 是可判定掩码。若要研究“算法证据是否偏向某上下文”，应进一步使用预先冻结的市场基准 $b_k$ 构造中心化交互

\[
I_k=\frac{1}{N}\sum_i A_i m_{ki}(x_{ki}-b_k),
\]

并把 $U,C_k,b_k$ 作为独立控制。这样才不会把“算法关注度高”“市场本身处于某状态”和“数据覆盖好”压成一个数。

更直接地，令市场可判定样本的上下文均值为

\[
\mu^M_k=\frac{\sum_i m_{ki}x_{ki}}{\sum_i m_{ki}},
\qquad
Lift_k=\mu^A_k-\mu^M_k,
\]

则当前联合暴露可写成

\[
\frac{1}{N}\sum_i A_i m_{ki}x_{ki}
=\underbrace{\frac{\sum_i A_i m_{ki}}{N}}_{\text{算法主效应与覆盖选择}}
\times
\underbrace{\mu^M_k}_{\text{市场上下文基线}}
+\underbrace{\frac{\sum_i A_i m_{ki}}{N}Lift_k}_{\text{算法证据的上下文选择效应}}.
\]

当前因子只给出等式左边，无法判断预测信息来自哪一项。改造版应至少同时给出 union 主效应、coverage、市场基线、`weighted_lift` 或等价 centered interaction。五投影也不应被当作五个自由度：给定 buy 和 sell，另外三列全部确定。

## 3. 跨因子的共同问题

### 3.1 缺失值被系统性伪装成中性值

上下文矩阵一开始把 `values` 初始化为 0、把 `coverage` 初始化为 false；最终遥测确实记录每列覆盖率，但代理库只乘 `values`，不读取 `coverage`。`因子/algobench/src/algobench/formal_contexts.py:185-193,406-420`；`因子/algobench/src/algobench/formal_proxy_bank.py:217-224`

这会产生以下不可区分状态：

- x01：盘口缺失与真实 1-tick 价差都为 0；
- x02：市价单/无法定价与确实没有在前量都为 0；
- x04/x05：盘口缺失与平衡盘口都为 0；
- x07/x08：没有事件映射与报价刚变动都为 0；
- x09–x14、x19–x24：开盘初历史不足与真实无方向/无波动都为 0；
- x16–x18：诊断 scorer 不可观测与真实结果强度为 0 都为 0；
- x27/x28：BBO 深度不可用与真实份额为 0 都为 0。

另一个高风险情形是**单边盘口被当成极端而完整的双边状态**。底层 pre-state 只有在买卖最优价都存在且 BBO 总深度为正时才令 `pre_state_complete_pre=true`，但即使缺一侧，仍会把缺侧最优量/Top-N 深度写成 0，并在另一侧有深度时给出有限的 $\pm1$ imbalance。`因子/algobench/src/algobench/event_prestate.py:842-871`。x03 只要求对手 Top-N 深度有限且非负，x04/x05 只要求 imbalance 有限，x27/x28 只要求两侧最优量之和为正，三处都没有要求完整双边盘口。`因子/algobench/src/algobench/formal_contexts.py:218-236,393-404`。结果是数据缺侧可以分别伪装成“对手盘极薄”“盘口极端顺/逆向”和“最优档份额为 0/1”。这三组因子必须增加双边完整性门；若业务上确实要研究单边盘口，则应另设明确的 `one_sided_book` 状态，不可混入连续强度。

其后果不是单纯“向零收缩”。若覆盖率与股票流动性、开盘事件密度、订单类型或年份相关，Rank IC 会捕捉数据生成机制；训练集和留出集的行情活跃度变化还会造成系数漂移。

修正契约应是：保留 `NaN/mask` 到聚合层；主结果至少同时报告公共分母联合暴露、可判定样本条件均值和 coverage；把 coverage 设为正式质量列；对“历史不足”“字段缺失”“不适用”使用不同 reason code，而不是一个 false。

### 3.2 五投影包含确定性冗余

代码先以同一个 (N) 求 buy、sell，再派生 total、net、absnet。`因子/algobench/src/algobench/formal_aggregation.py:512-533`

- 线性模型同时放入 total、buy、sell、net 会出现秩亏；正则化会在等价列之间任意分摊系数。
- 树模型虽不要求满秩，也会在高度替代的列之间不稳定选特征。
- 单因子筛选把同一个经济命题计算五遍，扩大多重检验负担。
- absnet 是股票日净值的绝对值，不是订单级 (|A_i x_i|) 的均值，不能解释为“无方向强度”。

建议预注册只保留 `buy/sell` 或 `total/net` 之一作为建模基底；absnet 如有明确非方向性假设可单列，但不得与“绝对活动”混称。其余投影作为展示派生值，不进入同一候选池。

### 3.3 事件数窗口把活跃度混入经济时间

x09–x14、x19–x24 使用最近 8 或 32 个市场事件。对活跃股票，8 个事件可能只覆盖极短墙钟时间；对冷清股票则可能跨越很久。于是相同列在横截面上不是相同经济时域，且同一股票在开盘不同阶段也改变含义。

此外，早于第 8/32 个事件的订单直接 coverage=false、value=0；公共分母又把它们当中性。实现证据：`因子/algobench/src/algobench/formal_contexts.py:281-323,337-378`。

建议把“事件尺度”和“墙钟尺度”作为两种明确的预注册版本：

- 墙钟版使用只读历史核，例如 250ms、1s、3s；
- 事件版同时输出对应窗口实际 elapsed milliseconds、事件到达率或有效事件数；
- 多尺度不要简单并列 8/32 两个嵌套原值，可用短尺度、长减短增量，或冻结后正交化基底；
- 所有版本必须要求最小有效历史并显式输出 warm-up coverage。

### 3.4 上下文对与正负分解没有被当作一个联合假设

x04/x05、x09/x10、x11/x12、x13/x14、x19/x20、x21/x22 都是同一有符号量的正负部分。单独筛其中一列会让结果依赖样本偶然方向，也使“顺向有效、反向无效”与“只是一侧覆盖不同”混淆。

建议每一对按一个 family 预注册：先检验联合增量，再检验符号不对称；若模型支持 signed input，直接保留原有符号量和绝对强度两个正交含义，避免两列正部重复构造。

## 4. x01–x28 逐项审计

### 4.1 x01 / f58 `spread_wide`

**精确定义。** 令提交前价差折算成 tick 数 (S_i>0)，当前值为

\[
x01_i=\frac{\max(S_i-1,0)}{\max(S_i,1)}.
\]

一档价差为 0，二档为 0.5，价差越宽越接近 1。`因子/algobench/src/algobench/formal_contexts.py:201-209`

**问题与偏差。** 该变换本身有界、单调，适合作为“超过最小 tick 的宽度”，但它不是交易成本的完整度量：相同 tick 数在不同价格水平的基点成本不同；饱和变换压缩极宽价差；缺失盘口与一档价差同为 0。与 (A_i) 相乘后，高值可能只是算法证据集中在低流动性股票，而非算法行为本身更强。

**建议：保留并改造。** 保留为结构化 tick-width 状态，同时增加 `spread_bps` 或相对中价价差的冻结变换；把 coverage 单列；以市场全订单 spread 基准做中心化交互，验证其在控制股票流动性后是否仍有增量。

### 4.2 x02 / f59 `queue_crowded`

**精确定义。** $x02_i=Q^{ahead}_i/(Q^{ahead}_i+q_i+\varepsilon)$。其中 `qty_ahead_pre` 不只包含同价位 FIFO 在前量，还包含同侧所有更优价格数量；更优价量按买侧高价优先、卖侧低价优先累计。`因子/algobench/src/algobench/formal_contexts.py:211-216`；`因子/algobench/src/algobench/event_prestate.py:303-334,373-380`

**问题与偏差。** 名称“queue crowded”容易让人误以为是同价位排队拥挤度；实际上它同时编码价格优先级和同价 FIFO。分母含本单量，导致在相同在前量下，大订单反而显得“不拥挤”。此外，重建 FIFO 对逐笔丢失、撮合/撤单映射错误和不可见队列敏感，误差会非线性进入比率。市场单没有该概念却被缺失转 0。

**建议：改造。** 拆成 `better_price_qty_ratio`、`same_level_ahead_ratio` 和 `own_size_vs_level_depth`；仅对可排队订单定义；为 FIFO 完整性设置质量门和 coverage；如果研究成交概率，可保留 ahead/(ahead+own) 但应改名为“相对排队障碍”，不把它解释成纯盘口状态。

### 4.3 x03 / f60 `opponent_thin`

**精确定义。** $x03_i=q_i/(q_i+D^{opp,TopN}_i+\varepsilon)$，默认盘口 Top-N 为五档。`因子/algobench/src/algobench/formal_contexts.py:218-228`；`因子/algobench/src/algobench/event_prestate.py:419-438`

**问题与偏差。** 该值同时因“本单大”和“对手盘薄”而上升，不能识别究竟是哪一个机制。它更接近潜在吃深度压力，而不是纯粹 opponent thin。订单规模又可能已经进入其他算法行为 scorer，和 (A_i) 相乘后产生机械的规模强化。固定五档还会在价格档位缺失、涨跌停或盘口跨度变化时改变含义。

当前有效性条件允许 `opponent_depth=0`，却不要求 `pre_state_complete_pre=true`。因此缺失一侧盘口时，x03 会接近 1，和真实的零对手深度无法区分；这会把行情恢复失败错误解释成最强流动性薄弱。

**建议：重命名并拆层。** 纯市场状态使用对手盘深度相对该股票训练期同时间段基准的反向分位数；订单—深度比保留为 `size_vs_opponent_depth`，放入执行意图或流动性获取交互层。两者必须分别控制 Top-N 有效档数和盘口跨度。

### 4.4 x04 / f61 `book_align` 与 x05 / f62 `book_oppose`

**精确定义。** 盘口不平衡为 Top-N 买卖深度差占总深度；实现先乘订单方向 (s_i\in\{+1,-1\})，再取正负部分：

\[
x04_i=(s_i I_i)^+,qquad x05_i=(-s_i I_i)^+.
\]

`因子/algobench/src/algobench/formal_contexts.py:230-236`；底层 imbalance 定义见 `因子/algobench/src/algobench/event_prestate.py:842-869`。

**问题与偏差。** 两列是同一 signed quantity 的无损正负分解：(x04-x05=s_iI_i)，(x04+x05=|I_i|)。分别筛选会把一个联合命题拆成两个多重检验。Top-N 深度不平衡还受有效档数、绝对深度和盘口恢复质量影响。再做 buy/sell/net 投影后，订单方向已经在上下文中使用一次，又在投影中使用一次，解释很容易重复。

此外，底层在仅一侧有 Top-N 深度时仍可计算 (I_i=\pm1)，而 x04/x05 没有检查双边盘口完整性。数据缺侧会被错误映射成最强 align 或 oppose。

**建议：成对改造。** 优先保留 `side_signed_imbalance` 与 `abs_imbalance`；若下游强制 ([0,1])，保留正负分解但作为一个 family 联合检验。增加总深度与有效档数控制，不把 align 单独当作算法证据。

### 4.5 x06 / f63 `passive_neartouch`

**精确定义。** 代码先计算 soft marketability (M_i)，再用“原始提交价距离同侧 BBO 不超过一 tick”构造 near-touch，最终为 ((1-M_i)\times near\_touch_i)。`因子/algobench/src/algobench/formal_contexts.py:238-261,939-970`

**已确认缺陷。** `_marketability_vector` 对 `U` 类以 `same_best` 为有效价；但 `near_touch` 在 `formal_contexts.py:250-255` 仍检查原始 `price`。底层事件预状态明确定义 `U` 类有效档位价为同侧 BBO，测试同时证明 `U` 类原始 `price_tick` 可以为 0、`qty_ahead_pre` 却按同侧 BBO 正确计算。`因子/algobench/src/algobench/event_prestate.py:965-971`；`因子/algobench/tests/test_event_prestate.py:451-457`

因此 `U` 类往往满足 marketability 可判定、x06 coverage=true，却因原始 0 价与 BBO 相距很远而被写成 0。这不是普通缺失，而是按订单类型系统性误分类，会低估最优五档即时成交剩余转限价订单的近触价被动供给，并让股票间 `U` 类占比变成伪信号。当前上下文测试只用 `L` 类 fixture，没有覆盖该分支。`因子/algobench/tests/test_formal_contexts.py:72-97,111-169`

**建议：立即修复后保留。** 统一定义 `effective_price = submit_price`（L）或 `same_best`（U），marketability、near-touch、coverage 三处共用同一有效价；M 类明确不适用。新增 B/S × L/U/M 参数化测试，并验证 U 在同侧 BBO 时 near-touch=true。名称应说明 passivity 是 (1-M_i) 的连续值，不是 maker 二元标签。

### 4.6 x07 / f64 `stale_quote_250ms` 与 x08 / f65 `stale_quote_1000ms`

**精确定义。** 两列使用同一个“同侧最优价自上次价格变化以来的墙钟年龄” (a_i)：

\[
x07_i=1-e^{-a_i/0.25},\qquad x08_i=1-e^{-a_i/1.0}.
\]

quote age 只在 best price 改变时重置，同价位数量变化不重置。`因子/algobench/src/algobench/formal_contexts.py:263-279,722-736`

**问题与偏差。** 两列是同一变量的严格单调变换，Spearman 排序完全相同，线性相关通常很高；它们不是两条独立证据。更重要的是“价格没变”不等于报价陈旧：同价位数量可能持续刷新。`_quote_age_seconds` 对首事件和无效/缺失 BBO 都保留有限的 0；订单端 `valid_age` 只检查事件映射、方向和 `same_age` 是否有限，并不检查对应 BBO 是否有效。因此缺失报价会被错误写成“刚更新、coverage=true、value=0”，而不是 missing。quote age 又从证据窗口第一个事件以 0 起算，虽然预状态盘口由开盘上下文恢复，但年龄没有继承窗口前历史，开盘边界会向下截断。`因子/algobench/src/algobench/formal_contexts.py:263-279,722-736`；底层 pre-state 说明 context 行只恢复开盘 book，不作为 evidence recent activity：`因子/algobench/src/algobench/event_prestate.py:419-434`。

**建议：P0 修复有效性、P1 合并尺度。** quote-age 构建函数必须同时返回 age 与 valid mask；缺失/无效 BBO 传播为 observed=false，不能返回可用的 0。首事件和无法恢复 09:30 前变更时标记 `age_left_censored`/warm-up。之后保留一个预注册尺度，或把第二列改为增量基底；新增 best-price age、best-quantity age、任一 BBO 更新 age。多尺度价值应通过冻结样本外比较确认，而非把两列当独立发现。

### 4.7 x09–x12 / f66–f69 `ofi8/32_align/oppose`

**精确定义。** 事件轴用相邻 BBO 价格和数量变化构造 OFI，分别累加提交前 8/32 个事件，再以 (|OFI|+D^{bid,TopN}+D^{ask,TopN}) 归一化，最后乘订单方向并分成 align/oppose 正部。当前订单事件本身不进入窗口。`因子/algobench/src/algobench/formal_contexts.py:281-305,622-645`

**问题与偏差。**

- 8/32 是事件数，不是固定墙钟时域，横截面混入活跃度。
- 32 窗口包含 8 窗口的大部分历史，四列高度相关；再加正负分解，候选池膨胀。
- 构造单事件 OFI 时，只要任一 BBO 字段缺失，该事件贡献被静默写成 0；订单端只检查当前深度，因此窗口内部缺失不会降低 coverage。缺行情更新会被误判成“无 OFI”。`因子/algobench/src/algobench/formal_contexts.py:628-645`
- 分母使用提交时当前 Top-N 深度而非窗口内对应深度尺度，盘口深度突变会改变同一历史 OFI 的数值。

**建议：改造后保留。** 对窗口内部维护有效事件计数和缺失掩码；使用固定墙钟核版本，并把事件到达率作为控制；8/32 改为短尺度和长减短增量；align/oppose 作为一个 signed family 联合检验。归一化尺度可用严格先验窗口的稳健深度基准，避免只由当前一帧决定。

### 4.8 x13 / f70 `tradeflow8_align` 与 x14 / f71 `tradeflow8_oppose`

**精确定义。** 最近 8 个**全部市场事件**中的成交方向符号和除以成交符号绝对值和，然后乘订单方向并拆正负部。非成交事件贡献 0；成交方向缺失时会依次回退到下一事件的 `last_trade_direction_pre` 或 action side。`因子/algobench/src/algobench/formal_contexts.py:307-323,705-719,835-838`

**问题与偏差。** 名称容易被理解为“最近 8 笔成交”，实际上是最近 8 个市场事件，可能没有任何成交。无成交与买卖成交刚好平衡都得到 0，而且 coverage 仍为 true；这不是覆盖不足，而是**状态混叠**。只累计方向符号而不累计成交量，小额与大额成交权重相同；fallback 方向还依赖数据供应字段和 action side。事件活跃度问题同样存在。

**建议：改造。** 明确区分“最近 H 个市场事件版”和“最近 K 笔成交版”；同时输出 trade count/volume coverage；主版本优先用有符号成交量占比，并为零成交单独设状态；增加固定墙钟版；align/oppose 联合检验。

### 4.9 x15 / f72 `aggressive`

**精确定义。** M 类恒为 1；L 类以提交价、U 类以同侧 BBO 为有效价，计算到对手 BBO 的不利 gap，再取 (e^{-gap/tick})。跨价或触价 gap 为 0、值为 1；未跨价限价单也会得到严格正值。`因子/algobench/src/algobench/formal_contexts.py:242-261,939-970`

**问题与偏差。** 它是订单提交状态/可成交性，不是独立算法证据；名称 `aggressive` 又掩盖了它是 soft kernel：一档之外的非可成交限价单仍非零。U 以同侧 BBO 为有效价，因此一档价差时约为 (e^{-1})，不能简单解释成 passive=1/aggressive=0。该状态与 f22–f25 等流动性获取 scorer 的 marketability 成分高度同源，乘 (A_i) 后可能重复强调可成交性。

**建议：保留但重命名。** 改为 `submit_marketability_soft`，另设不重叠的 hard 状态（market、crossing limit、non-crossing limit、U）；报告与 (A_i) 各机制族的相关和增量。不得把 x15 自身表述为算法化证据。

### 4.10 x16 / f73 `depth_consuming`

**精确定义。** x16 直接复制诊断 scorer `f24_depth_c`。该 scorer 使用 marketability、提交后成交速度、提交量和提交前对手 Top-N 深度：

\[
f24_i=M_i\left[1-\exp\left(-\frac{q_i\,speed_i/D_i}{c_{depth}}\right)\right].
\]

`因子/algobench/src/algobench/formal_contexts.py:325-335`；`因子/algobench/src/algobench/formal_scorers.py:1042-1081`

**问题与偏差。** `speed_i` 是按该订单后续成交量、成交时间和事件距离加权后除以提交量，明确读取提交后的 `trade_events`。`因子/algobench/src/algobench/formal_scorers.py:3190-3217,3222-3338`。因此 x16 不是 submission context，而是执行结果；临近 09:35 的订单可观察成交时间更短，未成交与被右删失会混在一起。它还把订单大小/深度与成交结果再次混合，难以解释“深度消费”来自意图还是实现。

**建议：移层。** 从 L3 删除，改为 `outcome_interaction_depth_consumption` 或并入流动性获取/算法目的层。只纳入有统一结果观察窗的订单，或做明确右删失/landmark 处理；将提交时可得的 `q_i/D_i` 单独保留为意图上下文，将实现成交比例作为结果。

### 4.11 x17 / f74 `multilevel_sweep`

**精确定义。** x17 直接复制 `f25_sweep_c`；该 scorer 从订单的提交后 `trade_events.price_tick` 去重得到成交价位数，用 marketability × 成交速度 × 饱和后的跨层数构造得分。`因子/algobench/src/algobench/formal_contexts.py:325-335`；`因子/algobench/src/algobench/formal_scorers.py:1084-1105`

**问题与偏差。** 是否跨多价位只有成交发生后才知道。晚提交订单、更少交易回报或成交映射缺失都会机械降低分数。它与 x16 同时共享 marketability 和 execution speed，结构上高度相关；作为两个“上下文”进入模型会把同一执行结果重复展开。

**建议：移层。** 作为 outcome interaction 单独建族，与 x16 联合检验；使用统一观察期并输出成交事件完整性。若需要提交时预测扫单意图，使用 `submit_qty / visible_opponent_depth_by_level` 推导的“潜在可跨层数”，但必须与实际成交跨层结果分列。

### 4.12 x18 / f75 `instant_fill`

**精确定义。** x18 直接复制 `f23_instfill_c`，其值就是提交后各笔成交量乘墙钟/事件距离混合核后除以提交量。`因子/algobench/src/algobench/formal_contexts.py:325-335`；`因子/algobench/src/algobench/formal_scorers.py:1029-1039,3190-3338`

**问题与偏差。** 它是最直接的生命周期结果，不是提交前状态。未成交为 0、观察不足也趋向 0；公共分母和缺失填零进一步混淆两者。它与 A 中的生命周期/执行相关 scorer 存在强经济同源性，即使 `f23` 本身作为 diagnostic 没有直接进入四族并集，也会造成交互难以解释。

**建议：移层。** 改名 `outcome_interaction_fast_fill`，统一观察窗并显式右删失；若研究目标是 09:35 后收益，可保留为窗口级已实现行为，但必须声明“截至 09:35 已观察结果”，不得声称是下单时信息。

### 4.13 x19–x22 / f76–f79 `trend8/32_align/oppose`

**精确定义。** 用当前订单提交前微价格与 8/32 个事件之前的微价格之差，除以当前提交前 spread 后取 `tanh`，再乘订单方向拆成 align/oppose。`因子/algobench/src/algobench/formal_contexts.py:337-360`

**问题与偏差。** 8/32 仍是活动度可变的事件时域；短长窗口嵌套。微价格本身由 BBO 价格和 BBO 数量决定，数量的单次撤挂可造成趋势噪声；只检查两个端点有效，不能发现窗口内部行情缺失。以当前 spread 作为整个窗口的尺度，会让同一价格路径在当前 spread 突变时得到不同强度。

**建议：改造后保留。** 使用固定墙钟趋势和事件版增量趋势；尺度采用严格先验窗口的稳健 spread；要求路径有效覆盖率；把 signed trend 和 absolute trend 作为联合基底，不分别对四个正部列做独立发现。

### 4.14 x23 / f80 `short_volatility`

**精确定义。** 对提交前最近 8 个事件的相邻微价格变化，以每一步 spread（至少一 tick）归一化后求 RMS，再用 (rms/(1+rms)) 有界化；要求 8 个变化全部有效。`因子/algobench/src/algobench/formal_contexts.py:362-371,804-823`

**问题与偏差。** 有界化本身合理，但事件数尺度导致同列对应不同墙钟长度；微价格数量噪声会被平方放大；RMS 不区分持续趋势和来回抖动；历史不足写 0。它也是纯市场状态，(A_i x23_i) 高不能证明波动由算法订单造成。

**建议：保留并改造。** 增加固定墙钟实现、有效持续时间和更新数；将方向趋势与去趋势波动分开；coverage 不得填零；与市场全订单同窗波动共同进入模型，检验算法证据是否对波动状态有条件偏好。

### 4.15 x24 / f81 `recent_jump`

**精确定义。** x24 并不是“最后一次变化除以 x23”。底层先对相邻微价格绝对变化/spread 构造 4 事件 inclusive short RMS 与 32 事件 prior normal RMS，计算正的波动超额，再以 `max(normal_volatility, 1/32)` 为尺度做 (1-e^{-excess/scale})；x24 取提交前最近 8 个事件中该 jump strength 的最大值。`因子/algobench/src/algobench/formal_impacts.py:92-109,188-200,381-399`；`因子/algobench/src/algobench/formal_contexts.py:373-378,651-666`

**问题与偏差。**

- 4/32/8 三层事件窗口互相重叠，产生高度持久且难解释的复合尺度。
- normal volatility 很低时虽有 (1/32) floor 防止无限放大，但这个固定 floor 仍决定低波动区的大部分数值，且开盘早期 normal window 未成熟。
- 微价格缺失在 impact 构造中被写成 normalized move=0，不会传播为缺失。`因子/algobench/src/algobench/formal_impacts.py:188-200`
- `market_impacts` 缺失时 event axis 的 jump 数组仍初始化为全 0；只要订单有 8 个历史事件，x24 coverage 仍可为 true，导致“没有 impact 数据”被当成“没有 jump”。`因子/algobench/src/algobench/formal_contexts.py:651-666,373-378`
- 最近 8 个值取最大值对单个异常更新敏感。

**建议：重写数据契约后保留。** impact 缺失必须传播 mask；要求 normal window 最小有效历史；把墙钟短/长波动比作为主版本；max 与均值/积分版本预先选定，不做事后择优；报告 floor 命中率和异常更新敏感性。

### 4.16 x25 / f82 `same_book_frontloaded` 与 x26 / f83 `opponent_book_frontloaded`

**精确定义。** 对同侧/对手侧 Top-N 的正数量档，计算各档到第一个有效档的实际 tick 距离，再除以该行最大距离，将数量加权平均距离从 1 中扣除。只有一个有效档时直接得 1。`因子/algobench/src/algobench/formal_contexts.py:380-391,841-866,869-936`

**需要纠正的表述。** 当前实现并非完全“不看实际档距”；它看相对实际 tick 距离。但因为每行再除以最远档距离，所以对所有档距按比例拉伸不敏感，也不保留绝对盘口跨度。

**问题与偏差。** 该值对总深度完全不敏感；一个很薄但只有一档的盘口得 1，一个深厚盘口也可能得 1。缺少部分档位时，只要还有一个正数量档就 coverage=true，稀疏盘口反而容易被判为高度前置。不同有效档数和最远跨度下分数不可直接比较。

**建议：改造。** 要求固定最小有效档数，分别输出 coverage level count、绝对 Top-N span 和总深度；距离权重使用冻结 tick 尺度（如 (e^{-d/\tau})）而不是按本行最远档自归一化；same/opponent 作为成对盘口形状变量联合检验。

### 4.17 x27 / f84 `same_best_thickness` 与 x28 / f85 `opponent_best_thickness`

**精确定义。** 令 (Q_s,Q_o) 为同侧和对手侧最优档数量：

\[
x27_i=\frac{Q_s}{Q_s+Q_o+\varepsilon},\qquad
x28_i=\frac{Q_o}{Q_s+Q_o+\varepsilon}.
\]

只有 `best_sum` 有限且大于 0 才判有效；最终所有值独立 clip 到 ([0,1])。`因子/algobench/src/algobench/formal_contexts.py:393-406`

**问题与偏差。**

1. 两列只描述最优档**份额**，不描述绝对 thickness。1 手对 1 手与 1 万手对 1 万手都得到约 0.5。
2. 二者近似互补，保留两列与保留一列加截距几乎等价；再乘同一个 (A_i) 后，线性投影近似恢复 union exposure，造成近确定性共线。
3. 实现只验证和为正，没有逐项验证 (Q_s,Q_o\ge0)。若上游异常出现一正一负但和为正，独立 clip 会破坏互补关系并掩盖数据错误。
4. 对无效订单两列都为 0，又与真实极端份额混淆。
5. 缺一侧盘口时，缺侧数量可能由上游写成 0、另一侧仍为正；当前 `best_sum>0` 条件会把这种不完整状态当作有效的 0/1 极端份额。

**恒等关系核实。** 在每个有效、非负、未触发 clip 的订单上，x27+x28 为 (Q/(Q+\varepsilon))，并非形式上的严格 1。乘 (A_i) 后，order contribution 及 total/buy/sell/net 的和近似对应 (A_i) 投影；absnet 因绝对值在聚合后施加而不可加。无效订单上两列和为 0，因此窗口级偏差还等于覆盖率缺口。

**建议：删除一个并重命名。** 保留单一 signed BBO imbalance ((Q_s-Q_o)/(Q_s+Q_o)) 或只保留 opponent share；另加绝对 BBO depth 的稳健标准化变量。逐项验证数量非负，缺失传播 mask。不要把 x27、x28 同时作为独立候选。

## 5. 建议的最终分层与处置清单

| 当前项 | 建议处置 | 最终语义 |
|---|---|---|
| x01 | 保留改造 | 提交前 spread 状态；增加 bps 与 coverage |
| x02 | 拆分 | 更优价数量、同价 FIFO、订单相对队列规模 |
| x03 | 重命名并拆层 | 市场薄弱状态 + 提交规模/深度压力 |
| x04–x05 | 合并为一族 | signed/absolute Top-N imbalance |
| x06 | 立即修复后保留 | 有效价一致的 near-touch soft passivity |
| x07–x08 | 合并/改成增量基底 | price age、quantity age、边界删失 |
| x09–x12 | 保留改造 | 有效历史可审计的墙钟/事件 OFI |
| x13–x14 | 保留改造 | 成交量方向流 + 零成交状态 |
| x15 | 重命名保留 | submit-time soft marketability |
| x16–x18 | 移出 L3 | 截止 09:35 已实现的 lifecycle outcome interaction |
| x19–x22 | 保留改造 | 墙钟/事件微价格趋势的联合 signed family |
| x23 | 保留改造 | 有效历史可审计的短期波动状态 |
| x24 | 重写缺失与 warm-up 契约 | 相对长基线的近期波动跳跃状态 |
| x25–x26 | 保留改造 | 固定尺度盘口形状 + 深度/档数/span 控制 |
| x27–x28 | 删除一个并补绝对深度 | BBO 相对份额 + BBO 绝对厚度 |

建议的新层次不是按旧编号机械平移，而是按信息时点定义：

- **L3-pre：提交前订单条件上下文**：只允许使用当前动作应用前已经可得的盘口和历史事件；
- **L3-quality：覆盖率与可判定性**：不作为算法证据，但作为控制和质量门；
- **Outcome interaction：窗口截止时已实现结果**：x16–x18，使用统一观察窗/右删失；
- **L5 mechanism/purpose：订单意图与流动性获取机制**：例如潜在深度消费、潜在跨层数，应与实际结果分开。

## 6. 实施与验收标准

### 6.1 第一优先级：修正确认的错误与语义错层

1. x06 共用 `effective_price`，补齐 B/S × L/U/M 测试。
2. x07/x08 的 quote-age 返回有效掩码；缺失 BBO 不得 observed=true，首事件必须标记 warm-up/left-censor。
3. x16–x18 从 `contexts` 注册项迁出，名称、manifest `kind`、文档和输出目录统一改为 outcome interaction。
4. x27/x28 只留一个相对份额变量，并新增绝对 BBO 深度；若暂时兼容旧列，旧版只作为冻结 baseline，不进入同一模型候选池。

### 6.2 第二优先级：建立缺失与覆盖率正式契约

每个上下文必须输出：`value`、`observed`、`missing_reason`、`history_event_count`、`history_elapsed_ms`（适用时）。验收至少包括：

- 缺失输入不会产生 observed=true 的 0；
- 历史不足与真实零信号可区分；
- `market_impacts=None` 时 x24 不得被判定为“已观察且无 jump”；
- 单档盘口不会在未披露 level coverage 的情况下自动解释为 fully frontloaded；
- 聚合结果同时提供公共分母联合暴露、可判定条件均值和 coverage。

### 6.3 第三优先级：去冗余与冻结比较

1. 五投影缩减为 `buy/sell` 或 `total/net` 基底；衍生列不参与同池筛选。
2. 正负分解对作为一个 family 做联合检验。
3. 8/32 嵌套窗口改成短尺度与长减短增量，或者预先冻结的正交基底。
4. 比较旧版和改造版时，固定股票池、日期、标签、去极值、标准化、样本外切分和多重检验规则；不得根据留出期 IC 回写上下文结构。
5. 必须报告：coverage 分布、与 (A_i) 基础 union 因子的相关、与事件到达率/订单数/流动性的相关、条件增量 IC、分年稳定性以及同族联合显著性。

## 7. 最终解释边界

完成上述改造后，L3 的合规解释应是：

> 在 09:30–09:35 内，呈现较强算法单行为代理证据的订单，对某个可观测市场环境或截至窗口结束的结果状态具有多大联合暴露，以及这种暴露是否包含 09:35 后收益的稳定样本外信息。

不得解释为：

- 某上下文本身证明订单由算法生成；
- 高 L3 值证明算法订单造成了盘口状态；
- x16–x18 是提交时可观察条件；
- x27 和 x28 提供两条独立厚度信息；
- 五种方向投影是五个独立经济假设。

这一边界与项目 `CONTEXT.md` 的核心语义一致：研究对象是可复现的算法单行为代理及其股票层关注度，不是账户身份识别或真实订单生成机制确认。

# f10–f21 撤单重挂与重新分配因子源码审计

日期：2026-08-28

## 结论摘要

当前 `f10_repost_cf_c` 至 `f21_repburst_c` 的主要问题，不是核函数本身不可用，而是“候选身份识别—匹配—机制打分—可观测期”四层没有严格分开：

1. 正式候选边只要求同侧、同交易时段、撤单前后 3 秒内、数量相对误差不超过 10%，普通限价单没有价格硬门；候选索引未按 `channel_no` 分组。这足以生成“可能有关”的边，但不足以把它当作真实订单身份映射。[候选索引与基本门](../../因子/algobench/src/algobench/formal_pairing.py#L1557-L1596) [基本候选条件](../../因子/algobench/src/algobench/formal_pairing.py#L3027-L3084) [正式固定门](../../因子/algobench/src/algobench/formal_engine.py#L805-L838)
2. `match_local_best` 只保证“每个撤单锚点选一条边”，不限制同一新单被多个旧单复用；仓库测试明确展示两个旧单可同时选择 replacement `101`，而 `global1to1` 才禁止右端复用。[匹配实现](../../因子/algobench/src/algobench/formal_pairing.py#L2182-L2235) [复用测试](../../因子/algobench/tests/test_formal_pairing.py#L360-L377)
3. `f11`、`f13`–`f16`、`f19` 先把待研究的机制特征乘进边分数，再按该分数做 `local_best`。因此每个因子会为自己重新挑一条最有利的边，身份识别被结果变量反向影响，形成候选搜索带来的赢家偏差。[变换后匹配](../../因子/algobench/src/algobench/formal_scorers.py#L2402-L2477)
4. `f17`、`f18`、`f20` 在已经通过“每条边数量误差不超过 10%”的候选上做组总量守恒；这与真实一拆多、多并一的定义直接冲突。对完整撤单的二拆场景，每个子单必须至少约为旧单的 `1/1.1=90.9%` 才能进入候选，两个子单合计至少约为旧单的 `181.8%`，所以不可能同时做到单边过门和组总量接近 100%。[单边数量门](../../因子/algobench/src/algobench/formal_pairing.py#L2578-L2645) [拆分组总量](../../因子/algobench/src/algobench/formal_scorers.py#L3882-L3936)
5. `f10_repost_both_c` 与 `f12_residrep_c` 的 scorer 构造相同：两者都用 `include_price=True` 和 `best_of_cancelled_or_residual` 数量项，且都预注册为 `seq_both + match_local_best`。若参数相同，两列逐订单完全相等；即使独立定标，也只是同一统计量的不同参数化，不是独立机制。[f10/f12 实现](../../因子/algobench/src/algobench/formal_scorers.py#L609-L642) [预注册记录](../../PLAN/factor_preregister.yaml#L1881-L1913) [f12 预注册](../../PLAN/factor_preregister.yaml#L2079-L2111)
6. 所有本组 scorer 都登记为 `pair_cancel_ts` 观测锚点，但 cancel-first 的 replacement 提交、`f19` 的后续成交以及组内其他新单可能发生在撤单之后。正式普通聚合已有右删失 mask 和 coverage，不应说成“完全没有右删失处理”；问题是锚点早于真实数据依赖终点。另在 count-proxy 路径中，`unavailable/unobservable` 会被显式置 0，零证据与不可用仍可能混合。[scorer 锚点注册](../../因子/algobench/src/algobench/formal_scorers.py#L1948-L2031) [通用观测期计算](../../因子/algobench/src/algobench/formal_engine.py#L2091-L2097) [普通聚合观测掩码](../../因子/algobench/src/algobench/formal_engine.py#L2267-L2369) [count-proxy 置零](../../因子/algobench/src/algobench/formal_engine.py#L2316-L2351)

因此不建议直接把当前 15 列作为 15 个独立发现。建议先冻结一个与结果无关的一对一身份匹配层；再把价格方向、队列变化、可成交性等作为同一匹配边上的机制投影；为组匹配建立无单边数量门的专用候选流；最后按真实数据依赖终点定义观测锚点和覆盖率。

## 1. 审计范围与证据边界

本报告只使用仓库一手材料：

- 正式 scorer：`因子/algobench/src/algobench/formal_scorers.py`；
- 候选生成、数量/价格门与匹配器：`formal_pairing.py`、`formal_candidate_gates.py`；
- 观测期和聚合：`formal_engine.py`、`formal_aggregation.py`；
- 当前预注册定义：`PLAN/factor_preregister.yaml`；
- 合成测试：`test_formal_layer2_scorers.py`、`test_formal_pairing.py`。

`factor_preregister.yaml` 中 `params_set10`–`params_set21` 仍写为 `pending_calibration`，所以本报告不臆测最终数值尺度，只审计公式、候选集合、匹配约束和可观测性合同。[参数集状态](../../PLAN/factor_preregister.yaml#L171-L242)

## 2. 共同计算基础

### 2.1 候选边不是订单身份真值

对旧单的一次有效撤单事件，候选生成器枚举同股票日、同方向、同交易 segment、提交发生在旧单提交之后、与撤单相距不超过固定窗口的新单；正式固定策略把墙钟窗口锁为 3 秒、事件窗口设为 `null`、数量门锁为 10%、普通限价单价格硬门关闭。[正式固定策略](../../因子/algobench/src/algobench/formal_engine.py#L805-L838) 序列再分为：

- cancel-first：新单在撤单之后提交；
- replace-first：新单在旧单提交之后、撤单之前提交，且撤单时仍存活或此前已有成交。[序列判定](../../因子/algobench/src/algobench/formal_pairing.py#L3176-L3203)

数量参照不是一个固定业务量，而是在“本次撤单量”和“撤前剩余量”中选择与新单提交量更接近者，再施加 10% 门。[数量参照选择](../../因子/algobench/src/algobench/formal_pairing.py#L2590-L2645) 这意味着同一候选可能被解释为“替换撤掉的这部分”或“替换当时整份剩余任务”，选择本身由拟合优度决定。

### 2.2 基础边分数

记撤单与 replacement 的墙钟和事件距离为 `Δt`、`Δe`，数量对数距离为 `d_q`。基础时间和数量分量为：

\[
K_{pair}=\sqrt{\exp[-(|\Delta t|/\theta_t)^p]\exp[-(|\Delta e|/\theta_e)^p]},
\qquad Q=\exp(-d_q/\theta_q).
\]

启用价格项时，普通限价边使用 tick 距离指数核，特殊单/立即可成交单使用可成交性；最终基础边分数为：

\[
L=K_{pair}^{w_t}Q^{w_q}P^{w_p}.
\]

对应实现见[时间、数量和价格分量](../../因子/algobench/src/algobench/formal_pairing.py#L2011-L2091)及[乘积边分数](../../因子/algobench/src/algobench/formal_pairing.py#L2092-L2106)。

### 2.3 `local_best` 的真实约束

`local_best` 按边分数排序后，只对 `(cancel_order_id, cancel_seq)` 去重；replacement 端不去重。[匹配实现](../../因子/algobench/src/algobench/formal_pairing.py#L2215-L2235) 选中的一条边随后把同一个分数同时赋给旧单和新单；一个订单关联多条证据时只保留最大值。[订单级投影](../../因子/algobench/src/algobench/formal_scorers.py#L3581-L3660)

所以当前输出不是“边的数量或质量”本身，而是“每张订单触及的最佳边分数”。当一个 replacement 被多个旧单复用时，多个旧单分别得分，replacement 只保留一次最大分，分子对图结构的响应是不对称的。

### 2.4 机制投影参与了匹配

`_collect_local_best_pair_edges` 在每批候选上先运行 `transform`，再执行 `reduce_local_best`。[变换顺序](../../因子/algobench/src/algobench/formal_scorers.py#L2463-L2477) 因而：

- `f13` 会选“最同价”的候选；
- `f14` 会选“最退价”的候选；
- `f15` 会选“最追价”的候选；
- `f16` 会选“队列改善最大”的候选；
- `f19` 甚至会选“后续成交更快”的候选。

这不是在同一身份映射上比较不同机制，而是每个机制各自搜索最有利解释。活跃期候选越多，取最大值越高，因子便越容易混入订单活动度。

## 3. 逐因子审计

### 3.1 `f10_repost_cf_c`：cancel-first 软重挂

**精确构造。** 预注册为 `soft_repost + seq_cancel_first + match_local_best + params_set10 + count`。[预注册](../../PLAN/factor_preregister.yaml#L1683-L1715) scorer 对候选计算完整 `L`，按每个撤单锚点取局部最佳，再把得分投影给旧单和 replacement。[scorer](../../因子/algobench/src/algobench/formal_scorers.py#L609-L615)

**为什么有问题。** cancel-first 的方向定义清楚，但“每次撤单的最佳响应”不等于“一笔旧单对应一笔新单”。两个旧单可选择同一新单，代码和匹配测试都允许这种情况。[复用测试](../../因子/algobench/tests/test_formal_pairing.py#L360-L377) 此外，候选索引按 side 和 segment 分组，不按 `channel_no` 分组；跨通道边是否有业务意义目前没有单独合同。[候选分组键](../../因子/algobench/src/algobench/formal_pairing.py#L1557-L1596)

**失败案例。** 两个 100 股买单在相邻时刻撤掉，随后出现一个 100 股买单。两条边都可能高分，两个旧单都会被记为发生重挂；但真实动作最多只能无歧义地解释其中一个。高撤单率时，该偏差系统性增大。

**修正。**

1. 把正式身份层改为最大权一对一匹配 `match_global1to1`，或至少先发布 `mutual_best`；按股票日、side、segment，并把“同 channel”和“跨 channel”设为预注册的稳健性版本。
2. 匹配权重只使用身份证据，不使用后续机制结果；输出 top1/top2 margin、被 replacement 冲突淘汰的边数和未匹配率。
3. 保留 `local_best` 仅作高召回上界，不作为唯一正式口径。

**诊断。** 比较 local-best、mutual-best、global1to1 的覆盖率、得分均值、IC；报告 replacement 入度分布、入度大于 1 的占比、跨通道边占比、top1/top2 margin 分位数，并以同股票日同侧时间旋转/置换产生误匹配空值基线。

### 3.2 `f10_repost_rf_c`：replace-first 软重挂

**精确构造。** 与 `f10_cf` 使用同一个 `L` 和 `params_set10`，只把候选限制为 replace-first。[预注册](../../PLAN/factor_preregister.yaml#L1782-L1814) replace-first 还要求新单在撤单时仍存活或已经成交。[序列判定](../../因子/algobench/src/algobench/formal_pairing.py#L3192-L3201)

**为什么更容易误配。** 新单先于撤单出现时，时间顺序不能证明“新单是旧单的替换”；它也可能是同一主体的并行子单、另一主体的独立订单或正常加仓。当前没有账户/席位身份，候选又不强制同 channel，因此只能称为“重叠订单与随后撤单的形态相似度”，不能直接解释成先挂后撤的替换。

**失败案例。** 活跃买方持续按固定手数挂单，其中一张旧单随后撤销。任何撤单前 3 秒内、数量相近且仍存活的新买单都可成为高分 replace-first 边，即使两单本来就计划并存。

**修正与诊断。** 将 replace-first 单独作为探索性因子；至少要求 replacement 的出现伴随旧单风险暴露下降，例如两单重叠期很短、旧单撤销后总挂量回到原水平。建立“相同活动强度、相同数量分布、但打乱撤单—新单对应”的空值基线；报告重叠时长、撤前是否成交、撤前两单总暴露、同/跨 channel、候选数和匹配 margin。不要与 cancel-first 合并后再把它解释成同一确定机制。

### 3.3 `f10_repost_both_c`：双序列并集

**精确构造。** 预注册只把 `sequence` 改为 `seq_both`，其余与两条 `f10` 相同。[预注册](../../PLAN/factor_preregister.yaml#L1881-L1913) `filter_candidate_sequence` 明确把 `both` 定义为 cancel-first 与 replace-first 两类候选的并集。[序列过滤](../../因子/algobench/src/algobench/formal_pairing.py#L1937-L1949)

**确定性关系。** 三列共享 `params_set10`，但必须准确区分“候选并集”和“最终输出并集”：`both` 先合并 cancel-first 与 replace-first 候选，再对每个撤单锚点重新做一次 winner-take-all 的 `local_best`，不是把两个最终输出相加，也不是把两套已选边简单并起来。对撤单锚点自身，both 的获胜分数等于两个方向最佳分数的较大者；对 replacement 端则不保证 `both=max(cf,rf)`，因为某条在单方向版本中获胜的边，可能在合并竞争中被另一方向边淘汰，原 replacement 因而不再收到该分数。[local-best 左端约束](../../因子/algobench/src/algobench/formal_pairing.py#L2218-L2235) [订单级投影](../../因子/algobench/src/algobench/formal_scorers.py#L3581-L3660)

所以三列存在确定性的候选与选择关系，却仍不是三个独立发现；不能按三次独立检验计数，三列同时显著也不构成三份证据。

**修正。** 预先选择一种报告方式：以 `both` 为主、`cf/rf` 为机制分解；或以 `cf` 为主、`rf` 为探索性稳健性。多重检验只对这个预注册因子族计一次 omnibus 检验，再报告序列贡献占比。

**诊断。** 增加分端点合同测试：撤单锚点断言 `both` 等于两个方向最佳分的较大者；replacement 端构造“单方向获胜边在合并后被淘汰”的反例，明确不得断言逐订单 `both == maximum(cf,rf)`。按得分获胜边报告 `cf_win`、`rf_win`、tie 三类占比，避免把并集列重复包装为新信息。

### 3.4 `f11_urgentrep_c`：急迫重挂

**精确构造。** 先计算完整边分数 `L`，再乘旧单从提交到本次撤单的混合时间核：

\[
f11\text{ edge}=L\times
\sqrt{\exp[-(T_{submit\to cancel}/\theta_t)^p]
\exp[-(E_{submit\to cancel}/\theta_e)^p]}.
\]

然后才在变换后的边上取 `local_best`。[实现](../../因子/algobench/src/algobench/formal_scorers.py#L618-L630) [第二层时间核](../../因子/algobench/src/algobench/formal_scorers.py#L5366-L5392)

**为什么敏感。** 第一层已惩罚撤单—replacement 的间隔，第二层再惩罚提交—撤单寿命；二者都用同一组 `theta_wall_seconds/theta_events/p`。因子因此强烈集中于两个时间距离都很短的订单，并把“生命周期短”和“重挂快”混成一个量。更重要的是，急迫核参与匹配：候选多时，算法会选择使 `L×急迫核` 最大的边，而不是先确定身份后评价急迫性。

**右删失。** 正式普通聚合会按 `pair_cancel_ts + H_k` 排除窗口尾部订单并报告 coverage；这里的问题不是 mask 缺失，而是 cancel-first 的 replacement 提交可以晚于 cancel，真实证据终点不是 cancel。[动态锚点生成](../../因子/algobench/src/algobench/formal_scorers.py#L3615-L3659) 因而窗口尾部仍可能少给 cancel-first 订单观察时间。count-proxy 路径还会把不可用项投影为 0，应单独报告该口径的可用率。[count-proxy 置零](../../因子/algobench/src/algobench/formal_engine.py#L2325-L2335)

**修正。** 冻结身份匹配后再乘急迫核；把两个时间尺度分开定标为 `theta_lifetime` 和 `theta_repost`，或发布二维分解而不是乘成单一分数。cancel-first 的观测锚点改为 `max(cancel_ts, replacement_submit_ts)`；replace-first 可继续以 cancel 为终点。按序列分别估计和报告。

**诊断。** 做两个尺度各自 ±50% 的敏感性网格；报告得分对 `min(time distances)`、订单寿命和候选数的偏相关；比较冻结匹配前后边 ID 改变率；按距窗口结束时间分桶检查均值和覆盖率。

### 3.5 `f12_residrep_c`：剩余量重挂

**精确构造。** 显式调用 `quantity_component="best_of_cancelled_or_residual"`，其余与 `soft_repost` 相同。[实现](../../因子/algobench/src/algobench/formal_scorers.py#L633-L642)

**与 `f10_both` 同构。** `score_soft_repost` 未传数量组件时的默认值本来就是 `best_of_cancelled_or_residual`。[默认数量组件](../../因子/algobench/src/algobench/formal_scorers.py#L2306-L2337) 两者又都预注册为 `seq_both + match_local_best`。所以当前 `f12` 没有实现“只按剩余量”，而是重复了 `f10_both` 的“撤单量或剩余量取较优者”。仓库现有测试只证明能选中 `remaining_before`，没有建立 `f12` 与 `f10_both` 的非重复合同。[相关测试](../../因子/algobench/tests/test_formal_layer2_scorers.py#L412-L420)

**修正。** 二选一：

1. 删除 `f12`，把“最佳数量参照”明确写入 `f10` 名称和文档；或
2. 让 `f10` 固定使用 `quantity_component="cancelled"`，让 `f12` 固定使用 `"residual"`，并禁止 best-of 数据驱动选择。

第二种更有解释力：`cancelled` 表示替换本次撤掉的工作量，`residual` 表示重新部署撤前剩余任务。两者应在同一冻结匹配边上计算，不能各自重匹配。

**诊断。** 在当前实现上先做逐日逐订单相等率、最大绝对差和相关系数；记录 `qty_reference_selected` 中 cancelled/residual 的占比；新增同参数下 `f10_both == f12` 的回归测试，直至设计被正式拆分或合并。

### 3.6 `f13_refresh_c`：同价/近价刷新

**精确构造。** 基础边关闭一般价格分量，仅保留时间和 best-of 数量相似度，再乘：

\[
\exp(-|\Delta p_{directed}|/\theta_{samelevel}).
\]

随后按该结果取 `local_best`。[scorer](../../因子/algobench/src/algobench/formal_scorers.py#L645-L657) [同价变换](../../因子/algobench/src/algobench/formal_scorers.py#L5394-L5404)

**问题。** 公式作为“同价重挂”合理，但它没有证明旧价位发生了流动性消耗或该新单是在补量；并且同价核参与匹配，候选越多越容易找到一个恰好同价的独立订单。它还继承 replacement 复用和跨 channel 候选问题。

**修正。** 先在统一身份层冻结边，再投影同价距离；若名称保留 `refresh`，增加旧单成交/撤单导致该价位自有量下降、随后同价恢复的条件。否则将名称收窄为 `same_level_repost`，避免把所有同价重挂解释成补流动性。

**诊断。** 报告冻结匹配与当前重匹配的边变更率；按旧单是否部分成交、价位总深度是否先降后升、同价候选数分层；以同价订单到达率为 activity control。

### 3.7 `f14_pricesave_c`：向更省成本方向退价

**精确构造。** 关闭一般价格核，以时间和数量边分数乘：

\[
Sat(\max(-\Delta p_{directed},0);c_{price}),
\]

其中买单降价、卖单升价得到正分；反方向为 0。[实现](../../因子/algobench/src/algobench/formal_scorers.py#L660-L672) [方向变换](../../因子/algobench/src/algobench/formal_scorers.py#L5406-L5423)

**问题。** 这只能证明报价远离成交方向，不能证明最终成交成本改善。它同样可能是被动撤退、跟随 BBO 下移/上移或风险降低；没有控制两时点市场价格变化，也没有要求后续成交。由于方向分数参与匹配，多个候选中最退让者会被选中，进一步放大“被动撤退”解释。

**修正。** 把价格变化分成两部分：市场基准移动和相对基准的主动修订。正式机制建议定义为新旧报价相对各自动作前同侧 BBO/中价的距离变化；若要使用“成本优化”名称，则另加在固定执行窗内的真实成交成本改善，并把观测锚点移到执行窗末端。无后续成交时只能叫 `passive_retreat_repost`。

**诊断。** 同时报告 raw 改价、BBO 调整后改价、是否成交、实现短缺变化；按市场同向移动/逆向移动分组；与 `f15` 做一个三分类分解：退让、同价、激进。

### 3.8 `f15_aggrep_c`：向更激进方向追价

**精确构造。** 与 `f14` 对称，只把方向改为 `Sat(max(+Δp_directed,0))`。[实现](../../因子/algobench/src/algobench/formal_scorers.py#L675-L687) 对除零变价以外的单条边，`f14` 和 `f15` 的方向强度互斥；测试也明确断言一侧为正时另一侧为零。[方向测试](../../因子/algobench/tests/test_formal_layer2_scorers.py#L423-L452)

**问题。** 激进改价可能只是追随已移动的 BBO，不一定代表主动提高成交意愿。`f14` 与 `f15` 又分别用方向结果重新挑边，所以两列可能对应不同 replacement；此时“互斥机制”在订单级输出上不再是真正配对的正负腿。

**修正。** 在同一冻结边上计算有符号改价 `Δp_directed`，以一个 omnibus `|Δp|` 和两个解释腿 `positive/negative` 报告；统计检验把它们视为一个预注册因子族。控制同期 BBO/中价移动，并将超过基准移动的剩余部分解释为主动 concession。

**诊断。** 检查 `f14` 与 `f15` 获胜边是否相同、两者同时非零的订单比例、净腿 `f15-f14` 与绝对腿 `f15+f14`；用联合检验替代两次无关检验。

### 3.9 `f16_queueimp_c`：队列位置改善

**精确构造。** 从旧单撤单前状态读取 `old_ahead=qty_ahead_pre`，从新单提交前状态读取 `new_ahead`，计算：

\[
I_q=Sat\left(\frac{\max(old\_ahead-new\_ahead,0)}{old\_ahead};c_q\right),
\qquad score=L_{无一般价格}\times I_q.
\]

当 `old_ahead<=0` 时直接返回 0。[实现](../../因子/algobench/src/algobench/formal_scorers.py#L4698-L4708) [列式变换](../../因子/algobench/src/algobench/formal_scorers.py#L5016-L5078)

**问题。** 两个 `qty_ahead_pre` 来自不同时间、可能不同价格层，市场状态不可直接比较。改到更激进价格自然可能减少前方量，这会与 `f15` 重叠；留在同价时，前方量变化也可能来自其他订单撤销，而非策略自身改善。最明显的截断是：旧单已经队首且新单继续队首时，维护了最优位置，但代码固定给 0。

**修正。** 至少拆成三项：

1. `same_level_queue_improvement`：仅同价边比较，并用该价位总深度或队列分位归一；
2. `price_priority_improvement`：单独描述换到更优价格层，不与队列内位置混合；
3. `front_retention`：`old_ahead≈0 && new_ahead≈0` 时给“维持队首”证据。

仍应使用统一冻结边，不应按队列改善重新匹配。

**诊断。** 报告同价/改价占比、旧单队首比例、维持队首比例、前方量变化中由期间市场撤单解释的份额；按价格层深度分桶，比较 raw ahead 和归一化队列分位的稳健性。

### 3.10 `f17_split_c`：一撤多挂

**精确构造。** 以 `(cancel_order_id,cancel_seq)` 分组，候选按时间距离、事件距离、新单序号排序，去重后最多保留 `group_max_orders`（默认 6）；只枚举排序前缀，至少两张新单。每个前缀的分数为边时间几何均值、组总量核、边价格几何均值三者的几何均值，取最佳前缀。[分组与前缀](../../因子/algobench/src/algobench/formal_scorers.py#L3882-L3936) [top-k 约束](../../因子/algobench/src/algobench/formal_scorers.py#L4300-L4351) [组分数](../../因子/algobench/src/algobench/formal_scorers.py#L4370-L4389)

**严重漏洞。** 分组输入来自 `_iter_scored_pair_edges`，而正式候选已经对每张子单施加 10% 单边数量门。真实 40+60=100 的拆单中，40 和 60 相对 100 都无法过门，组逻辑根本看不到它们。现有“40+60 精确拆分得 1”测试是直接注入人工边，测试门设为 100%，没有经过正式 10% 候选生成，因此只验证组评分公式，没有验证端到端可达性。[测试门](../../因子/algobench/tests/test_formal_layer2_scorers.py#L50-L87) [40+60 测试](../../因子/algobench/tests/test_formal_layer2_scorers.py#L455-L476) 另外，预注册名写着 `match_local_best`，但 group scorer 实际消费全部 accepted edges 后自行分组，并未应用一对一或 local-best 匹配；登记字段与实际归约语义并不一致。[预注册](../../PLAN/factor_preregister.yaml#L2574-L2606) [group 输入](../../因子/algobench/src/algobench/formal_scorers.py#L4300-L4351)

另一个问题是“最佳前缀”不是“最佳子集”：一个时间更近但无关的订单会被强制包含，可能阻挡后面真正的子单；固定 top-6 也会把大拆单截断。

**修正。** 建立专用 group candidate stream：保留同侧、segment、因果时间和可观测价格条件，但取消单边数量门；单边只计算时间/价格身份质量，数量只在组总量层一次性评价。用有界 beam search、动态规划或 meet-in-the-middle 选择最佳子集，不限于前缀；再用全局超图匹配约束新单不能被多个旧单组复用。

**诊断。** 新增端到端 40+60=100、20+30+50=100、含近时无关订单的测试；报告 group size、候选截断率、前缀解与最优子集差距、组成员复用率、组总量误差及无单边数量门前后的召回率。

### 3.11 `f18_merge_c`：多撤一挂

**精确构造。** 以 `replacement_order_id` 分组，按时间/事件/撤单序号排序，枚举至少两个旧撤单组成的前缀；比较撤单量合计与新单提交量，公式与 `f17` 对称。[实现](../../因子/algobench/src/algobench/formal_scorers.py#L3939-L3987) [数组版前缀实现](../../因子/algobench/src/algobench/formal_scorers.py#L4204-L4297)

**漏洞。** 对常见的两个完整撤单 40 和 60 合并成 100，新单 100 与任一单边撤单量都不在 10% 内，因此两条边会在分组前消失。仓库对应测试同样直接注入人工边，没有经过正式门。[合并测试](../../因子/algobench/tests/test_formal_layer2_scorers.py#L478-L490) 此外，多个旧单可分别来自不相关任务；当前只靠时间、方向、价格和数量总和，且前缀选择仍会被近时无关撤单污染。与 `f17` 相同，预注册的 `match_local_best` 没有在 group scorer 中真正执行。[预注册](../../PLAN/factor_preregister.yaml#L2673-L2705)

**修正。** 与 `f17` 共用无单边数量门的 group stream，在组层评价 `Σcancel_qty ≈ replacement_qty`；以全局集合打包/超图匹配限制一个旧撤单或新单只属于一个组。建议要求组内撤单的时间直径、价格跨度、channel 关系和序列方向满足明确合同。

**诊断。** 新增 40+60→100 端到端测试；报告组内时间直径、价格跨度、channel 组合、成员复用、最优与次优组 margin，并做保持撤单强度和手数分布的组内时间置换空值基线。

### 3.12 `f19_c2mkt_c`：被动转主动

**精确构造。** 只允许 cancel-first。先计算不含一般价格核的边分数，再乘 replacement 提交前盘口决定的可成交性 `M`，以及 replacement 全部已观测成交事件的衰减加权成交量占提交量 `Ξ`：

\[
score=L_{无一般价格}\times M\times
\frac{\sum_j q_jK(submit\to trade_j)}{Q_{submit}}.
\]

然后按这个结果取 `local_best`。[scorer](../../因子/algobench/src/algobench/formal_scorers.py#L721-L733) [变换](../../因子/algobench/src/algobench/formal_scorers.py#L5453-L5472) [执行速度](../../因子/algobench/src/algobench/formal_scorers.py#L6919-L6942) [可成交性](../../因子/algobench/src/algobench/formal_scorers.py#L6945-L6979)

**问题。**

1. 后续成交结果参与身份匹配：多个候选中，成交最快的新单更容易被认作 replacement，即使它与撤单身份关系更弱。这是最严重的结果导向配对。
2. `Ξ=0` 同时表示“确实没有成交”和“窗口截尾前没有足够时间看到成交”；函数本身不区分。
3. 通用右删失以 cancel 为锚点，但本因子的数据依赖至少延伸到 replacement 提交后的执行窗；当前 `_execution_speed` 还遍历生命周期中全部已观测 trade，没有显式截到与 `H_k` 一致的固定执行窗。

**修正。** 先用身份边分数做全局一对一匹配，再在固定 replacement 执行窗 `H_exec` 上计算 `M×Ξ`；观测锚点设为 `replacement_submit_ts`，只纳入 `replacement_submit_ts <= window_end-H_exec` 的样本，交易也严格截到 `H_exec`。若需要利用截尾样本，采用生存/IPC 权重，不能把未观察到的成交直接当 0。

**诊断。** 报告身份匹配与结果导向匹配的边变更率；按距窗口结束时间分桶比较 `Ξ`；输出执行窗完整覆盖率、零成交率、部分覆盖率、成交数据账本完整率；以冻结边后的 `M`、`Ξ` 和乘积三列分别检查贡献。

### 3.13 `f20_fillre_c`：部分成交后重新分配

**精确构造。** 先调用 `_best_split_groups(..., minimum_size=1)`；再要求旧单 `0<fill_ratio<1`、存在最后成交，且最后成交序号早于所用撤单序号。最终分数是执行比例、最后成交至撤单的混合时间核、拆分组 link score 的几何均值。[实现](../../因子/algobench/src/algobench/formal_scorers.py#L736-L770)

**问题。** 它完全继承 `f17` 的单边数量门和前缀候选问题。组总量仍与 `cancel_event_qty` 比较，而不是显式构造“最后成交后、目标撤单前的真实未完成任务”。代码也没有要求目标撤单把旧单剩余量清零；若只是部分撤单，`cancel_event_qty` 只是本次删掉的量，不等于剩余任务。预注册又允许 `seq_both`，因此 replacement 可以先于目标撤单出现；当前只检查最后成交早于撤单，不检查 replacement 是否在最后成交和撤单之后，可能把预先存在的并行订单解释成重新分配。[预注册](../../PLAN/factor_preregister.yaml#L2871-L2903)

**修正。** 定义明确触发事件：最后一笔成交之后的 terminal cancel，要求 `remaining_after=0`；目标量取该 terminal cancel 的 `remaining_before`，并从生命周期账本核验 `submit_qty-累计成交-先前撤单=remaining_before`。所有 reallocation 子单必须在预注册触发点之后提交。若允许部分撤单，则另命名为 `partial_cancel_reallocation`，目标量只能是本次 `cancel_event_qty`，不能叫“剩余任务”。组候选同样取消单边数量门。

**诊断。** 输出 terminal-cancel 占比、账本平衡误差、replacement 相对最后成交/撤单的时序分类、目标量定义差异、组覆盖率；新增“部分成交 40、terminal cancel 60、子单 20+40”的端到端测试和“非 terminal cancel 不应命中”的反例测试。

### 3.14 `f21_repburst_c`：撤单重挂簇

**精确构造。** 对所有完整边分数 `L`，保留墙钟和事件距离对应核值至少约为 0.01 的边；把每个 `(cancel_order_id,cancel_seq)` 和 replacement 当作二部图节点，对每条保留边做 union-find。包含至少两个撤单节点和两个 replacement 节点的连通分量得分为：边时间分量几何均值、分量新单总量/撤单总量核、边价格分量几何均值三者的几何均值。[连通分量构造](../../因子/algobench/src/algobench/formal_scorers.py#L4392-L4448) [分量累计与得分](../../因子/algobench/src/algobench/formal_scorers.py#L4450-L4525)

**问题。** 连通关系具有传递性，但“时间接近”不具有业务传递性。A 与 B 接近、B 与 C 接近即可把 A 和 C 合入同簇，即使二者相距很远；一个桥接边就能合并两个真实 burst。代码没有限制节点度数、分量时间直径、价格直径或最大规模，也没有先做一对一稀疏化。活跃期候选图因此可能渗流成大分量，分数混入订单到达率和固定手数重复率。仓库合成测试使用完整 `K2,2` 图得到 1，只验证已知图的评分，没有覆盖桥接渗流反例。[现有 burst 测试](../../因子/algobench/tests/test_formal_layer2_scorers.py#L581-L595) 同时，预注册虽写 `match_local_best`，`_burst_evidence` 实际直接遍历全部 scored candidate edges，不调用 local-best；这是登记语义与执行语义的另一处不一致。[预注册](../../PLAN/factor_preregister.yaml#L2970-L3002) [全部边建图](../../因子/algobench/src/algobench/formal_scorers.py#L4438-L4453)

**修正。** 优先在统一 global1to1/mutual-best 稀疏边上建簇；随后同时约束：最小边分数、最大节点度、分量墙钟直径、事件直径、价格跨度、最大节点数和序列一致性。比 union-find 更稳妥的实现是固定宽度滑窗内的 complete-link 聚类，保证簇内任意两动作都不超过阈值。因子应对活动度做条件空值校正或残差化。

**诊断。** 必须输出分量数、节点数 p50/p95/max、边数、最大度、密度、墙钟/事件直径、桥边数、最大分量占全部候选的比例；按订单活动度分桶报告因子，并做保持每秒订单数、side 和手数分布的时间置换。新增链式桥接 `A-B-C` 不应形成超直径簇的测试。

## 4. 横向偏差与失败模式

| 偏差源 | 受影响因子 | 机制 | 最小修正 |
|---|---|---|---|
| replacement 复用 | 全部 pair/group/burst | `local_best` 只约束撤单端 | global1to1/mutual-best 正式口径 |
| 结果导向重匹配 | `f11`,`f13`–`f16`,`f19` | 机制 transform 在归约前执行 | 先冻结身份边，再投影机制 |
| best-of 数量参照 | `f10`–`f21` | 在撤单量/剩余量中择优 | 按业务假设固定参照并分列 |
| 单边数量门阻断组匹配 | `f17`,`f18`,`f20` | 10% 单边门先于组总量 | 专用无数量门 group stream |
| 不同时间/价格层比较 | `f16` | raw `qty_ahead` 不可比 | 同价限制、队列分位与队首维持 |
| 活跃期图渗流 | `f21` | 连通性传递且无直径/度数限制 | 稀疏匹配图、直径与规模上限 |
| 观测锚点早于数据依赖终点 | cancel-first 全体，尤以 `f19` | 一律使用 cancel 锚点 | 每条证据用真实终点动态锚点 |
| 因子族重复检验 | `f10` 三列、`f14/f15`、`f10_both/f12` | 确定性或同构关系 | omnibus/家族检验、合并重复列 |

## 5. 建议的目标架构

### 5.1 第一层：候选与身份匹配

建立两个明确分开的候选流：

1. `pair_candidate_stream`：用于一对一撤单—replacement 身份识别；保留 3 秒时间窗和可观测价格语义，数量参照按预注册业务假设固定；
2. `group_candidate_stream`：用于一拆多、多并一、成交后重分配；取消单边数量门，数量只在组层约束。

pair 流在任何机制打分之前执行 global1to1；输出冻结 `edge_id`、匹配 margin、冲突淘汰原因和候选数。group 流输出冻结 `group_id`，并以全局超图选择避免成员复用。

### 5.2 第二层：同一身份上的机制投影

对同一冻结 pair 计算：

- `repost_link`：纯身份质量；
- `sequence_cf/rf`：序列标签；
- `same_level`、`price_retreat`、`price_aggressive`：价格三分解；
- `queue_same_level_improvement`、`front_retention`：队列分解；
- `marketability`、`execution_speed`：被动转主动分解。

这样 `f13`–`f16`、`f19` 不再各自更换 replacement，机制之间才可比较。

### 5.3 第三层：真实可观测期

每条证据的 horizon anchor 应等于最后一个构造输入的时点：

- cancel-first pair：至少 `max(cancel_ts,replacement_submit_ts)`；
- replace-first pair：cancel 时点；
- group：组内所有必需动作的最晚时点；
- `f19`：replacement 固定执行窗末端；
- `f20`：terminal cancel 与最后一个 reallocation submit 的较晚者。

通用 `factor_observability` 已能依据动态 anchor 与 `H_k` 生成右删失掩码，无需重写聚合层；需要修正的是 scorer 提供的 anchor。[动态 anchor 接入](../../因子/algobench/src/algobench/formal_engine.py#L2267-L2315)

## 6. 实施优先级与验收标准

### P0：先消除会改变“识别对象”的结构性错误

1. 新增结果无关的 global1to1/mutual-best 冻结匹配；
2. 为 `f17/f18/f20` 建立无单边数量门的 group candidate stream；
3. 合并 `f10_both/f12`，或把数量参照固定拆分；
4. 修正 cancel-first 和 `f19` 的动态观测锚点与固定执行窗。

验收要求：

- 任何 replacement 在正式 pair 匹配中入度不超过 1；
- 40+60=100 的 split/merge 端到端通过正式候选生成并得高分；
- `f19` 不使用执行结果改变已冻结 edge ID；
- 距窗口末端相同的完整执行窗样本不存在系统性得分衰减。

### P1：恢复机制解释性

1. `f16` 拆为同价队列改善、价格优先级改善、维持队首；
2. `f14/f15` 在同一边上按市场基准调整后成对报告；
3. `f21` 加度数、直径、规模限制并基于稀疏图建簇。

### P2：稳健性与统计报告

1. 每日输出误匹配 placebo、top1/top2 margin、候选数和图结构诊断；
2. 把 `f10` 三列、`f14/f15` 作为因子族做 omnibus 检验；
3. 报告 local-best 与 global1to1 的 IC、覆盖率和因子值差异，local-best 只作为上界敏感性。

## 7. 当前测试合同的关键缺口

现有测试对单个公式和流式/批式一致性覆盖较好，但以下结构性风险没有被端到端锁住：

1. scorer 测试把 `quantity_gate_fraction` 设为 1.0，并直接构造候选边；正式固定策略是 0.10。因此 `f17/f18/f20` 的组总量已知答案没有经过真实候选门。[测试配置](../../因子/algobench/tests/test_formal_layer2_scorers.py#L50-L87)
2. 匹配测试明确接受 replacement 复用，这是当前行为合同，不是 global 一对一正确性的证明。[匹配测试](../../因子/algobench/tests/test_formal_pairing.py#L360-L377)
3. `f10_both` 与 `f12` 没有同参数相等断言；当前重复关系只能由实现直接推出。
4. `f19` 已知答案没有窗口尾部、固定执行窗或身份匹配冻结反例。[现有 f19 测试](../../因子/algobench/tests/test_formal_layer2_scorers.py#L556-L579)
5. `f21` 只有紧密 `K2,2` 正例，没有单桥合并两个远簇、超直径分量或活动度渗流反例。[现有 burst 测试](../../因子/algobench/tests/test_formal_layer2_scorers.py#L581-L595)

在上述测试补齐之前，现有因子可以用于探索性排序和机制可视化，但不应被表述为已稳健识别真实撤单重挂、拆单、并单或 burst 的独立因果证据。

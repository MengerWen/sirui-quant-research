# 因子计算前的方法判定

日期：2026-10-25。适用于深市、沪市正式因子库及其后续定参。

判定只看两点：逻辑是否一致，测量是否有效。按项目规则，判定不读取收益、标签或 IC。下文各项依据的是当前代码、完整 Git 历史及所引文档；实施与验收见 [实施计划](../PLAN/2026-10-25-pre-factor-method-corrections.md)。

## 1. 保持不变的设计

1. **六个通用核跨用途共用。**
   - θ_wall、θ_events 同时用于生命周期、配对、链、补量和响应；θ_bbo 同时用于本方和对手方 BBO 距离；θ_qty 用于各种数量参照。
   - 依据：[8/28 旧因子修改 idea](../reports/2026-08/2026-08-28-旧因子修改idea.md) §1.1、§1.4；[9/8 执行合同](2026-09-08-old-factor-bank-execution-contract.md)第 1 条。
   - 不按各使用者自身的距离分布改估或拆分这些尺度。[8/31 时间尺度重审](../reports/2026-08/2026-08-31-新定标下旧因子时间尺度重审.md)的角色拆分建议不纳入。
2. **由 θ 派生的连接门和观察期限保持原公式。** 依据是 7/16 预注册的 `HorizonSpec` 和 8/28 §1.5(3)。唯一例外是第 3 节的 f26/f27。
3. **深市第六核维持现状：** 继续在特殊/可成交通道的正 gap 上估计（7/27 计划 §1.5、§2；8/28 §1.2）。

## 2. 特殊/可成交通道的价格相似度

**正式定义：** S_p = `positive_exponential_decay(g, theta=θ_mkt)`。
- g 为候选流中的 `special_marketability_tick_gap`；市价单和 V 单的 g=0，S_p=1。
- 门控和接受集合不变。`replacement_marketability` 只保留门控与审计用途。

**判定理由：** 现行实现按 θ=1 计算（`formal_pairing.py:3019`，`formal_candidate_gates.py:218`），与以下规定都不符：
- 7/27 计划 §1.5：S_p=M_new，且 θ_mkt 冻结；
- 7/29 Xq10 计划 B3："保留 `exp(-tick_gap/theta_marketability_ticks)`"；
- 8/28 §1.2：θ_mkt 是该分支的核；
- 7/16 原则："候选尺度无关，打分时才施加冻结 θ"。

没有查到任何改变这项规定的决定，因此判为实现偏差。两个市场的代码同时修正。

## 3. f26/f27 改为 v2

**正式登记改为 v2，两个市场同时生效。** v1 只留在历史登记中用于复现，做法与 f03、f30、f40 的 v2 惯例一致。命名：
- 参数集身份为 `params_set26b`、`params_set27b`，只登记下文列出的结构常数；
- matching 维度为 `match_mutual_best`，sequence 维度沿用 v1，score 维度为 `score_v2`。

v2 定义：

1. **节点：** 与 v1 相同，即 `build_aggressive_clusters` 提取的正式主动节点。数量 q 取节点的 `submit_qty`（沪市公开输入即 Qv）；q 必须是正整数，否则该节点不建连接。
2. **候选连接 i→j：** 同时满足以下条件：
   - 同侧；
   - j 的 `aggressive_first_seq` 严格大于 i；
   - 0 ≤ Δt ≤ 3.11 秒，Δt 取两节点 `aggressive_first_ts` 之差，按整数纳秒比较，含等号；
   - 10·|q_j−q_i| ≤ min(q_i,q_j)，用整数精确比较；
   - 不设消息数硬门。
3. **边分：** s = sqrt(exp(−Δt/θ_wall)·exp(−Δn/θ_events))·exp(−|ln(q_j/q_i)|/θ_qty)。
   - Δn = max(seq_j−seq_i−1, 0)；时钟沿用 v1，深市为原始频道序号，沪市为 Q_equity。
   - θ 取该市场的通用核，p=1。
4. **匹配：** 使用 `match_candidate_edges(mode="mutual_best")`。前驱映射到 cancel 侧（`cancel_order_id`、`cancel_seq`=前驱 `aggressive_first_seq`），后继映射到 replacement 侧（`replacement_order_id`、`replacement_submit_seq`=后继 `aggressive_first_seq`），`abs_delta_t_seconds`=Δt。同分时的顺序沿用 `_ordered_edges`。
5. **链：** 取匹配边的连通分量。每个节点至多一个前驱、一个后继，所以链都是路径；未匹配的节点自成单节点链。
6. **统计与评分：** 与 v1 共用统计正文，以及 `score_aggressive_burst`、`score_child_execution_sequence` 的公式。
   - `edge_time_quality_mean` 取各匹配边上 sqrt(K_wall·K_event) 的均值；
   - θ_chain_length=1、c_depth_consumption=1、c_state_response_ratio=1 不变。
7. **观察：** 锚点为 `cluster_end_ts`，与 v1 相同；期限固定为 3.11 秒；复用 `factor_observability`，采用严格边界：锚点 < 窗口结束 − 期限。输入窗口右开，而候选连接包含 Δt=3.11 秒，因此等号处不能证明完整链已闭合。此严格边界仅适用于 f26/f27 v2，其余因子保持原比较规则。
8. **不新增需要定参的参数。**

**判定理由：**
- **与登记原意不符。** 原意是"局部同方向可成交订单簇"和"紧密、数量稳定的切片簇"（《最初构建因子》§4 因子 26；10/20 tiers v2 LC020）。v1 只按时间相邻连接，活跃股整窗连成一簇：10/25 实测沪市 96.9%、深市 Q 93.5% 的主动节点处在右开簇中，原定义保留的 f26 计数分子只有 3.4% 和 12.9%。
- **数量门对应原意。** 把"子单数量呈切片"从评分项前移为连接条件，与原意一致。
- **为什么用 mutual_best：** 它严格一对一，只依赖两端 3.11 秒内的事实，所以在截止时可以判定链是否闭合。local_best 允许多个前驱共用一个后继，会重新连成大簇；global1to1 依赖未来的边，截止时无法判定闭合。
- **为什么用 3.11 秒和 10%：** 这两个是项目已登记的配对结构常数。核权重沿用通用核，符合 8/28 的规定。期限改为显式结构常数，不再由 θ_wall×ln(100) 隐式派生。

## 4. 沪市第六核

**沪市采用 `public-entry-v1`：** 对 `has_public_add && visible_initial_quantity==0` 的订单，取首个公开动作之前的对手盘口距离，每单取一次；只用正距离，按股票日 → 日期 → 全期三级中位数估计，θ=m/ln2。

**估计对象与深市不同，作为公开定义的适配登记。** `bbo-reference-v1` 只用于复现 10/24 pilot。

**判定理由：**
- 沪市 v5 把特殊通道改成了经济动作通道：纯成交可成交性为 1，特殊通道价格相似度为 1（10/20 tiers v2 §P_pair）。深市的估计对象在沪市结构性缺失。
- B 正是沪市公开定义评价显示单可成交性的总体（M_disp、act）。它是独立观测，几乎每个有挂单的股票日都有支持。
- θ_bbo 派生只是给另一个核换了标签，10/24 pilot 自己也注明那"不是独立观测"。

## 5. 已完成的修正

- 10/25 诊断 C 的单位错配已修正（`50d61e1`），报告已加更正说明（`0b5556d`）。C 不作为决策依据，不重跑。
- act 路径测试夹具已补齐报价单位（`fd1af40`）。

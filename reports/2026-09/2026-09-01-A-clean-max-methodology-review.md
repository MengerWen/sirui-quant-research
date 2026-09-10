# `A_clean_max` 方法论审查

## 1. 结论

被审意见总体合理，可以作为当前阶段的版本决策基础，但不能原样执行。最稳妥的当前方案是：

$$
\boxed{
\text{修正底层 scorer}
+\text{冻结清洁成员集}
+\text{保留 max 主聚合}
+\text{把复杂共识留作离线 challenger}
}
$$

这不是因为 `max` 在统计上优于定标 noisy-OR，而是因为当前证据只足以支持一个定义清楚、无训练参数、可完整复现的“最强算法行为代理”，尚不足以支持已定标、已修正依赖的多机制联合代理。完整 noisy-OR 仍有明确研究价值，但目前不具备正式发布所需的参数身份、经验验收和增量价值证据。

需要同时修正五点：

1. `A_clean_max` 仍假设不同 scorer 的数值可以直接比较；清理成员不能自动解决尺度异质性和族规模效应。
2. 只要底层 scorer 或成员集合改变，`A_clean_max` 就是新的 A；所有读取 A 的 L3/L4/L5 正式结果仍须统一重算。可以暂缓为 challenger 重算整条链，但不能在采用 `A_clean_max` 后复用 legacy 下游值。
3. $\tau_k$ 不进入 `f54`；它进入 `f55` 和 `f134`。`f54` 的未定项是 $h_j$、依赖组、$\beta$、$q_k$、$\alpha$ 及可观察性合同。
4. 固定 v3 配置后，同一输入会得到确定的数值；它不是“无法计算”。准确说法是：v3 给出了一个可计算但未获科学批准的 canary 实例，而不是目标文档所要求的最终定标实例。
5. “Rank 相关高于 0.95”只能作为一个诊断，不足以单独证明两个构造可互换，也不足以单独决定是否升级。

因此，最终判断为：**方向正确、主要建议可采纳，但必须补上尺度、可观察性、版本身份和下游重算约束，并把 0.95 相关阈值改成多条件升级门。**

## 2. 本地规格与实现核验

### 2.1 目标文档确实尚未给出可发布的 `f54` 实例

目标文档把第 20 节称为“最终决定”，并规定逐 scorer 映射、依赖组、族内 noisy-OR、族级映射和跨族 noisy-OR（[第 1092—1108 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-08/2026-08-28-旧因子修改idea.md:1092>)）。其订单级结构为：

$$
z_{ij}=h_j(s_{ij}),
$$

$$
G_{ik}
=1-(1-Z_{ik,(1)})
\prod_{r=2}^{m_k}(1-\beta_{kr}Z_{ik,(r)}),
\qquad
\widetilde G_{ik}=q_k(G_{ik}),
$$

$$
U_i
=1-(1-\widetilde g_{i,(1)})
\prod_{r=2}^{4}(1-\alpha_r\widetilde g_{i,(r)}).
$$

这些定义见 [第 1110—1144 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-08/2026-08-28-旧因子修改idea.md:1110>) 和 [第 1150—1176 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-08/2026-08-28-旧因子修改idea.md:1150>)。文档随后明确要求预注册并冻结全部函数、折扣和阈值，同时说明共识参数尚待定标（[第 1337—1356 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-08/2026-08-28-旧因子修改idea.md:1337>)）。

因此，目标文档目前完整定义了拓扑、边界性质和验收要求，却没有实例化最终参数 bundle。若把它当作研究设计，这是合格的参数化规格；若把它当作已经冻结的正式因子定义，则不完整。相同的原始 scorer 面板在不同合法的 $h,q,\alpha,\beta$ 下会得到不同的 `f54`。

### 2.2 $\tau_k$ 不是 `f54` 的输入

目标文档中的 `f54` 公式不含 $\tau_k$（[第 1150—1176 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-08/2026-08-28-旧因子修改idea.md:1150>)）。$\tau_k$ 用于把四个定标族分数转为有效族指示，从而定义 `f55`（[第 1178—1201 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-08/2026-08-28-旧因子修改idea.md:1178>)），并用于 `f134` 的阈值以上证据余量（[第 1249—1286 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-08/2026-08-28-旧因子修改idea.md:1249>)）。

所以“`f54` 依赖 $h,q,\alpha,\beta,\tau$”应改为：

> `f54` 依赖 $h$、依赖组、$\beta$、$q$、$\alpha$ 和可观察性合同；$\tau$ 只影响共识套件中的 `f55/f134`。

这不改变“最终 `f54` 尚未定标”的核心结论。

### 2.3 v3 是确定的结构 canary，不是最终定标

v3 配置明确写有 `calibration_status: research_canary`、`scorer_transform: identity_v1` 和 `unapproved_default: true`（[v3 第 12—21 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/PLAN/factor_preregister_intraday_open5m_count_proxy_v3.yaml:12>)）。它还设置：

- 四族 `within_family_increment_budget` 均为 1；
- 四族 `family_power` 均为 1；
- 四族 `family_threshold` 均为 0.5；
- `cross_family_increment_budget` 为 1。

见 [v3 第 62—67 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/PLAN/factor_preregister_intraday_open5m_count_proxy_v3.yaml:62>)。

源码只接受 `identity_v1`，即 $h_j(s)=s$（[formal_consensus.py 第 63—75 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_consensus.py:63>)、[第 166—173 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_consensus.py:166>)）。`family_power=1` 使族级映射也是恒等。排名折扣由

$$
d_{r\ge2}=\min\left(1,\frac{B}{m-1}\right)
$$

生成（[formal_consensus.py 第 157—183 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_consensus.py:157>)），并在族内和跨族直接进入乘积公式（[formal_proxy_bank.py 第 301—330 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_proxy_bank.py:301>)）。

据此可直接推算：若四族分数均为 0.8，v3 的跨族次强折扣均为 $1/3$，则

$$
U=1-(1-0.8)\left(1-\frac{0.8}{3}\right)^3
\approx0.921126.
$$

clean max 为 0.8；若跨族预算设为 0，结果也是 0.8；若预算设为 3、即普通 noisy-OR，结果为 0.9984。v3 的 0.921126 是确定的，但“预算为何等于 1”尚无定标证据。这正是“可运行”和“已定标”之间的区别。

在所审 loader/reducer 路径中，`calibration_status` 只要求非空，`unapproved_default` 只做布尔类型校验（[formal_consensus.py 第 63—75、130—150 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_consensus.py:63>)）；测试还明确用 `unapproved_default=True` 生成并发布 `f54-f57/f134` 数值（[test_formal_consensus_scheme_b.py 第 125—189 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/tests/test_formal_consensus_scheme_b.py:125>)）。这说明这些字段在当前 reducer 路径中是身份和审计信息，不是正式发布的拒绝门。

### 2.4 v3 成员身份也未追上目标文档

目标文档要求使用修改后的 `score_v2`、拆分后的四个 `f16` 成员和最终清理后的 L/P/C/R 清单（[第 1322—1331 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-08/2026-08-28-旧因子修改idea.md:1322>)），并要求新增 eventmatch/targetrepair 模板进入 R 后重算共识（[第 3035—3041 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-08/2026-08-28-旧因子修改idea.md:3035>)）。

v3 仍登记旧的 `f16_queueimp_c`，没有四个拆分后的 `f16`，也没有第 27 节新增模板（[v3 第 31—60 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/PLAN/factor_preregister_intraday_open5m_count_proxy_v3.yaml:31>)）。因此，即使接受 v3 的临时折扣，它也不是目标文档最终成员集上的实例。

## 3. `max` 与 noisy-OR 的方法论边界

### 3.1 `max` 可以是严谨的操作性定义，但不会自动获得实证效度

Zadeh 的原始模糊集合定义以成员度的最大值定义并集，因此把 `max` 称为 fuzzy OR 在数学上成立（[Zadeh, 1965](https://doi.org/10.1016/S0019-9958(65)90241-X)）。但这只说明聚合算子与“取最强成员度”的语义一致，并不证明各 scorer 的 0.7 具有同一种成员度含义，也不证明它识别了真实算法订单。

`max` 的优点与当前目标高度匹配：

- 幂等：复制 scorer 不会提高 A；
- 不累加同一动作触发的多项证据；
- 每张订单可追溯到 winner scorer 和 family；
- 无额外拟合参数，历史复现和版本冻结简单；
- 若构念明确定义为“最强行为证据”，它没有遗漏该构念要求的信息。

但 `max` 仍有两个未被成员清理消除的问题。

第一，同为 $[0,1]$ 不等于尺度可比。一个宽松 scorer 的 0.8 和一个稀有 scorer 的 0.8 可能有完全不同的背景频率。目标文档引入 $h_j$ 的理由正是这一点（[第 1112—1118 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-08/2026-08-28-旧因子修改idea.md:1112>)）。noisy-OR 需要可比输入，跨 scorer 的 raw max 同样需要可比输入；后者只是把该假设留在定义里，没有估计它。

第二，成员数会改变纯噪声最大值。若同族空分数独立同分布、CDF 为 $F$，则

$$
\Pr\left(\max_{1\le j\le m}S_j\le x\right)=F(x)^m.
$$

对 $0<F(x)<1$，$m$ 越大，最大值越容易进入上尾。相关性会改变幅度，但不会让成员数和依赖结构自动无关。Šidák 的原始多重比较结果提供了同类乘积关系的正式基础（[Šidák, 1967](https://doi.org/10.1080/01621459.1967.10482935)）。因此，`A_clean_max` 是低复杂度基线，不是已经消除族规模偏差的最终统计解。

### 3.2 noisy-OR 的理论优势是真实的，但当前输入不满足概率解释条件

标准 noisy-OR 来自多个原因通过独立因果机制产生共同结果的概率模型；Heckerman 和 Breese 的原始论述明确把机制独立作为模型结构的一部分（[Heckerman and Breese, 1996](https://doi.org/10.1109/3468.541341)）。本项目的 $s_j$、$z_j$ 和 $\widetilde G_k$ 是行为评分或空模型相对证据，不是已识别的“该独立机制成功触发算法订单”概率。因此：

$$
1-\prod_j(1-z_j)
$$

在本项目中首先是一个满足单调性、多证据奖励和 $[0,1]$ 边界的评分器，不是由概率公理直接推出的真实算法并集概率。目标文档已经正确承认这一限制（[第 1118 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-08/2026-08-28-旧因子修改idea.md:1118>)、[第 1164 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-08/2026-08-28-旧因子修改idea.md:1164>)）。

此外，当前代码先按订单内强弱排序，再对第二名及以后施加排名折扣（[formal_proxy_bank.py 第 301—330 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_proxy_bank.py:301>)）。这种对称、低参数的结构适合控制总增量预算，却不能表达稳定的族对或组对依赖：某日的第二强可能是 L，另一日可能是 R，同一个 $\alpha_2$ 并不对应同一种依赖关系。故在实际联合空分布完成验收前，“依赖修正”只能解释为一种结构性正则化目标，而不能解释为已经估计出的依赖模型。

### 3.3 没有真实标签不否定所有定标，但严格限制可声称的对象

概率校准要求预测概率与已实现结果的经验频率一致；现代概率分类校准的正式定义同样以 realized outcomes 为参照（[Vaicenavicius et al., 2019](https://proceedings.mlr.press/v89/vaicenavicius19a.html)）。这里只有 scorer 联合分布 $P(S)$，没有真实算法身份 $Y$。仅凭 $P(S)$ 无法识别 $P(Y=1\mid S)$：可以为同一个 $P(S)$ 指定两个不同的条件标签机制，观察到的 scorer 分布完全相同，真实后验却不同。

这意味着：

- 不能把 $h_j(s)$、$q_k(g)$ 或 $U_i$ 称为真实算法概率；
- 可以把 $h_j$ 定义为“相对于预注册行为空模型的稀有度映射”；
- 可以在联合空模型下控制各 scorer/族的背景尾率和多重性；
- 科学性取决于空模型是否保留了应保留的市场结构、是否打破了目标机制，而不是公式是否复杂。

因此，学长关于“无标签时新版不是算法概率”的判断正确；但若进一步推断“无标签定标没有科学价值”，则过强。它仍可改善背景可比性，只是改善对象是空模型相对证据，不是真实身份概率。

### 3.4 复杂度确实增加研究自由度

$h$ 的空模型、分层与插值，依赖组，$\alpha/\beta$，$q$，训练区间和升级标准都可成为选择维度。Simmons、Nelson 和 Simonsohn 的模拟与实验表明，未事先固定的分析选择会显著放大假阳性风险（[Simmons et al., 2011](https://doi.org/10.1177/0956797611417632)）。在金融时间序列中，White 将重复使用同一数据进行模型搜索明确识别为 data snooping，并要求比较过程把搜索本身纳入推断（[White, 2000](https://doi.org/10.1111/1468-0262.00152)）。

这支持“复杂 A 必须预注册、时间分段、保留真正未触碰的持有期”的意见，也支持当前不以大量候选 noisy-OR 配置反复看 IC 后挑赢家。它不支持完全禁止探索；正确做法是把探索候选和最终确认数据分开，并记录实际尝试的全部候选。

## 4. 对被审意见的逐项评价

| 意见 | 评价 | 必要修正 |
|---|---|---|
| 先修正底层 scorer 的事件归因 | **同意，优先级最高。** 当前文档已指出 `f03-f07` 的时间锚点、撤量和成交状态不在同一事件时点（[第 9—18 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-08/2026-08-28-旧因子修改idea.md:9>)）。任何聚合器都会传播输入错误，max 尤其直接继承最高错误分。 | 修正版需新 specification/hash；不能只改显示名称。 |
| 从 A 移除 `f02` | **同意。** `f02` 描述最终撤单比例，普通全撤即可得 1，进入 max 会机械主导（[第 156—182 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-08/2026-08-28-旧因子修改idea.md:156>)）。 | 保留为描述性基线不等于把它当负对照；仍须限制解释。 |
| 移除 ctrl | **同意。** 当前 legacy 代码确实把 `c01-c03` 放进 C 族（[formal_proxy_bank.py 第 45—64 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/formal_proxy_bank.py:45>)），文档也说明其控制身份和正向算法身份冲突（[第 1649—1660 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-08/2026-08-28-旧因子修改idea.md:1649>)）。 | placebo/置换应保留为验证产物，而非正式 A 成员。 |
| 删除确定性支配或复制成员 | **同意治理目标，但数值收益需准确表述。** 若 $s_a\le s_b$ 对所有订单严格成立，则从同一个 max 删除 $s_a$ 不改变 A；复制 scorer 也不改变 max。 | 其价值主要是清单清晰、winner/tie 审计和防止未来改用累加器时重复计权。若删除后 A 改变，说明“确定性支配”假设或实现并不成立。 |
| 保留 max，形成 `A_clean_max` | **有条件同意，推荐为当前主规格。** 它与“每单最强行为证据”构念一致，并显著降低参数与维护成本。 | 必须承认 raw scale 可比性和成员数效应仍未解决；解释不得升级为算法概率或真实算法关注度。 |
| 暂缓完整定标 noisy-OR | **同意当前排序。** v3 只有结构 canary，尚无最终参数、最终成员和发布验收。 | 应保留为 challenger，不应把暂缓写成永久否决。 |
| `f55-f57/f134` 先作诊断 | **同意。** `f55/f134` 依赖未冻结阈值，`f56/f57` 依赖未冻结族映射。 | 诊断输出也应带参数身份，不应进入正式候选筛选造成隐性多重试验。 |
| 新 eventmatch/targetrepair 先独立发布、不进入 A | **同意作为分阶段决定。** 新模板与旧 R scorer 共享事件和边，直接进入共识会立即扩大依赖审计与重算闭包。 | 这与目标文档第 27.6 节不同，必须形成新的显式 registry 决定，不能让文档、配置和代码各自保留不同口径。 |
| 不升级 A 就不用重算 L3/L4/L5 | **不同意。** 采用修正 scorer、删除 `f02/ctrl` 和冻结新成员后，A 已经改变。 | 正式采用 `A_clean_max` 时必须重算所有直接或间接读取 A 的下游；目标文档也明确要求 A 变化后统一重算（[第 1333—1335 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-08/2026-08-28-旧因子修改idea.md:1333>)）。 |
| Rank 相关高于约 0.95 即基本无需升级 | **可作启发，不可单独决策。** 高相关不等于尾部排序、绝对值或经济用途一致。 | 必须联合尾部重合、排序迁移、增量预测、暴露控制和持有期稳定性。Bland 与 Altman 已系统说明相关性不能替代方法一致性评价（[Bland and Altman, 1986](https://doi.org/10.1016/S0140-6736(86)90837-8)）。 |

## 5. 推荐冻结的 `A_clean_max` 合同

### 5.1 订单级与股票日定义

设 $\mathcal K_{clean}$ 为冻结的清洁 scorer specification 集合，$M_{ij}$ 表示 scorer $j$ 对订单 $i$ 可观察。第一版建议使用与目标共识一致的严格完整可观察合同：

$$
M_i=\prod_{j\in\mathcal K_{clean}}M_{ij},
$$

$$
\boxed{
A_i^{clean\_max}
=M_i\max_{j\in\mathcal K_{clean}}s_{ij}^{final}
}.
$$

方向输出继续使用同一个全订单分母：

$$
F_{clean\_max}^{buy}
=\frac1{N_{all}}
\sum_{i:\,side_i=buy}A_i^{clean\_max},
$$

$$
F_{clean\_max}^{sell}
=\frac1{N_{all}}
\sum_{i:\,side_i=sell}A_i^{clean\_max}.
$$

若严格交集 coverage 不可接受，不能在运行时临时忽略缺失 scorer；应预注册少数缺失模式及各自身份，或明确采用 $\max_j(M_{ij}s_{ij})$ 并承认不同订单实际运行了不同成员子集。无论采用哪一种，未观察与观察到零都必须在 telemetry 中可区分。目标文档对这一点已有明确要求（[第 1146—1148 行](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-08/2026-08-28-旧因子修改idea.md:1146>)）。

### 5.2 成员规则

$\mathcal K_{clean}$ 至少满足：

- 只含完成事件归因修正并有冻结 specification/hash 的 scorer；
- `f02`、全部 ctrl、已删除因子不进入；
- `f04_fastcancel_3s` 等与正式成员存在确定性支配关系、会使较快尺度永远无法成为 winner 的宽尺度版本不进入；
- 新 eventmatch/targetrepair 在独立验收前不进入；
- 同一事实的别名、复制输出和仅投影不同的列不重复进入；
- 成员增删一律形成新 registry revision，不在历史运行中漂移。

`max` 跨族直接取最大，与“先算四个族内 max、再跨族 max”数值等价；仍应保存四族中间最大值，以审计族规模、主导集中度和新增 scorer 的影响。

### 5.3 解释与命名

正式解释应限定为：

> 在冻结清洁 scorer 集合中，该订单表现出的最强算法行为代理证据。

不得解释为：

- 订单为算法订单的概率；
- 至少一个算法机制真实存在的概率；
- 多机制共识强度；
- 已经识别的机构关注度。

若继续复用 `f54_algo_union_strength` 逻辑号，registry 至少应写入新的 `definition=clean_members_strongest_evidence_max_v1`、scorer specification 清单/hash、可观察性合同和聚合版本。更清楚的命名是 `algo_strongest_clean_evidence`；是否保留 `f54` 编号是库存治理问题，不应掩盖定义已经换版。

### 5.4 必备遥测

每张订单或可汇总审计产物至少保存：

- winner scorer、winner family、runner-up scorer/family；
- 第一与第二强分数及 winner margin；
- 并列率、非零率、饱和率；
- 每个 scorer/family 成为 winner 的比例和 HHI；
- scorer、family、完整 A 的 coverage 及缺失原因；
- leave-one-scorer-out、leave-one-family-out 的值变化；
- A 与订单数、撤单率、成交率、流动性、距 BBO、订单类型的暴露。

这些遥测既检验宽泛 scorer 是否重新支配，也为是否值得进入 calibrated max 或 noisy-OR 提供证据。

## 6. 低成本但可识别问题来源的 challenger 设计

只比较 raw clean max 与完整 noisy-OR，会把“尺度定标”和“多证据奖励”两种变化混在一起。更有辨识力的离线消融是：

| 规格 | 目的 | 是否进入当前正式链 |
|---|---|---|
| `A0_legacy_max` | 只作历史桥接，量化 `f02/ctrl/旧 scorer` 的影响 | 否 |
| `A1_clean_raw_max` | 当前主规格，隔离 scorer 修正与成员清理 | 是 |
| `A2_clean_calibrated_nested_max` | 引入冻结 $h_j$，再用族内联合空分布定标各族最大值；检验尺度与有效成员数是否实质改变结果 | 否，challenger |
| `A3_calibrated_dependency_noisy_or` | 在 A2 基础上再检验多机制增量是否有价值 | 否，challenger |

`A2` 保留 max 拓扑，可写为

$$
z_{ij}=h_j(s_{ij}),\qquad
G_{ik}=\max_{j\in\mathcal K_k}z_{ij},\qquad
\widetilde G_{ik}=q_k(G_{ik}),\qquad
A_i^{A2}=\max_k\widetilde G_{ik}.
$$

其中 $q_k$ 直接使用该族联合空样本中“族内最大值”的分布定标，因此吸收成员数与联合依赖对最大值分布的影响；若还要求最终四族最大值具有统一空尾率尺度，可再对 $A_i^{A2}$ 冻结一次联合空映射。该方案不需要 noisy-OR、$\alpha$、$\beta$ 或 $\tau$，但仍依赖可辩护的空模型。

这四个规格能分别回答：

1. 结果变化来自输入修正，还是聚合形式；
2. raw scorer 尺度异质性是否足以改变 winner 和股票日排序；
3. 第二、第三机制证据在控制最强定标证据后是否仍有稳定增量。

离线 challenger 只需计算订单级 A、buy/sell 直接聚合和诊断，不需要先重构全部 L3/L4/L5。只有 challenger 被正式采用时，才启动完整下游重算。

### 6.1 比较指标

不能只使用一个全样本 Rank 相关。至少冻结：

- 按日 Spearman、Kendall 及其分布，而非只报 pooled 值；
- top/bottom 5%、10% 的重合率和 rank transition matrix；
- 订单级与股票日级的差值分布、尾部差值和饱和率；
- winner/family 集中度、第二强 margin、族对共现；
- 跨年份、板块、流动性层、side 和市场状态的稳定性；
- 对订单数、撤单率、成交率、流动性等暴露控制后的增量 IC/分组收益；
- 交易成本、换手和极端日期敏感性；
- coverage 与缺失模式变化。

### 6.2 升级门

完整 noisy-OR 只有同时满足以下条件才进入正式候选：

1. `A1` 或 `A2` 长期被少数 scorer/family 支配，且不是该构念预期的真实集中；
2. 第二、第三定标族证据在控制最强族和活动度/流动性暴露后仍有稳定增量；
3. 参数、空模型、依赖组和训练区间在查看确认期收益前已经冻结；
4. 在未参与参数拟合或架构选择的日期块上，A3 的增量方向、幅度和尾部表现稳定；
5. 改善不是从已尝试的许多参数组合中挑出的偶然最优；
6. 增量价值足以覆盖正式全历史重算、版本隔离和后续成员变化时的重新定标成本。

“按日 Rank 相关长期高于 0.95”可以作为不升级的一个支持条件；还必须同时满足尾部重合高、增量预测接近零、暴露结构未改善和跨状态无稳定差异。反过来，相关低于 0.95 也不自动支持升级，因为差异可能只是错误定标或不稳定噪声。

若 A2 相对 A1 明显改善尺度支配，而 A3 相对 A2 没有稳定增量，最合理的中间终点是“定标后的 clean max”，不是完整 noisy-OR。这比在 raw max 与全套复杂 A 之间做二选一更能控制工程成本。

## 7. 最终决策建议

### 现在执行

1. 修正并冻结底层 scorer 的最终 specification。
2. 冻结 `A_clean_max` 成员、可观察性、方向分母、winner 遥测和 hash。
3. 将其解释为“最强清洁算法行为代理”，不使用概率语言。
4. v3 继续保持 `research_canary`，不得作为已定标正式 A 的证据。
5. `f55-f57/f134` 暂作带身份的研究诊断；新 eventmatch/targetrepair 先独立验收。
6. 正式发布 `A_clean_max` 时统一重算所有读取 A 的 L2/L3/L4/L5 依赖。

### 暂不执行

1. 不把 identity、统一 0.5 阈值和预算 1 提升为科学定标结论。
2. 不先实现大量 $h/q/\alpha/\beta/\tau$ 候选，再按同一批收益挑选最好版本。
3. 不因公式更复杂就宣称构念效度或预测能力更高。
4. 不把 legacy 下游结果改名后挂接到新的 `A_clean_max`。

综合来看，被审意见抓住了最重要的决策原则：**先提高证据本身的正确性，再决定是否需要更复杂的证据合成。** 当前最科学的选择不是宣称 `max` 已经解决全部统计问题，而是把它冻结为一个边界清楚、可审计、可被 challenger 推翻的主规格；只有样本外证据证明多机制联合信息具有稳定增量时，才承担完整 noisy-OR 的工程和维护成本。

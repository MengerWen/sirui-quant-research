# 已有非参照因子族与第一批已登记变体

生成日期：2026-10-31。生成依据 commit：`cf028c18e2171d4e60440b379d6b393cb1ca3b48`（origin/main 已提交快照）。

本快照共有 35 个非参照族，13 个族含 variants，共 66 个变体条目，其中 49 个未标剔除、17 个带 dropped_reason；全部保留原定义及已登记的剔除原因。未提交或未推送的改动不属于本快照。

按族 ID 排列。元数据、logic.observation、computed_forms 与变体 definition 均从提交中的 families/*.yaml 转写，不改写逻辑或定义。observation 保留完整原文；变体定义直接复用 definition 作为一句话定义，不另行概括。参照族不在本文件重复，现有 344/340 列说明复用 p1a-dimensions.md 开头列出的两个第 2 轮文件。

用途：为 GPT 对照已有观测对象和机制提供材料，避免重复提出族；本材料不作新的合并或取舍判断。

## FAM-ACTIVITY-ATTENTION-001 · 前日异常换手的注意力延续

来源：[research/factor-candidates/families/FAM-ACTIVITY-ATTENTION-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-ACTIVITY-ATTENTION-001.yaml)。

### 登记字段

```yaml
family_id: FAM-ACTIVITY-ATTENTION-001
dimension_id: DIM-PREV-ACTIVITY
name: 前日异常换手的注意力延续
route: B
role: predictor
scope: stock
computed_forms:
- raw
- vs_prior_window
- ts_zscore_own_history
- cs_rank
- industry_relative
status: reviewed
```

### observation 原文

> 先用单边成交股数除以当日可用流通股本得到历史日换手；主量为T-1换手除以T-21至T-2的20日平均换手。历史至少15个有效交易日，停牌日剔除，分母为0或股本不可知时缺失；不混用总股本与流通股本，也不用今日最终换手。基准不含T-1，以免事件自身压低异常程度。

### 第一批已登记变体

- `VAR-ACTIVITY-ATTENTION-001-01`：历史日换手=单边成交股数/当时可知流通股本；主量=T-1换手/T-21至T-2的20日平均换手，停牌剔除，至少15个有效日；分母为0或股本不可知时缺失。
- `VAR-ACTIVITY-ATTENTION-001-02`：T-1单边成交股数除以T-1当时可知流通股本的原始日换手；股本不可知或非正时缺失。
- `VAR-ACTIVITY-ATTENTION-001-03`：历史日换手=单边成交股数/当时可知流通股本；主量=T-1换手/T-21至T-2的20日平均换手，停牌剔除，至少15个有效日；分母为0或股本不可知时缺失。；减去当时已公开且已生效的行业内剔除本股后的同口径中位数。 行业相对及自身历史标准化均先对正的主量取自然对数；非正值缺失。 行业相对值减去当时已公开且生效的行业内、剔除本股后的同口径中位数。
- `VAR-ACTIVITY-ATTENTION-001-04`：历史日换手=单边成交股数/当时可知流通股本；主量=T-1换手/T-21至T-2的20日平均换手，停牌剔除，至少15个有效日；分母为0或股本不可知时缺失。；减去截至T-1最近60个同口径观测的均值并除样本标准差，至少40个有效值、标准差为0时缺失。 行业相对及自身历史标准化均先对正的主量取自然对数；非正值缺失。 历史基准为截至T-1的前60个同口径观测、至少40个有效值、样本标准差；不足或标准差为0时缺失。

## FAM-ACTIVITY-CAPACITY-001 · 历史正常成交容量

来源：[research/factor-candidates/families/FAM-ACTIVITY-CAPACITY-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-ACTIVITY-CAPACITY-001.yaml)。

### 登记字段

```yaml
family_id: FAM-ACTIVITY-CAPACITY-001
dimension_id: DIM-PREV-ACTIVITY
name: 历史正常成交容量
route: A
a_question:
- Q2
role: conditioner
scope: stock
computed_forms:
- raw
- ratio_to_float_cap
- cs_rank
- industry_relative
- ts_zscore_own_history
status: reviewed
```

### observation 原文

> 报告a：
> 主量为截至T-1过去20个交易日的日成交额均值，停牌日不作零容量，至少15个有效交易日，否则缺失；使用实际人民币成交额。按流通市值缩放、历史相对异常和不同历史窗口均作本族变体，不再独立建族。
>
> 报告b：
> 过去若干交易日的日均成交额、换手率和成交笔数，以及它们相对股票自身历史的水平；核心不是单独看市值，而是看正常可交易容量。

### 第一批已登记变体

- `VAR-ACTIVITY-CAPACITY-001-01`：截至T-1过去20个交易日实际人民币日成交额均值ADV20；剔除停牌/无效日，至少15个有效日，否则缺失。
- `VAR-ACTIVITY-CAPACITY-001-02`：ADV20除以T-1已知流通市值（T-1未复权收盘价×当时已生效流通股本），有效日条件沿主量；市值缺失或为0时缺失。
- `VAR-ACTIVITY-CAPACITY-001-03`：截至T-1过去20个交易日实际人民币日成交额均值ADV20；剔除停牌/无效日，至少15个有效日，否则缺失。；减去当时已公开且已生效的行业内剔除本股后的同口径中位数。 行业相对及自身历史标准化均先对正的主量取自然对数；非正值缺失。 行业相对值减去当时已公开且生效的行业内、剔除本股后的同口径中位数。
- `VAR-ACTIVITY-CAPACITY-001-04`：截至T-1过去20个交易日实际人民币日成交额均值ADV20；剔除停牌/无效日，至少15个有效日，否则缺失。；减去截至T-1最近60个同口径观测的均值并除样本标准差，至少40个有效值、标准差为0时缺失。 行业相对及自身历史标准化均先对正的主量取自然对数；非正值缺失。 历史基准为截至T-1的前60个同口径观测、至少40个有效值、样本标准差；不足或标准差为0时缺失。
- `VAR-ACTIVITY-CAPACITY-001-05`：截至T-1过去W个交易日的日成交额均值；W及最少有效日待定P01，不与已明确20/15的ADV主量重复取相同参数。
  - dropped_reason 原文：P01：20日成交额均值与-01的ADV20重复
- `VAR-ACTIVITY-CAPACITY-001-06`：截至T-1过去W个交易日的日换手率均值；W及最少有效日待定P01，不与已明确20/15的ADV主量重复取相同参数。
  - dropped_reason 原文：P01：20日平均换手与-02的ADV20除以流通市值基本相同
- `VAR-ACTIVITY-CAPACITY-001-07`：截至T-1过去20个交易日的公开日成交笔数均值；剔除停牌及笔数口径未知日，至少15个有效日，否则缺失。

## FAM-ACTIVITY-GRAIN-001 · 历史成交粒度控制

来源：[research/factor-candidates/families/FAM-ACTIVITY-GRAIN-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-ACTIVITY-GRAIN-001.yaml)。

### 登记字段

```yaml
family_id: FAM-ACTIVITY-GRAIN-001
dimension_id: DIM-PREV-ACTIVITY
name: 历史成交粒度控制
route: A
a_question:
- Q3
- Q4
role: control
scope: stock
computed_forms:
- raw
- ts_zscore_own_history
- industry_relative
- change_vs_prev_day
- cs_rank
status: reviewed
```

### observation 原文

> 报告a：
> 主量为T-1全日成交额除以该日成交笔数，量的是每个公开成交记录平均金额；分母为0或笔数口径未知时缺失。以截至T-2过去20个交易日的自身历史作标准化。若日线笔数与L2成交行不一致，先固定一种去重后的公开成交口径，不在两者间拼接。
>
> 报告b：
> 前一日及过去若干日的成交额除以成交笔数，并同时用成交量/成交笔数和股票自身历史标准化；可控制价格水平、换手和行业截面。

### 第一批已登记变体

- `VAR-ACTIVITY-GRAIN-001-01`：T-1全日成交额/同日公开成交笔数，单位人民币/笔；分母为0或笔数口径未知时缺失，不拼接日线笔数和L2行数。
- `VAR-ACTIVITY-GRAIN-001-02`：T-1全日成交额/同日公开成交笔数，单位人民币/笔；口径未知或分母非正时缺失。先对正粒度取自然对数，以T-21至T-2的20个交易日同口径对数粒度的均值和样本标准差标准化，至少15个有效日，标准差为0时缺失。
- `VAR-ACTIVITY-GRAIN-001-03`：T-1全日成交额/同日公开成交笔数，单位人民币/笔；分母为0或笔数口径未知时缺失，不拼接日线笔数和L2行数。；减去当时已公开且已生效的行业内剔除本股后的同口径中位数。 行业相对及自身历史标准化均先对正的主量取自然对数；非正值缺失。 行业相对值减去当时已公开且生效的行业内、剔除本股后的同口径中位数。
- `VAR-ACTIVITY-GRAIN-001-04`：log(T-1全日成交额/同日公开成交笔数)−log(T-2全日成交额/同日公开成交笔数)；两日口径一致，粒度必须为正，任一缺失或非正即缺失。
- `VAR-ACTIVITY-GRAIN-001-05`：T-1单边成交股数/同日公开成交笔数，单位股/笔；笔数为0或口径未知时缺失。
- `VAR-ACTIVITY-GRAIN-001-06`：截至T-1过去20个交易日逐日成交额/同日公开成交笔数的算术均值，单位人民币/笔；剔除停牌、无效日和笔数口径未知日，至少15个有效日，否则缺失。

## FAM-AUCTION-IMBALANCE-001 · 撮合前最后可见状态的未满足需求

来源：[research/factor-candidates/families/FAM-AUCTION-IMBALANCE-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-AUCTION-IMBALANCE-001.yaml)。

### 登记字段

```yaml
family_id: FAM-AUCTION-IMBALANCE-001
dimension_id: DIM-AUCTION-DEMAND
name: 撮合前最后可见状态的未满足需求
route: A
a_question:
- Q1
- Q2
role: predictor
scope: stock
computed_forms:
- raw
- ratio_to_adv
- ratio_to_float_cap
- cs_rank
- industry_relative
- other
- ratio_to_depth
- ts_zscore_own_history
computed_forms_note: 取09:25最终清算价口径的带符号未匹配股数，买方剩余为正、卖方为负，除以竞价单边匹配股数加未匹配股数绝对值；匹配与未匹配须属于同一最终清算时刻。另可保留未匹配量按最终价折算的金额以及相对历史ADV的变体。分母为零时缺失，真正两侧平衡且匹配量大于零时为零。；未匹配量 / 竞价匹配量 变体候选：末帧带符号未匹配量除以最终匹配量，最终匹配量取09:25竞价成交合计，分母为零缺失；其他最终清算时刻口径须有字段合同。竞价族在第3批正式登记，当前不新增变体ID。
status: reviewed
```

### observation 原文

> 主定义：取09:25撮合前最后一帧已可见快照（深市约09:24:57、沪市约09:24:59），称“撮合前最后可见状态”。一档同价同量分别为虚拟参考价、虚拟匹配量；二档买侧数量减卖侧数量为带符号未匹配量，二档两侧均为零时未匹配量为零。主量为带符号未匹配量除以同帧虚拟匹配量加未匹配量绝对值；分母为零缺失。它不是最终清算状态。（第3轮审核修改，用户2026-10-31确认）

### 第一批已登记变体

该提交中未登记 variants。

## FAM-AUCTION-INSTABILITY-001 · 竞价清算价反复

来源：[research/factor-candidates/families/FAM-AUCTION-INSTABILITY-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-AUCTION-INSTABILITY-001.yaml)。

### 登记字段

```yaml
family_id: FAM-AUCTION-INSTABILITY-001
dimension_id: DIM-AUCTION-PRICE
name: 竞价清算价反复
route: A
a_question:
- Q3
- Q4
role: conditioner
scope: stock
computed_forms:
- raw
- ts_zscore_own_history
- cs_rank
- other
- industry_relative
computed_forms_note: 将09:20至09:25之前的有效虚拟参考价按5秒网格向后对齐，只使用该网格时点之前已到达且不超过15秒的报价，取相邻价格变化绝对值之和减首尾净变化绝对值，转为bp；再除以过去20个有效交易日同窗、同样以各日起始虚拟价换算为bp的总绝对价变中位数。最后一笔实际竞价成交价只作独立终点核验，不与虚拟价重复采样；覆盖不足80%、中间缺口超过15秒或历史分母为零时缺失。；晚段指示价路径稳定度、翻转次数和最终价偏离
status: reviewed
```

### observation 原文

> 报告a：
> 将09:20至09:25之前的有效虚拟参考价按5秒网格向后对齐，只使用该网格时点之前已到达且不超过15秒的报价，取相邻价格变化绝对值之和减首尾净变化绝对值，转为bp；再除以过去20个有效交易日同窗、同样以各日起始虚拟价换算为bp的总绝对价变中位数。最后一笔实际竞价成交价只作独立终点核验，不与虚拟价重复采样；覆盖不足80%、中间缺口超过15秒或历史分母为零时缺失。
>
> 报告b：
> 使用 09:20–09:25 的虚拟/指示价格序列，量化最终开盘价之前的符号翻转次数、最后若干帧价格离散度。

### 第一批已登记变体

该提交中未登记 variants。

## FAM-AUCTION-REVISION-001 · 竞价后段重定价

来源：[research/factor-candidates/families/FAM-AUCTION-REVISION-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-AUCTION-REVISION-001.yaml)。

### 登记字段

```yaml
family_id: FAM-AUCTION-REVISION-001
dimension_id: DIM-AUCTION-PRICE
name: 竞价后段重定价
route: A
a_question:
- Q3
- Q4
role: predictor
scope: stock
computed_forms:
- raw
- cs_rank
- industry_relative
- ts_zscore_own_history
- other
computed_forms_note: 晚段指示价路径稳定度、翻转次数和最终价偏离
status: reviewed
```

### observation 原文

> 报告a：
> 以09:20之后30秒内的第一帧有效虚拟参考价为起点，以已确认09:25竞价成交价为终点，计算终点相对起点的价格变化bp，向上为正。起点无有效虚拟价、最终无竞价成交或字段语义未核时为缺失。历史标准化只用截至T-1的同口径序列；不以最终价相对昨收替代本量。
>
> 报告b：
> 使用 09:20–09:25 的虚拟/指示价格序列，量化最终开盘价之前的单向漂移比例，以及最终开盘价与 09:24–09:25 指示价中心的偏离。

### 第一批已登记变体

该提交中未登记 variants。

## FAM-AUCTION-WITHDRAWAL-001 · 竞价残余报价承诺的撤回

来源：[research/factor-candidates/families/FAM-AUCTION-WITHDRAWAL-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-AUCTION-WITHDRAWAL-001.yaml)。

### 登记字段

```yaml
family_id: FAM-AUCTION-WITHDRAWAL-001
dimension_id: DIM-AUCTION-DEMAND
name: 竞价残余报价承诺的撤回
route: A
a_question:
- Q1
- Q2
- Q3
role: predictor
scope: stock
computed_forms:
- raw
- ratio_to_adv
- other
computed_forms_note: 从09:15起回放，在已经处理完整竞价撮合事件之后，固定一批尚有余额、且买价不低于最终清算价或卖价不高于该价的原始订单。跟踪这些确切订单ID直至决策截止，累计真实撤单减少的剩余股数，成交导致的减少不计撤单。得分为卖方被撤股数减买方被撤股数，再除以这批订单在09:25的双边初始剩余股数；分母为零时缺失。只追可核订单，不用时间接近猜同一母单。 冻结点由已确认竞价撮合阶段结束决定，不能仅以09:25:00时戳切断；订单键至少含交易所、证券、交易日、频道及该源有效订单引用。若到09:35仍不能确认完整撮合，整族缺失。
status: reviewed
```

### observation 原文

> 从09:15起回放，在已经处理完整竞价撮合事件之后，固定一批尚有余额、且买价不低于最终清算价或卖价不高于该价的原始订单。跟踪这些确切订单ID直至决策截止，累计真实撤单减少的剩余股数，成交导致的减少不计撤单。得分为卖方被撤股数减买方被撤股数，再除以这批订单在09:25的双边初始剩余股数；分母为零时缺失。只追可核订单，不用时间接近猜同一母单。 冻结点由已确认竞价撮合阶段结束决定，不能仅以09:25:00时戳切断；订单键至少含交易所、证券、交易日、频道及该源有效订单引用。若到09:35仍不能确认完整撮合，整族缺失。

### 第一批已登记变体

该提交中未登记 variants。

## FAM-BASIS-IM-001 · 中证 1000 期指年化基差

来源：[research/factor-candidates/families/FAM-BASIS-IM-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-BASIS-IM-001.yaml)。

### 登记字段

```yaml
family_id: FAM-BASIS-IM-001
dimension_id: DIM-FUT-BASIS
name: 中证 1000 期指年化基差
route: A
a_question:
- Q4
role: conditioner
scope: market
computed_forms:
- raw
- change_vs_prev_day
- ts_zscore_own_history
status: reviewed
```

### observation 原文

> 用实际持有的 IM 主力合约相对中证 1000 计算年化基差，观察水平及相对前一日的变化；主力规则沿用米筐全期取数 PLAN（rule=0, rank=1），相对前一日变化使用同一实际合约，不用连续合约拼接。主力合约（rule=0, rank=1）距最后交易日不足5个交易日时改用下一合约；相对前日变化仍用同一实际合约；到期日不年化。分钟价格只取09:35前已完成且实际可得的共同端点。（第 2 轮审核修改，用户 2026-10-31 确认） （第3轮审核修改，用户2026-10-31确认）

### 第一批已登记变体

该提交中未登记 variants。

## FAM-BASIS-LEAD-002 · 期指相对现货的开盘领先压力

来源：[research/factor-candidates/families/FAM-BASIS-LEAD-002.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-BASIS-LEAD-002.yaml)。

### 登记字段

```yaml
family_id: FAM-BASIS-LEAD-002
dimension_id: DIM-FUT-LEAD
name: 期指相对现货的开盘领先压力
route: B
role: predictor
scope: market
computed_forms:
- raw
- vs_prior_window
- change_vs_prev_day
- other
computed_forms_note: 期货收益减对应现货指数收益
status: reviewed
```

### observation 原文

> 对 IH/IF/IC/IM 分别计算 09:30–09:35 已完成分钟内的期货收益减对应现货指数收益，并保留最后一到数分钟的差分；可以按全市场使用 IM/IC，也可以下一轮做按股票指数归属映射的变体。

### 第一批已登记变体

该提交中未登记 variants。

## FAM-CROWD-COMMONFLOW-001 · 全市场共同算法主动方向

来源：[research/factor-candidates/families/FAM-CROWD-COMMONFLOW-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-CROWD-COMMONFLOW-001.yaml)。

### 登记字段

```yaml
family_id: FAM-CROWD-COMMONFLOW-001
dimension_id: DIM-ALGO-CROWDING
name: 全市场共同算法主动方向
route: A
a_question:
- Q1
- Q4
role: predictor
scope: market
computed_forms:
- raw
- ts_zscore_own_history
- change_vs_prev_day
- other
computed_forms_note: 对当时可交易且数据覆盖合格的每只股票，计算09:30–09:35识别加权算法主动净成交金额/截至T−1的20日ADV；主量为全市场等权平均。买向股票数减卖向股票数再除有效股票数，是同族的广度形式。有效股票集合以09:35已知交易和覆盖状态确定；同步保存有效覆盖比例，数据中断不记为零流量。
status: reviewed
```

### observation 原文

> 对当时可交易且数据覆盖合格的每只股票，计算09:30–09:35识别加权算法主动净成交金额/截至T−1的20日ADV；主量为全市场等权平均。买向股票数减卖向股票数再除有效股票数，是同族的广度形式。有效股票集合以09:35已知交易和覆盖状态确定；同步保存有效覆盖比例，数据中断不记为零流量。

### 第一批已登记变体

- `VAR-CROWD-COMMONFLOW-001-01`：全市场有效沪深A股f54买侧减卖侧的等权均值；每股买侧>卖侧为买向、<为卖向、相等为零，不把缺失/不可观测当零。
- `VAR-CROWD-COMMONFLOW-001-02`：全市场有效沪深A股f133买侧减卖侧的等权均值；方向取差值符号，相等为零；本量是现有方向主动压力份额差，不是人民币净成交金额。
- `VAR-CROWD-COMMONFLOW-001-03`：用f54买侧减卖侧的符号确定每股方向；(买向股票数-卖向股票数)/有效股票数，相等为零方向并留在有效分母，缺失/不可观测剔除；记录有效覆盖率。
- `VAR-CROWD-COMMONFLOW-001-04`：全市场有效沪深A股f54买侧减卖侧的等权均值；每股买侧>卖侧为买向、<为卖向、相等为零，不把缺失/不可观测当零。；减去截至T-1最近60个同口径观测的均值并除样本标准差，至少40个有效值、标准差为0时缺失。 有正负号的收益、跳空、买卖差不取对数；本变体直接作用于上述原量。 历史基准为截至T-1的前60个同口径观测、至少40个有效值、样本标准差；不足或标准差为0时缺失。
- `VAR-CROWD-COMMONFLOW-001-05`：全市场有效沪深A股f54买侧减卖侧的等权均值；每股买侧>卖侧为买向、<为卖向、相等为零，不把缺失/不可观测当零。；与上一交易日同口径值比较，具体变化算子待定P16，不自行选差值或比值。
  - dropped_reason 原文：P16：族逻辑未提出逐日变化，不登记change_vs_prev_day
- `VAR-CROWD-COMMONFLOW-001-06`：全市场有效沪深A股f133买侧减卖侧的等权均值；方向取差值符号，相等为零；本量是现有方向主动压力份额差，不是人民币净成交金额。；减去截至T-1最近60个同口径观测的均值并除样本标准差，至少40个有效值、标准差为0时缺失。 有正负号的收益、跳空、买卖差不取对数；本变体直接作用于上述原量。 历史基准为截至T-1的前60个同口径观测、至少40个有效值、样本标准差；不足或标准差为0时缺失。
- `VAR-CROWD-COMMONFLOW-001-07`：全市场有效沪深A股f133买侧减卖侧的等权均值；方向取差值符号，相等为零；本量是现有方向主动压力份额差，不是人民币净成交金额。；与上一交易日同口径值比较，具体变化算子待定P17，不自行选差值或比值。
  - dropped_reason 原文：P17：族逻辑未提出逐日变化，不登记change_vs_prev_day
- `VAR-CROWD-COMMONFLOW-001-08`：用f54买侧减卖侧的符号确定每股方向；(买向股票数-卖向股票数)/有效股票数，相等为零方向并留在有效分母，缺失/不可观测剔除；记录有效覆盖率。；减去截至T-1最近60个同口径观测的均值并除样本标准差，至少40个有效值、标准差为0时缺失。 有正负号的收益、跳空、买卖差不取对数；本变体直接作用于上述原量。 历史基准为截至T-1的前60个同口径观测、至少40个有效值、样本标准差；不足或标准差为0时缺失。
- `VAR-CROWD-COMMONFLOW-001-09`：用f54买侧减卖侧的符号确定每股方向；(买向股票数-卖向股票数)/有效股票数，相等为零方向并留在有效分母，缺失/不可观测剔除；记录有效覆盖率。；与上一交易日同口径值比较，具体变化算子待定P18，不自行选差值或比值。
  - dropped_reason 原文：P18：族逻辑未提出逐日变化，不登记change_vs_prev_day

## FAM-CROWD-SYNC-001 · 全市场算法流同向同步度

来源：[research/factor-candidates/families/FAM-CROWD-SYNC-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-CROWD-SYNC-001.yaml)。

### 登记字段

```yaml
family_id: FAM-CROWD-SYNC-001
dimension_id: DIM-ALGO-CROWDING
name: 全市场算法流同向同步度
route: A
a_question:
- Q4
- Q2
role: conditioner
scope: market
computed_forms:
- raw
- ts_zscore_own_history
- change_vs_prev_day
- other
computed_forms_note: 全市场算法方向 breadth、集中度、同步启动比例
status: reviewed
```

### observation 原文

> 将全市场每只股票 09:30–09:35 的算法净方向、算法单强度和分钟级出现时刻聚合，量化同方向股票占比、同分钟启动比例、算法流截面集中度和符号相关性。

### 第一批已登记变体

- `VAR-CROWD-SYNC-001-01`：用f54买侧减卖侧的符号分类正/负/零；与基准方向同号的股票数除以有效股票数，基准方向及零方向分母合同待定，不自行选择占优方向。 同号方向基准及零值分母合同待审核P19；该公式未获确认前不计算。
  - dropped_reason 原文：P19：零方向剔除后是COMMONFLOW-03绝对值的确定函数
- `VAR-CROWD-SYNC-001-02`：全市场有效沪深A股上令x_i=|f54买侧−卖侧|，N为有效股票数；集中度=N×sum_i((x_i/sum_j x_j)^2)，各股相等时为1，越集中越大；缺失/不可观测股剔除并记录覆盖率，N=0或sum_j x_j=0时缺失。
- `VAR-CROWD-SYNC-001-03`：用f54买侧减卖侧的符号分类正/负/零；与基准方向同号的股票数除以有效股票数，基准方向及零方向分母合同待定，不自行选择占优方向。 同号方向基准及零值分母合同待审核P19；该公式未获确认前不计算。；对该主量作自身历史z-score，基准只用T-1及以前，窗口/有效数/标准差待定P21。
  - dropped_reason 原文：P19、P21：同号占比主量重复，其自身历史标准化一并删除
- `VAR-CROWD-SYNC-001-04`：用f54买侧减卖侧的符号分类正/负/零；与基准方向同号的股票数除以有效股票数，基准方向及零方向分母合同待定，不自行选择占优方向。 同号方向基准及零值分母合同待审核P19；该公式未获确认前不计算。；与上一交易日同口径值比较，具体变化算子待定P22，不自行选差值或比值。
  - dropped_reason 原文：P19、P22：同号占比主量重复，且族逻辑未提出逐日变化
- `VAR-CROWD-SYNC-001-05`：全市场有效沪深A股上令x_i=|f54买侧−卖侧|，N为有效股票数；集中度=N×sum_i((x_i/sum_j x_j)^2)，各股相等时为1，越集中越大；缺失/不可观测股剔除并记录覆盖率，N=0或sum_j x_j=0时缺失。；减去截至T-1前60个同口径观测的均值并除样本标准差，至少40个有效值；标准差为0或有效值不足时缺失。 历史基准为截至T-1的前60个同口径观测、至少40个有效值、样本标准差；不足或标准差为0时缺失。
- `VAR-CROWD-SYNC-001-06`：用全市场有效股票的f54双侧方向列构建截面集中度；具体算法、输入标度和分母待定P20，不自行选HHI或熵。；与上一交易日同口径值比较，具体变化算子待定P24，不自行选差值或比值。
  - dropped_reason 原文：P24：族逻辑未提出逐日变化，不登记change_vs_prev_day

## FAM-CROWD-WITHDRAWAL-001 · 全市场算法报价撤退广度

来源：[research/factor-candidates/families/FAM-CROWD-WITHDRAWAL-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-CROWD-WITHDRAWAL-001.yaml)。

### 登记字段

```yaml
family_id: FAM-CROWD-WITHDRAWAL-001
dimension_id: DIM-ALGO-CROWDING
name: 全市场算法报价撤退广度
route: A
a_question:
- Q4
role: conditioner
scope: market
computed_forms:
- raw
- ts_zscore_own_history
- change_vs_prev_day
- other
- vs_prior_window
computed_forms_note: 对每股旧因子f126_algo_shock_withdrawal的买卖侧值取平均，再与该股截至T−1最近20个有效交易日同口径90%分位比较；主量是超过自身历史阈值的股票占全市场有效股票数之比。历史不足10日或旧列不可观测的股票不进入分母，另存覆盖比例。连续的历史z-score市场均值是同族尺度形式。
status: reviewed
```

### observation 原文

> 报告a：
> 对每股旧因子f126_algo_shock_withdrawal的买卖侧值取平均，再与该股截至T−1最近20个有效交易日同口径90%分位比较；主量是超过自身历史阈值的股票占全市场有效股票数之比。历史不足10日或旧列不可观测的股票不进入分母，另存覆盖比例。连续的历史z-score市场均值是同族尺度形式。
>
> 报告b：
> 将全市场股票按一分钟或更细时间箱聚合买卖两侧算法相关撤单强度、算法事件续发率下降和可见盘口深度下降，量化“很多股票同时停止续单并提高撤单”的程度。

### 第一批已登记变体

- `VAR-CROWD-WITHDRAWAL-001-01`：每股当日f126买卖侧平均值，超过该股截至T-1最近20个有效日同口径90%分位的股票数/全市场有效股票数；至少10个历史有效日，分位数线性插值，旧列不可观测者剔除并记录覆盖率。
- `VAR-CROWD-WITHDRAWAL-001-02`：每股当日f126买卖侧平均值，减去截至T-1最近60个同口径有效日均值并除样本标准差，至少40个有效值、标准差0时缺失；再对全市场有效股票的z-score取等权均值并记录覆盖率。 历史基准为截至T-1的前60个同口径观测、至少40个有效值、样本标准差；不足或标准差为0时缺失。
- `VAR-CROWD-WITHDRAWAL-001-03`：每股当日f126买卖侧平均值，超过该股截至T-1最近20个有效日同口径90%分位的股票数/全市场有效股票数；至少10个历史有效日，分位数线性插值，旧列不可观测者剔除并记录覆盖率。；与上一交易日同口径值比较，具体变化算子待定P15，不自行选差值或比值。
  - dropped_reason 原文：P15：族逻辑未提出逐日变化，不登记change_vs_prev_day

## FAM-ETF-ARB-002 · ETF 折溢价隐含套利股票腿

来源：[research/factor-candidates/families/FAM-ETF-ARB-002.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-ETF-ARB-002.yaml)。

### 登记字段

```yaml
family_id: FAM-ETF-ARB-002
dimension_id: DIM-ETF-ORDERFLOW
name: ETF 折溢价隐含套利股票腿
route: A
a_question:
- Q3
- Q4
role: conditioner
scope: stock
computed_forms:
- raw
- cs_rank
- ts_zscore_own_history
- other
computed_forms_note: ETF 折溢价 × ETF 订单压力 × 成分权重的股票映射
status: parked
status_reason: 公司快照库无 IOPV 字段，申赎清单不可得（用户 2026-10-31）
```

### observation 原文

> 对每只 ETF 计算 09:30–09:35 当时可见的 ETF 价格相对 IOPV 的折溢价，并结合 ETF 自身主动订单压力；按成分权重和 ETF 活跃度映射成目标股的“套利应有股票腿方向与强度”。 ETF到跟踪指数使用米筐当前映射，仅覆盖2024年以前上市的主要宽基和行业ETF；“主要”的具体名单在第3批计算PLAN冻结。权重采用跟踪指数index_weights；D在M月，只用M-2月末或更早的最新历史权重，不用当前权重回填。（第3轮审核修改，用户2026-10-31确认）

### 第一批已登记变体

该提交中未登记 variants。

## FAM-ETF-LEAD-001 · ETF先行价格变化与股票篮子滞后

来源：[research/factor-candidates/families/FAM-ETF-LEAD-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-ETF-LEAD-001.yaml)。

### 登记字段

```yaml
family_id: FAM-ETF-LEAD-001
dimension_id: DIM-ETF-ORDERFLOW
name: ETF先行价格变化与股票篮子滞后
route: B
role: predictor
scope: stock
computed_forms:
- raw
- ts_zscore_own_history
- change_vs_prev_day
- other
computed_forms_note: 统一使用有效双边报价中点，以09:31:00前最近已见快照为起点、09:35前最后一个共同可用3秒网格为终点，计算ETF简单收益减可见成分股票简单收益的固定权重加权均值，单位bp。成分使用决策前已公开且已生效的同一种披露权益权重；覆盖比例为两端都有新鲜报价的成分权重之和除完整已知权益权重之和，至少95%，覆盖部分重新归一，不给缺失成分填零收益。每个端点距原始报价更新时间不得超过60秒。对股票固定选其所属、T-1及更早20日开盘五分钟平均成交额最大的ETF；至少15个有效日，并列取代码最小者。成分或权重不明、两端无共同新鲜时刻则缺失。 做前日变化或历史标准化时，固定使用本日所选ETF回看其同口径历史，避免ETF映射切换制造伪变化。
status: reviewed
```

### observation 原文

> 统一使用有效双边报价中点，以09:31:00前最近已见快照为起点、09:35前最后一个共同可用3秒网格为终点，计算ETF简单收益减可见成分股票简单收益的固定权重加权均值，单位bp。成分使用决策前已公开且已生效的同一种披露权益权重；覆盖比例为两端都有新鲜报价的成分权重之和除完整已知权益权重之和，至少95%，覆盖部分重新归一，不给缺失成分填零收益。每个端点距原始报价更新时间不得超过60秒。对股票固定选其所属、T-1及更早20日开盘五分钟平均成交额最大的ETF；至少15个有效日，并列取代码最小者。成分或权重不明、两端无共同新鲜时刻则缺失。 做前日变化或历史标准化时，固定使用本日所选ETF回看其同口径历史，避免ETF映射切换制造伪变化。 ETF到跟踪指数使用米筐当前映射，仅覆盖2024年以前上市的主要宽基和行业ETF；“主要”的具体名单在第3批计算PLAN冻结。权重采用跟踪指数index_weights；D在M月，只用M-2月末或更早的最新历史权重，不用当前权重回填。（第3轮审核修改，用户2026-10-31确认）

### 第一批已登记变体

该提交中未登记 variants。

## FAM-ETF-PRESSURE-001 · 映射至个股的ETF主动成交压力

来源：[research/factor-candidates/families/FAM-ETF-PRESSURE-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-ETF-PRESSURE-001.yaml)。

### 登记字段

```yaml
family_id: FAM-ETF-PRESSURE-001
dimension_id: DIM-ETF-ORDERFLOW
name: 映射至个股的ETF主动成交压力
route: A
a_question:
- Q1
- Q2
- Q3
role: predictor
scope: stock
computed_forms:
- raw
- ratio_to_adv
- cs_rank
- industry_relative
- ts_zscore_own_history
- other
computed_forms_note: 按 ETF 成分权重和 ETF 同时段活跃度映射到股票的篮子压力
status: reviewed
```

### observation 原文

> 报告a：
> 对每只可核历史成分的境内A股ETF，在[09:30,09:35)把主动买入成交金额减主动卖出成交金额，逐成交只计一次。对股票i，将各ETF差额乘i在该ETF中决策前最新公开且已生效的披露权益权重后求和，再除以i过去20个交易日平均成交额。分类不明成交不强分买卖；同时保留可分类成交覆盖率。股票不属于任何被覆盖ETF时记0，成分历史未知时记缺失。 权重只是披露暴露映射，不是当日PCF买入量；只有名单而没有同口径历史权重时缺失。
>
> 报告b：
> 对目标股所属 ETF，将各 ETF 09:30–09:35 的主动成交压力、订单失衡和算法式拆单方向按“目标股在 ETF 中的权重 × ETF 同时段成交活跃度”加权，得到股票层面的 ETF 隐含篮子方向；再量化它与目标股算法方向的一致程度。 ETF到跟踪指数使用米筐当前映射，仅覆盖2024年以前上市的主要宽基和行业ETF；“主要”的具体名单在第3批计算PLAN冻结。权重采用跟踪指数index_weights；D在M月，只用M-2月末或更早的最新历史权重，不用当前权重回填。（第3轮审核修改，用户2026-10-31确认）

### 第一批已登记变体

该提交中未登记 variants。

## FAM-EVENT-AGE-001 · 新公告已经历的交易日数

来源：[research/factor-candidates/families/FAM-EVENT-AGE-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-EVENT-AGE-001.yaml)。

### 登记字段

```yaml
family_id: FAM-EVENT-AGE-001
dimension_id: DIM-EVENT-CLOCK
name: 新公告已经历的交易日数
route: A
a_question:
- Q1
- Q3
role: conditioner
scope: stock
computed_forms:
- raw
- other
- cs_rank
computed_forms_note: 基础事件限定为标题含年度报告、半年度报告、第一季度报告或第三季度报告的正式财报，以及业绩预告、业绩快报；主规格剔除披露提示、取消、摘要、附件以及更正、修订、更新稿，不让重复版本重置原始披露时钟，并按公司、报告期和事件类型去重。选09:35前已首次公开且当时已收到的最新合格事件，统计从真实首次公开到09:35该股可参与连续竞价的累计分钟，扣除休市、午休与已知停牌；另保留其是否参加过09:25集合竞价的阶段标记。无合格事件与首发时间未知分别记缺失及不同原因，不填成零或极大年龄。 标题匹配还须与事件分类相符；报告期以当时可见元信息为准。事件在09:25集合竞价信息截止前公开才标记该竞价可交易机会，不把公司实际有无下单作为可得信息。；距最近公告的自然小时/交易时段年龄；是否第一可交易窗口的布尔或分箱变量
status: reviewed
```

### observation 原文

> 基础事件限定为标题含年度报告、半年度报告、第一季度报告或第三季度报告的正式财报，以及业绩预告、业绩快报；剔除披露提示、取消、摘要、附件、更正、修订、更新稿，按公司、报告期和事件类型去重，不让重复版本重置时钟。标题匹配须与事件分类相符，报告期取当时可见元信息。只选create_tm早于当日09:35且info_date不晚于当日的最新合格公告。按交易日计信息年龄：从info_date之后的交易日到T日计数，发布当日为0；无合格事件与入库时间未知分别缺失，不填零或极大年龄。不计算分钟级首次公开年龄，不把create_tm当首次公开时间。（第3轮审核修改，用户2026-10-31确认）

### 第一批已登记变体

该提交中未登记 variants。

## FAM-EVENT-CONGESTION-001 · 同批财报的信息处理拥挤

来源：[research/factor-candidates/families/FAM-EVENT-CONGESTION-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-EVENT-CONGESTION-001.yaml)。

### 登记字段

```yaml
family_id: FAM-EVENT-CONGESTION-001
dimension_id: DIM-EVENT-CLOCK
name: 同批财报的信息处理拥挤
route: A
a_question:
- Q3
- Q4
role: conditioner
scope: market
computed_forms:
- raw
- ts_zscore_own_history
- other
computed_forms_note: 在前一交易日15:00之后至当日09:35之前、已确认首次公开且已到达的记录中，按EVENT-AGE同一财报事件白名单统计出现新报告的不同上市公司数，再除以前一交易日已知的沪深A股公司总数。一个公司发布正文、摘要和附件仅计一次。保留原始比例及截至T-1过去60个交易日同口径历史标准化；当日09:35后发布的公司绝不纳入。
status: reviewed
```

### observation 原文

> 按EVENT-AGE同一财报白名单和版本去重规则，在info_date属于前一交易日至当日且create_tm早于T日09:35的可用公告中，统计不同上市公司数，除以前一交易日已知沪深A股公司总数；只保留日期粒度，不据info_date推断前日15:00之后或首次公开分钟。同公司正文、摘要、附件只计一次；保留比例及截至T-1过去60个同口径交易日历史标准化。（第3轮审核修改，用户2026-10-31确认）

### 第一批已登记变体

该提交中未登记 variants。

## FAM-EXEC-CROSSDAY-001 · 跨日算法方向持续性

来源：[research/factor-candidates/families/FAM-EXEC-CROSSDAY-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-EXEC-CROSSDAY-001.yaml)。

### 登记字段

```yaml
family_id: FAM-EXEC-CROSSDAY-001
dimension_id: DIM-EXEC-CROSSDAY
name: 跨日算法方向持续性
route: A
a_question:
- Q1
- Q3
role: predictor
scope: stock
computed_forms:
- raw
- vs_prior_window
- ts_zscore_own_history
- industry_relative
- ratio_to_adv
- change_vs_prev_day
status: reviewed
```

### observation 原文

> 报告a：
> 对T-5至T-1每日的正式f54买侧值减卖侧值，取5日等权平均，保留买正卖负。仅使用相同规则版本、各日09:35截断的原字段；停牌或因质量原因缺失不能记为零，主量需5日均有效。连续同号日数及方向序列持久度只作本族变体，不另外建族。今日算法方向单独入模，不预先相乘。
>
> 报告b：
> 以今日 09:30–09:35 算法净方向为参照，统计过去若干交易日同方向算法强度、连续同向天数、同方向算法事件在开盘五分钟的时间位置相似度，以及过去几日同向算法金额相对各日 ADV 的累计值。

### 第一批已登记变体

- `VAR-EXEC-CROSSDAY-001-01`：对T-5至T-1各日正式f54买侧值减卖侧值，取5日等权平均，买正卖负；相同规则版本、5日均有效，停牌/质量缺失不当零；不乘今日方向。
- `VAR-EXEC-CROSSDAY-001-02`：截至T-1，f54买侧减卖侧连续同号的天数，买为正、卖为负；零值、缺失或停牌即中断，T-1为零时记0、为缺失时缺失；最多回看5个交易日（T-5至T-1），不按今日方向筛选。
- `VAR-EXEC-CROSSDAY-001-03`：截至T-1，基于每日f54买侧减卖侧的方向序列持久度；正为买向、负为卖向、相等为零方向；窗口及零/缺失中断、汇总规则待定P12，不按今日方向筛选。
  - dropped_reason 原文：P12：方向序列持久度与连续同号天数、5日均值重复
- `VAR-EXEC-CROSSDAY-001-04`：对T-5至T-1各日正式f54买侧值减卖侧值，取5日等权平均，买正卖负；相同规则版本、5日均有效，停牌/质量缺失不当零；不乘今日方向。；减去T-1已生效且当时已公开的行业内剔除本股后的同口径中位数。 有正负号的收益、跳空、买卖差不取对数；本变体直接作用于上述原量。 行业相对值减去当时已公开且生效的行业内、剔除本股后的同口径中位数。
- `VAR-EXEC-CROSSDAY-001-05`：对T-5至T-1各日正式f54买侧值减卖侧值，取5日等权平均，买正卖负；相同规则版本、5日均有效，停牌/质量缺失不当零；不乘今日方向。；减去截至T-1最近60个同口径观测的均值并除样本标准差，至少40个有效值、标准差为0时缺失。 有正负号的收益、跳空、买卖差不取对数；本变体直接作用于上述原量。 历史基准为截至T-1的前60个同口径观测、至少40个有效值、样本标准差；不足或标准差为0时缺失。
- `VAR-EXEC-CROSSDAY-001-06`：对T-5至T-1各日正式f54买侧值减卖侧值，取5日等权平均，买正卖负；相同规则版本、5日均有效，停牌/质量缺失不当零；不乘今日方向。；与上一交易日同口径值比较，具体变化算子待定P13，不自行选差值或比值。
  - dropped_reason 原文：P13：族逻辑未提出逐日变化，不登记change_vs_prev_day
- `VAR-EXEC-CROSSDAY-001-07`：T-5至T-1的f54有符号均值与更早同口径窗口比较；前期对照窗口、比较算子待定P14。
  - dropped_reason 原文：P14：主量已登记自身历史标准化，不再登记vs_prior_window

## FAM-EXEC-LOAD-001 · 识别加权主动成交的容量负载

来源：[research/factor-candidates/families/FAM-EXEC-LOAD-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-EXEC-LOAD-001.yaml)。

### 登记字段

```yaml
family_id: FAM-EXEC-LOAD-001
dimension_id: DIM-EXEC-PROGRESS
name: 识别加权主动成交的容量负载
route: A
a_question:
- Q1
- Q2
role: predictor
scope: stock
computed_forms:
- ratio_to_adv
- ts_zscore_own_history
- cs_rank
- industry_relative
status: reviewed
```

### observation 原文

> 报告a：
> 对09:30至09:35前每笔真实成交，按主动方订单的正式算法union识别证据U乘成交额，主动买入取正、主动卖出取负，求和后除以截至T-1过去20个交易日的日成交额均值。主动方判定沿两市正式合同，不可靠的方向不强行填补。U为证据强度而非概率；同一订单多模板命中沿union取最大值，每笔成交仅累计一次；只有09:35前成熟的证据可用。本量不包含被动算法执行。停牌日不作零容量，20日中至少15个有效日，否则缺失。
>
> 报告b：
> 09:30–09:35 已识别算法成交金额分别除以过去若干交易日的日均成交额，以及过去若干交易日同一 09:30–09:35 时段的平均成交额；可同时保留全市场成交量的当前异常程度作为正常曲线修正。

### 第一批已登记变体

该提交中未登记 variants。

## FAM-EXEC-PACE-001 · 相对成交量时钟的执行加速

来源：[research/factor-candidates/families/FAM-EXEC-PACE-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-EXEC-PACE-001.yaml)。

### 登记字段

```yaml
family_id: FAM-EXEC-PACE-001
dimension_id: DIM-EXEC-PROGRESS
name: 相对成交量时钟的执行加速
route: A
a_question:
- Q1
role: predictor
scope: stock
computed_forms:
- raw
- vs_prior_window
- ts_zscore_own_history
- other
computed_forms_note: 算法执行金额增量 / 历史同分钟正常成交额
status: reviewed
```

### observation 原文

> 报告a：
> 分别在09:30至09:32前和09:33至09:35前，计算买正卖负的union识别加权主动成交金额除以该段全部真实成交额；主量为后段比例减前段比例。两段同用FAM-EXEC-LOAD-001的逐单归因和去重口径。任一段没有有效成交、识别证据未成熟或覆盖不合格时置缺失，不将无覆盖当零；中间一分钟不参与主量。 两段须采用可比的识别证据成熟规则并记录有效覆盖；不能把尾段右删失或待确认标签当作成交为零和执行减速。无法形成可比成熟口径时，本族缺失。
>
> 报告b：
> 将 09:30–09:35 分成前后若干已完成子窗口，比较算法成交金额增量占各子窗口历史正常成交额的比例；核心量是后段参与强度减前段参与强度，而不是简单比较原始成交量。

### 第一批已登记变体

该提交中未登记 variants。

## FAM-GAP-REJECTION-001 · 开盘对隔夜定价的否决

来源：[research/factor-candidates/families/FAM-GAP-REJECTION-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-GAP-REJECTION-001.yaml)。

### 登记字段

```yaml
family_id: FAM-GAP-REJECTION-001
dimension_id: DIM-OVERNIGHT-GAP
name: 开盘对隔夜定价的否决
route: A
a_question:
- Q3
- Q4
role: predictor
scope: stock
computed_forms:
- raw
- other
- industry_relative
- cs_rank
- ts_zscore_own_history
computed_forms_note: 比较已确认竞价价、有效参考昨收与截止时点前最近已到达的有效双边盘口中价。初始跳空绝对幅度须超过两个最小价格单位，以减少一跳噪声；低开且中价已回到参考昨收及以上时记+1，高开且中价已回到参考昨收及以下时记-1，其余为0。除权参考无效、无竞价成交、单边锁死盘口或最后快照陈旧超过15秒时缺失。跳空回补比例是同一逻辑的连续变体，不另立族。；特质隔夜 gap 与 09:25–09:35 保留/回补比例
status: reviewed
```

### observation 原文

> 报告a：
> 比较已确认竞价价、有效参考昨收与截止时点前最近已到达的有效双边盘口中价。初始跳空绝对幅度须超过两个最小价格单位，以减少一跳噪声；低开且中价已回到参考昨收及以上时记+1，高开且中价已回到参考昨收及以下时记-1，其余为0。除权参考无效、无竞价成交、单边锁死盘口或最后快照陈旧超过15秒时缺失。跳空回补比例是同一逻辑的连续变体，不另立族。
>
> 报告b：
> 先用个股开盘收益减市场和行业开盘收益得到特质 gap，再计算 09:25 开盘价到 09:35 前最后可用价格对该 gap 的保留、扩张或回补比例；机械除权除息必须剔除。

### 第一批已登记变体

该提交中未登记 variants。

## FAM-GAP-STATE-001 · 机械调整后的个股隔夜重估

来源：[research/factor-candidates/families/FAM-GAP-STATE-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-GAP-STATE-001.yaml)。

### 登记字段

```yaml
family_id: FAM-GAP-STATE-001
dimension_id: DIM-OVERNIGHT-GAP
name: 机械调整后的个股隔夜重估
route: A
a_question:
- Q2
- Q3
role: control
scope: stock
computed_forms:
- raw
- industry_relative
- cs_rank
- ts_zscore_own_history
status: reviewed
```

### observation 原文

> 用已确认竞价成交价相对T日有效除权除息参考昨收的价格变化bp；没有竞价成交时仅可另标连续竞价首笔开盘，不能混作同一状态。保留原始有符号值，并可扣除以T-1行业归属建立的同业中位跳空。机械调整只用当日开盘前已知公司行动，不使用未来事件回溯生成的价格尺度；参考价或开盘来源无法确认时缺失。 数据来源采用当日日线 open 与开盘前已知有效参考昨收；T 日只读取 09:35 前已形成且收到的 open，其余日线数据截至 T-1。（第 2 轮审核修改，用户 2026-10-31 确认）

### 第一批已登记变体

- `VAR-GAP-STATE-001-01`：(当日日线open/当日开盘前已生效有效参考昨收-1)×10000，单位bp，保留有符号值；09:35前必须已形成且实际收到open，不读T日高低收量；开盘来源/参考价不可确认时缺失。
- `VAR-GAP-STATE-001-02`：(当日日线open/当日开盘前已生效有效参考昨收-1)×10000，单位bp，保留有符号值；09:35前必须已形成且实际收到open，不读T日高低收量；开盘来源/参考价不可确认时缺失。；减去T-1已生效且当时已公开的行业内剔除本股后的同口径中位数。 有正负号的收益、跳空、买卖差不取对数；本变体直接作用于上述原量。 行业相对值减去当时已公开且生效的行业内、剔除本股后的同口径中位数。
- `VAR-GAP-STATE-001-03`：(当日日线open/当日开盘前已生效有效参考昨收-1)×10000，单位bp，保留有符号值；09:35前必须已形成且实际收到open，不读T日高低收量；开盘来源/参考价不可确认时缺失。；减去截至T-1最近60个同口径观测的均值并除样本标准差，至少40个有效值、标准差为0时缺失。 有正负号的收益、跳空、买卖差不取对数；本变体直接作用于上述原量。 历史基准为截至T-1的前60个同口径观测、至少40个有效值、样本标准差；不足或标准差为0时缺失。

## FAM-INDUSTRY-ALGOFLOW-001 · 同业共同算法主动流

来源：[research/factor-candidates/families/FAM-INDUSTRY-ALGOFLOW-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-INDUSTRY-ALGOFLOW-001.yaml)。

### 登记字段

```yaml
family_id: FAM-INDUSTRY-ALGOFLOW-001
dimension_id: DIM-INDUSTRY-FLOW
name: 同业共同算法主动流
route: A
a_question:
- Q1
- Q3
- Q4
role: predictor
scope: stock
computed_forms:
- raw
- industry_relative
- cs_rank
- ts_zscore_own_history
- other
computed_forms_note: 使用当日开盘前已生效的申万一级行业成员。先算每股09:30–09:35识别加权算法主动净成交金额/过去20日ADV；对目标股行业内其余有效成员等权平均，再减去该行业之外股票的同口径等权平均。主量表示相对市场的同业买卖需求。同行有效成员少于5只时缺失，保留成员覆盖率；不以今天的行业或概念名单回填历史。；leave-one-out 行业算法 breadth 与同向比例
status: reviewed
```

### observation 原文

> 报告a：
> 使用当日开盘前已生效的申万一级行业成员。先算每股09:30–09:35识别加权算法主动净成交金额/过去20日ADV；对目标股行业内其余有效成员等权平均，再减去该行业之外股票的同口径等权平均。主量表示相对市场的同业买卖需求。同行有效成员少于5只时缺失，保留成员覆盖率；不以今天的行业或概念名单回填历史。
>
> 报告b：
> 对每个申万一级/二级行业，在剔除目标股票后，聚合 09:30–09:35 其他成分股的算法净方向、同方向股票占比、算法强度加权均值和同步启动比例。

### 第一批已登记变体

- `VAR-INDUSTRY-ALGOFLOW-001-01`：以T-1已生效且已公开的申万一级行业分组；剔除本股后行业内其他有效成员的f54买侧减卖侧等权均值，减行业外有效股票同口径等权均值；同行有效成员少于5只时缺失并记录覆盖率；正差表示行业相对买向。 有正负号的收益、跳空、买卖差不取对数；本变体直接作用于上述原量。 行业相对值减去当时已公开且生效的行业内、剔除本股后的同口径中位数。
- `VAR-INDUSTRY-ALGOFLOW-001-02`：以T-1已生效且已公开的申万一级行业分组；剔除本股后行业内其他有效成员的f54买侧减卖侧等权均值，减行业外有效股票同口径等权均值；同行有效成员少于5只时缺失并记录覆盖率；正差表示行业相对买向。；减去截至T-1最近60个同口径观测的均值并除样本标准差，至少40个有效值、标准差为0时缺失。 有正负号的收益、跳空、买卖差不取对数；本变体直接作用于上述原量。 历史基准为截至T-1的前60个同口径观测、至少40个有效值、样本标准差；不足或标准差为0时缺失。

## FAM-INDUSTRY-LEADLAG-001 · 高流动性同业先动与个股未吸收差额

来源：[research/factor-candidates/families/FAM-INDUSTRY-LEADLAG-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-INDUSTRY-LEADLAG-001.yaml)。

### 登记字段

```yaml
family_id: FAM-INDUSTRY-LEADLAG-001
dimension_id: DIM-INDUSTRY-FLOW
name: 高流动性同业先动与个股未吸收差额
route: B
role: predictor
scope: stock
computed_forms:
- raw
- cs_rank
- industry_relative
- ts_zscore_own_history
- other
computed_forms_note: 在T−1按过去20日平均成交额，为每股选同业中排除自身的前三只高流动性股票，按这些历史成交额加权形成固定同业篮子；不按当天涨幅选股。用截至T−1的60日日收益分别估计本股与篮子的市场beta，再在市场残差上估计本股对篮子的回归载荷。因子为该载荷乘篮子09:30–09:35的市场残差收益，再减本股同窗市场残差收益，单位bp。至少40个历史有效日、至少3个有效同业及同步价格，否则缺失；大盘基准使用同一时点可得的固定宽基指数或预先固定股票篮子。
status: reviewed
```

### observation 原文

> 主定义（报告a）：
> 在T−1按过去20日平均成交额，为每股选同业中排除自身的前三只高流动性股票，按这些历史成交额加权形成固定同业篮子；不按当天涨幅选股。用截至T−1的60日日收益分别估计本股与篮子的市场beta，再在市场残差上估计本股对篮子的回归载荷。因子为该载荷乘篮子09:30–09:35的市场残差收益，再减本股同窗市场残差收益，单位bp。至少40个历史有效日、至少3个有效同业及同步价格，否则缺失；大盘基准使用同一时点可得的固定宽基指数或预先固定股票篮子。
>
> 变体（报告b）：
> 在每个行业内用前期成交额/流通市值确定若干稳定候选 leader，再用 09:30–09:35 的行业相对收益识别当日领先；目标股因子是 leader 的行业相对收益减目标股行业相对收益，并排除目标股自身。 （第 2 轮审核修改，用户 2026-10-31 确认）

### 第一批已登记变体

该提交中未登记 variants。

## FAM-MARKET-ABSORB-001 · 开盘后共同价格压力的释放方向

来源：[research/factor-candidates/families/FAM-MARKET-ABSORB-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-MARKET-ABSORB-001.yaml)。

### 登记字段

```yaml
family_id: FAM-MARKET-ABSORB-001
dimension_id: DIM-MARKET-OPEN
name: 开盘后共同价格压力的释放方向
route: B
role: predictor
scope: market
computed_forms:
- raw
- ts_zscore_own_history
- vs_prior_window
status: reviewed
```

### observation 原文

> 在T-1已确定的沪深A股名单中，取当日09:31首根分钟线open为起点、最后共同可用分钟close为终点，计算各股开盘后对数收益bp，取等权截面中位数。只纳入首分钟实际有成交、价格有效且未停牌者；缺失不填零，同时保留有效覆盖数。以全市场中位数避免少数指数权重股主导；宽基加权口径是同族变体。 先固定全市场共同终点；终点缺失股票剔除，不让各股自行采用不同终点。

### 第一批已登记变体

该提交中未登记 variants。

## FAM-MARKET-GAP-001 · 市场隔夜共同重估方向

来源：[research/factor-candidates/families/FAM-MARKET-GAP-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-MARKET-GAP-001.yaml)。

### 登记字段

```yaml
family_id: FAM-MARKET-GAP-001
dimension_id: DIM-MARKET-OPEN
name: 市场隔夜共同重估方向
route: A
a_question:
- Q3
- Q4
role: control
scope: market
computed_forms:
- raw
- ts_zscore_own_history
- change_vs_prev_day
status: reviewed
```

### observation 原文

> 主量为 T-1 已确定的沪深 A 股名单里，各股机械调整后开盘跳空的等权截面中位数，用当日日线 open 和开盘前已知有效参考昨收，计算 (open / 有效参考昨收 - 1) × 10000，单位 bp。只使用 09:35 前已经形成且已收到的开盘价；当日其他日线字段不作输入。指数跳空保留为变体：固定沪深300（000300.XSHG）日线开盘价相对T-1收盘；报告b的宽基指数隔夜开盘收益。市场值当天对所有股票相同；报告b逐目标剔除本股的口径不用于本主定义。（第 2 轮审核修改，用户 2026-10-31 确认）
>
> 报告b：
> 用宽基指数和全 A 股票聚合分别量化市场隔夜开盘收益、09:30–09:35 的共同收益、上涨股票占比，以及“开盘跳空被前五分钟回补的比例”；不使用目标股自身信息构造市场值。 开盘5分钟共同收益是FAM-MARKET-ABSORB-001的主量，不重复计算；跳空回补比例由树从两列学习，不新增列。（第3轮审核修改，用户2026-10-31确认）

### 第一批已登记变体

- `VAR-MARKET-GAP-001-01`：T-1固定的沪深A股名单中，取各股(open/开盘前已知有效参考昨收-1)×10000的等权截面中位数，所有股票当天相同；各股open最晚09:35已形成且实际收到，数据不齐不当零。
- `VAR-MARKET-GAP-001-02`：T-1固定的沪深A股名单中，取各股(open/开盘前已知有效参考昨收-1)×10000的等权截面中位数，所有股票当天相同；各股open最晚09:35已形成且实际收到，数据不齐不当零。；减去截至T-1最近60个同口径观测的均值并除样本标准差，至少40个有效值、标准差为0时缺失。 有正负号的收益、跳空、买卖差不取对数；本变体直接作用于上述原量。 历史基准为截至T-1的前60个同口径观测、至少40个有效值、样本标准差；不足或标准差为0时缺失。
- `VAR-MARKET-GAP-001-03`：T-1固定的沪深A股名单中，取各股(open/开盘前已知有效参考昨收-1)×10000的等权截面中位数，所有股票当天相同；各股open最晚09:35已形成且实际收到，数据不齐不当零。；与上一交易日同口径值比较，具体变化算子待定P08，不自行选差值或比值。
  - dropped_reason 原文：P08：族逻辑未提出逐日变化，不登记change_vs_prev_day
- `VAR-MARKET-GAP-001-04`：固定沪深300指数000300.XSHG日线开盘价相对T-1收盘的跳空：(open/前收−1)×10000，单位bp；当日仅用09:35前已形成的开盘价，指数/前收缺失或分母非正时缺失；开算前3日核对日线开盘与首根分钟线开盘，一例不等则本变体暂停。

## FAM-PREV-CLOSE-001 · 前日收盘竞价价格偏移

来源：[research/factor-candidates/families/FAM-PREV-CLOSE-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-PREV-CLOSE-001.yaml)。

### 登记字段

```yaml
family_id: FAM-PREV-CLOSE-001
dimension_id: DIM-PREV-RETURNS
name: 前日收盘竞价价格偏移
route: B
role: predictor
scope: stock
computed_forms:
- raw
- industry_relative
- ts_zscore_own_history
status: reviewed
```

### observation 原文

> 用T-1最终收盘价相对T-1在14:57前最后连续竞价价格的收益作为有符号偏移。分钟口径使用已确认结束标签的14:57线收盘；该线不是连续竞价末价时改取14:57前最后有效报价，距14:57超过60秒则置缺失。不得将14:58或14:59竞价虚拟价当连续成交价。主量不减今日开盘回吐，让模型分别看到原始压力和已吸收部分。

### 第一批已登记变体

该提交中未登记 variants。

## FAM-PREV-LIMIT-001 · 前日收盘价格约束方向

来源：[research/factor-candidates/families/FAM-PREV-LIMIT-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-PREV-LIMIT-001.yaml)。

### 登记字段

```yaml
family_id: FAM-PREV-LIMIT-001
dimension_id: DIM-PRICE-LIMIT
name: 前日收盘价格约束方向
route: A
a_question:
- Q1
- Q2
role: predictor
scope: stock
computed_forms:
- raw
- vs_prior_window
status: reviewed
```

### observation 原文

> T-1收盘等于该股票当日实际涨停价记为+1，等于实际跌停价记为-1，其余记0；以最小价位单位比较。无价格限制、复牌特殊安排或缺少可验证上下限的日子记缺失，不能用统一10%或20%硬套。封板持续时间及连续受约束天数属于本族变体。

### 第一批已登记变体

- `VAR-PREV-LIMIT-001-01`：T-1收盘按最小价位单位等于实际涨停价记+1、等于实际跌停价记-1、其余0；无价格限制、复牌特殊安排或上下限不可验证时缺失。
- `VAR-PREV-LIMIT-001-02`：截至T-1连续收在实际涨停价的交易日数记正、连续收在实际跌停价的交易日数记负；无受限收盘时为0，方向改变、零状态或停牌即中断；最多回看10个交易日。价格限制、交易状态或必要历史未知时缺失。
- `VAR-PREV-LIMIT-001-03`：将T-1涨跌停状态与先前历史窗口的受限状态比较；先前窗口和算子待定P07。
  - dropped_reason 原文：P07：离散状态量不登记vs_prior_window

## FAM-PREV-PATH-001 · 历史收益与趋势暴露

来源：[research/factor-candidates/families/FAM-PREV-PATH-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-PREV-PATH-001.yaml)。

### 登记字段

```yaml
family_id: FAM-PREV-PATH-001
dimension_id: DIM-PREV-RETURNS
name: 历史收益与趋势暴露
route: A
a_question:
- Q3
- Q4
- Q1
role: control
scope: stock
computed_forms:
- raw
- cs_rank
- industry_relative
- ts_zscore_own_history
status: reviewed
```

### observation 原文

> 报告a：
> 主量为T-1收盘相对T-2收盘的可比收益，使用当时已生效的分红送转和除权参考使两价可比；过去几日的累计收益及用前日连续竞价内的趋势与回撤描述其形成路径是本族变体；收盘竞价偏移另按下一族的基准需求机制解释，全部截至T-1。
>
> 报告b：
> 将前一日复权收益拆成开盘到午间、午后到尾盘、最后若干分钟贡献，并记录日内高低点位置、收盘距最高/最低的距离以及近几日累计收益路径。

### 第一批已登记变体

- `VAR-PREV-PATH-001-01`：T-1收盘相对T-2收盘的可比收益，使用各时点已生效的分红送转/除权参考使两价可比，买卖方向保留原始收益正负。
- `VAR-PREV-PATH-001-02`：T-1收盘相对T-4收盘的3交易日可比累计收益，只用截至T-1已生效公司行动和有效价格。
- `VAR-PREV-PATH-001-03`：T-1收盘相对T-6收盘的5交易日可比累计收益，只用截至T-1已生效公司行动和有效价格。
- `VAR-PREV-PATH-001-04`：T-1收盘相对T-2收盘的可比收益，使用各时点已生效的分红送转/除权参考使两价可比，买卖方向保留原始收益正负。；减去当时已公开且已生效的行业内剔除本股后的同口径中位数。 有正负号的收益、跳空、买卖差不取对数；本变体直接作用于上述原量。 行业相对值减去当时已公开且生效的行业内、剔除本股后的同口径中位数。
- `VAR-PREV-PATH-001-05`：T-1收盘相对T-2收盘的可比收益，使用各时点已生效的分红送转/除权参考使两价可比，买卖方向保留原始收益正负。；减去截至T-1最近60个同口径观测的均值并除样本标准差，至少40个有效值、标准差为0时缺失。 有正负号的收益、跳空、买卖差不取对数；本变体直接作用于上述原量。 历史基准为截至T-1的前60个同口径观测、至少40个有效值、样本标准差；不足或标准差为0时缺失。
- `VAR-PREV-PATH-001-06`：T-1收盘位置=(close−low)/(high−low)，只用T-1日线，取值0到1；high等于low或任一价格缺失时缺失。
- `VAR-PREV-PATH-001-07`：T-1收盘距T-1日内最低价的距离，只用T-1日线；距离方向、单位及分母待定P05。
  - dropped_reason 原文：P05：收盘距最高和最低的距离合为-06收盘位置

## FAM-RESPONSE-REFILL-001 · 对侧净补单对已发生冲击的吸收

来源：[research/factor-candidates/families/FAM-RESPONSE-REFILL-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-RESPONSE-REFILL-001.yaml)。

### 登记字段

```yaml
family_id: FAM-RESPONSE-REFILL-001
dimension_id: DIM-PRICE-RESPONSE
name: 对侧净补单对已发生冲击的吸收
route: A
a_question:
- Q2
role: conditioner
scope: stock
computed_forms:
- raw
- ratio_to_depth
- ts_zscore_own_history
- other
computed_forms_note: 在10秒算法净流冲击箱开始前，冻结对侧最佳五档对应的绝对价格区间。买向事件观察卖侧、卖向事件观察买侧；统计事件结束后10秒该固定区间的新增被动委托股数减全部撤单股数，再除该事件箱内该区间被主动成交消耗的股数，按买向事件和卖向事件分别取中位数。算法分数按冲击箱结束时冻结，事件按算法主动净流绝对额/ADV超过过去20日开盘箱值75%分位选取，选中后跳过10秒；结束不得晚于09:34:50。分母为0、订单量不守恒或某方向有效事件不足2个时缺失。
status: reviewed
```

### observation 原文

> 在10秒算法净流冲击箱开始前，冻结对侧最佳五档对应的绝对价格区间。买向事件观察卖侧、卖向事件观察买侧；统计事件结束后10秒该固定区间的新增被动委托股数减全部撤单股数，再除该事件箱内该区间被主动成交消耗的股数，按买向事件和卖向事件分别取中位数。算法分数按冲击箱结束时冻结，事件按算法主动净流绝对额/ADV超过过去20日开盘箱值75%分位选取，选中后跳过10秒；结束不得晚于09:34:50。分母为0、订单量不守恒或某方向有效事件不足2个时缺失。

### 第一批已登记变体

该提交中未登记 variants。

## FAM-RESPONSE-RETENTION-001 · 已完成订单流冲击的价格保留

来源：[research/factor-candidates/families/FAM-RESPONSE-RETENTION-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-RESPONSE-RETENTION-001.yaml)。

### 登记字段

```yaml
family_id: FAM-RESPONSE-RETENTION-001
dimension_id: DIM-PRICE-RESPONSE
name: 已完成订单流冲击的价格保留
route: A
a_question:
- Q2
- Q3
role: conditioner
scope: stock
computed_forms:
- raw
- ts_zscore_own_history
- other
- cs_rank
- industry_relative
computed_forms_note: '扫描10秒箱，按箱结束时已经可见的算法识别分数冻结标签；算法主动净成交绝对额/ADV超过该股过去20日同一开盘窗口箱值的75%分位、且箱内价格沿净流方向至少移动1个tick时选为事件。每选中一箱，跳过其后30秒以避免重复计同一响应。令d为该箱算法净流方向，比较d乘事件后30秒相对事件前的中间价变动，与d乘事件结束时相对事件前变动之比；主量对买向、卖向事件分别取比值中位数，分别存为本族方向变体。事件结束不得晚于09:34:30；30秒端点只能用09:35前报价。某一方向有效事件少于2个、初始位移不足1 tick或报价缺失时缺失。

  已实现冲击的窗口内回撤率和价格留存率'
status: reviewed
```

### observation 原文

> 报告a：
> 扫描10秒箱，按箱结束时已经可见的算法识别分数冻结标签；算法主动净成交绝对额/ADV超过该股过去20日同一开盘窗口箱值的75%分位、且箱内价格沿净流方向至少移动1个tick时选为事件。每选中一箱，跳过其后30秒以避免重复计同一响应。令d为该箱算法净流方向，比较d乘事件后30秒相对事件前的中间价变动，与d乘事件结束时相对事件前变动之比；主量对买向、卖向事件分别取比值中位数，分别存为本族方向变体。事件结束不得晚于09:34:30；30秒端点只能用09:35前报价。某一方向有效事件少于2个、初始位移不足1 tick或报价缺失时缺失。
>
> 报告b：
> 对 09:30–09:35 已发生的算法方向价格冲击，记录达到的最大同向位移、随后到 09:35 前最后可用价格的回撤，以及冲击后若干秒/分钟内中间价是否仍位于冲击后的新水平。

### 第一批已登记变体

该提交中未登记 variants。

## FAM-RESPONSE-SLOPE-001 · 单位算法主动流的已发生价格响应

来源：[research/factor-candidates/families/FAM-RESPONSE-SLOPE-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-RESPONSE-SLOPE-001.yaml)。

### 登记字段

```yaml
family_id: FAM-RESPONSE-SLOPE-001
dimension_id: DIM-PRICE-RESPONSE
name: 单位算法主动流的已发生价格响应
route: A
a_question:
- Q2
role: conditioner
scope: stock
computed_forms:
- raw
- ts_zscore_own_history
- industry_relative
- other
- ratio_to_adv
- ratio_to_depth
- cs_rank
computed_forms_note: 将09:30–09:35划为30个不重叠10秒箱。每箱x为识别加权算法主动净成交金额除以截至T−1的20日平均成交额，再乘100，单位为1% ADV；y为箱内双边中间价收益bp，减去同箱、当时行业成员中排除自身后的等权收益。主量为这些箱内x与y的协方差除以x方差，即带常数项的描述性响应斜率。至少20个有效报价箱、其中至少10个有算法主动成交，且x方差大于0，否则缺失。
status: reviewed
```

### observation 原文

> 报告a：
> 将09:30–09:35划为30个不重叠10秒箱。每箱x为识别加权算法主动净成交金额除以截至T−1的20日平均成交额，再乘100，单位为1% ADV；y为箱内双边中间价收益bp，减去同箱、当时行业成员中排除自身后的等权收益。主量为这些箱内x与y的协方差除以x方差，即带常数项的描述性响应斜率。至少20个有效报价箱、其中至少10个有算法主动成交，且x方差大于0，否则缺失。
>
> 报告b：
> 09:30–09:35 与算法净方向一致的价格变化，除以算法净成交金额相对 ADV 的比例；另一变体除以算法净量相对当时对侧深度的比例。价格变化需要扣除同期市场/行业共同收益。

### 第一批已登记变体

该提交中未登记 variants。

## FAM-VOL-LIMITROOM-001 · 价格限制下的剩余移动空间

来源：[research/factor-candidates/families/FAM-VOL-LIMITROOM-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-VOL-LIMITROOM-001.yaml)。

### 登记字段

```yaml
family_id: FAM-VOL-LIMITROOM-001
dimension_id: DIM-PRICE-LIMIT
name: 价格限制下的剩余移动空间
route: A
a_question:
- Q2
- Q4
role: conditioner
scope: stock
computed_forms:
- raw
- other
computed_forms_note: 以09:35前最后有效成交价为参考，分别计算距当日有效涨停价的上涨空间bp和距跌停价的下跌空间bp；只使用在最近60秒内发生并已收到的成交。涨跌停价格按证券、日期、ST及上市阶段读取/计算，不能硬编码全市场10%或20%。两个距离是同一族的方向变体。无价格限制的交易日标为不适用，既不填零也不使用无限大。
status: reviewed
```

### observation 原文

> 以09:35前最后有效成交价为参考，分别计算距当日有效涨停价的上涨空间bp和距跌停价的下跌空间bp；只使用在最近60秒内发生并已收到的成交。涨跌停价格按证券、日期、ST及上市阶段读取/计算，不能硬编码全市场10%或20%。两个距离是同一族的方向变体。无价格限制的交易日标为不适用，既不填零也不使用无限大。

### 第一批已登记变体

该提交中未登记 variants。

## FAM-VOL-STATE-001 · 常态波动尺度与开盘波动偏离

来源：[research/factor-candidates/families/FAM-VOL-STATE-001.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-VOL-STATE-001.yaml)。

### 登记字段

```yaml
family_id: FAM-VOL-STATE-001
dimension_id: DIM-VOLATILITY-STATE
name: 常态波动尺度与开盘波动偏离
route: A
a_question:
- Q2
- Q4
role: conditioner
scope: stock
computed_forms:
- raw
- cs_rank
- industry_relative
- ts_zscore_own_history
- other
- vs_prior_window
computed_forms_note: 主量同时保留截至T−1的20日复权收盘收益标准差，以及09:30–09:35固定3秒网格双边中间价收益平方和的平方根；当日开盘值再除以过去20个完整交易日同一开盘窗口同口径值的中位数，作为本族的历史相对形式。历史不足10日、历史中位数为0、当日网格有效覆盖不足90%时缺失，不把缺报价或封板造成的零变动视为低风险。
status: reviewed
```

### observation 原文

> 报告a：
> 主量同时保留截至T−1的20日复权收盘收益标准差，以及09:30–09:35固定3秒网格双边中间价收益平方和的平方根；当日开盘值再除以过去20个完整交易日同一开盘窗口同口径值的中位数，作为本族的历史相对形式。历史不足10日、历史中位数为0、当日网格有效覆盖不足90%时缺失，不把缺报价或封板造成的零变动视为低风险。
>
> 报告b：
> 过去若干日真实波动/高低振幅相对自身历史的水平，以及 09:30–09:35 已发生的中间价或成交价波动相对该历史基准的倍数；另标记单次异常跳跃和涨跌停截断。

### 第一批已登记变体

- `VAR-VOL-STATE-001-01`：截至T-1的前20个交易日当时可比复权收盘收益的样本标准差（ddof=1），至少15个有效收益；停牌日剔除，不记零；不足15个或价格/公司行动不可知时缺失，不使用T日收盘或未来公司行动回填。
- `VAR-VOL-STATE-001-02`：截至T-1的前20个交易日当时可比复权收盘收益的样本标准差（ddof=1），至少15个有效收益；停牌日剔除，不记零；不足15个或价格/公司行动不可知时缺失，不使用T日收盘或未来公司行动回填。；减去T-1已生效且当时已公开的行业内剔除本股后的同口径中位数。 行业相对及自身历史标准化均先对正的主量取自然对数；非正值缺失。 行业相对值减去当时已公开且生效的行业内、剔除本股后的同口径中位数。
- `VAR-VOL-STATE-001-03`：截至T-1的前20个交易日当时可比复权收盘收益的样本标准差（ddof=1），至少15个有效收益；停牌日剔除，不记零；不足15个或价格/公司行动不可知时缺失，不使用T日收盘或未来公司行动回填。；减去截至T-1最近60个同口径观测的均值并除样本标准差，至少40个有效值、标准差为0时缺失。 行业相对及自身历史标准化均先对正的主量取自然对数；非正值缺失。 历史基准为截至T-1的前60个同口径观测、至少40个有效值、样本标准差；不足或标准差为0时缺失。
- `VAR-VOL-STATE-001-04`：截至T-1的历史真实波动相对自身历史水平；窗口、具体量与分母待定P11；仅登记日线历史部分。
  - dropped_reason 原文：P11：真实波动幅度与高低振幅基本相同，仅保留-05
- `VAR-VOL-STATE-001-05`：截至T-1前20个交易日(high−low)/当日有效参考前收的算术均值×10000，单位bp，至少15个有效日；剔除停牌日，前收非正、价格无效或有效日不足时缺失。

## FAM-XDAY-RETENTION-002 · 历史同向算法流的价格留存率

来源：[research/factor-candidates/families/FAM-XDAY-RETENTION-002.yaml](https://github.com/MengerWen/sirui-quant-research/blob/cf028c18e2171d4e60440b379d6b393cb1ca3b48/research/factor-candidates/families/FAM-XDAY-RETENTION-002.yaml)。

### 登记字段

```yaml
family_id: FAM-XDAY-RETENTION-002
dimension_id: DIM-EXEC-CROSSDAY
name: 历史同向算法流的价格留存率
route: A
a_question:
- Q3
role: conditioner
scope: stock
computed_forms:
- raw
- ts_zscore_own_history
- other
computed_forms_note: 历史同向冲击的后续价格留存比例
status: reviewed
```

### observation 原文

> 历史留存率按买向、卖向分别计算，不按“与今日方向相同”筛选。用历史已有算法因子值确定各日买向、卖向，比较历史日 09:30–09:35 已实现的同方向价格移动与该日 11:29、收盘或下一交易日开盘仍保留的比例，再做稳健汇总。只使用截至 T-1 已完整可得的历史收益；输入为已有因子值、日线和分钟线价格，不恢复逐单成交。（第 2 轮审核修改，用户 2026-10-31 确认）

### 第一批已登记变体

该提交中未登记 variants。

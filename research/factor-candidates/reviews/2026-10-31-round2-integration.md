# 第2轮因子族整合说明

执行日期：2026-10-31。执行[PLAN B部分](../../../PLAN/2026-10-30-factor-candidates-round2.md)。输入为sources中的报告a、报告b的docx原件及其文本副本；三份文件SHA-256与INDEX一致。报告b的22个族全部逻辑六段与docx逐字比对通过。

**52条新增建议归为48个新族：23个specified、25个idea。** 两份总表各含既有基差族，故[对照表](2026-10-31-round2-crosswalk.md)有54行，每行都有最终ID与理由。含原来的基差族及8个参照族，目录共57个族、72个维度；15个P0均有族覆盖。状态未推进到reviewed。

规则以README为准。README、dimensions.yaml、既有9个族和本轮PLAN保持原字节。本轮不登记变体、不计算因子、相关系数或模型，不查询Doris/RQData，不访问服务器，不改其他任务的检出、结果或队列。

## 1. 各维度与合并

| P0维度 | 本轮新族 | 含既有族的总数 | specified / idea（仅新族） |
| --- | --- | --- | --- |
| DIM-ALGO-CROWDING | 4 | 4 | 2 / 2 |
| DIM-AUCTION-DEMAND | 3 | 3 | 0 / 3 |
| DIM-AUCTION-PRICE | 3 | 3 | 1 / 2 |
| DIM-ETF-ORDERFLOW | 4 | 4 | 2 / 2 |
| DIM-EVENT-CLOCK | 3 | 3 | 0 / 3 |
| DIM-EXEC-CROSSDAY | 3 | 3 | 1 / 2 |
| DIM-EXEC-PROGRESS | 4 | 4 | 2 / 2 |
| DIM-FUT-BASIS | 1 | 2 | 0 / 1 |
| DIM-INDUSTRY-FLOW | 3 | 3 | 2 / 1 |
| DIM-MARKET-OPEN | 3 | 3 | 2 / 1 |
| DIM-OVERNIGHT-GAP | 3 | 3 | 0 / 3 |
| DIM-PREV-ACTIVITY | 3 | 3 | 3 / 0 |
| DIM-PREV-RETURNS | 4 | 4 | 3 / 1 |
| DIM-PRICE-RESPONSE | 4 | 4 | 3 / 1 |
| DIM-VOLATILITY-STATE | 3 | 3 | 2 / 1 |

| 报告b原ID | 并入最终ID | 理由 |
| --- | --- | --- |
| FAM-ACTIVITY-CAPACITY-001 | FAM-ACTIVITY-CAPACITY-001 | 同为历史成交容量吸收同样名义余单、削弱冲击；窗口、换手及标准化留在族内。 |
| FAM-ACTIVITY-TRADESIZE-002 | FAM-ACTIVITY-GRAIN-001 | 同为成交额/笔数衡量历史撮合粒度并控制识别混淆；均不预设收益方向。 |
| FAM-IMPACT-RETENTION-002 | FAM-RESPONSE-RETENTION-001 | 同为已发生算法方向冲击的价格保留，越保留同侧信号越强；固定响应窗与整段回撤口径并列保留。 |
| FAM-IND-LEADLAG-002 | FAM-INDUSTRY-LEADLAG-001 | 同为流动性同业先动、本股滞后的正向追赶；选择同业和残差映射的差别留作定义待审。 |


合并族的六段逻辑分别逐字注明报告a、b；a_question与computed_forms取并集，同类数据字段合在已有完整数据行中。行业领先滞后族保留了“历史成交额冻结同业”与“历史候选中按当日相对收益选领先者”两种观测定义，下一轮登记变体前须审核选样合同；本轮没有替报告裁决。价格留存族同时保留30秒事件保留和整窗回撤，两者也不在本轮展开成列。

既有FAM-BASIS-IM-001保持idea。报告a建议的正贴水压力定义、同实际合约回看、到期与换月处理，以及“已有期货空头未必因贴水扩大即时亏损”的机制表述，均在原报告第88行起；本轮提交范围只有新族文件，因此没有覆盖原族。报告b只在总表列出该族。相关建议交Claude审核，不以本次登记视为已修改既有判断。

## 2. 缺失字段与未知方向

以下是当前登记缺失的必填字段。data.status按数据清单和A部分凭证补齐，review为空列表；空列表不代表审核通过。其余必填字段不靠占位值补齐，字段缺失者保留idea。

| 族 | 缺失字段 |
| --- | --- |
| FAM-AUCDEMAND-IMB-001 | data[0].frequency；data[0].history_from；data[0].coverage；data[0].point_in_time；data[1].frequency；data[1].history_from；data[1].coverage；data[1].point_in_time |
| FAM-AUCPRICE-STABILITY-001 | data[0].frequency；data[0].history_from；data[0].coverage；data[0].point_in_time |
| FAM-AUCTION-IMBALANCE-001 | data[1].history_from |
| FAM-AUCTION-REVISION-001 | data[1].history_from |
| FAM-AUCTION-WITHDRAWAL-001 | data[1].history_from |
| FAM-BASIS-LEAD-002 | data[0].frequency；data[0].history_from；data[0].coverage；data[0].point_in_time；data[1].frequency；data[1].history_from；data[1].coverage；data[1].point_in_time |
| FAM-CROWD-RETREAT-002 | data[0].frequency；data[0].history_from；data[0].coverage；data[0].point_in_time |
| FAM-CROWD-SYNC-001 | data[0].frequency；data[0].history_from；data[0].coverage；data[0].point_in_time |
| FAM-ETF-ARB-002 | data[0].frequency；data[0].history_from；data[0].coverage；data[0].point_in_time；data[1].frequency；data[1].history_from；data[1].coverage；data[1].point_in_time；data[2].frequency；data[2].history_from；data[2].coverage；data[2].point_in_time |
| FAM-ETF-BASKET-001 | data[0].frequency；data[0].history_from；data[0].coverage；data[0].point_in_time；data[1].frequency；data[1].history_from；data[1].coverage；data[1].point_in_time；data[2].frequency；data[2].history_from；data[2].coverage；data[2].point_in_time |
| FAM-EVENT-AGE-001 | data[0].history_from；data[1].history_from；data[2].history_from |
| FAM-EVENT-CONGESTION-001 | data[0].history_from；data[1].history_from |
| FAM-EVENT-FIRSTWINDOW-001 | data[0].frequency；data[0].history_from；data[0].coverage；data[0].point_in_time；data[1].frequency；data[1].history_from；data[1].coverage；data[1].point_in_time；data[2].frequency；data[2].history_from；data[2].coverage；data[2].point_in_time |
| FAM-GAP-ABSORB-001 | data[0].frequency；data[0].history_from；data[0].coverage；data[0].point_in_time；data[1].frequency；data[1].history_from；data[1].coverage；data[1].point_in_time；data[2].frequency；data[2].history_from；data[2].coverage；data[2].point_in_time；data[3].frequency；data[3].history_from；data[3].coverage；data[3].point_in_time |
| FAM-GAP-REJECTION-001 | data[0].history_from |
| FAM-GAP-STATE-001 | data[0].history_from |
| FAM-IMPACT-ELASTICITY-001 | data[0].frequency；data[0].history_from；data[0].coverage；data[0].point_in_time；data[1].frequency；data[1].history_from；data[1].coverage；data[1].point_in_time；data[2].frequency；data[2].history_from；data[2].coverage；data[2].point_in_time |
| FAM-IND-FLOW-001 | data[0].frequency；data[0].history_from；data[0].coverage；data[0].point_in_time；data[1].frequency；data[1].history_from；data[1].coverage；data[1].point_in_time |
| FAM-MKTOPEN-REGIME-001 | data[0].frequency；data[0].history_from；data[0].coverage；data[0].point_in_time；data[1].frequency；data[1].history_from；data[1].coverage；data[1].point_in_time |
| FAM-PREVPATH-SHAPE-001 | data[0].frequency；data[0].history_from；data[0].coverage；data[0].point_in_time；data[1].frequency；data[1].history_from；data[1].coverage；data[1].point_in_time |
| FAM-PROGRESS-CAP-001 | data[0].frequency；data[0].history_from；data[0].coverage；data[0].point_in_time；data[1].frequency；data[1].history_from；data[1].coverage；data[1].point_in_time；data[2].frequency；data[2].history_from；data[2].coverage；data[2].point_in_time |
| FAM-PROGRESS-PACE-002 | data[0].frequency；data[0].history_from；data[0].coverage；data[0].point_in_time；data[1].frequency；data[1].history_from；data[1].coverage；data[1].point_in_time |
| FAM-VOL-REGIME-001 | data[0].frequency；data[0].history_from；data[0].coverage；data[0].point_in_time；data[1].frequency；data[1].history_from；data[1].coverage；data[1].point_in_time；data[2].frequency；data[2].history_from；data[2].coverage；data[2].point_in_time |
| FAM-XDAY-PERSIST-001 | data[0].frequency；data[0].history_from；data[0].coverage；data[0].point_in_time；data[1].frequency；data[1].history_from；data[1].coverage；data[1].point_in_time |
| FAM-XDAY-RETENTION-002 | data[0].frequency；data[0].history_from；data[0].coverage；data[0].point_in_time；data[1].frequency；data[1].history_from；data[1].coverage；data[1].point_in_time |


direction.sign=unknown的族：FAM-ACTIVITY-GRAIN-001、FAM-CROWD-WITHDRAWAL-001、FAM-EVENT-FIRSTWINDOW-001、FAM-GAP-STATE-001、FAM-MARKET-GAP-001、FAM-PREV-PATH-001、FAM-VOL-STATE-001。这些原报告明确不指定无条件方向，保持原判断；没有把unknown改成单调方向。非单调族的原shape说明按已有校验器格式转为direction.note，other形式的说明来自原computed_forms或logic.observation原文。

## 3. 方向、预测对象与合同分歧

| 相近族/内容 | 分歧或风险 | 本轮处理 |
| --- | --- | --- |
| CROWD-COMMONFLOW / CROWD-SYNC | a是有符号共同主动金额预测市场收益；b是同步/集中度对信号强度的倒U形。不是同一个预测对象。 | 分开；不将极端共同净流直接等同信号反转。 |
| CROWD-WITHDRAWAL / CROWD-RETREAT | a的f126广度unknown：执行退让与对侧供给退出可能给相反效果；b对多股撤单、深度与续发同步收缩给negative。 | 分开，保留竞争渠道。 |
| EXEC-LOAD / PROGRESS-CAP | a的买正卖负负载预测收益positive；b的占容量规模预测信号强度倒U形。 | 分开，不把同分母当成同方向。 |
| EXEC-PACE / PROGRESS-PACE | a用当日各段全部真实成交额作分母，预测有符号收益；b用历史同分钟正常曲线，预测同方向信号强度。 | 暂分开；可能为共同执行速度族，交审核。 |
| EXEC-CROSSDAY / XDAY-PERSIST | a历史f54买卖差预测收益；b以今日方向为参照，另含金额/ADV及节奏相似，预测强度。 | 暂分开；不能以历史聚合f54恢复金额和事件时间。 |
| PREV-PATH / PREVPATH-SHAPE | a为历史收益暴露control，方向unknown；b为平滑同向增强、衰竭减弱的conditioner。 | 分开，保留机制和方向判断。 |
| AUCTION-INSTABILITY / AUCPRICE-STABILITY | a反复程度negative；b稳定度positive，原量标度相反，且b同时包含单向漂移与最终价偏离。 | 不是已证实的经济方向冲突；先分开，可能可并。 |
| AUCTION-IMBALANCE / AUCDEMAND-IMB | a有符号缺口预测收益；b缺口与算法方向一致程度预测强度。 | 暂分开；同一底层数据，可能高度相关。 |
| RESPONSE-SLOPE / IMPACT-ELASTICITY | a多箱协方差斜率positive；b整窗比率对强度倒U，极端段判断不同。 | 分开，交审核。 |
| VOL-STATE / VOL-REGIME | a高风险放大冲击、异常噪声削弱辨识的净方向unknown；b极高/异常波动negative。 | 分开，不代选预测方向。 |
| INDUSTRY-ALGOFLOW / IND-FLOW | 同为其他股票行业共同流，但a为金额/ADV的行业内外差、predictor/stock；b为证据广度和同步度、conditioner/industry，同时direction.target=return。leave-one-out又使同业股票取值不同。 | 保留原role/scope/target并列审；作用层级与角色需审核，未自行改为stock或predictor。 |
| ETF-PRESSURE / ETF-BASKET / ETF-ARB | a外部有符号ETF压力预测收益positive；b的匹配程度调节公司特质信号negative；折溢价隐含股票腿与主动压力又是不同机制。 | 分开。ETF-LEAD是收益差先行B路线，不当绝对折溢价使用。 |
| EVENT-AGE / EVENT-FIRSTWINDOW | a仅在新财报、算法与开盘跳空同向的分支中年龄negative；b没有公告语义时净方向unknown。 | 分开，保留条件差别。 |
| MKTOPEN-REGIME | scope=market要求同日全股相同，但原观测又写“不使用目标股自身信息构造市场值”；逐目标剔除会改变作用层级。 | 保留原文列为合同待审，未用当前登记确认实现可行。 |


## 4. 逐列查重与可能可以合并的族

48个族的nearest_existing均已落到现有材料中的具体基础因子，逐行差别见[查重表](2026-10-31-round2-overlap.md)。期现和公告没有同机制旧列，仍分别写出f76/f78和f04/cph01作为最近的价格/时钟类对照，并明确其不包含期货或公告。measured_max_abs_corr全部为空，没有计算相关系数。

| 原报告描述 | 现有材料实际合同 | 审核影响 |
| --- | --- | --- |
| a的f78_algo_trend8、f79_algo_trend8 | 材料实际名称为f78_algo_trend32_align、f79_algo_trend32_oppose；f76/f77才是8事件趋势。 | 只规范参照ID，保留原逻辑；不得按错窗口认定新增信息。 |
| a将f54列写成f54_algo_union_strength__side_buy | 基础名是f54_algo_union_strength，实际完整列还含den_all_orders、win_0930_0935；方向是展开token。 | 落到基础因子；它不是金额或机构概率。 |
| 两份报告的算法成交额/算法净流 | f54为成员最强证据；f110/f111为同股主动压力且按正式Nv/订单口径归约，不是人民币金额。 | 金额族须有逐单真实成交关联，不能用已有列乘总成交额。 |
| a的f84/f85压缩写法 | f84_algo_same_best_thickness、f85_algo_opponent_best_thickness是同/对侧最优厚度比。 | 登记写完整基础名；不等于历史ADV。 |
| b用cph01/cph02参照共同撤退 | 两者检测撤单相位多峰结构与跨周期相干，不是普通撤单率；f59是同价位前方队量比例。 | 只是近邻，不能认为旧列已经覆盖同步撤供给或算法续发下降。 |
| b价格留存只列f44/f45/f46/f81 | 这些是局部盘口响应模板；材料另有f90/f135整窗回撤/上行及f95即时冲击。 | 查重补上f90/f95，保留事件锚与整窗路径的区别。 |
| a的dm03/dm04价格空间 | 深市dm03/dm04是提交订单对盘口档位的价量约束；沪市depth没有这两项。 | 不同于交易所涨跌停剩余收益空间，不按名称当作重复。 |


可能可以合并或构造上高度相关，均未在本轮作裁决：EXEC-PACE/PROGRESS-PACE，EXEC-CROSSDAY/XDAY-PERSIST，AUCTION-INSTABILITY/AUCPRICE-STABILITY，AUCTION-IMBALANCE/AUCDEMAND-IMB，INDUSTRY-ALGOFLOW/IND-FLOW，GAP-REJECTION/GAP-ABSORB；各自的预测对象、分母或作用层级差别见上表。RESPONSE-SLOPE/IMPACT-ELASTICITY、VOL-STATE/VOL-REGIME另有极端段方向分歧。

共享基础量也不等于独立信息：ACTIVITY-CAPACITY的ADV正是EXEC-LOAD及PROGRESS-CAP的分母；CROWD-COMMONFLOW是个股负载的市场汇总，INDUSTRY-ALGOFLOW是行业内外汇总；ETF-PRESSURE/ETF-BASKET共享ETF主动压力与权重。GAP-STATE、AUCTION-REVISION、MARKET-GAP共享隔夜或竞价价格路径，GAP-REJECTION与B路线MARKET-ABSORB共享开盘收益。它们按机制保留，但不预判相关系数是否超过0.95。

## 5. 可得性与09:35截断

依据[10-27清单](../data-inventory-20261027.md)和[A部分数据核对](2026-10-30-round2-data-checks.md)及其JSON。每个族的每项availability.inputs均有核对记录，见[验收JSON](2026-10-31-round2-validation.json)的availability_checks。

| 输入类 | 已知边界 | 登记处理 |
| --- | --- | --- |
| 股票日线与参考数据 | 清单确认类型存在，日线最早2000年；历史股本、ST、公司行动、停牌与退市/PIT仍须逐字段验收。 | 可覆盖的原始类型为per_inventory_1027，不将完整历史签成verified。 |
| 竞价价格/匹配量/未匹配量 | 深市000001单日09:25成交与open一致；沪市600000窄窗0行不能推出没有竞价成交。两市官方投影可读，虚拟价、最终清算及未匹配方向未全签收。 | 相关数据to_check；不以全簿残量差替代最终清算价未匹配量。 |
| 完整竞价余单与撤回 | 通用回放需要09:15起事件；09:30起生产输入不能证明09:25队列。 | AUCTION-WITHDRAWAL保持to_check；未跑回放，未修改网关。 |
| 股票/指数/期货分钟线 | A部分价格更支持结束标签，但精确端点、量额及实时到达未全核；09:35标签只在已完成且实际收到时可用。 | 09:36不作输入；共同终点必须已知，数据保持to_check。未核对别的会话取数进度。 |
| 逐单识别权重与事件时标签 | 344/340列不含足以恢复算法成交金额、事件时间及当时成熟证据的信息。 | 金额、同步、事件响应族to_check；缺工件时成本按C3。 |
| 历史行业、ETF成员与权重 | 清单有行业和ETF成分种类；不能从名单推得当时披露权重、首发时间、PCF或全历史成员。 | 要求历史权重/实际到达的数据to_check，不用当前名单回填。 |
| 公告首发/到达/版本 | 已知元信息接口不等于真实首次公开；create_tm为入库时间，不能直接当首发。 | 精确年龄、首个交易窗及全市场拥挤保持to_check。 |


P0依赖的新细节主要是逐单工件、历史披露权重、首次公开/到达及完整字段语义；单日单证券的存在性查询不能签收这些历史或实时合同。本轮没有新增小查询，未用查询不足否定族逻辑，也没有把to_check改成unavailable。dimensions.yaml无状态变化，因此未改。

### 可能用到未来信息

没有发现必须依赖当日09:35以后数据才能定义的族；以下实现边界仍可能引入未来信息，尚不能报告为生产已验收。

| 相关族 | 可能的未来信息 | 原报告已有截止及待核点 |
| --- | --- | --- |
| 全部当日分钟与跨证券族 | 把09:36结束标签、尚未实际收到的09:35线或各股不同终点并入特征。 | 最晚09:35标签且线已完成/已收到；否则使用已知共同终点。报告中的09:36禁止说明不算可用输入。 |
| RESPONSE-RETENTION、RESPONSE-REFILL、IMPACT-ELASTICITY等 | 尾部事件再向后观察10/30秒，或以稍后价格响应补出的算法标签选早先事件。 | 事件标签须按当时证据冻结，响应全部在09:35前完成；a分别要求结束不晚于09:34:30/09:34:50。 |
| EVENT-AGE、EVENT-CONGESTION、EVENT-FIRSTWINDOW | 使用09:35后公告、最终全天公告清单、事后更正稿或入库时刻冒充首次公开。 | 版本的首发与实际收到均须不晚于09:35；全市场完整性待核。 |
| XDAY-RETENTION | 历史事件按后续11:29、收盘、下一交易日开盘衡量；误把今天尚未完成的事件纳入历史，或把复权/版本后修当时可知。 | 只能纳入截至决策前已经完整观测的历史路径；T-1事件的次日开盘可在今日09:25已知，但原inputs未逐项列其来源和今日方向，须补合同。 |
| ADV、容量、波动、股票名单与权重相关族 | 当日最终成交量/换手、高低收、未来公司行动、当前成分名单回填历史。 | 历史基准截至T-1；当日只取截断价格/事件；必须核对应时版本。 |


## 6. 成本与下载量

成本按当前所需完整输入路径填写，不把原始数据种类已存在当成中间工件已留存。下表逐族列最终档位；报告b多项C2在未证实事件工件可复用时保守计C3。相同族的窗口、方向和标准化仍不展开。

| 族 | 最终成本 | 原报告成本/补充 |
| --- | --- | --- |
| FAM-ACTIVITY-ATTENTION-001 | C0 | a:C0→C0 |
| FAM-ACTIVITY-CAPACITY-001 | C0 | a:C0→C0；b:C0→C0 |
| FAM-ACTIVITY-GRAIN-001 | C0 | a:C0→C0；b:C0→C0 |
| FAM-AUCDEMAND-IMB-001 | C2 | b:C2→C2 |
| FAM-AUCPRICE-STABILITY-001 | C2 | b:C2→C2 |
| FAM-AUCTION-IMBALANCE-001 | C2 | a:C2→C2 |
| FAM-AUCTION-INSTABILITY-001 | C2 | a:C2→C2 |
| FAM-AUCTION-REVISION-001 | C2 | a:C2→C2 |
| FAM-AUCTION-WITHDRAWAL-001 | C3 | a:C3→C3 |
| FAM-BASIS-LEAD-002 | C1 | b:C1→C1 |
| FAM-CROWD-COMMONFLOW-001 | C3 | a:C3→C3 |
| FAM-CROWD-RETREAT-002 | C3 | b:C2→C3 |
| FAM-CROWD-SYNC-001 | C3 | b:C2→C3 |
| FAM-CROWD-WITHDRAWAL-001 | C0 | a:C0→C0 |
| FAM-ETF-ARB-002 | C2 | b:C2→C2 |
| FAM-ETF-BASKET-001 | C2 | b:C2→C2 |
| FAM-ETF-LEAD-001 | C2 | a:C2→C2 |
| FAM-ETF-PRESSURE-001 | C2 | a:C2→C2 |
| FAM-EVENT-AGE-001 | C0 | a:C0→C0 |
| FAM-EVENT-CONGESTION-001 | C0 | a:C0→C0 |
| FAM-EVENT-FIRSTWINDOW-001 | C0 | b:C0→C0 |
| FAM-EXEC-CROSSDAY-001 | C0 | a:C0→C0 |
| FAM-EXEC-LOAD-001 | C3 | a:C3→C3 |
| FAM-EXEC-PACE-001 | C3 | a:C3→C3 |
| FAM-GAP-ABSORB-001 | C1 | b:C1→C1 |
| FAM-GAP-REJECTION-001 | C2 | a:C2→C2 |
| FAM-GAP-STATE-001 | C2 | a:C2→C2 |
| FAM-IMPACT-ELASTICITY-001 | C3 | b:C2→C3 |
| FAM-IND-FLOW-001 | C3 | b:C2→C3 |
| FAM-INDUSTRY-ALGOFLOW-001 | C3 | a:C3→C3 |
| FAM-INDUSTRY-LEADLAG-001 | C2 | a:C1→C1；b:C2→C2 |
| FAM-MARKET-ABSORB-001 | C1 | a:C1→C1 |
| FAM-MARKET-GAP-001 | C1 | a:C1→C1 |
| FAM-MKTOPEN-REGIME-001 | C1 | b:C1→C1 |
| FAM-PREV-CLOSE-001 | C1 | a:C1→C1 |
| FAM-PREV-LIMIT-001 | C0 | a:C0→C0 |
| FAM-PREV-PATH-001 | C0 | a:C0→C0 |
| FAM-PREVPATH-SHAPE-001 | C1 | b:C1→C1 |
| FAM-PROGRESS-CAP-001 | C3 | b:C2→C3 |
| FAM-PROGRESS-PACE-002 | C3 | b:C2→C3 |
| FAM-RESPONSE-REFILL-001 | C3 | a:C3→C3 |
| FAM-RESPONSE-RETENTION-001 | C3 | a:C3→C3；b:C2→C2 |
| FAM-RESPONSE-SLOPE-001 | C3 | a:C3→C3 |
| FAM-VOL-LIMITROOM-001 | C2 | a:C2→C2 |
| FAM-VOL-REGIME-001 | C1 | b:C1→C1 |
| FAM-VOL-STATE-001 | C2 | a:C2→C2 |
| FAM-XDAY-PERSIST-001 | C3 | b:C2→C3 |
| FAM-XDAY-RETENTION-002 | C2 | b:C2→C2 |


| 需要补的数据 | 与既定取数PLAN的关系 | 本轮估算（不触发下载） |
| --- | --- | --- |
| 股票、六个指数、IF/IH/IC/IM主力分钟线 | 既定PLAN范围为2024-01-02至截止日；实际下载完成状态未检查。 | 相同证券日期字段不重复预算；实际合约/T-1选约与主力映射是否一致仍待核。 |
| 中证全指或其他固定宽基 | a明确可事先固定用沪深300替代；全指不在六指数清单。 | 若额外取1指数、683日、240行/日、64字节/行，未压缩约10,490,880字节；接口实际额度另按返回测。 |
| ETF分钟IOPV（ETF-ARB） | 不在既定股票/指数/期指全期PLAN；其余a的ETF压力/先行族直接用公司L2，不强制新取ETF分钟。 | 情景：20只ETF×683日×240根；timestamp+price+IOPV共24字节/行约78,681,600字节。若接口按整日OHLCV等64字节/行，约209,817,600字节（200.1MiB）。若覆盖清单1329只，64字节口径约13,942,379,520字节（13.0GiB）；上市日、实际ETF池、压缩与额度另核。 |
| PIT ETF权重、公告元信息与真实首发/到达 | 不在分钟全期PLAN；公司库已覆盖的参考表先复用。 | 仅作容量情景：20 ETF×300成分×683日×32字节约131MB；若公告每天1000条×683日×512字节约350MB。它们不是实测覆盖或供应商保证；首发/到达无法给出时继续to_check。 |
| 起点前历史暖启动 | 族中20/60日基准可能早于全期PLAN的2024-01-02，日线优先用公司库，开盘统计可用公司L2。 | 若额外走分钟接口，5000股×20日×240行×64字节约1,536,000,000字节；仅为全日返回上界情景，未授权下载。 |


C0主量若展开成分钟路径则相应C1，若改官方快照则C2；逐单重建为C3。INDUSTRY-LEADLAG合并族保留分钟与L2两种输入路径，最终按较高C2登记；RESPONSE-RETENTION按C3登记。ETF-ARB虽有分钟新下载，整体仍由L2聚合主导为C2。下载估算按未压缩行负载，不等于RQData计费额度、压缩落盘或网络传输实测值。

## 7. 出处抽查

31项外部作品/资料按DOI或URL去重：checked=yes 8、no 23、failed 0。出处脚本共发出66个有界链接请求，保留原链接HTTP、内容哈希及出版商登记，见[出处表](2026-10-31-round2-citations.md)和[JSON](2026-10-31-round2-citation-audit.json)。200但正文仅Redirecting、挑战页或只取得Crossref元数据的，不算yes。AMiner缺key且免费路由skill未安装，未调用收费接口，费用0；通过原始发布页和出版商登记继续完成本项。

Wang/Tu/Chang/Li的期现论文作者与出版商登记对应；Sato/Kanazawa原引文省略副标题；Wang 2019 ETF文献登记为Hua Wang、Liao Xu，作者待补全。以上不改sources原件；no不等于论文不存在。原报告给出的样本市场、期间和频率继续按原文留存，b若只给美国机构母单而未给期间/频率，仍是来源说明缺项；没有用其他版本或其他市场的样本补成已确认事实。

所有A股09:35预测方向都是待审核候选；理论、海外实证和交易所规则只支持各自有限部分。海外长周期、排除开盘的样本或公告后多日漂移，不构成本项目日内有效性的证据。来源受限者只能保留为报告提出的假说，不能以未核实文献作为唯一实证依据。

## 8. 族层覆盖空白

按族的a_question/B计数，含idea与specified及既有基差族；不按维度层routes并集计数。空白不自动构成需要新增族的决定。

| P0维度 | Q1–Q4、B中为0的格子 |
| --- | --- |
| DIM-ALGO-CROWDING | Q3、B |
| DIM-AUCTION-DEMAND | Q4、B |
| DIM-AUCTION-PRICE | Q1、Q2、B |
| DIM-ETF-ORDERFLOW | 无 |
| DIM-EVENT-CLOCK | Q2、B |
| DIM-EXEC-CROSSDAY | Q2、Q4、B |
| DIM-EXEC-PROGRESS | Q3、Q4、B |
| DIM-FUT-BASIS | Q1、Q2、Q3 |
| DIM-INDUSTRY-FLOW | Q2 |
| DIM-MARKET-OPEN | Q1、Q2 |
| DIM-OVERNIGHT-GAP | Q1、B |
| DIM-PREV-ACTIVITY | Q1 |
| DIM-PREV-RETURNS | 无 |
| DIM-PRICE-RESPONSE | Q1、Q4、B |
| DIM-VOLATILITY-STATE | Q1、Q3、B |


## 9. 停止条件与审核待办

| PLAN停止条件 | 本轮结果 |
| --- | --- |
| 报告未放入sources | 不触发，三份输入哈希一致，已提交。 |
| 数据查询失败或无权限 | 无新数据查询，无此类执行失败；未签收的历史、实时与字段语义保持to_check。 |
| 复用快照需改研究网关 | 未提出网关修改；沿用A部分路径可读的有限结论。 |
| 报告需要README外字段或枚举 | 未发现无法按现有字段承载的条目；shape/reason、other说明和nearest列表均做格式归位，未改README。 |
| 自写脚本缺陷 | 最终整理、完整性核对、校验与总览检查通过；无未修复缺陷。 |


未完成的是后续审核或数据合同签收：25个idea的元数据缺项、既有基差族的a版建议、行业作用层级/角色、市场逐目标剔除约束、相近族是否合并，以及竞价/分钟/事件标签/PIT权重/公告首发等数据合同。没有据此阻塞其他族入表；没有需要用户批准修改README的事项。

## 10. 验收与产物

校验通过：72个维度、57个族；OVERVIEW与生成器逐字一致。Windows隔离测试208项通过，pytest耗时8.17秒，启动器墙钟10.235秒，退出码0、无超时。54行来源对照、52条建议的312段逻辑、15个保护文件的哈希及所有本地来源链接均已核对通过。

正式保留源为GitHub main中的三份sources、INDEX、48个新族、自动OVERVIEW及本轮reviews。复用入口为validate_factor_candidates.CandidateLoader、_family/load_catalog和render_factor_candidates.render_overview；既有208项测试覆盖字段、枚举、ID、状态、引用与总览确定性。第1轮parse_reports.parse针对维度章节，不能解析本轮内嵌族YAML，因此只新增本任务有界提取/合并编排；check_sources.get的有界GET与Crossref核对方式沿用，目标清单与输出独立。本轮只有本地小型文档处理及网络IO，没有公司CPU重阶段，不开展16核吞吐试验。

本地任务目录为D:/MG/_TaskRuntime/sirui/factor-candidates-round2-b-20261031/，预算1600文件、30MB，消费者是登记与验收复核，复查日期2026-11-06。正式结论和关键凭证已在仓库，临时解析副本及测试载荷在验收后按精确路径释放；最终保留量、清理结果与检查日志摘要见验收JSON。没有临时分支或worktree，没有服务器新增产物、同步或业务运行。

源码身份与输入哈希、每族来源、缺字段、成本核对、逐项availability.inputs和最终检查证据见[验收JSON](2026-10-31-round2-validation.json)。本说明所属commit可用git log -- research/factor-candidates/reviews/2026-10-31-round2-integration.md定位；推送状态在交付时通过远端main核对。

本地产物收尾：登记提交0008f5686aea6aeaf091c0318162ba09893e0179已推送并核对远端main。按14个绝对路径目标普通删除433个自有文件，717063逻辑字节；未测磁盘实际分配差额。临时脚本、重复解析载荷与测试fixture均已释放。任务目录仅保留测试原日志、启动器JSON、清理清单和结果4个文件，供验收原字节复核，2026-11-06复查；无删除失败或待清理载荷。

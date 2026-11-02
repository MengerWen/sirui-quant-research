# P1a 因子族整合说明（2026-11-02）

本轮按P1a PLAN B及第2轮B的1–10步执行，范围仅为12个P1维度。报告a14族、报告b26族，共40个提案：35项整合成20个新族（18 specified、2 idea），4项作为已有族补充，1项停在对照表。现有35个非参照族和8个参照族均不改；合计成为55个非参照族、8个参照族。没有登记变体、预注册或计算因子。

## 依据与保存

开始时已拉取main，并确认第5轮A `a6877aadc44a15fdc65b37ad9c8570e1ad4d72e7`在main；families、dimensions.yaml、OVERVIEW没有其他会话未提交改动。先完成两次指定提交并核对远端：

- `25c67214815c80275bbf3ed71915b99fa0062151`：只含3个报告文件、sources/INDEX和实际发出的prompt五行说明。
- `ec37cb887cbce77db69c8e8227ddfc7ab5f39aec`：只含README的09:35信息截止段。
- `80be627d67743b721e9c70b92e2bd1dedd85810f`：本轮数据入口核对与出处抽查凭证。

报告标题的“第二批”和a原文件名中的p1b均按INDEX解释为P1a的12维度。原件不改。b的26个YAML对象与DOCX原件逐项一致；[整合JSON](2026-11-02-p1a-integration.json)保留40项完整提案、数据字段变更、方向/路线元数据、8项截止修订及下载预算。[对照表](2026-11-02-p1a-crosswalk.md)逐项写去向，[查重表](2026-11-02-p1a-overlap.md)写旧基础因子及区别。

## 族数量与覆盖

下表按最终族所在维度计数，不把跨维度补充重复计数；包括idea，故有覆盖不代表已通过审核。LEADER提案补充到已有INDUSTRY族，PRICE-LIMIT的收盘队列归入HIST，均未为填满矩阵重复造族。

| 维度 | 原有 | 新增 | 合计 | Q1 | Q2 | Q3 | Q4 | B |
|---|---|---|---|---|---|---|---|---|
| DIM-AUCTION-CARRY | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| DIM-MARKET-BREADTH | 0 | 3 | 3 | 0 | 1 | 1 | 3 | 0 |
| DIM-LIQUIDITY-COMMON | 0 | 2 | 2 | 0 | 2 | 0 | 2 | 0 |
| DIM-FUT-LEAD | 1 | 1 | 2 | 0 | 0 | 1 | 1 | 1 |
| DIM-FUT-TERM | 0 | 3 | 3 | 2 | 0 | 3 | 3 | 0 |
| DIM-LEADER-OPEN | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| DIM-TPLUSONE-INVENTORY | 0 | 1 | 1 | 0 | 1 | 0 | 1 | 0 |
| DIM-HIST-TRDSIZE | 0 | 2 | 2 | 1 | 1 | 2 | 1 | 0 |
| DIM-FLOAT-CAPACITY | 0 | 2 | 2 | 0 | 2 | 0 | 2 | 0 |
| DIM-STYLE-STATE | 0 | 2 | 2 | 0 | 0 | 1 | 1 | 1 |
| DIM-TRADING-REGIME | 0 | 3 | 3 | 0 | 0 | 2 | 3 | 0 |
| DIM-PRICE-LIMIT | 2 | 1 | 3 | 1 | 2 | 1 | 2 | 0 |

覆盖为0的格子：

| 维度 | 为0的路线/问题 |
|---|---|
| DIM-AUCTION-CARRY | Q1、Q2、Q3、Q4、B |
| DIM-MARKET-BREADTH | Q1、B |
| DIM-LIQUIDITY-COMMON | Q1、Q3、B |
| DIM-FUT-LEAD | Q1、Q2 |
| DIM-FUT-TERM | Q2、B |
| DIM-LEADER-OPEN | Q1、Q2、Q3、Q4、B |
| DIM-TPLUSONE-INVENTORY | Q1、Q3、B |
| DIM-HIST-TRDSIZE | B |
| DIM-FLOAT-CAPACITY | Q1、Q3、B |
| DIM-STYLE-STATE | Q1、Q2 |
| DIM-TRADING-REGIME | Q1、Q2、B |
| DIM-PRICE-LIMIT | B |

## 查重与合并

| 报告b提案 | 已有族 | 处理理由 |
|---|---|---|
| FAM-FUTLEAD-RESIDUAL-002 | FAM-BASIS-LEAD-002 | 仍是当日期现收益缺口，历史回归/残差化属于同一价格传递对象的测量形式。 |
| FAM-LEADER-ALGO-001 | FAM-INDUSTRY-ALGOFLOW-001 | 事前龙头只是行业需求篮子的成员和权重选择，不因子样本另立族。 |
| FAM-LEADER-AUCTION-002 | FAM-INDUSTRY-LEADLAG-001 | 龙头价格信息传播相同；竞价窗口、目标股相对价差与否是测量形式。 |
| FAM-LIMIT-BREAK-001 | FAM-PREV-LIMIT-001 | 前日触板/封板历史；触后打开次数/距离属于同一历史价格约束状态。 |

已有族文件不改；上述提案的六段逻辑在整合JSON完整保留。报告a关于BASIS-LEAD的09:34/到达后启用09:35补充明确不采纳。报告a关于价格限制的触板、开板次数和封板历史只作为PREV-LIMIT补充，距当前限价的对象仍归VOL-LIMITROOM。

LIQUIDITY-COMMON另有构造冲突：a分别量深度收缩/价差异常，明确不做AND或手工相乘；b描述“价差扩大且深度下降”的综合分数但未给合成算子。两段原文都保留，不能据此实现一个Codex自定的合成分数。a主量明确至少10日历史，而第0节及第3轮默认20日/15有效日；属于族内明确窗口还是需要统一，由审核确认。

同一新族中采用报告a的ID和主元数据，A路线问题取并集；各报告六段逻辑按来源标签逐字保留。唯一文字改动是用户授权的09:35口径，下节逐条列出。方向不同、control/conditioner不同不靠拆族解决，原判断并列交审。需要重点复核WEIGHTGAP和STYLE-ROTATION的观测差别、市场/行业流动性是否可进一步合并、收盘残余与限价队列是否只应作为子集形式。

## 元数据、缺项与方向冲突

| 族 | 缺失字段 | 处理 |
|---|---|---|
| FAM-STYLE-EXPOSURE-001 | data[0].history_from | idea；报告未给出、数据清单与前轮证据未认证该历史数据起点；不补造。 |
| FAM-LIMIT-CAGE-003 | data[1].history_from | idea；报告未给出、数据清单与前轮证据未认证该历史数据起点；不补造。 |

`specified`只表示README所需字段齐全，`to_check`仍是待核输入，不表示可立即生产。报告b的B路线族在原始YAML都没有a_question；表格中的“—”未写入字段。README允许B路线与control及none/unknown并用，没有新增枚举或规则。合并的控制族沿用a的A路线，不把b的B路线硬塞入A字段。STYLE-EXPOSURE虽字段组合合法，但其link_to_algo只说控制风格押注，是否写清B路线在本周期推动价格的渠道须Claude审核；Codex不把它改写成A或补方向。

| 最终族 | 各来源用途/方向 |
|---|---|
| FAM-FUT-EXPIRYCLOCK-001 | 报告a FAM-FUT-EXPIRYCLOCK-001：A/control/none/unknown；报告b FAM-FUTTERM-EXPIRY-001：A/conditioner/algo_signal_strength/negative |
| FAM-FUT-OIMIGRATION-001 | 报告a FAM-FUT-OIMIGRATION-001：A/control/none/unknown；报告b FAM-FUTTERM-ROLL-002：A/conditioner/algo_signal_strength/negative |
| FAM-FUT-CURVESTATE-001 | 报告a FAM-FUT-CURVESTATE-001：A/control/none/unknown；报告b FAM-FUTTERM-CURVE-003：A/conditioner/algo_signal_strength/negative |
| FAM-TPLUSONE-GAINMASS-001 | 报告a FAM-TPLUSONE-GAINMASS-001：A/predictor/return/negative；报告b FAM-T1-PROFITINV-001：A/conditioner/algo_signal_strength/negative |
| FAM-CLOSE-CONCENTRATION-001 | 报告a FAM-CLOSE-CONCENTRATION-001：A/control/none/unknown；报告b FAM-CLOSEAUC-PART-001：A/conditioner/algo_signal_strength/negative |
| FAM-FLOAT-SUPPLY-001 | 报告a FAM-FLOAT-SUPPLY-001：A/control/none/unknown；报告b FAM-FLOAT-SIZE-001：B/control/none/unknown；报告b FAM-FLOAT-FREEFRAC-002：B/control/none/unknown |
| FAM-TICK-DISCRETENESS-001 | 报告a FAM-TICK-DISCRETENESS-001：A/control/none/unknown；报告b FAM-FLOAT-TICK-003：B/control/none/unknown |
| FAM-STYLE-ROTATION-001 | 报告a FAM-STYLE-ROTATION-001：A/control/none/unknown；报告b FAM-BREADTH-WEIGHTGAP-003：A/conditioner/algo_signal_strength/negative |
| FAM-REGIME-RULESET-001 | 报告a FAM-REGIME-RULESET-001：A/control/none/unknown；报告b FAM-REGIME-RULESET-001：B/control/none/unknown |
| FAM-REGIME-LISTINGAGE-001 | 报告a FAM-REGIME-LISTINGAGE-001：A/control/none/unknown；报告b FAM-REGIME-LISTAGE-002：B/control/none/unknown |
| FAM-REGIME-REOPEN-001 | 报告a FAM-REGIME-REOPEN-001：A/control/none/unknown；报告b FAM-REGIME-RESUME-003：B/control/none/unknown |

对LIQUIDITY-COMMON补direction.note时直接使用其原prediction中的倒U说明。SOURCE B的unknown/positive等原判断均保留，未凭外部论文裁决。

## 09:35截止：逐项文字改动

所有新族统一以事件时刻早于09:35:00为研究截止；到达和计算延迟留实盘阶段统一处理。只把这些用户已定规则写进新族，不改已有族。下列8项旧文/新文也完整写入JSON，便于机器逐项核对。

| 族/字段 | 报告原文 | 整合文字 |
|---|---|---|
| FAM-BREADTH-CONSTRAINT-001 / availability.inputs[2] | 09:34:00至09:35:00之前且已实际收到的官方盘口快照 | 09:34:00至09:35:00之前的官方盘口快照 |
| FAM-BREADTH-SECTOR-001 / availability.inputs[1] | 当日已完成且已实际收到的09:31至09:34结束标签股票分钟线；09:35线仅在到达语义验证后统一启用 | 09:30–09:35 已完成的 1 分钟线，最晚用标为 09:35 的线 |
| FAM-LIQUIDITY-COMMON-001 / availability.inputs[0] | 09:30:00至09:35:00之前且已实际收到的全市场官方盘口快照 | 09:30:00至09:35:00之前的全市场官方盘口快照 |
| FAM-TPLUSONE-GAINMASS-001 / logic.observation | 将T-1公司已覆盖且质量通过的竞价交易全日逐笔成交按成交价汇总单边成交股数，包含开盘竞价、连续竞价、收盘竞价并排除重复记录；不声称覆盖未核验的盘后固定价格或大宗交易。只用T日09:35前已知且已生效的除权除息/拆并股信息，把昨日价格及股数同时换到今日可比口径，现金分红按已知权益调整比较。取09:35前最近60秒内已收到的最后有效成交价，对昨日每个成本价位计算“当前价除以成本价减1”的正部；乘该价位成交股数后求和，再除以昨日单边总成交股数。主量是可观测昨日成交分布中正浮盈的成交量加权代理，并非今日尚未卖出的真实持仓、全市场账户成本或实际卖出意愿。零值表示所有昨日成交成本均不低于当前价；缺公司覆盖范围内昨日完整竞价成交、公司行动换算或新鲜当前价时缺失。 | 将T-1公司已覆盖且质量通过的竞价交易全日逐笔成交按成交价汇总单边成交股数，包含开盘竞价、连续竞价、收盘竞价并排除重复记录；不声称覆盖未核验的盘后固定价格或大宗交易。只用T日09:35前已知且已生效的除权除息/拆并股信息，把昨日价格及股数同时换到今日可比口径，现金分红按已知权益调整比较。取事件时刻早于09:35:00、距截止不超过60秒的最后有效成交价，对昨日每个成本价位计算“当前价除以成本价减1”的正部；乘该价位成交股数后求和，再除以昨日单边总成交股数。主量是可观测昨日成交分布中正浮盈的成交量加权代理，并非今日尚未卖出的真实持仓、全市场账户成本或实际卖出意愿。零值表示所有昨日成交成本均不低于当前价；缺公司覆盖范围内昨日完整竞价成交、公司行动换算或新鲜当前价时缺失。 |
| FAM-TPLUSONE-GAINMASS-001 / availability.inputs[0] | T-1公司覆盖的竞价交易全日逐笔成交，最晚T-1收盘竞价实际撮合记录完整到达之后 | T-1公司覆盖的竞价交易全日逐笔成交，最晚T-1收盘竞价实际撮合记录完成之后 |
| FAM-TPLUSONE-GAINMASS-001 / availability.inputs[1] | T日09:35前已收到、交易时刻早于09:35的最后有效成交，要求交易时刻距截止不超过60秒 | T日交易时刻早于09:35:00的最后有效成交，要求交易时刻距截止不超过60秒 |
| FAM-CLOSE-CONCENTRATION-001 / availability.inputs[0] | T-1及T-21至T-2的收盘集合竞价实际成交记录，最晚T-1收盘后已完成并收到 | T-1及T-21至T-2的收盘集合竞价实际成交记录，最晚T-1收盘后已完成 |
| FAM-STYLE-ROTATION-001 / availability.inputs[1] | 当日已完成且已实际收到的09:31至09:34结束标签股票分钟线；09:35线仅在到达语义验证后统一启用 | 09:30–09:35 已完成的 1 分钟线，最晚用标为 09:35 的线 |

开盘后收益从标为09:31那根线的open算起；同族股票、指数、期货共用终点；标为09:36的线用于进场评价，不进入特征。a第0节要求“实际收到”的通用约定同样不作为研究截短条件；算法识别证据在09:35以后才形成的情况仍不得倒填，这是证据本身的时刻问题。

## 报告a共用约定与已定规则的差异

这些是报告建议或规则对照，未写入README。

| 条目 | 整合/审核处理 |
|---|---|
| 第0节1：信息实际收到 | 按用户已定事件时刻截止改写新族；识别证据自身须在截止前形成仍保留。到达延迟留实盘统一处理。 |
| 第0节2：分钟09:34保守终点 | 不采纳；按README使用09:30–09:35已完成线，最晚标为09:35；开盘后收益从标为09:31的首根open算起，同族共用终点，排除09:36。 |
| 第0节3：竞价快照 | 开盘竞价撮合前虚拟一档/未匹配二档按第3–4轮已定规则；末帧称撮合前最后可见状态；不能外推成最终残余、收盘队列或可靠订单ID。 |
| 第0节4：ADV20/15与zscore60/40样本标准差 | 与第3轮统一规则一致；族已明确自己的窗口则按原文；不额外造5日/60日窗口变体。 |
| 第0节4：线性分位数插值、cs_rank并列平均映射[0,1] | 报告建议；先前已定规则未统一这些细节，交审核，不写README。 |
| 第0节4：行业排本股、至少5个其他成员 | 排本股减行业中位数与第3轮一致；至少5个其他成员不是新的全局门槛。BREADTH-SECTOR每行业至少5个有效成员、STYLE行业至少10股两端各至少3为族内原文，和5个其他成员区分，交审。 |
| 第0节5：3秒网格、最多前填2个正常周期、覆盖率90% | 均是报告建议；不升级为全局数据合同。数据清单不等于已验证所有历史频率/缺报语义。90%与最少股票数的优先次序、双市场有效集须审核。 |
| 第0节6：T−1名单/历史行业/权重冻结 | PIT原则一致；行业映射原文要求T−1已生效版本，既定第4轮按D−1之前最近月末快照。月中变更的处理需审核；不读取或改动1a产物。新股保留研究与交易股票池是否一致也须明确。 |
| 第0节6：公司行动与可比单位 | 沿用已知且生效的价格/股数调整原则；不将当前复权或当前股本回填历史。 |
| 第0节7–8：PIT、成本、下载和control | PITtrue是输入合同，不是全历史签收。无新增下载不等于数据已在本地。控制项none/unknown合法，不凭单因子无预测力否定。 |
| 相对第3轮：正规模先log | a的共用约定未完整写明该条；金额、笔数、粒度、波动等正规模在industry_relative/自身标准化前先log，有符号量不log。由审核确认各族零值处理和适用项，Codex不改逻辑补算。 |
| 相对第3轮：change_vs_prev_day与vs_prior_window | 只在逻辑提到逐日变化时登记change；同主量有自身历史标准化时不重复登记vs_prior_window，离散状态不登记。报告forms中的LIQUIDITY-COMMON、CLOSE-CONCENTRATION、FUTLEAD-DOMINANCE等可能需收缩，保留原提案交审；本轮不登记变体。 |

## 数据可得性与未来信息风险

dimensions.yaml不改：本轮补证限单样本入口和未确认语义，不改变整维度已登记的数据状态。

逐族数据项的原值、补全依据及状态见JSON的data_items；逐族摘要如下。`per_inventory_1027`仅沿用原始表/字段的清单事实，所有派生时序、历史版本、特定阶段语义仍按注记to_check。没有用一次小查询证明全历史、PIT或因子可生产。

| 族 | 状态 | 成本 | 数据项状态 | 来源与历史范围 |
|---|---|---|---|---|
| FAM-BREADTH-CONSTRAINT-001 | specified | C2 | per_inventory_1027、to_check | Doris l2.snapshot：2020-01-02，清单起点而非全历史签收；Doris真实限价及参考表：参考表实际覆盖待核；公司股票日线/状态表：2020-01-02，清单起点而非全历史签收；公司L2：2020-01-02（数据清单起点，不代表该字段/阶段全历史签收） |
| FAM-BREADTH-SECTOR-001 | specified | C1 | to_check | RQData get_price 1m，已定全期计划：2024-01-02，计划起点而非下载签收；Doris/RQData历史申万一级行业映射：历史生效及公布口径待核 |
| FAM-LIQUIDITY-COMMON-001 | specified | C2 | per_inventory_1027、to_check | Doris l2.snapshot / 官方快照：2020-01-02，清单起点而非全历史签收；Doris参考表：实际参考表覆盖待核；公司L2快照：2020-01-02 |
| FAM-FUT-EXPIRYCLOCK-001 | specified | C0 | to_check | RQData 合约属性与交易日历；附件只核单合约属性，历史版本须补核：研究期开始前；IM 不早于 2022-07-22；RQData合约元数据：研究期开始前；IM 不早于 2022-07-22 |
| FAM-FUT-OIMIGRATION-001 | specified | C1 | to_check | RQData 实际合约日线；单合约分钟 open_interest 曾核，日线全合约历史及发布时间仍须补核：研究期开始前至少2交易日；IM 不早于 2022-07-22；RQData 实际合约属性：逐合约上市；RQData单合约行情：2024-01-02（米筐全期研究区间；非主力合约另需补取，未签收） |
| FAM-FUT-CURVESTATE-001 | specified | C1 | to_check | RQData 实际合约日线；近远月全历史收盘价需补取并核对，不能用主力拼接替代：研究期开始前至少2交易日；IM 不早于2022-07-22；RQData 实际合约属性：逐合约上市；RQData单合约1m：2024-01-02（米筐全期研究区间；非主力合约另需补取，未签收） |
| FAM-TPLUSONE-GAINMASS-001 | specified | C2 | per_inventory_1027、to_check | Doris l2.trade：2020-01-02（清单起点，不等于全历史已签收）；公司复权因子、分红送转与交易日历：参考表起点未认证；公司L2成交：2020-01-02（数据清单起点，不代表该字段/阶段全历史签收）；公司股本：2020-01-02（清单起点，不等于全历史已签收） |
| FAM-CLOSE-CONCENTRATION-001 | specified | C2 | per_inventory_1027、to_check | Doris l2.trade及公司日线：2020-01-02（L2清单起点；收盘阶段全历史口径仍须验收）；公司交易状态、交易日历与按日期维护的交易所规则：参考表起点未认证；公司L2成交：2020-01-02（数据清单起点，不代表该字段/阶段全历史签收）；公司日线：2020-01-02（L2清单起点；收盘阶段全历史口径仍须验收） |
| FAM-FLOAT-SUPPLY-001 | specified | C0 | to_check | Doris 日线及股本；股本字段映射、单位与历史版本按实际表签收：价格最早2000年；股本起点未核，以共同可得期为准；RQData get_shares；自由流通字段仅单证券单日核验：接口文档称free_circulation自2005年；本地全历史未核；公司/RQData股本：价格最早2000年；股本起点未核，以共同可得期为准；RQData/公司参考数据：价格最早2000年；股本起点未核，以共同可得期为准 |
| FAM-TICK-DISCRETENESS-001 | specified | C0 | to_check | Doris 日线、分红送转/除权参考；最小报价单位由当时有效交易所规则派生，证券日期映射待建立：日线与规则共同可得期；拟覆盖2024-01-02起；交易规则/公司证券参考表：日线与规则共同可得期；拟覆盖2024-01-02起 |
| FAM-STYLE-ROTATION-001 | specified | C1 | to_check | Doris股票日线、股本和公司行动表：日线最早2000年；股本/公司行动覆盖另核；Doris/RQData历史申万一级行业映射：历史生效及公布口径待核；RQData get_price 1m，已定全期计划：2024-01-02，计划起点；公司/RQData：2024-01-02（米筐全期研究区间；非主力合约另需补取，未签收） |
| FAM-REGIME-RULESET-001 | specified | C0 | to_check | Doris ST/涨跌停参考及股本、RQData instruments；历史状态待签收；规则细项由官方条款派生，版本映射待建立：按规则生效区间，至少覆盖研究期；不将当前属性回填历史；公司证券参考/ST/真实涨跌停价：按规则生效区间，至少覆盖研究期；不将当前属性回填历史 |
| FAM-REGIME-LISTINGAGE-001 | specified | C0 | per_inventory_1027、to_check | RQData instruments 与 Doris 日线/交易日历；单证券静态属性已核，历史证券覆盖仍待核：逐证券上市日或最早可验证属性日；公司/RQData证券参考：逐证券上市日或最早可验证属性日 |
| FAM-REGIME-REOPEN-001 | specified | C0 | to_check | RQData is_suspended，仅用于截至T−1完整日；附件只核单日样本：逐股票上市以来可验证区间；全历史未签收；现有股票池在09:35前已核交易状态/当时可知生效通知；如无可得性证据则当日复牌字段不生产：逐证券可验证起点；公司/RQData交易状态：逐股票上市以来可验证区间；全历史未签收 |
| FAM-BREADTH-ONESIDED-001 | specified | C1 | to_check | 公司/RQData全市场股票行情：2024-01-02（米筐全期研究区间；非主力合约另需补取，未签收） |
| FAM-LIQCOMMON-INDUSTRY-002 | specified | C2 | per_inventory_1027、to_check | 公司L2快照：2020-01-02（数据清单起点，不代表该字段/阶段全历史签收）；公司/RQData行业映射：2024-01-02起拟用历史月末申万一级映射；字段全历史未签收 |
| FAM-FUTLEAD-DOMINANCE-001 | specified | C1 | to_check | RQData get_price 1m：2024-01-02（米筐全期研究区间；非主力合约另需补取，未签收） |
| FAM-CLOSEAUC-RESID-002 | specified | C3 | to_check | 公司L2及收盘竞价数据：2020-01-02（数据清单起点，不代表该字段/阶段全历史签收）；公司L2快照：2020-01-02（数据清单起点，不代表该字段/阶段全历史签收） |
| FAM-STYLE-EXPOSURE-001 | idea | C0 | to_check | RQData风险因子暴露：历史起点缺失 |
| FAM-LIMIT-CAGE-003 | idea | C3 | per_inventory_1027、to_check | 公司L2逐笔委托与快照：2020-01-02（数据清单起点，不代表该字段/阶段全历史签收）；历史规则版本表：历史起点缺失 |

[数据核对凭证](2026-11-02-p1a-data-checks.md)记载5次单日单证券查询：静默委托两市均0行，沪市收盘成交272行，两市收盘快照22/73帧。查询没有回放或因子计算，未同步服务器代码；其他原始行情和参考字段沿用第2–4轮证据。

可能用到未来信息的分支须单列：

- STYLE-EXPOSURE：供应商当前重算暴露/历史回填若无法证明发布或生成版本早于T−1，则不可用；只有单样本size接口证据，历史PIT未确认。
- REGIME-REOPEN：不能把T日事后全天停牌标志反推09:35状态；当日可交易/复牌须用当时生效通知或已核股票池状态。
- RULESET、LIMIT-CAGE、TICK：2026规则不能套回2024历史，必须证券日期对应当时有效版本。CAGE还需严格使用每笔委托之前的盘口基准价，不能用事件后的快照；订单/快照排序及基准价合同待核。
- 期指移仓、期限结构：合约选择和参数须事前冻结，b盘初形式只能取09:35前已完成数据，不用当天最终持仓、成交量决定合约。历史主导度模型只用T−1及以前估计；其历史日内09:30–10:00数据不是T日10:00数据。
- 行业、股票池、股本、公司行动：当前成员、当前股本和后复权回填会造成未来信息；原文PIT要求保留，历史版本全期仍待核。
- 收盘集中度、未成交残余和封板队列均是T−1资料，不是T日收盘；快照能读不等于最终残余语义成立。

## 成本和新下载预算

预算只用于判断量级，未查询完整日历/全市场清单。采用2024-01-02起、750交易日、5,500股情景；不是实测行数或已消耗配额。不在既定全期计划里的数据列如下，重叠项共享一次下载。

| 数据 | 现有覆盖 | 估算公式 | 估计下载量/状态 |
|---|---|---|---|
| IF/IH/IC/IM全部挂牌实际合约日线及持仓、价格、成交量 | Doris只有主力日线；已定全期分钟计划不含全部实际月合约日线 | 4品种×4挂牌到期×750交易日=12,000合约日；另加T−3热身与属性 | 按80–160字节/合约日约0.96–1.92MB未压缩；含元数据/重试预算10–20MB，共享下载一次；to_check，未下载 |
| 近月/次月实际合约1分钟价格与open_interest（报告b盘初形式） | 全期计划只含主力；非主力部分未覆盖 | 4品种×2合约×240分钟×750日=1,440,000行 | 48–96字节/行约69–138MB未压缩；下载预算0.1–0.25GB。未确定主力重合量前不抵扣，共享一次；to_check，未下载 |
| 供应商历史风险模型风格暴露及版本/发布时间 | 单样本size接口核对不代表历史PIT；不在现有全期分钟计划 | 5,500股×750日×10风格=41,250,000个float64；10风格为预算情景，不是已确认字段数 | 数值330MB，加股票日期/版本键等预算0.4–0.8GB；只取size数值33MB，含键约0.1–0.2GB；to_check，须先证明历史版本与发布时点，未下载 |
| circulation_a与free_circulation历史股本/生效版本 | Doris可复用常规股本；自由流通历史定义与PIT需核，不在分钟计划 | 5,500股×750日×2数值=8,250,000个float64 | 数值66MB，含键与版本预算0.1–0.25GB；已有Doris口径签收后才抵扣，不重复下载不同分母；to_check，未下载 |
| 历史行业、停牌/证券状态参考 | 优先复用已定历史月末行业来源；规则表/停复牌版本须另核，未读取batch1a产物 | 日表上限5,500股×750日=4,125,000行；行业按已定月末快照时更少 | 16–48字节/行约66–198MB；预算0.1–0.25GB仅为需补取时上限，不与已有下载重复计费；to_check，无新增下载 |

合约日线属于C0，合并b盘初形式后的OIMIGRATION和CURVESTATE按最高依赖记C1。全日成交成本分布和收盘成交聚合为C2；最终残余/逐笔价格笼子需要订单重建，C3。C0不代表免费或不需历史签收，C3不代表已获运行授权。没有执行新下载。

## 出处抽查

见[出处说明](2026-11-02-p1a-citations.md)和[逐条审计](2026-11-02-p1a-citation-audit.json)：80条引用实例中yes 30、no 48、failed 2（同一个错误DOI在两处出现）。yes只核对文献身份。两条Crossref限流未重试；CFFEX PDF超时、未完成的交易所规则链接保持no。报告把 `10.1016/S1386-4181(03)00044-2` 当DOI，实际同名论文DOI为 `10.1016/j.finmar.2003.11.003`；原文保留，不以错误编号作唯一依据。各族机制推测保留为推测，未借论文替报告加实证方向。

## 停止项与审核重点

FAM-AUCCARRY-SILENT-001暂不生成族文件：报告自己要求先确认09:25撮合后新增订单及接收/释放时刻，现有深沪最小样本均0行，未取得可完成该前置条件的样本。保持to_check，不宣称验证失败、全历史unavailable或没有需求；完整提案已留对照表和JSON。本轮不扩大样本，也不开发新网关或回放。

请审核合并边界、各来源方向与用途冲突、报告a共用阈值及第3轮统一规则的差异、B路线控制项的价格渠道、industry_relative对行业共同值的退化、数据缺项和最终残余/规则重建合同。不存在需要新增README枚举的提案；没有因纯粹B+control组合擅自停止族。未经审核不推进reviewed或登记变体。

## 验证与本地产物

校验、生成总览、逻辑保留、原件哈希、保护文件差异和本机pytest结果见[验证JSON](2026-11-02-p1a-validation.json)。复用既有CandidateLoader、校验器、总览生成器及Windows测试入口，没有新增公共计算实现。仅为文档/YAML归档运行必要检查，不做性能试验或业务计算。临时测试根为 `D:/MG/_TaskRuntime/sirui/factor-candidates-p1a-b-20261102-01a1901d`，消费者为本轮Windows候选表pytest；预算10MB/5,000文件，唯一正式保留源为验证JSON中的有界结果和日志哈希，验收后释放测试载荷，复查日2026-11-03。临时根及释放结果在同一验证JSON记录；原件、族文件和审计证据作为正式交付保留。没有临时worktree，也不改1a代码或batch1a文件。

完成后停在Claude审核，不继续计算或训练。

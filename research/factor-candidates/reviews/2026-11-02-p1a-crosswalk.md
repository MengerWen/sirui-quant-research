# P1a 提案对照表（2026-11-02）

报告a14行、报告b26行，共40行。b以DOCX为准，26段YAML与文本副本对象逐项一致。报告标题/原文件名中的“第二批”“p1b”不改变本轮12维度范围。原始40条及字段变动见[整合JSON](2026-11-02-p1a-integration.json)。

| 报告 | 原ID | 最终ID | 处理 | 理由  第7轮去向 |
|---|---|---|---|---|---|
| a | FAM-BREADTH-CONSTRAINT-001 | FAM-BREADTH-CONSTRAINT-001 | 新建 | a作为同族整合主条目；保留原文六段逻辑。 沿用FAM-BREADTH-CONSTRAINT-001；本轮修改以round7-integration为准 |
| a | FAM-BREADTH-SECTOR-001 | FAM-BREADTH-SECTOR-001 | 新建 | a作为同族整合主条目；保留原文六段逻辑。 沿用FAM-BREADTH-SECTOR-001；本轮修改以round7-integration为准 |
| a | FAM-LIQUIDITY-COMMON-001 | FAM-LIQUIDITY-COMMON-001 | 新建 | a作为同族整合主条目；保留原文六段逻辑。 沿用FAM-LIQUIDITY-COMMON-001；本轮修改以round7-integration为准 |
| a | FAM-FUT-EXPIRYCLOCK-001 | FAM-FUT-EXPIRYCLOCK-001 | 新建 | a作为同族整合主条目；保留原文六段逻辑。 沿用FAM-FUT-EXPIRYCLOCK-001；本轮修改以round7-integration为准 |
| a | FAM-FUT-OIMIGRATION-001 | FAM-FUT-OIMIGRATION-001 | 新建 | a作为同族整合主条目；保留原文六段逻辑。 沿用FAM-FUT-OIMIGRATION-001；本轮修改以round7-integration为准 |
| a | FAM-FUT-CURVESTATE-001 | FAM-FUT-CURVESTATE-001 | 新建 | a作为同族整合主条目；保留原文六段逻辑。 沿用FAM-FUT-CURVESTATE-001；本轮修改以round7-integration为准 |
| a | FAM-TPLUSONE-GAINMASS-001 | FAM-TPLUSONE-GAINMASS-001 | 新建 | a作为同族整合主条目；保留原文六段逻辑。 沿用FAM-TPLUSONE-GAINMASS-001；本轮修改以round7-integration为准 |
| a | FAM-CLOSE-CONCENTRATION-001 | FAM-CLOSE-CONCENTRATION-001 | 新建 | a作为同族整合主条目；保留原文六段逻辑。 沿用FAM-CLOSE-CONCENTRATION-001；本轮修改以round7-integration为准 |
| a | FAM-FLOAT-SUPPLY-001 | FAM-FLOAT-SUPPLY-001 | 新建 | a作为同族整合主条目；保留原文六段逻辑。 沿用FAM-FLOAT-SUPPLY-001；本轮修改以round7-integration为准 |
| a | FAM-TICK-DISCRETENESS-001 | FAM-TICK-DISCRETENESS-001 | 新建 | a作为同族整合主条目；保留原文六段逻辑。 沿用FAM-TICK-DISCRETENESS-001；本轮修改以round7-integration为准 |
| a | FAM-STYLE-ROTATION-001 | FAM-STYLE-ROTATION-001 | 新建 | a作为同族整合主条目；保留原文六段逻辑。 沿用FAM-STYLE-ROTATION-001；本轮修改以round7-integration为准 |
| a | FAM-REGIME-RULESET-001 | FAM-REGIME-RULESET-001 | 新建 | a作为同族整合主条目；保留原文六段逻辑。 沿用FAM-REGIME-RULESET-001；本轮修改以round7-integration为准 |
| a | FAM-REGIME-LISTINGAGE-001 | FAM-REGIME-LISTINGAGE-001 | 新建 | a作为同族整合主条目；保留原文六段逻辑。 沿用FAM-REGIME-LISTINGAGE-001；本轮修改以round7-integration为准 |
| a | FAM-REGIME-REOPEN-001 | FAM-REGIME-REOPEN-001 | 新建 | a作为同族整合主条目；保留原文六段逻辑。 沿用FAM-REGIME-REOPEN-001；本轮修改以round7-integration为准 |
| b | FAM-AUCCARRY-SILENT-001 | — | 停止于对照表 | 原文要求先确认撮合后新增订单及事件时刻；两市最小样本均0行，无法完成该项前置核对，保持to_check，不宣称验证失败或全历史不可得。 新建同ID族，rejected；沪3.3.1、深3.3.1否决9:25–9:30新增申报前提 |
| b | FAM-BREADTH-ONESIDED-001 | FAM-BREADTH-ONESIDED-001 | 新建 | 收益符号的数量扩散区别于收益中位数与价格边界覆盖。 沿用FAM-BREADTH-ONESIDED-001；本轮修改以round7-integration为准 |
| b | FAM-BREADTH-LIMITDIFF-002 | FAM-BREADTH-CONSTRAINT-001 | 并入新族 | 同为跨股票涨跌停约束范围；触板/封板、上下侧、正负编码是同一观测的形式。 沿用FAM-BREADTH-CONSTRAINT-001；本轮修改以round7-integration为准 |
| b | FAM-BREADTH-WEIGHTGAP-003 | FAM-STYLE-ROTATION-001 | 并入新族 | 共同大小盘/权重风格重估；权重、符号与绝对裂口不另立族。保留b的降权方向，与a无预设方向并列交审。 沿用FAM-STYLE-ROTATION-001；本轮修改以round7-integration为准 |
| b | FAM-LIQCOMMON-MARKET-001 | FAM-LIQUIDITY-COMMON-001 | 并入新族 | 无算法命中条件的共同报价供给，价差与深度是同一供给对象。 沿用FAM-LIQUIDITY-COMMON-001；本轮修改以round7-integration为准 |
| b | FAM-LIQCOMMON-INDUSTRY-002 | FAM-LIQCOMMON-INDUSTRY-002 | 新建 | 行业特异供给冲击与市场共同供给、行业算法需求分别区分；可能进一步合并交审。 沿用FAM-LIQCOMMON-INDUSTRY-002；本轮修改以round7-integration为准 |
| b | FAM-FUTLEAD-DOMINANCE-001 | FAM-FUTLEAD-DOMINANCE-001 | 新建 | T−1以前估计历史价格发现主导权，不是当日收益差换标准化。 沿用FAM-FUTLEAD-DOMINANCE-001；本轮修改以round7-integration为准 |
| b | FAM-FUTLEAD-RESIDUAL-002 | FAM-BASIS-LEAD-002 | 已有族补充 | 仍是当日期现收益缺口，历史回归/残差化属于同一价格传递对象的测量形式。 沿用FAM-BASIS-LEAD-002；本轮修改以round7-integration为准 |
| b | FAM-FUTTERM-EXPIRY-001 | FAM-FUT-EXPIRYCLOCK-001 | 并入新族 | 同一到期时钟；到期类别/剩余天数与方向差异不另立族。 沿用FAM-FUT-EXPIRYCLOCK-001；本轮修改以round7-integration为准 |
| b | FAM-FUTTERM-ROLL-002 | FAM-FUT-OIMIGRATION-001 | 并入新族 | 实际合约间持仓迁移；日频/盘初窗口、分母与有符号形式是同族形式。新增非主力分钟持仓依赖保留。 沿用FAM-FUT-OIMIGRATION-001；本轮修改以round7-integration为准 |
| b | FAM-FUTTERM-CURVE-003 | FAM-FUT-CURVESTATE-001 | 并入新族 | 同标的不同到期合约相对价格；历史/开盘窗口与年化尺度不另立族。新增非主力分钟价格依赖保留。 沿用FAM-FUT-CURVESTATE-001；本轮修改以round7-integration为准 |
| b | FAM-LEADER-ALGO-001 | FAM-INDUSTRY-ALGOFLOW-001 | 已有族补充 | 事前龙头只是行业需求篮子的成员和权重选择，不因子样本另立族。 沿用FAM-INDUSTRY-ALGOFLOW-001；本轮修改以round7-integration为准 |
| b | FAM-LEADER-AUCTION-002 | FAM-INDUSTRY-LEADLAG-001 | 已有族补充 | 龙头价格信息传播相同；竞价窗口、目标股相对价差与否是测量形式。 沿用FAM-INDUSTRY-LEADLAG-001；本轮修改以round7-integration为准 |
| b | FAM-T1-PROFITINV-001 | FAM-TPLUSONE-GAINMASS-001 | 并入新族 | 同一昨日成交成本的正浮盈分布；获利量、获利比例与幅度加权是尺度/权重形式，均非真实可卖持仓。 沿用FAM-TPLUSONE-GAINMASS-001；本轮修改以round7-integration为准 |
| b | FAM-CLOSEAUC-PART-001 | FAM-CLOSE-CONCENTRATION-001 | 并入新族 | 同一收盘成交集中度；占全日成交与ADV分母及方向不同不另立族。 沿用FAM-CLOSE-CONCENTRATION-001；本轮修改以round7-integration为准 |
| b | FAM-CLOSEAUC-RESID-002 | FAM-CLOSEAUC-RESID-002 | 新建 | 历史最终未成交数量区别于前日末拍价格偏移、全天成交活跃与封板状态。 沿用FAM-CLOSEAUC-RESID-002；本轮修改以round7-integration为准 |
| b | FAM-FLOAT-SIZE-001 | FAM-FLOAT-SUPPLY-001 | 并入新族 | 同一登记股本供给的规模/对数尺度。 沿用FAM-FLOAT-SUPPLY-001；本轮修改以round7-integration为准 |
| b | FAM-FLOAT-FREEFRAC-002 | FAM-FLOAT-SUPPLY-001 | 并入新族 | 同一登记供给的自由流通份额，分母与供给口径差异不另立族。 沿用FAM-FLOAT-SUPPLY-001；本轮修改以round7-integration为准 |
| b | FAM-FLOAT-TICK-003 | FAM-TICK-DISCRETENESS-001 | 并入新族 | 同一法定相对tick；不是实测价差。 沿用FAM-TICK-DISCRETENESS-001；本轮修改以round7-integration为准 |
| b | FAM-STYLE-EXPOSURE-001 | FAM-STYLE-EXPOSURE-001 | 新建 | 供应商事前风险暴露与当日组合重估状态不同；缺历史覆盖起点，保留idea；B路线价格渠道交审。 沿用FAM-STYLE-EXPOSURE-001；本轮修改以round7-integration为准 |
| b | FAM-REGIME-RULESET-001 | FAM-REGIME-RULESET-001 | 并入新族 | 同一证券日期规则状态，合并a/b同名ID；采用a的A路线元数据，b路线差异交审。 沿用FAM-REGIME-RULESET-001；本轮修改以round7-integration为准 |
| b | FAM-REGIME-LISTAGE-002 | FAM-REGIME-LISTINGAGE-001 | 并入新族 | 同一上市年龄；交易日/日历日与分段是同族形式。 沿用FAM-REGIME-LISTINGAGE-001；本轮修改以round7-integration为准 |
| b | FAM-REGIME-RESUME-003 | FAM-REGIME-REOPEN-001 | 并入新族 | 同一停牌时长/复牌阶段，不是跳空窗口变体。 沿用FAM-REGIME-REOPEN-001；本轮修改以round7-integration为准 |
| b | FAM-LIMIT-BREAK-001 | FAM-PREV-LIMIT-001 | 已有族补充 | 前日触板/封板历史；触后打开次数/距离属于同一历史价格约束状态。 沿用FAM-PREV-LIMIT-001；本轮修改以round7-integration为准 |
| b | FAM-LIMIT-QUEUE-002 | FAM-CLOSEAUC-RESID-002 | 并入新族 | 同一前日收盘未满足数量，限价子集和归一化不同；最终队列语义仍待核，归入HIST维度。 沿用FAM-CLOSEAUC-RESID-002；本轮修改以round7-integration为准 |
| b | FAM-LIMIT-CAGE-003 | FAM-LIMIT-CAGE-003 | 新建 | 动态申报边界约束有别于静态涨跌停剩余空间；须精确重建基准价，规则起点缺失留idea。 沿用FAM-LIMIT-CAGE-003；本轮修改以round7-integration为准 |

20个新族由35个提案整合；4项只作为已有族补充，1项停在对照表。没有修改已有族，也没有登记变体。

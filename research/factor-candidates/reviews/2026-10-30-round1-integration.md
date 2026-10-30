# 第 1 轮三份因子候选报告整合

本轮将 a 的 70 个、b 的 35 个、c 的 23 个原始维度，共 128 行，归入 72 个信息维度。相对原表的 1 个基差维度，新增 71 个，修改 1 个。全部为 `idea`。未建族、未计算因子、未写预注册、未训练；9 个既有族文件保持原字节。README 规则保持原字节。

[逐行对照表](2026-10-30-round1-crosswalk.md)覆盖全部 128 个报告 ID；[维度表](../dimensions.yaml)为登记正文，[总览](../OVERVIEW.md)由已有脚本生成。

## 合并口径

同一来源、同一观测对象归并，机制按报告分别注明。组合项按观测对象拆分，一行可归入多个目标；原报告的组合机制保留在各承接维度并注明边界，不把它当成每个子项都已独立验证。每份报告对同一目标只投一票；表和正文 routes 取并集。缺失报告不投票，多数决定暂定档，平票取较高档。

主要归并包括：执行进度/跨日执行，竞价价格与数量，近期收益/活跃度/波动，盘口静态/动态状态，公告/财报/分析师，行业共振/龙头传播，市场方向/宽度/风格，期现基差/领先滞后/期限，ETF 折溢价/订单流/申赎/持有暴露，债股/期权/港股/海外/宏观信息。具体每个 ID 去向和理由以对照表为准。

c 的 `DIM-HIST-TRDSIZE` 中，历史笔均成交结构并入 `DIM-PREV-ACTIVITY`，原 ID 保留给前一日收盘集合竞价异动；c 的 `DIM-MKT-CROWD` 中，同步订单、宽度、风格分别归入对应类别，原 ID 保留给历史信号表现反馈。这两部分的观测对象与已有细分类别不同，交审核确认边界。具体指标、模型分裂增益或调权线索不建立族或变体。

`DIM-FUT-BASIS` 沿用用户 ID、P0 和完整 `priority_reason`；routes 按报告并集为 Q1/Q2/Q3/Q4/B。各报告的具体期现用途及合约数据分别保留，不据此修改用户的基差优先理由。

## 优先级待用户确认

暂定 P0 33 个、P1 24 个、P2 15 个。基差的 P0 已由用户确定，其余 **71 个**都待确认，其中 **21 个**存在报告档位分歧。下表的建议继承自原维度；组合项的档位不是报告对拆开后子项的独立评定。

| 维度 | 名称 | a | b | c | 暂定 | 建议不一致 |
| --- | --- | --- | --- | --- | --- | --- |
| DIM-EXEC-PROGRESS | 执行进度与正常成交容量 | P0 | P0 | 未提及 | P0 | 否 |
| DIM-EXEC-CROSSDAY | 前几日同向执行与持续交易 | P0 | P0 | P0 | P0 | 否 |
| DIM-EXEC-SCHEDULE | 执行目标、历史时段习惯与截止日历 | P1 | 未提及 | 未提及 | P1 | 否 |
| DIM-AUCTION-PRICE | 集合竞价价格路径与最终定价 | P0 | P0 | P0 | P0 | 否 |
| DIM-AUCTION-DEMAND | 竞价匹配量、未匹配量与方向 | P0 | P0 | P0 | P0 | 否 |
| DIM-AUCTION-CANCEL | 09:20前撤单与竞价承诺程度 | P1 | P1 | P0 | P1 | 是 |
| DIM-AUCTION-CARRY | 竞价需求向连续交易的承接 | P0 | 未提及 | P0 | P0 | 否 |
| DIM-OVERNIGHT-GAP | 隔夜跳空与开盘后的吸收路径 | P0 | P0 | P0 | P0 | 否 |
| DIM-PREV-RETURNS | 前一日及前几日收益路径 | P0 | P0 | P0 | P0 | 否 |
| DIM-PREV-ACTIVITY | 历史换手、成交额与成交笔数结构 | P0 | P0 | P0 | P0 | 否 |
| DIM-VOLATILITY-STATE | 历史与开盘波动、跳跃及不确定性 | P0 | P0 | P0 | P0 | 否 |
| DIM-FLOAT-CAPACITY | 流通规模、可交易供给与价格离散度 | P0 | P0 | 未提及 | P0 | 否 |
| DIM-PRICE-LIMIT | 涨跌停距离、封板历史与供需截断 | P0 | P0 | P0 | P0 | 否 |
| DIM-TPLUSONE-INVENTORY | T+1下的可卖库存与隔日释放压力 | P1 | 未提及 | P0 | P0 | 是 |
| DIM-LOB-DEPTH | 价差与双侧可成交深度 | P0 | P0 | P1 | P0 | 是 |
| DIM-LOB-SHAPE | 多档盘口形状、价格空档与挂单集中 | P1 | P0 | P1 | P1 | 是 |
| DIM-LOB-RESILIENCE | 盘口韧性、补单速度与潜在承接 | P0 | P0 | P1 | P0 | 是 |
| DIM-LOB-FLOW | 全市场参与者的主动流与盘口供需失衡 | P1 | P0 | P1 | P1 | 是 |
| DIM-ORDER-SIZE | 大单、小单与原始委托规模结构 | P1 | P0 | P1 | P1 | 是 |
| DIM-CANCEL-SUPPLY | 对手方撤退、重挂与挂单承诺 | P1 | P0 | 未提及 | P0 | 是 |
| DIM-PRICE-RESPONSE | 已发生订单流的价格响应与吸收 | P0 | 未提及 | 未提及 | P0 | 否 |
| DIM-TRADING-TEMPO | 成交到达节奏、交易密集度与价格发现速度 | P1 | 未提及 | 未提及 | P1 | 否 |
| DIM-FLOWS-HISTORY | 历史主动资金流与开盘方向一致性 | P0 | P1 | P1 | P1 | 是 |
| DIM-MARGIN-SHORT | 融资杠杆、融券可得性与卖空约束 | P1 | P1 | P1 | P1 | 否 |
| DIM-LHB | 龙虎榜、机构席位与异常交易背景 | P1 | P1 | P1 | P1 | 否 |
| DIM-OWNERSHIP | 持有人集中与机构共同持有 | P1 | 未提及 | 未提及 | P1 | 否 |
| DIM-FUND-REDEMPTION | 非ETF基金申赎与被迫调仓压力 | P2 | 未提及 | 未提及 | P2 | 否 |
| DIM-EVENT-CLOCK | 公告时点、信息年龄与第一可交易窗口 | P1 | P0 | P1 | P1 | 是 |
| DIM-EARNINGS-NEWS | 财报、预告、快报及公告前预期 | P1 | P0 | P1 | P1 | 是 |
| DIM-ANALYST | 分析师覆盖、分歧与近期观点修正 | P2 | P2 | P1 | P2 | 是 |
| DIM-INDEX-REBAL | 指数调样、权重调整及生效窗口 | P1 | P1 | P1 | P1 | 否 |
| DIM-FLOAT-SUPPLY | 解禁、减持、发行与新增可交易供给 | P1 | P1 | P1 | P1 | 否 |
| DIM-BUYBACK | 回购、增持与价格敏感买入任务 | P2 | 未提及 | 未提及 | P2 | 否 |
| DIM-CORP-ACTIONS | 分红送转、配股、除权及到账状态 | P1 | P1 | P1 | P1 | 否 |
| DIM-TRADING-REGIME | 板块、ST、上市年龄、停复牌与规则版本 | P0 | 未提及 | P0 | P0 | 否 |
| DIM-INDUSTRY-FLOW | 同行业、同板块价格与订单共振 | P0 | P0 | P0 | P0 | 否 |
| DIM-LEADER-OPEN | 事前定义龙头的开盘与信息传播 | P1 | P0 | P0 | P0 | 是 |
| DIM-MARKET-OPEN | 大盘开盘、共同方向与开盘吸收 | P0 | P0 | P0 | P0 | 否 |
| DIM-STYLE-STATE | 市值、价值、成长、动量等风格状态 | P0 | P0 | P0 | P0 | 否 |
| DIM-MARKET-BREADTH | 市场宽度、涨跌停扩散与板块分化 | P0 | P0 | P0 | P0 | 否 |
| DIM-LIQUIDITY-COMMON | 市场和行业流动性的共同变化 | P0 | 未提及 | 未提及 | P0 | 否 |
| DIM-ALGO-CROWDING | 算法交易同步、共同撤退与拥挤代理 | P0 | P0 | P0 | P0 | 否 |
| DIM-FUT-LEAD | 期现同步方向与领先滞后状态 | P0 | P0 | P0 | P0 | 否 |
| DIM-FUT-TERM | 期货期限结构、到期与移仓状态 | P1 | P0 | 未提及 | P0 | 是 |
| DIM-ETF-PREMIUM | ETF实时折溢价与篮子相对定价 | P0 | P0 | P0 | P0 | 否 |
| DIM-ETF-ORDERFLOW | ETF自身逐笔压力与同向股票篮子交易 | P0 | P0 | P0 | P0 | 否 |
| DIM-ETF-CREATION | ETF申赎、份额变化与待执行篮子线索 | P1 | 未提及 | P0 | P0 | 是 |
| DIM-ETF-BASKET | PCF现金替代与篮子可交易性 | P1 | 未提及 | 未提及 | P1 | 否 |
| DIM-ETF-OWNERSHIP | ETF持有暴露与共同篮子网络 | P1 | P1 | P0 | P1 | 是 |
| DIM-CB-LEAD | 转债相对正股的价格与订单流 | P1 | P1 | P1 | P1 | 否 |
| DIM-CB-CONVERSION | 转股溢价、股性与转债条款状态 | P1 | P1 | P1 | P1 | 否 |
| DIM-OPTION-IV | ETF期权隐含波动率与期限状态 | P1 | P1 | P2 | P1 | 是 |
| DIM-OPTION-SKEW | 期权偏度与不对称保险需求 | P1 | P1 | P2 | P1 | 是 |
| DIM-OPTION-HEDGING | 期权到期与潜在对冲再平衡 | P2 | 未提及 | P2 | P2 | 否 |
| DIM-AH-RELATIVE | AH相对价格与公司信息确认 | P1 | P1 | P2 | P1 | 是 |
| DIM-HK-SESSION | 港股在A股闭市后的增量时段与当日开盘 | P1 | P1 | P2 | P1 | 是 |
| DIM-CONNECT-FLOW | 互联互通参与、北向持有与跨境资金约束 | P2 | 未提及 | P2 | P2 | 否 |
| DIM-A50-OFFSHORE | A50离岸价格与境内外分歧 | P2 | P2 | P2 | P2 | 否 |
| DIM-MACRO-RELEASE | 宏观/政策发布、预期差与事件日历 | P2 | P2 | 未提及 | P2 | 否 |
| DIM-RATES-LIQUIDITY | 利率曲线、资金面与国债期货 | P2 | P2 | P2 | P2 | 否 |
| DIM-FX | 人民币汇率、中间价与外币敞口 | P2 | P2 | P2 | P2 | 否 |
| DIM-CROSS-CLOCK | 跨市场交易时钟、假日与报价新鲜度 | P1 | 未提及 | 未提及 | P1 | 否 |
| DIM-PLEDGE-PRESSURE | 质押、信用事件与非两融强制卖出线索 | P2 | 未提及 | 未提及 | P2 | 否 |
| DIM-PRICE-ANCHORS | 历史成交密集区、成本位置与价格锚 | P2 | 未提及 | 未提及 | P2 | 否 |
| DIM-NEWS-ATTENTION | 非财报新闻、注意力与情绪传播 | P2 | P0 | P1 | P0 | 是 |
| DIM-ECONOMIC-NETWORK | 供应链、客户及主题关联的信息传播 | P2 | 未提及 | 未提及 | P2 | 否 |
| DIM-VALUATION-QUALITY | 估值、质量、财务困境与慢状态 | P2 | P2 | P2 | P2 | 否 |
| DIM-US-OVERNIGHT | 美股、ADR与海外行业消息 | P2 | P2 | P2 | P2 | 否 |
| DIM-COMMODITY-LINK | 商品夜盘与行业利润冲击 | P2 | P2 | 未提及 | P2 | 否 |
| DIM-HIST-TRDSIZE | 历史收盘集合竞价异动 | 未提及 | 未提及 | P0 | P0 | 否 |
| DIM-MKT-CROWD | 市场拥挤下的信号近期有效性反馈 | 未提及 | 未提及 | P0 | P0 | 否 |


## routes 分歧与覆盖

各维度的 routes 取各报告总表与“涉及的问题”正文的并集。报告对路线不一致时均保留；组合项拆分继承的宽 routes 需要审核确认，不能当成子机制已单独成立。

| 维度 | a | b | c | 登记并集 |
| --- | --- | --- | --- | --- |
| DIM-EXEC-CROSSDAY | Q1,Q3 | Q1,Q3 | Q1,Q2,Q3 | Q1,Q2,Q3 |
| DIM-AUCTION-PRICE | Q3,Q4 | Q3,Q4 | Q1,Q2,Q3 | Q1,Q2,Q3,Q4 |
| DIM-AUCTION-DEMAND | Q1,Q2 | Q1,Q3,Q4 | Q1,Q2,Q3 | Q1,Q2,Q3,Q4 |
| DIM-AUCTION-CANCEL | Q1,Q3 | Q3,Q4 | Q2,Q3 | Q1,Q2,Q3,Q4 |
| DIM-AUCTION-CARRY | Q1,Q3 | 未提及 | Q1,Q2,Q3 | Q1,Q2,Q3 |
| DIM-OVERNIGHT-GAP | Q3,Q4 | B,Q3,Q4 | B,Q1,Q2,Q3 | Q1,Q2,Q3,Q4,B |
| DIM-PREV-RETURNS | Q1,Q3 | Q1,Q2,Q4 | Q1,Q2,Q3 | Q1,Q2,Q3,Q4 |
| DIM-PREV-ACTIVITY | Q1,Q2 | Q1,Q2,Q4 | Q1,Q2,Q3 | Q1,Q2,Q3,Q4 |
| DIM-VOLATILITY-STATE | Q2,Q4 | Q1,Q2,Q4 | Q1,Q2,Q3 | Q1,Q2,Q3,Q4 |
| DIM-PRICE-LIMIT | Q1,Q2,Q4 | Q2,Q4 | B,Q1,Q2,Q4 | Q1,Q2,Q4,B |
| DIM-TPLUSONE-INVENTORY | Q1,Q2,Q4 | 未提及 | B,Q1,Q2,Q3 | Q1,Q2,Q3,Q4,B |
| DIM-LOB-DEPTH | Q2 | Q2,Q4 | Q2 | Q2,Q4 |
| DIM-LOB-SHAPE | Q2 | Q2,Q4 | Q2 | Q2,Q4 |
| DIM-LOB-RESILIENCE | Q2,Q3 | Q2,Q3,Q4 | Q2 | Q2,Q3,Q4 |
| DIM-LOB-FLOW | Q2,Q3 | Q1,Q3,Q4 | Q1,Q2,Q3,Q4 | Q1,Q2,Q3,Q4 |
| DIM-ORDER-SIZE | Q1,Q3 | Q1,Q3 | Q1,Q2,Q3,Q4 | Q1,Q2,Q3,Q4 |
| DIM-CANCEL-SUPPLY | Q2,Q3 | Q2,Q3,Q4 | 未提及 | Q2,Q3,Q4 |
| DIM-FLOWS-HISTORY | Q1,Q3 | Q1,Q3 | Q1,Q3,Q4 | Q1,Q3,Q4 |
| DIM-MARGIN-SHORT | Q1,Q2,Q4 | Q3,Q4 | B,Q2,Q3,Q4 | Q1,Q2,Q3,Q4,B |
| DIM-LHB | Q1,Q3 | Q3,Q4 | B,Q1,Q3 | Q1,Q3,Q4,B |
| DIM-EVENT-CLOCK | Q3,Q4 | Q3 | B,Q1,Q3 | Q1,Q3,Q4,B |
| DIM-EARNINGS-NEWS | B,Q3 | Q3 | B,Q1,Q3 | Q1,Q3,B |
| DIM-ANALYST | Q3 | B,Q3 | B,Q1,Q3 | Q1,Q3,B |
| DIM-INDEX-REBAL | Q1,Q3 | Q3,Q4 | Q1,Q2,Q3 | Q1,Q2,Q3,Q4 |
| DIM-FLOAT-SUPPLY | Q1,Q2,Q3 | Q3,Q4 | Q1,Q2,Q3 | Q1,Q2,Q3,Q4 |
| DIM-CORP-ACTIONS | B,Q2,Q4 | Q3,Q4 | Q1,Q2,Q3 | Q1,Q2,Q3,Q4,B |
| DIM-TRADING-REGIME | Q2,Q3,Q4 | 未提及 | B,Q1,Q2,Q4 | Q1,Q2,Q3,Q4,B |
| DIM-INDUSTRY-FLOW | Q1,Q3,Q4 | B,Q3,Q4 | B,Q1,Q2,Q3,Q4 | Q1,Q2,Q3,Q4,B |
| DIM-LEADER-OPEN | B,Q3 | B,Q3,Q4 | B,Q1,Q2,Q3,Q4 | Q1,Q2,Q3,Q4,B |
| DIM-MARKET-OPEN | Q3,Q4 | Q3,Q4 | B,Q1,Q3,Q4 | Q1,Q3,Q4,B |
| DIM-STYLE-STATE | Q1,Q3,Q4 | Q4 | B,Q2,Q4 | Q1,Q2,Q3,Q4,B |
| DIM-MARKET-BREADTH | Q2,Q4 | Q3,Q4 | B,Q2,Q4 | Q2,Q3,Q4,B |
| DIM-ALGO-CROWDING | Q1,Q3,Q4 | Q2,Q3,Q4 | B,Q2,Q4 | Q1,Q2,Q3,Q4,B |
| DIM-FUT-BASIS | Q2,Q3,Q4 | Q3,Q4 | B,Q1,Q3,Q4 | Q1,Q2,Q3,Q4,B |
| DIM-FUT-LEAD | Q3,Q4 | Q3,Q4 | B,Q1,Q3,Q4 | Q1,Q3,Q4,B |
| DIM-FUT-TERM | Q1,Q3,Q4 | Q3,Q4 | 未提及 | Q1,Q3,Q4 |
| DIM-ETF-PREMIUM | Q1,Q3,Q4 | Q3,Q4 | B,Q1,Q2,Q3,Q4 | Q1,Q2,Q3,Q4,B |
| DIM-ETF-ORDERFLOW | Q1,Q3,Q4 | Q3,Q4 | B,Q1,Q2,Q3,Q4 | Q1,Q2,Q3,Q4,B |
| DIM-ETF-CREATION | Q1,Q3 | 未提及 | B,Q1,Q2,Q3,Q4 | Q1,Q2,Q3,Q4,B |
| DIM-ETF-OWNERSHIP | Q2,Q3,Q4 | Q3,Q4 | B,Q1,Q2,Q3,Q4 | Q1,Q2,Q3,Q4,B |
| DIM-CB-LEAD | B,Q3 | B,Q3,Q4 | B,Q2,Q3 | Q2,Q3,Q4,B |
| DIM-CB-CONVERSION | B,Q3 | B,Q3,Q4 | B,Q2,Q3 | Q2,Q3,Q4,B |
| DIM-OPTION-IV | Q2,Q4 | B,Q3,Q4 | B,Q3,Q4 | Q2,Q3,Q4,B |
| DIM-OPTION-SKEW | Q3,Q4 | B,Q3,Q4 | B,Q3,Q4 | Q3,Q4,B |
| DIM-OPTION-HEDGING | Q1,Q3,Q4 | 未提及 | B,Q3,Q4 | Q1,Q3,Q4,B |
| DIM-CONNECT-FLOW | Q1,Q3,Q4 | 未提及 | B,Q3,Q4 | Q1,Q3,Q4,B |
| DIM-A50-OFFSHORE | Q3,Q4 | B,Q4 | B,Q1,Q3,Q4 | Q1,Q3,Q4,B |
| DIM-MACRO-RELEASE | B,Q3,Q4 | B,Q4 | 未提及 | Q3,Q4,B |
| DIM-RATES-LIQUIDITY | B,Q2,Q4 | B,Q4 | Q1,Q3,Q4 | Q1,Q2,Q3,Q4,B |
| DIM-FX | B,Q3,Q4 | B,Q4 | Q1,Q3,Q4 | Q1,Q3,Q4,B |
| DIM-NEWS-ATTENTION | B,Q3,Q4 | Q3 | B,Q1,Q3 | Q1,Q3,Q4,B |
| DIM-VALUATION-QUALITY | B,Q2,Q3,Q4 | B,Q3,Q4 | B,Q2,Q3,Q4 | Q2,Q3,Q4,B |
| DIM-US-OVERNIGHT | B,Q3,Q4 | B,Q4 | B,Q1,Q3,Q4 | Q1,Q3,Q4,B |
| DIM-COMMODITY-LINK | B,Q3,Q4 | B,Q4 | 未提及 | Q3,Q4,B |


报告内部总表与正文的问题标签也有差别：

| 报告 | 原 ID | 总表 | 正文 |
| --- | --- | --- | --- |
| b | DIM-INDUSTRY-LEAD | B,Q3,Q4 | B,Q3 |
| b | DIM-MARKET-OPEN | Q4 | Q3,Q4 |
| b | DIM-QUANT-CROWD | Q2,Q4 | Q2,Q3,Q4 |
| b | DIM-VALUATION-RISK | Q3,Q4 | B,Q3,Q4 |
| c | DIM-VAL-ANCHOR | Q2,Q3,Q4 | B,Q2,Q3,Q4 |


| 问题/路线 | 覆盖的维度数 |
| --- | --- |
| Q1 | 51 |
| Q2 | 48 |
| Q3 | 60 |
| Q4 | 59 |
| B | 41 |


Q1–Q4、B 均有维度覆盖，没有整列空白。既有 OVERVIEW 的矩阵按“族数量”统计；本轮不建族，因此除既有基差族的 Q4 外，各格仍为 0。这是族层计数，不是维度层覆盖空白；完整维度 routes 见总览第一张表及上表。

## 数据核对

先按 10-27 清单登记，再核暂定 P0 的待核输入。按输入项拆开记录状态，不能用一项样本返回把整维度、全历史或实时可得性改成 verified。37 个维度总状态为 to_check、32 个为 per_inventory_1027、2 个为 unavailable、1 个为 verified；分项状态和缺口在 YAML 的 items 中。美股与 A50 两项没有认可行情来源，保持 unavailable；其他部分缺数的维度同时保留已知输入和缺失项。

历史样本日为 2026-06-30；两次静态属性读取不带 as-of 参数，不冒充历史快照。证券为 000001/000001.XSHE、510300.XSHG 或 IM2607，每项一次。米筐 8 次单日调用和 2 次单证券静态属性调用，共 10 次；Doris 2 条单日单证券 SQL。全部在 2026-10-30 18:06（北京时间）以后执行，避开 08:50–09:35。小样本只作字段可得性核对，不作因子或模型计算。

| 数据项 | 来源 | 样本行数 | 结果 | 范围说明 |
| --- | --- | --- | --- | --- |
| free-float | rqdatac.services.stock_status.get_shares | 1 | verified | 单日字段样本 |
| stock-metadata | rqdatac.services.basic.instruments | 1 | verified | 单证券静态属性 |
| suspension | rqdatac.services.stock_status.is_suspended | 1 | verified | 单日字段样本 |
| risk-exposure | rqdatac.services.factor.get_factor_exposure | 1 | verified | 单日字段样本 |
| futures-open-interest | rqdatac.services.get_price.get_price | 240 | verified | 单日字段样本 |
| futures-metadata | rqdatac.services.basic.instruments | 1 | verified | 单证券静态属性 |
| etf-iopv | rqdatac.services.get_price.get_price | 240 | verified | 单日字段样本 |
| etf-units | rqdatac.services.etf.get_daily_units | 1 | verified | 单日字段样本 |
| announcements | rqdatac.get_announcement | 2 | verified | 单日字段样本 |
| auction-price | QueryPlan.for_research | — | to_check | 未发 SQL：网关不支持 snapshot |
| auction-unmatched | QueryPlan.for_research | — | to_check | 未发 SQL：网关不支持 snapshot |
| auction-carry | QueryPlan.for_research -> iter_raw_day_by_code -> snapshot.io | 1289 | verified | 单日字段样本 |
| closing-auction | QueryPlan.for_research -> iter_raw_day_by_code -> snapshot.io | 872 | verified | 单日字段样本 |
| concept-membership | rqdatac.concept_names | 1 | verified | 单日字段样本 |


Doris 通过 `QueryPlan.for_research -> iter_raw_day_by_code -> snapshot.io`，复用账户共享并发上限、日期/代码区间、页预算及解析。竞价承接只取 09:24:55–09:30:05 的 order；收盘竞价只取 14:57:00–15:00:01 的 trade。共 2,161 行、103,672 字节，单条各 1,289/872 行、65,623/38,049 字节；没有排序/聚合 SQL、日期范围、全市场查询或原始数据落盘。返回结果只在服务器进程内检查字段和计数。两个查询的完整网关耗时为 0.391/0.308 秒；遥测中的进程峰值 RSS 约 335 MB。没有 CPU 重阶段，不开展 16 核性能矩阵。

米筐共返回 489 行（含 2 份静态属性），加 Doris 共 2,650 行。分钟请求给出同一天 09:30–09:34，接口实际各返回全日 240 行；只核字段，没有用这些日内后续记录计算 09:35 特征，也没有为缩短返回再调用。公告用客户端实际支持的 title/category，正式数据请求 1 次，返回 2 行及 create_tm/rice_create_tm；凭证区分客户端校验与数据请求。

[数据核对凭证](2026-10-30-round1-data-checks.json)记录解释器、rqdatac 版本、服务器 commit、参数、行数、非空计数及网关遥测；不含凭据、行情值或公司原始逐笔。服务器运行副本未拉取/切换版本、未写任务文件；没有操作四项既有任务的检出、进程、输出或队列。

P0 中仍待核的 4 个不同输入项，落在 5 个维度，共 5 处引用；同一未匹配量输入被两个维度复用：

| 待核输入项 | 相关维度 | 受阻原因 |
| --- | --- | --- |
| auction-price | DIM-AUCTION-PRICE | 仅验证该单日单证券样本；不证明完整历史、全市场或盘前发布时点。 |
| auction-unmatched | DIM-AUCTION-DEMAND、DIM-AUCTION-CARRY | 仅验证该单日单证券样本；不证明完整历史、全市场或盘前发布时点。 |
| news-archive | DIM-NEWS-ATTENTION | get_current_news 不提供单证券筛选；未指定其他认可来源，按单证券范围不调用全市场新闻。 |
| closing-snapshot | DIM-HIST-TRDSIZE | QueryPlan 不支持 snapshot，复用本次快照入口能力核对；不绕过网关。 |


行情/入库字段非空不证明首次公开时刻。风险暴露是否为当时版本、IOPV 是否新鲜、分钟条 09:35 的起止标签、公告 create_tm/rice_create_tm 的含义、历史概念是否回修和海外时钟，继续保留在 open_questions 或待核项；没有扩大为完整历史核验。P1/P2 未新增数据查询，出现 verified 的分项只是复用由 P0 触发的同一凭证。

### 报告与我们的数据不一致之处


| 信息 | 报告说法 | 清单/本轮证据与登记 |
| --- | --- | --- |
| 竞价字段与逐笔完整性 | c AUC-INTENT/EQUIL 称完整；a/b 要核字段和事件流 | 清单只确认快照和 L2 类别。QueryPlan 支持三张逐笔表，不支持 snapshot；价格/未匹配字段继续 to_check，不能据报告标 verified。 |
| ETF 一二级市场 | c ETF-ARB 称数据 100% 覆盖；a/b 对份额、PCF、真实申赎有保留 | 单日 IOPV 与 units 有值；真实 09:35 净申赎未有，PCF 细字段 P1 未查。日终总份额不能替代盘中申赎。 |
| ETF 期权分钟 Greeks | b/c 称分钟线与 Greeks 完整；a 说官方频率限制待核 | 10-27 记录曾成功调用 Greeks，频率证据未归档；本轮该维度 P1，不调用、不推翻清单。 |
| 国债/商品期货 | a 说国债/商品分钟未列；c 说缺国债分钟 | 10-27 已调用国债、黄金、铜、原油期货；不能改成品种不可用。清单未单列这些调用频率，分钟/夜盘细项仍待核，P2 不查。 |
| 公告/PIT | b CORP-NEWS 总表写有且按公告时点；a/c 承认精确首发和非财务公告缺口 | PIT 财报在清单中；本轮单股公告元信息返回有值，未证明精确公开时刻、正文版本、新闻或一致预期完整。 |
| 概念/主题覆盖 | c SECT-LEAD 称缺高频动态概念标签；a 也未确认概念历史 | 本轮 concept_names 单股指定历史日返回非空；这是历史概念归属样本，不证明高频游资主题或版本时点完整。 |
| 真实身份/持仓 | c 多处由订单大小、同步交易或席位推断知情机构/共同策略 | 清单没有真实账户、母单或策略身份；行为代理与不可观测真值分别登记。 |
| 跨境行情 | 三份均确认美股/A50 无源；c 建议用境内跨境 ETF 代理 | 美股/A50 unavailable；境内 ETF 的价格/IOPV、时钟和溢价风险不能当成原海外行情覆盖。 |
| 转债历史 | c 提供“2026 年 8 月起”概括，a/b 同样强调短历史 | 清单精确到 cb_* Kafka 为 2026-08-12，月表 cb_md_* 历史未核；RQData 分钟和转股价等指标为 per_inventory_1027。 |


## 出处核查

三份原报告在各维度 literature 中有 176 条本地出处，均核对文件与章节，checked=yes；外部来源按作品去重 130 项，yes=46、failed=3、no=81。当前引用涉及的 296 个链接/DOI/元数据地址均尝试读取。no 包括 HTTP 403/限流、原文不可读、只查到登记元数据、作者或原件不清；不等于没有该文献。未联网的情形没有发生。AMiner 无密钥；Jina 的 doi.org 路径返回服务方域名限制，未沿该路径重试；使用出版商原页、作者页、DOI 注册元数据和官方规则页作核查。

按维度出现次数计，维度 literature 为 yes=287、failed=5、no=192；OVERVIEW 还计既有基差族的 1 条口头来源 no，因此总览 no 多 1。作品去重计数与维度出现次数不能相加。详见 [逐项核查表](2026-10-30-round1-citations.md)和 [完整凭证](2026-10-30-round1-citation-audit.json)。

三项明确不匹配均在 c 的参考表中，保留报告原值并标 failed：

| 原表项 | 问题 | 可核对的原始来源 |
| --- | --- | --- |
| 4 Becker/Finnerty/Gupta (1990) | tb02437.x 指向另一篇 Stock Splits 论文；所引论文正式 DOI 是 tb02438.x | [Wiley](https://onlinelibrary.wiley.com/doi/10.1111/j.1540-6261.1990.tb02438.x) |
| 8 Breen/Hodrick/Korajczyk (2002) | DOI 末尾 .203 与原出版商的 .210 不同 | [INFORMS](https://pubsonline.informs.org/doi/abs/10.1287/mnsc.48.4.470.210) |
| 13 Hou (2007) | DOI 路径 rfs/hhm003 与原刊 revfin/hhm003 不同 | [OUP](https://academic.oup.com/rfs/article-abstract/20/4/1113/1615954) |


c 表中 Cont、Da/Shive、Lou/Polk/Skouras 的 DOI 按 docx 正常文字与上标分离读取；上标编号不是 DOI 的一部分。未核实的券商系列名称/日期保留“日期不确定/报告未给出”，不当成准确研报原件。所有外部实证只保留原报告给出的市场、样本、频率和边界；没有将海外日/月频结论升级为 A 股 09:35 后的实证。

## 事实分歧和制度说法

本表保留报告原有判断，不替报告改逻辑；官方材料只用来核对制度/元数据，不能证明日内机制成立。

| 议题/相关维度 | a/b 的说法 | c 的说法 | 待审核之处 |
| --- | --- | --- | --- |
| 母单进度/知情身份 | a 保留大任务与近完成、同母单与多资金两种解释；b 也承认跨日无法认证身份 | HIST-MOMVOL、L2-OFI、FLOW-INST 多次把量价结构解释为机构吸筹、跨日母单阶段或出货 | 匿名 L2 代理不能认证账户/机构身份；保留强弱判断，不裁决其方向或概率。 |
| 公告后的永久/暂时冲击 | a 明确知情不保证永久、流动性不保证当日回吐；b 偏向信息/流动性分类 | EVENT-CORP 称公告后算法单高概率知情、不会在午前/收盘回吐 | 区分可验证动机假设和永久性断言；样本频率/任务完成时点不等于本持有期。 |
| ETF 传导方向与回吐 | a 保留套利、库存交付和陈旧 IOPV；b 引用底层股可领先 ETF | ETF-ARB 称 AP 会立即买卖股票腿，短瞬套利易回吐、持续扫 ETF 带来全天股票买盘 | PCF、库存及交收安排可能改变股票腿；不把套利条件当作已发生申赎或固定回吐。 |
| 期现领先的可用窗口 | a/b 强调亚分钟/异步报价和“已经跟完”的问题 | FUT-BASIS 称基差变化预示 09:35 后的系统性买卖、逆势信号高胜率 | 分钟分辨率与异步更新不能证明 10 分钟以上仍有可预测空间。 |
| 盘口与尺寸的方向 | a/b 保留供给补充、对侧机构和噪声等多种解释 | L2-LOBSHAPE/OFI 与 HIST-TRDSIZE 给出较强的易涨难跌、散户枯竭判断 | 队列恢复、原始委托和成交拆分的观测口径，以及身份映射仍需族层说明。 |
| 拥挤/信号历史表现 | a/b 拥挤可能放大也可能衰减；主要观察共同交易 | MKT-CROWD 偏向透支/踩踏，还提出用过去 3–5 日信号表现调权 | 当前共同订单与历史绩效是两个对象；后者不得变成按 IC 入库门槛，是否保留该维度由审核/用户决定。 |


### 维度逻辑依赖的制度说法


| 制度说法 | 出处/相关维度 | 官方材料与核对边界 |
| --- | --- | --- |
| 09:15–09:25 开盘集合竞价，09:20–09:25 不接受撤单；未成交申报的跨阶段处理 | a AUCTION-*、b AUCTION-*、c AUC-* | [上交所 2026 规则及附件](https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml)；按证券、交易所及历史版本核对，快照不等于逐笔撤单。 |
| 09:25–09:30 是否接收新增申报 | c AUC-EQUIL 称交易所接收但不撮合；a 要求核事件口径 | [深交所官方问答](https://investor.szse.cn/knowledge/t20190626_568129.html)明确该时段交易系统不接收申报，券商柜台接收另论；与 c 原说法并列交审核。 |
| 普通股票 T+1，可售库存与新买股票限制 | a TPLUSONE-INVENTORY、b/c 隔夜/资金/转债等 | [上交所 2026 规则及附件](https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml)；不能把价格标签自动解释为新买股份可日内卖出，也不能从成交反推账户库存。 |
| 主板/双创/风险警示/IPO 的涨跌幅与历史切换 | a PRICE-LIMIT/TRADING-REGIME、b LIMIT-STATE、c HIST-LIMIT | [上交所 2026 规则及附件](https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml)、[修订说明](https://www.sse.com.cn/aboutus/mediacenter/hotandd/c/c_20260424_10816474.shtml)；c 固定写 ST 5%，a 提醒 2026-07-06 主板风险警示限制变化。必须使用当日实际上下限，不能回填。 |
| 连续竞价有效申报价格范围（2% 或十个最小变动单位） | c HIST-LIMIT，a TRADING-REGIME | [上交所 2026 规则及附件](https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml)；适用板块、买卖侧基准、比较规则和生效期须按附件逐项落到历史，不能概括为所有申报统一 2%。 |
| 收盘集合竞价 14:57–15:00，以及基金收盘机制变化 | c HIST-TRDSIZE，a EXEC-SCHEDULE/CORP-ACTIONS | [上交所 2026 规则及附件](https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml)；前日信息可用，不使用当天未来尾盘；2026 基金规则与股票历史不可混同。 |
| ETF 申赎、现金替代、IOPV 和一二级市场套利 | a ETF-*、b ETF-PRESSURE、c ETF-ARB | [上交所 ETF 教学原页](https://etf.sse.com.cn/fund/learning/strategy/c/5704303.shtml)；具体产品和历史 PCF/交收决定股票腿，不保证瞬时或足额发生。 |
| 转债 T+0、上市首日和后续涨跌幅、强赎/转股约束 | a CB-*、b CB-LEAD、c CB-LINK | [上交所 2022 规则说明](https://www.sse.com.cn/aboutus/mediacenter/hotandd/c/c_20220729_5706472.shtml)：首日与后续不同；该历史版材料不替代全样本规则沿革，真实底仓/融券与转股交收仍须核。 |
| 股指期货双向交易、合约月份、到期/移仓 | a FUT-*、b FUT-*、c FUT-BASIS | [中金所 IM 合约](https://www.cffex.com.cn/u/cms/www/202207/18190308vxpv.pdf)及[细则](https://www.cffex.com.cn/u/cms/www/202207/182020307zry.pdf)；单一合约元数据不代表已核完整历史主力选择。 |
| 融资融券、融券可得性和监管收紧 | a/b MARGIN-SHORT、c FLOW-MARGIN | a S03 所引深交所问答/业务指南链接见出处表，原页可读性未核齐；c 提及的转融通暂停/融券 T+1 不能当成全样本常数。 |
| 两融和龙虎榜的披露/供应商更新时间 | a/b 滞后使用；c FLOW-MARGIN/LHB 给出具体钟点 | c 的“09:00 前”“16:30–17:30”等具体时刻未获本轮单证券样本的首发证明；按实际发布/入库、统计区间与版本使用。 |
| 指数调样生效日和跟踪资金截止日 | a INDEX-REBAL、b INDEX-REBAL、c EVENT-LIQ | a S04 中证指数编制方案链接见出处表；方法书不能替代每次历史公告，6/12 月概括也不能代替临时调整。 |
| 分红税差异、除权及支付/到账 | a CORP-ACTIONS、b UNLOCK-CORPACT、c EVENT-LIQ | c 提到持股期限税档；本轮没有核齐对应税务历史原件。公司已有复权/分红不证明精确支付/到账、持有人税负。 |
| 北向披露调整、港股时段与离岸合约时钟 | a CONNECT-FLOW/HK-SESSION/CROSS-CLOCK、b HK-AH、c CROSS-HK/US | [港交所证券时段](https://www.hkex.com.hk/Services/Trading-hours-and-Severe-Weather-Arrangements/Trading-Hours/Securities-Market?sc_lang=en)；北向空值不当零，A50 时段及海外历史假日/夏令时尚未逐期核齐。 |


## 报告未给出的字段和待审核事项

三份总表都有 ID、名称、数据领域、问题标签和优先级，逐维度正文都有作用机制与数据需求，未出现必须改 README 才能登记的字段缺口。报告原有措辞逐项保存在 mechanism、reported_requirements、open_questions 和 literature 中。没有明确提供的内容按以下范围保留“报告未给出/未核”：

- b/c 多数文献没有完整样本起止期、准确数据频率、或可核对的作者/研报日期；a 也保留了不确定性。各条 evidence_scope 不擅自补全。
- 数据的全市场覆盖、完整历史起点、退市证券、PIT 修订历史、实际首次公布/到达时刻，报告均没有账户实测证据；登记以清单/小样本为准，不用报告“完整”替代。
- 族级六段逻辑、角色、成本、变体和重叠相关系数本轮不填，也不因缺这些字段建族。
- 审核重点：组合项拆分后的 routes/优先级能否直接继承；匿名行为如何与真实母单/知情身份区分；数据代理是否仍能对应原机制；非本周期文献的外推是否只是推测。

### 可能可以合并的维度


| 维度 | 当前分开的边界 | 审核问题 |
| --- | --- | --- |
| LOB-RESILIENCE / CANCEL-SUPPLY | 补量恢复 vs 对手方撤走/后退重挂；共用订单生命周期 | 若观测事件和统计对象最终相同，可合并动态供给类别；目前不确认。 |
| EXEC-PROGRESS / PREV-ACTIVITY | 当前已执行量位置 vs 历史交易容量 | 历史容量只是进度分母时可共享类别；涉及当日执行观测则分开。 |
| STYLE-STATE / VALUATION-QUALITY | 当日风格共同交易状态 vs 个股慢基本面/风险暴露 | 同一风险暴露是否只是共同输入，还是观测对象相同；两类报告建议档位差异也应保留。 |
| HIST-TRDSIZE / PREV-ACTIVITY | 前日收盘集合竞价异动 vs 历史笔均/换手汇总 | 按原报告的具体观测对象复核，不能只因都来自历史 L2 就合并。 |
| MKT-CROWD / ALGO-CROWDING | 已实现历史信号表现 vs 当前同步订单行为 | 先决定历史绩效反馈是否适合独立登记；同输入不等于同信息对象，不自动合并。 |


## 复用、验收与停止条件

函数级复用：`validate_factor_candidates.load_catalog` 及其唯一键/枚举/ID/引用校验直接使用；`render_factor_candidates.render_overview` 与 `--check` 直接使用；`run_windows_pytest.py` 使用独立隐藏控制台。三份报告解析/对照只在仓库外写了本任务整合辅助脚本，没有另建通用校验器或总览实现。公共 QueryPlan/迭代/页网关及 rqdatac 的实际公开函数直接使用，未扩展 SQL 白名单、共享锁或生产计算。第 0 轮的函数契约和测试说明见 [round0](2026-10-30-round0.md)，本轮另作真实数据量的校验、总览确定性和128行全覆盖检查。

现有 208 项测试运行结果为 207 通过、1 失败：`test_seed_preserves_readme_example_and_user_priority` 将种子维度 routes 固定为 `[Q4]`，与本轮 PLAN 明确要求的报告并集冲突。ID、P0、用户理由及种子族原文保留通过；不回退 routes、不改 README，也不修改提交白名单之外的测试。其余 207 项单独运行及本轮验收条件的结果见 [验收凭证](2026-10-30-round1-validation.json)。这一旧测试需要后续适配，不能称 208 项全部通过。

- 报告输入：三份原件和两份文本副本齐全，已逐字节核对 INDEX 的 SHA-256。
- 参照族：本轮未重导，8 个参照族和既有基差族原字节不变；原有 344/340 列核验结果保留。
- 小查询失败/权限：快照入口不支持等项保持 to_check，其余继续；没有改网关绕过。
- 联网：可联网；受限或未核齐的出处保留 no，明确不符记 failed。
- 本任务辅助脚本：最终解析、合并、校验和确定性检查通过；无未修复的新脚本缺陷。
- README：没有改动，也没有需要改规则的事项。
- 服务器：只做获准的小查询，没有服务器业务计算、训练、源码同步或任务控制。
- 模型：本会话配置及运行 turn_context 为 gpt-6.1-sol / xhigh；未发出翻译或其他可控模型请求，未使用子代理。

## 本地产物与发布范围

任务目录为 `D:/MG/_TaskRuntime/sirui/factor-candidates-round1-20261030/`。消费者是本轮整合、出处核查和验收；工作材料预算 16 MiB，最终仓库新增内容预算 8 MiB。唯一正式保留源是本仓库的来源原件、YAML、生成总览及 reviews；辅助脚本和有界运行凭证供复核，复查日期 2026-11-06。测试合成载荷验收后按精确清单普通删除；清理数量、保留文件、检查身份和实际字节见验收 JSON 及任务目录清理收据。未创建 worktree、分支、环境或服务器产物；不清理其他任务材料。

提交只包含三份原件、两份文本副本、INDEX、dimensions、OVERVIEW、reviews 新文件和 PLAN 的三报告合并一节。README、族文件、公共脚本、测试及其他会话文件均不提交。main 上并行提交以当前 Git 现场为准，发布后再核对 GitHub 包含目标 commit。

本轮已普通删除 841 个测试/字节码文件，共 464,540 逻辑字节；未新增归档，3 个目标目录均已确认不存在，没有删除失败或待清目标。保留 20 份整合/核查材料，共 1552734 逻辑字节（不含清理收据和验收副本），用于 2026-11-06 复核；这与正式源码、原件在 Git 中的保留分开计数。

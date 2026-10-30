# 第 1 轮三报告维度对照表

a 70 行、b 35 行、c 23 行，共 128 行；对应 72 个信息维度。原报告的组合项可以一行对应多个目标；不把价格、数量、盘口、申赎或历史绩效当成同一观测对象。

`新建` 以已有表为基准；a 提供多数细分 ID，后到的同类并入。每份报告在同一目标的优先级投票只计一次；一个组合项拆到多个目标时，其建议及 routes 沿用于各承接部分，未经报告单独论证的部分交审核。

| 报告 | 原维度 ID | 原名称 | 合并后维度 | 处理 | 理由 |
| --- | --- | --- | --- | --- | --- |
| a | DIM-EXEC-PROGRESS | 执行进度与正常成交容量 | DIM-EXEC-PROGRESS | 新建 DIM-EXEC-PROGRESS | 采用 a 的细分信息类别和 ID。 |
| a | DIM-EXEC-CROSSDAY | 前几日同向执行与持续交易 | DIM-EXEC-CROSSDAY | 新建 DIM-EXEC-CROSSDAY | 采用 a 的细分信息类别和 ID。 |
| a | DIM-EXEC-SCHEDULE | 执行目标、历史时段习惯与截止日历 | DIM-EXEC-SCHEDULE | 新建 DIM-EXEC-SCHEDULE | 采用 a 的细分信息类别和 ID。 |
| a | DIM-AUCTION-PRICE | 集合竞价价格路径与最终定价 | DIM-AUCTION-PRICE | 新建 DIM-AUCTION-PRICE | 采用 a 的细分信息类别和 ID。 |
| a | DIM-AUCTION-DEMAND | 竞价匹配量、未匹配量与方向 | DIM-AUCTION-DEMAND | 新建 DIM-AUCTION-DEMAND | 采用 a 的细分信息类别和 ID。 |
| a | DIM-AUCTION-CANCEL | 09:20前撤单与竞价承诺程度 | DIM-AUCTION-CANCEL | 新建 DIM-AUCTION-CANCEL | 采用 a 的细分信息类别和 ID。 |
| a | DIM-AUCTION-CARRY | 竞价需求向连续交易的承接 | DIM-AUCTION-CARRY | 新建 DIM-AUCTION-CARRY | 采用 a 的细分信息类别和 ID。 |
| a | DIM-OVERNIGHT-GAP | 隔夜跳空与开盘后的吸收路径 | DIM-OVERNIGHT-GAP | 新建 DIM-OVERNIGHT-GAP | 采用 a 的细分信息类别和 ID。 |
| a | DIM-PREV-RETURNS | 前一日及前几日收益路径 | DIM-PREV-RETURNS | 新建 DIM-PREV-RETURNS | 采用 a 的细分信息类别和 ID。 |
| a | DIM-PREV-ACTIVITY | 历史换手、成交额与成交笔数结构 | DIM-PREV-ACTIVITY | 新建 DIM-PREV-ACTIVITY | 采用 a 的细分信息类别和 ID。 |
| a | DIM-VOLATILITY-STATE | 历史与开盘波动、跳跃及不确定性 | DIM-VOLATILITY-STATE | 新建 DIM-VOLATILITY-STATE | 采用 a 的细分信息类别和 ID。 |
| a | DIM-FLOAT-CAPACITY | 流通规模、可交易供给与价格离散度 | DIM-FLOAT-CAPACITY | 新建 DIM-FLOAT-CAPACITY | 采用 a 的细分信息类别和 ID。 |
| a | DIM-PRICE-LIMIT | 涨跌停距离、封板历史与供需截断 | DIM-PRICE-LIMIT | 新建 DIM-PRICE-LIMIT | 采用 a 的细分信息类别和 ID。 |
| a | DIM-TPLUSONE-INVENTORY | T+1下的可卖库存与隔日释放压力 | DIM-TPLUSONE-INVENTORY | 新建 DIM-TPLUSONE-INVENTORY | 采用 a 的细分信息类别和 ID。 |
| a | DIM-LOB-DEPTH | 价差与双侧可成交深度 | DIM-LOB-DEPTH | 新建 DIM-LOB-DEPTH | 采用 a 的细分信息类别和 ID。 |
| a | DIM-LOB-SHAPE | 多档盘口形状、价格空档与挂单集中 | DIM-LOB-SHAPE | 新建 DIM-LOB-SHAPE | 采用 a 的细分信息类别和 ID。 |
| a | DIM-LOB-RESILIENCE | 盘口韧性、补单速度与潜在承接 | DIM-LOB-RESILIENCE | 新建 DIM-LOB-RESILIENCE | 采用 a 的细分信息类别和 ID。 |
| a | DIM-LOB-FLOW | 全市场参与者的主动流与盘口供需失衡 | DIM-LOB-FLOW | 新建 DIM-LOB-FLOW | 采用 a 的细分信息类别和 ID。 |
| a | DIM-ORDER-SIZE | 大单、小单与原始委托规模结构 | DIM-ORDER-SIZE | 新建 DIM-ORDER-SIZE | 采用 a 的细分信息类别和 ID。 |
| a | DIM-CANCEL-SUPPLY | 对手方撤退、重挂与挂单承诺 | DIM-CANCEL-SUPPLY | 新建 DIM-CANCEL-SUPPLY | 采用 a 的细分信息类别和 ID。 |
| a | DIM-PRICE-RESPONSE | 已发生订单流的价格响应与吸收 | DIM-PRICE-RESPONSE | 新建 DIM-PRICE-RESPONSE | 采用 a 的细分信息类别和 ID。 |
| a | DIM-TRADING-TEMPO | 成交到达节奏、交易密集度与价格发现速度 | DIM-TRADING-TEMPO | 新建 DIM-TRADING-TEMPO | 采用 a 的细分信息类别和 ID。 |
| a | DIM-FLOWS-HISTORY | 历史主动资金流与开盘方向一致性 | DIM-FLOWS-HISTORY | 新建 DIM-FLOWS-HISTORY | 采用 a 的细分信息类别和 ID。 |
| a | DIM-MARGIN-SHORT | 融资杠杆、融券可得性与卖空约束 | DIM-MARGIN-SHORT | 新建 DIM-MARGIN-SHORT | 采用 a 的细分信息类别和 ID。 |
| a | DIM-LHB | 龙虎榜、机构席位与异常交易背景 | DIM-LHB | 新建 DIM-LHB | 采用 a 的细分信息类别和 ID。 |
| a | DIM-OWNERSHIP | 持有人集中与机构共同持有 | DIM-OWNERSHIP | 新建 DIM-OWNERSHIP | 采用 a 的细分信息类别和 ID。 |
| a | DIM-FUND-REDEMPTION | 非ETF基金申赎与被迫调仓压力 | DIM-FUND-REDEMPTION | 新建 DIM-FUND-REDEMPTION | 采用 a 的细分信息类别和 ID。 |
| a | DIM-EVENT-CLOCK | 公告时点、信息年龄与第一可交易窗口 | DIM-EVENT-CLOCK | 新建 DIM-EVENT-CLOCK | 采用 a 的细分信息类别和 ID。 |
| a | DIM-EARNINGS-NEWS | 财报、预告、快报及公告前预期 | DIM-EARNINGS-NEWS | 新建 DIM-EARNINGS-NEWS | 采用 a 的细分信息类别和 ID。 |
| a | DIM-ANALYST | 分析师覆盖、分歧与近期观点修正 | DIM-ANALYST | 新建 DIM-ANALYST | 采用 a 的细分信息类别和 ID。 |
| a | DIM-INDEX-REBAL | 指数调样、权重调整及生效窗口 | DIM-INDEX-REBAL | 新建 DIM-INDEX-REBAL | 采用 a 的细分信息类别和 ID。 |
| a | DIM-FLOAT-SUPPLY | 解禁、减持、发行与新增可交易供给 | DIM-FLOAT-SUPPLY | 新建 DIM-FLOAT-SUPPLY | 采用 a 的细分信息类别和 ID。 |
| a | DIM-BUYBACK | 回购、增持与价格敏感买入任务 | DIM-BUYBACK | 新建 DIM-BUYBACK | 采用 a 的细分信息类别和 ID。 |
| a | DIM-CORP-ACTIONS | 分红送转、配股、除权及到账状态 | DIM-CORP-ACTIONS | 新建 DIM-CORP-ACTIONS | 采用 a 的细分信息类别和 ID。 |
| a | DIM-TRADING-REGIME | 板块、ST、上市年龄、停复牌与规则版本 | DIM-TRADING-REGIME | 新建 DIM-TRADING-REGIME | 采用 a 的细分信息类别和 ID。 |
| a | DIM-INDUSTRY-FLOW | 同行业、同板块价格与订单共振 | DIM-INDUSTRY-FLOW | 新建 DIM-INDUSTRY-FLOW | 采用 a 的细分信息类别和 ID。 |
| a | DIM-LEADER-OPEN | 事前定义龙头的开盘与信息传播 | DIM-LEADER-OPEN | 新建 DIM-LEADER-OPEN | 采用 a 的细分信息类别和 ID。 |
| a | DIM-MARKET-OPEN | 大盘开盘、共同方向与开盘吸收 | DIM-MARKET-OPEN | 新建 DIM-MARKET-OPEN | 采用 a 的细分信息类别和 ID。 |
| a | DIM-STYLE-STATE | 市值、价值、成长、动量等风格状态 | DIM-STYLE-STATE | 新建 DIM-STYLE-STATE | 采用 a 的细分信息类别和 ID。 |
| a | DIM-MARKET-BREADTH | 市场宽度、涨跌停扩散与板块分化 | DIM-MARKET-BREADTH | 新建 DIM-MARKET-BREADTH | 采用 a 的细分信息类别和 ID。 |
| a | DIM-LIQUIDITY-COMMON | 市场和行业流动性的共同变化 | DIM-LIQUIDITY-COMMON | 新建 DIM-LIQUIDITY-COMMON | 采用 a 的细分信息类别和 ID。 |
| a | DIM-ALGO-CROWDING | 算法交易同步、共同撤退与拥挤代理 | DIM-ALGO-CROWDING | 新建 DIM-ALGO-CROWDING | 采用 a 的细分信息类别和 ID。 |
| a | DIM-FUT-BASIS | 股指期现基差与套保压力 | DIM-FUT-BASIS | 并入 DIM-FUT-BASIS | 并入用户已定基差维度，保留 ID、P0 和理由。 |
| a | DIM-FUT-LEAD | 期现同步方向与领先滞后状态 | DIM-FUT-LEAD | 新建 DIM-FUT-LEAD | 采用 a 的细分信息类别和 ID。 |
| a | DIM-FUT-TERM | 期货期限结构、到期与移仓状态 | DIM-FUT-TERM | 新建 DIM-FUT-TERM | 采用 a 的细分信息类别和 ID。 |
| a | DIM-ETF-PREMIUM | ETF实时折溢价与篮子相对定价 | DIM-ETF-PREMIUM | 新建 DIM-ETF-PREMIUM | 采用 a 的细分信息类别和 ID。 |
| a | DIM-ETF-ORDERFLOW | ETF自身逐笔压力与同向股票篮子交易 | DIM-ETF-ORDERFLOW | 新建 DIM-ETF-ORDERFLOW | 采用 a 的细分信息类别和 ID。 |
| a | DIM-ETF-CREATION | ETF申赎、份额变化与待执行篮子线索 | DIM-ETF-CREATION | 新建 DIM-ETF-CREATION | 采用 a 的细分信息类别和 ID。 |
| a | DIM-ETF-BASKET | PCF现金替代与篮子可交易性 | DIM-ETF-BASKET | 新建 DIM-ETF-BASKET | 采用 a 的细分信息类别和 ID。 |
| a | DIM-ETF-OWNERSHIP | ETF持有暴露与共同篮子网络 | DIM-ETF-OWNERSHIP | 新建 DIM-ETF-OWNERSHIP | 采用 a 的细分信息类别和 ID。 |
| a | DIM-CB-LEAD | 转债相对正股的价格与订单流 | DIM-CB-LEAD | 新建 DIM-CB-LEAD | 采用 a 的细分信息类别和 ID。 |
| a | DIM-CB-CONVERSION | 转股溢价、股性与转债条款状态 | DIM-CB-CONVERSION | 新建 DIM-CB-CONVERSION | 采用 a 的细分信息类别和 ID。 |
| a | DIM-OPTION-IV | ETF期权隐含波动率与期限状态 | DIM-OPTION-IV | 新建 DIM-OPTION-IV | 采用 a 的细分信息类别和 ID。 |
| a | DIM-OPTION-SKEW | 期权偏度与不对称保险需求 | DIM-OPTION-SKEW | 新建 DIM-OPTION-SKEW | 采用 a 的细分信息类别和 ID。 |
| a | DIM-OPTION-HEDGING | 期权到期与潜在对冲再平衡 | DIM-OPTION-HEDGING | 新建 DIM-OPTION-HEDGING | 采用 a 的细分信息类别和 ID。 |
| a | DIM-AH-RELATIVE | AH相对价格与公司信息确认 | DIM-AH-RELATIVE | 新建 DIM-AH-RELATIVE | 采用 a 的细分信息类别和 ID。 |
| a | DIM-HK-SESSION | 港股在A股闭市后的增量时段与当日开盘 | DIM-HK-SESSION | 新建 DIM-HK-SESSION | 采用 a 的细分信息类别和 ID。 |
| a | DIM-CONNECT-FLOW | 互联互通参与、北向持有与跨境资金约束 | DIM-CONNECT-FLOW | 新建 DIM-CONNECT-FLOW | 采用 a 的细分信息类别和 ID。 |
| a | DIM-A50-OFFSHORE | A50离岸价格与境内外分歧 | DIM-A50-OFFSHORE | 新建 DIM-A50-OFFSHORE | 采用 a 的细分信息类别和 ID。 |
| a | DIM-MACRO-RELEASE | 宏观/政策发布、预期差与事件日历 | DIM-MACRO-RELEASE | 新建 DIM-MACRO-RELEASE | 采用 a 的细分信息类别和 ID。 |
| a | DIM-RATES-LIQUIDITY | 利率曲线、资金面与国债期货 | DIM-RATES-LIQUIDITY | 新建 DIM-RATES-LIQUIDITY | 采用 a 的细分信息类别和 ID。 |
| a | DIM-FX | 人民币汇率、中间价与外币敞口 | DIM-FX | 新建 DIM-FX | 采用 a 的细分信息类别和 ID。 |
| a | DIM-CROSS-CLOCK | 跨市场交易时钟、假日与报价新鲜度 | DIM-CROSS-CLOCK | 新建 DIM-CROSS-CLOCK | 采用 a 的细分信息类别和 ID。 |
| a | DIM-PLEDGE-PRESSURE | 质押、信用事件与非两融强制卖出线索 | DIM-PLEDGE-PRESSURE | 新建 DIM-PLEDGE-PRESSURE | 采用 a 的细分信息类别和 ID。 |
| a | DIM-PRICE-ANCHORS | 历史成交密集区、成本位置与价格锚 | DIM-PRICE-ANCHORS | 新建 DIM-PRICE-ANCHORS | 采用 a 的细分信息类别和 ID。 |
| a | DIM-NEWS-ATTENTION | 非财报新闻、注意力与情绪传播 | DIM-NEWS-ATTENTION | 新建 DIM-NEWS-ATTENTION | 采用 a 的细分信息类别和 ID。 |
| a | DIM-ECONOMIC-NETWORK | 供应链、客户及主题关联的信息传播 | DIM-ECONOMIC-NETWORK | 新建 DIM-ECONOMIC-NETWORK | 采用 a 的细分信息类别和 ID。 |
| a | DIM-VALUATION-QUALITY | 估值、质量、财务困境与慢状态 | DIM-VALUATION-QUALITY | 新建 DIM-VALUATION-QUALITY | 采用 a 的细分信息类别和 ID。 |
| a | DIM-US-OVERNIGHT | 美股、ADR与海外行业消息 | DIM-US-OVERNIGHT | 新建 DIM-US-OVERNIGHT | 采用 a 的细分信息类别和 ID。 |
| a | DIM-COMMODITY-LINK | 商品夜盘与行业利润冲击 | DIM-COMMODITY-LINK | 新建 DIM-COMMODITY-LINK | 采用 a 的细分信息类别和 ID。 |
| b | DIM-META-PROGRESS | 母单执行进度/参与率代理 | DIM-EXEC-PROGRESS | 并入 DIM-EXEC-PROGRESS | 同一信息类别，保留各报告机制；采用能说明观测对象的报告 ID。 |
| b | DIM-META-PERSIST | 跨日同向执行与订单流持续性 | DIM-EXEC-CROSSDAY | 并入 DIM-EXEC-CROSSDAY | 同一信息类别，保留各报告机制；采用能说明观测对象的报告 ID。 |
| b | DIM-AUCTION-PRICE | 开盘集合竞价价格发现 | DIM-AUCTION-PRICE | 并入 DIM-AUCTION-PRICE | 同一信息类别，保留各报告机制；采用能说明观测对象的报告 ID。 |
| b | DIM-AUCTION-IMB | 集合竞价未匹配量与供需失衡 | DIM-AUCTION-DEMAND | 并入 DIM-AUCTION-DEMAND | 同一信息类别，保留各报告机制；采用能说明观测对象的报告 ID。 |
| b | DIM-AUCTION-CANCEL | 09:15–09:20 竞价撤单/虚假流动性 | DIM-AUCTION-CANCEL | 并入 DIM-AUCTION-CANCEL | 同一信息类别，保留各报告机制；采用能说明观测对象的报告 ID。 |
| b | DIM-OVERNIGHT-GAP | 隔夜信息与开盘跳空 | DIM-OVERNIGHT-GAP | 并入 DIM-OVERNIGHT-GAP | 同一信息类别，保留各报告机制；采用能说明观测对象的报告 ID。 |
| b | DIM-RECENT-STATE | 前一日及多日收益、换手、成交笔数、波动 | DIM-PREV-RETURNS；DIM-PREV-ACTIVITY；DIM-VOLATILITY-STATE | 并入 DIM-PREV-RETURNS；并入 DIM-PREV-ACTIVITY；并入 DIM-VOLATILITY-STATE | 组合项按观测对象拆分归并：前一日及前几日收益路径；历史换手、成交额与成交笔数结构；历史与开盘波动、跳跃及不确定性。 |
| b | DIM-LIMIT-STATE | 涨跌停距离、前日封板/开板状态 | DIM-PRICE-LIMIT | 并入 DIM-PRICE-LIMIT | 同一信息类别，保留各报告机制；采用能说明观测对象的报告 ID。 |
| b | DIM-OPEN-LOB | 09:30–09:35 盘口深度、价差与形状 | DIM-LOB-DEPTH；DIM-LOB-SHAPE | 并入 DIM-LOB-DEPTH；并入 DIM-LOB-SHAPE | 组合项按观测对象拆分归并：价差与双侧可成交深度；多档盘口形状、价格空档与挂单集中。 |
| b | DIM-OPEN-OFI | 非算法单主动买卖/订单失衡 | DIM-LOB-FLOW | 并入 DIM-LOB-FLOW | 同一信息类别，保留各报告机制；采用能说明观测对象的报告 ID。 |
| b | DIM-OPEN-LARGE | 大单与订单尺寸结构 | DIM-ORDER-SIZE | 并入 DIM-ORDER-SIZE | 同一信息类别，保留各报告机制；采用能说明观测对象的报告 ID。 |
| b | DIM-OPEN-CANCEL | 连续竞价撤单、补单与队列韧性 | DIM-CANCEL-SUPPLY；DIM-LOB-RESILIENCE | 并入 DIM-CANCEL-SUPPLY；并入 DIM-LOB-RESILIENCE | 组合项按观测对象拆分归并：对手方撤退、重挂与挂单承诺；盘口韧性、补单速度与潜在承接。 |
| b | DIM-LIQUIDITY-CAPACITY | 成交容量、流通盘、深度与冲击承载能力 | DIM-FLOAT-CAPACITY；DIM-PREV-ACTIVITY；DIM-LOB-DEPTH | 并入 DIM-FLOAT-CAPACITY；并入 DIM-PREV-ACTIVITY；并入 DIM-LOB-DEPTH | 组合项按观测对象拆分归并：流通规模、可交易供给与价格离散度；历史换手、成交额与成交笔数结构；价差与双侧可成交深度。 |
| b | DIM-VOL-REGIME | 个股短期波动率与跳跃状态 | DIM-VOLATILITY-STATE | 并入 DIM-VOLATILITY-STATE | 同一信息类别，保留各报告机制；采用能说明观测对象的报告 ID。 |
| b | DIM-ACTIVE-FLOW | 主动买卖资金流及投资者尺寸分层 | DIM-FLOWS-HISTORY | 并入 DIM-FLOWS-HISTORY | 同一信息类别，保留各报告机制；采用能说明观测对象的报告 ID。 |
| b | DIM-MARGIN-SHORT | 融资融券状态 | DIM-MARGIN-SHORT | 并入 DIM-MARGIN-SHORT | 同一信息类别，保留各报告机制；采用能说明观测对象的报告 ID。 |
| b | DIM-DRAGON-TIGER | 龙虎榜及席位型交易状态 | DIM-LHB | 并入 DIM-LHB | 同一信息类别，保留各报告机制；采用能说明观测对象的报告 ID。 |
| b | DIM-CORP-NEWS | 公告、财报与消息时点 | DIM-EVENT-CLOCK；DIM-EARNINGS-NEWS；DIM-NEWS-ATTENTION | 并入 DIM-EVENT-CLOCK；并入 DIM-EARNINGS-NEWS；并入 DIM-NEWS-ATTENTION | 组合项按观测对象拆分归并：公告时点、信息年龄与第一可交易窗口；财报、预告、快报及公告前预期；非财报新闻、注意力与情绪传播。 |
| b | DIM-ANALYST | 一致预期、预测/评级修正 | DIM-ANALYST | 并入 DIM-ANALYST | 同一信息类别，保留各报告机制；采用能说明观测对象的报告 ID。 |
| b | DIM-INDEX-REBAL | 指数调入调出、权重调整 | DIM-INDEX-REBAL | 并入 DIM-INDEX-REBAL | 同一信息类别，保留各报告机制；采用能说明观测对象的报告 ID。 |
| b | DIM-UNLOCK-CORPACT | 解禁、分红送转与除权事件 | DIM-FLOAT-SUPPLY；DIM-CORP-ACTIONS | 并入 DIM-FLOAT-SUPPLY；并入 DIM-CORP-ACTIONS | 组合项按观测对象拆分归并：解禁、减持、发行与新增可交易供给；分红送转、配股、除权及到账状态。 |
| b | DIM-ETF-EXPOSURE | 个股 ETF 持有暴露 | DIM-ETF-OWNERSHIP | 并入 DIM-ETF-OWNERSHIP | 同一信息类别，保留各报告机制；采用能说明观测对象的报告 ID。 |
| b | DIM-ETF-PRESSURE | ETF 折溢价、IOPV 与 ETF L2 压力 | DIM-ETF-PREMIUM；DIM-ETF-ORDERFLOW | 并入 DIM-ETF-PREMIUM；并入 DIM-ETF-ORDERFLOW | 组合项按观测对象拆分归并：ETF实时折溢价与篮子相对定价；ETF自身逐笔压力与同向股票篮子交易。 |
| b | DIM-INDUSTRY-LEAD | 同行业/同板块联动与龙头领先 | DIM-INDUSTRY-FLOW；DIM-LEADER-OPEN | 并入 DIM-INDUSTRY-FLOW；并入 DIM-LEADER-OPEN | 组合项按观测对象拆分归并：同行业、同板块价格与订单共振；事前定义龙头的开盘与信息传播。 |
| b | DIM-MARKET-OPEN | 全市场开盘方向、宽度和风险偏好 | DIM-MARKET-OPEN；DIM-MARKET-BREADTH | 并入 DIM-MARKET-OPEN；并入 DIM-MARKET-BREADTH | 组合项按观测对象拆分归并：大盘开盘、共同方向与开盘吸收；市场宽度、涨跌停扩散与板块分化。 |
| b | DIM-FUT-BASIS | 股指期货基差/期限结构 | DIM-FUT-BASIS；DIM-FUT-TERM | 并入 DIM-FUT-BASIS；并入 DIM-FUT-TERM | 组合项按观测对象拆分归并：股指期现基差与套保压力；期货期限结构、到期与移仓状态。 |
| b | DIM-FUT-LEADLAG | 股指期货—现货领先滞后 | DIM-FUT-LEAD | 并入 DIM-FUT-LEAD | 同一信息类别，保留各报告机制；采用能说明观测对象的报告 ID。 |
| b | DIM-STYLE-BREADTH | 市场风格、涨跌家数、涨停家数与分化度 | DIM-STYLE-STATE；DIM-MARKET-BREADTH | 并入 DIM-STYLE-STATE；并入 DIM-MARKET-BREADTH | 组合项按观测对象拆分归并：市值、价值、成长、动量等风格状态；市场宽度、涨跌停扩散与板块分化。 |
| b | DIM-QUANT-CROWD | 量化交易/共同母单拥挤度 | DIM-ALGO-CROWDING | 并入 DIM-ALGO-CROWDING | 同一信息类别，保留各报告机制；采用能说明观测对象的报告 ID。 |
| b | DIM-CB-LEAD | 可转债—正股领先与转股溢价状态 | DIM-CB-LEAD；DIM-CB-CONVERSION | 并入 DIM-CB-LEAD；并入 DIM-CB-CONVERSION | 组合项按观测对象拆分归并：转债相对正股的价格与订单流；转股溢价、股性与转债条款状态。 |
| b | DIM-OPTIONS-STATE | ETF 期权 IV、偏度、成交压力 | DIM-OPTION-IV；DIM-OPTION-SKEW | 并入 DIM-OPTION-IV；并入 DIM-OPTION-SKEW | 组合项按观测对象拆分归并：ETF期权隐含波动率与期限状态；期权偏度与不对称保险需求。 |
| b | DIM-HK-AH | 港股/AH 及港股早盘价格发现 | DIM-AH-RELATIVE；DIM-HK-SESSION | 并入 DIM-AH-RELATIVE；并入 DIM-HK-SESSION | 组合项按观测对象拆分归并：AH相对价格与公司信息确认；港股在A股闭市后的增量时段与当日开盘。 |
| b | DIM-GLOBAL-OVERNIGHT | 美股、A50 与全球隔夜风险 | DIM-US-OVERNIGHT；DIM-A50-OFFSHORE；DIM-COMMODITY-LINK | 并入 DIM-US-OVERNIGHT；并入 DIM-A50-OFFSHORE；并入 DIM-COMMODITY-LINK | 组合项按观测对象拆分归并：美股、ADR与海外行业消息；A50离岸价格与境内外分歧；商品夜盘与行业利润冲击。 |
| b | DIM-MACRO-RATES-FX | 利率、汇率、宏观 surprise/regime | DIM-MACRO-RELEASE；DIM-RATES-LIQUIDITY；DIM-FX | 并入 DIM-MACRO-RELEASE；并入 DIM-RATES-LIQUIDITY；并入 DIM-FX | 组合项按观测对象拆分归并：宏观/政策发布、预期差与事件日历；利率曲线、资金面与国债期货；人民币汇率、中间价与外币敞口。 |
| b | DIM-VALUATION-RISK | 估值、风险暴露、基本面慢变量 | DIM-VALUATION-QUALITY | 并入 DIM-VALUATION-QUALITY | 同一信息类别，保留各报告机制；采用能说明观测对象的报告 ID。 |
| c | DIM-AUC-INTENT | 开盘集合竞价试盘与撤单博弈（09:15–09:20） | DIM-AUCTION-CANCEL | 并入 DIM-AUCTION-CANCEL | 同一信息类别，保留各报告机制；采用能说明观测对象的报告 ID。 |
| c | DIM-AUC-EQUIL | 开盘集合竞价锁单均衡与未匹配残余（09:20–09:25） | DIM-AUCTION-PRICE；DIM-AUCTION-DEMAND；DIM-AUCTION-CARRY | 并入 DIM-AUCTION-PRICE；并入 DIM-AUCTION-DEMAND；并入 DIM-AUCTION-CARRY | 组合项按观测对象拆分归并：集合竞价价格路径与最终定价；竞价匹配量、未匹配量与方向；竞价需求向连续交易的承接。 |
| c | DIM-OVN-GAP | 隔夜信息冲击与开盘跳空结构 | DIM-OVERNIGHT-GAP；DIM-TPLUSONE-INVENTORY | 并入 DIM-OVERNIGHT-GAP；并入 DIM-TPLUSONE-INVENTORY | 组合项按观测对象拆分归并：隔夜跳空与开盘后的吸收路径；T+1下的可卖库存与隔日释放压力。 |
| c | DIM-HIST-MOMVOL | 前日及多日量价路径、换手率与波动状态 | DIM-PREV-RETURNS；DIM-PREV-ACTIVITY；DIM-VOLATILITY-STATE；DIM-EXEC-CROSSDAY | 并入 DIM-PREV-RETURNS；并入 DIM-PREV-ACTIVITY；并入 DIM-VOLATILITY-STATE；并入 DIM-EXEC-CROSSDAY | 组合项按观测对象拆分归并：前一日及前几日收益路径；历史换手、成交额与成交笔数结构；历史与开盘波动、跳跃及不确定性；前几日同向执行与持续交易。 |
| c | DIM-HIST-LIMIT | 涨跌停历史轨迹与价格笼子及磁吸效应 | DIM-PRICE-LIMIT；DIM-TRADING-REGIME | 并入 DIM-PRICE-LIMIT；并入 DIM-TRADING-REGIME | 组合项按观测对象拆分归并：涨跌停距离、封板历史与供需截断；板块、ST、上市年龄、停复牌与规则版本。 |
| c | DIM-HIST-TRDSIZE | 历史平均单笔成交结构与尾盘竞价异动 | DIM-PREV-ACTIVITY；DIM-HIST-TRDSIZE | 并入 DIM-PREV-ACTIVITY；新建 DIM-HIST-TRDSIZE | 组合项按观测对象拆分归并：历史换手、成交额与成交笔数结构；历史收盘集合竞价异动。 笔均成交结构并入 PREV-ACTIVITY；前日收盘竞价是独立时段，保留原 ID 登记该部分。 |
| c | DIM-L2-LOBSHAPE | 09:30–09:35限价订单簿（LOB）形态与弹性 | DIM-LOB-DEPTH；DIM-LOB-SHAPE；DIM-LOB-RESILIENCE | 并入 DIM-LOB-DEPTH；并入 DIM-LOB-SHAPE；并入 DIM-LOB-RESILIENCE | 组合项按观测对象拆分归并：价差与双侧可成交深度；多档盘口形状、价格空档与挂单集中；盘口韧性、补单速度与潜在承接。 |
| c | DIM-L2-OFI | 09:30–09:35非算法单订单流不平衡与对手方构成 | DIM-LOB-FLOW；DIM-ORDER-SIZE | 并入 DIM-LOB-FLOW；并入 DIM-ORDER-SIZE | 组合项按观测对象拆分归并：全市场参与者的主动流与盘口供需失衡；大单、小单与原始委托规模结构。 |
| c | DIM-FLOW-INST | 历史主动买卖资金流结构与交易者分化 | DIM-FLOWS-HISTORY | 并入 DIM-FLOWS-HISTORY | 同一信息类别，保留各报告机制；采用能说明观测对象的报告 ID。 |
| c | DIM-FLOW-MARGIN | 融资融券交易活跃度与做空约束非对称性 | DIM-MARGIN-SHORT | 并入 DIM-MARGIN-SHORT | 同一信息类别，保留各报告机制；采用能说明观测对象的报告 ID。 |
| c | DIM-FLOW-LHB | 龙虎榜席位博弈与机构及游资明牌效应 | DIM-LHB | 并入 DIM-LHB | 同一信息类别，保留各报告机制；采用能说明观测对象的报告 ID。 |
| c | DIM-EVENT-CORP | 财报披露、公司公告与分析师预期修正 | DIM-EVENT-CLOCK；DIM-EARNINGS-NEWS；DIM-ANALYST；DIM-NEWS-ATTENTION | 并入 DIM-EVENT-CLOCK；并入 DIM-EARNINGS-NEWS；并入 DIM-ANALYST；并入 DIM-NEWS-ATTENTION | 组合项按观测对象拆分归并：公告时点、信息年龄与第一可交易窗口；财报、预告、快报及公告前预期；分析师覆盖、分歧与近期观点修正；非财报新闻、注意力与情绪传播。 |
| c | DIM-EVENT-LIQ | 指数成分调整、限售股解禁与分红除权事件 | DIM-INDEX-REBAL；DIM-FLOAT-SUPPLY；DIM-CORP-ACTIONS | 并入 DIM-INDEX-REBAL；并入 DIM-FLOAT-SUPPLY；并入 DIM-CORP-ACTIONS | 组合项按观测对象拆分归并：指数调样、权重调整及生效窗口；解禁、减持、发行与新增可交易供给；分红送转、配股、除权及到账状态。 |
| c | DIM-VAL-ANCHOR | 基本面估值锚与Barra风险模型暴露 | DIM-VALUATION-QUALITY | 并入 DIM-VALUATION-QUALITY | 同一信息类别，保留各报告机制；采用能说明观测对象的报告 ID。 |
| c | DIM-SECT-LEAD | 同行业及概念板块早盘联动与龙头股溢出效应 | DIM-INDUSTRY-FLOW；DIM-LEADER-OPEN | 并入 DIM-INDUSTRY-FLOW；并入 DIM-LEADER-OPEN | 组合项按观测对象拆分归并：同行业、同板块价格与订单共振；事前定义龙头的开盘与信息传播。 |
| c | DIM-FUT-BASIS | 大盘开盘状态、股指期货基差与期现领先滞后 | DIM-FUT-BASIS；DIM-FUT-LEAD；DIM-MARKET-OPEN | 并入 DIM-FUT-BASIS；并入 DIM-FUT-LEAD；并入 DIM-MARKET-OPEN | 组合项按观测对象拆分归并：股指期现基差与套保压力；期现同步方向与领先滞后状态；大盘开盘、共同方向与开盘吸收。 |
| c | DIM-ETF-ARB | ETF折溢价、盘口压力与一二级市场申赎传导 | DIM-ETF-PREMIUM；DIM-ETF-ORDERFLOW；DIM-ETF-CREATION；DIM-ETF-OWNERSHIP | 并入 DIM-ETF-PREMIUM；并入 DIM-ETF-ORDERFLOW；并入 DIM-ETF-CREATION；并入 DIM-ETF-OWNERSHIP | 组合项按观测对象拆分归并：ETF实时折溢价与篮子相对定价；ETF自身逐笔压力与同向股票篮子交易；ETF申赎、份额变化与待执行篮子线索；ETF持有暴露与共同篮子网络。 |
| c | DIM-CB-LINK | 可转债与正股高频联动及T+0替代套利 | DIM-CB-LEAD；DIM-CB-CONVERSION | 并入 DIM-CB-LEAD；并入 DIM-CB-CONVERSION | 组合项按观测对象拆分归并：转债相对正股的价格与订单流；转股溢价、股性与转债条款状态。 |
| c | DIM-OPT-SKEW | ETF期权隐含波动率曲面与偏度变化 | DIM-OPTION-IV；DIM-OPTION-SKEW；DIM-OPTION-HEDGING | 并入 DIM-OPTION-IV；并入 DIM-OPTION-SKEW；并入 DIM-OPTION-HEDGING | 组合项按观测对象拆分归并：ETF期权隐含波动率与期限状态；期权偏度与不对称保险需求；期权到期与潜在对冲再平衡。 |
| c | DIM-CROSS-HK | 港股映射、AH溢价与隔夜及早盘外资风向 | DIM-AH-RELATIVE；DIM-HK-SESSION；DIM-CONNECT-FLOW | 并入 DIM-AH-RELATIVE；并入 DIM-HK-SESSION；并入 DIM-CONNECT-FLOW | 组合项按观测对象拆分归并：AH相对价格与公司信息确认；港股在A股闭市后的增量时段与当日开盘；互联互通参与、北向持有与跨境资金约束。 |
| c | DIM-CROSS-US | 隔夜美股、中概股与富时A50期指跨市场溢出 | DIM-US-OVERNIGHT；DIM-A50-OFFSHORE | 并入 DIM-US-OVERNIGHT；并入 DIM-A50-OFFSHORE | 组合项按观测对象拆分归并：美股、ADR与海外行业消息；A50离岸价格与境内外分歧。 |
| c | DIM-MACRO-LIQ | 宏观利率、国债期货与汇率日内冲击 | DIM-RATES-LIQUIDITY；DIM-FX | 并入 DIM-RATES-LIQUIDITY；并入 DIM-FX | 组合项按观测对象拆分归并：利率曲线、资金面与国债期货；人民币汇率、中间价与外币敞口。 |
| c | DIM-MKT-CROWD | 市场宽度、风格暴露切换与量化交易拥挤度 | DIM-ALGO-CROWDING；DIM-MARKET-BREADTH；DIM-STYLE-STATE；DIM-MKT-CROWD | 并入 DIM-ALGO-CROWDING；并入 DIM-MARKET-BREADTH；并入 DIM-STYLE-STATE；新建 DIM-MKT-CROWD | 组合项按观测对象拆分归并：算法交易同步、共同撤退与拥挤代理；市场宽度、涨跌停扩散与板块分化；市值、价值、成长、动量等风格状态；市场拥挤下的信号近期有效性反馈。 同步订单、宽度、风格分别并入已有类别；已实现历史信号表现另保留原 ID，不计算，不当作入库门槛。 |

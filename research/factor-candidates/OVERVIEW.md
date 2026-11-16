# 因子候选总览

由 `scripts/render_factor_candidates.py` 生成，不手改。

## 维度

| ID | 名称 | 数据领域 | 涉及的问题 | 优先级 | 状态 |
| --- | --- | --- | --- | --- | --- |
| DIM-A50-OFFSHORE | A50离岸价格与境内外分歧 | futures、index、other、us | Q1、Q3、Q4、B | P2 | idea |
| DIM-AH-RELATIVE | AH相对价格与公司信息确认 | hk、macro、stock_daily、stock_l2 | Q3、Q4、B | P1 | idea |
| DIM-ALGO-CROWDING | 算法交易同步、共同撤退与拥挤代理 | flows、index、other、stock_daily、stock_l2 | Q1、Q2、Q3、Q4、B | P0 | idea |
| DIM-ANALYST | 分析师覆盖、分歧与近期观点修正 | events、fundamentals | Q1、Q3、B | P2 | idea |
| DIM-AUCTION-CANCEL | 09:20前撤单与竞价承诺程度 | auction、stock_l2 | Q1、Q2、Q3、Q4 | P1 | idea |
| DIM-AUCTION-CARRY | 竞价需求向连续交易的承接 | auction、stock_l2 | Q1、Q2、Q3 | P1 | idea |
| DIM-AUCTION-DEMAND | 竞价匹配量、未匹配量与方向 | auction、stock_l2 | Q1、Q2、Q3、Q4 | P0 | idea |
| DIM-AUCTION-PRICE | 集合竞价价格路径与最终定价 | auction、stock_daily、stock_l2 | Q1、Q2、Q3、Q4 | P0 | idea |
| DIM-BUYBACK | 回购、增持与价格敏感买入任务 | events、flows | Q1、Q2、Q3 | P2 | idea |
| DIM-CANCEL-SUPPLY | 对手方撤退、重挂与挂单承诺 | stock_l2 | Q2、Q3、Q4 | P1 | idea |
| DIM-CB-CONVERSION | 转股溢价、股性与转债条款状态 | cb、events、stock_l2 | Q2、Q3、Q4、B | P1 | idea |
| DIM-CB-LEAD | 转债相对正股的价格与订单流 | cb、stock_l2 | Q2、Q3、Q4、B | P1 | idea |
| DIM-COMMODITY-LINK | 商品夜盘与行业利润冲击 | futures、macro、other、us | Q3、Q4、B | P2 | idea |
| DIM-CONNECT-FLOW | 互联互通参与、北向持有与跨境资金约束 | events、flows、hk、stock_daily | Q1、Q3、Q4、B | P2 | idea |
| DIM-CORP-ACTIONS | 分红送转、配股、除权及到账状态 | events、fundamentals、stock_daily | Q1、Q2、Q3、Q4、B | P1 | idea |
| DIM-CROSS-CLOCK | 跨市场交易时钟、假日与报价新鲜度 | futures、hk、index、other、us | Q4 | P1 | idea |
| DIM-EARNINGS-NEWS | 财报、预告、快报及公告前预期 | events、fundamentals | Q1、Q3、B | P1 | idea |
| DIM-ECONOMIC-NETWORK | 供应链、客户及主题关联的信息传播 | events、fundamentals、other | B | P2 | idea |
| DIM-ETF-BASKET | PCF现金替代与篮子可交易性 | etf、events、stock_l2 | Q1、Q2、Q3 | P1 | idea |
| DIM-ETF-CREATION | ETF申赎、份额变化与待执行篮子线索 | etf、events、flows、stock_l2 | Q1、Q2、Q3、Q4、B | P1 | idea |
| DIM-ETF-ORDERFLOW | ETF自身逐笔压力与同向股票篮子交易 | etf、stock_l2 | Q1、Q2、Q3、Q4、B | P0 | idea |
| DIM-ETF-OWNERSHIP | ETF持有暴露与共同篮子网络 | etf、flows、stock_daily、stock_l2 | Q1、Q2、Q3、Q4、B | P1 | idea |
| DIM-ETF-PREMIUM | ETF实时折溢价与篮子相对定价 | etf、index、stock_l2 | Q1、Q2、Q3、Q4、B | P1 | idea |
| DIM-EVENT-CLOCK | 公告时点、信息年龄与第一可交易窗口 | events、fundamentals | Q1、Q3、Q4、B | P0 | idea |
| DIM-EXEC-CROSSDAY | 前几日同向执行与持续交易 | flows、stock_daily、stock_l2 | Q1、Q2、Q3 | P0 | idea |
| DIM-EXEC-PROGRESS | 执行进度与正常成交容量 | stock_daily、stock_l2 | Q1、Q2 | P0 | idea |
| DIM-EXEC-SCHEDULE | 执行目标、历史时段习惯与截止日历 | events、other、stock_daily、stock_l2 | Q1、Q4 | P1 | idea |
| DIM-FLOAT-CAPACITY | 流通规模、可交易供给与价格离散度 | fundamentals、stock_daily、stock_l2 | Q2 | P1 | idea |
| DIM-FLOAT-SUPPLY | 解禁、减持、发行与新增可交易供给 | events、fundamentals、stock_daily | Q1、Q2、Q3、Q4 | P1 | idea |
| DIM-FLOWS-HISTORY | 历史主动资金流与开盘方向一致性 | flows、stock_l2 | Q1、Q3、Q4 | P1 | idea |
| DIM-FUND-REDEMPTION | 非ETF基金申赎与被迫调仓压力 | events、flows、fundamentals | Q1、Q3、Q4 | P2 | idea |
| DIM-FUT-BASIS | 期现关系 | futures、index | Q1、Q2、Q3、Q4、B | P0 | idea |
| DIM-FUT-LEAD | 期现同步方向与领先滞后状态 | futures、index、stock_l2 | Q1、Q3、Q4、B | P1 | idea |
| DIM-FUT-TERM | 期货期限结构、到期与移仓状态 | events、futures、index | Q1、Q3、Q4 | P1 | idea |
| DIM-FX | 人民币汇率、中间价与外币敞口 | futures、hk、macro | Q1、Q3、Q4、B | P2 | idea |
| DIM-HIST-TRDSIZE | 历史收盘集合竞价异动 | stock_daily、stock_l2 | Q1、Q2、Q3 | P1 | idea |
| DIM-HK-SESSION | 港股在A股闭市后的增量时段与当日开盘 | events、hk、index、stock_daily | Q3、Q4、B | P1 | idea |
| DIM-INDEX-REBAL | 指数调样、权重调整及生效窗口 | etf、events、flows、fundamentals、index、stock_daily | Q1、Q2、Q3、Q4 | P1 | idea |
| DIM-INDUSTRY-FLOW | 同行业、同板块价格与订单共振 | etf、index、other、stock_daily、stock_l2 | Q1、Q2、Q3、Q4、B | P0 | idea |
| DIM-LEADER-OPEN | 事前定义龙头的开盘与信息传播 | events、index、stock_daily、stock_l2 | Q1、Q2、Q3、Q4、B | P1 | idea |
| DIM-LHB | 龙虎榜、机构席位与异常交易背景 | events、flows | Q1、Q3、Q4、B | P1 | idea |
| DIM-LIQUIDITY-COMMON | 市场和行业流动性的共同变化 | etf、index、stock_l2 | Q2、Q4 | P1 | idea |
| DIM-LOB-DEPTH | 价差与双侧可成交深度 | fundamentals、stock_daily、stock_l2 | Q2、Q4 | P1 | idea |
| DIM-LOB-FLOW | 全市场参与者的主动流与盘口供需失衡 | flows、stock_l2 | Q1、Q2、Q3、Q4 | P1 | idea |
| DIM-LOB-RESILIENCE | 盘口韧性、补单速度与潜在承接 | stock_l2 | Q2、Q3、Q4 | P1 | idea |
| DIM-LOB-SHAPE | 多档盘口形状、价格空档与挂单集中 | stock_l2 | Q2、Q4 | P1 | idea |
| DIM-MACRO-RELEASE | 宏观/政策发布、预期差与事件日历 | events、macro | Q3、Q4、B | P2 | idea |
| DIM-MARGIN-SHORT | 融资杠杆、融券可得性与卖空约束 | events、flows、stock_daily | Q1、Q2、Q3、Q4、B | P1 | idea |
| DIM-MARKET-BREADTH | 市场宽度、涨跌停扩散与板块分化 | index、other、stock_daily、stock_l2 | Q2、Q3、Q4、B | P1 | idea |
| DIM-MARKET-OPEN | 大盘开盘、共同方向与开盘吸收 | futures、index、stock_daily、stock_l2 | Q1、Q3、Q4、B | P0 | idea |
| DIM-MKT-CROWD | 市场拥挤下的信号近期有效性反馈 | index、other、stock_daily、stock_l2 | Q2、Q4、B | P1 | parked |
| DIM-NEWS-ATTENTION | 非财报新闻、注意力与情绪传播 | events、fundamentals、other | Q1、Q3、Q4、B | P2 | idea |
| DIM-OPTION-HEDGING | 期权到期与潜在对冲再平衡 | etf、events、futures、options | Q1、Q3、Q4、B | P2 | idea |
| DIM-OPTION-IV | ETF期权隐含波动率与期限状态 | etf、index、options | Q2、Q3、Q4、B | P1 | idea |
| DIM-OPTION-SKEW | 期权偏度与不对称保险需求 | etf、index、options | Q3、Q4、B | P1 | idea |
| DIM-ORDER-SIZE | 大单、小单与原始委托规模结构 | flows、stock_l2 | Q1、Q2、Q3、Q4 | P1 | idea |
| DIM-OVERNIGHT-GAP | 隔夜跳空与开盘后的吸收路径 | auction、events、index、stock_daily、stock_l2 | Q1、Q2、Q3、Q4、B | P0 | idea |
| DIM-OWNERSHIP | 持有人集中与机构共同持有 | flows、fundamentals | Q1、Q2、Q3 | P1 | idea |
| DIM-PLEDGE-PRESSURE | 质押、信用事件与非两融强制卖出线索 | events、flows、fundamentals | Q1、Q2、Q4 | P2 | idea |
| DIM-PREV-ACTIVITY | 历史换手、成交额与成交笔数结构 | fundamentals、stock_daily、stock_l2 | Q1、Q2、Q3、Q4 | P0 | idea |
| DIM-PREV-RETURNS | 前一日及前几日收益路径 | stock_daily、stock_l2 | Q1、Q2、Q3、Q4 | P0 | idea |
| DIM-PRICE-ANCHORS | 历史成交密集区、成本位置与价格锚 | stock_daily、stock_l2 | Q2、B | P2 | idea |
| DIM-PRICE-LIMIT | 涨跌停距离、封板历史与供需截断 | auction、events、stock_daily、stock_l2 | Q1、Q2、Q4、B | P1 | idea |
| DIM-PRICE-RESPONSE | 已发生订单流的价格响应与吸收 | index、stock_l2 | Q2、Q3 | P0 | idea |
| DIM-RATES-LIQUIDITY | 利率曲线、资金面与国债期货 | futures、macro | Q1、Q2、Q3、Q4、B | P2 | idea |
| DIM-STYLE-STATE | 市值、价值、成长、动量等风格状态 | fundamentals、index、other、stock_daily、stock_l2 | Q1、Q2、Q3、Q4、B | P1 | idea |
| DIM-TPLUSONE-INVENTORY | T+1下的可卖库存与隔日释放压力 | auction、flows、index、stock_daily、stock_l2 | Q1、Q2、Q3、Q4、B | P1 | idea |
| DIM-TRADING-REGIME | 板块、ST、上市年龄、停复牌与规则版本 | events、other、stock_daily、stock_l2 | Q1、Q2、Q3、Q4、B | P1 | idea |
| DIM-TRADING-TEMPO | 成交到达节奏、交易密集度与价格发现速度 | stock_l2 | Q1、Q3、Q4 | P1 | idea |
| DIM-US-OVERNIGHT | 美股、ADR与海外行业消息 | events、futures、other、us | Q1、Q3、Q4、B | P2 | idea |
| DIM-VALUATION-QUALITY | 估值、质量、财务困境与慢状态 | fundamentals、other、stock_daily | Q2、Q3、Q4、B | P2 | idea |
| DIM-VOLATILITY-STATE | 历史与开盘波动、跳跃及不确定性 | stock_daily、stock_l2 | Q1、Q2、Q3、Q4 | P0 | idea |

## 覆盖矩阵

按族的 A 问题或 B 路线计数，包含所有状态；参照族另列。`—` 表示 0 个族。

| 维度 | Q1 | Q2 | Q3 | Q4 | B |
| --- | --- | --- | --- | --- | --- |
| DIM-A50-OFFSHORE | — | — | — | — | — |
| DIM-AH-RELATIVE | — | — | — | — | — |
| DIM-ALGO-CROWDING | 1 | 1 | — | 3 | — |
| DIM-ANALYST | — | — | — | — | — |
| DIM-AUCTION-CANCEL | — | — | — | — | — |
| DIM-AUCTION-CARRY | 1 | — | 1 | — | — |
| DIM-AUCTION-DEMAND | 2 | 2 | 1 | — | — |
| DIM-AUCTION-PRICE | — | — | 2 | 2 | — |
| DIM-BUYBACK | — | — | — | — | — |
| DIM-CANCEL-SUPPLY | — | 2 | 1 | — | — |
| DIM-CB-CONVERSION | — | — | — | — | — |
| DIM-CB-LEAD | — | — | — | — | — |
| DIM-COMMODITY-LINK | — | — | — | — | — |
| DIM-CONNECT-FLOW | — | — | — | — | — |
| DIM-CORP-ACTIONS | — | — | — | — | — |
| DIM-CROSS-CLOCK | — | — | — | — | — |
| DIM-EARNINGS-NEWS | — | — | 1 | — | — |
| DIM-ECONOMIC-NETWORK | — | — | — | — | — |
| DIM-ETF-BASKET | — | — | — | — | — |
| DIM-ETF-CREATION | — | — | — | — | — |
| DIM-ETF-ORDERFLOW | 1 | 1 | 2 | 1 | 1 |
| DIM-ETF-OWNERSHIP | — | — | — | — | — |
| DIM-ETF-PREMIUM | — | — | — | — | — |
| DIM-EVENT-CLOCK | 1 | — | 2 | 1 | — |
| DIM-EXEC-CROSSDAY | 1 | — | 2 | — | — |
| DIM-EXEC-PROGRESS | 2 | 1 | — | — | — |
| DIM-EXEC-SCHEDULE | — | — | — | — | — |
| DIM-FLOAT-CAPACITY | — | 2 | — | 2 | — |
| DIM-FLOAT-SUPPLY | — | — | — | — | — |
| DIM-FLOWS-HISTORY | — | — | — | — | — |
| DIM-FUND-REDEMPTION | — | — | — | — | — |
| DIM-FUT-BASIS | — | — | — | 1 | — |
| DIM-FUT-LEAD | — | — | 1 | 1 | 1 |
| DIM-FUT-TERM | 2 | — | 3 | 3 | — |
| DIM-FX | — | — | — | — | — |
| DIM-HIST-TRDSIZE | 1 | 1 | 2 | 1 | — |
| DIM-HK-SESSION | — | — | — | — | — |
| DIM-INDEX-REBAL | — | — | — | — | — |
| DIM-INDUSTRY-FLOW | 1 | — | 1 | 1 | 1 |
| DIM-LEADER-OPEN | — | — | — | — | — |
| DIM-LHB | — | — | — | — | — |
| DIM-LIQUIDITY-COMMON | — | 2 | — | 2 | — |
| DIM-LOB-DEPTH | — | — | — | — | — |
| DIM-LOB-FLOW | 1 | — | 1 | — | 1 |
| DIM-LOB-RESILIENCE | — | 1 | — | — | — |
| DIM-LOB-SHAPE | — | 1 | — | — | — |
| DIM-MACRO-RELEASE | — | — | — | — | — |
| DIM-MARGIN-SHORT | — | — | — | — | — |
| DIM-MARKET-BREADTH | — | 1 | 1 | 3 | — |
| DIM-MARKET-OPEN | — | — | 1 | 1 | 1 |
| DIM-MKT-CROWD | — | — | — | — | — |
| DIM-NEWS-ATTENTION | — | — | — | — | — |
| DIM-OPTION-HEDGING | — | — | — | — | — |
| DIM-OPTION-IV | — | — | — | — | — |
| DIM-OPTION-SKEW | — | — | — | — | — |
| DIM-ORDER-SIZE | — | — | — | — | — |
| DIM-OVERNIGHT-GAP | — | 1 | 2 | 1 | — |
| DIM-OWNERSHIP | — | — | — | 1 | — |
| DIM-PLEDGE-PRESSURE | — | — | — | — | — |
| DIM-PREV-ACTIVITY | — | 1 | 1 | 1 | 1 |
| DIM-PREV-RETURNS | 1 | — | 1 | 1 | 1 |
| DIM-PRICE-ANCHORS | — | — | — | — | — |
| DIM-PRICE-LIMIT | 1 | 2 | 1 | 2 | — |
| DIM-PRICE-RESPONSE | — | 4 | 2 | — | — |
| DIM-RATES-LIQUIDITY | — | — | — | — | — |
| DIM-STYLE-STATE | — | — | 1 | 2 | — |
| DIM-TPLUSONE-INVENTORY | — | 1 | — | 1 | — |
| DIM-TRADING-REGIME | — | — | 2 | 3 | — |
| DIM-TRADING-TEMPO | — | 1 | — | 1 | — |
| DIM-US-OVERNIGHT | — | — | — | — | — |
| DIM-VALUATION-QUALITY | — | — | — | — | — |
| DIM-VOLATILITY-STATE | — | 1 | — | 1 | — |

## 族列表

### DIM-A50-OFFSHORE · A50离岸价格与境内外分歧

暂无候选族。

### DIM-AH-RELATIVE · AH相对价格与公司信息确认

暂无候选族。

### DIM-ALGO-CROWDING · 算法交易同步、共同撤退与拥挤代理

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-CROWD-COMMONFLOW-001 | 全市场共同算法主动方向 | A | computed | predictor | market | C3 |
| FAM-CROWD-SYNC-001 | 全市场算法流同向同步度 | A | computed | conditioner | market | C3 |
| FAM-CROWD-WITHDRAWAL-001 | 全市场算法报价撤退广度 | A | computed | conditioner | market | C0 |

### DIM-ANALYST · 分析师覆盖、分歧与近期观点修正

暂无候选族。

### DIM-AUCTION-CANCEL · 09:20前撤单与竞价承诺程度

暂无候选族。

### DIM-AUCTION-CARRY · 竞价需求向连续交易的承接

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-AUCCARRY-SILENT-001 | 9:25–9:30 新增委托（与交易规则不符，已否决） | A | rejected | predictor | stock | C3 |

### DIM-AUCTION-DEMAND · 竞价匹配量、未匹配量与方向

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-AUCTION-IMBALANCE-001 | 开盘集合竞价最后一张快照的虚拟未匹配量 | A | computed | predictor | stock | C2 |
| FAM-AUCTION-WITHDRAWAL-001 | 开盘集合竞价未成交申报在连续竞价中的撤单 | A | reviewed | predictor | stock | C3 |

### DIM-AUCTION-PRICE · 集合竞价价格路径与最终定价

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-AUCTION-INSTABILITY-001 | 开盘集合竞价虚拟参考价格的反复 | A | computed | conditioner | stock | C2 |
| FAM-AUCTION-REVISION-001 | 9:20–9:25 开盘集合竞价虚拟参考价格的变化 | A | computed | predictor | stock | C2 |

### DIM-BUYBACK · 回购、增持与价格敏感买入任务

暂无候选族。

### DIM-CANCEL-SUPPLY · 对手方撤退、重挂与挂单承诺

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-QUEUE-AGE-001 | 当前队列的年龄构成 | A | specified | conditioner | stock | C3 |
| FAM-QUEUE-EXIT-001 | 单位在险挂单量的成交退出与撤单退出 | A | specified | conditioner | stock | C3 |

### DIM-CB-CONVERSION · 转股溢价、股性与转债条款状态

暂无候选族。

### DIM-CB-LEAD · 转债相对正股的价格与订单流

暂无候选族。

### DIM-COMMODITY-LINK · 商品夜盘与行业利润冲击

暂无候选族。

### DIM-CONNECT-FLOW · 互联互通参与、北向持有与跨境资金约束

暂无候选族。

### DIM-CORP-ACTIONS · 分红送转、配股、除权及到账状态

暂无候选族。

### DIM-CROSS-CLOCK · 跨市场交易时钟、假日与报价新鲜度

暂无候选族。

### DIM-EARNINGS-NEWS · 财报、预告、快报及公告前预期

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-EARNINGS-SURPRISE-001 | 已披露盈利内容的方向与幅度 | A | idea | conditioner | stock | C0 |

### DIM-ECONOMIC-NETWORK · 供应链、客户及主题关联的信息传播

暂无候选族。

### DIM-ETF-BASKET · PCF现金替代与篮子可交易性

暂无候选族。

### DIM-ETF-CREATION · ETF申赎、份额变化与待执行篮子线索

暂无候选族。

### DIM-ETF-ORDERFLOW · ETF自身逐笔压力与同向股票篮子交易

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-ETF-ARB-002 | ETF 折溢价隐含套利股票腿 | A | parked | conditioner | stock | C2 |
| FAM-ETF-LEAD-001 | ETF先行价格变化与股票篮子滞后 | B | computed | predictor | stock | C1 |
| FAM-ETF-PRESSURE-001 | 映射至个股的ETF主动成交压力 | A | computed | predictor | stock | C2 |

### DIM-ETF-OWNERSHIP · ETF持有暴露与共同篮子网络

暂无候选族。

### DIM-ETF-PREMIUM · ETF实时折溢价与篮子相对定价

暂无候选族。

### DIM-EVENT-CLOCK · 公告时点、信息年龄与第一可交易窗口

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-EVENT-AGE-001 | 新公告已经历的交易日数 | A | computed | conditioner | stock | C0 |
| FAM-EVENT-CONGESTION-001 | 同批财报的信息处理拥挤 | A | computed | conditioner | market | C0 |

### DIM-EXEC-CROSSDAY · 前几日同向执行与持续交易

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-EXEC-CROSSDAY-001 | 跨日算法方向持续性 | A | computed | predictor | stock | C0 |
| FAM-XDAY-RETENTION-002 | 历史同向算法流的价格留存率 | A | reviewed | conditioner | stock | C1 |

### DIM-EXEC-PROGRESS · 执行进度与正常成交容量

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-EXEC-LOAD-001 | 识别加权主动成交的容量负载 | A | reviewed | predictor | stock | C3 |
| FAM-EXEC-PACE-001 | 相对成交量时钟的执行加速 | A | reviewed | predictor | stock | C3 |

### DIM-EXEC-SCHEDULE · 执行目标、历史时段习惯与截止日历

暂无候选族。

### DIM-FLOAT-CAPACITY · 流通规模、可交易供给与价格离散度

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-FLOAT-SUPPLY-001 | 已知流通供给规模 | A | computed | control | stock | C0 |
| FAM-TICK-DISCRETENESS-001 | 相对最小报价单位 | A | computed | control | stock | C0 |

### DIM-FLOAT-SUPPLY · 解禁、减持、发行与新增可交易供给

暂无候选族。

### DIM-FLOWS-HISTORY · 历史主动资金流与开盘方向一致性

暂无候选族。

### DIM-FUND-REDEMPTION · 非ETF基金申赎与被迫调仓压力

暂无候选族。

### DIM-FUT-BASIS · 期现关系

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-BASIS-IM-001 | 中证 1000 期指年化基差 | A | computed | conditioner | market | C1 |

### DIM-FUT-LEAD · 期现同步方向与领先滞后状态

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-BASIS-LEAD-002 | 期指相对现货的开盘领先压力 | B | computed | predictor | market | C1 |
| FAM-FUTLEAD-DOMINANCE-001 | 历史期指价格发现主导度 | A | computed | conditioner | market | C1 |

### DIM-FUT-TERM · 期货期限结构、到期与移仓状态

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-FUT-CURVESTATE-001 | 前日近远月收盘价格结构 | A | computed | conditioner | market | C0 |
| FAM-FUT-EXPIRYCLOCK-001 | 期指到期任务时钟 | A | computed | conditioner | market | C0 |
| FAM-FUT-OIMIGRATION-001 | 实际合约持仓迁移代理 | A | computed | conditioner | market | C0 |

### DIM-FX · 人民币汇率、中间价与外币敞口

暂无候选族。

### DIM-HIST-TRDSIZE · 历史收盘集合竞价异动

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-CLOSE-CONCENTRATION-001 | 收盘集合竞价成交额占全天成交额的比例 | A | computed | control | stock | C1 |
| FAM-CLOSEAUC-RESID-002 | 前日收盘集合竞价撮合后的未成交申报 | A | computed | predictor | stock | C2 |

### DIM-HK-SESSION · 港股在A股闭市后的增量时段与当日开盘

暂无候选族。

### DIM-INDEX-REBAL · 指数调样、权重调整及生效窗口

暂无候选族。

### DIM-INDUSTRY-FLOW · 同行业、同板块价格与订单共振

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-INDUSTRY-ALGOFLOW-001 | 同业共同算法主动流 | A | computed | predictor | stock | C3 |
| FAM-INDUSTRY-LEADLAG-001 | 高流动性同业先动与个股未吸收差额 | B | reviewed | predictor | stock | C2 |

### DIM-LEADER-OPEN · 事前定义龙头的开盘与信息传播

暂无候选族。

### DIM-LHB · 龙虎榜、机构席位与异常交易背景

暂无候选族。

### DIM-LIQUIDITY-COMMON · 市场和行业流动性的共同变化

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-LIQCOMMON-INDUSTRY-002 | 行业特异共同流动性收缩 | A | computed | conditioner | industry | C2 |
| FAM-LIQUIDITY-COMMON-001 | 全市场共同可见流动性收缩 | A | computed | conditioner | market | C2 |

### DIM-LOB-DEPTH · 价差与双侧可成交深度

暂无候选族。

### DIM-LOB-FLOW · 全市场参与者的主动流与盘口供需失衡

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-FLOW-INNOVATION-001 | 可预测成交流之外的方向创新 | A | specified | conditioner | stock | C2 |
| FAM-LOB-DEEPFLOW-001 | 逐档净流相对 L1 的增量 | B | specified | predictor | stock | C2 |

### DIM-LOB-RESILIENCE · 盘口韧性、补单速度与潜在承接

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-REFILL-COHORT-001 | 补单批次的保留与实际承接 | A | specified | conditioner | stock | C3 |

### DIM-LOB-SHAPE · 多档盘口形状、价格空档与挂单集中

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-LOB-GAPCOST-001 | 十档中的条件成交成本弯曲程度 | A | specified | conditioner | stock | C2 |

### DIM-MACRO-RELEASE · 宏观/政策发布、预期差与事件日历

暂无候选族。

### DIM-MARGIN-SHORT · 融资杠杆、融券可得性与卖空约束

暂无候选族。

### DIM-MARKET-BREADTH · 市场宽度、涨跌停扩散与板块分化

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-BREADTH-CONSTRAINT-001 | 市场价格下限阻塞的扩散 | A | computed | conditioner | market | C2 |
| FAM-BREADTH-ONESIDED-001 | 全市场单边价格扩散度 | A | computed | conditioner | market | C1 |
| FAM-BREADTH-SECTOR-001 | 行业间开盘重估分化 | A | computed | conditioner | market | C1 |

### DIM-MARKET-OPEN · 大盘开盘、共同方向与开盘吸收

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-MARKET-ABSORB-001 | 开盘后共同价格压力的释放方向 | B | computed | predictor | market | C1 |
| FAM-MARKET-GAP-001 | 市场隔夜共同重估方向 | A | computed | control | market | C0 |

### DIM-MKT-CROWD · 市场拥挤下的信号近期有效性反馈

暂无候选族。

### DIM-NEWS-ATTENTION · 非财报新闻、注意力与情绪传播

暂无候选族。

### DIM-OPTION-HEDGING · 期权到期与潜在对冲再平衡

暂无候选族。

### DIM-OPTION-IV · ETF期权隐含波动率与期限状态

暂无候选族。

### DIM-OPTION-SKEW · 期权偏度与不对称保险需求

暂无候选族。

### DIM-ORDER-SIZE · 大单、小单与原始委托规模结构

暂无候选族。

### DIM-OVERNIGHT-GAP · 隔夜跳空与开盘后的吸收路径

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-GAP-REJECTION-001 | 开盘对隔夜定价的否决 | A | computed | predictor | stock | C2 |
| FAM-GAP-STATE-001 | 机械调整后的个股隔夜重估 | A | computed | control | stock | C0 |

### DIM-OWNERSHIP · 持有人集中与机构共同持有

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-OWNERSHIP-FRAGILITY-001 | 持有结构对应的共同流动性压力 | A | idea | conditioner | stock | C0 |

### DIM-PLEDGE-PRESSURE · 质押、信用事件与非两融强制卖出线索

暂无候选族。

### DIM-PREV-ACTIVITY · 历史换手、成交额与成交笔数结构

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-ACTIVITY-ATTENTION-001 | 前日异常换手的注意力延续 | B | computed | predictor | stock | C0 |
| FAM-ACTIVITY-CAPACITY-001 | 历史正常成交容量 | A | computed | conditioner | stock | C0 |
| FAM-ACTIVITY-GRAIN-001 | 历史成交粒度控制 | A | computed | control | stock | C0 |

### DIM-PREV-RETURNS · 前一日及前几日收益路径

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-PREV-CLOSE-001 | 前日收盘价相对连续竞价最后成交价的偏移 | B | computed | predictor | stock | C1 |
| FAM-PREV-PATH-001 | 历史收益与趋势暴露 | A | computed | control | stock | C0 |

### DIM-PRICE-ANCHORS · 历史成交密集区、成本位置与价格锚

暂无候选族。

### DIM-PRICE-LIMIT · 涨跌停距离、封板历史与供需截断

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-LIMIT-CAGE-003 | 有效申报价格范围边界上的申报集中 | A | idea | conditioner | stock | C3 |
| FAM-PREV-LIMIT-001 | 前日收盘价格约束方向 | A | computed | predictor | stock | C0 |
| FAM-VOL-LIMITROOM-001 | 价格限制下的剩余移动空间 | A | computed | conditioner | stock | C2 |

### DIM-PRICE-RESPONSE · 已发生订单流的价格响应与吸收

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-EVENT-SEQUENCE-001 | 撤单先行还是成交先行 | A | specified | conditioner | stock | C3 |
| FAM-RESPONSE-REFILL-001 | 对侧净补单对已发生冲击的吸收 | A | reviewed | conditioner | stock | C3 |
| FAM-RESPONSE-RETENTION-001 | 已完成订单流冲击的价格保留 | A | reviewed | conditioner | stock | C3 |
| FAM-RESPONSE-SLOPE-001 | 单位算法主动流的已发生价格响应 | A | reviewed | conditioner | stock | C3 |

### DIM-RATES-LIQUIDITY · 利率曲线、资金面与国债期货

暂无候选族。

### DIM-STYLE-STATE · 市值、价值、成长、动量等风格状态

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-STYLE-EXPOSURE-001 | 事前风险模型风格暴露 | A | idea | control | stock | C0 |
| FAM-STYLE-ROTATION-001 | 事前风格篮子的开盘相对重估 | A | computed | conditioner | market | C1 |

### DIM-TPLUSONE-INVENTORY · T+1下的可卖库存与隔日释放压力

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-TPLUSONE-GAINMASS-001 | 昨日成交成本的获利兑现压力代理 | A | computed | predictor | stock | C1 |

### DIM-TRADING-REGIME · 板块、ST、上市年龄、停复牌与规则版本

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-REGIME-LISTINGAGE-001 | 上市阶段与可用交易历史 | A | computed | control | stock | C0 |
| FAM-REGIME-REOPEN-001 | 停牌后价格发现重启状态 | A | computed | control | stock | C0 |
| FAM-REGIME-RULESET-001 | 交易规则类别与生效版本 | A | computed | control | stock | C0 |

### DIM-TRADING-TEMPO · 成交到达节奏、交易密集度与价格发现速度

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-EVENT-SURPRISE-001 | 盘口状态条件下的新增与撤单意外 | A | specified | conditioner | stock | C3 |

### DIM-US-OVERNIGHT · 美股、ADR与海外行业消息

暂无候选族。

### DIM-VALUATION-QUALITY · 估值、质量、财务困境与慢状态

暂无候选族。

### DIM-VOLATILITY-STATE · 历史与开盘波动、跳跃及不确定性

| ID | 名称 | 路线 | 状态 | 作用 | 作用层级 | 成本档 |
| --- | --- | --- | --- | --- | --- | --- |
| FAM-VOL-STATE-001 | 常态波动尺度与开盘波动偏离 | A | computed | conditioner | stock | C2 |

## 参照族

| ID | 名称 | 市场 | 状态 | 列数 | 权威清单 |
| --- | --- | --- | --- | --- | --- |
| FAM-REF-SSE-CANCEL-BUY-001 | 沪市 cancel-phase 买侧 | sse | in_model | 24 | 因子/algobench/configs/sse_public_340_scope_v3.json#columns (source=cancel_buy); content_sha256=4137a50de897f42939892ad814bd4417e8791823d0fea34eb19db5f1221a6666 |
| FAM-REF-SSE-CANCEL-SELL-001 | 沪市 cancel-phase 卖侧 | sse | in_model | 24 | 因子/algobench/configs/sse_public_340_scope_v3.json#columns (source=cancel_sell); content_sha256=4137a50de897f42939892ad814bd4417e8791823d0fea34eb19db5f1221a6666 |
| FAM-REF-SSE-DEPTH-001 | 沪市 depth-match | sse | in_model | 20 | 因子/algobench/configs/sse_public_340_scope_v3.json#columns (source=depth); content_sha256=4137a50de897f42939892ad814bd4417e8791823d0fea34eb19db5f1221a6666 |
| FAM-REF-SSE-OLD-001 | 沪市 旧因子库 | sse | in_model | 272 | 因子/algobench/configs/sse_public_340_scope_v3.json#columns (source=old); content_sha256=4137a50de897f42939892ad814bd4417e8791823d0fea34eb19db5f1221a6666 |
| FAM-REF-SZSE-CANCEL-BUY-001 | 深市 cancel-phase 买侧 | szse | in_model | 24 | 因子/algobench/configs/open5m_corrected_344_scope_v3.json#features[source=cancel_buy].model_column; content_sha256=6614fc78927452ea9f45ab6fc7d15f7d9515cef41270a5ab6db3d1d8f9a7b784 |
| FAM-REF-SZSE-CANCEL-SELL-001 | 深市 cancel-phase 卖侧 | szse | in_model | 24 | 因子/algobench/configs/open5m_corrected_344_scope_v3.json#features[source=cancel_sell].model_column; content_sha256=6614fc78927452ea9f45ab6fc7d15f7d9515cef41270a5ab6db3d1d8f9a7b784 |
| FAM-REF-SZSE-DEPTH-001 | 深市 depth-match | szse | in_model | 24 | 因子/algobench/configs/open5m_corrected_344_scope_v3.json#features[source=depth].model_column; content_sha256=6614fc78927452ea9f45ab6fc7d15f7d9515cef41270a5ab6db3d1d8f9a7b784 |
| FAM-REF-SZSE-OLD-001 | 深市 旧因子库 | szse | in_model | 272 | 因子/algobench/configs/open5m_corrected_344_scope_v3.json#features[source=old].model_column; content_sha256=6614fc78927452ea9f45ab6fc7d15f7d9515cef41270a5ab6db3d1d8f9a7b784 |

| 市场 | 参照列数合计 |
| --- | --- |
| sse | 340 |
| szse | 344 |

## 待审核

状态为 `specified` 且尚无 `pass` 记录的族。

| ID | 名称 | 维度 |
| --- | --- | --- |
| FAM-EVENT-SEQUENCE-001 | 撤单先行还是成交先行 | DIM-PRICE-RESPONSE |
| FAM-EVENT-SURPRISE-001 | 盘口状态条件下的新增与撤单意外 | DIM-TRADING-TEMPO |
| FAM-FLOW-INNOVATION-001 | 可预测成交流之外的方向创新 | DIM-LOB-FLOW |
| FAM-LOB-DEEPFLOW-001 | 逐档净流相对 L1 的增量 | DIM-LOB-FLOW |
| FAM-LOB-GAPCOST-001 | 十档中的条件成交成本弯曲程度 | DIM-LOB-SHAPE |
| FAM-QUEUE-AGE-001 | 当前队列的年龄构成 | DIM-CANCEL-SUPPLY |
| FAM-QUEUE-EXIT-001 | 单位在险挂单量的成交退出与撤单退出 | DIM-CANCEL-SUPPLY |
| FAM-REFILL-COHORT-001 | 补单批次的保留与实际承接 | DIM-LOB-RESILIENCE |

## 出处抽查

按维度 literature 和候选族 sources 的条目计数；同一出处在不同条目中分别计数。

| checked | 条数 |
| --- | --- |
| yes | 353 |
| failed | 6 |
| no | 367 |

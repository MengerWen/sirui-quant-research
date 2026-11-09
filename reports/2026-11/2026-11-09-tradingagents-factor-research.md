# TradingAgents 对思瑞因子研究的源码研判

2026-11-09。上游为 [TauricResearch/TradingAgents 的 main 快照][upstream]，完整 SHA 为 `9fa1196fffbcfd9de5146d2dd2869df84ab99838`。最新发布标签是 [v0.7.1][release]，标签对应 `c4544913a14ed3df5f1ed7b9e8483270ce20682a`。本文的源码判断以 main 快照为准，论文判断以 [arXiv v7][paper] 为准。项目合同依据为本地已提交的 D24 决定、计划及签收报告。本文给出源码证据、待验证的因子假设和实施顺序。

## 1. 结论和投入顺序

| 优先级 | 能得到什么 | 第一个交付 | 何时值得继续 |
| --- | --- | --- | --- |
| 1 | **把研究员分工用到已有 44 族和后续候选。** 数据、微观结构、反证、执行四个视角分别查证，最后合并可计算定义、失败条件和争议 | 从 G2、G3、G6 各抽代表族，做一份按证据定位的审阅包，对照现有单审流程 | 多视角确实发现新的时间、重复、机制或成交问题，且新增人工核查量可接受 |
| 1 | **把输入防泄漏做成可复用回归。** 模型请求时点由运行状态注入，供应商返回值再校验，历史缺口显式记录 | 在现有前缀、未来扰动和验签入口上补齐公告版本、跨时区、未最终落盘 bar、历史回填和同日截止的样例 | 同一张 09:35 输入快照在添加未来记录、修改后续修订版本后完全一致 |
| 1 | **生成直接可算的量价、订单流和成交约束对照。** 技术分析模块的交叉确认规则可以落为小组确定性公式，先测旧因子是否已覆盖 | 用已签收行情和订单簿挑 2–3 条最贴近 Q1–Q4 的公式，给出与 G1–G5 的逐列重叠和机制反证 | 有明确独立含义，通过 Development 去重，并在固定模型上贡献收益、风险或交易质量 |
| 2 | **从公告内容取得真正不同的信息。** 业绩预告修正、主营或一次性驱动、供给和执行任务是优先入口 | 先查历史正文版本和时点，再做人工标注的小样本抽取，之后按文档版本缓存 | 数据与可用时点可验证，正文在确定性字段之后仍提供增量 |
| 2 | **把选股变化、失败交易和跨源冲突写成证据报告。** 复用已存 OOF，无需先增加模型成员 | 每个周期出入选对照、原始证据、缺失、风险与解释，按日分层展示 | 解释能被数字和原始证据回查，能指向下一轮预注册问题 |
| 3 | **做外部信息和 LLM 分数的挑战者。** 海外、政策、舆情、预测市场、合成判断各自隔离 | 先有独立 PIT 数据和简明基线，再做极小规模回放、稳定性与成本核算 | 在新数据上出现稳定的独立贡献，且计算和到达延迟可满足使用条件 |

建议采用上游的分工、数据契约、反证和追溯方式，并把因子计算、签收与评价放在思瑞的现有链路。全套 TradingAgents 主要适合公开单股案例、研究流程对照和小样本挑战实验。它的评级是跨资料源的综合意见，拆开后才能识别增量来自哪类信息、哪项计算或哪道审核。

## 2. 上游实际解决的问题

### 2.1 入口、输入和输出

- Python 入口 `TradingAgentsGraph.propagate(symbol, date, …)` 和 CLI 分析一个标的。图先确定标的和市场语境，四个分析员各自取数，之后走多空研究、研究经理、交易员、激进/保守/中性风险辩论和组合经理。图内有并行、有界工具回合和共享状态。终点是报告与评级。 [图入口][graph] · [图连接][setup] · [状态][state]
- 行情、基本面、新闻和社媒视角可分别选择。组合经理可给五档评级、目标价和持有期。持仓文件用于说明当前头寸和现金等上下文，单次评级还会受当前持仓及过去决策经验影响。情绪分析员另有 0–10 分、档位和置信度字段，数值范围由模式校验，评分尺度和置信度的金融含义来自提示词。 [输出模式][schemas] · [持仓上下文][portfolio] · [情绪分析][sentiment]
- `run_backtest` 把标的与日期展开成独立单元，写专属记忆日志，按评级汇总方向命中与平均区域基准超额收益。默认持有期 5 个交易日，使用分析日之后的第一个收盘作为入场，适配当天收盘后仍可见的新闻。源码说明没有连续现金账本、订单规模及成交模型。网格的单元独立指没有组合仓位滚动，开启经验记忆时各次推理仍可能共享历史经验。 [回测代码][backtest] · [持有期与基准配置][config] · [README 回测和复现说明][reproduce]
- 核查快照、工具、新闻、财报和记忆层的时间过滤已经覆盖多类已知泄漏。上游所称 as-of 主要是分析**日期**，字段过滤、供应商档案可用性与模型知识边界还要单独核对。仓库 README 也明确说活跃新闻源会变化，同一个历史分析日重复调用未必读到同一份新闻。 [日期工具][date-window] · [历史修复记录][changelog] · [复现说明][reproduce]

### 2.2 论文、公开回测和思瑞评价的区别

论文 §5 的实验窗口为 2024-01-01 至 2024-03-29，主表有 AAPL、GOOGL、AMZN 三列。作者报告累计收益 23.21%–26.62%、Sharpe 5.60–8.21，比较买入持有、MACD、KDJ+RSI、ZMR 和 SMA。正文提到更广的美股数据范围，表中收益对应这三只股票。样本较短，基线、标的、回报口径与思瑞都不同。主表对比整套方法，不能从中分离出辩论、风控、记忆、新闻或某一因子的净贡献。仓库当前回测自己的入口、持有期和输出指标也与论文展示不同，应视为独立证据。 [论文实验][paper-experiment] · [论文主表][paper-results] · [公开回测代码][backtest]

逐项看公开实证，三个标的各有至少一个回撤更小的规则对照。AMZN 的表列回撤是 2.11%，和正文的 2% 上限说法有差异。AAPL 表列累计收益 26.62%、年化 30.50%，若直接用附录公式和约四分之一年推算，约为 157%。缺逐日序列和具体年化时基，本文保留作者表值。附录详例是 2024-11-19 AAPL，落在主实验期外。公开树未见用于重跑表 1 的完整同期输入快照、逐笔结算、模型配置与成本合同。论文的模型角色分配也和当前代码不同。文章报告的收益与回撤适合记录为外部研究证据。 [论文主表][paper-table] · [指标附录][paper-metrics] · [附录案例][paper-example] · [复现说明][reproduce]

| 核对项 | TradingAgents 的研究对象 | 思瑞的比较合同 |
| --- | --- | --- |
| 样本单位 | 单标的、分析日、评级 | 当日冻结股票池上的横截面特征和模型排序 |
| 时间与执行 | 分析日内新闻，后续收盘价结算，默认多日 | 北京时间 09:35 决策和入场，11:30、收盘两个窗口，对手价与可交易性合同 |
| 输出 | 五档评级、叙述、可选目标价和持有期 | 连续或冻结类别特征，固定 LightGBM 成员的 OOF 分数 |
| 评价 | 各档评级样本的区域基准超额方向及均值 | 绝对 L/A、日内 Rank IC、头部选股、风险、成本、容量及按日配对增量 |
| 对照 | 日频策略或评级本身 | `szse344-baseline-v1`、六组分别加入及联合加入，冻结标签、轮数、树、折和交易规则 |

D24 P0 在 165 个候选中签收并保留 143 列，G6 含两族三列，联合方案当时为 487 列。此为准备报告的快照，P1 输入以重新冻结的清单为准。P1 已另行获得授权，含完整基准复现、主量去重调整、种子噪声测量和调度决定。新增外部数据、特征和调仓规则分别预注册，独立于已冻结的七套方案。Development 425 日、OOF 308 日及历史 test 的角色见 D24；泛化评价使用之后未参与决策的数据。 [D24 决定][d24] · [D24 计划][d24-plan] · [P0 签收][d24-prep] · [交易与标签合同][d19]

已交付的深市种子噪声报告核对了 128,128 项逐日基准值，两个周期的 L5/A5 仅收盘 L5 接近从一种子到两种子的 `1/k` 方差缩减。后续特征比较宜对齐各实验臂的成员和种子，按真实配对差与 HAC 判断，不把种子外推或某个固定 bp 值当成统一门槛。 [种子噪声报告][seed-noise]

## 3. 数据层能复用到哪里

| 上游组件 | 源码行为 | 思瑞可借鉴或验证的内容 |
| --- | --- | --- |
| 标的、地域、别名与组合身份 | Yahoo 后缀归一，按标的确定类型、币种、市场和基准，避免模型凭字符串猜公司。支持沪市 `.SS`、深市 `.SZ` | 数据入口先绑定交易所、证券代码、有效期和币种，再与股票池及公告主体核对。港股、ADR、转债、ETF 映射单独版本化。旧名、同名、退市复用、代码跨所必须有用例。归一化与文件名安全各自测试。 [标的归一][symbols] · [图入口][graph] |
| 工具入口与路由 | 按工具或数据类别选择供应商，有显式优先链和异常类型。工具从状态取得 `trade_date` 并钳制模型请求 | 保留项目现有的查询网关、签收读取和数据权限。借用统一出入口的契约，将 `as_of` 升级为带时区、交易所与发布/到达时间的确定性上下文。替代源须经时钟、单位、复权和覆盖验收，面板存来源字段。 [工具][tools] · [路由][router] · [异常类型][vendor-errors] |
| Yahoo 和 Alpha Vantage 行情 | OHLCV、技术指标、日线缓存与新鲜度检查。验证快照集中给出实际使用的行情日、最后报价行、指标和近期收盘 | 优先从已签收的公司日线、米筐分钟或 L2 计算。精确价格、价差、距离、量、阈值在 Python 计算，报告引用统一快照。将日线完成态、分钟边界、停牌、复权生效与完整性检查一起做。 [行情指标][market] · [验证快照][snapshot] · [日线缓存][ohlcv] · [数据盘点][inventory] |
| SEC EDGAR、Yahoo 和 Alpha Vantage 基本面 | EDGAR 用提交时点处理已知的历史报表；Yahoo 无历史快照的概况会被拦截，报表与新闻接口各自有时点限制。美股披露接口与 A 股版本档案是两套数据 | 米筐 PIT、交易所或其他获准来源按披露、首次到达、报告期、修订链建表。TTM、同比、归母和扣非按当时可见值计算。财报列保留财务口径、原币、单位、财年及版本。同比基数异常和非标准报告期单列。 [基本面说明][filings] · [SEC 实现][sec] · [Yahoo 基本面][yf-fund] · [米筐 A 股接口][rq] |
| 公司新闻和全球新闻 | Yahoo 优先读近期 feed，空时可尝试相关标的搜索，查询相关性样本不能作完整覆盖。Alpha Vantage 有独立新闻通道，宏观关键词可配置 | 公司公告、专业新闻、行业政策用不同来源和覆盖合同。URL、版本哈希、原始发布和首次到达分开。转载按事件聚合，行业传播需事前关系图。热搜、检索排序、今日可见度均可能含后见信息。 [Yahoo 新闻][yf-news] · [Alpha Vantage 新闻][av-news] · [默认关键词与来源][config] |
| Reddit、StockTwits 和帖子筛选 | 社媒按时窗过滤；模型可做相关性与立场识别。当前来源和话题偏向其支持的市场，近期列表、内容删除及排序会改变可见样本 | 借用帖子归属、去广告、重复转发、引用与作者观点分离，以及按源报告覆盖的方式。A 股舆情优先做获准来源的前瞻归档。先测讨论量和分歧，再检验观点文本增量。 [Reddit][reddit] · [StockTwits][stocktwits] · [帖子筛选][screen] |
| FRED 及宏观新闻 | FRED 请求固定 vintage，避免今天修订的历史观测穿越。预置利率、就业、通胀等系列及宏观关键词 | 对发布值、市场预期、前值和前值修订分别建时点。宏观的发布日期、观察期和中国可用时刻分开。盘前可知政策与外盘冲击作为市场或行业状态，按日期计有效样本。 [FRED 版本规则][fred] · [默认宏观主题][config] |
| Polymarket | 当前工具查开放市场的实时隐含赔率，按成交量排序，历史分析会拦截该实时数据 | 可借“事件风险由市场价格衡量”的思路。首选可核实的期权偏度、基差、政策预期或已经归档的事件赔率。赔率有报价新鲜度、流动性、规则、合约换代和近零/近一问题。 [预测市场实现][polymarket] |
| 文件、缓存与网络 | 数据访问集中，受支持的缓存写入和回读有单独测试，外部网络异常进入分类错误 | 保持已签收 Parquet 和对象 SHA 为研究事实来源。缓存键绑定内容、as-of、供应商、复权/单位和版本。缓存命中先验清单与最后完整 bar，来源故障不能被上次成功值静默填补。 [文件工具][files] · [网络工具][net] · [缓存回归][cache-tests] |

### 3.1 一个 09:35 输入需要通过的验收

1. 每条记录绑定证券主键、原始来源、业务有效期、发布时间、版本可得时间、实际到达时间及输入证据。聚合值还要保存最大输入时点。以北京时间 09:35 截止处理，并继承现有签收对边界是否严格小于的约定。仅有日期的记录按事先批准的保守日滞后版本处理，仍需证明在所用时点已可得。数据后来公开、当时获取不到或无法回证的样本分别记账。
2. 同日 10:00 公告、未来报告修订、历史复权回填、新闻文章更新、证券代码映射更新、跨时区夜盘和节假日，分别加入未来扰动。核对截断前后的键、值、类别、来源、NaN 掩码和证据完全一致。空源与故障源各造一个例子，确保两者进入不同状态。
3. 行情接口核对最后一条**完成并已到达**的 bar。前一交易日收盘和当日盘前/早盘数据各用批准的时间源。任何会用居中窗口、以后复权因子、全样本标准化或当日最终收盘的计算均需通过同一前缀检查。
4. 供应商比较先在同源、同市场、同单位、同交易时钟下校准，再考察与第二来源的分歧。降级值带来源和覆盖标志。对盘口或成交资格口径，继续使用项目已签收的规范来源。
5. 对 LLM 抽取保存正文、字段出处和固定版本；每个数字可从文档原文核对，计算在本地完成。历史回放同时做正文中信息的遮蔽、日期匿名化或反事实文档测试，以查模型是否补入后见信息。最终以前瞻冻结样本为准。 [上游日期回归][date-tests] · [财报知悉时间回归][statement-tests] · [上游新鲜度回归][fresh-tests] · [项目 P0 验签][d24-prep]

还有两处容易漏过。上游 `get_verified_market_snapshot` 直接调用 Yahoo 快照，改供应商配置不会自动把这个工具切到自有数据。其日线缓存使用自动复权及价格填补逻辑，按日期裁剪也不足以证明历史早盘当时可见的价格。移植时应按工具依赖逐个核对并使用自己的可验证快照。上游回测把行情的“最后一个最终收盘”作为守卫，思瑞需要把同一思路应用到分钟 bar 到达、报价窗口完整性和可执行价格。 [快照工具][tools] · [Yahoo 快照][snapshot] · [Yahoo OHLCV][ohlcv] · [回测结算][settlement]

其他旁路包括标的身份解析、社媒预取和回测结算。路由在特定异常抛出时才尝试下一供应商，普通字符串返回即视为工具已经答复，哪怕正文写的是未覆盖。Alpha Vantage 行情适配器实际走日频接口，供应商文档展示的沪深后缀也与 Yahoo 不同，配置切换前必须验证券身份和单位。宏观 vintage 是某地日期的修订版本，不能代替实际发布时分。项目现有研究合同继续区分事件时钟和实盘到达：例如米筐结束标签 09:35 对应此前的分钟，GAP r03 用事件时钟判断鲜度。新增文本或外源在采用可用时间时，把需要的额外证据写进自己的合同。 [路由][router] · [Alpha Vantage 行情适配][av-stock] · [供应商文档][av-docs] · [图入口][graph] · [情绪预取][sentiment] · [项目截点][families] · [GAP r03 签收][gap]

## 4. 可转成候选因子的机会

以下定义是从上游机制推导的**思瑞候选**。上游提供视角、数据接口和分析方法，各条的收益仍待本项目验证。编号便于讨论，正式 ID 在预注册时分配。优先从已验签输入构造简单版本，再讨论模型抽取。重复审查同时查原 344、D24 六组、候选目录和 Kronos 已登记研究。相关系数低只说明数值不重复，机制和可用样本也要比较。 [现有候选目录][families] · [D24 分组和去重][d24] · [Kronos 量价候选][kronos]

### 4.1 行情分析员与验证快照

上游行情分析员先读 OHLCV，再从移动平均、MACD、RSI、布林、ATR、VWMA、MFI 中挑互补指标，最后用验证快照约束精确数值。它鼓励跨指标确认并检查信号背离。思瑞可以把“确认、背离和量价位置”写成可批算的变量，保留方向和可用时点。T−1 日线变量与当日截至 09:35 的开盘变量分别计算。 [行情分析员][market-agent] · [指标代码][market] · [验证快照][snapshot]

| 编号 | 候选与计算 | 假设、最近对照与处置 |
| --- | --- | --- |
| F01 | **算法方向与历史趋势的确认。** 先用滞后的均线斜率或标准化 MACD 柱构造趋势，再与当前算法方向配对；优先分别入模，由树学习交互 | Q1/Q3。同向可能为跨日执行延续，反向也可能是新信息的纠偏。先对 `PREV-PATH`、`EXEC-CROSSDAY` 和简单滞后收益。只留一条代表公式 |
| F02 | **已发生位移占历史正常波幅。** 以 T−1 可得 ATR 或稳健日内波幅为分母，分开竞价缺口和开盘后位移 | Q2/Q4。相同订单流下，已用掉较多的正常波幅可能意味着剩余可推空间少。对照 `VOL-STATE`、`VOL-LIMITROOM`、`GAP-STATE` 与机械涨跌停距离。股价复权与限制价各守原口径 |
| F03 | **开盘价格相对事前成交密集区。** 使用前日或过去固定窗口的成交量分布锚点，计算开盘到上下边界的有符号距离及是否重新进入 | Q2/Q4。靠近供给区时可能遭遇对手盘。与 `PREV-CLOSE`、`CLOSE-CONCENTRATION`、`TPLUSONE-GAINMASS` 对照；只有新增的价格区间或供给含义才另建族。禁止用当日未来触及来定义锚点 |
| F04 | **价格动量与资金流背离。** 用价变方向、真实主动流或算法净流与价变的残差、当下盘口承接，做多源确认 | Q3/Q4。放量但价格不动可能是吸收，也可能是双边交易；原始分量保留。对照 `MARKET-ABSORB`、`GAP-REJECTION` 及原撤单/深度块。MFI 是量价代理，真实主动流可得时优先验证真实量 |
| F05 | **按槽位预期的成交进度。** 用历史同分钟累计量曲线或同状态分位数，比较开盘已成交量和算法流占历史预期全天量的比例 | Q1。补齐“执行了多少”的分母。对照 `ACTIVITY-CAPACITY` 和 Kronos 剩余量假设。当天最终量只作检验目标 |
| F06 | **压缩后的开盘突破及回到区间。** 用截至 T−1 的波动带宽度作为状态，搭配开盘相对历史带的位置、开盘后截至 09:35 的回收程度 | Q2/Q4。检验窄区间后主动突破和失败突破的差别。对照 `PREV-PATH`、`GAP-REJECTION` 和 `VOL-STATE`。保留入场前已观测路径 |
| F07 | **同源与跨源确认差。** 比较指数或行业领先量、ETF/期货价格与现货开盘、以及自身订单流方向；保留分歧幅度和来源覆盖 | Q3/Q4。多源同向可能反映共同重估；分歧可能是临时流动性或时钟偏差。与 `BASIS`、`FUTLEAD`、`ETF-LEAD`、`CROWD` 和 `BREADTH` 同台去重。报价年龄先过门 |
| F08 | **只用公共 K 线的同样本对照。** 选少量日线/开盘指标，用相同时间切分和相同可交易股票日，比较其与 L2 模型的选股重合、残差和增量 | 这是解释和消融工具。可回答 L2 收益有多少来自普通趋势、波动和历史成交状态。单独比较纯 K 线训练属另登记的对照实验 |

### 4.2 基本面分析员和公司公告

上游把利润表、资产负债表、现金流、公司信息和内幕交易放在同一证据面，提示分析趋势、盈利质量、资产负债和行业语境。思瑞短持有期更适合把这些内容用作**条件变量**，检验当日早盘订单流的性质和持续性。G6 已度量公告的时间与全市场拥挤度。下一轮优先引入金额、相对预期和内容驱动，原项目目录已经为业绩、分析师、回购、估值及供给留了维度。 [基本面分析员][fund-agent] · [基本面来源][filings] · [维度目录][dimensions] · [EVENT-AGE][event-age] · [EVENT-CONGESTION][event-congestion]

| 编号 | 候选与计算 | 假设、最近对照与处置 |
| --- | --- | --- |
| F09 | **同报告期预告修正。** 从当时可见的前一版与本版取同口径上下限中值差；区间宽度和区间是否重叠另记 | Q3。公告存在之外的方向和不确定性。米筐结构化数据能提供已核验字段时直接使用。亏损到盈利不套会翻号的同比公式。对照公告类别、年龄与数量 |
| F10 | **结果相对当时一致预期。** 最新实际/快报或预告中值减去发布前的可见共识，按事前尺度归一；记录覆盖人数、预期分歧、预期陈旧度 | Q3。区分业绩上升和超出已定价预期。先核验一致预期是否有历史版本，样本不足时单列或保留缺失。无一致预期时，前一份可见指引可独立成口径 |
| F11 | **利润变化原因。** 抽取主营量价、成本变化、一次性损益、会计口径、多个原因并存和未披露，带原文证据 | Q3/Q4。控制惊喜幅度、跳空和早盘流后，比较同向持续与回吐。先测结构化扣非差、规则关键词，再测正文证据能补多少；解析失败、未披露和无文档分别处理 |
| F12 | **财报一致性和盈利质量。** 比较利润、扣非、经营现金流、营运资本变动的可核实变化；量纲固定、保留符号 | Q3。相同利润利好在经营现金流走弱时可能更难持续。第一版只做确定性数据，控制行业、市值、杠杆和交易活跃度；静态低频量单独看覆盖和折内变化 |
| F13 | **公告冲突和新信息比例。** 标出同日/同报告期不同发布之间的可见冲突、正式结果对旧指引的确认、修订与真正新增字段 | Q3/Q4。标题相近的两篇公告可能只有一次信息冲击，也可能是有效修订。与 G6 公告年龄、拥挤度以及简单事件去重对照。未来版本只用于检验，不反写旧事件 |
| F14 | **回购、增持、解禁、减持的执行时钟。** 从批准、首次披露、窗口、上下限和已披露进度确定可交易供需方向及量级，除以滞后流通股或 ADV | Q1/Q2。保留“意向—已授权—已执行”的状态。与 `FLOAT-SUPPLY` 和 `BUYBACK` 维度对照。法定披露文本可作研究来源；SEC 或 Yahoo 的美股内部人字段不能替代 A 股执行记录 |
| F15 | **风险披露和复牌语义。** 从审计、重大诉讼、信用事件、业绩更正或停复牌原因抽取事件及落地状态 | Q3/Q4。偏向解释尾部、封板和成交困难。先对 `REGIME-REOPEN`、ST 和流动性规则。只用可确证同一发行人及当时披露内容 |
| F16 | **估值、杠杆和财务压力的慢状态。** 从当时可见市值、利润、账面、债务和现金流确定行业相对位置，用于分层 | Q2/Q3。可解释相同早盘流在不同风险和筹码状态中的作用。估值因子的一阶暴露单列。负盈利、跨币种和分母不稳定需独立处理 |
| F17 | **事件发生后信息消化曲线。** 按当时已发生的可交易机会、事件强度和价格已吸收比例，构造一组预先冻结的状态 | Q1/Q3。比纯公告年龄多了内容和已经发生的反应。历史只有日级可用性时先做日级。没有可靠首发和到达时不计算分钟年龄 |

### 4.3 新闻、舆情与信息传播

上游分别查公司新闻、全球新闻、社媒内容和宏观来源，也会辨别话题归属、方向与来源冲突。可迁移的部分包括分类、事件归并、独立来源确认、关注强度和分歧。需要把社媒热度与证券公开事件、来源覆盖、采集质量分开。 [新闻分析员][news-agent] · [情绪分析员][sentiment] · [帖子相关性/立场][screen] · [结构化情绪][schemas]

| 编号 | 候选与计算 | 假设、最近对照与处置 |
| --- | --- | --- |
| F18 | **非财报新闻的新事件强度。** 按订单/产能、监管、诉讼、供应链、治理等冻结类别聚合同一事实，计算当时独立事件数、金额/资产规模或明确方向 | Q3。补充 G6 的财报时钟。先核标题归属、原始发布者与转载去重。事件不存在和历史源未覆盖分别记 |
| F19 | **消息新颖度和多源确认。** 以截至当前的事件归并比较首发、首次确认、辟谣和独立来源数；同一通讯稿的转发不累加 | Q3/Q4。新消息和独立确认可能对应不同的信息消化阶段。对照来源数量、公告类别和日期分布。公司公告、媒体、讨论源各自报告 |
| F20 | **讨论量冲击、观点分歧、官方消息偏离。** 去重后算讨论量相对历史同槽位的异常、观点方向比例及分歧、相对官方事实的差 | Q3/Q4。讨论偏向和真正订单流可能共振也可能背离。先用讨论量、明确规则、随机同频基线，再看 LLM 判读是否增益。高热度样本不能代替全股票池 |
| F21 | **行业和供应链传导。** 以当时已知公司—供应链—行业关系和公开事件，构造被影响同业暴露和有符号事件扩散 | B/Q3。观察新闻发生者与受影响同业开盘流是否同步。与 `INDUSTRY-ALGOFLOW`、`CROWD-SYNC`、行业宽度对照。排除标的自身时避免机械相关，历史关系图需按生效日 |
| F22 | **来源覆盖与报道选择。** 记录不同源是否可用、有效文档量、到达延迟、变更及解析失败 | 优先用于审计和公平对照。单独做“只有覆盖掩码”的消融，辨别真实文本价值与大市值、活跃度、新闻采集带来的代理关系 |
| F23 | **评级、情绪分、分歧作为挑战者。** 在冻结文档、等覆盖样本上比较规则分类、单模型结构化抽取、上游式单分析员分数和多角色分歧 | 检验复杂流程是否比简单内容字段多信息。分歧可以是非线性特征或可靠度诊断，需验证重复运行稳定、校准和跨股可比。原始 `Hold` 混合弱证据与平衡证据，应分开建状态 |

### 4.4 宏观、跨市场、期权和组合状态

上游对全球新闻、FRED、预测市场、地域基准及组合上下文的处理，适合启发条件变量、机制分层和风险归因。市场状态一天通常只贡献一个有效观测，广播到股票并不会增加信息量。海外因素须按北京时间、各市场交易日历和报价时间对齐。数据清单中的外部数据能力有单次探测项，正式使用前还需核对历史档案和授权来源。 [宏观数据][fred] · [概率工具][polymarket] · [市场基准配置][config] · [持仓上下文][portfolio] · [数据盘点][inventory]

| 编号 | 候选与计算 | 假设、最近对照与处置 |
| --- | --- | --- |
| F24 | **盘前宏观意外及前值修订。** 只用已公布值减发布前可见预期，另存前值修订，按事前波动归一；配行业敏感度 | B。先看海外通胀、利率等时点是否有版本，再看本地政策和汇率。与 G4/G5 及 D24 市场状态对照，防止只重复指数涨跌 |
| F25 | **隔夜外盘传导和境内外分歧。** 使用最近已完成美股、港股或可用的离岸报价，按行业/ADR/AH 暴露映射，结合当日境内开盘已吸收程度 | B/Q3。对 G2 跳空、G4 期现和 G5 风格轮动做增量。不同市场闭市、汇率及合约时钟单列，无新报价时保存陈旧度 |
| F26 | **事件概率变化、期权保险和不确定性。** 已归档概率使用固定事件合约前后变化；期权版本用 IV、偏度及期限结构的事前变化 | B/Q4。首选数据清单中可验证的 ETF 期权与期货数据，外部实时赔率适合前瞻收集。对冲需求、风险溢价和事件概率分别解释。宽点差、低流动性和合约替换单列 |
| F27 | **共同冲击与独立冲击分离。** 同时保存本股原值、相对行业/市场的事前残差、和其他已知市场变量的方向分歧 | Q3/B。上游按地域基准结算启发分开归因。这里的残差可作诊断或另登记特征，D20/D23 评价保持绝对口径。残差参数仅用当时信息，行业与市值中性化按项目现有诊断 |
| F28 | **条件化成交风险。** 以可用底仓、前一档深度、撤单速度、距离涨跌停、市场单边拥挤和成交金额说明预测的可兑现性 | Q2/Q4。首先用来归因新旧模型选股。若做因子，只用截止前信息，不把实际出场无报价或未来成交困难作为输入。若做仓位或执行过滤，则单开策略实验 |
| F29 | **历史信号可信度。** 把上游“决策成熟后再反思”转成确定性的滞后已兑现表现、覆盖与样本数，按当时模型版本和已事先规定的市场状态统计 | Q4。候选目录中的 `DIM-MKT-CROWD` 当前搁置。先做离线解释；若将最近表现作为输入，必须重建每折当时可见的预测和已完成结果，且查重、避免目标泄漏和短期追涨 |
| F30 | **关注与风险的非对称。** 记录消息方向一致但交易流拥挤、利好伴随低深度或高点差、利空伴随较强承接等情况 | Q3/Q4。先出分层归因，确认同类原始变量是否已在树里形成足够交互，再决定是否增加显式特征。事件和市场两层的对照分别计样本 |

**优先筛选。** 已有公司数据即可推进 F04、F05、F07、F08、F27、F28 的对照与诊断。F01–F03、F06 先核现有量价族是否等价。F09–F13、F17 的数据准入和 F11 的正文抽取是独立信息增量的主线。F18–F26 先确认 PIT 档案、覆盖或许可，F23、F29、F30 先用作研究对照。任何暂时只有机制、无法证明时点或历史覆盖的候选留在候选表，按数据证据推进。

### 4.5 两个可进入预注册讨论的例子

**行业或 ETF 先行量与算法净流的背离。** 冻结 T−1 已知的行业、ETF 或成分映射，按同一截止时点计算事前选定的先行篮子收益，行业篮子排除目标股。保留先行篮子与个股价变之差 `D`、个股算法净额除以滞后 ADV 的 `F`、报价年龄和两项有效覆盖。优先用原分量验证。若现有树在弱信号区域难区分状态，再事先冻结最小 `|D|`、`|F|` 与方向分支。比较方向吻合、背离、无可靠报价三个分支；用无关但同市场状态的篮子作负对照。若去掉不同步报价和共同市场方向后差异消失，或仅在 09:35 以前有效，应归回已知同业/ETF 或早盘重估机制。 [同业领先候选][industry-leadlag] · [D24 G3/G4][d24]

**业绩预告修正与盈利驱动。** 以发行人、报告期、预告类型和当时可见版本匹配。比如，同口径前一份区间为 8,000 万–1 亿元，当前区间为 1.1 亿–1.3 亿元，代码计算中值增加 3,000 万元，并保留区间是否重叠。报告净利润、扣非和口径需分别识别；抽取器只标记原文明示的原因及原句。若解释来自资产处置，应保留它和主营改善的区别。首次无前值的样本缺少修正量，仍可能有可用原因字段。先检查差值是否由数量级、币种或比较基数错误造成，再对照相同跳空、算法方向和公告新鲜度下的后续流及回吐。机制层的后续流只用于反证，正式收益评价仍用固定标签。 [公告族合同][event-age] · [上游财报与模式][fund-agent] · [米筐公开接口][rq]

## 5. 把多代理工作流用于因子研究

上游图给每个分析员单独的消息历史和工具回合，等待各分析报告完成，再汇合至多空研究。正反辩论、研究经理、交易员和三个风险角色各有输入与输出。研究经理、交易员、组合经理和情绪分析员有结构化输出，其他许多节点仍传自由文本。结构化调用出错可以再调一次自由文本。在思瑞，只有通过项目校验的字段进入机器面板，纯文本可以作为人工审阅材料。 [子图与汇合][setup] · [循环路由][conditional] · [结构化回退][structured] · [角色定义][schemas]

| 上游做法 | 可落到思瑞的任务 | 交接与验收 |
| --- | --- | --- |
| 行情、财报、新闻、情绪各看一类数据 | 研究员分别查微观结构、公司事件、外部市场、数据合同。将数据质量、证据冲突和推测写开 | 并行工作使用同一只读证据包和截点，不让跨源摘要先混在一起。每个字段给来源、时间、覆盖和原证据 |
| 工具由角色专用，工具调用受预算约束 | 数据研究员只能读签收清单和有界样本，机制研究员只读候选和公开资料 | 先由程序限制来源、行数、成本、调用轮数和 as-of。所有研究角色只能写候选或审阅草稿 |
| 行情分析先取基础数据，再选互补指标，用验证快照约束报告 | 将报表的价格、流量、跳空、覆盖和缺失集中做成确定性快照，供研究员解释 | 收益、点差、单位、份额变化和日期由代码算。报告引用快照字段，无法证实的支撑位和回测效果进假设栏 |
| Bull 与 Bear 反复引用对方观点 | 对每个候选分别写延续机制与回吐、流动性、共因子、时钟错误等解释 | 正反初稿独立，之后交换证据。每条观点必须给可观测的反例、适用状态和能够区分二者的最小对照 |
| 研究经理归纳成行动建议 | 输出六段逻辑、最近族、最低所需数据、版本与待核缺口，再提交现有目录 | 使用现有 family/variant 字段，区分事实、推断和研究提议。结论只写“建议登记”“补证”“建议驳回” |
| 交易员把观点落成具体操作 | 将概念变成可算规格，写输入、公式、窗口、方向、尺度、缺失、键和成本 | 独立审查同名字段、复权和单位，给至少一例手算和一例边界。选股与执行规则继续由项目冻结合同管理 |
| 激进、保守、中性三种风控视角 | 改成三个可证伪角色：PIT/数据身份，机制与统计混淆，交易可行性与容量 | 检查未来数据、重复、选择偏差、涨跌停/停复牌、底仓、点差、成交与延迟。报告记录分歧，严重错误以原始证据裁定 |
| 组合经理可读上下文、现有持仓和旧经验 | 研究主持人区分纯因子价值、与已有库的交互、可兑现性和可能的组合覆盖 | 因子评审输入可以读已有目录和冻结指标。历史收益、持仓、风险偏好留在独立归因流程，避免改变固定因子定义 |
| 输出从报告扩展到模式、评级、证据摘要 | 核查表中用明确枚举记录来源状态、特征 scope、版本、证据 ID、争议和后续责任 | 有模式也要检查经济约束。区间上限小于下限、空证据却定性、时点超过截点、数字无法定位时，退回人工 |
| 结果、消息、设置分别持久化 | 固定输入快照、预注册、计算签收、评价与说明分层 | 以既有研究签收为主，沿用 D24 机器证据。说明中的任何“改善”可回到日收益和样本，SHAP 只辅助定位 |

上游的结构化 `Hold` 可能同时表示证据平衡和证据太弱。思瑞若做评级挑战者，应把“反向证据平衡”“无事件”“材料不足”“工具失败”分开。类似地，`SentimentReport.confidence` 可以帮助挑选人工抽查样本，是否能作量化权重需要校准。上游可选 Jev 帖子筛选会向另一服务发送帖子，有相关性和立场阈值；一项筛选异常会把该组回退到未筛选并标记。可借的是“先过滤实体相关性，再标方向，再报告未筛选状态”的流程。固定研究模型配置和数据权限需覆盖整条链路上的实际调用。 [评级和置信字段][schemas] · [情绪分析][sentiment] · [Jev 筛选][screen]

### 5.1 区分多角色增益与更多模型调用

用同一批冻结证据包，随机打乱案例与输出，比较四种审阅方式：现有人工和规则、单个模型审阅、独立分工后汇总、独立分工加反证。为模型组预先登记同一模型及强度、可比预算、候选数和提示版本。审阅员看到相同交付模板，屏蔽组别和收益结果。按证据原文定位、PIT 硬错、错主体和错单位、可计算性、近族重复召回、已知漏洞召回、人工复核时间和总成本评分。内置一组已知缺陷样本和一组无缺陷样本，兼顾漏报与误报。多角色共用模型和证据，意见一致有共同误差的可能。这是流程盲评，因子预测能力仍通过另一个实验验证。 [上游分析与辩论][setup] · [项目候选审核规则][families]

### 5.2 用于已有模型的事后诊断

- **不同来源的结论冲突。** 从两个周期的固定 OOF 中抽新入选、被替换、共同持有、信号很强但不可交易、当日尾部亏损等案例。先由代码计算价格、订单流、盘口、行业、公告及覆盖。分析员各自说明何处相符、何处相反，区分模型暴露、事件驱动和执行摩擦的证据强弱。只看样本外结果易形成漂亮故事，因此先固定抽样规则和分层。 [现有 OOF 与 SHAP][shap] · [D24 选股和风险评价][d24]
- **候选失败报告。** 将负结果拆成没新信息、时点错、覆盖错、重叠、成本吞噬、只在特定状态有效。样本、证据和否定条件可用于以后避开重复试验。先调查数据和实现错误，再讨论经济机制。 [候选审核流程][families] · [D24 统计和解释边界][d24]
- **假设与收益追踪。** 借用上游“先写决策，再等结果成熟”的结构。冻结候选的方向、期限和反证，真实窗口结束且数据签收后才写评价。可以记录真实反例供下一轮审阅，和拟合输入做物理或权限隔离。用源日志保留原结论和日期，避免复盘文本覆盖原先假设。 [上游记忆与结算][memory] · [结算实现][settlement]

## 6. 运行、恢复、评估与证据能借什么

| 上游可参考的做法 | 当前边界 | 思瑞实现位置 |
| --- | --- | --- |
| 标的 × 日期网格、进度回调、独立 run 目录、失败单元续跑 | 回测按 ticker 主序串行，续跑主要从日志识别已完成 `(ticker,date)`，没有将所有数据和配置作为结果身份。改变配置继续用同一 run ID 会混入旧结果。仓位独立也会受反思记忆和处理顺序影响 | 复用现有按方案、周期、树、种子、折和输入合同的签收。研究文本处理可按文档版本组成有界任务，身份校验后补跑失败。实验臂使用独立工作状态和固定输入 [回测][backtest] · [图入口][graph] · [项目准备报告][d24-prep] |
| LangGraph 可选 SQLite 检查点、标的和日期+设置摘要、成功后处理检查点 | 图状态检查点和完成签收是不同层次。默认路径下不同 sweep 可能共享数据缓存及残留 checkpoint，持久化目录未完整进入摘要。SQLite/WAL 不适配项目 S3FS | 复用现有 `run_guarded.py`、本地热区、对象签收和回读。只共享不可变原料。新增身份变化、损坏、重试、半写入和两进程竞争用例。故障注入通过正式入口恢复 [检查点][checkpointer] · [恢复测试][checkpoint-tests] · [项目计算规约][compute] |
| 记忆日志用短锁去重追加、较长锁结算，待成熟/失败后补，写入按同目录替换 | 日期级过滤能挡部分未来反思。它仍缺少 09:35 级的反思生成时点和档案凭证，且结算可能发起新的 LLM 调用 | 把历史假设与产物签收做成只追加账，保留有效时间、写入时间、资料哈希和结算时点。允许状态待定。历史分层特征使用可独立重建的确定性数值 [记忆日志][memory] · [结算实现][settlement] · [时点回归][memory-tests] |
| 结算只用最后的完整收盘，按标的交易日和区域基准配对，记交易是否已成熟 | 相对基准、日级持有期、百分比精度和按评级方向命中仅适合其任务。当前程序对部分失败有显示，退出状态不能独自证明整网格完成 | 项目保留对手价绝对 L/A、高精度逐日收益、可交易与缺估值状态。报告按预期清单列完成、待成熟、输入故障、重试失败及缺失，核对数量后再签收 [结算][settlement] · [CLI][cli-main] · [D24][d24] |
| 分析元数据白名单、分角色 Markdown、JSON、可选 HTML、工具调用日志 | 上游记录版本、模型、角色、配置供应商等，但实际 effort、模型精确版本、供应商回退、正文哈希及真实成本要额外采集。报告时间或退出码不等同于机器证据 | 延续现有报告和证据 JSON。保存实际运行设置、数据血缘、可知时间、异常、方案输入签名和日级配对结果。日志按字段脱密，HTML 只借内容转义、CSP 和来源回查思路 [运行元数据][graph] · [报告][reporting] · [HTML][report-html] · [D24 准备证据][d24-prep] |
| 双层模型、供应商能力适配、重试、输出限制与调用统计 | 默认是 GPT-6 Sol 和 Luna，不能代表项目指定的 `gpt-6.1-sol / xhigh`。独立供应商及可选筛选存在旁路。逻辑调用和 token 统计不能直接证明真实网络请求、重试或费用 | 本研究范围内用固定模型和强度。若开试验，枚举模型、工具和网络入口，固定实际版本，记录物理请求、token、延迟、限流、重试和计费。优先单次证据抽取，把多角色用于少量审阅 [默认设置][config] · [LLM 工厂][factory] · [调用统计][stats] · [可选外部筛选][screen] |
| 端到端图的脚本模型、网络隔离、日期时区回归、裸安装验证、CI 与发布包检查 | 上游同 SHA 的 CI 通过，离线 fixture 和源码能力提供的是该范围内的证据。上游依赖下限、Docker 镜像和模型仍需自己锁定，CI 不证明思瑞数据、线上性能与成交 | 为正文抽取、日期截点、覆盖与分区定义 mock 和固定数据夹具，先测真实项目入口。再按已有门槛做有界实际读回、吞吐和恢复测量 [CI][ci] · [CI 运行][ci-run] · [离线测试入口][conftest] · [图回归][graph-tests] · [打包][release-workflow] · [容器][docker] |

### 6.1 现有入口与改造边界

- **候选登记和验签。** 复用 `validate_factor_candidates.load_catalog` 和现有 family、variant、prereg YAML。公告或外部资料抽取只增加独立的输入清单和只读字段产物。签收产物绑定来源、证据、时间和哈希，随后进入已有的按键对齐、预处理和去重。现有 `comparison_registry`、`correlation_inputs` 可以帮助定位签收和旧候选；正式去重仍走 D24 口径，市场值按日、类别按冻结字典。 [目录校验][catalog-code] · [旧比较入口][corr-code] · [D24 预处理和去重][d24]
- **数据、训练和评价。** `szse344_data.validate_panel/preprocess_features/day_block`、`prepare_szse344_d24.prepare` 与 `run_szse344_d19.member_jobs/train_oof` 是已有入口。复用列身份、输入合同、原生类别、`DatasetCache`、OOF 成员收据和基准重现。评价走 `szse344_evaluation.portfolio_day` 及 D24 配对指标，如 `paired_hac`。资料阅读或图框架在入口外产出固定数据，训练和收益保持项目原生路径。 [D24 复用评核][d24-prep] · [比较计划][d24-plan] · [训练入口][train-code] · [HAC 入口][hac-code]
- **证据与资源。** 按日和证券分区组织中间面板，文档按版本去重，保存输入清单、哈希、必要原文定位、失败分布、统计汇总和可恢复断点。避免按股票日重复写整份新闻和多角色报告。任务前使用现有容量、内存、IO、恢复和工期规约。公司研究数据、订单、持仓、非公开样本留在获准环境，若用外部模型作公开资料实验，输入也须符合来源和使用权限。 [服务器规则][server-rules] · [存储规约][storage] · [计算效率规约][compute]

### 6.2 规模估算和成本核对

深市 OOF 单周期为 **876,565 股票日**，两个周期可以共用输入。论文脚注给出其单次预测 11 次 LLM、20 次以上工具调用，作为数量级参照相当于约 **964 万次模型调用、超过 1,753 万次工具调用**。这些是用论文调用数乘股票日的外推，当前源码未在该规模实测。当前默认四分析员全开并各辩论一轮时，图本身有约 12 个基础模型调用节点，工具回合、模型模式回退、经验反思、可选帖子筛选与重试继续增加负担。按文档版本抽取能把次数改为“唯一可用文档数 × 每份调用数 × 实测补跑系数”，数值字段再按交易日广播。对已有确定性字段和正文未变的文档直接复用。 [论文调用规模][paper-results] · [当前角色与轮数][setup] · [条件路由][conditional] · [项目 OOF 规模][shap]

小样本实测同时记录文档数量和字节、OCR 占比、各来源覆盖、单条 token/延迟分位、解析失败、有效重试、吞吐、峰值驻留及持久产物。外推给出平均、拥挤披露日、供应商故障和补跑情景。09:35 要求同时约束文档到达与生产就绪。开盘前取得原文但截止前字段尚未生成，该字段就属于当时不可用。

## 7. 把研究价值拆成可验收的实验

### 7.1 先定位增量来自哪里

| 比较 | 固定条件与变化 | 读出什么 |
| --- | --- | --- |
| 候选审阅流程 | 固定公开或获准证据包、模板、候选数和输出预算，按 §5.1 对照单审、分工、反证 | 有多少真实漏洞和反例由分工发现，多少成本用在重复论证 |
| 同源量价和成交条件 | 固定原有模型，逐组加入少量已预注册原分量。显式交互另做一臂 | 区分已有树可学习的交互与新数值信息 |
| 事件覆盖、数值和正文 | `B + G6` → 加同源事件与覆盖字段 → 加确定性数值及规则类别 → 加正文结构化字段 | 分清文本增量、供应商覆盖、事件新鲜度、数值变化。必须报告已有公告但正文不可得的情况 |
| 跨源信息 | 先同一标准的本地字段，再加入境外或行业新源。另比同源不同特征与同特征不同源 | 分清数据的价值、衍生计算的价值与同步误差 |
| 结构化字段和 LLM 整体评分 | 固定输入语料、可得时间和样本。比较确定性规则、单模型抽取、单分析员分数和多角色分数 | 量化复杂模型是否胜过直接字段，以及新增收益/风险是否抵得上不稳定和成本 |
| 组合和风控叠加 | 分开做评分不变的成交过滤、固定风险约束、风险分层归因。新因子实验只换特征 | 识别改善是来自预测、选股还是交易约束。行业集中、限价、容量和实盘持仓按独立规则核对 |

`B` 为 `szse344-baseline-v1`。表中方案是后续对照，D24 P1 依签收清单运行自身七组。每臂至少保留相同股票日、标签、交易资格、评价日期、截面处理和冻结参数。使用列抽样的树增加特征后会改变原列被抽中的机会，主对照仍保持冻结参数，可另登记同列数占位的负对照，判断单纯改矩阵宽度的影响。看完表现后再拆组、换阈值或缩短窗口时，登记为新实验。 [D24][d24] · [P0 列抽样记录][d24-prep]

### 7.2 负对照、归因和保留标准

- **数据负对照。** 相同来源、可得时间和有效样本下，用事件存在、覆盖掩码和日期固定效应对照正文。再用同日同类置换、无关同业或延迟版本验证机制。置换保留日与行业等相关结构，窗口和可比样本事先冻结。
- **方法负对照。** 在研究集以同样预算对照简单公式和 LLM，词典、数值字段和 LLM 正文输出逐步增加。较高相关或相似机制优先保留清晰的代表；覆盖差、稀疏事件和类别按已有去重例外记录。置信度评估先看同源样本内的准确率、可靠度和重复性，避免仅凭 0–10 分的点估计改权重。
- **交易归因。** 分周期报告 `L5` 与 `A5`，补其他 q、Rank IC、收益分布、头部与尾部、风险、名单更替、不可交易、缺估值、点差、成本和窗口深度。区分本股收益、对市场超额和新旧绝对收益之差。底仓、对手价一档数量和 09:35 零计算下单延迟是研究假设。执行压力测试单列，不能用日 K 线或 LLM 支撑位替代成交证据。 [交易合同][d19] · [基准边界][baseline] · [评价规则][d24]
- **统计。** 按日配对给效应和不确定性。D24 的 HAC、lag 敏感性、多重比较及配对块重抽样用于可比的后续计划。加入大量候选、窗口、分层或高阶交互时，先确定核心检验族。覆盖稀疏需报独立事件和有效日数。两个周期、五种子和同日多股票都不当成独立重复。对单组结果和 joint 消融分别下结论。
- **保留。** 候选通过项目机制、计算、时点和重复审查后进入库。模型改善以固定比较的收益、风险、稳定性和交易条件共同解释。只在少量公告日或某个种子好转，先归为条件性或证据不足。正式泛化证据来自冻结之后的新时期，先登记策略、样本截止和停止条件。 [候选库规则][families] · [D24 统计和结论][d24]

### 7.3 建议的首批工作与停止条件

| 阶段 | 可交付结果 | 继续条件 |
| --- | --- | --- |
| R0 证据回查 | 使用已签收面板和已有目录，对 F04/F05/F07/F28 与旧族做重叠表，复用既有 OOF 做失败案例集。并列候选审阅的小样本证据 | 能指出至少一个现有因子不能区分的可观察状态，或至少一个可重复的数据/审核缺口 |
| R1 一条确定性候选 | 从最有区别的开盘确认或执行进度量选择一条，冻结定义、输入、覆盖、计算窗口和手算样例，测小规模正确性与重复度 | 前缀和未来扰动通过，覆盖能解释，既有列无法等价替代 |
| R2 公告正文抽取试验 | 从业绩预告/快报索引分层抽取一批正文，核实时点、归属、版本、否定和金额。规则、结构化供应商字段与单模型同时比较 | 关键字段可回查，时间硬错有零容忍验收，无法回放的样本能按原因审计；正文质量和预算支持后续回放 |
| R3 冻结对照 | 分别比较确定性特征和正文语义，必要时加入评分挑战者和负对照，生成固定 OOF 日级结果及选股贡献 | 增量超过单一时期/稀疏来源现象，进一步确认新数据泛化和交易条件 |
| R4 前瞻档案 | 对历史覆盖不明的舆情、海外、政策和事件概率先归档允许使用的原始版本、到达记录与覆盖日志 | 有连续而非挑选日期的真实 PIT 档案，时钟、费用、数据访问条件和研究收益足以复查 |

首批可以并行准备两类只读材料：已有因子的重叠与失败案例，以及已允许使用的公告数据合同。若同类公式与旧族实质相同，就作为对照留档。若外源无法证明正文版本或当时可得，停在数据准入，转前瞻积累。若多代理审阅没有稳定增加有效反例，保留确定性检查与单审。若新变量仅改变成交分布，沿执行分支验证。阶段结束须记录数据、技术、成本和研究四方面的失败原因。

### 7.4 沪市如何承接

可共享公告文档抽取、跨市场源和证据规范。沪深股票层各走自己的 PIT 股票池、列名、截面尺度、去重和可交易性检查；板块、涨跌停、停复牌和期货/ETF 映射分开。市场层按日期复用同一来源时只保留一个原始观测。对公告正文，两市可以各自出覆盖、事件数和有效日数，避免一市的供应商缺口由另一市掩盖。 [D24 范围及 scope][d24] · [沪市合同][sse-contract]

按 11 月 9 日沪市签收，11:30 有冻结成员、OOF 和 test 结果；收盘 T1 无树达到 H9 门槛，没有对应的种子重训和预测。优先为沪市 11:30 使用本市场固定参照做独立比较。收盘可先诊断机制和可用数据。若要测新增特征能否改变收盘通过门槛的情况，需另外登记基准、训练范围和同样的准入判定。深市两周期的结论也各自报告。 [沪市搜索签收][sse-search]

## 8. 源码覆盖与采用边界

固定提交的 Git 树包含 213 个文件，其中 88 个 `test_*.py`。盘点按运行域覆盖目录，逐项判断其对研究的作用。实现判断来自关键源码、配置、测试、发布和 CI 证据。图片与静态展示文件核对了用途。 [固定源码树][upstream] · [变更日志][changelog]

| 目录或组件 | 已核对的能力 | 采用边界 |
| --- | --- | --- |
| README、CHANGELOG、论文、发布 | 架构、指标、支持市场、当前对外入口、PIT 历史修复、版本差异 | 作证据入口，报告和论文结论分开 |
| `agents/`、`graph/` | 四分析员、并行汇合、正反与风控角色、状态交接、结构化/自由文本、工具预算、评分和恢复 | 借研究分工和可证伪交接；确定性因子与工具的输入/输出身份由本地约束 |
| `dataflows/`、供应商与标的识别 | 行情、指标、基本面、新闻、社交、宏观、概率、单位和日期、文件、缓存、路由、失败 | 借 PIT、身份、新鲜度、覆盖语义和数据合同；生产读项目已签收输入 |
| `backtest.py`、`memory/`、`portfolio.py` | 网格、成熟后结算、反思、评级收益、持仓约束和状态隔离 | 借运行状态与历史记录；标签、执行、收益评价及组合决定按原合同 |
| `llm_clients/`、`default_config.py` | 模型/端点/强度映射、工具兼容、输出上限、重试、服务认证 | 模型与数据出口逐条校验，只在合规条件下做小规模研究 |
| `cli/`、`main.py`、报告、HTML、资产 | 交互和无头入口、日志/配置、进度、报告展现、更新检查及语言 | 借无头配置、异常/进度和证据目录。界面、更新通知、品牌素材归上游展示用途 |
| `tests/`、GitHub Actions、打包、容器、许可证 | 纯离线图、时区、PIT、路由、供应商异常、缓存、恢复、报告安全、清洁安装 | 借测试设计，项目生产继续走本地既有入口、验签及资源制度。若以后复制具体 Apache-2.0 源码，随修改保留相应声明并核对数据供应商条款 |

**本次证据范围。** 公共上游只读源码、论文、发布和 CI。项目现场查到已提交的合同与已有报告。候选、效果及成本仍是待测的研究计划。唯一新增研究产物为本文，供因子候选、审查和对照设计使用。上游读取保留在工具结果中，可由固定 SHA 重读。

[upstream]: https://github.com/TauricResearch/TradingAgents/tree/9fa1196fffbcfd9de5146d2dd2869df84ab99838
[release]: https://github.com/TauricResearch/TradingAgents/releases/tag/v0.7.1
[paper]: https://arxiv.org/abs/2412.20138v7
[paper-experiment]: https://arxiv.org/html/2412.20138v7#S5
[paper-results]: https://arxiv.org/html/2412.20138v7#S6
[paper-table]: https://arxiv.org/pdf/2412.20138v7#page=11
[paper-metrics]: https://arxiv.org/pdf/2412.20138v7#page=19
[paper-example]: https://arxiv.org/pdf/2412.20138v7#page=22
[reproduce]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/README.md#L361-L401
[filings]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/README.md#L296-L310
[changelog]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/CHANGELOG.md
[graph]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/graph/trading_graph.py
[setup]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/graph/setup.py#L48-L185
[conditional]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/graph/conditional_logic.py#L7-L33
[state]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/agents/state.py
[schemas]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/agents/schemas.py
[portfolio]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/portfolio.py
[structured]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/agents/structured.py#L31-L95
[sentiment]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/agents/analysts/sentiment_analyst.py
[market-agent]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/agents/analysts/market_analyst.py#L8-L56
[fund-agent]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/agents/analysts/fundamentals_analyst.py
[news-agent]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/agents/analysts/news_analyst.py
[screen]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/agents/post_screen.py
[backtest]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/backtest.py
[config]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/default_config.py
[tools]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/agents/tools.py
[date-window]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/dataflows/date_window.py
[symbols]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/dataflows/symbols.py
[router]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/dataflows/router.py
[vendor-errors]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/dataflows/errors.py
[market]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/dataflows/vendors/yahoo/market.py
[snapshot]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/dataflows/vendors/yahoo/snapshot.py#L24-L126
[ohlcv]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/dataflows/vendors/yahoo/ohlcv.py
[sec]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/dataflows/vendors/sec_edgar.py
[yf-fund]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/dataflows/vendors/yahoo/fundamentals.py
[yf-news]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/dataflows/vendors/yahoo/news.py#L87-L199
[av-news]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/dataflows/vendors/alpha_vantage/news.py#L10-L70
[av-stock]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/dataflows/vendors/alpha_vantage/stock.py#L9-L42
[av-docs]: https://www.alphavantage.co/documentation/#dailyadj
[reddit]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/dataflows/vendors/reddit.py
[stocktwits]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/dataflows/vendors/stocktwits.py
[fred]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/dataflows/vendors/fred.py#L167-L255
[polymarket]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/dataflows/vendors/polymarket.py#L86-L144
[files]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/dataflows/files.py
[net]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/dataflows/net.py
[cache-tests]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tests/test_cache_writes.py
[date-tests]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tests/test_tool_date_enforcement.py
[statement-tests]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tests/test_statement_knowledge_time.py
[fresh-tests]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tests/test_ohlcv_latest_bar.py
[memory]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/memory/log.py
[settlement]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/memory/settlement.py
[memory-tests]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tests/test_memory_pointintime.py
[checkpointer]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/graph/checkpointer.py#L19-L99
[checkpoint-tests]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tests/test_checkpoint_resume.py
[reporting]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/reporting.py
[report-html]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/report_html.py
[cli-main]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/cli/main.py
[factory]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tradingagents/llm_clients/factory.py
[stats]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/cli/stats_handler.py
[ci]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/.github/workflows/ci.yml
[ci-run]: https://github.com/TauricResearch/TradingAgents/actions/runs/41812805325
[conftest]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tests/conftest.py#L59-L76
[graph-tests]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/tests/test_graph_end_to_end.py
[release-workflow]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/.github/workflows/release-assets.yml
[docker]: https://github.com/TauricResearch/TradingAgents/blob/9fa1196fffbcfd9de5146d2dd2869df84ab99838/Dockerfile
[rq]: https://www.ricequant.com/doc/rqdata/python/stock-mod
[d24]: ../../decisions/2026-11-09-szse344-factor-comparison.md
[d24-plan]: ../../PLAN/2026-11-09-model-szse344-factor-comparison.md
[d24-prep]: 2026-11-09-model-szse344-factor-comparison-prep.md
[seed-noise]: 2026-11-09-model-szse344-factor-comparison-seed-noise.md
[d19]: ../../decisions/2026-11-03-szse344-model-design.md
[sse-contract]: ../../decisions/2026-11-08-sse340-model-design.md
[sse-search]: 2026-11-08-model-sse340-search.md
[baseline]: 2026-11-08-model-szse344-baseline-registration.md
[shap]: 2026-11-09-model-szse344-collinearity-shap.md
[kronos]: 2026-11-09-kronos-factor-research.md
[inventory]: ../../research/factor-candidates/data-inventory-20261027.md
[families]: ../../research/factor-candidates/README.md
[dimensions]: ../../research/factor-candidates/dimensions.yaml
[event-age]: ../../research/factor-candidates/families/FAM-EVENT-AGE-001.yaml
[event-congestion]: ../../research/factor-candidates/families/FAM-EVENT-CONGESTION-001.yaml
[industry-leadlag]: ../../research/factor-candidates/families/FAM-INDUSTRY-LEADLAG-001.yaml
[gap]: ../../research/factor-candidates/reviews/2026-11-07-batch4c-round21-acceptance.md
[catalog-code]: ../../scripts/validate_factor_candidates.py
[corr-code]: ../../scripts/verify_factor_candidates_batch1b.py
[train-code]: ../../scripts/run_szse344_d19.py
[hac-code]: ../../因子/algobench/src/algobench/ml/szse344_comparison_metrics.py
[server-rules]: ../../AGENT.md
[storage]: ../../docs/agents/storage-lifecycle.md
[compute]: ../../docs/agents/compute-efficiency.md

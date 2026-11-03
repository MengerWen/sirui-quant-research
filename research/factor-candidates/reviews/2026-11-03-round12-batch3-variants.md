# 第12轮：第3批变体登记与公告数据核对（2026-11-03）

本报告只供审核。九族中八族写成42个变体草稿，market层13个、类别变量0个；CLOSEAUC-RESID-002整族因C01口径冲突暂停登记。没有修改族文件、OVERVIEW、README、交易规则摘要或冻结预注册，没有计算因子。完整可复制草稿及逐变体数据依赖在[同名JSON](2026-11-03-round12-batch3-variants.json)。

前置提交`dbd17402e1b2bf1fbdf2a5ba9e4dc4e2ecfb8c15`已在PLAN路径的Git历史中核实，并确认是GitHub main当时`b51b44a267d93f99f5da45eafad9571770fb62b6`的祖先。代码提交`1c246bced7b4d7b85f517486cff11da3eeaa8372`已推送；报告自身的提交由本文件Git历史定位。来源文件内容SHA、各路径最近提交及依据版本见JSON。第11轮审核开头的用户决定、审核人更正和ETF-ARB的parked决定均保留。

## 1. 数量与登记边界

| 族 | 草稿数 | market层 | 类别 | 状态 |
|---|---:|---:|---:|---|
|FAM-AUCTION-IMBALANCE-001|7|0|0|草稿；数据未签收全期|
|FAM-AUCTION-INSTABILITY-001|6|0|0|草稿；数据未签收全期|
|FAM-AUCTION-REVISION-001|5|0|0|草稿；数据未签收全期|
|FAM-ETF-PRESSURE-001|6|0|0|草稿；数据未签收全期|
|FAM-ETF-LEAD-001|3|0|0|草稿；数据未签收全期|
|FAM-BREADTH-CONSTRAINT-001|8|8|0|草稿；数据未签收全期|
|FAM-LIQUIDITY-COMMON-001|5|5|0|草稿；数据未签收全期|
|FAM-LIQCOMMON-INDUSTRY-002|2|0|0|草稿；数据未签收全期|
|FAM-CLOSEAUC-RESID-002|0|0|0|C01暂停|

类别变量清单为空。触板、阻塞、收缩等布尔判据用于构造比例，没有额外展开成类别特征。八族42列都是登记草稿，不能作为计算已获准或数据已就绪的证明。

只登记族原文的主量和已列形式，不展开窗口、方向、分母、标准化的笛卡尔积。cs_rank不单列；market不做cs_rank或industry_relative，也不以换名的raw绕过vs_prior_window/other限制。BREADTH与LIQUIDITY的相邻早盘子窗口形式保留在原文，不登记为本批market变体；仅computed_forms列出的逐日变化、逻辑未提到的，不登记。ETF-LEAD原文明示前日变化，登记同一ETF的bp之差。

ETF-PRESSURE主量已经除ADV，ratio_to_adv不对完全相同的公式再发一个ID；其订单失衡、ETF算法式拆单及与目标股算法方向一致程度虽是原文已有候选，但参数、订单归因和数据均未就绪，不将其归为只需快照的C2交付。ETF-ARB-002不登记；AUCTION-WITHDRAWAL及订单重建最终收盘残余属于第4批。

## 2. 已定规则与需要审核的冲突

每个草稿definition都写入适用规则。T日事件时刻严格早于09:35:00；不提前成09:34，不将09:35:00边界事件纳入。行业为snapshot_date < D−1的最近月末申万一级；industry层不做industry_relative。一般历史20交易日/至少15有效日，自身历史60观测/至少40有效值、样本标准差；族原文另有具体窗口的优先，例如INSTABILITY主量分母明确为过去20个有效交易日。正的规模量先log，有符号量与比例不机械套规模对数。

开盘集合竞价按沪2.4.2、3.3.1、深2.3.2、3.3.1：9:15–9:20接受申报和撤单，9:20–9:25接受申报不接受撤单，9:25一次撮合，9:25–9:30不接受申报。沪市行情称集合竞价虚拟参考价格、虚拟匹配量、虚拟未匹配量（沪5.2.1），深市称集合竞价参考价、匹配量、未匹配量（深5.2.1）。撮合前最后可见状态不是最终撮合结果；实际开盘价和撮合另按沪4.1.1–4.1.2、3.5.2及深4.2.1–4.2.2、3.4.3核对。

**C01：CLOSEAUC-RESID-002暂停。** 第12轮PLAN F2要求T−1 15:00撮合前最后一张快照；第6轮PLAN A5和现有已审核族logic.observation要求撮合后[15:00,15:05)最后一张合格快照，且最新价=收盘价、累计量=240根分钟量合计、盘口不交叉。前者揭示参考价格、匹配量和未匹配量，后者是撮合后盘口；不能把前者称作撮合后残余，也不能默默将F2改成撮合后。按停止条件停在此族，未赋ID，待审核明确。

相关制度保持不变：股票收盘集合竞价14:57–15:00，15:00一次撮合（沪2.4.2、3.3.1；深2.3.2、3.3.1）；申报当日有效（沪3.3.18、深3.3.21），未成交申报不跨日存续；盘后固定价格交易须另报（沪3.7.3、深3.6.3），不能假定普通竞价申报自动延续。第6轮15:00后的四个样本不能替代F2撮合前合同。

## 3. 待定参数

| 编号 | 族 | 待定内容 | 原文位置 |
|---|---|---|---|
|P01|FAM-AUCTION-IMBALANCE-001|未匹配量的ADV和流通规模形式：用股数/历史成交股数，还是按哪一价格换成金额/ADV20或流通市值；族列了形式，但未给单位转换公式。|computed_forms: ratio_to_adv、ratio_to_float_cap|
|P02|FAM-AUCTION-IMBALANCE-001|ratio_to_depth所用盘口的时点、档位、买卖侧、时间聚合和零深度处理；集合竞价不揭示五档，不能把一档匹配量称连续竞价深度。|computed_forms: ratio_to_depth；规则摘要第1节第3条|
|P03|FAM-AUCTION-INSTABILITY-001|符号翻转的参照量是相邻参考价变化还是相对某基准的偏移；零变化如何处理、缺口如何影响计数。|logic.observation 报告b：符号翻转次数|
|P04|FAM-AUCTION-INSTABILITY-001|最后若干帧的帧数或时间长度、价格离散度统计量及量纲。原文未给数值，不能套通用20日替代日内尾段。|logic.observation 报告b：最后若干帧价格离散度|
|P05|FAM-AUCTION-INSTABILITY-001, FAM-AUCTION-REVISION-001|最终成交价偏离的价格中心、统计量、符号和分母；REVISION明确09:24–09:25，但未指明均值/中位数。两族描述可能同义，审核确定归属后再比较，不自行删族或合并。|两族computed_forms_note；REVISION.logic.observation报告b|
|P06|FAM-AUCTION-REVISION-001|单向漂移比例的分子、分母、零价变和反向价变处理，是否沿用INSTABILITY的5秒网格。|logic.observation 报告b：单向漂移比例|
|P07|FAM-ETF-PRESSURE-001|ETF主动买卖成交分类规则、无法分类部分的最低覆盖率；族只要求不强分和保留覆盖率。不得自选tick rule或Lee–Ready。|logic.observation报告a、data[0]|
|P08|FAM-ETF-PRESSURE-001|订单失衡的委托/撤单/存量口径、跨ETF活跃度权重和零成交处理。|logic.observation报告b、computed_forms_note|
|P09|FAM-ETF-PRESSURE-001|ETF算法式拆单方向所用识别量、成熟截止、跨ETF加权及目标股算法方向的一致程度公式；原文未绑定现有列，不能猜列名。|logic.observation报告b、availability.inputs|
|P10|FAM-BREADTH-CONSTRAINT-001|触板率按最新成交价、窗口内曾成交触板还是报价触板；有效集、上/下触板可重叠时差值与合计的含义。不得把触板直接当封板。|computed_forms_note 报告b四个触板候选|
|P11|FAM-BREADTH-CONSTRAINT-001|上限阻塞及触板未锁定的对称性、分母和有效报价判据；原文仅给下限阻塞主量的精确定义。|computed_forms_note 报告a：上限阻塞、触板但未锁定比例|
|P12|FAM-LIQUIDITY-COMMON-001|相对买卖价差的分母及日内聚合统计量；当前/历史价差比、深度比的历史基准统计量。主量五档金额的时间中位数、20/15和10%阈值已定，不能连这些一起列待定。|logic.observation、computed_forms_note报告b|
|P13|FAM-LIQCOMMON-INDUSTRY-002|价差扩大和深度下降的日内统计、单股历史标准化方向，以及两项如何形成原文所称一个共同值。没有授权合成公式，不擅自求和、AND或另拆两个新主量。|logic.observation；computed_forms_note通用规则|
|C01|FAM-CLOSEAUC-RESID-002|F2指定T−1 15:00撮合前末帧；现有已审核族定义及第6轮PLAN A5指定撮合后[15:00,15:05)合格末帧。两者不是同一量；本族暂停登记，待审核消除冲突。|第12轮PLAN F2；族logic.observation；第6轮PLAN A5|

13项参数P01–P13和C01定义冲突均没有自行取值。受影响ID逐项列在JSON的variant_readiness.parameter_ids及第9节草稿中。已有参数不重新列为未定：INSTABILITY的5秒网格、15秒陈旧门、80%覆盖；ETF-LEAD的3秒共同端点、60秒新鲜度、95%权重覆盖及20/15选择；LIQUIDITY主量的20/15、10%阈值和时间中位数。

## 4. 数据就绪

研究期为2024-01-02至2026-10-30，两市都需按字段、交易阶段、股票/ETF范围核对。**目前没有一列取得本批所需全部输入的全期签收。** 数据存在性、样本字段可读、manifest可读和全期可计算分别记录。

| 数据 | 已有原始证据 | 本批缺口 |
|---|---|---|
| 开盘集合竞价9:15–9:25 | 旧3673帧格式核对；本轮四股票日511帧，一档数量相等511、正参考价格同价509，二档双正0、双零2 | 沪市各一张零参考价帧不作有效参考价格；683日逐股字段、网格覆盖未签收 |
| 连续竞价9:30–9:35 | 1a末状态及补窗用于open_valid；本轮四股票日各100帧，一至五档价量均非空且正 | 行数不等于完整网格和原始报价更新时间验收；真实空侧/缺报区分及683日覆盖未签收 |
| T−1收盘集合竞价14:57–15:00 | 本轮四股票日共158帧；旧第6轮末帧样本实际在15:00之后 | 撮合前参考字段不能代替撮合后盘口；683日未签收，C01先澄清 |
| ETF L2 | 本轮159915、510300×07-03/07-06四条当前l2.snapshot请求，在三个指定时窗均0行；旧历史路径也有零行样本 | 所查ETF输入未就绪，不推出全历史/全公司无ETF数据；不扩大查询 |
| 指数index_weights | 第3轮7指数2026-06-30共2042成分样本；当前官方列表10个候选指数都标权重“有” | 没有10指数全期M−2滞后权重签收；2024年1月需2023年11月末或更早最新一条；35月末两指数成分清单不是权重 |
| 行业/日线/状态参考 | 本轮在wangly原生读三份manifest，SHA与原签收相符；行业39月末 | 原manifest不包含本批全部盘口字段、空侧状态或ETF工件；T日不能用全天成交量推定09:35时状态 |

三份原生manifest身份在JSON server_preflight.metadata：1a r02 values `ea8d7e17…`、39月末参考 `1abaae96…`、两指数成分 `a1d39b5c…`。只复核其元数据，不将旧载荷重新标为本批已签收；没有扫描生产缓存或导出公司原始行。新查询只持久保存字段计数和遥测，每个变体的输入、独立阻塞项及完整样本统计在JSON中逐条保留。

新样本如下，行数只证明所查时间窗返回，不等于网格健康或全历史签收。ETF的14:57–15:00仅按时间标记，不套用A股交易阶段名称。

| 日期 | 证券 | 9:15–9:25帧数 | 9:30–9:35帧数 | 14:57–15:00帧数 |
|---|---|---:|---:|---:|
|2026-07-03|000001|60|100|20|
|2026-07-03|159915|0|0|0|
|2026-07-03|600000|195|100|59|
|2026-07-03|510300|0|0|0|
|2026-07-06|000001|60|100|20|
|2026-07-06|159915|0|0|0|
|2026-07-06|600000|196|100|59|
|2026-07-06|510300|0|0|0|

## 5. ETF候选提案

建议只考虑2024-01-01以前已上市的境内A股宽基、行业指数ETF；以2023年日均成交额作为流动性筛选依据，建议宽基≥5亿元、行业≥1亿元。这是待审标准和代表名单，没有冻结，也没有宣称全市场扫描或每指数排名第一。排除债券、货币、黄金、商品和跨境ETF；不引入2024年以后上市的A500产品。

ETF到指数按用户已定的米筐当前映射；本轮表内跟踪对象结合公开产品资料与米筐指数表定位，正式冻结前仍须逐产品核对当前映射。本项目旧小调用只直接核过510300、159915、512800的当前映射。权重始终是index_weights，D在M月只用M−2月末或更早最新一条，不替换为index_weights_ex或PCF。

| ETF | 名称 | 上市日 | 跟踪指数 | 2023日均成交额/亿元 | index_weights支持/样本 |
|---|---|---|---|---:|---|
|510050|华夏上证50ETF|2005-02-23|000016.XSHG|18.4865|文档有/旧单日样本有|
|510300|华泰柏瑞沪深300ETF|2012-05-28|000300.XSHG|30.2653|文档有/旧单日样本有|
|510500|南方中证500ETF|2013-03-15|000905.XSHG|14.9709|文档有/旧单日样本有|
|512100|南方中证1000ETF|2016-11-04|000852.XSHG|12.0394|文档有/旧单日样本有|
|159915|易方达创业板ETF|2011-12-09|399006.XSHE|14.1673|文档有/旧单日样本有|
|588000|华夏科创50ETF|2020-11-16|000688.XSHG|25.8760|文档有/旧单日样本有|
|512800|华宝中证银行ETF|2017-08-03|399986.XSHE|2.1926|文档有/旧单日样本有|
|512880|国泰中证全指证券公司ETF|2016-08-08|399975.XSHE|11.2850|文档有/未调用|
|512480|国联安中证全指半导体产品与设备ETF|2019-06-12|H30184.XSHG|13.0998|文档有/未调用|
|512170|华宝中证医疗ETF|2019-06-17|399989.XSHE|4.8611|文档有/未调用|

年度成交额仅作单位换算后除以242个交易日，没有运行因子。沪市来源为[上交所统计年鉴2024卷](https://www.sse.com.cn/aboutus/publication/yearly/documents/c/10764669/files/d712ddc42b2a460483be185fbbb52ea2.pdf)：PDF第11页给2023年242交易日，第207–217页为基金上市资料，第233、235、237、253页为基金成交金额（百万元）；相邻左页的代码通过相同表格行坐标对应。深市159915来源为[深交所2023年12月ETF成交统计](https://docs.static.szse.cn/www/market/periodical/month/W020240115343587543483.html)的2023全年成交金额34284811.62万元，其上市日期另见[深交所披露的产品资料概要](https://disc.static.szse.cn/download/disc/disk03/finalpage/2026-08-11/52fd60bf-a827-4ebb-a46e-c7249227855e.PDF)。完整年度金额、单位、页码及原件SHA在JSON；这是交易所年度统计口径，未把它冒充Doris逐日成交额实测。

指数支持按[米筐指数、场内基金文档](https://www.ricequant.com/doc/rqdata/python/indices-mod)当前指数表逐项核对；七个旧调用只证明2026-06-30样本，不能推出最早权重日或全期分片已就绪。新增三个行业产品的跟踪对象另核[512880产品报告](https://www.sse.com.cn/disclosure/fund/announcement/c/new/2024-08-30/512880_20240830_C09H.pdf)、[512480产品报告](https://www.sse.com.cn/disclosure/fund/announcement/c/new/2026-01-22/512480_20260122_IWNM.pdf)和[512170产品报告](https://www.sse.com.cn/disclosure/fund/announcement/c/new/2021-04-22/512170_20210422_1.pdf)。名单通过流动性提案标准，仍须数据和映射准入；不会据此开展批量取数。

## 6. 公告数据

已读取[米筐官方get_announcement文档](https://www.ricequant.com/doc/rqdata/python/stock-mod#get-announcement-获取公司公告数据)并核对第3、4轮原始凭证。返回表列出info_date（发布日期）和create_tm（入库时间），没有独立首次公开分钟时点字段。旧接口样本还含rice_create_tm，但没有首发语义确认；不能因为时间精确到秒，就把入库时刻当公开时刻。

| 字段 | 精度与证据 | 能否用于首次公开分钟年龄 |
|---|---|---|
| info_date | 官方类型pandas.Timestamp，语义为发布日期；第3轮9条均00:00，日精度 | 不能；00:00不是实际公开时刻 |
| create_tm | 官方称入库时间；官方示例与旧样本有时分秒 | 不能当首次公开时间；只用于用户已批准的create_tm<T日09:35可用门 |
| rice_create_tm | 第3轮实际客户端和返回曾有，样本秒精度；当前公告返回表未列 | 未证实首发语义，不当首发时间 |

官方接口未给as-of参数、历史版本ID或历史记录不改写承诺，故首次发布后是否被覆盖仍为to_check。一次或几次小调用只能比较当次字段和有限记录，不足以证明历史永不改写。文档2022年示例、第3轮000001/2026-04-30的9条、第4轮300只股票的三个日期，只覆盖所列样本，不证明全期、全市场无缺报。

**新米筐调用0次，wenjie访问0次。** 已有项目原始记录表明米筐只在wenjie配置，而沪市续算仍在运行；按用户约束，本轮未接入。新版本全字段、事件身份和历史改写策略的小调用复验留待wenjie续算结束后，最多5次、每次单日几只股票；本报告不将这一项记为完成。没有把预计11月4日11:00当实际完成信号。

以后登记：EVENT-AGE可以沿已批准的info_date交易日年龄、create_tm严格早于T日09:35的保守日期规格，EVENT-CONGESTION可以沿已批准的前一交易日至当日日期窗口；两者仍需全期覆盖、当时可见版本及去重合同，分钟首发规格不能登记。本轮两族都不登记。它们的logic.observation已按日期改写，但computed_forms_note仍留有分钟首发/前日15:00窗口文字，列为以后改族时需统一的事项，不重开或改动用户已定规则。

## 7. 建议补充交易规则摘要

1. 补充ETF逐品种及按版本的时段表，明确2023版沪市基金13:00–15:00连续竞价及其收盘价口径（沪2.4.2、4.1.3；摘要第9节已有差异），不能把A股14:57–15:00收盘集合竞价复制给全部历史ETF。
2. 补充ETF申报最小价位、价格限制/有效申报价格范围及跟踪指数相关条件；现摘要第3节的A股0.01元及主板10%不能直接当ETF规则。条款须从对应版本原文取得后补，不在本报告猜数值。
3. ETF回转交易按两所3.1.4–3.1.5区分；本轮国内股票ETF名单不因ETF名称自动视为当日回转。
4. 补充ETF二级成交、基金申购赎回与篮子对冲的区别、指数披露权重不等于当日PCF；具体业务条款尚需专门规则原文，不据成交压力声称已发生申赎。
5. C01应先澄清撮合前参考字段和撮合后盘口的不同观测对象，再确定CLOSEAUC最后可见版。撮合14:57–15:00/15:00一次（沪2.4.2、3.3.1；深2.3.2、3.3.1）、当日有效（沪3.3.18、深3.3.21）及盘后另报（沪3.7.3、深3.6.3）保留。

每族所涉条款在JSON families.rules与下方草稿中列明。以上只写建议，没有改docs/trading-rules.md。2024-01-02至2026-07-03按2023修订版、2026-07-06起按2026版；基金、科创板及风险警示等差异沿摘要第9节，不把股票规则直接外推到ETF。

## 8. 验证、资源与产物

新代码只在`check_factor_candidates_batch3.py`和同名batch3测试中。函数级复用评核见JSON reuse：直接调用原目录校验器、QueryPlan.for_research、external_gateway/event_time_sql、有界页、账户共享SQL和既有事件钟恢复函数；旧preflight的固定规模、字节预算及科学身份不适用于本轮，没有照搬。新增消费函数只核字段存在和参考字段格式，不计算因子。

Windows测试每轮前均只读检查无其他pytest，使用scripts/run_windows_pytest.py与任务专属basetemp，最终11/11通过（2.87秒，隔离入口墙钟4.123秒，无超时）。实际42个草稿在仓库外目录副本内挂载，用原校验器检查通过：72维度、64族；未修改真实族目录。其中17列没有新增待定参数，25列涉及P01–P13；两组都仍缺全期输入签收。校验与测试的原始凭证、共享校验器SHA见JSON validation。

模型线独占结束后，在wangly通过资源和系统盘准入，默认环境COMPLETE与锁SHA一致，启动前无其他业务scope。本轮入口执行已推送的`1c246bce…`，detached临时检出为`/tmp/wangly-fc-round12-f-01a1a09c`；wangly常规main保持688a37a9…，没有更新或中断其他任务。完整启动前验收范围在JSON preflight_matrix；先前等待记录保留，不作为实际查询耗时。

实际8条单日l2.snapshot查询，按两市各1股、1ETF×2026-07-03/07-06固定样本串行取数；总1069行、314453字节，没有分页重试。共享SQL上限2，实际串行；1核guard、2GiB内存上限。每页2万行/8MiB/60秒，入口硬上限10次尝试，本轮没有用完后再扩样。米筐调用0、wenjie访问0。

本机SSH实际运行区间为2026-11-03 **17:37:40.481–17:37:48.689（北京时间）**，查询在此区间内完成；服务器原始业务时刻为17:38:59.923–17:39:05.818，原始钟约快79秒，二者分别保留，未改行情事件钟或系统钟。样本循环5.895秒，含解释器启动的业务6.698秒，guard墙钟7.021秒、CPU0.681秒、平均有效0.097核、内存峰值113152000字节、swap/OOM为0，正常退出0。此为小规模IO字段核对，没有可扩到16核的CPU重阶段，也不外推全期性能。

唯一服务器证据根`/home/wangly/.local/state/sirui/fc-round12-batch3-20261103-01a1a09c`保留79412字节，含查询统计、资源身份和清理凭证；S3新增0、原始公司行落盘0。guard原字节已复制并完整SHA回读到该根的guard-record-batch3.json，迁移侧车记录原临时路径；历史指针保留，不冒充原路径仍有效。临时检出经无未保存成果、无独有提交、无进程引用和本scope/timer退出核对后，以普通git worktree remove删除，路径及注册均消失。删除前12055文件逻辑788695930字节、分配块816852992字节，属于tmpfs热空间，不记成ext4或S3释放。

数据未就绪项按PLAN F停止条件保留，不做批量取数；待定参数不补默认值，C01不擅自选版本。公告新调用受wenjie保护约束延期。未触碰其他会话的工作区、队列或输出。

本地任务目录为`D:/MG/_TaskRuntime/sirui/factor-candidates-round12-batch3-20261103-01a1a09c`，预算64MiB/3000文件，2026-11-04复查。唯一正式结论是Git内报告与JSON；官方年鉴/网页原件保存一份并带SHA，供本轮审核回查。已逐项核对内容与用途，普通删除377个合成/副本/到期日志及字节码/一次性生成文件、74个空目录，删除逻辑字节3,204,962；NTFS物理分配差未测。所有目标实际消失，官方原件SHA保持一致；最终保留量及恢复依据在JSON local_artifacts。未创建本地worktree；服务器临时检出已清理，没有强制删除或权限修改。

## 9. 可复制变体草稿

以下与JSON families[].variants逐字同源。带P编号的是尚未取值的登记草稿，须先审核补齐；不能直接进入预注册。computed_form只取README允许值，未引入新族字段或可选值。

### FAM-AUCTION-IMBALANCE-001

涉及条款：沪2.4.2、3.3.1、5.2.1、3.5.2、4.1.1–4.1.2；深2.3.2、3.3.1、5.2.1、3.4.3、4.2.1–4.2.2。

| ID | 名称 | 形式 | 待定参数 |
|---|---|---|---|
|VAR-AUCTION-IMBALANCE-001-01|末帧相对未匹配量|raw|无新增待定参数|
|VAR-AUCTION-IMBALANCE-001-02|末帧未匹配量/ADV|ratio_to_adv|P01|
|VAR-AUCTION-IMBALANCE-001-03|末帧未匹配量/流通规模|ratio_to_float_cap|P01|
|VAR-AUCTION-IMBALANCE-001-04|末帧未匹配量/盘口深度|ratio_to_depth|P02|
|VAR-AUCTION-IMBALANCE-001-05|末帧主量行业相对|industry_relative|无新增待定参数|
|VAR-AUCTION-IMBALANCE-001-06|末帧主量自身历史标准化|ts_zscore_own_history|无新增待定参数|
|VAR-AUCTION-IMBALANCE-001-07|末帧未匹配量/最终匹配量|other|无新增待定参数|

```yaml
variants:
- variant_id: VAR-AUCTION-IMBALANCE-001-01
  family_id: FAM-AUCTION-IMBALANCE-001
  definition: T日09:25撮合前最后可见状态的U/(M+abs(U))，买正卖负；分母0缺失，M>0且买二卖二均0时为0。 开盘集合竞价9:15–9:20接受申报和撤单，9:20–9:25接受申报、不接受撤单，9:25一次撮合，9:25–9:30不接受申报。沪市称集合竞价虚拟参考价格、虚拟匹配量、虚拟未匹配量（沪5.2.1）；深市称集合竞价参考价、匹配量、未匹配量（深5.2.1）。一档同价同量为参考价格和匹配量M，买二量减卖二量为带符号未匹配量U；二档两侧均零表示U=0，不把空值当零。撮合前最后一张快照只称撮合前最后可见状态，不当最终撮合结果。依据沪2.4.2、3.3.1、深2.3.2、3.3.1及两所5.2.1；实际开盘价另按沪4.1.1–4.1.2、3.5.2和深4.2.1–4.2.2、3.4.3。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。
  inputs:
  - Doris l2.snapshot T日[09:15,09:25)事件时刻和来源身份、bid_price_1/ask_price_1、bid_qty_1/ask_qty_1、bid_qty_2/ask_qty_2
  - 历史同窗快照：只用T−1及以前；原始钟按已核source_time_basis与run_id恢复
  computed_form: raw
  basis: research/factor-candidates/families/FAM-AUCTION-IMBALANCE-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-AUCTION-IMBALANCE-001-02
  family_id: FAM-AUCTION-IMBALANCE-001
  definition: 同一末帧U按族列出的ratio_to_adv登记；保留正负方向，ADV截止T−1、20交易日/至少15有效日，金额与股数的统一单位按P01待审。 开盘集合竞价9:15–9:20接受申报和撤单，9:20–9:25接受申报、不接受撤单，9:25一次撮合，9:25–9:30不接受申报。沪市称集合竞价虚拟参考价格、虚拟匹配量、虚拟未匹配量（沪5.2.1）；深市称集合竞价参考价、匹配量、未匹配量（深5.2.1）。一档同价同量为参考价格和匹配量M，买二量减卖二量为带符号未匹配量U；二档两侧均零表示U=0，不把空值当零。撮合前最后一张快照只称撮合前最后可见状态，不当最终撮合结果。依据沪2.4.2、3.3.1、深2.3.2、3.3.1及两所5.2.1；实际开盘价另按沪4.1.1–4.1.2、3.5.2和深4.2.1–4.2.2、3.4.3。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。 未定项P01按本报告待定参数表交审核，未赋默认值。
  inputs:
  - Doris l2.snapshot T日[09:15,09:25)事件时刻和来源身份、bid_price_1/ask_price_1、bid_qty_1/ask_qty_1、bid_qty_2/ask_qty_2
  - 历史同窗快照：只用T−1及以前；原始钟按已核source_time_basis与run_id恢复
  - T−20至T−1同口径日成交量额及必要参考价格
  computed_form: ratio_to_adv
  basis: research/factor-candidates/families/FAM-AUCTION-IMBALANCE-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-AUCTION-IMBALANCE-001-03
  family_id: FAM-AUCTION-IMBALANCE-001
  definition: 同一末帧U按族列出的ratio_to_float_cap登记；流通规模使用09:35前已知的PIT股本或市值，分母非正则缺失，单位及估值价按P01待审。 开盘集合竞价9:15–9:20接受申报和撤单，9:20–9:25接受申报、不接受撤单，9:25一次撮合，9:25–9:30不接受申报。沪市称集合竞价虚拟参考价格、虚拟匹配量、虚拟未匹配量（沪5.2.1）；深市称集合竞价参考价、匹配量、未匹配量（深5.2.1）。一档同价同量为参考价格和匹配量M，买二量减卖二量为带符号未匹配量U；二档两侧均零表示U=0，不把空值当零。撮合前最后一张快照只称撮合前最后可见状态，不当最终撮合结果。依据沪2.4.2、3.3.1、深2.3.2、3.3.1及两所5.2.1；实际开盘价另按沪4.1.1–4.1.2、3.5.2和深4.2.1–4.2.2、3.4.3。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。 未定项P01按本报告待定参数表交审核，未赋默认值。
  inputs:
  - Doris l2.snapshot T日[09:15,09:25)事件时刻和来源身份、bid_price_1/ask_price_1、bid_qty_1/ask_qty_1、bid_qty_2/ask_qty_2
  - 历史同窗快照：只用T−1及以前；原始钟按已核source_time_basis与run_id恢复
  - 截至T日09:35前已知的流通股本/流通市值与公司行动参考
  computed_form: ratio_to_float_cap
  basis: research/factor-candidates/families/FAM-AUCTION-IMBALANCE-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-AUCTION-IMBALANCE-001-04
  family_id: FAM-AUCTION-IMBALANCE-001
  definition: 同一末帧U相对盘口深度的尺度形式；集合竞价不揭示五档，不能把匹配量冒充连续竞价盘口深度。参考盘口使用哪一日、哪一窗口、档位和买卖侧均按P02待审，全部参考信息须在T日09:35前已知。 开盘集合竞价9:15–9:20接受申报和撤单，9:20–9:25接受申报、不接受撤单，9:25一次撮合，9:25–9:30不接受申报。沪市称集合竞价虚拟参考价格、虚拟匹配量、虚拟未匹配量（沪5.2.1）；深市称集合竞价参考价、匹配量、未匹配量（深5.2.1）。一档同价同量为参考价格和匹配量M，买二量减卖二量为带符号未匹配量U；二档两侧均零表示U=0，不把空值当零。撮合前最后一张快照只称撮合前最后可见状态，不当最终撮合结果。依据沪2.4.2、3.3.1、深2.3.2、3.3.1及两所5.2.1；实际开盘价另按沪4.1.1–4.1.2、3.5.2和深4.2.1–4.2.2、3.4.3。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。 未定项P02按本报告待定参数表交审核，未赋默认值。
  inputs:
  - Doris l2.snapshot T日[09:15,09:25)事件时刻和来源身份、bid_price_1/ask_price_1、bid_qty_1/ask_qty_1、bid_qty_2/ask_qty_2
  - 历史同窗快照：只用T−1及以前；原始钟按已核source_time_basis与run_id恢复
  - 09:35前已知的参考盘口；交易日、窗口、侧别和档位均待P02，不先绑定为T日盘口
  computed_form: ratio_to_depth
  basis: research/factor-candidates/families/FAM-AUCTION-IMBALANCE-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-AUCTION-IMBALANCE-001-05
  family_id: FAM-AUCTION-IMBALANCE-001
  definition: T日09:25撮合前最后可见状态的U/(M+abs(U))，买正卖负；分母0缺失，M>0且买二卖二均0时为0。 再计算当日行业相对值。 开盘集合竞价9:15–9:20接受申报和撤单，9:20–9:25接受申报、不接受撤单，9:25一次撮合，9:25–9:30不接受申报。沪市称集合竞价虚拟参考价格、虚拟匹配量、虚拟未匹配量（沪5.2.1）；深市称集合竞价参考价、匹配量、未匹配量（深5.2.1）。一档同价同量为参考价格和匹配量M，买二量减卖二量为带符号未匹配量U；二档两侧均零表示U=0，不把空值当零。撮合前最后一张快照只称撮合前最后可见状态，不当最终撮合结果。依据沪2.4.2、3.3.1、深2.3.2、3.3.1及两所5.2.1；实际开盘价另按沪4.1.1–4.1.2、3.5.2和深4.2.1–4.2.2、3.4.3。 行业用快照日期早于D−1的最近月末申万一级映射；行业相对减去剔除本股后至少5个其他有效成员的中位数；industry层不做industry_relative。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。
  inputs:
  - Doris l2.snapshot T日[09:15,09:25)事件时刻和来源身份、bid_price_1/ask_price_1、bid_qty_1/ask_qty_1、bid_qty_2/ask_qty_2
  - 历史同窗快照：只用T−1及以前；原始钟按已核source_time_basis与run_id恢复
  - 严格滞后的月末申万一级映射
  computed_form: industry_relative
  basis: research/factor-candidates/families/FAM-AUCTION-IMBALANCE-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-AUCTION-IMBALANCE-001-06
  family_id: FAM-AUCTION-IMBALANCE-001
  definition: T日09:25撮合前最后可见状态的U/(M+abs(U))，买正卖负；分母0缺失，M>0且买二卖二均0时为0。 再按同口径历史标准化。 开盘集合竞价9:15–9:20接受申报和撤单，9:20–9:25接受申报、不接受撤单，9:25一次撮合，9:25–9:30不接受申报。沪市称集合竞价虚拟参考价格、虚拟匹配量、虚拟未匹配量（沪5.2.1）；深市称集合竞价参考价、匹配量、未匹配量（深5.2.1）。一档同价同量为参考价格和匹配量M，买二量减卖二量为带符号未匹配量U；二档两侧均零表示U=0，不把空值当零。撮合前最后一张快照只称撮合前最后可见状态，不当最终撮合结果。依据沪2.4.2、3.3.1、深2.3.2、3.3.1及两所5.2.1；实际开盘价另按沪4.1.1–4.1.2、3.5.2和深4.2.1–4.2.2、3.4.3。 自身历史标准化对当前主量，使用此前60个同口径观测、至少40个有效值和样本标准差；标准差为零则缺失。有符号量和比例不取对数；正的金额、深度等规模量先取自然对数。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。
  inputs:
  - Doris l2.snapshot T日[09:15,09:25)事件时刻和来源身份、bid_price_1/ask_price_1、bid_qty_1/ask_qty_1、bid_qty_2/ask_qty_2
  - 历史同窗快照：只用T−1及以前；原始钟按已核source_time_basis与run_id恢复
  computed_form: ts_zscore_own_history
  basis: research/factor-candidates/families/FAM-AUCTION-IMBALANCE-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-AUCTION-IMBALANCE-001-07
  family_id: FAM-AUCTION-IMBALANCE-001
  definition: U除以实际开盘集合竞价最终匹配量；后者取09:25开盘集合竞价成交的合计，不取末帧M。最终匹配量为0、无可识别竞价成交或字段未签收时缺失；不把主量改成最终残余。 开盘集合竞价9:15–9:20接受申报和撤单，9:20–9:25接受申报、不接受撤单，9:25一次撮合，9:25–9:30不接受申报。沪市称集合竞价虚拟参考价格、虚拟匹配量、虚拟未匹配量（沪5.2.1）；深市称集合竞价参考价、匹配量、未匹配量（深5.2.1）。一档同价同量为参考价格和匹配量M，买二量减卖二量为带符号未匹配量U；二档两侧均零表示U=0，不把空值当零。撮合前最后一张快照只称撮合前最后可见状态，不当最终撮合结果。依据沪2.4.2、3.3.1、深2.3.2、3.3.1及两所5.2.1；实际开盘价另按沪4.1.1–4.1.2、3.5.2和深4.2.1–4.2.2、3.4.3。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。
  inputs:
  - Doris l2.snapshot T日[09:15,09:25)事件时刻和来源身份、bid_price_1/ask_price_1、bid_qty_1/ask_qty_1、bid_qty_2/ask_qty_2
  - 历史同窗快照：只用T−1及以前；原始钟按已核source_time_basis与run_id恢复
  - Doris l2.trade T日开盘集合竞价实际成交合计；沪市发布时戳可能晚于09:25:00，不用过窄一秒窗口
  computed_form: other
  basis: research/factor-candidates/families/FAM-AUCTION-IMBALANCE-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
```

### FAM-AUCTION-INSTABILITY-001

涉及条款：沪2.4.2、3.3.1、5.2.1、3.5.2、4.1.1–4.1.2；深2.3.2、3.3.1、5.2.1、3.4.3、4.2.1–4.2.2。

| ID | 名称 | 形式 | 待定参数 |
|---|---|---|---|
|VAR-AUCTION-INSTABILITY-001-01|主反复程度|raw|无新增待定参数|
|VAR-AUCTION-INSTABILITY-001-02|主反复程度行业相对|industry_relative|无新增待定参数|
|VAR-AUCTION-INSTABILITY-001-03|主反复程度自身历史标准化|ts_zscore_own_history|无新增待定参数|
|VAR-AUCTION-INSTABILITY-001-04|竞价符号翻转次数|other|P03|
|VAR-AUCTION-INSTABILITY-001-05|最后若干帧价格离散度|other|P04|
|VAR-AUCTION-INSTABILITY-001-06|最终价偏离|other|P05|

```yaml
variants:
- variant_id: VAR-AUCTION-INSTABILITY-001-01
  family_id: FAM-AUCTION-INSTABILITY-001
  definition: 将T日09:20至09:25之前有效参考价格按5秒网格向后对齐，网格只用其之前且不陈旧于15秒的报价；相邻价变绝对值之和减首尾净变绝对值，以起始参考价换算bp，再除以此前20个有效交易日同窗、各自以起始参考价换算的总绝对价变中位数。覆盖<80%、中间缺口>15秒、历史分母0时缺失；实际竞价成交价不重复采样；单边平稳变化为0。 开盘集合竞价9:15–9:20接受申报和撤单，9:20–9:25接受申报、不接受撤单，9:25一次撮合，9:25–9:30不接受申报。沪市称集合竞价虚拟参考价格、虚拟匹配量、虚拟未匹配量（沪5.2.1）；深市称集合竞价参考价、匹配量、未匹配量（深5.2.1）。一档同价同量为参考价格和匹配量M，买二量减卖二量为带符号未匹配量U；二档两侧均零表示U=0，不把空值当零。撮合前最后一张快照只称撮合前最后可见状态，不当最终撮合结果。依据沪2.4.2、3.3.1、深2.3.2、3.3.1及两所5.2.1；实际开盘价另按沪4.1.1–4.1.2、3.5.2和深4.2.1–4.2.2、3.4.3。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。
  inputs:
  - Doris l2.snapshot T日[09:15,09:25)事件时刻和来源身份、bid_price_1/ask_price_1、bid_qty_1/ask_qty_1、bid_qty_2/ask_qty_2
  - 历史同窗快照：只用T−1及以前；原始钟按已核source_time_basis与run_id恢复
  - 截至T−1过去20个有效交易日09:20至09:25之前的同窗参考价格；实际开盘价只作独立终点核验
  computed_form: raw
  basis: research/factor-candidates/families/FAM-AUCTION-INSTABILITY-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-AUCTION-INSTABILITY-001-02
  family_id: FAM-AUCTION-INSTABILITY-001
  definition: 将T日09:20至09:25之前有效参考价格按5秒网格向后对齐，网格只用其之前且不陈旧于15秒的报价；相邻价变绝对值之和减首尾净变绝对值，以起始参考价换算bp，再除以此前20个有效交易日同窗、各自以起始参考价换算的总绝对价变中位数。覆盖<80%、中间缺口>15秒、历史分母0时缺失；实际竞价成交价不重复采样；单边平稳变化为0。 对主量作行业相对。 开盘集合竞价9:15–9:20接受申报和撤单，9:20–9:25接受申报、不接受撤单，9:25一次撮合，9:25–9:30不接受申报。沪市称集合竞价虚拟参考价格、虚拟匹配量、虚拟未匹配量（沪5.2.1）；深市称集合竞价参考价、匹配量、未匹配量（深5.2.1）。一档同价同量为参考价格和匹配量M，买二量减卖二量为带符号未匹配量U；二档两侧均零表示U=0，不把空值当零。撮合前最后一张快照只称撮合前最后可见状态，不当最终撮合结果。依据沪2.4.2、3.3.1、深2.3.2、3.3.1及两所5.2.1；实际开盘价另按沪4.1.1–4.1.2、3.5.2和深4.2.1–4.2.2、3.4.3。 行业用快照日期早于D−1的最近月末申万一级映射；行业相对减去剔除本股后至少5个其他有效成员的中位数；industry层不做industry_relative。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。
  inputs:
  - Doris l2.snapshot T日[09:15,09:25)事件时刻和来源身份、bid_price_1/ask_price_1、bid_qty_1/ask_qty_1、bid_qty_2/ask_qty_2
  - 历史同窗快照：只用T−1及以前；原始钟按已核source_time_basis与run_id恢复
  - 截至T−1过去20个有效交易日09:20至09:25之前的同窗参考价格；实际开盘价只作独立终点核验
  - 严格滞后的月末申万一级映射
  computed_form: industry_relative
  basis: research/factor-candidates/families/FAM-AUCTION-INSTABILITY-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-AUCTION-INSTABILITY-001-03
  family_id: FAM-AUCTION-INSTABILITY-001
  definition: 将T日09:20至09:25之前有效参考价格按5秒网格向后对齐，网格只用其之前且不陈旧于15秒的报价；相邻价变绝对值之和减首尾净变绝对值，以起始参考价换算bp，再除以此前20个有效交易日同窗、各自以起始参考价换算的总绝对价变中位数。覆盖<80%、中间缺口>15秒、历史分母0时缺失；实际竞价成交价不重复采样；单边平稳变化为0。 对主量作自身历史标准化；该比率不是正规模金额，不先取对数。 开盘集合竞价9:15–9:20接受申报和撤单，9:20–9:25接受申报、不接受撤单，9:25一次撮合，9:25–9:30不接受申报。沪市称集合竞价虚拟参考价格、虚拟匹配量、虚拟未匹配量（沪5.2.1）；深市称集合竞价参考价、匹配量、未匹配量（深5.2.1）。一档同价同量为参考价格和匹配量M，买二量减卖二量为带符号未匹配量U；二档两侧均零表示U=0，不把空值当零。撮合前最后一张快照只称撮合前最后可见状态，不当最终撮合结果。依据沪2.4.2、3.3.1、深2.3.2、3.3.1及两所5.2.1；实际开盘价另按沪4.1.1–4.1.2、3.5.2和深4.2.1–4.2.2、3.4.3。 自身历史标准化对当前主量，使用此前60个同口径观测、至少40个有效值和样本标准差；标准差为零则缺失。有符号量和比例不取对数；正的金额、深度等规模量先取自然对数。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。
  inputs:
  - Doris l2.snapshot T日[09:15,09:25)事件时刻和来源身份、bid_price_1/ask_price_1、bid_qty_1/ask_qty_1、bid_qty_2/ask_qty_2
  - 历史同窗快照：只用T−1及以前；原始钟按已核source_time_basis与run_id恢复
  - 截至T−1过去20个有效交易日09:20至09:25之前的同窗参考价格；实际开盘价只作独立终点核验
  computed_form: ts_zscore_own_history
  basis: research/factor-candidates/families/FAM-AUCTION-INSTABILITY-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-AUCTION-INSTABILITY-001-04
  family_id: FAM-AUCTION-INSTABILITY-001
  definition: T日09:20至09:25之前参考价格序列的符号翻转次数；不混入9:25实际成交价，翻转参照、零变化和缺口处理依P03。 开盘集合竞价9:15–9:20接受申报和撤单，9:20–9:25接受申报、不接受撤单，9:25一次撮合，9:25–9:30不接受申报。沪市称集合竞价虚拟参考价格、虚拟匹配量、虚拟未匹配量（沪5.2.1）；深市称集合竞价参考价、匹配量、未匹配量（深5.2.1）。一档同价同量为参考价格和匹配量M，买二量减卖二量为带符号未匹配量U；二档两侧均零表示U=0，不把空值当零。撮合前最后一张快照只称撮合前最后可见状态，不当最终撮合结果。依据沪2.4.2、3.3.1、深2.3.2、3.3.1及两所5.2.1；实际开盘价另按沪4.1.1–4.1.2、3.5.2和深4.2.1–4.2.2、3.4.3。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。 未定项P03按本报告待定参数表交审核，未赋默认值。
  inputs:
  - Doris l2.snapshot T日[09:15,09:25)事件时刻和来源身份、bid_price_1/ask_price_1、bid_qty_1/ask_qty_1、bid_qty_2/ask_qty_2
  - 历史同窗快照：只用T−1及以前；原始钟按已核source_time_basis与run_id恢复
  - 截至T−1过去20个有效交易日09:20至09:25之前的同窗参考价格；实际开盘价只作独立终点核验
  computed_form: other
  basis: research/factor-candidates/families/FAM-AUCTION-INSTABILITY-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-AUCTION-INSTABILITY-001-05
  family_id: FAM-AUCTION-INSTABILITY-001
  definition: T日09:25撮合前最后若干帧参考价格的离散度；尾段长度、统计量和量纲依P04，不能用固定20日替代日内参数。 开盘集合竞价9:15–9:20接受申报和撤单，9:20–9:25接受申报、不接受撤单，9:25一次撮合，9:25–9:30不接受申报。沪市称集合竞价虚拟参考价格、虚拟匹配量、虚拟未匹配量（沪5.2.1）；深市称集合竞价参考价、匹配量、未匹配量（深5.2.1）。一档同价同量为参考价格和匹配量M，买二量减卖二量为带符号未匹配量U；二档两侧均零表示U=0，不把空值当零。撮合前最后一张快照只称撮合前最后可见状态，不当最终撮合结果。依据沪2.4.2、3.3.1、深2.3.2、3.3.1及两所5.2.1；实际开盘价另按沪4.1.1–4.1.2、3.5.2和深4.2.1–4.2.2、3.4.3。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。 未定项P04按本报告待定参数表交审核，未赋默认值。
  inputs:
  - Doris l2.snapshot T日[09:15,09:25)事件时刻和来源身份、bid_price_1/ask_price_1、bid_qty_1/ask_qty_1、bid_qty_2/ask_qty_2
  - 历史同窗快照：只用T−1及以前；原始钟按已核source_time_basis与run_id恢复
  - 截至T−1过去20个有效交易日09:20至09:25之前的同窗参考价格；实际开盘价只作独立终点核验
  computed_form: other
  basis: research/factor-candidates/families/FAM-AUCTION-INSTABILITY-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-AUCTION-INSTABILITY-001-06
  family_id: FAM-AUCTION-INSTABILITY-001
  definition: 族computed_forms_note明确列出的最终价偏离；最终实际开盘价与撮合前价格的差异不是末帧最终匹配量，具体价格中心、分母和方向依P05。 开盘集合竞价9:15–9:20接受申报和撤单，9:20–9:25接受申报、不接受撤单，9:25一次撮合，9:25–9:30不接受申报。沪市称集合竞价虚拟参考价格、虚拟匹配量、虚拟未匹配量（沪5.2.1）；深市称集合竞价参考价、匹配量、未匹配量（深5.2.1）。一档同价同量为参考价格和匹配量M，买二量减卖二量为带符号未匹配量U；二档两侧均零表示U=0，不把空值当零。撮合前最后一张快照只称撮合前最后可见状态，不当最终撮合结果。依据沪2.4.2、3.3.1、深2.3.2、3.3.1及两所5.2.1；实际开盘价另按沪4.1.1–4.1.2、3.5.2和深4.2.1–4.2.2、3.4.3。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。 未定项P05按本报告待定参数表交审核，未赋默认值。
  inputs:
  - Doris l2.snapshot T日[09:15,09:25)事件时刻和来源身份、bid_price_1/ask_price_1、bid_qty_1/ask_qty_1、bid_qty_2/ask_qty_2
  - 历史同窗快照：只用T−1及以前；原始钟按已核source_time_basis与run_id恢复
  - 截至T−1过去20个有效交易日09:20至09:25之前的同窗参考价格；实际开盘价只作独立终点核验
  - T日09:35前已形成的实际开盘集合竞价成交价
  computed_form: other
  basis: research/factor-candidates/families/FAM-AUCTION-INSTABILITY-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
```

### FAM-AUCTION-REVISION-001

涉及条款：沪2.4.2、3.3.1、5.2.1、3.5.2、4.1.1–4.1.2；深2.3.2、3.3.1、5.2.1、3.4.3、4.2.1–4.2.2。

| ID | 名称 | 形式 | 待定参数 |
|---|---|---|---|
|VAR-AUCTION-REVISION-001-01|竞价后段修正bp|raw|无新增待定参数|
|VAR-AUCTION-REVISION-001-02|竞价后段修正行业相对|industry_relative|无新增待定参数|
|VAR-AUCTION-REVISION-001-03|竞价后段修正自身历史标准化|ts_zscore_own_history|无新增待定参数|
|VAR-AUCTION-REVISION-001-04|单向漂移比例|other|P06|
|VAR-AUCTION-REVISION-001-05|最终价相对09:24–09:25中心偏离|other|P05|

```yaml
variants:
- variant_id: VAR-AUCTION-REVISION-001-01
  family_id: FAM-AUCTION-REVISION-001
  definition: 以T日09:20之后30秒内第一帧有效参考价格P0为起点，以已确认09:25开盘集合竞价成交价Popen为终点，计算10000*(Popen/P0−1)，向上为正；无有效起点、无实际竞价成交或字段语义不明则缺失，不用最终价相对前收替代。 开盘集合竞价9:15–9:20接受申报和撤单，9:20–9:25接受申报、不接受撤单，9:25一次撮合，9:25–9:30不接受申报。沪市称集合竞价虚拟参考价格、虚拟匹配量、虚拟未匹配量（沪5.2.1）；深市称集合竞价参考价、匹配量、未匹配量（深5.2.1）。一档同价同量为参考价格和匹配量M，买二量减卖二量为带符号未匹配量U；二档两侧均零表示U=0，不把空值当零。撮合前最后一张快照只称撮合前最后可见状态，不当最终撮合结果。依据沪2.4.2、3.3.1、深2.3.2、3.3.1及两所5.2.1；实际开盘价另按沪4.1.1–4.1.2、3.5.2和深4.2.1–4.2.2、3.4.3。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。
  inputs:
  - Doris l2.snapshot T日[09:15,09:25)事件时刻和来源身份、bid_price_1/ask_price_1、bid_qty_1/ask_qty_1、bid_qty_2/ask_qty_2
  - 历史同窗快照：只用T−1及以前；原始钟按已核source_time_basis与run_id恢复
  - T日09:20后30秒内首个有效参考价格及09:25实际开盘集合竞价成交价，均事件时刻<09:35:00
  computed_form: raw
  basis: research/factor-candidates/families/FAM-AUCTION-REVISION-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-AUCTION-REVISION-001-02
  family_id: FAM-AUCTION-REVISION-001
  definition: 以T日09:20之后30秒内第一帧有效参考价格P0为起点，以已确认09:25开盘集合竞价成交价Popen为终点，计算10000*(Popen/P0−1)，向上为正；无有效起点、无实际竞价成交或字段语义不明则缺失，不用最终价相对前收替代。 对主量作行业相对。 开盘集合竞价9:15–9:20接受申报和撤单，9:20–9:25接受申报、不接受撤单，9:25一次撮合，9:25–9:30不接受申报。沪市称集合竞价虚拟参考价格、虚拟匹配量、虚拟未匹配量（沪5.2.1）；深市称集合竞价参考价、匹配量、未匹配量（深5.2.1）。一档同价同量为参考价格和匹配量M，买二量减卖二量为带符号未匹配量U；二档两侧均零表示U=0，不把空值当零。撮合前最后一张快照只称撮合前最后可见状态，不当最终撮合结果。依据沪2.4.2、3.3.1、深2.3.2、3.3.1及两所5.2.1；实际开盘价另按沪4.1.1–4.1.2、3.5.2和深4.2.1–4.2.2、3.4.3。 行业用快照日期早于D−1的最近月末申万一级映射；行业相对减去剔除本股后至少5个其他有效成员的中位数；industry层不做industry_relative。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。
  inputs:
  - Doris l2.snapshot T日[09:15,09:25)事件时刻和来源身份、bid_price_1/ask_price_1、bid_qty_1/ask_qty_1、bid_qty_2/ask_qty_2
  - 历史同窗快照：只用T−1及以前；原始钟按已核source_time_basis与run_id恢复
  - T日09:20后30秒内首个有效参考价格及09:25实际开盘集合竞价成交价，均事件时刻<09:35:00
  - 严格滞后的月末申万一级映射
  computed_form: industry_relative
  basis: research/factor-candidates/families/FAM-AUCTION-REVISION-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-AUCTION-REVISION-001-03
  family_id: FAM-AUCTION-REVISION-001
  definition: 以T日09:20之后30秒内第一帧有效参考价格P0为起点，以已确认09:25开盘集合竞价成交价Popen为终点，计算10000*(Popen/P0−1)，向上为正；无有效起点、无实际竞价成交或字段语义不明则缺失，不用最终价相对前收替代。 截至T−1同口径序列标准化。 开盘集合竞价9:15–9:20接受申报和撤单，9:20–9:25接受申报、不接受撤单，9:25一次撮合，9:25–9:30不接受申报。沪市称集合竞价虚拟参考价格、虚拟匹配量、虚拟未匹配量（沪5.2.1）；深市称集合竞价参考价、匹配量、未匹配量（深5.2.1）。一档同价同量为参考价格和匹配量M，买二量减卖二量为带符号未匹配量U；二档两侧均零表示U=0，不把空值当零。撮合前最后一张快照只称撮合前最后可见状态，不当最终撮合结果。依据沪2.4.2、3.3.1、深2.3.2、3.3.1及两所5.2.1；实际开盘价另按沪4.1.1–4.1.2、3.5.2和深4.2.1–4.2.2、3.4.3。 自身历史标准化对当前主量，使用此前60个同口径观测、至少40个有效值和样本标准差；标准差为零则缺失。有符号量和比例不取对数；正的金额、深度等规模量先取自然对数。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。
  inputs:
  - Doris l2.snapshot T日[09:15,09:25)事件时刻和来源身份、bid_price_1/ask_price_1、bid_qty_1/ask_qty_1、bid_qty_2/ask_qty_2
  - 历史同窗快照：只用T−1及以前；原始钟按已核source_time_basis与run_id恢复
  - T日09:20后30秒内首个有效参考价格及09:25实际开盘集合竞价成交价，均事件时刻<09:35:00
  computed_form: ts_zscore_own_history
  basis: research/factor-candidates/families/FAM-AUCTION-REVISION-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-AUCTION-REVISION-001-04
  family_id: FAM-AUCTION-REVISION-001
  definition: T日09:20至09:25之前参考价格路径的单向漂移比例；分子、分母、零价变及是否沿用5秒网格依P06。 开盘集合竞价9:15–9:20接受申报和撤单，9:20–9:25接受申报、不接受撤单，9:25一次撮合，9:25–9:30不接受申报。沪市称集合竞价虚拟参考价格、虚拟匹配量、虚拟未匹配量（沪5.2.1）；深市称集合竞价参考价、匹配量、未匹配量（深5.2.1）。一档同价同量为参考价格和匹配量M，买二量减卖二量为带符号未匹配量U；二档两侧均零表示U=0，不把空值当零。撮合前最后一张快照只称撮合前最后可见状态，不当最终撮合结果。依据沪2.4.2、3.3.1、深2.3.2、3.3.1及两所5.2.1；实际开盘价另按沪4.1.1–4.1.2、3.5.2和深4.2.1–4.2.2、3.4.3。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。 未定项P06按本报告待定参数表交审核，未赋默认值。
  inputs:
  - Doris l2.snapshot T日[09:15,09:25)事件时刻和来源身份、bid_price_1/ask_price_1、bid_qty_1/ask_qty_1、bid_qty_2/ask_qty_2
  - 历史同窗快照：只用T−1及以前；原始钟按已核source_time_basis与run_id恢复
  - T日09:20后30秒内首个有效参考价格及09:25实际开盘集合竞价成交价，均事件时刻<09:35:00
  computed_form: other
  basis: research/factor-candidates/families/FAM-AUCTION-REVISION-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-AUCTION-REVISION-001-05
  family_id: FAM-AUCTION-REVISION-001
  definition: 实际开盘集合竞价成交价相对T日[09:24,09:25)参考价格中心的偏离，中心统计量、方向和分母依P05。 开盘集合竞价9:15–9:20接受申报和撤单，9:20–9:25接受申报、不接受撤单，9:25一次撮合，9:25–9:30不接受申报。沪市称集合竞价虚拟参考价格、虚拟匹配量、虚拟未匹配量（沪5.2.1）；深市称集合竞价参考价、匹配量、未匹配量（深5.2.1）。一档同价同量为参考价格和匹配量M，买二量减卖二量为带符号未匹配量U；二档两侧均零表示U=0，不把空值当零。撮合前最后一张快照只称撮合前最后可见状态，不当最终撮合结果。依据沪2.4.2、3.3.1、深2.3.2、3.3.1及两所5.2.1；实际开盘价另按沪4.1.1–4.1.2、3.5.2和深4.2.1–4.2.2、3.4.3。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。 未定项P05按本报告待定参数表交审核，未赋默认值。
  inputs:
  - Doris l2.snapshot T日[09:15,09:25)事件时刻和来源身份、bid_price_1/ask_price_1、bid_qty_1/ask_qty_1、bid_qty_2/ask_qty_2
  - 历史同窗快照：只用T−1及以前；原始钟按已核source_time_basis与run_id恢复
  - T日09:20后30秒内首个有效参考价格及09:25实际开盘集合竞价成交价，均事件时刻<09:35:00
  computed_form: other
  basis: research/factor-candidates/families/FAM-AUCTION-REVISION-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
```

### FAM-ETF-PRESSURE-001

涉及条款：股票连续竞价：沪2.4.2、3.3.1，深2.3.2、3.3.1；即时行情两所5.2.2；ETF的2023/2026时段差异：摘要第9节沪2.4.2、4.1.3；回转品种见两所3.1.4–3.1.5，不外推全部ETF为T+0。

| ID | 名称 | 形式 | 待定参数 |
|---|---|---|---|
|VAR-ETF-PRESSURE-001-01|主动成交映射压力/ADV|raw|P07|
|VAR-ETF-PRESSURE-001-02|映射压力行业相对|industry_relative|P07|
|VAR-ETF-PRESSURE-001-03|映射压力自身历史标准化|ts_zscore_own_history|P07|
|VAR-ETF-PRESSURE-001-04|ETF订单失衡映射方向|other|P08|
|VAR-ETF-PRESSURE-001-05|ETF算法式拆单映射方向|other|P08,P09|
|VAR-ETF-PRESSURE-001-06|ETF篮子方向与目标股算法方向一致程度|other|P07,P08,P09|

```yaml
variants:
- variant_id: VAR-ETF-PRESSURE-001-01
  family_id: FAM-ETF-PRESSURE-001
  definition: 对各ETF在T日[09:30,09:35)的主动买入成交金额减主动卖出金额，逐成交只计一次，按个股在跟踪指数滞后权重加权求和，再除个股截至T−1的20日平均成交额、至少15有效日；分类不明成交不强分且保留覆盖率，P07决定分类与覆盖门。股票确定不属于任何覆盖ETF时为0，成分历史未知时缺失；指数权重只映射披露暴露，不是已确认股票母单或当日PCF量。 ETF到跟踪指数用米筐当前映射，仅限2024年以前上市的主要宽基和行业ETF；名单本轮只提案。D在M月，跟踪指数index_weights只用M−2月末或更早的最新一条，不用当前权重回填，不把指数权重当申赎清单。 股票连续竞价时段按沪2.4.2、3.3.1、深2.3.2、3.3.1；BBO与五档行情按两所5.2.2。研究中的[09:30:00,09:35:00)是连续竞价的一段，不另起交易阶段名称。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。 未定项P07按本报告待定参数表交审核，未赋默认值。
  inputs:
  - 米筐当前ETF→指数映射；仅2024年前上市候选ETF，名单待审核
  - 跟踪指数index_weights历史权重：M−2月末或更早的最新一条；需有效日期和可恢复快照
  - ETF和成分股票T日事件时刻<09:35:00的行情；现有股票/指数1m封存不等于ETF L2就绪
  - Doris ETF l2.trade [09:30,09:35)逐成交身份、价格、数量及当时可见方向/报价；T−1以前20/15股票ADV
  computed_form: raw
  basis: research/factor-candidates/families/FAM-ETF-PRESSURE-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-ETF-PRESSURE-001-02
  family_id: FAM-ETF-PRESSURE-001
  definition: 对各ETF在T日[09:30,09:35)的主动买入成交金额减主动卖出金额，逐成交只计一次，按个股在跟踪指数滞后权重加权求和，再除个股截至T−1的20日平均成交额、至少15有效日；分类不明成交不强分且保留覆盖率，P07决定分类与覆盖门。股票确定不属于任何覆盖ETF时为0，成分历史未知时缺失；指数权重只映射披露暴露，不是已确认股票母单或当日PCF量。 再算主量行业相对。 ETF到跟踪指数用米筐当前映射，仅限2024年以前上市的主要宽基和行业ETF；名单本轮只提案。D在M月，跟踪指数index_weights只用M−2月末或更早的最新一条，不用当前权重回填，不把指数权重当申赎清单。 股票连续竞价时段按沪2.4.2、3.3.1、深2.3.2、3.3.1；BBO与五档行情按两所5.2.2。研究中的[09:30:00,09:35:00)是连续竞价的一段，不另起交易阶段名称。 行业用快照日期早于D−1的最近月末申万一级映射；行业相对减去剔除本股后至少5个其他有效成员的中位数；industry层不做industry_relative。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。 未定项P07按本报告待定参数表交审核，未赋默认值。
  inputs:
  - 米筐当前ETF→指数映射；仅2024年前上市候选ETF，名单待审核
  - 跟踪指数index_weights历史权重：M−2月末或更早的最新一条；需有效日期和可恢复快照
  - ETF和成分股票T日事件时刻<09:35:00的行情；现有股票/指数1m封存不等于ETF L2就绪
  - Doris ETF l2.trade [09:30,09:35)逐成交身份、价格、数量及当时可见方向/报价；T−1以前20/15股票ADV
  - 严格滞后的月末申万一级映射
  computed_form: industry_relative
  basis: research/factor-candidates/families/FAM-ETF-PRESSURE-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-ETF-PRESSURE-001-03
  family_id: FAM-ETF-PRESSURE-001
  definition: 对各ETF在T日[09:30,09:35)的主动买入成交金额减主动卖出金额，逐成交只计一次，按个股在跟踪指数滞后权重加权求和，再除个股截至T−1的20日平均成交额、至少15有效日；分类不明成交不强分且保留覆盖率，P07决定分类与覆盖门。股票确定不属于任何覆盖ETF时为0，成分历史未知时缺失；指数权重只映射披露暴露，不是已确认股票母单或当日PCF量。 再按同口径历史标准化，不对有符号压力取对数。 ETF到跟踪指数用米筐当前映射，仅限2024年以前上市的主要宽基和行业ETF；名单本轮只提案。D在M月，跟踪指数index_weights只用M−2月末或更早的最新一条，不用当前权重回填，不把指数权重当申赎清单。 股票连续竞价时段按沪2.4.2、3.3.1、深2.3.2、3.3.1；BBO与五档行情按两所5.2.2。研究中的[09:30:00,09:35:00)是连续竞价的一段，不另起交易阶段名称。 自身历史标准化对当前主量，使用此前60个同口径观测、至少40个有效值和样本标准差；标准差为零则缺失。有符号量和比例不取对数；正的金额、深度等规模量先取自然对数。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。 未定项P07按本报告待定参数表交审核，未赋默认值。
  inputs:
  - 米筐当前ETF→指数映射；仅2024年前上市候选ETF，名单待审核
  - 跟踪指数index_weights历史权重：M−2月末或更早的最新一条；需有效日期和可恢复快照
  - ETF和成分股票T日事件时刻<09:35:00的行情；现有股票/指数1m封存不等于ETF L2就绪
  - Doris ETF l2.trade [09:30,09:35)逐成交身份、价格、数量及当时可见方向/报价；T−1以前20/15股票ADV
  computed_form: ts_zscore_own_history
  basis: research/factor-candidates/families/FAM-ETF-PRESSURE-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-ETF-PRESSURE-001-04
  family_id: FAM-ETF-PRESSURE-001
  definition: 族报告b明确的ETF订单失衡，按个股在ETF中的滞后权重×ETF同窗成交活跃度加权映射；订单失衡、活跃度和跨ETF归一方案依P08。 ETF到跟踪指数用米筐当前映射，仅限2024年以前上市的主要宽基和行业ETF；名单本轮只提案。D在M月，跟踪指数index_weights只用M−2月末或更早的最新一条，不用当前权重回填，不把指数权重当申赎清单。 股票连续竞价时段按沪2.4.2、3.3.1、深2.3.2、3.3.1；BBO与五档行情按两所5.2.2。研究中的[09:30:00,09:35:00)是连续竞价的一段，不另起交易阶段名称。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。 未定项P08按本报告待定参数表交审核，未赋默认值。
  inputs:
  - 米筐当前ETF→指数映射；仅2024年前上市候选ETF，名单待审核
  - 跟踪指数index_weights历史权重：M−2月末或更早的最新一条；需有效日期和可恢复快照
  - ETF和成分股票T日事件时刻<09:35:00的行情；现有股票/指数1m封存不等于ETF L2就绪
  - Doris ETF l2.trade [09:30,09:35)逐成交身份、价格、数量及当时可见方向/报价；T−1以前20/15股票ADV
  - ETF同窗逐笔委托、撤单、成交及必要盘口；不可由股票分钟线替代
  computed_form: other
  basis: research/factor-candidates/families/FAM-ETF-PRESSURE-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-ETF-PRESSURE-001-05
  family_id: FAM-ETF-PRESSURE-001
  definition: 族报告b明确的ETF算法式拆单方向，按个股在ETF中的滞后权重×ETF同窗活跃度映射；ETF识别量及成熟截止依P09，活动度依P08，不把快照直接认作算法母单。 ETF到跟踪指数用米筐当前映射，仅限2024年以前上市的主要宽基和行业ETF；名单本轮只提案。D在M月，跟踪指数index_weights只用M−2月末或更早的最新一条，不用当前权重回填，不把指数权重当申赎清单。 股票连续竞价时段按沪2.4.2、3.3.1、深2.3.2、3.3.1；BBO与五档行情按两所5.2.2。研究中的[09:30:00,09:35:00)是连续竞价的一段，不另起交易阶段名称。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。 未定项P08,P09按本报告待定参数表交审核，未赋默认值。
  inputs:
  - 米筐当前ETF→指数映射；仅2024年前上市候选ETF，名单待审核
  - 跟踪指数index_weights历史权重：M−2月末或更早的最新一条；需有效日期和可恢复快照
  - ETF和成分股票T日事件时刻<09:35:00的行情；现有股票/指数1m封存不等于ETF L2就绪
  - Doris ETF l2.trade [09:30,09:35)逐成交身份、价格、数量及当时可见方向/报价；T−1以前20/15股票ADV
  - ETF [09:30,09:35)订单级算法归因工件；尚无签收
  computed_form: other
  basis: research/factor-candidates/families/FAM-ETF-PRESSURE-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-ETF-PRESSURE-001-06
  family_id: FAM-ETF-PRESSURE-001
  definition: 族报告b明确的ETF隐含篮子方向与目标股算法方向的一致程度；篮子组成、两边方向取值和一致程度映射依P09，活动度依P08。不预先指定相关系数或方向乘积。 ETF到跟踪指数用米筐当前映射，仅限2024年以前上市的主要宽基和行业ETF；名单本轮只提案。D在M月，跟踪指数index_weights只用M−2月末或更早的最新一条，不用当前权重回填，不把指数权重当申赎清单。 股票连续竞价时段按沪2.4.2、3.3.1、深2.3.2、3.3.1；BBO与五档行情按两所5.2.2。研究中的[09:30:00,09:35:00)是连续竞价的一段，不另起交易阶段名称。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。 未定项P07,P08,P09按本报告待定参数表交审核，未赋默认值。
  inputs:
  - 米筐当前ETF→指数映射；仅2024年前上市候选ETF，名单待审核
  - 跟踪指数index_weights历史权重：M−2月末或更早的最新一条；需有效日期和可恢复快照
  - ETF和成分股票T日事件时刻<09:35:00的行情；现有股票/指数1m封存不等于ETF L2就绪
  - Doris ETF l2.trade [09:30,09:35)逐成交身份、价格、数量及当时可见方向/报价；T−1以前20/15股票ADV
  - 目标股T日[09:30,09:35)算法方向及其现有列/成熟合同；本轮不猜列名
  computed_form: other
  basis: research/factor-candidates/families/FAM-ETF-PRESSURE-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
```

### FAM-ETF-LEAD-001

涉及条款：股票连续竞价：沪2.4.2、3.3.1，深2.3.2、3.3.1；即时行情两所5.2.2；ETF的2023/2026时段差异：摘要第9节沪2.4.2、4.1.3；回转品种见两所3.1.4–3.1.5，不外推全部ETF为T+0。

| ID | 名称 | 形式 | 待定参数 |
|---|---|---|---|
|VAR-ETF-LEAD-001-01|ETF相对篮子领先bp|raw|无新增待定参数|
|VAR-ETF-LEAD-001-02|领先bp自身历史标准化|ts_zscore_own_history|无新增待定参数|
|VAR-ETF-LEAD-001-03|领先bp相对前日变化|change_vs_prev_day|无新增待定参数|

```yaml
variants:
- variant_id: VAR-ETF-LEAD-001-01
  family_id: FAM-ETF-LEAD-001
  definition: 统一用有效双边报价中点；起点为09:31:00前最近已见快照，终点为严格早于09:35:00的最后共同可用3秒网格。10000*(ETF简单收益−成分股简单收益按固定滞后指数权重的加权均值)。两端都有新鲜报价的成分权重/完整已知权重至少95%，覆盖部分重新归一，缺失成分不填零；各端点距原始报价更新时间≤60秒。个股选截至T−1过去20交易日开盘五分钟平均成交额最大所属ETF，至少15有效日，并列取代码最小者；未知成分/权重或无共同新鲜端点则缺失。 ETF到跟踪指数用米筐当前映射，仅限2024年以前上市的主要宽基和行业ETF；名单本轮只提案。D在M月，跟踪指数index_weights只用M−2月末或更早的最新一条，不用当前权重回填，不把指数权重当申赎清单。 股票连续竞价时段按沪2.4.2、3.3.1、深2.3.2、3.3.1；BBO与五档行情按两所5.2.2。研究中的[09:30:00,09:35:00)是连续竞价的一段，不另起交易阶段名称。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。
  inputs:
  - 米筐当前ETF→指数映射；仅2024年前上市候选ETF，名单待审核
  - 跟踪指数index_weights历史权重：M−2月末或更早的最新一条；需有效日期和可恢复快照
  - ETF和成分股票T日事件时刻<09:35:00的行情；现有股票/指数1m封存不等于ETF L2就绪
  - Doris官方快照ETF与成分股票有效双边bid1/ask1及其真实更新时间；T−1以前20日开盘五分钟ETF成交额、至少15有效日
  computed_form: raw
  basis: research/factor-candidates/families/FAM-ETF-LEAD-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-ETF-LEAD-001-02
  family_id: FAM-ETF-LEAD-001
  definition: 统一用有效双边报价中点；起点为09:31:00前最近已见快照，终点为严格早于09:35:00的最后共同可用3秒网格。10000*(ETF简单收益−成分股简单收益按固定滞后指数权重的加权均值)。两端都有新鲜报价的成分权重/完整已知权重至少95%，覆盖部分重新归一，缺失成分不填零；各端点距原始报价更新时间≤60秒。个股选截至T−1过去20交易日开盘五分钟平均成交额最大所属ETF，至少15有效日，并列取代码最小者；未知成分/权重或无共同新鲜端点则缺失。 固定本日选择的ETF回看其同口径历史，不让ETF映射切换产生伪变化。 ETF到跟踪指数用米筐当前映射，仅限2024年以前上市的主要宽基和行业ETF；名单本轮只提案。D在M月，跟踪指数index_weights只用M−2月末或更早的最新一条，不用当前权重回填，不把指数权重当申赎清单。 股票连续竞价时段按沪2.4.2、3.3.1、深2.3.2、3.3.1；BBO与五档行情按两所5.2.2。研究中的[09:30:00,09:35:00)是连续竞价的一段，不另起交易阶段名称。 自身历史标准化对当前主量，使用此前60个同口径观测、至少40个有效值和样本标准差；标准差为零则缺失。有符号量和比例不取对数；正的金额、深度等规模量先取自然对数。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。
  inputs:
  - 米筐当前ETF→指数映射；仅2024年前上市候选ETF，名单待审核
  - 跟踪指数index_weights历史权重：M−2月末或更早的最新一条；需有效日期和可恢复快照
  - ETF和成分股票T日事件时刻<09:35:00的行情；现有股票/指数1m封存不等于ETF L2就绪
  - Doris官方快照ETF与成分股票有效双边bid1/ask1及其真实更新时间；T−1以前20日开盘五分钟ETF成交额、至少15有效日
  computed_form: ts_zscore_own_history
  basis: research/factor-candidates/families/FAM-ETF-LEAD-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-ETF-LEAD-001-03
  family_id: FAM-ETF-LEAD-001
  definition: 统一用有效双边报价中点；起点为09:31:00前最近已见快照，终点为严格早于09:35:00的最后共同可用3秒网格。10000*(ETF简单收益−成分股简单收益按固定滞后指数权重的加权均值)。两端都有新鲜报价的成分权重/完整已知权重至少95%，覆盖部分重新归一，缺失成分不填零；各端点距原始报价更新时间≤60秒。个股选截至T−1过去20交易日开盘五分钟平均成交额最大所属ETF，至少15有效日，并列取代码最小者；未知成分/权重或无共同新鲜端点则缺失。 固定本日选定ETF计算本日与前一交易日的同口径bp之差，两日任一缺失则缺失；有符号收益差不取对数差。 ETF到跟踪指数用米筐当前映射，仅限2024年以前上市的主要宽基和行业ETF；名单本轮只提案。D在M月，跟踪指数index_weights只用M−2月末或更早的最新一条，不用当前权重回填，不把指数权重当申赎清单。 股票连续竞价时段按沪2.4.2、3.3.1、深2.3.2、3.3.1；BBO与五档行情按两所5.2.2。研究中的[09:30:00,09:35:00)是连续竞价的一段，不另起交易阶段名称。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。
  inputs:
  - 米筐当前ETF→指数映射；仅2024年前上市候选ETF，名单待审核
  - 跟踪指数index_weights历史权重：M−2月末或更早的最新一条；需有效日期和可恢复快照
  - ETF和成分股票T日事件时刻<09:35:00的行情；现有股票/指数1m封存不等于ETF L2就绪
  - Doris官方快照ETF与成分股票有效双边bid1/ask1及其真实更新时间；T−1以前20日开盘五分钟ETF成交额、至少15有效日
  computed_form: change_vs_prev_day
  basis: research/factor-candidates/families/FAM-ETF-LEAD-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
```

### FAM-BREADTH-CONSTRAINT-001

涉及条款：沪2.4.2、3.3.1、5.2.2，深2.3.2、3.3.1、5.2.2；实际价格限制：沪3.3.13、3.3.17、4.3.3及科创板2023版6.1.6/2026版6.6；深3.3.14–3.3.15、3.3.19、4.4.3；停牌沪4.2.5–4.2.7、深4.3.5–4.3.6；风险警示及未股改特别安排见摘要第3、9节。

| ID | 名称 | 形式 | 待定参数 |
|---|---|---|---|
|VAR-BREADTH-CONSTRAINT-001-01|跌停阻塞比例|raw|无新增待定参数|
|VAR-BREADTH-CONSTRAINT-001-02|跌停阻塞比例自身历史标准化|ts_zscore_own_history|无新增待定参数|
|VAR-BREADTH-CONSTRAINT-001-03|涨停触板率|raw|P10|
|VAR-BREADTH-CONSTRAINT-001-04|跌停触板率|raw|P10|
|VAR-BREADTH-CONSTRAINT-001-05|涨跌触板率之差|raw|P10|
|VAR-BREADTH-CONSTRAINT-001-06|涨跌触板率合计|raw|P10|
|VAR-BREADTH-CONSTRAINT-001-07|上限阻塞比例|raw|P11|
|VAR-BREADTH-CONSTRAINT-001-08|触板但未锁定比例|raw|P10,P11|

```yaml
variants:
- variant_id: VAR-BREADTH-CONSTRAINT-001-01
  family_id: FAM-BREADTH-CONSTRAINT-001
  definition: 对T−1已确定沪深A股池，在T日[09:34:00,09:35:00)固定3秒网格，计算卖一价=当日真实跌停价、卖一量>0且买侧无可成交报价的股票数/同网格行情有效且存在价格下限的可交易股票数，再取网格均值。真实空买侧须能和缺报区分；停牌、无价格下限、缺报不记未跌停；有效覆盖不足90%则缺失，保存有效股票数和网格覆盖率。 连续竞价使用固定3秒网格，最多前填两个正常发布间隔；市场/行业聚合有效覆盖至少90%，停牌、封板、无涨跌幅限制及缺报按本量的有效集分别处理，缺报不当正常行情。 股票连续竞价时段按沪2.4.2、3.3.1、深2.3.2、3.3.1；BBO与五档行情按两所5.2.2。研究中的[09:30:00,09:35:00)是连续竞价的一段，不另起交易阶段名称。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。
  inputs:
  - Doris l2.snapshot股票[09:30,09:35)事件时刻、来源身份、有效双边/空侧状态及一至五档价量；历史同窗止于T−1
  - T−1确定的沪深A股池；T日09:35前已知交易状态、板块及真实涨跌幅限制价格；不以T日全天成交量推定当时状态
  computed_form: raw
  basis: research/factor-candidates/families/FAM-BREADTH-CONSTRAINT-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-BREADTH-CONSTRAINT-001-02
  family_id: FAM-BREADTH-CONSTRAINT-001
  definition: 对T−1已确定沪深A股池，在T日[09:34:00,09:35:00)固定3秒网格，计算卖一价=当日真实跌停价、卖一量>0且买侧无可成交报价的股票数/同网格行情有效且存在价格下限的可交易股票数，再取网格均值。真实空买侧须能和缺报区分；停牌、无价格下限、缺报不记未跌停；有效覆盖不足90%则缺失，保存有效股票数和网格覆盖率。 对比例作自身历史标准化；市场层每天全沪深A股同值，不作截面标准化。 连续竞价使用固定3秒网格，最多前填两个正常发布间隔；市场/行业聚合有效覆盖至少90%，停牌、封板、无涨跌幅限制及缺报按本量的有效集分别处理，缺报不当正常行情。 股票连续竞价时段按沪2.4.2、3.3.1、深2.3.2、3.3.1；BBO与五档行情按两所5.2.2。研究中的[09:30:00,09:35:00)是连续竞价的一段，不另起交易阶段名称。 自身历史标准化对当前主量，使用此前60个同口径观测、至少40个有效值和样本标准差；标准差为零则缺失。有符号量和比例不取对数；正的金额、深度等规模量先取自然对数。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。
  inputs:
  - Doris l2.snapshot股票[09:30,09:35)事件时刻、来源身份、有效双边/空侧状态及一至五档价量；历史同窗止于T−1
  - T−1确定的沪深A股池；T日09:35前已知交易状态、板块及真实涨跌幅限制价格；不以T日全天成交量推定当时状态
  computed_form: ts_zscore_own_history
  basis: research/factor-candidates/families/FAM-BREADTH-CONSTRAINT-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-BREADTH-CONSTRAINT-001-03
  family_id: FAM-BREADTH-CONSTRAINT-001
  definition: 报告b明确列出的上涨边界触板统计，使用当日真实限制价格和09:35前信息；触板事件定义、窗口和有效集依P10；不与报告a跌停阻塞主量相加相减。 连续竞价使用固定3秒网格，最多前填两个正常发布间隔；市场/行业聚合有效覆盖至少90%，停牌、封板、无涨跌幅限制及缺报按本量的有效集分别处理，缺报不当正常行情。 股票连续竞价时段按沪2.4.2、3.3.1、深2.3.2、3.3.1；BBO与五档行情按两所5.2.2。研究中的[09:30:00,09:35:00)是连续竞价的一段，不另起交易阶段名称。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。 未定项P10按本报告待定参数表交审核，未赋默认值。
  inputs:
  - Doris l2.snapshot股票[09:30,09:35)事件时刻、来源身份、有效双边/空侧状态及一至五档价量；历史同窗止于T−1
  - T−1确定的沪深A股池；T日09:35前已知交易状态、板块及真实涨跌幅限制价格；不以T日全天成交量推定当时状态
  computed_form: raw
  basis: research/factor-candidates/families/FAM-BREADTH-CONSTRAINT-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-BREADTH-CONSTRAINT-001-04
  family_id: FAM-BREADTH-CONSTRAINT-001
  definition: 报告b明确列出的下跌边界触板统计，使用当日真实限制价格和09:35前信息；触板事件定义、窗口和有效集依P10；不与报告a跌停阻塞主量相加相减。 连续竞价使用固定3秒网格，最多前填两个正常发布间隔；市场/行业聚合有效覆盖至少90%，停牌、封板、无涨跌幅限制及缺报按本量的有效集分别处理，缺报不当正常行情。 股票连续竞价时段按沪2.4.2、3.3.1、深2.3.2、3.3.1；BBO与五档行情按两所5.2.2。研究中的[09:30:00,09:35:00)是连续竞价的一段，不另起交易阶段名称。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。 未定项P10按本报告待定参数表交审核，未赋默认值。
  inputs:
  - Doris l2.snapshot股票[09:30,09:35)事件时刻、来源身份、有效双边/空侧状态及一至五档价量；历史同窗止于T−1
  - T−1确定的沪深A股池；T日09:35前已知交易状态、板块及真实涨跌幅限制价格；不以T日全天成交量推定当时状态
  computed_form: raw
  basis: research/factor-candidates/families/FAM-BREADTH-CONSTRAINT-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-BREADTH-CONSTRAINT-001-05
  family_id: FAM-BREADTH-CONSTRAINT-001
  definition: 报告b明确列出的上涨触板率减下跌触板率触板统计，使用当日真实限制价格和09:35前信息；触板事件定义、窗口和有效集依P10；不与报告a跌停阻塞主量相加相减。 连续竞价使用固定3秒网格，最多前填两个正常发布间隔；市场/行业聚合有效覆盖至少90%，停牌、封板、无涨跌幅限制及缺报按本量的有效集分别处理，缺报不当正常行情。 股票连续竞价时段按沪2.4.2、3.3.1、深2.3.2、3.3.1；BBO与五档行情按两所5.2.2。研究中的[09:30:00,09:35:00)是连续竞价的一段，不另起交易阶段名称。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。 未定项P10按本报告待定参数表交审核，未赋默认值。
  inputs:
  - Doris l2.snapshot股票[09:30,09:35)事件时刻、来源身份、有效双边/空侧状态及一至五档价量；历史同窗止于T−1
  - T−1确定的沪深A股池；T日09:35前已知交易状态、板块及真实涨跌幅限制价格；不以T日全天成交量推定当时状态
  computed_form: raw
  basis: research/factor-candidates/families/FAM-BREADTH-CONSTRAINT-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-BREADTH-CONSTRAINT-001-06
  family_id: FAM-BREADTH-CONSTRAINT-001
  definition: 报告b明确列出的上涨触板率加下跌触板率触板统计，使用当日真实限制价格和09:35前信息；触板事件定义、窗口和有效集依P10；不与报告a跌停阻塞主量相加相减。 连续竞价使用固定3秒网格，最多前填两个正常发布间隔；市场/行业聚合有效覆盖至少90%，停牌、封板、无涨跌幅限制及缺报按本量的有效集分别处理，缺报不当正常行情。 股票连续竞价时段按沪2.4.2、3.3.1、深2.3.2、3.3.1；BBO与五档行情按两所5.2.2。研究中的[09:30:00,09:35:00)是连续竞价的一段，不另起交易阶段名称。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。 未定项P10按本报告待定参数表交审核，未赋默认值。
  inputs:
  - Doris l2.snapshot股票[09:30,09:35)事件时刻、来源身份、有效双边/空侧状态及一至五档价量；历史同窗止于T−1
  - T−1确定的沪深A股池；T日09:35前已知交易状态、板块及真实涨跌幅限制价格；不以T日全天成交量推定当时状态
  computed_form: raw
  basis: research/factor-candidates/families/FAM-BREADTH-CONSTRAINT-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-BREADTH-CONSTRAINT-001-07
  family_id: FAM-BREADTH-CONSTRAINT-001
  definition: 报告a明确的上限阻塞比例，作为约束方向变体单独保留，不继承下限阻塞主量的负方向；对称判据和有效集依P11。 连续竞价使用固定3秒网格，最多前填两个正常发布间隔；市场/行业聚合有效覆盖至少90%，停牌、封板、无涨跌幅限制及缺报按本量的有效集分别处理，缺报不当正常行情。 股票连续竞价时段按沪2.4.2、3.3.1、深2.3.2、3.3.1；BBO与五档行情按两所5.2.2。研究中的[09:30:00,09:35:00)是连续竞价的一段，不另起交易阶段名称。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。 未定项P11按本报告待定参数表交审核，未赋默认值。
  inputs:
  - Doris l2.snapshot股票[09:30,09:35)事件时刻、来源身份、有效双边/空侧状态及一至五档价量；历史同窗止于T−1
  - T−1确定的沪深A股池；T日09:35前已知交易状态、板块及真实涨跌幅限制价格；不以T日全天成交量推定当时状态
  computed_form: raw
  basis: research/factor-candidates/families/FAM-BREADTH-CONSTRAINT-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-BREADTH-CONSTRAINT-001-08
  family_id: FAM-BREADTH-CONSTRAINT-001
  definition: 报告a明确的触板但未锁定比例，触板和锁定是两个判据，不能以报价缺失代替空侧；触板依P10，锁定和分母依P11。 连续竞价使用固定3秒网格，最多前填两个正常发布间隔；市场/行业聚合有效覆盖至少90%，停牌、封板、无涨跌幅限制及缺报按本量的有效集分别处理，缺报不当正常行情。 股票连续竞价时段按沪2.4.2、3.3.1、深2.3.2、3.3.1；BBO与五档行情按两所5.2.2。研究中的[09:30:00,09:35:00)是连续竞价的一段，不另起交易阶段名称。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。 未定项P10,P11按本报告待定参数表交审核，未赋默认值。
  inputs:
  - Doris l2.snapshot股票[09:30,09:35)事件时刻、来源身份、有效双边/空侧状态及一至五档价量；历史同窗止于T−1
  - T−1确定的沪深A股池；T日09:35前已知交易状态、板块及真实涨跌幅限制价格；不以T日全天成交量推定当时状态
  computed_form: raw
  basis: research/factor-candidates/families/FAM-BREADTH-CONSTRAINT-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
```

### FAM-LIQUIDITY-COMMON-001

涉及条款：沪2.4.2、3.3.1、5.2.2，深2.3.2、3.3.1、5.2.2；实际价格限制：沪3.3.13、3.3.17、4.3.3及科创板2023版6.1.6/2026版6.6；深3.3.14–3.3.15、3.3.19、4.4.3；停牌沪4.2.5–4.2.7、深4.3.5–4.3.6；风险警示及未股改特别安排见摘要第3、9节。

| ID | 名称 | 形式 | 待定参数 |
|---|---|---|---|
|VAR-LIQUIDITY-COMMON-001-01|五档深度收缩股票比例|raw|无新增待定参数|
|VAR-LIQUIDITY-COMMON-001-02|深度收缩比例自身历史标准化|ts_zscore_own_history|无新增待定参数|
|VAR-LIQUIDITY-COMMON-001-03|价差异常股票比例|raw|P12|
|VAR-LIQUIDITY-COMMON-001-04|各股相对价差比的截面中位数|raw|P12|
|VAR-LIQUIDITY-COMMON-001-05|各股深度比的截面中位数|raw|P12|

```yaml
variants:
- variant_id: VAR-LIQUIDITY-COMMON-001-01
  family_id: FAM-LIQUIDITY-COMMON-001
  definition: 每股T日[09:30,09:35)有效3秒网格的双边前五档挂单金额之和取时间中位数；与截至T−1前20交易日、至少15有效日同窗深度的线性插值10%分位比较，低于阈值记收缩；主量=收缩股票数/行情有效、非封板、历史足够股票数。覆盖至少90%，不与价差异常作AND或乘积。 连续竞价使用固定3秒网格，最多前填两个正常发布间隔；市场/行业聚合有效覆盖至少90%，停牌、封板、无涨跌幅限制及缺报按本量的有效集分别处理，缺报不当正常行情。 股票连续竞价时段按沪2.4.2、3.3.1、深2.3.2、3.3.1；BBO与五档行情按两所5.2.2。研究中的[09:30:00,09:35:00)是连续竞价的一段，不另起交易阶段名称。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。
  inputs:
  - Doris l2.snapshot股票[09:30,09:35)事件时刻、来源身份、有效双边/空侧状态及一至五档价量；历史同窗止于T−1
  - T−1确定的沪深A股池；T日09:35前已知交易状态、板块及真实涨跌幅限制价格；不以T日全天成交量推定当时状态
  computed_form: raw
  basis: research/factor-candidates/families/FAM-LIQUIDITY-COMMON-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-LIQUIDITY-COMMON-001-02
  family_id: FAM-LIQUIDITY-COMMON-001
  definition: 每股T日[09:30,09:35)有效3秒网格的双边前五档挂单金额之和取时间中位数；与截至T−1前20交易日、至少15有效日同窗深度的线性插值10%分位比较，低于阈值记收缩；主量=收缩股票数/行情有效、非封板、历史足够股票数。覆盖至少90%，不与价差异常作AND或乘积。 对每日共同值作自身历史标准化；比例不取规模对数，不作截面标准化。 连续竞价使用固定3秒网格，最多前填两个正常发布间隔；市场/行业聚合有效覆盖至少90%，停牌、封板、无涨跌幅限制及缺报按本量的有效集分别处理，缺报不当正常行情。 股票连续竞价时段按沪2.4.2、3.3.1、深2.3.2、3.3.1；BBO与五档行情按两所5.2.2。研究中的[09:30:00,09:35:00)是连续竞价的一段，不另起交易阶段名称。 自身历史标准化对当前主量，使用此前60个同口径观测、至少40个有效值和样本标准差；标准差为零则缺失。有符号量和比例不取对数；正的金额、深度等规模量先取自然对数。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。
  inputs:
  - Doris l2.snapshot股票[09:30,09:35)事件时刻、来源身份、有效双边/空侧状态及一至五档价量；历史同窗止于T−1
  - T−1确定的沪深A股池；T日09:35前已知交易状态、板块及真实涨跌幅限制价格；不以T日全天成交量推定当时状态
  computed_form: ts_zscore_own_history
  basis: research/factor-candidates/families/FAM-LIQUIDITY-COMMON-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-LIQUIDITY-COMMON-001-03
  family_id: FAM-LIQUIDITY-COMMON-001
  definition: T日同窗每股相对买卖价差高于截至T−1前20交易日、至少15有效日自身同窗90%线性分位的股票占有效、非封板、历史足够股票的比例；相对价差分母与日内统计依P12。不与深度异常合成。 连续竞价使用固定3秒网格，最多前填两个正常发布间隔；市场/行业聚合有效覆盖至少90%，停牌、封板、无涨跌幅限制及缺报按本量的有效集分别处理，缺报不当正常行情。 股票连续竞价时段按沪2.4.2、3.3.1、深2.3.2、3.3.1；BBO与五档行情按两所5.2.2。研究中的[09:30:00,09:35:00)是连续竞价的一段，不另起交易阶段名称。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。 未定项P12按本报告待定参数表交审核，未赋默认值。
  inputs:
  - Doris l2.snapshot股票[09:30,09:35)事件时刻、来源身份、有效双边/空侧状态及一至五档价量；历史同窗止于T−1
  - T−1确定的沪深A股池；T日09:35前已知交易状态、板块及真实涨跌幅限制价格；不以T日全天成交量推定当时状态
  computed_form: raw
  basis: research/factor-candidates/families/FAM-LIQUIDITY-COMMON-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-LIQUIDITY-COMMON-001-04
  family_id: FAM-LIQUIDITY-COMMON-001
  definition: 报告b明确的各股相对价差比的截面中位数；先各股相对自身截至T−1的20/15同窗历史，再在全沪深A股有效集取中位数，不平均名义原始价差。比值历史基准和日内统计依P12。 连续竞价使用固定3秒网格，最多前填两个正常发布间隔；市场/行业聚合有效覆盖至少90%，停牌、封板、无涨跌幅限制及缺报按本量的有效集分别处理，缺报不当正常行情。 股票连续竞价时段按沪2.4.2、3.3.1、深2.3.2、3.3.1；BBO与五档行情按两所5.2.2。研究中的[09:30:00,09:35:00)是连续竞价的一段，不另起交易阶段名称。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。 未定项P12按本报告待定参数表交审核，未赋默认值。
  inputs:
  - Doris l2.snapshot股票[09:30,09:35)事件时刻、来源身份、有效双边/空侧状态及一至五档价量；历史同窗止于T−1
  - T−1确定的沪深A股池；T日09:35前已知交易状态、板块及真实涨跌幅限制价格；不以T日全天成交量推定当时状态
  computed_form: raw
  basis: research/factor-candidates/families/FAM-LIQUIDITY-COMMON-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-LIQUIDITY-COMMON-001-05
  family_id: FAM-LIQUIDITY-COMMON-001
  definition: 报告b明确的各股深度比的截面中位数；先各股相对自身截至T−1的20/15同窗历史，再取市场有效集中位数。五档金额的日内时间中位数沿主量，历史比值基准统计量依P12，不与价差比合成。 连续竞价使用固定3秒网格，最多前填两个正常发布间隔；市场/行业聚合有效覆盖至少90%，停牌、封板、无涨跌幅限制及缺报按本量的有效集分别处理，缺报不当正常行情。 股票连续竞价时段按沪2.4.2、3.3.1、深2.3.2、3.3.1；BBO与五档行情按两所5.2.2。研究中的[09:30:00,09:35:00)是连续竞价的一段，不另起交易阶段名称。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。 未定项P12按本报告待定参数表交审核，未赋默认值。
  inputs:
  - Doris l2.snapshot股票[09:30,09:35)事件时刻、来源身份、有效双边/空侧状态及一至五档价量；历史同窗止于T−1
  - T−1确定的沪深A股池；T日09:35前已知交易状态、板块及真实涨跌幅限制价格；不以T日全天成交量推定当时状态
  computed_form: raw
  basis: research/factor-candidates/families/FAM-LIQUIDITY-COMMON-001.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
```

### FAM-LIQCOMMON-INDUSTRY-002

涉及条款：沪2.4.2、3.3.1、5.2.2，深2.3.2、3.3.1、5.2.2；实际价格限制：沪3.3.13、3.3.17、4.3.3及科创板2023版6.1.6/2026版6.6；深3.3.14–3.3.15、3.3.19、4.4.3；停牌沪4.2.5–4.2.7、深4.3.5–4.3.6；风险警示及未股改特别安排见摘要第3、9节。

| ID | 名称 | 形式 | 待定参数 |
|---|---|---|---|
|VAR-LIQCOMMON-INDUSTRY-002-01|行业相对共同流动性|raw|P13|
|VAR-LIQCOMMON-INDUSTRY-002-02|行业共同值自身历史标准化|ts_zscore_own_history|P13|

```yaml
variants:
- variant_id: VAR-LIQCOMMON-INDUSTRY-002-01
  family_id: FAM-LIQCOMMON-INDUSTRY-002
  definition: 按申万一级行业，对成员T日[09:30,09:35)相对价差扩大和五档深度下降的单股自身历史标准化量取中位数，再减全市场同口径中位数，每行业当日一个共同值。单股标准化用T−1以前60同口径观测、至少40有效值和样本标准差；正的规模量先log，有符号量及比例不套规模对数，具体输入依P13。两项如何形成一个共同值、日内统计和方向依P13，不擅自合成或拆新量。 连续竞价使用固定3秒网格，最多前填两个正常发布间隔；市场/行业聚合有效覆盖至少90%，停牌、封板、无涨跌幅限制及缺报按本量的有效集分别处理，缺报不当正常行情。 行业用快照日期早于D−1的最近月末申万一级映射；行业相对减去剔除本股后至少5个其他有效成员的中位数；industry层不做industry_relative。 股票连续竞价时段按沪2.4.2、3.3.1、深2.3.2、3.3.1；BBO与五档行情按两所5.2.2。研究中的[09:30:00,09:35:00)是连续竞价的一段，不另起交易阶段名称。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。 未定项P13按本报告待定参数表交审核，未赋默认值。
  inputs:
  - Doris l2.snapshot股票[09:30,09:35)事件时刻、来源身份、有效双边/空侧状态及一至五档价量；历史同窗止于T−1
  - T−1确定的沪深A股池；T日09:35前已知交易状态、板块及真实涨跌幅限制价格；不以T日全天成交量推定当时状态
  - 快照日期<D−1的最近月末申万一级映射；至少90%行业及全市场有效成员覆盖
  computed_form: raw
  basis: research/factor-candidates/families/FAM-LIQCOMMON-INDUSTRY-002.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
- variant_id: VAR-LIQCOMMON-INDUSTRY-002-02
  family_id: FAM-LIQCOMMON-INDUSTRY-002
  definition: 按申万一级行业，对成员T日[09:30,09:35)相对价差扩大和五档深度下降的单股自身历史标准化量取中位数，再减全市场同口径中位数，每行业当日一个共同值。单股标准化用T−1以前60同口径观测、至少40有效值和样本标准差；正的规模量先log，有符号量及比例不套规模对数，具体输入依P13。两项如何形成一个共同值、日内统计和方向依P13，不擅自合成或拆新量。 对所得行业共同值再作自身历史标准化；行业同日同值，不再做industry_relative。 连续竞价使用固定3秒网格，最多前填两个正常发布间隔；市场/行业聚合有效覆盖至少90%，停牌、封板、无涨跌幅限制及缺报按本量的有效集分别处理，缺报不当正常行情。 行业用快照日期早于D−1的最近月末申万一级映射；行业相对减去剔除本股后至少5个其他有效成员的中位数；industry层不做industry_relative。 股票连续竞价时段按沪2.4.2、3.3.1、深2.3.2、3.3.1；BBO与五档行情按两所5.2.2。研究中的[09:30:00,09:35:00)是连续竞价的一段，不另起交易阶段名称。 自身历史标准化对当前主量，使用此前60个同口径观测、至少40个有效值和样本标准差；标准差为零则缺失。有符号量和比例不取对数；正的金额、深度等规模量先取自然对数。 T日仅用事件时刻严格早于09:35:00的信息；不把数据到达或计算延迟变成提前截短规则。 未定项P13按本报告待定参数表交审核，未赋默认值。
  inputs:
  - Doris l2.snapshot股票[09:30,09:35)事件时刻、来源身份、有效双边/空侧状态及一至五档价量；历史同窗止于T−1
  - T−1确定的沪深A股池；T日09:35前已知交易状态、板块及真实涨跌幅限制价格；不以T日全天成交量推定当时状态
  - 快照日期<D−1的最近月末申万一级映射；至少90%行业及全市场有效成员覆盖
  computed_form: ts_zscore_own_history
  basis: research/factor-candidates/families/FAM-LIQCOMMON-INDUSTRY-002.yaml#logic.observation；computed_forms；computed_forms_note；第12轮PLAN F1–F2；第11轮PLAN D2/第3轮审核2.1通用规则
```

### FAM-CLOSEAUC-RESID-002

涉及条款：沪2.4.2、3.3.1、5.2.1–5.2.2、3.3.18、3.4.2、3.7.3、3.7.10；深2.3.2、3.3.1、5.2.1–5.2.2、3.3.21、3.6.3、3.6.10；2023版沪6.2.1/6.2.10、深3.6.1/3.6.9。

C01：撮合前末帧的虚拟未匹配量不等于撮合后盘口未成交申报；不赋variant_id，不写任一版本定义。原族raw/ADV/流通股本/行业相对/自身历史和封板子集候选全部停在该族；最终订单残余仍属第4批。

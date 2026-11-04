# 第14轮第3b批：5列签收，4列未签收

执行日期为2026-11-04，收尾更新于2026-11-05。ETF-LEAD-01/02/03、EVENT-AGE-01、EVENT-CONGESTION-01通过逐列验收并发布。ETF-PRESSURE三列因指定源窗为空停止；EVENT-CONGESTION-02全期未产生有效值，未发布占位列。ETF-LEAD、EVENT-AGE为computed，ETF-PRESSURE、EVENT-CONGESTION保持reviewed。验收后未进入模型。

## 全期结果

正式期683日、3517578股票日。五列载荷6289617字节，存于`/home/wangly/hdd-store/outputs/sirui/factor-candidates/batch3b/fc-batch3b-20261104-r01/values-r06/`。结果清单SHA `7aaa754056cec3e8be800f54974e2db302ee905741aa404486ba3736f829ba71`；逐列验收SHA `67a6ae8e059823a8306ff7bd833040b720ee1cdf7abfb9fe8a182f89a7a04403`。清单complete表示这五列的发布完成；未写整批九列的COMPLETE，四列未签收状态明确保留。

|变体|全期状态|总体缺失率|独立前缀|未来信息|
|---|---|---|---|---|
|ETF-PRESSURE-001-01|源窗空，未计算|未计算|全期未验收；Q1 10/10|全期未验收|
|ETF-PRESSURE-001-02|源窗空，未计算|未计算|全期未验收；Q1 10/10|全期未验收|
|ETF-PRESSURE-001-03|源窗空，未计算|未计算|全期未验收；Q1 10/10|全期未验收|
|ETF-LEAD-001-01|签收|64.8787%|10/10|通过|
|ETF-LEAD-001-02|签收|66.9643%|10/10|通过|
|ETF-LEAD-001-03|签收|64.9372%|10/10|通过|
|EVENT-AGE-001-01|签收|11.9173%|10/10|通过|
|EVENT-CONGESTION-001-01|签收|63.2504%|10/10|通过|
|EVENT-CONGESTION-001-02|全缺失，未签收|100.0000%|10/10|通过|

股票列以股票日为分母；market以683个日期为分母，每日只存一份。对所执行六列的60个前缀、30项未来信息对照均一致；全缺失列仅证明缺失对照一致，不能据此签收。真实不足95%篮子覆盖例为2024-09-06/601136，所选512880覆盖89.2268%，三列LEAD均按冻结定义缺失。改动09:36及以后分钟线、入库不早于T日09:35的公告及T之后全部输入，当前列不变。压力列只有速度门范围的前缀和原始逐笔核验，不能写成全期验收完成。

## 缺失率与原因

LEAD的非成员、端点无成交、篮子覆盖不足，以及自身历史或前日值不足均按定义缺失；未填0或改选另一只ETF。AGE的无合格事件、入库时间未知、分类或可见身份未知分别处理。全源原始3728521行，候选221107行；已知合格版本99015行，不确定候选15039行，原始入库时间未知0行。数值category未擅自命名；info_type或报告期未定的记录保留候选，不用后续版本回填。归一化不确定原因及逐日非互斥标记见JSON。

拥挤度原值432/683日缺失。按冻结的此前60个观测、至少40有效值和样本标准差口径，历史z全683日缺失，未签收；未降低有效历史门槛或把未知覆盖计为无公告。米筐没有as-of版本，同一公告历史记录可能被改写；create_tm只是可用门，不是首次公开分钟时点，这是已确认的来源限制。

|变体|年|市场|分母|缺失数|缺失率|
|---|---|---|---|---|---|
|ETF-LEAD-001-01|2024|sse|548233|318810|58.1523%|
|ETF-LEAD-001-01|2025|sse|554597|326235|58.8238%|
|ETF-LEAD-001-01|2026|sse|457386|271417|59.3409%|
|ETF-LEAD-001-01|2024|szse|688083|476115|69.1944%|
|ETF-LEAD-001-01|2025|szse|696637|488673|70.1474%|
|ETF-LEAD-001-01|2026|szse|572642|400908|70.0102%|
|ETF-LEAD-001-02|2024|sse|548233|356092|64.9527%|
|ETF-LEAD-001-02|2025|sse|554597|326471|58.8663%|
|ETF-LEAD-001-02|2026|sse|457386|271417|59.3409%|
|ETF-LEAD-001-02|2024|szse|688083|511797|74.3801%|
|ETF-LEAD-001-02|2025|szse|696637|488837|70.1710%|
|ETF-LEAD-001-02|2026|szse|572642|400908|70.0102%|
|ETF-LEAD-001-03|2024|sse|548233|319756|58.3248%|
|ETF-LEAD-001-03|2025|sse|554597|326350|58.8445%|
|ETF-LEAD-001-03|2026|sse|457386|271488|59.3564%|
|ETF-LEAD-001-03|2024|szse|688083|477023|69.3264%|
|ETF-LEAD-001-03|2025|szse|696637|488684|70.1490%|
|ETF-LEAD-001-03|2026|szse|572642|400915|70.0115%|
|EVENT-AGE-001-01|2024|sse|548233|140212|25.5753%|
|EVENT-AGE-001-01|2025|sse|554597|144572|26.0679%|
|EVENT-AGE-001-01|2026|sse|457386|121963|26.6652%|
|EVENT-AGE-001-01|2024|szse|688083|5216|0.7580%|
|EVENT-AGE-001-01|2025|szse|696637|4243|0.6091%|
|EVENT-AGE-001-01|2026|szse|572642|2995|0.5230%|
|EVENT-CONGESTION-001-01|2024|sse|242|150|61.9835%|
|EVENT-CONGESTION-001-01|2024|szse|242|150|61.9835%|
|EVENT-CONGESTION-001-01|2025|sse|243|142|58.4362%|
|EVENT-CONGESTION-001-01|2025|szse|243|142|58.4362%|
|EVENT-CONGESTION-001-01|2026|sse|198|140|70.7071%|
|EVENT-CONGESTION-001-01|2026|szse|198|140|70.7071%|
|EVENT-CONGESTION-001-02|2024|sse|242|242|100.0000%|
|EVENT-CONGESTION-001-02|2024|szse|242|242|100.0000%|
|EVENT-CONGESTION-001-02|2025|sse|243|243|100.0000%|
|EVENT-CONGESTION-001-02|2025|szse|243|243|100.0000%|
|EVENT-CONGESTION-001-02|2026|sse|198|198|100.0000%|
|EVENT-CONGESTION-001-02|2026|szse|198|198|100.0000%|

## 相关性和market一致性

第2批25列从签收清单验签读取，第3a批已签收0列。原生六列矩阵165对，含全缺失历史z的30对不可估；签收五列涉及135对，全部可估，`|r|>0.95`为0。最大绝对相关为0.9245172887950417（LEAD-01与LEAD-02）；LEAD-03为0.7305854661488281，AGE-01、CONGESTION-01均为0.20151220065453432。完整相关系数、样本数及股票日/日期分母见JSON。market每天跨股同值检查通过。

## 速度、资源与运行身份

实际计算账户wangly、主机dataserver-2，已推送执行SHA `3cb703d32aab9b38b6d862e3504b05091dbf8428`，共享环境锁`ca84a8498b019bf0d0553f536c9e98cd8f40ad626b9f48f7d52014e5bc3c1a44`。服务器只运行发布版本，唯一临时检出为detached HEAD。用户16:59:44.807通知V4占15核后未再启动计算guard；收到模型线明确释放通知、复核空scope并重做容量后继续。源释放收据为`reports/2026-11/2026-11-04-model-szse344-learning-rates-v4-evidence/final-release-state.json`，退出、scope和交易定时器已确认释放15核；本会话观察时间19:15:50.8625745与原始退出收据分别保留。

容量沿用固定接收基数433484498760字节、完整模型包络、其他在途7516192768字节和失败余量20000000000字节，不以较低摘要重置基数。前两次原生大页清单超时，未准入；改用公共16对象完整翻页后通过。实际运行用释放后r05凭证，峰值投影493376687383/500000000000字节，启动时未超过两小时。内存采用九列速度门的保守包络85200746023字节，低于96GiB高水位与100GiB硬限；账户限128GiB，线程、进程和tmpfs合并计量。

九列r05门覆盖81日热身及一季度58日、296111股票日，投影12931.314秒。正式压力取数于2026-06-30/510050的[09:30,09:35)返回0行后停止，SQL实际1条、0字节；未对空窗重查，未扩大调查范围，未改变固定9只名单。日原语最终签收688/764日，缺76日，含已经在途而完成的日期；完整缺口见JSON。该次guard服务器21:38:21至22:50:29，墙钟4327.860秒、CPU228.366秒、峰值6172860416字节、swap0、退出1，未生成全期压力值。

其余六列通过独立r06门，60前缀及未来检查通过，投影7173.516秒（1.993小时），再按`--families lead events`完成全期。该门4/8/16核预算未来复算实测179.381/92.981/92.026秒、CPU367.250/371.350/377.090秒，配置结果一致，选16核预算；8个样本任务限制实际worker为8。相关性4核预算最快，0.393秒。

六列执行器服务器时段2026-11-04T23:08:40.932600+08:00至2026-11-04T23:50:47.732186+08:00，实际2526.800秒；guard 2026-11-04T23:08:33.605922+08:00至2026-11-04T23:50:50.058097+08:00，2529.786秒；本机控制器2026-11-04T23:07:15.579796+08:00至2026-11-04T23:49:32.701744+08:00，2537.121秒。服务器目前约快78秒，原始时间照录；保护窗以新鲜90秒领先上界覆盖，不平移历史行情或公告字段。

|阶段|墙钟秒|CPU秒|平均有效核|
|---|---|---|---|
|input_read|65.865|41.450|0.629|
|stock_minute_acquisition|734.436|482.620|0.657|
|column_computation|758.278|757.850|0.999|
|independent_prefixes|151.678|151.650|1.000|
|raw_source_checks|27.306|15.530|0.569|
|future_checks|765.833|3444.930|4.498|
|correlations|10.693|11.010|1.030|
|publication_readback|9.071|3.380|0.373|

完整guard CPU 4914.103秒、平均1.942有效核、内存峰值30304530432字节、swap0、无OOM/强杀、退出0。未来复算10任务、10个worker，五个公告全日历复算513–765秒构成长尾，LEAD任务约53–54秒；配额16核与实际并行度分别报告。取数主要受IO影响，主面板和标量前缀阶段仍为串行；本轮没有将其宣称为满16核。procfs IO读2760704、写192852057字节，不代表FUSE后端或最终对象占用。

早期r01在首次查询账创建前报错，SQL0；r02在已签收日原语后遇到可空日期比较错误；r03虽执行结束，源分类未知被遗漏，公告结果未签收。修复后的各轮、资源和SHA单独保留，累计成本不只取最后一次成功。原语和输入按冻结合同及SHA复用，没有从头重取。核验与发布用公共原生回读，完整路径、代码版本、guard和输入身份见JSON。

## 输入、取数与预注册

F1四条深市查询均0行，PRESSURE固定9只沪市ETF，LEAD固定10只含159915；不据此剔除创业板个股。F3指定15边界通过，全天描述239/240，15:00不作门禁。沪2023版2.4.2、4.1.3规定该日基金13:00–15:00连续竞价，未套用股票14:59分钟量为0的断言。完整细节、F1/F3时段与代码见[checks](2026-11-04-round14-batch3b-checks.md)。

九条预注册definition与登记冻结提交`2a1c79861b0450d50f78ef4b738a5b01f96e62f4`逐字一致，当前四族逻辑与既有review未改。预注册`PLAN/factor_preregister_candidates_batch3b_v1.yaml`保持冻结；实际输入SHA、源与输出在清单另行绑定。当前ETF映射、M−2权重、P07方向95%覆盖、ADV20/15、行业剔除自身后至少5名、09:31 close到09:35 close及95%篮子覆盖均按批准口径。规则见`docs/trading-rules.md`第12节及其原条款号。

米筐共1712次业务调用，全部在wangly：instruments 1、index_weights 390、ETF get_price 35、get_announcement 1286。完整源1715载荷文件209565345字节，清单SHA `56f819a216843acda8f70cce3be8e84e0376fef4fc08211765b1418178f137cf`，由wangly本地发布回读，无跨账户米筐数据导入。股票端点683/683日签收，复用原分钟源，逻辑读取源字节11611582979，不是新增米筐下载。

计算Doris累计6229条，包括逐次持久请求账6184条和五个早期成功试读日的45条StreamMetrics；两者去重。返回21023000行、1153571912流式字节，含一条0行，传输错误0。另计F1四条、F3一条，全会话合计6234条。原始L2行未保存；15条F3有界末笔锚只留公司服务器，Git/本机只留派生核验与身份。该计数不包含其他会话，未把早期没有独立请求账的45条漏掉。

## 生命周期与停止条件

wangly输入前缀原生1724对象209886034字节，输出前缀3493对象100679964字节（包括签收值、恢复原语、各轮有界审阅留样），另有最初guard审计6447字节；合计310572445字节。目录元数据与发布/回读控制对象计入原生对象数，和1715载荷文件分开。S3未删除研究源，未另作重复归档；2026-11-11复查，不自动删除。wenjie保留367823字节准备元信息副本供原传输核对审阅，SHA与wangly一致；本轮wenjie米筐0次，无计算和Doris查询，其沪市scope未修改、停止或接管。

本会话最后一份wangly临时检出已在无引用、干净且无独有提交后移除，2109文件42428950逻辑字节；热目录0载荷、37个空目录也已移除。保留源、验收及结果清单SHA在清理后重新核对一致，自有guard/交易定时器为空，常规工作目录保留。此前临时检出清理凭证在JSON，不以其合计冒充本轮实际分配块释放。

本机已核实删除502个自有测试/中转文件、6339565逻辑字节，含PC元信息重复副本；日志与控制证据保留在任务根，未测量分配块变化，不能将逻辑删除量称为净物理释放。独占测试载荷无遗留，本地等待观察器与执行控制器均已退出。所有本机pytest经`scripts/run_windows_pytest.py`，每次先核互斥；最终家族隔离6项通过，历史真实退出保留，生产检查不由合成测试替代。

|停止条件|实际处置|
|---|---|
|总控/账户授权|11:31确认；15:36:15.317授权wangly直接米筐，按实有资源准入|
|分钟切分|15/15指定边界通过，LEAD继续|
|公告全期>2GiB|外推1461807573字节，小于2GiB；实际下载完成|
|端到端>6小时|九列12931.314秒、六列7173.516秒，均通过；源空窗另按项停止|
|非预期源窗为空|PRESSURE三列停止，保留688日原语和请求账，不重查空窗|
|单列无有效值|CONGESTION-02未签收，-01照常；族保持reviewed|
|规则冲突/新参数/README字段|未触发；规则摘要第12节沿用，未新增族schema字段或修改README|
|容量/资源准入|早期失败未启动；释放后容量及内存准入通过，夜间执行，无保护窗运行|
|自有代码缺陷|修复、测试、发布后继续；原失败及累计成本保留|
|验收后|自有运行和临检已收尾，不进入模型，等待审核|

目录：72维度、64族；computed 24、idea 2、in_model 8、parked 1、rejected 1、reviewed 28。

## 已推送提交

以下均核对为远端main祖先。本文最后提交的SHA在完成汇报中另列，避免自引用；服务器各次运行的实际SHA、时段与资源另见JSON。

|SHA|用途|
|---|---|
|`1f903e3599ab0edf02395933e916eb8b0285d520`|feat: add bounded round14 Shenzhen ETF location checks|
|`1efc11fb1638ca298f1284f9266a7ca3237da3e2`|fix: inherit shared page limits for batch3b ETF checks|
|`60f120db7757d3e101894ceb93e596894f34d1be`|feat: register ETF minute lead and date-based announcement variants|
|`1927f8a0444a4735126c14d0dcf7eddb712cad77`|feat: add quota-accounted batch3b RQData probes|
|`138273f28a926f3f1f318b94a4772e09a494eca2`|feat: implement approved batch3b ETF numerical contracts|
|`2a1c79861b0450d50f78ef4b738a5b01f96e62f4`|feat: register nine-ETF pressure variants after Shenzhen checks|
|`8d5cb70c1cc6fccba533e50d40cbee2ab744b20d`|feat: freeze batch3b nine-variant preregistration and compute plan|
|`20d71b49971595fdc42c82b7330ada187cd38ca4`|feat: derive batch3b announcement universe from signed PIT inputs|
|`e2e7bb6749155e6802ca143e1c02e0dc58cc060a`|feat: add resumable batch3b ETF weight and minute downloads|
|`5cd53ddc50c6b6a78d0370ffb0b9c98eb7a90c03`|docs: record four ETF location checks and pending batch3b inputs|
|`cc8ded119a7af74545c97b8be12c467fcbab53d7`|feat: check ETF minute prefixes with the approved single-query budget|
|`876b78063ecb84dec198e592bbed28a822ea07f7`|feat: retain complete batch3b announcement probe identities|
|`16d9c484af016fb410a79286135e58ea21c70f79`|feat: check batch3b storage against the signed account baseline|
|`9051fe825129de5896603af7b2c8e4403299d6d4`|docs: record batch3b capacity stop and unmeasured acceptance|
|`d7b8c561236b5c29317e710e24dce56c0bd0a31d`|fix: inspect batch3b instrument payloads without implicit SDK requests|
|`b58fb849edd1b75c0f4c56db57653bce53bd0d2e`|feat: gate batch3b announcement downloads with a quota-accounted sample month|
|`9bd1c625059ff3eafd83fed3fd1467c302107017`|fix: enforce batch3b download windows against the reference clock|
|`ae0233178c1a51bd8eeab3bf09c823025e864c16`|fix: cap batch3b requests at the authorized daily RQData allowance|
|`4df49e722eea2e1594a31c1c801d28b0630169b9`|fix: preserve undispatched batch3b probes across resource waits|
|`e562db72824a6ec8b932291c9b148df038d39835`|feat: sign a bounded ETF minute sample for independent batch3b prefix checks|
|`26cdd3737370c3ad24f11debafc818c9137264c5`|fix: preserve published batch3b input directories as immutable sources|
|`42811272d4ae8fbbb7d28dcad4fa772c62f88e12`|feat: export derived batch3b prefix decisions with server-side trade evidence|
|`3d00a0d00d47ebff560cd6b63038f6286d8d155e`|feat: enable authorized batch3b RQData acquisition on wangly|
|`b07f047ef4a722615c49798e5af28ec858ee502c`|feat: bound batch3b probes and one-day ETF input independently of bulk storage|
|`610cb64905326a2b58ece06112ce4a86440174eb`|fix: bound native object pages in batch3b capacity admission|
|`d7ba75a4a67a28f98234ae9e9f30bf0fef888829`|feat: measure complete batch3b ETF source windows before full computation|
|`e4ad0af0c5ff1d9d5971e7cc39e186ed0f01e9a7`|feat: assemble causal batch3b ETF pressure and lead panels|
|`b9aecd66187bf9e41ccd0f486696630048e81e44`|feat: measure signed stock-minute acquisition for batch3b LEAD|
|`f0584ba15966de2d8148435002221cd3ee61b9d4`|perf: size full announcement requests from signed batch3b sample memory|
|`ccbb1690a837ec0f7154157de252b90be7760f90`|feat: compute visible date-precision batch3b announcement clocks|
|`71582dbfb7e1f0af682870809d76fbfab8019323`|test: add independent scalar oracles for all nine batch3b forms|
|`4b4bb2b7a2d13ca39828b02eae866139377a37f3`|fix: preserve financial main-report versions and explicit ingestion time units|
|`ad141801325759bb716257aa4bec28a09f7844c3`|fix: retain batch3b ETF query attempts across source failures|
|`d316b86d8aea6cfc9366d24972395810866c4a43`|feat: execute and verify the nine frozen batch3b factors|
|`cdcf67960ed9870175201be2c659dcd9da37a0e6`|docs: record completed batch3b downloads and the model resource hold|
|`575b48408eb482b91e45787f173e5eca47a1d568`|fix: retain batch3b query attempts during independent checks|
|`c9e34dd0c0e1b8ab1158e60ae67e1b1bf7729ace`|fix: include batch3b source publication in the full runtime gate|
|`25d1e6a0a9f2dbbb0b4d831ff45e472188b30804`|fix: initialize batch3b query journals before cache release|
|`eac2c7a30577ffffab3b089665fd53f2de9f7e9d`|test: make batch3b future perturbations change event and basket inputs|
|`4efed4970b0e364278f72279360f21a6b45a7ffd`|docs: accept the full batch3b source and record the resumed runtime gate|
|`f4fc73f070e755f84d07c773c29969d7ca9120de`|fix: preserve nullable event dates and durable batch3b input audits|
|`ae0365ed120c737d037bc56a92ad408566d9c004`|fix: preserve unknown announcement classification in event clocks|
|`c4b1f1bf62fb1bc132ff0c495b31f5d6c883e41b`|perf: compare bounded parallel batch3b future checks|
|`9c39437c7ea908e438475f3964ff1c376b805407`|fix: recognize visible issuer report title forms in batch3b|
|`248622a098d1247973ecbc909397320e5994e5d4`|识别发行人报告年度写法并排除证券化受托报告|
|`3cb703d32aab9b38b6d862e3504b05091dbf8428`|将小样本全缺失历史列留待全期验收|
|`87830d3336ab1b8dd46be9eea738d230bcad8370`|记录3b速度门实测与公告未知分类处理|
|`74d928188c9e457f6e337aa04b44c929c6326ea0`|记录3b完整速度门通过及全期启动准入|
|`50c94eb57278789b1cf1b44c2a9e5c8fcba2d87c`|验证压力源受阻时其余六列可独立验收|
|`6ed0a80106f0fded45583834e8994fceb49fea43`|记录压力源空窗停止并继续其余六列|

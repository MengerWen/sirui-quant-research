# 第一批因子候选计算 PLAN（1a运行合同）

目标：冻结49个变体（13个market层），按用户2026-10-31授权只计算1a的33个日线变体，完成验收报告后停下。1b不算，不进模型，不改正式因子引擎。

依据：[第5轮PLAN](2026-10-31-factor-candidates-round5.md)、[第4轮审核及用户决定](../research/factor-candidates/reviews/2026-10-31-round4-claude-review.md)、README、根AGENT.md、计算效率与存储规约。审核commit为`8885b1986a0235dd56831899edb2a76b6ebd6076`。

## 1. 预注册与分批

[factor_preregister_candidates_batch1_v1.yaml](factor_preregister_candidates_batch1_v1.yaml)沿用`factor_preregister_v1`。每个有效变体一个record，含record_id/variant_id、family_id、1a/1b批号、深沪各一个明确输出列名、definition原文、scope、输入时刻/版本与缺失规则。保留66个原ID中的17个删除ID在族文件；删除ID不进入49条records，ID不复用。

| 批次 | 族与变体数量 | 数据与启动条件 |
| --- | --- | --- |
| 1a（33） | CAPACITY 5、ATTENTION 4、GRAIN 6、PREV-PATH 6、PREV-LIMIT 2、GAP-STATE 3、MARKET-GAP 3、VOL-STATE 4 | Doris L1日线、股本、复权与价格限制；申万一级历史月末分类、沪深300指数日线；用户已授权 |
| 1b（16） | CROSSDAY 4、WITHDRAWAL 2、COMMONFLOW 6、SYNC 2、INDUSTRY-ALGOFLOW 2 | 再加两市f54/f126/f133买卖侧共6列；两市601日因子库均完整交付后另行排期，本轮不运行 |

数量门：每市场49个映射列，其中36个stock、13个market；1a为30个stock、3个market，1b为6个stock、10个market。market数值按唯一日期共用一张表，消费时按键广播，不做截面标准化。

冻结检查：definition逐字等于族文件，ID和列名唯一，批次与逐族数量一致，输入截止合法。输入版本记录来源合同、源码/规范SHA及已有manifest身份；尚未取到的载荷不伪造SHA，实际运行manifest必须补齐代码、预注册、日历、输入manifest/载荷、截止日和股票池身份。族文件preregistration指向该文件，状态保持reviewed。C的笔数说明须同步到族与预注册，不能只改其中一份。

## 2. 输入和函数级复用

以下`algobench/`指`因子/algobench/src/algobench/`。27个入口的已读源码与原始凭证见[第4轮复用凭证](../research/factor-candidates/reviews/2026-10-31-round4-compute-reuse.json)；执行前核对当前源码SHA和调用范围，旧证据仅适用于相同合同。

| 需求与已有入口 | 契约、调用链和证据 | 决定与具体限制 |
| --- | --- | --- |
| 日线、股本、涨跌停价：`anchors/l1_io.py::sql_l1_day_page/read_l1_day_page/fetch_l1_day` | daily_bar有open、prev_close、OHLC、量额、num_trades、limit_up/down；share_structure有circulation_a，adjustment_factor有ex_cum_factor。单日、代码范围、有界页及账户SQL名额；B实查三日两市单页最大2,894行，遥测在checks JSON | 已有缓存签收后离线读取；确需补缺时经用户授权复用单日页。稀疏股本/复权记录必须有区间起点之前的合法as-of锚点，不能把当日无记录当缺股本或用未来记录补齐 |
| 日线清洗：`anchors/l1_fetch.py::build_daily_price` | 保留量额、笔数、收高低并剔除无成交日；调用normalize_daily_price。test_l1_fetch覆盖停牌、schema、缓存身份 | 可复用相同字段清洗；它丢弃open/prev_close/limit_up/down，不能作为本批唯一输入投影。保留单日原始字段后再按分支选择，T日仅允许open及开盘前参考 |
| 换手：`anchors/l1_fetch.py::build_turnover_rate` | volume/circulation_a，分母非正保留NaN，拒绝重复键；test_l1_turnover_rate_uses_same_day_circulation_a_not_amount_or_free_float及重复键测试 | 经济公式与边界直接复用；当前验证器只接受XSHE代码，沪市不能原样调用。后续仅参数化交易所校验并补对应测试，不另造不同换手口径；share_structure先单日取回、客户端做合法as-of关联 |
| 可比价格：`anchors/l1_fetch.py::build_adjusted_daily` | 逐证券backward merge_asof，按anchor_date重定基；test_adjusted_asof_reanchoring_known_answers覆盖已知答案 | 复用as-of对齐思路，按每个历史决策日限制可见公司行动。全区间最终复权锚不能冒充每个时点已知版本；未完成PIT核验的输入保持缺失/受阻 |
| 历史窗口：`signal_horizon.py::stock_daily_features` | 先按交易日历reindex再shift；已有test_daily_features_shift_on_exchange_calendar_not_next_observation | 日历和滞后处理可复用。它的ADV20固定min_periods=20，本批要求15，不能直接复制结果；后续参数化有效数、停牌及对数口径，不改旧调用默认语义 |
| 指数日线开盘及三日核对：`signal_horizon.py::opening_market_quotes` | 经minute_frame按结束标签定位09:30–09:35，不以指数成交量是否为零判可用；首末价需正且有限 | 复用分钟对齐。MARKET-GAP指数固定000300.XSHG，正式因子只读指数日线open和T-1收盘；该函数仅用于C部分核对首分钟open，分钟标签按已有合同对齐，不是1a正式输入 |
| 行业：`anchors/rqdata_industry_dataset.py::normalize_industry`，`signal_horizon_followup.py::run_n1`读取链 | 申万一级名称为规范键，保留供应商代码；run_n1逐分片SHA、唯一(date,code)和manifest检查。test_rqdata_industry_dataset覆盖缺失、重复键、恢复哈希 | 复用归一及核验；本批D日用D-1之前最近一个月末历史分类。download_industries/complete_industry_coverage允许latest回填且后者补缺代码写死XSHE，不能原样作两市PIT来源；只接收历史分类，缺失另议补数，不回填最新行业 |
| 六列既有因子：scope及原生产日签收；`ml/data.py::read_factor_day/validate_unique_keys` | 深市scope内容SHA为6614fc78927452ea9f45ab6fc7d15f7d9515cef41270a5ab6db3d1d8f9a7b784，沪市为4137a50de897f42939892ad814bd4417e8791823d0fea34eb19db5f1221a6666。read_factor_day只投影所需块并核对键/列序；test_intraday_ml_data有块键合同 | 键、顺序和列投影可复用；该读取器固定旧factor_blocks路径，不证明当前344/340生产布局可直接用，也未独立核验每块内容SHA。先用原生产已签收日清单定位和校验载荷，再适配轻量列读取；不调用引擎恢复缺值 |
| 输入缓存：`anchors/rqdata_fetch.py::BatchManifest.run/fetch_minute_prices` | strict_cache核对签收SHA，重复键拒绝；minute请求start=end且256代码批，原子Parquet写入和完整回读；相关test_rqdata_fetch覆盖缓存/失败/schema | 复用不可变身份、原子写入和单日分页；不直接用BatchManifest注册任意新数据集，未注册schema会拒绝。已有分钟线只读，不重新下载 |
| S3读取与发布：`artifact_io.py::ObjectPublication.read_json/stage_verified/readback_sha256` | 小控制记录、受限暂存、完整SHA回读；test_formal_object_publication覆盖对象路径 | 直接复用公共IO。S3FS历史拒绝访问不能等同对象丢失；实际账户原生路径仍须小探针通过。不得以ETag/等长/存在替代完整SHA |
| 预注册：`formal/preregister.py::load_yaml_document/load_preregister_document/preregister_file_identity` | 内容绑定的安全解析、依赖SHA和overlay循环检查；test_validate_preregister覆盖既有正式合同 | 复用读取及身份；本批补所需记录元数据即可，不更换根schema、不改已有正式记录，不声称旧count_proxy数值校验覆盖本批 |


L1只用单日、代码范围、原始字段和账户共享SQL名额；不使用历史区间SQL、数据库聚合、JOIN/排序或OFFSET。不持久化原始L2逐笔行。C的L2仅在服务器内存归约为计数和有界证据。

1a指数变体VAR-MARKET-GAP-001-04固定沪深300（000300.XSHG），用指数日线open/T-1 close；T日日线其他字段不参与。开算前抽3日对照09:30开始的首根分钟线open，任一不符就只暂停该变体，其余按PLAN继续，不替换变体。

行业为申万一级，D日用D−1之前最近一个月末历史快照（snapshot_date严格早于D−1）；只使用历史分类，不用最新分类回填。优先核验10-29周期测量已有来源，仅复用满足上述合同的对象；已有176日深市日级来源不证明两市热身期和月末快照已齐。缺行业按冻结缺失规则处理，不把未知行业当新类别。

## 3. 日期、股票池与热身期

1a从热身期起点计算至最近一个完整交易日，不停在2026-06-30。截止日取Doris L1日线与米筐所需参考数据实际均完整的最近日期，核对后写入manifest，禁止只凭当前日期推定。日历由既有正式配置/RQData展开，不从Doris发现日期。

每天使用两市因子库同一逐日PIT股票池规则（2024-01-02至2026-06-30基础合同为深市1,719,612股票日、沪市1,370,521股票日），2026-06-30以后继续同规则；不改为当前全部存续股或仅用已产出因子的股票。基于T−1已知证券名单和交易状态确定T日名单，退市历史保留。实际实现、配置、逐日名单内容SHA须在manifest冻结。

统一准备2024-01-02前至少81个交易日的必要日线/股本/参考历史，按交易日历定位，不拿自然日替代。计算包含热身期；热身左端有效数不够则缺失，不以81日这个长度替代逐窗口有效数检查。主要窗口：ADV20至少15有效日；自身标准化60个同口径观测至少40、ddof=1；ATTENTION对照T−21至T−2；GRAIN保留20/15特殊标准化；受限连续状态最多10日，方向改变或停牌中断。股本和复权为稀疏as-of记录，须有当时合法的历史锚点，禁止未来回填。

1b跟随两市601日签收范围，不以一个市场代替全市场。CROSSDAY五日均值最早D6，叠60/40标准化最早D46；COMMONFLOW/SYNC/行业标准化最早D41；WITHDRAWAL的特殊20有效日、至少10日分位规则保留。缺数据会进一步延迟，不缩短窗口反填。

## 4. 账户、资源与正式运行前验收

默认wangly，等待深市344生产与深市补算都结束。另一账户只有在进程、CPU、内存、Doris共享SQL占用及其他任务待写预算均有实际余量，且不影响活动/已排队任务时才可提前使用。A–C完成后无可用账户就汇报并停下，等用户通知，不循环等待资源。

米筐授权只在wenjie。优先复用已有行业和指数；必要新取仅行业月末快照、指数日线，C另有3日首分钟核对。先查额度，遵守米筐全期任务的单连接约定，活动连接存在时等待，不并发连接。需给wangly传输时沿用既有wenjie→wangly结果传输合同，仅传必要已签收数据和身份，不重复复制整套数据集。

不更新有任务依赖的运行副本。先核对目标SHA已发布，再在`/tmp/<账户>-fc-batch1a-<标识>`建立detached HEAD临时检出；核对源、容量、属主和引用，记录当前解释器及锁文件来源，结束后清理。服务器只运行已推送源码，主运行副本和其他任务scope/队列/输出不改。

账户总预算16核/128G、guard硬限100G。CPU重阶段最多16进程且每进程原生线程1；取数解析4线程时预留相应预算，不嵌套超额；扣除其他任务实际占用。记录阶段CPU秒、有效核、吞吐、memory.current/peak、输入/输出字节和墙钟，配置16核不能冒充实际用满16核。

按规约“预计剩余正式计算在30分钟以内”直接记录全程，不做速度门或多配置测速；第一次运行核对约300万股票日、33列的实际规模与耗时估计，IO等待单列。准备检查按比例收缩，不取消适用的内存/容量准入。

| 正式验收项 | 本批证据与当前范围 |
| --- | --- |
| 科学正确性 | 49/13冻结已核对；C笔数和指数核对、一个月列数/缺失/market同值核对后方可扩区间；实际数值尚未验收 |
| 执行身份 | 实际账户、代码SHA/入口argv、环境/锁文件、线程、guard、输入和恢复阶段在启动时绑定 |
| 全期规模 | 实际日历、股票日、截止、对象数和归约/写出峰值，运行前核对 |
| 连续稳定性 | 全程记录取数→计算→写出和一个月到全区间的切换；不以短样本成功冒充全程稳定 |
| 恢复与容量 | 按取数、计算、写出三阶段落盘；完成阶段核对身份/完整SHA后复用，未完成阶段重跑；损坏拒绝，不做恢复场景矩阵 |
| 工期 | 不设速度门，记录各阶段及累计墙钟/CPU、冻结、恢复；预计值与实测值分别报告 |

## 5. 执行、输出和生命周期

1. A–C完成且账户通过准入；读计算效率规约及存储规约，登记适用项为通过/未通过/未验证/不适用并给依据。
2. 先跑一个月，核对30个股票列和3个market列、键覆盖、预期缺失及market每天同值，再跑全区间；异常停当前阶段，保留已完成阶段。
3. 取数、计算、写出各自落盘，有中断从断点阶段重来；只复用内容身份相同的完成阶段，不因新运行名重取已签收输入。不做每日S3发布、日收据或空根/部分/损坏等恢复矩阵。
4. 输出为每市场一个Parquet或按年分片，另一个共用market表及一个manifest，写到`/home/<账户>/hdd-store/outputs/sirui/factor-candidates/batch1a/<RUN_ID>/`。manifest含代码SHA、预注册SHA、输入身份、日历/名单、实际截止和股票池规则。
5. 验收报告与同名JSON写`research/factor-candidates/reviews/<执行日期>-batch1a-acceptance.*`，提交推送，族状态不变，交审核后停下。

| 存储 | 消费者/保留源 | 初始预算、到期与能力 |
| --- | --- | --- |
| 最终两市stock面板、共用market、manifest | 后续审核与研究；上述唯一S3根 | 预计1 GB以内；约300万股票日×30×8约720 MB未压缩值，market仅日期×3，另计键/null/元数据；实际字节首月核对。按年分片约10余对象，不按股票或日期制造小文件 |
| 日线、股本、复权、月末行业、指数输入 | 三阶段恢复与复核；已有签收源只读引用 | 已占用不重复计入；新参考缓存初始包络2 GiB，实际范围和容量准入通过后生成；原始L2行不落盘 |
| 待验收输出、写出重试及并存峰值 | 本批发布与恢复 | 额外至多1 GiB，按阶段同时峰值计；最终持久回读且无消费者后释放本任务重复载荷 |
| 系统盘检出、控制与日志 | 当前执行和审计 | 100 MiB增量预算；个人配额仍至少留1 GiB，环境展开峰值另外计入 |
| 热暂存与解压投影 | 当前阶段 | 初始2 GiB，若tmpfs同时计内存；阶段完成、持久回读且无依赖即清理 |
| 核对与验收证据 | 审核与问题复核 | 20 MiB内；必要身份/计数/有界样本入Git，普通成功测试载荷到期释放，2026-11-07复查 |

正式启动前分别核对个人quota、S3本账户可靠摘要/配额/指定前缀和热暂存；不以S3FS df代替容量。把深市生产/补算、沪市生产/补算、米筐全期任务的剩余待写量计入，确认新写入不会使其准入失败。不把所有余量都分给本任务。

按`max(A,B+K)+(E-C)+O+T+F`或等价阶段峰值模型逐项登记单位、身份、实际保留K和签收抵扣C；分子分母覆盖一致，不重复追加已占用材料。后台摘要滞后用保守值，差异未解释或无可靠配额则不启动。冻结参数和成果保留研究复核能力；已到期热投影可由原输入/代码重建，不声称其原字节仍可恢复。

## 6. 结果验收与停止

- 每族人工复算10个股票日，含停牌、新股、涨跌停各至少1个；market族用同日全市场量核对，说明抽样单位。离散值精确，浮点按公式独立复算并记录容差。
- 逐列缺失率按年、市场分开，区别热身不足、输入不可得、无效分母和特殊状态；非预期缺失停当前阶段，不据IC剔除。
- 把T日09:35后字段（close/high/low/volume等）改随机数，T日输出不变；保留T日open。行业、股本及公司行动不未来回填。
- 同族变体两两相关，附有效样本数；market按唯一日期而非广播股票日统计。绝对相关>0.95的列出具体变体对及建议保留项交审核，本轮不自行删列。
- market列逐日对全部股票同值，且不做cs_rank/industry_relative。

账户容量、内存或正式准入未通过不运行；C某项失败只暂停该项；运行非预期缺失/报错停当前阶段，保留输出，不扩大范围重试。自写代码缺陷修好复验后继续。需要改README规则或新增未授权枚举停该项汇报，其余继续。交易日08:50–09:35不查询、不计算，guard按AGENT执行。没有另建监控自动化。

交付按第5轮PLAN汇报commit、A计数、B分批、C结论和D实际账户/北京时间起止/代码SHA/截止/大小/验收/高相关对；未运行项明确为未验证，并交代临时材料释放及保留来源。

## 第 17 轮：1b 正式范围与热身口径（2026-11-05）

按第 16 轮审核和用户决定，1b 正式期由原计划的两市 601 日扩展为 2024-01-02 至 2026-10-30 的 683 日，共 16 列；第 1 批预注册及定义不变。因子库没有更早热身输入，CROSSDAY 五日均值最早第 6 日、叠加自身历史标准化最早第 46 日；COMMONFLOW、SYNC、行业标准化最早第 41 日。WITHDRAWAL 沿用 20 个有效日、至少 10 日的分位规则。各列达到既定窗口之前的缺失单列为结构性缺失，不回填、不缩短窗口。

计算与 Doris 查询只在 wenjie。只在 wangly 的输入先做只读清单，经本机中转到 wenjie hdd-store；两会话合计超过 3 GiB 时停在相应传输项。一个季度试跑的全期外推不超过 6 小时才进入全期。逐列独立前缀复算、未来信息、按年市场缺失率、全部已签收批次相关性及 market 每日同值，按第 17 轮 PLAN 验收。


## 第 18 轮：投影副本、ALGOFLOW 补充定义与全期签收（2026-11-07）

1b 为两市 2024-01-02 至 2026-10-30、683 日、16 列。ALGOFLOW-01 按 `PLAN/factor_preregister_candidates_batch1b_round18_v1.yaml` 的单列补充定义：剔除本股后同行有效 f54 净量均值，减行业外有效股票同口径均值；-02 对同一主量做历史标准化。（第 18 轮，用户 2026-11-05 确认）原冻结注册表 Git LF SHA256 为 `b3aba68fb12e0c00848c8894a01a72c2bbd438074a250eaa1f44eed1f106a1c7`，原文件和其余七处模板句保持。热身不足记结构性缺失，不回填。

计算输入为完整源 SHA 核验后的六列投影及原样签收副本，wenjie `hdd-store/scratch/sirui/factor-candidates/round18-a/` 的 797 份全部原生回读通过。输入合同 SHA256 `9f523762b01e8ec4102cc2188d10fac3c29ec08a66ed2521ef86027db5de6ef1`。1b 执行代码 `11d49741ce608b6798c8954856ec1ec4fe69106e`，在 wenjie 的 16 核、48 GiB、swap 0 guard 运行。

季度 58 日外推完整边界 1112.920 秒，通过 6 小时门，直接全期；全期入口实测 433.317 秒。16 列全部签收，独立前缀及未来信息各 160/160、market 同值及首季逐位重叠全部通过。对照原已签收批次和新增第 4a 批，比较 2392 对，11 对高相关均为本批 COMMONFLOW 族内。缺失按年市场分列结构性及其他缺失。

正式输出为 `/home/wenjie/hdd-store/outputs/sirui/factor-candidates/batch1b/fc-batch1b-20261107-r01/`；11 份全期值与覆盖文件共 141,092,774 字节，含季度、凭证及日志的 27 对象共 156,729,025 字节。全部输出已原生回读，主临时检出、热目录、wangly 投影及本机中转已按引用检查清理。wenjie 的 114 份原样输入继续登记本轮 1b 和第 20 轮会话二 4a、4c 为消费者，待全部消费和恢复义务核对后再处置。五族改为 computed，未进模型。见[验收报告](../research/factor-candidates/reviews/2026-11-07-batch1b-acceptance-r2.md)和同名 JSON。

# 第3a批候选因子计算

仅执行本轮预注册39列：stock23、market14、industry2。正式683日、3,517,578股票日；取数日历2023-08-31至2026-10-30共764日，81日仅作热身，CLOSEAUC首个前日为2023-08-30。原PLAN、审核意见、README及交易规则摘要不改。B的TPLUSONE在公司行动合同门停止，不加入本入口。

## 函数级复用评核

|入口|决定与依据|限制与必要扩展|
|---|---|---|
|run_factor_candidates_gap.event_time_gateway / verify_page_clocks / load_clock_map|复用已签收事件钟合同，source_time_basis及run_id分别处理；时钟图SHA c3a6769982316c6ea8b5326acf013beb2080de96712174a875afa6f5fe4258c7|旧fetch_window只保留最后状态，本批需在同一有界页上消费竞价路径、3秒网格和收盘合格末帧；投影扩展由本入口的external_gateway提供，不修改共享网关|
|QueryPlan.for_research / load_table_code_range / external_gateway|复用账户SQL名额、单日code范围、字节/行预算、超额二分、时段保护及Arrow解析|每页从128只代码起，按实测约48MiB/80万行调整，最大每页约百万行；原始快照不落盘，消费完页即释放|
|check_factor_candidates_batch3.summarize_snapshot|复用两所竞价一档同价同量、二档未匹配量和空侧字段的签收证据|旧函数只是8个样本字段核对，不能冒充全期因子或实际竞价成交验收；新增纯数值归约和独立标量复核|
|run_factor_candidates_batch1a.load_inputs / lifecycle_grid / attach_industry / write_frame / read_checked|直接复用月片、正式池、严格snapshot_date<D−1行业和完整Parquet回读|市场身份按1a/1c代码范围确定，保留深市区间池原始行缺失的股票日；不改变池键|
|factor_candidates_batch1a.history_z / industry_relative|直接复用60/40、样本标准差和精确剔除本股中位数；补至少5其他成员门|industry仅生成共同值和历史标准化，不做industry_relative；market不做截面标准化|
|check_factor_candidates_round12.SignedMinutes|复用封存源身份、coverage_index、旧深市源及逐片原生SHA|CLOSEAUC仅提取成交量总和和15:00线成交量。既有分钟源从2024-01-02起，无2023分钟原料的CLOSEAUC热身保持缺失，不新下载，不用日线总量替代240根总量|
|run_factor_candidates_batch2.capacity_admission / reuse_complete / write_values；verify_factor_candidates_batch1c.equal|复用封存容量快照、原生结果签收、不可变结果和恢复合同，以及rtol=1e-6/atol=1e-8|本批39列及industry日表需独立适配；只存计算需要的日量，验收后按相同退役顺序释放|

已有1a补签的一分钟窗口764日取数1278秒仅为定位依据，不作为本批20分钟及收盘窗口的速度证据。第2批两轮scope合计594.828秒、峰值14.9GB，仅支持池/分片/历史变换的复用，不代替L2路径验收。

## 输入、阶段和科学口径

日线、股本、状态和池只读已签收1a/1c。1a输入manifest为 ce23363e5c81c91199224cc16feebacb5229064925168197ccb27dacbe654e4a。行业沿用39个月末签收源；每次消费绑定逐对象SHA。分钟和旧深市源身份直接沿用本批预注册input_versions。

T日快照取[09:15,09:35)连续窗口，实际开盘集合竞价价格和成交量从9:25以后、连续竞价开始以前的有成交累计状态确认；不把撮合前虚拟匹配量当成最终成交。速度门逐股与已签收1a开盘或L1当日open核对，不能产生竞价成交时保留缺失。T−1收盘取[15:00,15:05)，最后合格帧需最新价整数分钱等于收盘价、累计量等于240根分钟总量、买卖报价不交叉，允许真实单侧为空。

P10先核源字段。存在当日最高/最低价时依审核主办法；字段不存在时依已批准的网格最新价加开盘集合竞价成交价办法，实际使用路径写入验收。BBO及五档的真实空侧、缺报、价格限制、停牌和交叉分别处理，不把缺报当未封板。竞价按5秒网格、最多15秒陈旧和80%覆盖；尾段12点至少10点。连续竞价按3秒网格、最多前填两个正常发布间隔及90%覆盖。具体统计、历史基准、有效集均以39个definition为准。

股票交易阶段依据沪2.4.2、3.3.1和深2.3.2、3.3.1；竞价字段原名称按两所5.2.1，五档按5.2.2；开盘价及撮合按沪4.1.1–4.1.2、3.5.2和深4.2.1–4.2.2、3.4.3。CLOSEAUC按沪3.3.18、深3.3.21及摘要第5、9节，不将昨日申报解释为今天仍有效。

## 持久化与恢复

原始快照仅在有界页内使用。只保存单股日量：撮合前U/M/参考价、实际开盘价及竞价成交量、5秒路径的净变/绝对变化/非零翻转/尾段离散度、3秒同窗价差及五档金额/股数深度中位数、有效网格数及末网格阻塞/触板状态；收盘另存合格末帧残余、竞价成交量和拒绝原因。供20/15与60/40历史变换和独立前缀消费，按日或月有界分片，不保留原始帧或逐网格全股面板。

最终股票按市场/年份分片；market每年一个日期表；industry每年一个(date,industry)表。预注册复用shared_market_column字段承载共享列名，industry列名以shared_industry结尾。结果manifest绑定版本、参数、输入、池键、缺失和每片SHA。每个已完成日量完整回读后签收；恢复仅计算缺口，内容或科学身份不符即拒绝，不覆盖已签收结果。COMPLETE正常读取须在原料退役后仍可工作。

|材料|新增及并发峰值包络|消费者和到期|
|---|---|---|
|最终面板及正式manifest|1GiB|本轮审核、后续因子评测；唯一batch3a根|
|日度原料和恢复收据|1GiB|历史窗口、前缀核对、断点；最终全量回读及验收后删除正文，保留身份及处置收据|
|失败在途和发布双份|1GiB|原子发布、异常恢复；阶段签收后释放|
|控制与报告|64MiB|审核及运行异常复核|
|临时检出与页暂存|检出1GiB、页暂存2GiB；同时驻留计入内存|唯一/tmp/wangly-fc-round13-a-01a1a09a，最后运行后释放|

S3额外峰值3GiB+64MiB，按当前账户摘要及可追溯保守基数核对，其他待写和故障余量保留；不使用S3FS df。已有覆盖只按已签收量抵扣，旧容量快照不得掩盖其他增长。ext4依公共SYSTEM_FREE_RESERVE_BYTES留1GiB，控制峰值另计。tmpfs与scope同时计入128GiB，不将其删除称为ext4释放。

本机任务目录D:/MG/_TaskRuntime/sirui/factor-candidates-round13-a-20261104-01a1a09a，64MiB/3000文件，保存紧凑测试及凭证、2026-11-05复查。pytest逐批确认无其他pytest，使用Windows runner及独立basetemp；最后消费者结束后普通删除测试载荷。

## 准入与速度门

只用wangly；不使用wenjie，不下载米筐数据。启动前逐项记录：科学正确性、执行身份、764日期任务规模、连续稳定性、恢复/容量及工期；首次未执行阶段保留“未验证”。股数及公司行动的B项不足不会被当作本批已有签收。整体准入不过不启动；列级来源不足停该列，其余继续。

代码须已推送并在唯一detached检出同步。环境复用当前锁对应且有COMPLETE的venv，不临时安装。模型独占窗口或账户资源不足则等；guard 16核、100GiB、swap0、交易日08:50–09:35自动freeze。取数两路进程共用SQL上限2，每次Arrow最多4线程；历史与横截面重阶段15worker、每worker原生/Arrow各1，不与取数重阶段叠加超16核。

5日从已签收日线全日成交额分层选择，含最大成交额日及一个8小时原始钟偏移日期，排除已完整取过本轮时窗的日期；各日完整窗口重新查询，不把局部旧窗口缓存当冷取数。5日结果写正式日量根，全期同代码/参数复用。偏移批次按签收图及必要的原有有界原始钟核对，不扩大成原始全日读取。

速度外推包含取数、计算下限、串行发布/回读/控制、长尾、历史归约、独立验收和清理。分别记录CPU、有效墙钟、吞吐、峰值和输入行数/成交额代理；不把重叠耗时再除SQL并发。静态规模补齐5日无法覆盖的全期归约及对象增长。计入一次故障的发现、重新分发、已签收核验与缺口重算情景；冻结时长单列。

外推≤12小时且其余准入通过，直接全期；>12小时停在速度门，不启动全期。正式前若干新日期再核外推，超过上限停止派发，保存签收。范围只限本预注册39列，不因性能或数据问题更改科学公式。

## 验收与停止

每列10个独立前缀，股票样本含独立全天停牌、新上市、涨跌停；market/industry含第一个有效日和节后首日。离散精确，浮点rtol1e-6/atol1e-8。逐列缺失按年/市场，market以日期、industry以日期行业为分母；CLOSEAUC另报不适用与数据缺失、末帧通过率及原因。扰动T日≥09:35与未来所有数据不变，纯历史列扰动T日全部数据亦不变。

保存批内全部两两相关有效n，列|r|>0.95；AUCTION三族对照已签收MARKET-GAP及GAP-STATE，LIQUIDITY-COMMON对照BREADTH-CONSTRAINT；只列示不删列。market/industry实际核同作用域同值。验收失败只停该列、不签收其族，其余继续；非预期缺失停当前阶段。自写代码缺陷修复并推送后从有效恢复点继续。

约每分钟检查退出、当前阶段、已签收缺口、scope CPU/内存、OOM/max事件、容量及交易冻结，记录实际边界与累计成本。结果全量回读、退役与旧入口恢复核对完成后更新通过的族及总览，分项提交推送。最后整合报告远端可核对后停止等审核，不进模型。


## 第14轮：价格调整准入、钟图重测和三项提速

本节按第13轮审核开头的用户决定及第14轮PLAN执行，只追加本节。B使用新的round14预注册5列；D保留第3a批v1的39个定义。会话二F文件及交易规则摘要不改；OVERVIEW先git pull --ff-only再生成。

### 函数级复用与阶段决定

|入口|复用决定及实际依据|本轮必要扩展|
|---|---|---|
|anchors.l1_fetch.build_prices的as-of因子乘法；1a.load_inputs/lifecycle_grid；batch2.attach_market/read_inputs|已有因子口径为价格乘ex_cum_factor/as-of锚，因此相邻价格尺度用F(T−1)/F(T)；1a/1c池和月片逐对象SHA已签收|B只核T日有效prev_close/T−1 close，比较按0.01元四舍五入后的前收盘价；历史锚未知单列，未知不填0，不补取|
|check_factor_candidates_round12.SignedMinutes；batch2.worker_init/extract_days|复用封存manifest、coverage_index和64MiB逐片热读取；第12轮25列已实际跑通月级提取|B仅提取昨日240根的成本权重与今日09:35有成交端点；不重算另外25列，不读其他分钟评价字段|
|batch2.compute_features/write_values/reuse_complete；verify_batch2.stock_samples/clean；batch1a.history_z/industry_relative|复用15个单线程历史worker、市场/年份分片、原生回读、60/40和精确剔除本股中位数；第2批已有完整池及验收证据|B仅5列及新预注册身份；独立标量前缀和原分钟未来扰动，不能调用只覆盖原25列的旧oracle冒充TPLUSONE验收|
|gap.verify_page_clocks；audit_gap_coverage.clock_offset；bounded_snapshot_sql|旧钟图SHA c3a6769982316c6ea8b5326acf013beb2080de96712174a875afa6f5fe4258c7，10个偏移日期市场；第13轮已证实时钟方向正确但身份可能过期|C固定10日期市场、每身份单日单代码LIMIT5、不带时间条件，账户共享名额，总≤20；新版按日期+basis+run_id存样本、偏移、原始载荷SHA，旧图不改|
|batch3a.acquire/day_task；factor_candidates_batch3a.canonical/opening/grid/bbo/closing|旧4日日量及SHA、671.558 worker秒可回读，页面归约537.164秒，主scope1.596核；阶段输出逐位一致作为基线|分别实测有界归约池、批量NumPy、批提交；不把微基准当端到端速度门，保留有效改动；原始快照仍只在内存|
|batch2.capacity_admission；round10_support.identity/scopes/require_admission；run_guarded|复用当前账户摘要、保守基数、500GB历史快照的原生核对、环境锁及交易冻结；新任务重新读配额，不用历史值代替|独立round14 preflight/attempt收据；模型独占或资源不足先等；已签收损坏拒绝，失败在途与已签收分开|

B的两项核对覆盖正式683日/3,517,578股票日，并利用已有81日日线热身形成前日锚。不用完整日成交量推断T日09:35停牌。非除权除息日按有有效相邻因子且因子不变识别；价格调整候选按有效前收盘价不等于前日收盘价或因子变化识别，无法判定的单列。对除权候选，比较前日close×前日因子/当日因子的整数分钱取整结果与当日有效prev_close；不设额外容差，逐例保存不一致。超过候选除权日1%则B停止，C/D继续。价格比例依据沪4.3.2、深4.4.2和5.2.3，参考价公式现金红利为减项，成本价乘k是用户接受的近似；股数不调整，-05分母严格T−1。

### 资源、空间与恢复

本机唯一任务目录D:/MG/_TaskRuntime/sirui/factor-candidates-round14-a-20261104-01a1a09a，预算128MiB/5000文件；消费者为聚焦测试、原生收据和本轮审核，2026-11-05复查。共享pytest缓存不清；每批先确认无其他pytest，专属basetemp，最后消费者结束后普通释放。

服务器仅wangly。唯一detached检出/tmp/wangly-fc-round14-a-01a1a09a；热目录/tmp/wangly-fc-round14-a-hot-01a1a09a。检出1GiB、热暂存2GiB，若/tmp为tmpfs均计128GiB账户驻留；guard100GiB、swap0，个人ext4保留公共1GiB余量。环境复用当前锁及COMPLETE，不新装包。业务只运行GitHub已包含且临时检出已核对的SHA。

B新根/home/wangly/hdd-store/outputs/sirui/factor-candidates/batch2/fc-batch2-tplusone-20261104-r01；已存在即选r02，不覆盖。B最终及验收256MiB、原料128MiB、在途256MiB，共640MiB。D新根/home/wangly/hdd-store/outputs/sirui/factor-candidates/batch3a/fc-batch3a-20261104-r02；旧r01不改。D日量1GiB、最终1GiB、在途1GiB、控制64MiB；B/D阶段顺序执行，合计额外峰值≤3GiB+704MiB。C小查询和钟图计入控制预算。其他会话F的待写量额外保守保留3GiB，并与既有model包络分开记录，实际PLAN就绪后核对；全部用当前配额准入，不假定每会话独享余量。

D候选有界流水线预算：2路取数进程，每路Arrow1及控制最多2核，11路单线程归约，加1核父调度，合计16；取数共享SQL2。历史/横截面重阶段15单线程worker加父进程1，不与取数阶段叠加。页面在途总数由共享信号量限制为11，其中队列最多4页；单页解码DataFrame按deep memory计量，上限512MiB，含IPC双份按≤12GiB预留，包含在32GiB工作数组/队列预算内，不把网关64MiB传输正文上限当作驻留量。父日线/池与日量≤12GiB；四日对照输入仅在RAM保留一次，预算8GiB，不落盘，回归结束释放。整体预算≤64GiB，实测scope峰值和稳定驻留后才放行全期；guard100GiB、账户128GiB。测量4/8/16核心配置使用同一有界代表输入，不重复查询增加样本；纯内存微基准与真实流水线分别标记。C的轻量钟图核对申请1核，仍等待模型独占窗口结束并核对账户合计≤16核。

### 钟图保护、回归与新速度门

C的10个日期市场取样不允许空样本、同日同身份混合偏移或0/8之外的偏移。某个日期市场的已知身份整窗为空而池非空，先重测一次该日期市场钟图；变更后重新构造该日原生钟条件，仍按恢复后的事件时刻归约。与当前钟图一致仍为空则停止该日期市场，保留证据；重测预算单列，C首次重测总≤20条。旧1a结果不重算、不改写。

三项优化各自记录有效核、日墙钟、CPU、峰值和端到端覆盖。对2024-08-13、2025-03-18、2025-08-26、2026-01-14，按完整列、行序、dtype、null及浮点位模式比较旧日量；不一致不进入新速度门。源数据只在有界页中消费，任何暂存名称都不能作为持久保存原始帧的理由。

通过回归后另选五个完整时窗未取过的日期，按已签收成交额分层，含10-22/10-28/10-29之一的当前钟图日期；包括T日[09:15,09:35)、T−1[15:00,15:05)、列计算和恢复/验收/发布/回读/收尾。原料日期含81热身日，CLOSEAUC在2023热身日和2024-01-02缺失为审核接受的定义结果。端到端外推≤12小时且其他准入通过即直接全期；超过则停在门后。逐列10个独立前缀、未来信息、逐年市场缺失、开盘价、CLOSEAUC合格末帧、共享同值及相关沿第13轮E验收，不以同一函数自比代替独立复算。

阶段签收逐对象SHA及原生回读，已完成日期从缺口集合排除。每轮新attempt保存启动/结束、代码/输入、scope/argv及控制收据；未来恢复用新的准入收据引用旧不可变原料，拒绝科学身份变化或损坏。最终完整回读后退役无消费者原料，保留SHA、停止/完成结论和删除凭证；最后运行结束后删除自有临时检出与热目录。运行期间约每分钟检查退出、进展、CPU/内存事件和容量，自己写的代码有缺陷先修复、推送后继续。

## 第15轮：容量分页、TPLUSONE与第3a批执行

本节执行第15轮PLAN的A–E；F/G及其文件由会话二负责。定义、冻结预注册和审核开头的用户决定不改。TPLUSONE复用第14轮价格核对：221例均相差1分，按用户确认的“不超过1分”标准一致，不重复核对。

### 开发前复用与本地产物

|入口|复用决定与证据|本轮改动|
|---|---|---|
|batch2.capacity_admission → prepare_szse344_model_inputs.capacity/listing → Objects.page|继续使用签收容量快照、原退役凭证、账户摘要和完整清单。第14轮1000条单页超时；610cb649在同一调用链用16条页通过|只给capacity_admission增加关键字参数listing_page_size，默认16；按610cb649的调用内替换方式传递并在正常返回或异常时恢复。模型线源码不改|
|scripts/tests/test_factor_candidates_batch2.py的容量快照测试|已有本地快照身份、CONTROL恢复和篡改拒绝测试|增加实际调用listing的分页传递测试，分别覆盖默认值、显式值、异常退出后的函数及CONTROL恢复|
|round14_support.preflight/require；run_factor_candidates_tplusone.registry；SignedMinutes及costs|沿用已有输入身份、环境锁、交易冻结、原生SHA和成本价计算|新attempt只提取和验收TPLUSONE5列；旧核对对象保持不可变|
|run_factor_candidates_batch3a_round14与batch3a归约候选及测试|第14轮已提供有界池、NumPy和批发布入口，17个本机测试通过，服务器实测尚未执行|复用后先做四日逐位回归、三项实测，再按第14轮PLAN完成新五日速度门；不得用合成测试替代历史结果|

本机任务目录为D:/MG/_TaskRuntime/sirui/factor-candidates-round15-a-20261105-01a1a775，预算128MiB、5000文件，消费者为聚焦测试、运行凭证和本轮审核；正式源码与报告以已推送Git为唯一保留源。每次pytest前检查无其他pytest，使用scripts/run_windows_pytest.py和独立basetemp；验收后普通删除无消费者测试载荷，审核凭证于2026-11-06复查。

### 账户可用条件

用户转告总控2026-11-05 00:50的分配：C/D/E等待wangly或wenjie先满足可用条件的一方。wangly须V4（guard-szse344-lr-v4-rerun-r01）scope退出且模型线发出释放通知；wenjie须沪市scope及r28控制器均退出，沪市PLAN记录683日签收。不设定时任务，本会话持续只读监控。可用后仍逐项执行正式运行前验收；账户合计16核、128GiB，guard不超过100GiB，交易日08:50–09:35冻结，不碰沪市scope。

每账户只保留一份本会话detached临时检出/tmp/<账户>-fc-round15-a-01a1a775，版本必须为已推送SHA；已有数据身份与账户可用性分别验收，不因换账户默认复制全套输入。空间包络沿本PLAN第14轮资源预算，重新核对当前账户基数、其他任务待写量、系统盘余量及tmpfs驻留。TPLUSONE沿用fc-batch2-tplusone-20261104-r01根的新attempt，不覆盖历史；第3a批新钟图及运行对象另用未使用路径。

# G1可见口径过夜提速与270列验收实施计划

**目标：**在2026-06-30的认证深市输入上定位并消除可见路径的规模瓶颈，保持ef5ae7fe逐位输出，完成270列验收、真值、定义差和来源拆分；必要时使用用户指定退路。

**执行时限：**2026-10-17 01:13:16至11:13:16 Asia/Shanghai，约10小时。阶段1预算1.5小时，优化预算约4小时，剩余时间优先实质验收与交付。全部独立阶段及时提交推送并核对wenjie版本。不提问；保守选择及未完成事项记入报告。

**约束：**main主目录；仅wenjie、run_guarded.py、16核/100G；周末按既有日历无需冻结；无新Doris、全历史、沪市生产/标定、收益研究或冻结面板重算；wangly只读。模型实际记录与配置已核对gpt-6.1-sol/xhigh，不创建子代理。

## 复用与差异

- benchmark_visible_g1.py：复用认证输入、参考表、_cached_engine和冻结R19的初始化；新增共用审计入口支持原定义/可见v1/v2，不另写评分引擎。
- formal_engine.build_formal_proxy_bank调用边界：审计包装只读取原有57成员数组、observable及order_id，保留SHA，不保存数组，也不改变归约。复用proxy_bank_telemetry.scorer_execution_seconds、阶段计时、F40遥测。
- formal_memory_pairs.MemoryPairCandidateStore：现有512MiB硬上限、不溢出；详细测批次字节、读取次数和候选规模。正式原定义stream在线归约作为执行路径对照。
- visible_candidate_policy：复用全部规则证明、候选资格及计数；优化时只改变执行，不改定义、冻结参数或默认深市路径。ef5ae7fe基准用科学模块身份核对，旧版逐位哈希与计数保留。
- formal_pair_stream / formal_pair_reduction / formal_f40_stages：先以剖析确定实际热点，再优先复用在线归约、优化变体和独立分量入口；优化逐项提交，未满足逐位一致的实现放弃。
- verify_visible_g1_degeneracy、visible_depth_match、audit_visible_factor_dependencies.reference_values/error_summary：复用合成270列联合比较、公开深度归约、原面板与防零误差尺度。
- 性能图直接读取既有baseline13/optimized13-stream股票日收据及Z-stock-day-counts.csv；复用标准Matplotlib，不读取公司逐笔数据，也不增加评分路径。函数级归约阶段直接读取FormalStockDayResult.pair_reduction_telemetry，仅在剖析收据中保存既有signature/transform聚合计时。
- formal_contexts.build_order_context_matrix的可见近触价贡献已按公开A资格写成零且可观测；F63的两种尺度审计须同步引用同一公开资格。只同步scale_comparison的context/coverage元数据，不改变values/coverage评分数组、公式、参数或策略为空的调用。回归覆盖V/X、v1/v2及盘口缺失；复用原build_scale_audit完整校验，保留默认F63及引擎失败集合对照。

## 阶段

1. 301630、002001、002712三种策略分别计时，慢股cProfile只保存函数聚合前80项；按股/策略及时保存小型收据。补13层订单数与候选数对照，时间足够加000725。
2. 根据热点逐项优化；13层代表股和合成输入比较57成员逐订单评分/observable哈希、270列位模式、三值计数。4/8/16进程重新计时，最活跃3层跑完。
3. 速度达标后，270列联合退化、50股合法端点扰动、全市场v2及逐成员真值/三值汇总、50股v1、深度全市场和G1样本的Z/R/A来源拆分。
4. 若优化后v2外推1–4小时且墙钟允许，直接全市场；否则约300股分16层、每层至少18股，包含最活跃3层。速度不作为停止理由。
5. 真值矛盾、完成后的退化/扰动不一致、新查询需求、默认深市测试失败集合扩大只停止对应部分；新异常自主修复。现有Linux11/Windows13失败不修改。

## 存储、恢复与清理

审计归约另保留每成员纯成交正分订单数、分数和、可观察订单数及A正分订单数，均为股票日汇总，不保留逐订单结果。公开对手BBO或深度状态缺失单独计数，不与合法可行集上的逻辑混合混为一类；深度未知时dm09资格为UNKNOWN，dm10可由缺少公开A余量确定为FALSE。

run_visible_g1_acceptance复用visible_g1_audit_common.evaluate、legal_price_scenarios、error_summary和reference_values；新增部分只安排股票、比较哈希、保存汇总和恢复身份。MemberTruthAudit复用feasible_set结果、decide/native_truth及登记分支，不另写评分。每成员每纯成交订单的公开资格/共同类型及可成交性证书各计一次，链上价格比较按实际匹配边计；这些计数不是正分订单数，也不是未经资格过滤的候选数。公开时序/数量/事件分支不新增原始属性条件，仍由原评分器执行；需要具体幅度的分支以公开A资格为审计对象。确定结论与原生类型、限价及数量逐一核对，原生可行集之外或真值无法核对均作为矛盾，不能当作通过。

仅F63审计元数据同步可跨执行版本复用已通过的扰动股票：先用verify_visible_g1_equivalence核对相同13层的57成员、270列和计数，并通过联合退化；恢复入口核对两个Git树只相差formal_contexts.py中规定的五行元数据写入，其他源码、输入、参数、股票和列集合、评分/真值入口SHA均一致。原收据SHA、真实执行commit及旧身份保留在reused_execution中，不能复用未通过或缺少收据的股票。不扩展为任意代码变更的缓存豁免。

来源拆分复用szse_visible_tables.classifications中的Z、R_a/R_b及公开A事实，既有Z探针不能独立切换R和A，故新增source_tables只构造八种输入组合。G1全部评分和270列沿用evaluate，深度沿用project_depth_match_events/aggregate_depth_match；源面板只读。Z/R/A的有符号贡献按六种开关顺序取Shapley均值，交互平均分配；纯成交/公开进场残差及当前原定义实现与冻结面板的基准残差分别保留。G1最终v2直接复用已完成的股票收据，避免再次计算；只保存股票日值和计时。

来源拆分逐股恢复绑定科学源码树、调度脚本SHA、输入/参数、股票/列集合及v2验收身份；只跳过身份一致的完整八组合股票收据。G1读取的每股v2还须匹配已通过的完整验收身份。缺失值不能作为连续贡献归零：有限值幅度汇总与无法归因数量、000→v2总缺失变化分别列出。

summarize_visible_g1_acceptance复用reference_values与G0的error_summary，只读取已验收收据及原始因子面板，汇总v4、270列定义差、59成员真值和来源结果。恢复比例在同一50股上取1−Σe_v2/Σe_v1，误差和为0时留空；另报逐位找回/失去、变近/变远的股票数。CSV使用标准csv保持股票前导零、定义SHA及未测空值，不套用Excel格式化流程。上下层三值字段明确为成员条件计数；上层提供union57全域摘要，不声称是该列独立判定次数。可见变换的原有diagnostics按股票日保留，供数量守恒、Z/R标签和截止状态汇总，不保存订单标签。

公司三表仅内存。逐订单判断、候选和匹配明细不持久化；只保留每股/策略270列、57成员哈希及三值计数、函数聚合剖析、阶段计时、运行身份和guard。接收方为优化等价校验、v4登记和最终审阅。

全市场交付另按每片最多400股打包270列股票日值和59成员计数，字段名集中保存，未测深度成员的逐订单正分/候选摘要留null；使用既有save_receipt的5MiB上界和回读。只拉取汇总及有界面板分片进入Git，不把全部逐股恢复文件重复同步到代码仓库。分阶段结束日志用compact_visible_g1_logs无损gzip，检查原日志属主、普通文件和已结束guard，解压SHA一致后才移除原日志；输入和股票结果不处理。常规验收不重复输出69条成员日志，每成员计时仍保存在股票日收据；函数剖析时保留成员进度。

规范结果根为/home/wenjie/hdd-store/outputs/sirui/sse-visible-g1-overnight-20261017。最终汇总预算64MiB，写入回读及重试峰值128MiB；单个压缩收据≤5MiB，完整日按有界股票批保存，可复用已验收成功批。系统盘额外峰值30MiB，原wenjie配额约5650/9766MiB、留有约4GiB；S3仅做指定前缀核验，桶实时剩余量未知，不以df推断。原有任务无业务进程，其他任务待写入预算未发现，保留至少3GiB系统盘余量。

热暂存仅使用现有共享编译依赖和guard本身的小型目录，受100G限制；不复制原始页，不创建磁盘候选溢出。输入及共享环境保护。成功股票摘要即刻持久保存并回读；本阶段无消费者的自有临时材料清理后保存凭证。结束时核对实际保留量、无残留业务进程、五项版本状态。


## 优化1：正式响应批执行

在线归约复用：VisiblePairReducerSink按既有cache_group把冻结规格分为A与三值两个资格域，分别调用原PairReductionPlan和PairReducerSink。每批先筛资格，再进入原列式评分、local-best、BBO精确匹配及其他在线归约；VisibleReducedPairSource在当前评分域返回对应的正式PairReductionResult。未另写评分核或匹配目标。旧内存入口保留作参考，驱动显式选择stream；策略为空的深市路径保持原调用。候选出现次数先在原始候选批按序列统计，在原matching缓存未命中处计入成员，保持既有计数语义。局部v1/v2、有/无纯成交及双资格域比较通过，Windows原引擎13项失败集合相同；13层、联合退化与Linux验收待分发执行。

v1对照按原登记的m_v=I(E>0)执行，覆盖逐单marketability、上下文x15及响应动作主动性增量；v2及策略为空仍使用冻结连续marketability。这属于对照定义接入，不计作执行优化，不把v1→v2的变化全归因于纯成交参与。v1登记文件保持原样；局部公开事实/连续值及响应列式与标量一致测试通过，Windows默认引擎13项失败集合与先前相同。Linux、v2逐位及业务对照在分发后核对。

第二项执行复用：内存候选的build_pair_stream_transform对已有列式变换，改用build_pair_stream_array_transform与ScoredPairArrays；资格、local-best、候选数量及三值计数入口不变。逐条_time_kernel和查前态的参考变换可由reference_pair_transforms保留用于对照。局部六类变换精确相等；13层、冻结退化及Linux集合仍须按当前版本验收。000725原定义实测216.26秒，F40约74.00秒；可见参考路径在f11的逐边变换处继续剖析，不能以未完成计时宣称达标。

阶段1已定位：301630可见v2参考响应变换418.86/422.62秒，时间核12,438,927次；候选17,809条/8.9MB，内存上限未触发。原定义同框架stream约1.3秒，F40约0.05–0.07秒。

函数级决定：formal_scorers._build_response_pair_transform在可见策略存在时复用formal_response_engine.ResponseBatchEvaluator，直接传入既有PairScoreSignature、ResponseKernelSignature和原rules；禁用跨边/自适应裁剪以保留完整逐边结果，原local-best不改。原函数参考分支保留作科学等价审计；默认深市策略为空时不改调用行为。批量action profile对纯成交的queue分支仍为0，匹配前资格和已有计数调用不改。局部6种正/零贡献对照逐位通过，Windows13项失败集合不变。Linux及13层基准对照在分发后执行，未通过前不登记为优化验收完成。

优化1已通过13层57成员/270列/原有计数逐位对照及270列联合退化。候选采用分层容量：公开订单超过20万的股票8GiB，其余2GiB。认证当日仅000725达到极重层，16进程候选预算上界38GiB；100G scope其余空间用于公开输入、回放、评分及归约，仍禁止磁盘候选溢出。此容量配置不改变候选内容或评分，分发后再次核对13层及合成结果，监控最活跃层实际峰值后选择4/8/16并发。

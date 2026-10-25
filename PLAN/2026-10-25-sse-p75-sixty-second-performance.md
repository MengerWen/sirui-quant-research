# 沪市 P75 六十秒性能实施计划

目标是在同一认证 P75 日、16 核、100 GiB、swap 0 下，将完整业务命令控制在 60 秒以内，保持 public v5、340 源列、518 注册身份、八组结构参数及 θ_mkt 从本包 θ_bbo 派生的合同。延续已签收的认证热页、Q_equity 缓存及 Numba 预热条件；计时包含读取核验、计算、汇总、压缩、发布、完整持久回读及收尾，不复用旧数值支持冒充计算。

当前本地和 wenjie 均为已发布 main `0e06f3b86a636e822d3033079d2446f757e941cc`。前次实际数值版本 `c56482f843cb2c7ff6e68b63cb807fa47491c525` 的两次完整运行是 172.326、172.818 秒；本轮先回读原始 guard 和逐股记录。wenjie 当前无业务计算；wangly 的正式因子任务仍依赖 `5fe63b58b5b1652d4394b97fe504831686657f99`，本次不更新或中断该账户。可控制模型和本轮运行记录已核对为 gpt-6.1-sol / xhigh，不使用子代理。

## 函数级复用评核

| 入口与调用链 | 已有合同、证据与限制 | 实施决定 |
|---|---|---|
| `verify_sse_calibration_pilot.main` → `pool_run` → `collect_stock` | 已签收 2,296 股，第一遍约 70 秒、第二遍约 56 秒，实际核数约 15.8–15.9 | 直接复用来源、阶段依赖、16 核与字节准入；先按逐股字段还原 CPU 成本，性能结论用完整命令验证 |
| `sse_public_adapter.build_public_input` → 原生认证状态机 → `build_certified_sse_prestate` → 公共整数生命周期 | 原生/数值逐字段、dtype、宽整数、小样本与整日结果已签收；包含 Python 列表、Nullable 列、前后态复制 | 保留原生资格与整数语义，优先扩展既有数值缓冲和投影，不另造回放规则；以重股剖析确定消除哪次物化 |
| `collect_kernels` → `_StreamingCalibrationSummarySink` → 精确股票日支持 | 共用深市直接配对数组和批次；五项尺度、正零缺失计数与原版完全一致 | 复用候选及精确充分统计；核对重复准备、排序和频数处理，不近似分位数 |
| `pack_public_input` / `unpack_public_input` → `AnonymousByteArena` | RAM 内约 5.08 GB 压缩交接，完整 SHA、只读封口、零磁盘快照；仍有 Python 对象编码与恢复 | 先测序列化和对象分配占比，再选择减少物化或保留进程内只读输入；所有完整输入只存在 RAM |
| `PairReducerSink` / `BboResponseInputs` / `BboWindowFeatureCache` / `_reduce_zero_penalty_responses` | 双变体共享几何和窗口，幅度、正计数与归约独立；窗口对仍可能大量枚举 | 复用精确资格和原 float64 乘法顺序；检查已有区间及索引能力。采用剪枝须有保守界和独立穷举对照，边界回退原计算 |
| `collect_f40_stage` / `build_f40_trade_episodes` / `build_f40_candidates` | 四阶段冻结顺序与一次匹配保持；旧运行约 25 秒，读取同一份紧凑事实 | 复用已有内存/准备缓存和匹配内核，核对各阶段重复解码及准备，保持分位数与归档身份 |
| `publish_bundle` / `ObjectPublication` / `verify_closeout` / `remove_day` | 原始 SHA、全部 41,328 支持数组与 2,296 事实恢复已签收 | 完整保留。仅通过共享必要数据、并行或批量化降低成本，不跳过发布、回读或删除前凭证 |

## 实施与判定

1. 回读已签收逐股记录和 guard，重放 60 秒速度判定；按输入构建、候选、编码恢复、结构及 F40 分解 CPU。已有完整计时可直接复用，不重跑旧整日基线。
2. 含重股 600584、600667 的最小真实剖析定位热点；已有单股和进程数一致性证据沿用。新增算法或数值路径先用同一真实输入和穷举参考验证全部支持、计数、身份和 dtype。
3. 对测得的热点逐项修改并完成相称回归，最小完整集合独立提交和推送；核对 GitHub 目标 SHA、无运行引用与服务器清洁状态，再快进同步 wenjie。
4. 只在候选已通过有界正确性及局部性能检查后运行完整 P75。全部股票与原版严格对照，实际记录阶段 CPU、吞吐、内存、IO 和完整持久回读；最终版本完整命令须低于 60 秒。
5. 报告准备条件、已缩减检查、实际限制和代码身份，清理本轮无消费者材料并核对空间。不启动 601 日、正式因子或新增 Doris 查询。

## 文件与空间

本轮结果前缀 `/home/wenjie/hdd-store/outputs/sirui/sse-p75-60s-20261025/`，只保留当前最佳、当前待验收和必要异常证据；新增主体峰值 1 GiB，诊断 64 MiB。前次基线与 r19/r20 保留作全股参考，不列入本轮清理。复用已经验收的 Q 索引规范来源；完整 FactorInput 和可逆事件不得落盘。

热根 `/tmp/wenjie-sse-calibration-60s-20261025`，认证原始页约 322 MiB，Q 索引约 32 MiB；派生支持、事实及归档同时存在的额外热峰值沿用 4 GiB，上述热文件和全部工作进程一起计入 100 GiB。系统盘控制根 `/home/wenjie/.local/state/sirui/sse-p75-60s-20261025/` 上限 32 MiB，沿用个人 ext4 至少 3 GiB 余量；实际启动前重新核对。编译缓存绑定本轮代码和标准运行环境，有界保留供复测。

每次完整验收后立即退役被替代的自有试跑载荷，保留原 SHA、配置、计时、比较和缺失验收；失败写入保留恢复副本并停止后续业务。S3 可靠剩余配额仍须当次权限证据，未知时只执行本轮有界任务。最终报告记录实际增量、保留能力、清理凭证和 2026-10-31 用途复查。

## 同次两遍候选流的复用依据

`produce_pair_candidate_stream` 的窗口枚举、门控、重叠检查和原始列生成不依赖估计后的核参数；两遍的日期、报价单位、公开输入、3.11 秒窗口和 0.10 数量门相同。现有 `MemoryPairCandidateSink` 只接受 Arrow，并由可见候选策略选择；不能为沪市定参启用会改变生命周期的可见策略。复用 `PairCandidateBatchView`、原 `_PairSinkDispatcher`、统计类型和原评分 sink，在同次 resident 股票所有者内保留结构 consumer 的 19 列只读数组。第一遍仍由原深市核汇总 sink 计算新尺度，第二遍仍新建原结构 sink 并绑定本次尺度。

候选交接对象持有原 FactorInput 身份、窗口和报价身份，检查门控和源帧身份，不能跨输入或跨运行读取；不创建文件、不保存旧分数。共享原子字节准入上限 32 GiB，与全部公开输入和工作进程一起受 100 GiB guard 限制；不能容纳完整股票时释放该股票的部分缓存，第二遍重新枚举全部候选。当前流的拒绝及接受计数保留原枚举证据，第二遍实际计时重新记录。验收比较两种路径的全部核汇总、支持位值、权重、正计数和 F40 源，测试预算不足、空流、不同输入和合同拒绝。

第一遍 `SharedArtifacts.canonical_events` 和 `_produce_pair_candidate_source(prepared_inputs=...)` 已持有本次精确标准化块及 orders/cancels/CSR。候选交接对象同时保留这两个既有表示；第二遍在同一 FactorInput、窗口、报价及门合同下复用它们。避免重复标准化、索引和子事件 CSR 构造，不新增字段推断或另一套配对定义。

## 共享响应上下文的复用依据

沪市结构计划消费两个本地最佳和 BBO，`response_plan.outputs` 为空；`PairReducerSink.bind_context` 仍构建通用响应 evaluator 的逐事件触发字典和时间树。沿用计划中明确的 outputs，空计划不建立 evaluator。仅在调用方明确不要求返回完整股票上下文且所有 sink 都没有通用响应输出时，`build_pair_stock_context` 复用原空响应表示，保留生命周期、订单和撤单查找。标记 response_complete，带响应输出的 evaluator 拒绝不完整上下文。p03 等结构观测继续消费原完整 market_impacts，BBO 使用原公开前态；不改变任一支持来源。

## F40 调度的复用依据

既有 `collect_f40_stage` 已返回每股 episodes 和全候选计数，pilot 却按代码顺序派发，r09 匹配阶段只用到平均 9.86 核。沿用同一阶段 consumer 和 16 进程池，初始按源字节降序，后续按上阶段实际候选数或 episodes×orders 降序派发。权重只用于派发顺序，不参与支持或参数；返回结果仍按代码排序。补充每阶段最慢 16 股的 CPU、墙钟与原计数，给出有界调度证据。

## 首项实现依据

完整回读 r19 的原 summary 与 guard，SHA 分别为 `11e1e70aaf8627372459b1fd4e99d6905f64a6ac543e91e76cf21b937ef96b9a`、`7c531ccd344a3ac468b0f5f9a31ad30aee93cc870536bc436b8752db118ff6d2`。第一遍累计股票 CPU 1126.60 秒，公开构建 worker 墙钟 786.65 秒，其中重建、事实、前态和公开投影分别累计 155.54、42.73、167.89、390.28 CPU 秒；输入编码 110.71 worker 秒。第二遍恢复 91.44 worker 秒，采集 747.14 worker 秒。已重放完整命令的 60 秒判定，172.326 秒明确未通过，无需重跑旧整日。

`StructuralCalibrationConsumer._consume` 已使用 `STRUCTURAL_EVENT_PRESTATE_COLUMNS` 和精确 Top5 档数/边界投影；`formal_recovery._visible_submitted_depth` 在该表示上保持原入档判定，公共 `_compiled_replay` 的负 TopN 模式仍扫描五档，仅不生成列表缓冲。`price_level_qty_pre` 只由完整公开输入构建和替换消费，不被本次 formal 定参原语读取。首项扩展复用这份结构投影，加入原生完整性与执行字段，保留所有原始验证；默认完整公开输入入口保持兼容。验证逐字段、dtype、全股支持和双变体，不能仅凭列减少认定提速。

## 双变体一次遍历的复用依据

服务器 `projection-profile-r01` 的 600584、600667 已逐项通过旧 r19 的五项 kernel、全部结构与双变体支持身份及 F40 事实 SHA 对照。600584 结构剖析中 `_compute_weighted_action_windows` 自耗 7.99 秒、`_consume_actions` 自耗 7.00 秒；当前两套 reducer 仍各做评分和局部归约，并复制窗口缓存。复用 `PairReducerSink` 的评分及局部归约，仅追加第二变体的 `BboResponseInputs` 和 collector；同一 own/opp 几何只调用一次原窗口生成函数，再分别调用原 `_reduce_zero_penalty_responses`。几何、参数或来源不一致则回退各自 collector。共享计数单列记录，不作为缓存命中。独立双 reducer 继续作为精确测试参考。

零门限双变体的动作分组直接复用 `_action_group_codes` 的首次出现次序，跳过每批约 1.4 秒（重股累计）的键排序；默认规范排序入口保留。分组键、组内每条幅度、原乘法、整数正计数与最终最大值相同，动作组的内部排列不进入支持定义。缓存身份明确包含分组次序模式，单独模式及不兼容输入仍走原入口。public v5 的退让幅度只读取旧单余量和新单数量，撤单量查找留在实际使用该量的 v3 分支。

## 同进程保留公开输入的复用依据

已有匿名内存路径虽避免持久快照，仍累计花费 110.71 worker 秒编码、91.44 worker 秒恢复。继续复用 `worker`、`checked_pool`、fork executor、内存 guard 和同一 FactorInput；新增可选驻留模式，让第一遍任务在所属工作进程保留只读输入。全局 θ 冻结后，向相同进程传入参数，并通过 16 方屏障确保每个进程只处理一次自己的驻留股票。完成结构采集即释放进程。输入不编码、不跨 IPC、不落盘；完整数值工作仍在同一计时命令内。账户累计内存由既有 100 GiB guard 约束，超限不能降级冒充通过。正确性用同一进程的输入重复消费和全股基线对照验收。

驻留调度复用已完成同日剖析的逐股 CPU 耗时，按两个阶段的相对工作量平衡 16 份股票。参考 summary 必须与当前原始页、日期、股票集合、范围和核配置完全相同；只读取 cpu_seconds 决定顺序，不读取任何旧 kernel、支持或冻结参数。第一遍同样采用 16 方屏障，确保每个进程恰好接收一份平衡分片；两遍均在同一业务命令内重新计算。保留参考 SHA、分片、预期负载和实测 CPU，驻留输入的内存按整个 guard scope 准入，不再把匿名 arena 的 16 GiB 上限误记为驻留缓存上限。

主运行副本因另一个 Python 进程仍引用而暂留 `14e11b548357bd120a63d6a3873baf4aa9249056`。本轮为隔离验证创建 `/home/wenjie/src/sirui-sse60-20261025` detached worktree，起点为已推送 main 的 `1aba141ba914d81e89648d829f6da0c54d83397f`；源码来自 GitHub，未移动或中断原运行。后续完整交付仍须在主副本无引用时快进同步，并清理这个自有 worktree。

## 生命周期子事件的复用依据

`formal_engine.build_lifecycle` 在显式 FactorInput 下复用该生命周期标量列，但 `pair_direct_preparation=True` 另从规范事件构造 `PreparedPairCandidateInputs` 的整数 CSR；`write_f40_source` 在 `canonical_events` 存在时也直接投影被动成交。八组结构参数的分阶段路径不读取生命周期中的逐笔字典。既有 `clean_lifecycle(materialize_children=False)` 已在核尺度投影上验收，可直接扩展到要求 direct pairs 的结构投影，保留完整标量寿命、守恒、资格与事件输入。默认完整 FactorInput 仍保留逐笔字典；数值快速路径不适用时沿用完整回放。逐标量列、支持、双变体、F40 字节身份及宽整数继续对照。

## 结构前态单成交腿的复用依据

深市 `StructuralCalibrationConsumer` 已明确使用 `STRUCTURAL_EVENT_PRESTATE_LEGS=(order,trade_bid,cancel)`；市场冲击、BBO、P03 和 V32 按事件去重，F16/F85 读取委托或撤单。沪市结构投影复用相同输出腿，底层盘口仍逐原生事件完整更新。公开逻辑入场使用首笔成交的共同盘口；买卖方向、数量、价格、入场时间、队列与金额资格再按公开事实覆盖，因此卖方入场也能从该共同盘口构造。须同时验证买卖、纯成交、余量与静态挂单、原生/数值和宽整数，并以整日支持及 F40 原 SHA 验收。

## 认证页读取的复用依据

`read_sse_tables` 沿用 `stage_day` 的逐页大小/SHA 核验，但现有 279 个 Parquet 解码依次执行，且逐行调用 Python 规范化股票代码。深市范围页已有 `group_code_page` 的 distinct-code factorize 模式；它的补零与空值拒绝不等于此认证入口的 decode/split 规则，因此只复用 factorize 的执行方式，标签继续执行原变换，含空值时回退原映射。使用 16 个线程并行调用原 `pd.read_parquet`，按原路径次序拼接；比较混合 bytes/字符串/空值及源列 dtype、页次序，不改变任何资格或来源 SHA。

热页 SHA 核验同样按最多 16 个线程调用原 `sha`，按审计顺序归集路径。仅并行读取已存在的认证热页，缺失页仍按原入口有序恢复，保留全部字节和 SHA 检查，不扩大服务器出口并发。来源身份不加入计时字段；核验、解码及分组耗时另列在 summary，便于区分 IO 波动与计算开销。

## BBO 零幅度方向的复用依据

`resident-profile-r01` 的 600584 结构剖析仍枚举 962,536,850 个共享窗口对，原窗口生成与共享归约累计 25.52 秒。`_zero_penalty_amplitudes` 已给出每个动作组的严格正幅度最大值，追价与退让方向分别有原生定义。若两个变体该方向的最大值均为零，则该方向每条候选的原乘积均不为正，对最大值和严格正计数均无贡献。复用 `support_windows` 的 own/opp 子轴和 `_linear_response_features` 的全部资格及原 NumPy exp，仅在枚举前按非零幅度拆分方向轴；零幅度和下溢边界仍用独立原 collector 对照。

## 原生交易阶段编码的复用依据

重股剖析中 `_encode_segments` 单遍约 0.50–0.53 秒；两遍均对已为整数的序列逐行做 float/整数转换、阶段字符串规范化和 Python 排序。该入口的 `_SegmentLookup` 支持直接整数轴，阶段标签可复用 distinct-code factorize。仅在绝对值不超过 2^53 的整数序列上使用数组排序、去重及标签映射，保持原标量转换的可表示域和冲突错误；其他输入继续原标量路径。测试以相同序列的字符串形式进入原路径，比较乱序、重复、空白、空值、阶段冲突及边界。

## BBO 精确窗口计数与最大值剪枝的复用依据

方向筛选后的 600584 仍有 470,477,612 个共享窗口对，两个变体的最大值与正值计数可以继续分开计算。现有 replacement range index 处理匹配图节点，不能直接回答按 BBO 时间窗和被动报价门限的事件计数。扩展既有 `formal_bbo_response_features` 数值模块：按事件轴建小块树，以区间内报价最小/最大值精确计数；只在时间、序列单调且全部正幅度的保守最小乘积仍严格为正时使用此计数，否则回退原遍历。

最大值只排除已被保守上界证明不可能提高的窗口。原指数参数 x 非负，利用 `exp(0.0010006)>1/0.999`，得到 `exp(-x)≤0.999^floor(x/0.0010006)`；指数步数最多取 80000，只会放宽上界。上界另向上留出 1e-12 的浮点运算余量，树中保存当前 best/strength 的最小值。每个 2048 动作块重建当前窗口内的树；未剪掉的点仍调用原资格、原 NumPy exp、原强度乘法及原最大值归约。该余量只决定是否继续原计算，不改任何输出数值。测试包括原穷举对照、重复批次、两方向/两变体、下溢回退、随机边界与保守界。px/act 的 own/opp 严格正候选计数单独保留，以便与独立完整枚举核对。

## F40 匹配候选内存复用的复用依据

`match_streamed_f40` 已通过 `_CandidateMemoryReplay` 在计数和 CSR 填充之间复用同次匹配候选；原默认 16 MiB 超出后会重新生成。P75 当前匹配阶段约 15 秒、实际 CPU 约 200 秒，100 GiB guard 下约 19 GiB 峰值尚有空间。单日入口显式开放每个工作进程 0–1024 MiB 的既有缓存预算，16 核合计最多增加 16 GiB；沿用原字节准入、只读快照、超预算重新生成和全部匹配规则。通过相同事实、冻结参数和匹配 SHA 对照测量收益，保存实际预算，不改变通用生产默认。

## 公开逻辑入场端点的复用依据

`public_order_facts` 与 `build_public_input` 当前多次遍历同一批 `LogicalOrder`、初始成交列表及入场端点。公开事实投影内部增加首条原生序列/时间、原生 A、最后初始成交及完整初始执行极值；保留公开默认返回 schema。逻辑入场、余量替换和 Q_equity 末端映射统一读取该表，使用 Int64 端点保留大于 2^53 的原生 ID/序列。复用同一原生资格与事实定义，逐字段、dtype、双方向、窗口边界和整日科学身份继续验收。

## 原生输入规范化的复用依据

`lowlat.events._normalize_string_dictionary` 已在深市标准化入口复用 distinct 标签，且对混合类型与缺失保留原变换。沪市原生入口复用该函数处理代码、方向和订单类型；已为 int64 的列不再重复转换。原生序列唯一时，按序列稳定排序与“先按接收时间取重、再按序列排序”严格等价，保留重复序列原路径和全部状态机验证。公共标准化的 object vendor 列将缺失值直接规范为 pd.NA，非缺失部分复用既有字典函数，避免对每条空值执行 Python 回调。测试保留大小写、混合类型、空值、重复接收、乱序与宽整数合同。

## 结构定参后态投影的复用依据

逐函数核对 `grid_from_causal_quote_rows`、`temporal_quote_frame`、BBO、P03、F16/F85、F31 和冲击采集链后，后态唯一读取方为 V32 格点，实际只消费时间、事件位置、买卖最优价量六列。其他结构原语读取前态或规范事件。复用 `_materialize_post_state` 的已有列投影能力，沪市认证入口增加独立后态列选择；原生后态暂留 seq/event_leg 供余量映射，公开投影后只交付六列。完整入口保留原后态 schema，未加速入口从同一原生完整后态选择相同列。通过全部方向、初始成交/余量/静态订单、宽整数、完整前态及后态子集逐字段比较和整日科学身份验收。

## 公开投影直接交付的复用依据

`build_public_input(kernel_projection=True)` 已直接交付原生资格下的公开规范事件与标量生命周期，避免重复调用通用 `substitute_public_input`。结构路径在同一原生资格下复用该分支，并一次对齐公开事实；补齐通用入口的 visible_has_add、initial_quantity、side_sign、入场末端盘口以及前态价格/数量/时间替换。全部公开事件和寿命标量仍由同一事实覆盖，复用原 `assert_public_input` 和 `summarize_public_input` 验收。完整通用入口继续由原替换函数处理，结构路径的前态子集、事件、生命周期及后态子集逐列精确对照该通用入口。

## 规范事件数值列的复用依据

深市 `StructuralCalibrationConsumer` 和核尺度 consumer 在标准化后调用 `attach_numeric_events`，直接交付只读 kind/side/ord_type 与整数数组；沪市原生认证后的适配器仍只传 DataFrame，使同一 `_prepare_inputs` 再逐行做字符串规范化。沪市接入原函数的值域检查和失败回退，数值内核、源帧、资格及事件顺序保持原样。前态和公开完整输入的既有精确对照覆盖该调用链。

`_materialize` 已按数值内核的 source 位置取出原生 selected 帧，`execution_event_fields` 却再次给整份事件建索引并取同一批行。提取该函数的源行计算能力，默认位置查询入口继续复用它；数值物化直接交付已选中的原生行。成交价与方向的 SSE/SZSE 定义保持同一实现，重复、乱序位置及宽价格逐值对照原位置查询入口。

## BBO 批内下界更新的复用依据

复用 `_pruned_ranges` 现有报价树和保守上界，在保留候选叶片后更新本批响应下界，再用于后续动作的查询。由 `exp(0.0010004)<1/0.999`，可取 `0.999^ceil(x/0.0010004)` 作为 `exp(-x)` 的下界；x 向上留出浮点余量，原强度和幅度的每次乘法、归一化除法再以 `nextafter(...,0)` 向下收紧。下界只代表已保留、随后必经原精确评分的候选。它不写入最终 best，不能独立成为支持值。最大值剪枝仍用原保守上界；严格正计数保持原精确树查询。每块最多 65536 动作，逐叶更新下界可减少大量 Python 小块往返；测试直接比较保留候选的原 NumPy 最大值与完整穷举结果，覆盖弱强度、下溢、双变体和随机窗口。

## 原生资格循环的复用依据

重股 `reconstruct_sse_orders` 单股约 2.6 CPU 秒，`public_order_facts` 约 0.8 秒。现有 `_compiled_replay` 已有整数 ID、价格坐标和 FIFO 队列表示，但它的缺失引用及资格合同属于公共前态，不能替代 `SSEOrderBook.apply_source_event` 的严格原生资格。因此在既有 `event_prestate_accel` 内增加原生源账本数值循环，复用 `_slots`、只读数值列、价格坐标和预编译入口，逐条执行原 native A、连续/集合竞价 T、D、FIFO、最优价、主动方未有 A、初始撮合延续与闭合、余量耗尽及整数守恒检查。仅在不捕获盘口、不带回调或外部提交证据的路径使用；无法证明的值域及异常一律回到原 Python 入口取得原错误。

输出仍构建同一 `LogicalOrder`、初始/被动成交和撤单列表，默认完整盘口入口不变。数值循环同时保留公开事实需要的首条、A、初始末端、数量及执行极值数组，供 `public_order_facts` 复用，避免再次逐订单扫描。公开事实默认 schema、dtype、宽整数及全部诊断必须与原生入口精确一致；先做构造和非法转移差分测试，再验收重股与全 P75。

仅在公开定参投影显式请求时省略 LogicalOrder 对象物化：`public_order_facts`、认证前态和交付诊断所需数据均已由同次严格数组账本提供。默认回放仍构建原对象和逐笔列表。未物化时 orders 明确为 None，原始订单对象消费者收到显式错误；不能把缺少对象伪装为空股票。公开事实与全部诊断用同次完整回放逐项对照，原生资格检查、守恒和撮合闭合仍完整执行。

## 标量生命周期物化的复用依据

`clean_lifecycle(materialize_children=False)` 已停用逐笔字典，但仍把全部事件的序列、ID、价格和时间转为 Python 列表，并逐条规范化未消费的 vendor_trade；这些值只在子事件物化时读取。标量入口改用原只读时间数组及向量索引，未被消费的子事件列表转换留在 materialize_children 分支。`inferred_optional` 在无缺失时直接交付 int64，有缺失时按原 schema 交付含 pd.NA 的 object 数组；全空 vendor_cancel 复用原 None 结果。完整生命周期列、资格和所有标量 dtype 保持不变，用原公开适配的完整标量差分及生命周期测试验收。

`_BuildSharedArtifacts.build_lifecycle` 在显式 FactorInput 或 prepared_pair_lifecycle 存在时，只消费 `_prepare_direct_pair_inputs` 的第二个返回值，却仍重建并丢弃一份 pair lifecycle DataFrame。该函数增加独立物化选择，在已有生命周期的两个调用点直接返回原 orders/cancels/CSR，跳过未被消费的表、可空列、终态和文本数组构造；默认入口仍返回原表。PreparedPairCandidateInputs 的全部字段与原入口逐数组比较，两阶段均沿用同一直接配对逻辑。

上下界的常数以二阶泰勒下界和三阶余项上界校核：`1+t+t²/2` 在 t=0.0010006 时已大于 1/0.999；`1+t+t²/2+(t³/6)/(1-t/4)` 在 t=0.0010004 时小于 1/0.999。较密的指数步长只收紧查询界，输出仍逐条使用原指数、强度和幅度。边界测试覆盖两种步长的相邻浮点、正常和下溢区域。

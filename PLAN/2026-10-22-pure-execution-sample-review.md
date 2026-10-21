# 纯成交新单与撤退分盘口抽样复核实施计划

目标：只在 wenjie 对 2026-06-30 的有限股票复算 native、px、act，捕获订单级证据，逐位复核 r2 的 352 列，并完成 W1–W5 的描述和归因。

执行边界：固定 szse-matching-episodes-v6、既有认证三表与 R19 参数；零 Doris 查询；不改生产定义、注册、默认配置、回放、event_prestate 或算法；不访问 wangly。用户已授权本轮诊断、证据和报告提交推送 main。沿用主工作目录，不创建 worktree；不调用子代理或业务模型。主会话配置及实际运行记录已核对为 gpt-6.1-sol / xhigh。

## 复用评核

|入口|实现、调用链与核对依据|决定与限制|
|---|---|---|
|run_sse_visible_v3_acceptance.prepare / audits.server_inputs.load_raw|检查 G0 manifest 身份、分片 SHA，读取认证 parquet，构建频道闭合证据与冻结引擎；prepare 禁用 Doris 网关。既有 r2 验收记录：2,888 股、三遍、352 列。|直接复用，闭合证据必须来自完整认证输入，不能以抽样股票代替全频道见证。原始输入仅驻留内存，不复制认证分片，不新增逐笔缓存。|
|run_sse_visible_substitution.stock_inputs / validate_stock_day|原始三表构建 ReplayPlan、公开订单事实、历史基线，按 v6 拒绝数据合同异常。|直接复用。明确拒绝的股票按同类排名递补。|
|common.evaluate / depth_projection|正式引擎与 DM 归约，同一入口捕获订单分数与生命周期。r2 98 项相关测试通过；上一轮成功引擎 CPU 14,606.85 秒，000725 单遍约 578–688 秒。|直接复用，排除 000725。本轮不设速度门、不运行性能探索；用股级进程并行，记录实际 CPU、墙钟、scope 内存与吞吐。|
|formal_scorers._matched_pair_output / _chain_output / formal_f40_stages.score_f40_paths|双端订单归约、链条与 f40 路径证据均已存在。|只读包装，返回原对象，不修改输入。完整订单分数只在单股内存中比较，持久化仅分类统计、抽样行及 352 列向量。|
|PairReducerSink.finish / ResponseBatchEvaluator._batch_action_profiles / public_response_profiles|已有 branch_reductions 与 branch_trace 只保留分支充分统计，无法追溯具体订单和替代撤退分。|新增任务专用诊断收集器，复用公共公式和归约入口；不改生产文件。替代口径仅离线作用于捕获的边，报告候选/匹配支持范围，不宣称重跑定义。|
|summarize_sse_substitution_acceptance_r2.exact_equal / metrics|有限浮点 uint64 逐位相等，双方 NaN 等价；相对差分母和秩相关已有实现。|直接复用，选择与比较均使用相同口径。|
|formal_response_templates.build_response_action_table / score_response_factor_bank；formal_response_audit.gather_response_winners|targetrepair 属于模板银行，赢家证据包含 old_order_id、response_order_id、事件、动作与配对距离；不是经典 BBO collector 的输出。|直接复用原模板赢家；以旧单、新单、事件距离、时间距离及撤前余量关联精确撤单候选。市价纳入诊断只复制 encoded action 的资格数组，不改正式输入。|
|formal_engine._StockDayExecution._aggregate_specification；formal_aggregation.factor_observability|最终订单分数经过生命周期质量和动态观察期门；原始边分数不能直接与最终向量比较。|只观察正式执行的 horizon、质量及订单轴；离线使用原输出封装、原 observability 和源列归约。经典替代先重选边、再重建动态 anchors；f38/f41 保留原链条。|
|score_same_level_refresh / score_bbo_following_run / score_queue_priority_component；score_f40_paths|公共评分函数可消费内存中的既有 PairReductionResult；f40 显式返回路径边和分数。|纯成交纳入的市价诊断沿用原配对分数、变换、匹配、链条和观察期；不运行额外正式引擎、不改因子默认。元数据用紧凑数组按实际动作归并，避免 Python 候选对象长期驻留。|
|algorithm_purpose_factors._reduce_purposes_v2|p01–p04、p06、p17、p18 显式消费被动性及相应贡献；f63 是既有 union 与 x06 投影。|复制本轮诊断需要的贡献数组，仅对部分成交后挂出订单将被动性恢复为 0，其他 union、刷新、冲击和观察条件固定。|

## 执行步骤

1. 核对本地、GitHub、wenjie 的 main 与工作区；核对进程及检出引用、环境、个人配额、S3 和 tmpfs。保留其他任务的未提交改动。
2. 提交推送诊断入口，wenjie 快进到目标 commit；通过 run_guarded.py 校验全部认证 manifest 与分片，并读取 r2 向量。固定四股，按指定十一列的两个方向选差异最大股，再补 f40/f45/f47 活跃居中股；重复合并，排除 000725。
3. 对选股并行执行三遍。每股一次准备回放与公开输入；所有包装只观察，原始返回值不变。先逐位比较股票日向量，再使用通过核对的诊断证据；不一致则修正诊断并重跑受影响股。
4. 汇总纯成交订单的价格、成交档数、对手方挂单及余量来源、前后 BBO、邻近重复订单、真实类型；拆分 f40/f33 的自身及其他订单差异。离线计算撤退分两种替代口径，列明支持范围及归约限制。完成排队冲击和部分成交后挂出的补充诊断。
5. 写报告与有界证据，所有描述和建议标注【事实】或【推测】。核对样本、分母、逐位一致性、实际耗时、资源和空间，提交推送、同步并分别记录四项状态。

## 存储与恢复

- 规范结果：/home/wenjie/hdd-store/outputs/sirui/pure-execution-sample-review-20261022；只保存摘要、抽样盘口派生行、三遍小型股票日向量、身份、日志和 guard。预算最终 32 MiB、失败重试及发布峰值 64 MiB。
- 热数据只驻留内存；不创建原始/完整订单长表落盘，不复制全市场缓存。若需恢复，重读认证原始来源和已通过逐位比较的单股摘要，不把缺少订单证据当作已有证据。
- ext4 预检 quota 使用 6,588,900 KiB / 10,000,000 KiB，剩余约 3.25 GiB；本轮新增源码和小凭证预算 5 MiB。tmpfs 可用约 351 GiB，但本轮总 scope 仍限 100G。
- 当前未见 wenjie 业务计算进程；其他聊天的待运行任务及待写入量无法仅凭进程表确认，启动前再次检查，本轮有界新增不预占长期容量。S3FS df 的 64P 不作为可用容量；使用既有账户摘要和小文件回读探针核对。
- 上述保留材料供本轮人工决策使用，2026-11-22 复查。认证缓存与 r2 唯一来源继续保留，不清理其他任务材料。只生成抽样证据，没有完整订单表可供后续任意回溯；重建需认证输入及本轮已发布源码。

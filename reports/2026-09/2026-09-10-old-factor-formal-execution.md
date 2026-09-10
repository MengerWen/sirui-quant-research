# 旧因子正式评分执行记录

正式范围为冻结清单中的 601 日（2024-01-02 至 2026-06-30），使用 R19 runtime。因子计算、标签生成、收益与形状评价分别验收。完整单日性能和全期交付尚未通过。

## 基础配置及启动检查

基础配置为 `因子/algobench/configs/formal_scoring_open5m_raw_bank_v1.yaml`。`paths.lowlat_src`、`paths.snapshot_src`、`paths.output_root` 和 `runtime.price_scale=10000` 复用已核实的基础字段。前两项用于依赖导入，output_root 指向 `${SIRUI_OUTPUT_ROOT}/algobench` 下已验收的 L1 缓存，price_scale 传入事件转换。因子结果目录由 CLI `--output-root` 单独指定。

`runtime.time_bucket_s` 与 `universe/attention/labels/evaluation/methods/eval` 仅满足基础 loader 的结构要求；它们不决定这次评分的日期、股票池、标签和资源。实际日期来自 runtime，股票池来自正式 L1 loader，consumer 显式使用 `continuous_only=False`，证据时间由 `open5m_v1` 限制。CLI 资源初值为 extract=1、compute=2、queue=4、parser=2、materialized_day_limit=1、worker_internal_threads=1。

入口的 `--preflight-only` 校验 runtime、registry、601 日与正式 L1 日历一致性、依赖路径和实际 SchedulerSettings，不查询 L2、不计算因子。输出 `startup_preflight.json`。正式运行在业务计时内重复校验并保存 `effective_config.json`；其中区分配置文件 SHA-256、loader config_hash、runtime 文件 SHA-256 和内容身份，列明全部正式和诊断列、窗口及标签绑定、CLI 资源和环境解析后的调度值、热目录及恢复来源。

配置/传参/F40 本地回归为 24 passed、1 skipped（Windows 无 forkserver）。Linux 在 `f25429c66923c792449bfe715b97bc492dede8b1` 完成包含实际面板调度的 62 项回归，无跳过，用时 44.36 秒。传参测试经实际 `run_formal_windows` 和 `SchedulerSettings.from_env` 到 consumer 注册点；以有界测试调度器阻止数据提取。测试不替代真实评分验收。

服务器启动预检通过。基础配置绝对路径为 `/home/wenjie/src/sirui-quant-research/因子/algobench/configs/formal_scoring_open5m_raw_bank_v1.yaml`，文件 SHA-256 为 `e2a487cf879aa4520798228e3b7a1b9d21485af387611892a347405f633682a0`，loader config_hash 为 `4047b4ad212d3ec4`。实际展开 284 个正式列和 4 个诊断列。调度资源为 1/2/4/2/1、worker 内部 1 线程；环境资源声明为 16 CPU、120 GiB（用户 slice 的 memory.high），业务 guard 仍固定 100G。完整解析记录见 `startup-preflight-f25429c6.json`。

`build_open5m_raw_bank_acceptance.py` 在业务退出后核对 guard、全部面板分片哈希、日期/股票/列和 complete manifest，保存 `FACTOR_BANK_RESULT.json`、`universe_accounting.parquet` 与 `stage_metrics.parquet`。300 秒主门使用 guard 包含业务启动的墙钟，并排除诊断、标签、resume 和匹配复用运行。正式评分启用现有精确性证据，以保存输入、共享产物及响应 winner 的比较身份。

日期等权统计实现为 `formal_raw_bank_evaluation.py`，覆盖 10/40 组平均秩、不拆 ties、100 固定等宽箱、raw/excess、普通及 NW 标准误、重叠矩阵、头尾和20%配对差。`evaluate_open5m_raw_bank.py` 核对 601 日因子及标签逐分片身份，按 date/code 一一关联，逐因子生成数据表、独立 PNG 与覆盖页面，并按完整评价身份恢复。独立边界、缺失、域元数据、图形导出与验收测试 15 项通过。尚未以正式全期面板执行评价。

## 因子、标签与评价衔接

以下 RUN 表示实际运行时由 CLI 固定的独立 output 目录，均不直接写入 formal-results。

| 阶段 | 入口及当前状态 | 输入及产物 | 恢复与复用 |
|---|---|---|---|
| 启动检查 | `scripts/run_open5m_raw_bank.py --preflight-only` | R19 runtime、基础配置、raw-bank v5 registry、窗口配置、正式 L1；保存解析后的配置身份 | 不建立评分身份、不生成面板 |
| 纯因子单日验收 | 同一入口，`--date`，不带 `--build-labels`；待运行 | 完整单日正式 universe；`RUN/panel_win0930_0935/shards`、日 telemetry、匹配及引用收据、result | 每个性能验收使用新目录、新进程，无 resume 或跨运行匹配复用 |
| 601 日生产 | 同一入口，首次创建目录即固定 `--build-labels`；待单日验收 | 因子与标签共享调度；标签位于 `RUN/intraday_labels/intraday_vwap_0944_0945_from_0935_v1/shards` | 相同运行身份按日 resume；可显式引用兼容 F40 匹配缓存。R19 只复用参数，无完整匹配边 |
| 已有纯因子补标签 | 可复用 `intraday_label_pipeline.run_intraday_label_build` 的 codes_by_date、consumer、归并与校验；raw-bank manifest 适配待补 | 独立标签目录，按 date/code 和源身份关联 | 保留源面板；不为补标签重算因子。当前撤单相位包装脚本不直接适用 |
| 收益及形状 | `scripts/evaluate_open5m_raw_bank.py`；已完成统计及图形 fixture，待正式输入验收 | 284 正式列与日内标签；IC/Rank IC，10/40组 raw/excess 日期等权收益、普通及 NW 标准误、重叠矩阵、头尾及20%配对差；固定定义域100箱分布和收益图 | 按源面板/标签/参数/registry/代码身份逐因子恢复，发布后逐文件读回校验 |
| 覆盖及机制诊断 | 沿面板和 scorer telemetry 补齐评价汇总 | 机制族/方向 winner、代数支配、候选度数、coverage、活动度/价差/深度条件诊断及缺失计账 | 使用已保存的必要证据，缺失项单列；不将诊断列混入正式预测库存 |
| 最终交付 | 完整性与来源核验通过后发布索引 | 全部日期/股票/列、标签 manifest、收益/形状/覆盖报告、guard 与耗时及文件哈希 | formal-results 仅保存指向验收结果的易读链接 |

## 已核实来源

实时读取 R19 的六类验收及运行文件，最终验收、参数一致性、业务正确性和确定性均为 passed。runtime 内容身份为 `40513893b34f31abf82ea5c7e54aa5d3be15456169e05ef0a52cd84f68826f27`，文件 SHA-256 为 `d7d50a0d5535ba8ef4536720985e468b7f721bc439ba8b3a21f04e94580637cc`。

正式 L1 日历与 runtime 的 601 日逐项相同。正式 universe 数为：2026-04-22：2889；2026-01-13：2883；2024-11-01：2841。股票数量不能代替压力日事件量证据。

启动核查时，local 与 origin/main 为 `94c27f205428e08e59e3bf069bf4aff56afe6823`；服务器为 `e2bad2fa824f71f89d14d0a3da17e1bcad3abd52` 且 clean，两者差异为文档和证据。未发现服务器 checkout 下既有计算进程。热目录所在 ext4 可用 334,713,311,232 字节；hdd-store 为 S3FS、`/tmp` 为 tmpfs，S3FS 显示容量不代表远端配额。

原始核查和测试证据保存在 [执行证据目录](2026-09-10-old-factor-formal-execution-evidence/)。本任务保留其他任务的未提交修改，不以旧 scratch 路径作为恢复入口。

## 真实评分与诊断证据

首个真实股票日为 2026-04-22 / 000001，业务 revision `e6f414e2dcd5a6abb8772c4aaacac2035f7bf155`。该运行在候选流初始化阶段失败：完整候选指纹消费者要求的字段被 reducer 投影裁掉。业务 guard 墙钟 42.085 秒，峰值 976,039,936 字节，退出码 1；OOM、max、watchdog 均为零或未触发。运行未生成可验收面板，不能用于性能结论。证据位于 `canary-r01/`；退出审计未发现命名运行进程或 scratch 文件。

完整指纹或 Parquet 消费者启用时，候选流保留全部 canonical 字段；无此依赖时继续使用调用方投影。回归测试用真实生产构造函数验证投影请求与全字段流的逻辑指纹和候选数量相同。`--execution-variant reference` 仅允许独立股票日诊断，使用现有 materialized pair、legacy replay 和 legacy response，并纳入运行身份；F40 仍沿共用精确求解实现，不能将这项比较称为独立 F40 算法验证。

raw consensus 遥测使用有效新单公共分母掩码，分别记录买、卖及未知方向下的 canonical winner、完整并列成员集合计数、可观察成员数、最大/次强/差值分布与订单归属内容哈希。计数类别保存完整并列成员集合，不保存原始 L2 行。候选指纹、方向诊断及 CLI 传参回归共 29 项本地通过；真实评分复验待完成。

## 资源范围与已有实现复用

服务器虽然可见 128 个逻辑 CPU，但用户 slice 的 `cpu.max=1600000 100000` 将实际 CPU 配额限定为 16 核。用户内存 high/max 为 120/128 GiB，单项业务仍以 100 GiB guard 为硬上限。`resource-envelope.json` 保存这些实测边界及待测资源组合；各组合尚未通过完整日吞吐或峰值验收。选择依据是端到端吞吐和资源余量，不能用 worker 数或瞬时 CPU 使用率代替。

601 日沿用 `run_formal_windows` 的逐日提交、恢复与调度。完整日审计保存在既有 manifest 文件中，父进程对多日运行仅保留路径和 SHA-256，按需读取时检查哈希及日期。单日保留完整内存 manifest 以供计时分析。已有调度器会在逐日回调后释放成功任务 payload，无需另建执行框架。平均日 IC、NW 标准误、文件哈希、guard 验证和 reference 比较均复用现有函数或入口；raw-bank 适配补足全部 288 列及精确性证据检查。相关本地回归 60 项通过，用时 13.41 秒；不能替代服务器业务验收。

2026-04-22 / 000001 在 revision `9e5ac57409c838ccad7d304b785d5fd86e633a6d` 完成复验，284 正式列和 4 诊断列已生成，业务产物及公共分母不变量通过。guard 业务墙钟为 97.122788 秒，峰值 1,016,303,616 字节；单股票 engine 为 34.036119 秒，其中共享构造 19.695 秒、scorer 6.270 秒、聚合 2.164 秒。独立启动、调度和落盘也计入 guard 墙钟。证据见 `canary-r02/`。这是单股票调用链验收，`full_universe=false`、`performance_passed=false`；不支持完整日或全期性能结论。

## 审计导出与验收缺口

F40 的候选度数以冻结 `lambda40` 后的正权图为对象，逐方向记录 episode 和 replacement-order 两个节点轴的完整度数直方图，包含零度节点，并核对节点数和边数守恒。流式匹配复用已有计数遍历；旧匹配缓存缺少此统计时，只补做候选统计并检查原始候选计数，不重新求解匹配、不改写旧缓存。响应模板统计和 F40 统计从既有工作区导出到股票日 manifest。

响应模板的非零订单计数只在订单得分首次由零转正时增加；同一订单后续动作提高得分不会再次计数。含重复订单动作的算例在修复前复现 `2 != 1`，修复后 scalar、columnar 和 indexed 路径的计数和数值一致，相关响应、诊断和验收测试 21 项通过。F40、raw-bank 与精确指纹回归为 55 passed、1 skipped；跳过项为 Windows 不支持的 forkserver 场景，Linux 复验待部署后完成。

评价入口复用同一发布及读回校验函数，按已验收的日 manifest 身份导出股票条件、机制最大值、winner、完整并列集合计数、候选度数、模板候选数和组件 coverage。活动度、价差、深度及 coverage 的日内分层使用平均秩三分组，不拆 ties，缺失条件单列；分层不读取收益。按日恢复、损坏文件拒绝和统计测试 19 项通过。

精确性指纹的重复短字符串采用有界缓存，保留 v1 canonical 编码和最终 SHA。10 万行、3 个重复字符串列的本地合成诊断中，完整身份相同，缓存路径为 0.128371 秒、逐值 canonical 参考为 0.957021 秒。真实单股票 profile 中指纹构造累计 4.557842 秒；合成加速比不能代替完整日测量。

逐订单归属与全部 F40 匹配边沿既有 derived fragment、按日分桶、原子提交和恢复检查保存，不依赖昂贵匹配缓存的 500 万条候选门槛。订单证据包含机制组、订单及方向、63 位完整并列成员集合、最大值、次强值和可观察成员数；机制组与 canonical 成员顺序保存在元数据中。评分时与正式机制最大值逐值核对，落盘后与方向订单摘要核对。F40 使用评分已经求解的全部匹配边，并核对端点唯一性与匹配数量。空股票仍保存类型明确的空分片。

`--local-derived-scratch` 将高频派生分片暂存在已验证的本地热目录，最终按日发布到 output；实际临时目录在数据计算前写入 `effective_config.json`。既有默认 scratch 行为保留。跨运行 ID、不同股票提交顺序的派生 Parquet 字节身份相同；全部 63 成员并列、缺失值、订单乱序、被篡改归属及匹配数量拒绝测试通过。相关本地回归为 77 passed、1 skipped，跳过项为 Windows forkserver；新增落盘读回测试 9 项通过。上述变更尚待精确部署及真实完整日复验。

最终交付仍需补足响应模板通道 winner/runner-up/gap 及方向统计、f63 尺度切换 comparison，以及全期按时间和流动性条件的汇总报告。上述缺口不以因子列齐全或统计导出成功替代验收。

同日同股票的 `5dd55f0d` optimized 复验通过，guard 墙钟 56.846200 秒、峰值 1,003,839,488 字节。reference 运行在完整聚合前失败，未生成面板：撤退画像直接读取流式归约对象，无法使用 materialized 路径已经放入共用工作区的匹配结果。撤退画像现改为调用既有 `_collect_local_best_pair_edges`，复用相同冻结签名下的 local-best 缓存及已有 store/stream 路由；没有新增候选扫描或另写配对算法。回归测试复现原错误，并禁止缓存命中时再次枚举候选；相关测试 17 项通过。真实 reference 复验仍需执行，不能把失败运行算作逐值一致。

`cf0d1a49` 的 r04 两条股票日业务均完成：optimized 为 61.165145 秒、999,624,704 字节峰值，reference 为 202.788784 秒、1,002,905,600 字节峰值。输入、事件和公共工件身份相同，288 列中 28 列逐值不等，首个源 scorer 差异是 `f44` 卖侧，分别为 0.016789122557606145 和 0.01679542717742596；其余包含机制族和交互输出。完整比较未通过，依赖该比较的 4/8/16/2 整库实验未进入计算。r04 optimized 的 31.658 秒 profile 含 23.067 秒首次 JIT；不能按该股票耗时外推 2889 只股票。

参考优化资料为公司汇报目录的 2026-07-22、2026-07-29、2026-08-06、2026-09-02 和 2026-09-03 五篇记录。适用方法是公共状态与数组复用、候选在线归约、严格上界及相等边界保留、读算重叠、热文件脱离 s3fs、完整日端到端对照。旧文的窗口、数量门、定标范围和停止状态不覆盖本次冻结合同。原始进度锁和 Numba 热盘机制继续复用；新增派生分片也走服务器临时目录。`/tmp` 是服务器 tmpfs，使用量纳入业务 cgroup 内存和文件系统余量检查。因子、标签及评价结果仅保存在公司服务器；本机保留源码、报告与验收摘要。

`--execution-variant shadow` 仅用于新的显式单股票诊断，复用既有 materialized pair 与 stream shadow 对照，在首个 local-best 差异处失败并标明 scorer。该诊断不进入完整日性能验收。

`563cbaf0` 的 r05 shadow 在基础重挂 local-best 检查处退出：306 条边的 materialized/stream 字段数分别为 45/46；流式数组保留了该评分签名未消费的另一种数量距离。guard 墙钟 44.424398 秒，峰值 986,865,664 字节，未触发 OOM 或 watchdog。评分数组现按签名保留选定的数量距离，共用候选投影仍保存两种距离；完整字段及逐值比较保持严格。三种数量签名和两种数量门的回归均通过。

同一服务器 revision 的扩展响应回归为 45 passed、2 failed：批量响应时间核与标量核存在逐位差异，响应扫描路径的严格比较也失败。服务器环境为 Python 3.14.4、pandas 2.3.3、NumPy 2.4.6、Numba 0.66.0。批量时间核现复用现有标量公式，通过无 fastmath 的编译循环计算；随机时差、序号差和三种指数与标量路径比较。本机的加载器、配对归约及该内核相关测试为 43 passed；修复后的 Linux 及真实评分复验待完成。本机额外响应测试使用 pandas 3.0.5、Numba 0.67.0，记录为 54 passed、14 failed，不计入生产环境验收。

注册表加载器按文件内容缓存最多 16 份安全解析结果，每次读取仍验证实际文件内容并在合并前复制；使用 PyYAML 的现有 CSafeLoader，未提供时回退 SafeLoader。实际 registry 的展开结果与原 SafeLoader 完全相同，调用方修改隔离、文件内容更新及不安全 YAML 标签拒绝均有回归。该优化用于减少每个 worker 初次启动的重复解析，尚无完整日性能结论。

上述原始失败及环境证据保存在 `canary-r05/`。响应模板逐订单可追溯字段、f63 逐订单尺度 comparison、指定 L3 因子的 style-neutral IC 和全期条件汇总仍须按 idea 验收，不能由基础收益统计的 passed 标志替代。

`2951b472` 已精确部署。Linux 扩展测试为 88 passed、1 failed，41.30 秒；响应核随机逐位比较及扫描数值比较均通过，剩余失败是测试把“所有查询都进入 fallback”写成了必要条件。遥测断言按实际不变量检查：fallback 数不超过查询数，ordered 与 sort 两种 pilot 路由合计恰为一个批次；逐位得分、候选选择和扫描工作量上限仍严格检查。该响应模块本机 35 项通过，服务器完整复验待执行。

`38660abd` 的 Linux 扩展回归为 89 passed、无跳过，13.58 秒。公司服务器的 `canary-38660abd-20260422-000001-shadow-r06` 通过基础重挂检查后，在 urgent_repost 的 edge_score 上发现末位差异；运行未通过，完整日志与 guard 位于该目录。

时间核按现有 `Timedelta.total_seconds()` 的运算顺序，将整秒与微秒小数相加后取绝对值；不能把全部微秒一次除以一百万，也不能使用未截断的纳秒距离。批量响应、紧急重挂及成交速度复用同一精确实现。价格、队列及 marketability 的数组指数复用现有 primitives 中的编译循环；撤单转主动的乘法保持标量 `(link * marketability) * speed` 顺序。冻结参数、候选门、窗口和业务公式未改动。独立回归直接以原 `time_kernels` 和标量 scorer 为参考，覆盖冻结尺度、纳秒、正反时间差、六种配对动作及指数下溢，本机 56 项通过。Linux 与真实股票日复验待执行。

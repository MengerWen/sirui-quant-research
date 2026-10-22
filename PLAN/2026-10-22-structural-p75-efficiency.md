# 结构 P75 日效率与全期定参执行计划

**目标：** 阶段2在完整 P75 日 2026-04-22 上端到端严格低于60秒，复用已签收14日，完成601日结构采集与F40分阶段定参。

**实现范围：** 在既有取数、可观测回放、候选流、结构消费者和精确归约中优化执行成本。输入总体、v7、冻结六核、候选资格、float64运算、权重和异常停止条件保持合同一致。

**运行环境：** wangly，main，16核/100G guard，默认交易冻结，单日分页Doris入口。不开子代理，不创建自动化。

## 已核实状态与边界

- 上游六核601日完成，冻结文件SHA为`3a34afb0fc9303580e6b1a915539552093c316925e202f90b533b0ebe508dbac`。
- 结构14日已签收，原结果根为`/home/wangly/hdd-store/outputs/sirui/corrected-replay-344-recalibration-20261020/structural-601-v7-r01`；下一日2024-01-18。
- 原运行版本`1ceb00e62f210e50cc2479b459ee9469311febae`，科学身份`076b4462873bfa64011036a9029c1e2d41ba469a5ae281e34874b5228d069653`。
- F40尚未启动；只读使用本轮紧凑事实，依次冻结episode、anchor、cost、lambda40。
- 结果不一致、新截断或缺口类别按原任务停止条件保留现场并停止；实现错误和性能不达标修复后继续。

## 函数级复用评核

| 入口 | 已核对实现、调用与证据 | 决定 |
| --- | --- | --- |
| `structural_query_plan`、`iter_channel_closed_inputs` | 公共单日分页、频道后继证据；六核P75两次52.14/58.15秒；结构走同一入口 | 直接复用；不提高SQL并发，不持久保存原始行情 |
| `prepare_event_prestate_kernel`、`_prepare_calibration_kernels` | 既有一次编译、fork继承与文件锁加载；结构当前只显式准备盘口核 | 核对实际编译成本后扩展结构启动准备，复用原编译函数 |
| `StructuralCalibrationConsumer._consume`、`build_shared_artifacts` | 同一规范块交给v7与公共引擎；结构逐批4/8/16两日逐位一致；普通日16核106.663秒 | 保留消费者和数组合同；剖析前态、生命周期、候选与支持收集成本 |
| `_prepare_direct_pair_inputs` | 既有列式订单/子事件CSR、终结时刻及候选准备 | 直接复用；先查重复构造与无用列物化 |
| `BboResponseInputs.prepare_zero_penalty_actions`、`BboResponseCollector` | 批内动作分组、精确正候选计数、逐事件最大值；全日缓存路径在新参数下更慢 | 保留已选逐批路径；以最小股票差分验证索引或批内计算优化 |
| `produce_parallel_structural_pairs`、`merge_shards` | 共享只读输入、撤单锚分片、共享CPU槽、逐事件max和完整候选计数；已有fork、死锁与精确归约测试 | 按实测启用或扩展，不另建调度框架 |
| `collect_structural_calibration_observations`、`build_open5m_grid` | 现有8组支持、完整32秒能量、分层权重和F40派生事实 | 优先复用现有列式/编译能力；对真实剖析热点做等价优化 |
| `commit_day_artifacts`、`compare_open5m_structural_observations` | 本地封口、单F40归档、完整SHA回读；支持值/权重/覆盖与事实身份比较 | 直接复用，端到端计入发布回读 |
| `run_open5m_selected_date_calibration`、`calibrate_f40_stages` | 逐日签收和不可变来源复用、依赖阶段恢复 | 保留原14日收据；源码身份变化须有显式兼容证明后续跑 |

相关测试：`test_structural_calibration_worker.py`、`test_parallel_structural_pairs.py`、`test_formal_bbo_matching.py`、`test_formal_bbo_response_features.py`、`test_formal_open5m_observation.py`、`test_open5m_selected_date_calibration.py`、`test_formal_f40_stages.py`。既有结构原始凭证位于`reports/2026-10/2026-10-22-structural-v7-admission-evidence/`。

## 执行步骤

1. 在原运行版本上完整采集P75基线，保存guard、分段CPU/墙钟、最重股票、支持及F40事实，建立60秒可失败检查。
2. 使用既有股票基准和cProfile，在最重股票及代表小股票上定位瓶颈；记录3个可证伪假设：重复编译、BBO重复窗口、重复构造/通用对象路径。每次只改一个已测热点。
3. 在适用差分测试上先验证原行为和边界，再做最小等价修改；Windows测试使用独立无窗口入口。每个完整修改独立检查、提交、推送，确认GitHub包含目标提交后同步无引用的wangly main。
4. 代表样本含最重股票，核对4/8/16并发的精确结果和实际用核；沿用同路径已有证据，避免重复完整扩展测量。完整P75按正式配置两次冷跑，均严格低于60秒，计入解释器、空Numba缓存、取数、计算、归约、压缩、发布、回读和退出。
5. 比较14日的科学依赖；对受影响路径建立显式兼容证据，保留原始身份与收据，不静默改签。接续剩余结构日，完成601日完整性与结构归约。
6. 按每段实际冻结依赖对F40做最小必要准入与容量检查，通过后立即完成各阶段与最终8组参数及终态复核。
7. 保存原始计时、参数、覆盖、截断和缺口计数；核对本地提交、GitHub、wangly同步、业务运行和全期完成状态。清理无消费者的本任务暂存，记录保留与遗留原因。

## 空间与生命周期

函数级复用补充：`simple_path_quality`在P75股票002361的已准备内核剖析中耗时0.421秒，逐分量生成节点元组和完整质量对象；F31定参只消费正瓶颈。保留该完整接口作生产能力及独立差分参照，在同一公共模块增加数值支持投影，沿用完整连通分量、入出度、因果和缺失资格，不删边或修剪分支，省去定参不消费的对象及几何均值。`_prepare_episodes`沿用已有ReplayPlan和批量订单槽位匹配，只对需延后发布的撮合块准备端点，异常身份仍走逐订单核验。

时间转换复用：P75股票000001的已准备内核剖析中，pandas对已解析时间列的缓存预扫累计0.050秒，`build_market_impacts`一次转换占0.040秒。复用现有`formal_datetime.to_datetime`，接入BBO、盘口冲击、恢复、秒网格和配对投影的转换调用；原有pandas时区、精度、单位和错误处理仍执行，已解析列仅关闭字符串解析缓存预扫，不新增另一套日期转换实现。

配对准备复用：沿用`_prepare_direct_pair_inputs`的完整子事件CSR、终端时间和候选生成，只投影消费的五列前态。提交序列和订单身份逐项相等时直接采用已对齐列；其余输入沿用结构键排序、重复检查和查找。可选整数列在int64安全范围内批量转换，保留缺失值和既有DataFrame类型；范围外沿用标量转换。股票000001剖析中该入口耗时0.027秒，其中三次整数装箱0.007秒。

沿用已准入结构总额度260,000,000,000字节，热暂存16GiB、系统盘新增50MiB。2026-10-22本次现场个人系统盘5,249,708/10,000,000KiB，tmpfs可用约288GiB，wangly没有其他活动重计算；wenjie仅核对版本`fedbf8ea3fe9356151eb5ab8eb9ad4c0ea6c8679`，不修改或使用。

优化有界验证最多额外16GiB持久、16GiB热，包含当前基线、当前最佳和待验收输出，纳入既有故障余量；新结果验收后处理被替代的大载荷，保留配置、计时、身份与比较结论。原14日、六核、S1两段、旧40日和P75 r13/r14均保留。完整续跑前重新核对本账户S3摘要与500GB配额，扣除已包含结果后核算剩余阶段预算；保留64GiB故障和8GiB其他控制余量。

F40事实由下游读取，完成最后消费者及恢复义务前保留；支持用于精确全期归约。原始L2仅在公司服务器内存。准备与准入若超过1小时或正式预计十分之一，按compute-efficiency.md缩为最小等价检查，不缩减正式逐日签收与结果停止条件。

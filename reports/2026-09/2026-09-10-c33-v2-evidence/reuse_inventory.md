# 2026-09-10 C3.3 v2 函数级复用清单

验收合同：2026-04-01、accepted PIT 全股票池、Q/T/L/A/W/R、完整业务 60 秒；达标后等待人工审核。原始 L2 只驻留内存，中间文件只写独占 `/tmp/sirui-c33-*`。

| 能力与调用方 | 现有函数 | 处理与必要差异 | 兼容性验证 |
| --- | --- | --- | --- |
| runner 查询 | `prescreen_inputs.build_prescreen_query_plan`、`_load_day_universe`、`snapshot.query_plan.iter_raw_day_by_code` | 直接复用 PIT、五条互斥输入流；执行配置控制查询与回放并发，保留查询身份核验 | prescreen_inputs、runner |
| runner 状态准备 | `build_stock`、`event_prestate_accel.build_event_prestate_with_depth_accelerated`、`prescreen_worker_startup` | 复用一次回放及安全 forkserver；v2只请求当前状态和10秒成交前缀，五档档数需扩展公共快照 | event_prestate、c33_state、runner |
| 公共数值布局 | `c33_prepared.prepare_c33`、`cross_stock_prescreen.prepare_pair_groups` | 扩展完整 PIT 成员与规范上三角关系块；保留无订单股票；股票、数量、时间排序只准备一次 | c33_contract、quantity、continuous |
| Q | `c33_quantity_windows.quantity_window_layout`、`quantity_window_stream` | 原内核按股数拆分股票关系并输出轨迹，不能直接充当v2市场摘要。扩展逐订单滑窗计数，复用整数时间与公共分组 | 独立全枚举、度数/端点/分钟守恒 |
| L/A | `c33_continuous_accel.within_scale`、`c33_continuous_stream` | 复用精确二进制浮点边界比较；新增时间窗口范围计数接口，排除同股票与同股数交集，不调用关系输出器 | 精确5%边界、容斥、枚举 |
| T | `c33_recurrence`、`c33_contract.anchored_occurrences` | 复用非延伸锚点语义；全部股票对按五机制三方向归约，Q各股数命中合并后再确定锚点 | 全关系参考、零值、跨分钟、块覆盖 |
| W | `c33_wave_accel`、`c33_analysis.RatioAccumulator` | v1按多种波长与偏移输出逐波次；扩展固定300波次及全关系在线统计，保留BS两个组合 | 有效金额、空波次、总体方差、全关系频数 |
| R | `c33_analysis`、`c33_quantity_accel._state_bins` | v1状态是绝对价差/多网格，v2要求相对价差bps和10秒成交量两个独立分层；复用参与计数输出 | 分层与总表守恒、活跃度并列排序 |
| 输出与发布 | `C33TableSink`、`c33_stream_metrics`、`c33_day_state`、`prescreen_runtime.publish_file` | 扩展v2表路由，复用压缩、在途字节限制、逻辑读回、目标SHA256和失败传播；不输出逐订单pair或关系轨迹 | sink、daily_commit、失败保留 |
| 资源 | `ml.runtime_resources.runtime_memory_down_throttle`、`ml.resource_scheduler.ResourceScheduler` | 祖先余量算法可抽取；ML模型族和冻结校准入参不可直接复用。公共调度需同时约束CPU、任务/祖先内存及tmpfs双缓冲 | 确定性资源快照、降并发、子进程继承 |
| 测量与封存 | `benchmark_c33_candidates.py`、`benchmark_c33_output.py`、runner、`seal_c33_run.py`、`c33_run_storage.py` | 扩展既有工具至v2执行配置；完整业务包括查询、编译、六模块、发布校验与临时文件收尾 | Linux完整单日、精确revision、终态收据 |

## 成本依据

仓库已有R09诊断记录：2,886股票、13,165,606有效订单，Q/T约1127.898秒并发布33.76GB；该轮未完成，不是v2基线。主要成本包括逐关系输出、重复网格、Python容器与转换、候选扫描、发布等待；增加线程不能独立解决这些问题。

指定日报中的可复用做法：2026-07-22的充分统计与查询边界下推，2026-07-29、08-06的共享输入和内存有界执行，2026-09-02、09-03的原生归约与同合同完整计时。每项工程改变仍须以当前代码和本次真实单日验证，历史局部提速不能外推。

## 实施状态

Task 1—4 的 v2 配置路由、全关系全集、Q/L/A 范围计数、T/W 分块归约、R 分层、列式发布与关系块恢复均已有实现。资源观察抽取至 `runtime_resources.py`，ML 原调用方转用同一祖先内存观察函数；C3.3 阶段准入保留独立的业务工作区预算。

完整计时从业务子进程启动延伸到 guard 终态与本地目录收尾；资源是否通过由 guard 终态决定。v2 日级身份增加输入哈希，包校验核对完整股票池与六份 T/W 覆盖收据，不能将其他 schema 或不同输入当作可恢复产物。T 的五种机制在真实全量执行中均与 Q/L/A 的独立市场 pair 总数逐方向核对。

2026-09-11 隔离入口上的 C3.3 回归为 150 passed、2 skipped；收尾、日级恢复及资源预算回归为 31 passed、2 skipped。Linux 正确性补验、完整单日基线、性能配置探索和研究图表交付尚待完成。上述实现状态不构成 60 秒性能验收。

# 2026-09-11 C3.3 v2 公共接口复用清单

本清单对应完整 accepted PIT 股票池、Q/T/L/A/W/R 六模块和 60 秒完整单日门槛。仓库根为 `sirui-quant-research`，表中路径相对此根。仅描述当前实现的依赖与接口，不将阶段探针视为研究验收。

| 环节 | 实际接口 | 用法与边界 | 验证 |
|---|---|---|---|
| PIT 股票池与查询 | `prescreen_inputs._load_day_universe`、`build_prescreen_query_plan`，`snapshot.query_plan.iter_raw_day_by_code` | 直接复用。订单/成交各两条分片，撤单一条，检查分片数量、时间下推与完整股票集合；原始事件只在内存 | runner 查询身份与无原始缓存测试；全日查询收据 |
| 规范化和前态 | `prescreen_inputs`、`event_prestate_accel`、`c33_state.attach_c33_state` | 共享规范化及事件回放；扩展五档买卖前态，保留旧接口默认行为。成交量和盘口状态均截止订单提交前 | 事件前态、C33 状态及 runner 独立前缀参考 |
| 数值布局与股票对全集 | `c33_prepared.prepare_c33`、`RelationUniverse`、`validate_relation_receipts` | 复用数量、股票、时间编码；v2 完整上三角规范编号，省去 v1 关系明细布局 | N=0/1/2/9/10、块大小、零成员、全覆盖守恒 |
| Q 精确数量统计 | `c33_quantity_windows.full_market_quantity_counts`、`count_group_layout` | 共享数量和数量—股票分组，以全组减同股统计；原生汇总数量、分钟、参与订单和股票支持 | 独立枚举、边界、同时间戳、大整数、三订单样例 |
| L/A 连续规模 | `c33_continuous_accel.full_market_scale_counts`、`within_scale` | 复用精确二进制浮点边界比较；单调边界、时间分片含完整邻域，容斥计算不同数量参与 | 精确分数参考、1/2.5/5% 边界、分片并发一致 |
| T 关系复现 | `c33_recurrence.fused_recurrence_layout`、`fused_recurrence_block`、`recurrence_relation_block` | 五坐标共享稀疏窗口扫描，各坐标资格和非延伸锚点独立；密集关系使用精确树索引。仅保留关系块派生数组 | 分坐标与独立枚举核对，密集/稀疏路径、空值、跨分钟、数量改变 |
| W 波次比值 | `c33_wave_accel.full_market_wave_layout`、`wave_relation_block` | 每 stock-side-wave 共享一次对数，四种方向完整归约；缺失金额不补零 | 单位/小数规模、部分缺失、跨空波次、总体方差 |
| R 及关系分布 | `c33_analysis._coverage_layout`、`RelationDistribution` | 缓存独立状态编码；原生整数端点统计，列式构建精确频数与等关系权重统计，不从分箱反推均值 | 订单集合参考、零股票、端点守恒、块大小和线程顺序 |
| CPU/内存准入 | `runtime_resources.resource_snapshot`、`StageAdmission`；`ml.runtime_resources` 的兼容调用 | 抽取共享祖先 cgroup 观测，不导入 ML 业务。计算/输入队列由现存 CPU 与内存边界向下降并发 | 祖先 quota/cpuset、分数 CPU、外部占用、预算拒绝；ML 调用方回归 |
| 进程存活和 Windows 测试 | `ml.resource_scheduler`、`seal_c33_run`、`run_windows_pytest` | 存活检查使用 `psutil.pid_exists`；Windows 测试在独立隐藏控制台中运行，异常退出和超时只清理本次后代 | 信号调用拦截、真实子进程消失、异常退出 37、超时回执 |
| 输出与发布 | `c33_table_sink.C33TableSink`、`value_digest`、`c33_run_storage` | 直接复用压缩、逻辑读回、物理 SHA256 和有界发布队列；临时文件在自有 `/tmp`，仅最终文件发布到持久目录 | sink 异步失败、文件读回、源分片保留、最终清单 |
| 派生块恢复 | `c33_day_state.reusable_relation_block`、`commit_relation_block` | 扩展 v2 身份：schema/研究配置/日期/输入/股票池/计算模块；完整块恢复，过期身份拒绝 | 不完整块、身份不一致、覆盖漏计/重计检查 |
| 执行与守护终态 | `launch_c33_prescreen.sh`、`run_guarded.py`、`reconcile_c33_failure.py`、`seal_c33_run.py` | 复用 heavy_task 锁和 100G guard。完整计时包含新业务启动、计算发布、guard 退出和本任务临时文件收尾 | 完整终态、OOM/超时拒绝、清理回执、单日 60 秒门槛 |
| 配置比较与报告 | `benchmark_c33_candidates.py`、`benchmark_c33_output.py`、`update_c33_report.py` | 扩展 v2 完整表比较与派生输出探针；整数严格一致，浮点 rtol=1e-12/atol=1e-9。独立保留 601 日初筛，不部署线上 | 输入哈希变化拒绝、整数差 1 拒绝、未达标选择拒绝、报告幂等与历史图页保留 |

GPU 未纳入当前候选：已核对 RTX A6000 硬件，但现有 C3.3 接口没有可直接复用且已经证明等价的 GPU 路径。当前资源探索仍在原有 CPU、内存和存储边界内。

验收证据以每次独立 RUN_ROOT 的 `RESULT.json`、全关系覆盖、guard 终态、物理/逻辑读回及配置比较为准。此清单本身不证明单日已经达到 60 秒。2024—2026Q2 计算须在单日达标后获得人工审核授权。


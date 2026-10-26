# 2026-10-26 Z2 计算与跨日衔接提效

本轮保持 T1 的 f31、λ42 两组、原输入和精确归约合同，优化计算中的重复准备及跨日等待。r06 在 2026-10-26 21:11:15（北京时间）第 370 日容量收据发布后收到 guard SIGTERM；末日 2025-07-15，下一日 2025-07-16。scope、freeze/thaw timer 和 helper 已退出，无运行引用，wangly 清洁 `main` 为 `ecd0fba55f7113407d59fe3e40616e2eb2c79f3d`。guard 如实记录 exit 143、`guard_signal`，不当作成功终态。

原日边界存储提效已经验收，见 [存储性能报告](2026-10-26-z2-storage-checkpoint-performance.md)。原先十个新增日的采集发布平均 43.547441 秒，签收间隔平均 43.933997 秒；50 秒 cgroup 窗口平均使用 10.921334 核。进一步改动须比较完整墙钟及核利用率，累计 worker 秒只用于定位计算成本。

## 编码前的复用评核

| 入口 | 调用、契约和既有证据 | 本轮决定 |
| --- | --- | --- |
| `StructuralCalibrationConsumer._consume`、`collect_structural_calibration_observations` | 每股完成共享回放后无条件构造市场冲击表；当前 λ42 从 `reduction.bbo_results` 取支持，p03 才调用冲击表。T1 的 active groups 不含 p03；既有 active-group 测试保证仅两组输出 | 扩展现有条件构造，保留 p03 及全组路径；新增依赖调用验证，再用原三日逐股对照 |
| `replay_plan_for_input`、`ReplayPlan.from_events/from_tables` | 规范事件再投影为三表，复用初始撮合分类、可见表、source identity 和频道闭合证明；已有投影前后订单记录、分类、来源身份、闭合证明逐位测试 | 检查转换、排序和共享数组的实测热点；复用现有回放入口，不另写因果回放或弱化异常检查 |
| `build_shared_artifacts` | 已按 required artifacts 计算前态、生命周期、订单前态与配对流；生产分片另有任务正在修改此文件 | 复用现有调用。只修改本轮明确拥有的计算入口，保留其他任务工作区改动 |
| `_bounded_collection`、`collect_day`、`validate_collection_resources` | 已有双日执行与共享 CPU/内存准入，但 T1 明确限制单日；累计存储账目以唯一日期发布为边界，直接放开并发会把未签收写入和账目混在一起 | 评估供给、计算、发布之间的受控重叠，必须保留有序签收、失败停止、完整回读、单一持久发布方及统一 16 核预算 |
| `_publish_child_day`、`commit_day_artifacts`、`T1StorageBudget` | 包、输入、日志归档、完整回读、manifest 和日容量收据已有验收；十日日边界检查平均 0.296924 秒 | 保留签收入口。发布阶段收益须单独实测，不用减少验收换速度 |
| `run_open5m_t1_subset_check.py` | 三认证日 8,538 股票日已有逐股值、权重、计数和日级锚点 | 复用该验证器；小范围热点剖析与无剖析的完整测速分开 |

## 验证与资源边界

先验收按需构造，再根据热点证据决定事件准备和跨日衔接的改动。采用的改动须有相关定向回归、代表日期完整对照、实际 CPU/内存及签收吞吐。续跑前重新生成与目标科学清单绑定的兼容证明，并完整验读 370 个已签收日。Z3、Z4 不启动。

验证沿用三个认证日和原组内逐股身份，新增派生材料预算 256 MiB、控制及性能凭证 20 MiB，纳入 Z1+Z2 的 20 GB 包络；热暂存预算 2 GiB，保留至少 3 GiB 个人系统盘余量。原始行情只驻内存。CPU 总预算 16 核，guard 100 GiB、swap 0、`heavy_task`；SQL 使用账户共享两路预算。成功样本支持和小型凭证供本轮正确性、性能与续跑复核，复查日期 2026-11-09；成功调度大日志在摘要和身份持久回读后处置。

暂停动作及容量收据见 [日边界记录](2026-10-26-factor-computation-evidence/z2-r06-compute-pause.json)，终态、无引用和版本见 [暂停核验](2026-10-26-factor-computation-evidence/z2-r06-compute-pause-verified.json)。

## 按参数组构造市场冲击表

共享回放完成后，只有全组采集或 active groups 包含 `p03_depletion_scale` 时才构造市场冲击表。T1 沿用同一前态、生命周期、配对归约和 BBO 响应结果，`market_impacts_seconds` 为零；p03 的输入和调用参数保持原样。

Windows 隔离定向验证 6 项通过，pytest 6.53 秒、完整入口 9.125 秒，覆盖旧全组、八组与 T1 的冲击表依赖，以及两组支持和原精确分位归约。日志 `.artifacts/z2-demand-impacts-unit-r01.log`。服务器三认证日对照及墙钟验收待完成。

函数级热点剖析复用三日验证器，仅对显式列出的最多四只股票包裹 cProfile，输出前 160 个函数的调用次数与时间。输入原始行不写入剖析材料；剖析日期的墙钟单独标记，不能用于速度准入。其余股票沿用原检查路径。对照验证器的原定向测试与语法检查通过。

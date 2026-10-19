# IO 复用清单与结构整改约束

盘点基准：`c5463ed226f065b9813804be75b51f49d86e6568`。对开工时有未提交修改的文件读取该提交中的版本，未把其他任务的修改写入本清单。`source_sha256` 统一取该基准的 Git blob 字节，避免混用 Windows 检出换行；不将其冒充服务器运行文件哈希。

共记录 235 个业务函数候选，逐项数据见 [JSON 清单](2026-10-19-io-contract-inventory.json)。范围由清单中的命名集合确定；它不是全仓任意 IO 的完备证明。

清单记录直接 JSON 参数及默认值、换行线索、临时名、清理、flush/fsync、回读线索和调用位置。其他文件的同名调用尚未全部完成符号绑定；实际挂载和动态消费者标为待核实，不能据静态结果宣称生产合同已验收。

## 已核对的公共入口与复用决定

| 入口 | 已确认的合同 | 决定 |
| --- | --- | --- |
| `algobench.prescreen_runtime.sha256` | Path 输入、1 MiB 分块读、标准 SHA-256、读取异常直接传播 | 首批复用相同合同的独立副本 |
| `algobench.prescreen_runtime.write_json` | UTF-8、非 ASCII 转义、缩进 2、默认允许 NaN、不排序、末尾换行、固定隐藏临时名、replace；无 fsync/回读 | 保留默认合同，不用于替换排序键或独立临时名的报告 writer |
| `algobench.durable_control.durable_json/durable_bytes` | 禁止 NaN、文件和 POSIX 目录 fsync、逐字节回读、固定 .new 临时名 | 控制凭证继续使用；不能等同普通报告写入 |
| `algobench.ml.artifacts.atomic_write_json/atomic_write_bytes` | canonical_json_bytes、独立临时文件、flush/fsync、Windows 有界 PermissionError 重试、finally 清理，并支持发布 staging | 保留研究产物合同 |
| `algobench.prescreen_runtime.ObjectPublication` | 显式对象命名空间、受限 staging 与远端回读 | 不用 os.replace 包装替代对象发布 |
| `algobench.formal_artifact_commit` | generation、组件签收、manifest 与读者提交协议 | 整体保留；不能简化成单文件原子写 |

报告 JSON 有一组独立 UUID 临时名、排序键、允许 NaN、无 fsync/失败清理的既有合同。可在 `prescreen_runtime` 增加专名入口复用这组合同，不改变既有 write_json 默认值；失败遗留也须明确测试，不能在结构迁移时顺手修改。

## 源码身份与升级

- `formal_factor_performance_contract.business_code_identity` 使用 git ls-files 列举业务 Python/Shell，排除 tests、reports、.artifacts；新增业务模块和任意业务源码编辑都会改变该身份。
- `scripts/run_szse_model328_factor_recompute.py` 的普通 resume 比较完整 run identity；不同版本不能直接续用。`formal_factor_continuation.validate_continuation` 已允许受验收 gate 约束的执行身份变化，同时比较科学身份。保留两条校验，不伪造旧哈希，也不自动发起重算。
- `snapshot.snapshot_code_identity` 等局部源码清单仍须逐项保留。兼容导入路径不能保证源码指纹不变；模块移动后应真实记录新身份。
- 用户已允许本地重构产生新代码身份；服务器保持旧版本，既有产物保留。服务器升级、真实数据/Numba/S3FS 复验及任何重算另行安排。

## 首批验收范围

用固定内容检查 JSON 字节（含 Unicode、NaN、换行）、哈希、写入失败后旧目标及临时文件状态、多个写者的独立临时名；调用现有测试核对消费者。Windows 本地结果不代表 Linux/S3FS 或加速路径验收。

共享脚本迁移保留旧入口和可变模块状态；reports 中仍被执行的历史源码保持原样，活动调用改用包内实现并单独比较行为。子包迁移检查相对导入、__file__ 取根、pickle 和 forkserver preload 字符串。

## 函数索引

| 位置 | 函数 | 直接 JSON 编码 | 临时/同步/清理操作数 |
| --- | --- | --- | --- |
| `scripts/_grouped_calibration_checkpoints.py:26` | `file_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/_guard_sentinel.py:31` | `_atomic_write` | 非直接 JSON / 委托 | 1/0/0 |
| `scripts/_open5m_330_common.py:56` | `write_json` | 非直接 JSON / 委托 | 1/0/0 |
| `scripts/analyze_open3m_factor_correlation_pca.py:80` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/audit_intraday_interval_panel_readiness.py:72` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/audit_intraday_interval_quote_ticks.py:41` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/audit_intraday_stock_day_absences.py:42` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/audit_intraday_stock_day_absences.py:197` | `_atomic_write` | ensure_ascii=False, sort_keys=False（默认）, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/audit_open5m_l3_real_results.py:61` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/audit_open5m_l3_real_results.py:69` | `_git_revision` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/audit_server_environment.py:59` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/augment_open3m_order_weighted_coverage.py:295` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/benchmark_doris_query_shapes.py:224` | `atomic_json` | ensure_ascii=False, sort_keys=False（默认）, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/benchmark_formal_artifact_writes.py:45` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/1 |
| `scripts/benchmark_intraday_ml_ae_gpu.py:24` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/benchmark_intraday_ml_compute.py:74` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/benchmark_intraday_ml_mixed_scheduler.py:23` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/benchmark_intraday_ml_pspline_chunk.py:25` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/benchmark_intraday_ml_scheduler.py:22` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/build_fixed_candidate_policy_report.py:55` | `_atomic_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/build_formal_notebooks.py:844` | `_sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/build_formal_notebooks.py:912` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/build_hist_observations.py:90` | `file_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/build_intraday_feasibility_result.py:46` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/build_intraday_feasibility_result.py:61` | `_atomic_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/build_intraday_feasibility_result.py:662` | `_git_revision` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/build_intraday_interval_contract.py:61` | `_atomic_write` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/build_intraday_interval_panel_manifest.py:42` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/build_intraday_interval_report.py:32` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/build_intraday_interval_result.py:30` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/build_intraday_interval_stage_evidence.py:52` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/build_intraday_ml_adaboost_native.py:22` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/build_intraday_ml_adaboost_native_unit_gate.py:14` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/build_intraday_ml_backend_freeze_v2.py:34` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/build_intraday_ml_design_selection.py:72` | `_atomic_write_parquet` | 非直接 JSON / 委托 | 1/1/1 |
| `scripts/build_intraday_ml_environment_manifest.py:21` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/build_intraday_ml_nonmodel_timing_v2.py:30` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/build_intraday_ml_resource_calibration.py:36` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/build_intraday_resume_readiness.py:77` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/build_intraday_resume_readiness.py:92` | `_atomic_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 0/0/0 |
| `scripts/build_intraday_resume_result.py:45` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/build_intraday_resume_result.py:53` | `_atomic_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/build_intraday_resume_source_evidence.py:91` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/build_intraday_resume_source_evidence.py:121` | `_atomic_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/build_intraday_task17_readiness.py:51` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/build_open5m_benchmark_command_plan.py:22` | `_atomic_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/build_open5m_cancel_lag_result.py:197` | `_git_revision` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/build_open5m_cancel_lag_result.py:203` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/1 |
| `scripts/build_open5m_cancel_lag_szse_history_result.py:216` | `_git_revision` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/build_open5m_cancel_lag_szse_history_result.py:222` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/1 |
| `scripts/build_open5m_count_proxy_bank_result.py:463` | `_git_revision` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/build_open5m_count_proxy_bank_result.py:469` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/1 |
| `scripts/build_open5m_kernel_calibration_result.py:210` | `_atomic_write_parquet` | 非直接 JSON / 委托 | 1/0/1 |
| `scripts/build_open5m_new_factor_prescreen_performance_result.py:279` | `_atomic_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/build_open5m_performance_result.py:234` | `_atomic_write` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/build_open5m_real_data_calibration_result.py:59` | `_sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/build_open5m_selected_date_calibration_result.py:69` | `sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/cleanup_calibration_storage.py:28` | `write_json` | ensure_ascii=False, sort_keys=False（默认）, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 0/0/0 |
| `scripts/compare_formal_response_canaries.py:520` | `_file_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/compare_formal_response_canaries.py:780` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/compare_formal_window_outputs.py:527` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/compare_intraday_frozen_single_day_runs.py:58` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/compare_intraday_frozen_single_day_runs.py:302` | `_atomic_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/compare_open3m_all_order_count_factors.py:677` | `_atomic_write_parquet` | 非直接 JSON / 委托 | 1/0/0 |
| `scripts/compare_open3m_all_order_count_factors.py:691` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 0/0/0 |
| `scripts/compare_open3m_all_order_count_factors.py:698` | `_atomic_write_text` | 非直接 JSON / 委托 | 1/0/0 |
| `scripts/compare_open3m_all_order_count_factors.py:705` | `_sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/compare_open3m_all_order_count_factors.py:713` | `_git_revision` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/compare_open3m_directional_count_factors.py:556` | `_atomic_write_parquet` | 非直接 JSON / 委托 | 1/0/0 |
| `scripts/compare_open3m_directional_count_factors.py:570` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 0/0/0 |
| `scripts/compare_open3m_directional_count_factors.py:574` | `_atomic_write_text` | 非直接 JSON / 委托 | 1/0/0 |
| `scripts/compare_open3m_directional_count_factors.py:581` | `_sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/compare_open3m_directional_count_factors.py:589` | `_git_revision` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/compare_open3m_interday_count_factors.py:646` | `_atomic_write_parquet` | 非直接 JSON / 委托 | 1/0/0 |
| `scripts/compare_open3m_interday_count_factors.py:660` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 0/0/0 |
| `scripts/compare_open3m_interday_count_factors.py:664` | `_atomic_write_text` | 非直接 JSON / 委托 | 1/0/0 |
| `scripts/compare_open3m_interday_count_factors.py:671` | `_sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/compare_open3m_interday_count_factors.py:679` | `_git_revision` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/compare_open5m_kernel_calibration_exact.py:45` | `_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/compare_open5m_kernel_calibration_exact.py:54` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/compose_intraday_history_backfill_evidence.py:128` | `_atomic_write` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/continue_grouped_calibration_precheck.py:110` | `write_json` | ensure_ascii=False, sort_keys=False（默认）, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 0/0/0 |
| `scripts/diagnose_2026q2_attention_regime.py:631` | `_atomic_json` | ensure_ascii=False, sort_keys=False（默认）, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/diagnose_label_soft_compression.py:289` | `_atomic_json` | ensure_ascii=False, sort_keys=False（默认）, allow_nan=True, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/diagnose_label_soft_compression.py:295` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/evaluate_formal_factors.py:470` | `_write_parquet` | 非直接 JSON / 委托 | 1/0/0 |
| `scripts/evaluate_formal_factors.py:491` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/evaluate_formal_factors.py:501` | `_sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/evaluate_formal_factors.py:505` | `_git_revision` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/evaluate_open5m_count_proxy_bank.py:332` | `_atomic_write_parquet` | 非直接 JSON / 委托 | 1/0/1 |
| `scripts/evaluate_open5m_count_proxy_bank.py:352` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/1 |
| `scripts/evaluate_szse_model328_factors.py:45` | `write_json` | ensure_ascii=False, sort_keys=False（默认）, allow_nan=False, indent=None（默认）, separators=(',', ':'), default=无自定义编码器 | 0/0/0 |
| `scripts/export_szse_replay_evidence.py:32` | `write_json` | ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2, separators=JSON 默认, default=无自定义编码器 | 0/0/0 |
| `scripts/formal_study_control.py:98` | `file_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/formal_study_control.py:102` | `git_revision` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/formal_study_control.py:4205` | `atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/freeze_formal_response_canary_inventory.py:404` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/freeze_intraday_feasibility_parameters.py:396` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/freeze_intraday_feasibility_parameters.py:425` | `_atomic_write` | 非直接 JSON / 委托 | 1/0/0 |
| `scripts/import_intraday_calibration_handoff.py:54` | `file_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/import_intraday_calibration_handoff.py:62` | `git_revision` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/import_intraday_calibration_handoff.py:637` | `atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/import_intraday_interval_panel_seed.py:611` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/import_intraday_interval_runtime_handoff.py:40` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/import_intraday_interval_runtime_handoff.py:55` | `_git_revision` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/import_intraday_reference_seed.py:29` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/intraday_interval_contract.py:122` | `sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/prepare_intraday_response_acceptance_runtime.py:89` | `file_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/prepare_intraday_response_acceptance_runtime.py:97` | `git_revision` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/prepare_intraday_response_acceptance_runtime.py:116` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/1 |
| `scripts/prepare_open5m_count_proxy_history_contract.py:48` | `_atomic_write` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/1 |
| `scripts/prepare_sse_clock_gap_inputs.py:21` | `write_json` | ensure_ascii=True（默认）, sort_keys=False（默认）, allow_nan=False, indent=2, separators=JSON 默认, default=无自定义编码器 | 0/0/0 |
| `scripts/record_intraday_evaluation_stage.py:20` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/record_q2_intraday_scope_boundary.py:21` | `file_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/render_intraday_history_backfill_launcher.py:56` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/render_open5m_cancel_lag_szse_history_report.py:330` | `_atomic_write_json` | ensure_ascii=False, sort_keys=False（默认）, allow_nan=True（默认）, indent=None（默认）, separators=(',', ':'), default=无自定义编码器 | 1/0/1 |
| `scripts/render_open5m_new_factor_prescreen_report.py:28` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/render_open5m_order_qty_distribution_report.py:41` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/result_transfer_contract.py:37` | `_sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/result_transfer_contract.py:45` | `_atomic_write` | 非直接 JSON / 委托 | 1/2/1 |
| `scripts/run_c7_exact_depth_pattern.py:105` | `_git_revision` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/run_c7_exact_depth_pattern.py:111` | `_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/run_c7_exact_depth_performance_gate.py:23` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/run_c7_exact_depth_performance_gate.py:27` | `_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/run_cancel_phase_prescreen.py:29` | `write_json` | ensure_ascii=False, sort_keys=False（默认）, allow_nan=False, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/1 |
| `scripts/run_grouped_calibration_precheck_l2.py:36` | `atomic_json` | ensure_ascii=False, sort_keys=False（默认）, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/run_grouped_kernel_calibration.py:44` | `write_json` | ensure_ascii=False, sort_keys=False（默认）, allow_nan=False, indent=2, separators=JSON 默认, default=无自定义编码器 | 0/0/0 |
| `scripts/run_guarded.py:1113` | `_atomic_write_text` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/run_guarded.py:1994` | `_git_revision` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/run_guarded_oom_integration.py:30` | `_atomic_json` | ensure_ascii=True（默认）, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/run_guarded_oom_integration.py:273` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/run_l2_three_second_gate_audit.py:513` | `_sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/run_l2_three_second_gate_audit.py:521` | `_git_revision` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/run_l2_three_second_gate_audit.py:525` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/1 |
| `scripts/run_l2_three_second_gate_audit.py:538` | `_atomic_write_parquet` | 非直接 JSON / 委托 | 1/0/1 |
| `scripts/run_open5m_cancel_lag.py:547` | `_sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/run_open5m_cancel_lag.py:555` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/1 |
| `scripts/run_open5m_cancel_lag_szse_history.py:520` | `_sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/run_open5m_cancel_lag_szse_history.py:528` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/1 |
| `scripts/run_open5m_cancel_phase_panel.py:48` | `atomic_json` | ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/run_open5m_kernel_calibration_szse_history.py:363` | `sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/run_open5m_kernel_calibration_szse_history.py:466` | `atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 0/0/0 |
| `scripts/run_open5m_kernel_calibration_szse_history.py:1826` | `_atomic_write_parquet` | 非直接 JSON / 委托 | 1/0/1 |
| `scripts/run_open5m_order_qty_distribution.py:131` | `_sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/run_open5m_order_qty_distribution.py:139` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/run_open5m_order_qty_distribution.py:149` | `_atomic_write_parquet` | 非直接 JSON / 委托 | 1/0/0 |
| `scripts/run_open5m_order_qty_distribution.py:602` | `_git_revision` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/run_open5m_real_data_calibration.py:304` | `_sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/run_open5m_real_data_calibration.py:543` | `_git_revision` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/run_open5m_selected_date_calibration.py:63` | `_sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/run_open5m_single_day_benchmark.py:40` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/run_open5m_single_fit_causal.py:67` | `sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/run_open5m_single_fit_causal.py:81` | `write_json` | ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/run_open5m_single_fit_causal_test.py:37` | `sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/run_open5m_single_fit_causal_test.py:45` | `write_json` | ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2, separators=JSON 默认, default=无自定义编码器 | 0/0/0 |
| `scripts/run_pilot.py:524` | `_atomic_write_parquet` | 非直接 JSON / 委托 | 1/0/0 |
| `scripts/run_pilot.py:531` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/select_l1_calibration_dates_by_regime.py:370` | `_atomic_json` | ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/2/1 |
| `scripts/select_l1_calibration_dates_by_regime.py:427` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/select_open5m_calibration_benchmark_day.py:77` | `_atomic_write` | ensure_ascii=False, sort_keys=True, allow_nan=False, indent=None（默认）, separators=(',', ':'), default=无自定义编码器 | 1/2/1 |
| `scripts/single_day_benchmark.py:269` | `_atomic_write_text` | 非直接 JSON / 委托 | 1/0/0 |
| `scripts/single_day_benchmark.py:276` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 0/0/0 |
| `scripts/single_day_benchmark.py:543` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/summarize_intraday_feasibility_performance.py:25` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/summarize_intraday_feasibility_performance.py:652` | `_atomic_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/validate_formal_response_single_day_acceptance.py:94` | `file_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/validate_formal_response_single_day_acceptance.py:102` | `git_revision` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/validate_formal_response_single_day_acceptance.py:139` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/1 |
| `scripts/validate_intraday_candidate_gate_canary.py:49` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/validate_intraday_candidate_gate_canary.py:60` | `_atomic_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/validate_intraday_ml_resource_plan.py:29` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/validate_intraday_study_outputs.py:83` | `file_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/validate_intraday_study_outputs.py:87` | `git_revision` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/validate_intraday_study_outputs.py:709` | `atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/validate_open5m_benchmark_runtime.py:46` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `scripts/validate_open5m_benchmark_runtime.py:68` | `_atomic_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `scripts/validate_reference_cache.py:48` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `因子/algobench/src/algobench/anchors/l1_turnover.py:273` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `因子/algobench/src/algobench/anchors/l1_turnover.py:281` | `_atomic_write_parquet` | 非直接 JSON / 委托 | 1/0/0 |
| `因子/algobench/src/algobench/anchors/l1_turnover.py:288` | `_atomic_write_text` | 非直接 JSON / 委托 | 1/0/0 |
| `因子/algobench/src/algobench/anchors/rqdata_fetch.py:372` | `_sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `因子/algobench/src/algobench/anchors/rqdata_fetch.py:380` | `_atomic_write_parquet` | 非直接 JSON / 委托 | 1/0/0 |
| `因子/algobench/src/algobench/anchors/sse_instruments.py:185` | `_sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `因子/algobench/src/algobench/anchors/sse_instruments.py:193` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/1 |
| `因子/algobench/src/algobench/anchors/sse_reference.py:17` | `sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `因子/algobench/src/algobench/attention_panel.py:622` | `_atomic_write_parquet` | 非直接 JSON / 委托 | 0/0/0 |
| `因子/algobench/src/algobench/attention_panel.py:629` | `_atomic_write_json` | ensure_ascii=False, sort_keys=False（默认）, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 0/0/0 |
| `因子/algobench/src/algobench/cancel_lag_distribution.py:917` | `_sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `因子/algobench/src/algobench/cancel_lag_distribution.py:925` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/1 |
| `因子/algobench/src/algobench/cancel_lag_distribution.py:940` | `_atomic_write_parquet` | 非直接 JSON / 委托 | 1/0/1 |
| `因子/algobench/src/algobench/depth_match_run.py:41` | `atomic_json` | ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `因子/algobench/src/algobench/durable_control.py:9` | `durable_json` | ensure_ascii=False, sort_keys=False（默认）, allow_nan=False, indent=2, separators=JSON 默认, default=无自定义编码器 | 0/0/0 |
| `因子/algobench/src/algobench/durable_control.py:15` | `durable_bytes` | 非直接 JSON / 委托 | 1/3/0 |
| `因子/algobench/src/algobench/execution_geometry_pattern_history.py:29` | `sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `因子/algobench/src/algobench/formal_artifact_commit.py:43` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/1 |
| `因子/algobench/src/algobench/formal_calibration_scratch.py:46` | `file_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `因子/algobench/src/algobench/formal_calibration_scratch.py:1882` | `_atomic_write_json` | 非直接 JSON / 委托 | 1/0/0 |
| `因子/algobench/src/algobench/formal_engine.py:4569` | `_atomic_write_parquet` | 非直接 JSON / 委托 | 1/0/0 |
| `因子/algobench/src/algobench/formal_engine.py:4576` | `_atomic_write_json` | ensure_ascii=False, sort_keys=False（默认）, allow_nan=False, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `因子/algobench/src/algobench/formal_f40_stages.py:147` | `file_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `因子/algobench/src/algobench/formal_factor_run_schedule.py:84` | `write_json` | 非直接 JSON / 委托 | 0/0/0 |
| `因子/algobench/src/algobench/formal_label_pipeline.py:636` | `_sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `因子/algobench/src/algobench/formal_label_pipeline.py:656` | `_atomic_write_parquet` | 非直接 JSON / 委托 | 1/0/0 |
| `因子/algobench/src/algobench/formal_label_pipeline.py:663` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `因子/algobench/src/algobench/formal_panel.py:5849` | `_sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `因子/algobench/src/algobench/formal_panel.py:6403` | `_atomic_write_parquet` | 非直接 JSON / 委托 | 1/0/0 |
| `因子/algobench/src/algobench/formal_panel.py:6416` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=None（默认）, separators=(',', ':'), default=无自定义编码器 | 1/0/0 |
| `因子/algobench/src/algobench/formal_price_units.py:627` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `因子/algobench/src/algobench/formal_reference.py:504` | `_sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `因子/algobench/src/algobench/grouped_calibration_precheck.py:21` | `sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `因子/algobench/src/algobench/grouped_kernel_calibration.py:22` | `file_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `因子/algobench/src/algobench/historical_baselines.py:3205` | `_file_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `因子/algobench/src/algobench/historical_baselines.py:3329` | `_atomic_write_parquet` | 非直接 JSON / 委托 | 1/0/0 |
| `因子/algobench/src/algobench/historical_baselines.py:3336` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `因子/algobench/src/algobench/intraday_label_pipeline.py:551` | `_sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `因子/algobench/src/algobench/intraday_label_pipeline.py:559` | `_atomic_write_parquet` | 非直接 JSON / 委托 | 1/0/0 |
| `因子/algobench/src/algobench/intraday_label_pipeline.py:566` | `_atomic_write_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `因子/algobench/src/algobench/liquidity_groups.py:304` | `_atomic_write_parquet` | 非直接 JSON / 委托 | 1/0/0 |
| `因子/algobench/src/algobench/liquidity_groups.py:311` | `_atomic_write_text` | 非直接 JSON / 委托 | 1/0/0 |
| `因子/algobench/src/algobench/ml/adaboost_native.py:65` | `_sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `因子/algobench/src/algobench/ml/artifacts.py:30` | `sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `因子/algobench/src/algobench/ml/artifacts.py:38` | `atomic_write_bytes` | 非直接 JSON / 委托 | 1/3/1 |
| `因子/algobench/src/algobench/ml/artifacts.py:55` | `atomic_write_json` | 非直接 JSON / 委托 | 0/0/0 |
| `因子/algobench/src/algobench/ml/artifacts.py:63` | `atomic_write_npz` | 非直接 JSON / 委托 | 1/1/1 |
| `因子/algobench/src/algobench/ml/contracts.py:104` | `sha256_file` | 非直接 JSON / 委托 | 0/0/0 |
| `因子/algobench/src/algobench/ml/data.py:296` | `atomic_write_parquet` | 非直接 JSON / 委托 | 1/1/0 |
| `因子/algobench/src/algobench/ml/open5m_330_candidates.py:450` | `_atomic_write` | 非直接 JSON / 委托 | 1/0/0 |
| `因子/algobench/src/algobench/ml/open5m_330_runtime.py:114` | `_atomic_write_json` | 非直接 JSON / 委托 | 1/0/0 |
| `因子/algobench/src/algobench/new_factor_prescreen_history.py:411` | `_atomic_json` | ensure_ascii=False, sort_keys=True, allow_nan=True（默认）, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `因子/algobench/src/algobench/prescreen_runtime.py:17` | `sha256` | 非直接 JSON / 委托 | 0/0/0 |
| `因子/algobench/src/algobench/prescreen_runtime.py:25` | `write_json` | ensure_ascii=False, sort_keys=False（默认）, allow_nan=allow_nan, indent=2, separators=JSON 默认, default=无自定义编码器 | 1/0/0 |
| `因子/algobench/src/algobench/prescreen_runtime.py:35` | `git_revision` | 非直接 JSON / 委托 | 0/0/0 |
| `因子/algobench/src/algobench/prescreen_runtime.py:207` | `publish_file` | 非直接 JSON / 委托 | 0/0/1 |
| `因子/algobench/src/algobench/report.py:9` | `write_parquet` | 非直接 JSON / 委托 | 0/0/0 |
| `因子/lowlat/src/lowlat/events.py:205` | `write_parquet` | 非直接 JSON / 委托 | 0/0/0 |

# 结构提速版14日复用与全期续算证明

本声明用于将原14份结构日包继续用于同一601日定参。源检出为`1ceb00e62f210e50cc2479b459ee9469311febae`，目标科学基准检出为`8d1e9d028f570c759216cfb1b0c3a438c54269a8`。原日收据、原pack、事实清单和科学身份均保留；兼容关系进入新清单和最终冻结包，不将历史收据改签为新计算。

配置科学身份、v7回放、缺口登记、股票总体、时间窗、六核参数及日期清单不变。计算合同包含源码整体身份，因此等价优化仍使其变化。下表列出科学身份覆盖范围内全部29个变化文件及实际变化函数。未变化文件按335文件科学清单核对。公共取数、原生回放和统计入口继续复用。

| 文件与函数 | 复用及等价理由 |
|---|---|
| `lv2_snapshot_workspace/src/snapshot/bounded_page_io.py`；`_read_one` | 读取块增大；SQL单日、范围、行数和字节预算、超限失败保持原合同。 |
| `lv2_snapshot_workspace/src/snapshot/page_processing.py`；`group_code_page` | 仅对唯一股票代码补零后映射；保留原行序、重复和类型。 |
| `lv2_snapshot_workspace/src/snapshot/replay/inputs.py`；`_observed_channel_evidence`、`_remember_channel_latest`、`_terminal_witness_orders`、`_validate_observed_evidence`、`iter_channel_closed_inputs`、`replay_plan_for_input` | 原生见证提前交付后在整日输入复核；完整成交量资格仅改变等待，最终ReplayPlan不变。 |
| `lv2_snapshot_workspace/src/snapshot/replay/options.py`；`__post_init__`、`attach_replay_metadata`、`execution_prices`、`metadata`、`resolve`、`sse_cutoff_closure`、`temporal_quote_frame`、`validate_replay_plan` | XSHE v7选项不变；后态按消费列投影；新增SSE版本不进入本次XSHE。 |
| `lv2_snapshot_workspace/src/snapshot/replay/szse.py`；`from_events` | from_events按既有TABLE_COLUMNS投影三表；完整规范事件另传，身份、分类、闭合仍由公共from_tables验证。 |
| `lv2_snapshot_workspace/src/snapshot/scheduler.py`；`_consume_code_stream`、`_stream_with_idle_dispatch`、`dispatch_while_input_waits` | 复用一个输入future，等待时收割和补充任务；股票内部因果顺序与字节准入保持。 |
| `lv2_snapshot_workspace/src/snapshot/sse_orderbook.py`；`finalize_source_stream` | XSHG专用；本任务universe固定XSHE，未走沪市订单簿。 |
| `scripts/build_open5m_selected_date_calibration_result.py`；`build_selected_date_bundle` | 全期归约读取原完整支持，兼容声明只接纳已证身份对；分位数、权重与回退合同不变。 |
| `scripts/run_open5m_kernel_calibration_szse_history.py`；`_initialize_calibration_worker`、`_object_publication_for`、`_prepare_calibration_kernels`、`prepare` | 共享编译准备和原生见证能力由结构复用；本轮不重新计算六核。 |
| `scripts/run_open5m_real_data_calibration.py`；`_object_publication_for`、`_persist_f40_day_sources`、`_prepare_f40_day_sources`、`_run`、`_sha256_file`、`atomic_write_json`、`child_runs_in_scratch`、`commit_day_artifacts`、`commit_day_pack`、`load_reusable_day_pack`、`publish_control_records`、`publish_facts`、`read_artifact_json`、`structural_query_plan`、`structural_streaming_loader`、`validate_daily_output_owner`、`verify_archive` | 调用既有流水取数、公共回放、共享CPU槽和流式归档；最终收据仍绑定完整字节及事实清单。 退役检查只匹配20个已替代测速前缀及四个旧历史前缀；正式structural-601-v7-r01、六核、最终r23/r24和准入根不命中。正常读取先检查再沿用原校验，不改变数值。 |
| `scripts/run_open5m_selected_date_calibration.py`；`_load_mapping`、`_manifest_row`、`_publish_child_day`、`_sha256_file`、`_validate_completed_day`、`atomic_write_json`、`parse_args`、`run` | 每日交接复用原生JSON及完整SHA，控制文件可留热暂存；兼容复用保留原收据。 |
| `因子/algobench/src/algobench/artifact_io.py`；`_parallel_object_sha256`、`for_path`、`read`、`readback_sha256`、`upload`、`upload_json` | 同一对象字节的流式上传、完整范围GET和有序SHA；发布回读后才形成收据。 |
| `因子/algobench/src/algobench/event_prestate.py`；`__setstate__`、`_project_event_prestate`、`build_event_prestate`、`deferred`、`frame`、`project`、`transform` | 按需后态投影和固定读取列；完整读取能力及投影语义保留。 |
| `因子/algobench/src/algobench/event_prestate_accel.py`；`_attach_post_state`、`_compiled_replay_impl`、`_materialize`、`_materialize_post_state`、`_prepare_episodes`、`_replay_post_state`、`build_event_prestate_accelerated` | TopN标量投影只分配消费列；保留整数累加、档数、边界价和完整读取回退。 |
| `因子/algobench/src/algobench/formal_bbo_matching.py`；`_consume_actions`、`_ns`、`_reduce_zero_penalty_responses`、`prepare_bbo_calibration_kernels` | 保持NumPy指数及float64乘法顺序；编译扫描同候选的最大响应和正计数。 |
| `因子/algobench/src/algobench/formal_calibration_compatibility.py`；`compatibility_reference`、`load_compatibility_declaration`、`require_declared_compatibility`、`structural_compatibility` | 显式绑定源目标身份、配置、回放和计算合同；不生成观测。 |
| `因子/algobench/src/algobench/formal_engine.py`；`_prepare_direct_pair_inputs`、`optional_integer_values`、`prestate_values` | 前态身份完全相等时直接对齐；其他输入沿用键匹配；整数转换只在int64安全范围内批量化。 |
| `因子/algobench/src/algobench/formal_f40_stages.py`；`_archive_bundle_writer`、`_archive_payload`、`_capture`、`_extract_f40_archive`、`_validate_f40_source_bytes`、`_write_f40_archive_member`、`archive_f40_sources`、`cleanup_sources`、`finish`、`flush`、`read`、`readable`、`stop`、`tell`、`validate_f40_sources`、`writable`、`write`、`write_f40_source` | 同一Parquet字节单线程Arrow编码、zstd无损归档、完整成员SHA与内容证明；F40数学阶段不变。 |
| `因子/algobench/src/algobench/formal_impacts.py`；`build_f42_bbo_impacts`、`build_market_impacts` | 复用既有时间转换与后态列投影；冲击资格和数值合同不变。 |
| `因子/algobench/src/algobench/formal_open5m_observation.py`；`grid_from_causal_quote_rows` | 复用已解析时间转换；32秒网格、覆盖与能量定义不变。 |
| `因子/algobench/src/algobench/formal_pairing.py`；`_filter_time_pair_window_chunk`、`_iter_grouped_time_pair_windows`、`_normalise_canonical_frame`、`_normalise_pair_candidates`、`_prepare_order_columns`、`prepare_pair_window_kernel` | 编译扫描原候选窗口，保留遍历顺序及原始float64数量比较，拒绝计数相等。 |
| `因子/algobench/src/algobench/formal_parallel_structural_pairs.py`；`__init__`、`acquire`、`produce_parallel_structural_pairs`、`set_structural_cpu_capacity`、`structural_cpu_capacity`、`structural_pair_workers` | 连续撤单分片、逐事件max及整数计数归约；共享CPU槽统一控制16核，不改候选集合。 |
| `因子/algobench/src/algobench/formal_real_data_calibration.py`；`__call__`、`__post_init__`、`_consume`、`_prepare_structural_numeric_kernels`、`initialize_structural_calibration_worker`、`prepare_structural_calibration_kernels` | 绑定一次范围身份、共用数值列和公共ReplayPlan，预备编译及按行数选分片；消费统计合同不变。 |
| `因子/algobench/src/algobench/formal_recovery.py`；`_visible_submitted_depth`、`build_recovery_primitives` | 按需读取同一后态与既有时间转换；恢复时序、窗口和数值公式不变。 |
| `因子/algobench/src/algobench/formal_runtime_corrected344.py`；`validate_replay_receipts` | 读取冻结包自带科学身份和显式兼容引用；不重写来源收据。 |
| `因子/algobench/src/algobench/formal_simple_paths.py`；`_bottleneck_support`、`prepare_simple_path_support_kernel`、`simple_path_positive_bottlenecks` | 完整连通分量的入出度、因果、缺失资格和正瓶颈保持；只省去非消费者对象。 |
| `因子/algobench/src/algobench/formal_structural_calibration.py`；`collect_structural_calibration_observations`、`simple_path_bottlenecks` | F31调用同模块正瓶颈投影；其余新增分段计时不参与支持。 |
| `因子/algobench/src/algobench/sse_reconstruction.py`；`reconstruct_sse_orders` | XSHG重建专用，不进入XSHE消费者。 |
| `因子/algobench/src/algobench/formal_artifact_retirement.py`；`record_path`、`retired_identity`、`validate_record` | 退役检查只匹配20个已替代测速前缀及四个旧历史前缀；正式structural-601-v7-r01、六核、最终r23/r24和准入根不命中。正常读取先检查再沿用原校验，不改变数值。 |

P75两次整日对照核对2,894项支持的全部值、权重及覆盖，2,883份F40事实和两类BBO正候选数一致。普通日2025-04-02及压力日2024-12-30完整日同样通过。无损归档独立解包后逐成员SHA和Parquet内容通过。详细凭证及完整字节SHA见同目录empirical-proof.json；源码决定记录每个源与目标文件SHA。实测代表日用于核验等价实现，逻辑依据是候选资格、数值运算顺序和精确归约不变，不能将抽样本身称为全期实测。

原14日每份收据均受源清单SHA保护，续算入口须完整校验pack、支持数组、事实清单及归档，且只接受本声明的科学身份、计算合同、配置和回放组合。任何差异保留现场并停止，不删除已签收日期重算。六核沿用其独立来源科学身份；本次不将其重签为结构提速版本。

后续以原正式根继续签收587日，先形成六组结构核心冻结，再用本轮事实完成F40四阶段和八组运行包。P75单日进程为58.128166/57.802588秒，父入口为71.077907/70.441340秒；共享编译准备另计9.870395秒。该计时边界沿用原验收记录。

正式续算检出在已验收数值版本上增加了历史文件退役检查。完整差异只有上述读取前检查及退役前缀集合；本次正式来源均不命中退役根。采用已有完整三类日期证据，并检查正式根的正常读取，不重复整日测速。

执行提交可以是该科学基准的文档后继提交；启动前逐项核对335个科学文件SHA与上述目标身份相等，实际HEAD单独记录。

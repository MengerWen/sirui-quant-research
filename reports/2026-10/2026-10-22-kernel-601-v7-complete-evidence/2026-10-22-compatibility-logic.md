# 六核 S1 → S2 静态兼容证明

S1为`67468d675043760b1bb41da09c72fd6e43a5f4937f9f055959d1fcf35653805d`，执行提交`64bbcf065c7b10a46267d5d9c5d5ffcef2cd71ff`。S2为`7299afb17d09ed00476cb17e030758a09604645d9e7f06c7c29da8ed4add9de9`，科学代码取自`cbe2f0d5647e0abbb33f1bc8cf204705bcdd4da0`的Git规范字节。两者之间有98个提交，科学身份范围内28个文件改变。文档、声明及证明文件不参与科学身份或config_hash，后续仅增加这些材料不会形成自引用。

## 数值路径与适用总体

六核入口为`CalibrationStockDayConsumer._consume`。输入复用`QueryPlan.for_research`及`iter_channel_closed_inputs`，规范化复用`build_calibration_event_block`；同频道证据、限价闭合和排他09:35截止不变。一般股票请求`Artifact.PAIRS`，大股票准备阶段请求`Artifact.LIFECYCLE`，分片阶段复用该前态及生命周期。`formal.artifacts.DEPENDENCIES`证明依赖闭包仅含prestate、lifecycle、pairs，既不构造IMPACTS，也不运行因子、响应评分、深度匹配及结构/F40估计。

S1严格签收的有证据股票日已通过未知引用、价格、连续性、类型歧义、推断冲突及每个终端块闭合校验。因而这些股票日的`terminal_incomplete`集合为空。S2的v7仅在该集合非空时抑制U类余量发布、收缩终端可见量或增加非零截断计数；其余版本标志、取消分类及限价证明与v6一致。S1已通过的股票日不会进入新增数量分支。无数据或无证据股票日沿用空统计，不进入数据源缺口状态。

缺口登记只有已发生严格拒绝且日期、代码、原生源身份、错误原文四项同时匹配时生效。S1已经签收的股票日没有这类拒绝，因此登记文件不改变它们的候选总体、统计或导入资格。冻结328/344清单按其发布时注册定义核对；当前新增的注册版本元数据不重签旧清单。344清单三项身份以及六核config_hash均保留S1值。

候选3.11秒窗、10%数量门、双序列方向、六类距离、正值过滤、逐股→逐日→全期中位数、候选指纹及并行稳定归约函数均保持。对象回读与导入复用`ObjectPublication.stage_verified`和完整SHA校验；路径和传输方式不改变统计正文。任何哈希或合同错误仍直接失败。

## 文件与函数分类

函数清单来自两版Git源码AST逐函数比较；模块常量及类字段的变化同时由整文件SHA约束。完整源/目标SHA及分类见`scientific-change-classification.json`。

| 文件 | 改动函数 | 六核路径判断 |
|---|---|---|
| `lv2_snapshot_workspace/src/snapshot/replay/options.py` | `ReplayOptions.__post_init__`、`ReplayOptions.cancel_classification`、`ReplayOptions.cutoff_truncation`、`ReplayOptions.execution_prices`、`ReplayOptions.fix_a`、`ReplayOptions.fix_c`、`ReplayOptions.metadata`、`ReplayOptions.terminal_closure`、`attach_replay_metadata`、`validate_replay_plan` | S1签收的股票日无terminal_incomplete；新增v7分支为空，原数值路径保持。 |
| `lv2_snapshot_workspace/src/snapshot/replay/szse.py` | `SZSEReplayBook.__init__`、`SZSEReplayBook.apply_order` | S1签收的股票日无terminal_incomplete；新增v7分支为空，原数值路径保持。 |
| `lv2_snapshot_workspace/src/snapshot/replay/visible.py` | `observable_projection` | S1签收的股票日无terminal_incomplete；新增v7分支为空，原数值路径保持。 |
| `scripts/build_open5m_kernel_calibration_result.py` | `_atomic_write_parquet`、`build_calibration_result`、`collect_committed_stock_days`、`run` | 复用既有候选、sink、正值过滤及三层中位数；缺口仅在精确失败四元组匹配时生效。 |
| `scripts/run_open5m_kernel_calibration_szse_history.py` | `CalibrationStockDayConsumer.__call__`、`CalibrationStockDayConsumer._consume`、`CalibrationStockDayConsumer._record_source_gap`、`CalibrationStockDayConsumer._source_gap_registry`、`_atomic_copy_verified`、`_load_source_gap_registry_cached`、`_run`、`_run.on_day_complete`、`_run_calibration_candidate_shard`、`build_parser`、`compacted_date_markers`、`import_compatible_completed_date`、`load_completed_date_receipt`、`publish_completed_date`、`read_committed_json`、`read_committed_parquet` | 复用既有候选、sink、正值过滤及三层中位数；缺口仅在精确失败四元组匹配时生效。 |
| `因子/algobench/src/algobench/depth_match_panel.py` | `project_depth_match_events` | 沪市可见口径及深度匹配因子不在SZSE六核候选统计依赖闭包内。 |
| `因子/algobench/src/algobench/depth_match_registry.py` | `depth_match_contract` | 沪市可见口径及深度匹配因子不在SZSE六核候选统计依赖闭包内。 |
| `因子/algobench/src/algobench/event_prestate.py` | `build_event_prestate` | S1签收的股票日无terminal_incomplete；新增v7分支为空，原数值路径保持。 |
| `因子/algobench/src/algobench/event_prestate_accel.py` | `_prepare_episodes` | S1签收的股票日无terminal_incomplete；新增v7分支为空，原数值路径保持。 |
| `因子/algobench/src/algobench/formal/preregister.py` | `load_count_proxy_registry` | 冻结清单按其历史注册定义重建；344身份及六核config_hash与S1一致。 |
| `因子/algobench/src/algobench/formal_calibration_compatibility.py` | `load_compatibility_declaration`、`require_declared_compatibility` | 复用既有候选、sink、正值过滤及三层中位数；缺口仅在精确失败四元组匹配时生效。 |
| `因子/algobench/src/algobench/formal_calibration_lineage.py` | `observed_replay_lineage`、`reduce_worker_replay_lineages`、`validate_date_replay_lineage` | 复用既有候选、sink、正值过滤及三层中位数；缺口仅在精确失败四元组匹配时生效。 |
| `因子/algobench/src/algobench/formal_calibration_source_gaps.py` | `load_source_gap_registry`、`match_source_gap`、`registered_source_candidate` | 复用既有候选、sink、正值过滤及三层中位数；缺口仅在精确失败四元组匹配时生效。 |
| `因子/algobench/src/algobench/formal_contexts.py` | `build_order_context_matrix` | 结构、冲击、响应和评分定义在候选统计sink之后；六核不请求这些结果。 |
| `因子/algobench/src/algobench/formal_corrected344_manifest.py` | `build_corrected344_manifest` | 冻结清单按其历史注册定义重建；344身份及六核config_hash与S1一致。 |
| `因子/algobench/src/algobench/formal_definition_versions.py` | `column_definition`、`version_manifest` | 结构、冲击、响应和评分定义在候选统计sink之后；六核不请求这些结果。 |
| `因子/algobench/src/algobench/formal_engine.py` | `_SharedArtifactBuild._build_graph`、`_SharedArtifactBuild._build_graph.build_impacts` | 六核仅请求PAIRS或LIFECYCLE；依赖闭包不含IMPACTS，改动的market impacts构造不执行。 |
| `因子/algobench/src/algobench/formal_factor_input.py` | `FactorInputOptions.__post_init__`、`display_marketability`、`parameters_for_input`、`public_escalation_scores`、`public_response_profiles` | 结构、冲击、响应和评分定义在候选统计sink之后；六核不请求这些结果。 |
| `因子/algobench/src/algobench/formal_impacts.py` | `_queue_dilution`、`_queue_dilution_arrays`、`build_market_impacts`、`queue_evidence` | 结构、冲击、响应和评分定义在候选统计sink之后；六核不请求这些结果。 |
| `因子/algobench/src/algobench/formal_model328_manifest.py` | `build_feature_manifest`、`validate_feature_manifest` | 冻结清单按其历史注册定义重建；344身份及六核config_hash与S1一致。 |
| `因子/algobench/src/algobench/formal_parameter_contracts.py` | 模块常量 | 结构、冲击、响应和评分定义在候选统计sink之后；六核不请求这些结果。 |
| `因子/algobench/src/algobench/formal_real_data_calibration.py` | `StructuralCalibrationConsumer._consume` | 结构、冲击、响应和评分定义在候选统计sink之后；六核不请求这些结果。 |
| `因子/algobench/src/algobench/formal_response_actions.py` | `encoded_response_actions` | 结构、冲击、响应和评分定义在候选统计sink之后；六核不请求这些结果。 |
| `因子/algobench/src/algobench/formal_response_templates.py` | `_build_response_action_table_reference` | 结构、冲击、响应和评分定义在候选统计sink之后；六核不请求这些结果。 |
| `因子/algobench/src/algobench/formal_scorers.py` | `_compute_f40_path_score`、`score_aggressive_escalation_run`、`score_near_touch_fleeting`、`score_queue_priority_component` | 结构、冲击、响应和评分定义在候选统计sink之后；六核不请求这些结果。 |
| `因子/algobench/src/algobench/sse_visible_input.py` | `substitute_public_input` | 沪市可见口径及深度匹配因子不在SZSE六核候选统计依赖闭包内。 |
| `因子/algobench/src/algobench/sse_visible_v3.py` | `priorityworse_revision_reasons`、`public_revision_construction`、`public_revision_reasons`、`registration_rows` | 沪市可见口径及深度匹配因子不在SZSE六核候选统计依赖闭包内。 |
| `因子/algobench/src/algobench/sse_visible_v3_parameters.py` | `historical_contracts` | 沪市可见口径及深度匹配因子不在SZSE六核候选统计依赖闭包内。 |

## 实测合同与lineage

实测正文以股票代码稳定排序，核对逐股30个统计及输入字段、规范统计正文SHA、日中位数组件SHA、逐股候选指纹、候选指纹清单、stock_day_count和源总体哈希。原始Parquet SHA另存；其metrics_json包含耗时和RSS，因此不作为统计等价条件。规范统计SHA保留数值dtype与原始数值字节，不使用容差。

lineage的科学身份、回放版本及它们派生的worker_lineage_sha256允许变化；新合同的零截断字段单独验证为零。将native解析为XSHE版本后，其他合同及质量计数必须相同。实测日期为2026-04-22、2024-01-02、2024-07-08、2024-12-30、2025-09-03和2026-06-29；P75重复两次。任何统计不一致推翻本次兼容声明，停止导入。声明必须同时绑定本证明与全部实测凭证的SHA。

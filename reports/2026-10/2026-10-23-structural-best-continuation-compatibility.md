# 结构全期续算的源码与结果兼容证明

所选数值实现的基准版本为 `5902a0a120c5ee12353b82163d603b0731d331b5`，科学身份 `5a6fdda4707b7fd1f7e1cea7894c2074633b6c8ab503061aa8f020ab1682feb6`。基准科学清单包含 339 个文件，运行校验器的身份及历史声明核验见[来源核验报告](2026-10-23-historical-replay-provenance.md)，实际执行提交另外记录。原正式根中 14 日的身份为 `076b4462873bfa64011036a9029c1e2d41ba469a5ae281e34874b5228d069653`，其余 487 日为 `978f5f3eb46e3265051d71c39de856ebe290a8fb362e6bb95e8fce496a84f58f`；两者均由显式兼容声明连接至目标，原收据及其真实执行版本保留。

原 14 日到 978f 身份的合同、函数及精确证据见 [既有兼容证明](2026-10-22-structural-continuation-compatibility.md)。该关系与本报告的 978f 至目标关系共同支持原 14 日复用。配置科学身份、XSHE v7、六核文件、601 日清单、总体、时间窗、支持定义、权重、缺口和截断合同均保持。

## 函数级复用决定

339 文件的逐项 SHA 与源目标变化函数分别记录在 [科学清单](2026-10-23-structural-best-continuation-evidence/selected-scientific-identity.json)和[函数清单](2026-10-23-structural-best-continuation-evidence/source-reuse-inventory.json)。本次直接使用既有实现，不新增计算算法。

| 入口 | 复用理由与不变量 |
| --- | --- |
| `bounded_page_io._read_one`、`io._CountingRaw.readinto` | 原生管道缓冲减少读取回调；同一单日范围 SQL、完整页、行字节预算、EOF、失败与二分合同保留。 |
| `page_processing.group_code_page`、`lowlat.events._normalize_string_dictionary` | 按唯一代码或事件字符串转换后映射；保留原行序、重复、列类型和字符串规范化结果。 |
| `replay.visible.szse_initial_processing` | 复用既有原生频道数组和规范化事件，批量构造初始处理表；引用、因果顺序、价格、可见余量及错误语义不变。 |
| `formal_parallel_structural_pairs.structural_pair_workers`、`structural_extraction_slots` | 沿用连续撤单锚分片和精确归约；中型重股可进入已证明的分片路径。取数、解析、股票和归档共用槽预算，取数期与纯计算期按资源合同切换。 |
| `run_open5m_real_data_calibration.structural_streaming_loader`、`collection_scheduler_settings`、`_run` | 沿用公共 QueryPlan、频道闭合见证、最终整日复核、DailyScheduler、字节准入和流式事实。提前交付只改变开始时间，完整日证据仍决定签收。 |
| `run_open5m_selected_date_calibration._priority_codes_from_completed`、`_run_child`、`validate_collection_resources` | 用此前已签收日实测成本调整不重叠范围页顺序。日期进程使用独立环境；预算包含共享计算、解析和驻留输入。日期并发 1 与已选运行一致。 |
| 同文件 `_publish_child_day`、`_manifest_row`、`_summarize_run`、`_write_progress`、`run` | 复用日包、事实、收据与恢复验证，元数据读取使用已有原生对象入口；发布后保持完整 SHA 回读及日级覆盖检查。 |
| `artifact_io.stage_verified`、`_parallel_object_sha256`、`json_paths`、`object_size`、`formal_f40_stages._capture/validate_f40_sources` | 有界原生暂存及范围 GET 核对完整字节 SHA；F40 Parquet 字节、归档成员身份、完整性和无损恢复合同保留。 |
| `replay.options.metadata/resolve`、`formal.panel`、`cancel_phase_panel`、`depth_match_panel`、`external_snapshot`、`sse_*`、`audits.public_input_whitelist` | 新增或修改部分属于 XSHG、正式因子面板或输入审计。当前 XSHE 结构消费者不进入这些专用路径；XSHE v7 元数据在原日收据和目标 P75 收据中完全相同。 |

## 实测与使用边界

目标实现已保存的 P75 日与既有完整参考在本次通过精确比较：2894 项支持的全部值和权重身份、覆盖、2883 股 F40 事实以及两类 BBO 正候选计数一致。比较命令完整读取并验证原件，耗时 8.742728 秒、退出 0；这是结果核验耗时，不是结构计算测速。

2025-08-12 和 2026-01-07 沿用 `a068df07` 的完整日精确对照。该版本到目标的源码变化限于调度证据目录权限和带完整 SHA 验证的证据暂存，不改变这些日期的科学计算；不能把这两份旧对照写成目标版本重新计算的结果。原 4/8/16 分片精确归约和 002413 重股同输入对照继续适用，不再重复测速。

显式声明同时绑定源目标科学身份、计算合同、配置、feature scope 和 XSHE v7 回放选项。原 501 日每份包、支持、事实和收据都须由正式入口完整验证，发现差异即停止，不删除后重算。代表日对照提供实现等价的实证，不能称为全期重新实测。

目标 P75 的完整端到端历史记录为 62.535982 秒，带轻量采样；它没有达到 60 秒。续算按用户本次指定的所选实现继续，实际日延迟、跨日吞吐、CPU、内存和发布开销仍记录，不用子进程时间代替完整时间。

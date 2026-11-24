# C3 研究命令复用与验收边界

基线 `f9a2335da`。Python CLI、算法和输出格式以该版本作为冻结参考。两份 CMake 工程各自从源码构建。离线验收使用本地 C++ 工具链与 Arrow/Parquet，使用带数据路径的交易命令前按仓库根目录 `AGENT.md` 执行。

| 现役入口 | 输入与输出 | 函数级复用与剩余依赖 |
| --- | --- | --- |
| `factor-lab run` | YAML、分股分快照 Parquet；OFI 与标签、预处理面板、IC 与分组指标、图表和运行报告 | 复用 `factor_lab_ofi_l1` 及 `ofi_snapshot_parquet.cpp` 的 `read_stock`、`panel`，沿用其过滤、因子和标签。表格模式移植 `preprocess_panel` 和 `evaluate_panel` 的 CSV 指标，图表仍走 `make_primary_plots`。 |
| `lowlat diagnose` | 单股日连续竞价标准事件；时钟粒度总表和两个直方图 Parquet | 以 `events_from_tables` 的输出为离线接入边界，移植 `timestamp_resolution_diagnostics` 和 `infer_resolution_ms`。公司取数依赖公共入口。 |
| `lowlat evidence / batch-evidence / expand-universe` | 股日、研究范围及输出根；派生证据、清单或股票分层 YAML | `doris::ResearchGateway` 目前供窄投影负载采集使用。证据链还需重投关联、生命周期、敏感性、统计与批调度。 |
| `lowlat stability / report / aggregate / cross-clusterlob / synthetic-recovery` | 已产出的派生表、聚类标签或实际/注入事件；稳定性、报告、交叉命中率或恢复率 | 已移植 `stability_report`，包含逐日证据和跨日汇总两份 Parquet。其余入口依次使用 `write_evidence_report`、`collect_evidence_matrix`、`cross_method_consistency`、`synthetic_recovery_experiment`。 |
| `clusterlob audit-types` | 单股日原始 order 投影；订单类型计数和零价比例 JSON | 在本地验收中以 `load_raw_day_slice(...).for_code(...)[0]` 为输入边界，移植 `audit_order_types`；报告结构与原 JSON 对照。 |
| `clusterlob single-day / mvp` | YAML、股日或训练/测试范围及事件；质量报告、聚类标签、相关性、图表和合成恢复 | 依赖 `run_single_day`、`run_train_test`、特征标准化、KMeans 和质检。 |
| `snapshot build-day / build-day-universe / build-range` | 单股日或明确股日范围、行情与前收；快照 Parquet、检查及可选参考比较与断点续跑 | 复用 `snapshot_grid_offsets`、`indicative_auction_v1`。两项分别计算采样时间与竞价结果。全日快照还需要 `build_snapshots` 使用的两市全日状态机和续跑身份。现有深市 `OpeningReplay` 以开盘因子为输入合同。 |
| `snapshot cache-ref / compare-ref / compare3 / eventwise-ref / render-sz-sh` | Ricequant 参考、已写快照或事件；缓存、比较结果、回放证据、图表 | 参考取数、事件对齐、字段差分和渲染分别依赖现役 Python 模块。 |
| `snapshot report-range` | 批次总结 CSV 与相邻逐事件总结 CSV；Markdown | 移植 `_render_range_report`；沿用日期去重、异常条件和展示字段。 |
| 深市负载预检辅助入口 | 日期到标的映射、逐股成交计数和计数器库；JSONL | Linux 直接链接 `collect_szse_intraday_workload.cpp` 和原网关；沿用页预算和工位。Windows 本地验证只涉及离线负载。 |

## 构建

安装 Arrow C++、Arrow Compute 和 Parquet SDK。构建 `factor-lab` 另需 `yaml-cpp`。配置两个构建目录时可通过 `CMAKE_PREFIX_PATH` 指定已安装的 SDK。若 SDK 只提供头文件与链接库，设置 `SIRUI_ARROW_ROOT` 指向含有 `include/` 和 `lib/` 的目录，或指向链接库与 `include/` 同级的目录。

```powershell
$build = Join-Path (Get-Location) '.local-build'
New-Item -ItemType Directory -Path "$build/tmp" -Force | Out-Null
$env:TMP = "$build/tmp"
$env:TEMP = "$build/tmp"
cmake -S lv2_snapshot_workspace/native/research_cli -B "$build/research" -DCMAKE_BUILD_TYPE=Release
cmake -S 因子/factor_lab/native -B "$build/factor" -DCMAKE_BUILD_TYPE=Release
cmake --build "$build/research" --config Release --target lowlat clusterlob snapshot snapshot_grid indicative_auction
cmake --build "$build/factor" --config Release --target factor_lab_ofi factor-lab
```

Linux 工程另外提供 `collect_szse_intraday_workload` 和 `szse_intraday_counts`。前者沿用原参数，执行目录是研究仓库根目录，依赖 `git`、`sha256sum`、Doris 客户端以及 `--library` 指定的后者。构建可通过 `cmake --build .local-build/research --target collect_szse_intraday_workload szse_intraday_counts` 定向执行。

## 用法与验证边界

- `factor-lab run --tables-only --config configs/default.yaml` 读取原 YAML、枚举分区、复用归一化后的股日数据生成配置中的各组 OFI 面板，写出预处理字段、CSV 指标和两份简要 Markdown。该模式明确省略绘图与图表专用中间指标。原始 OFI 命令及其禁止覆盖机制可用 `factor_lab_ofi --help` 查看。
- `lowlat diagnose --code 000001 --date 2024-01-02 --events events.parquet --output-root <root> --save` 以标准事件投影作为离线输入，读 `channel_no`、`seq`、`ts`，可附 `phase` 和 `code`。省略 `phase` 时按低延迟标准化函数的微秒边界分类。原始市场事件只由调用方提供，命令落盘三个派生表。
- `lowlat stability --code 000001 --dates 2024-01-02,2024-01-03 --output-root <root> --save` 直接消费六类已保存的派生表，缺日期保留到逐日汇总的 `exists` 字段。
- `clusterlob audit-types --code 000001 --date 2024-01-02 --orders orders.parquet` 从调用方提供的单股日本地投影读取 `ord_type` 和 `price`。提供 `code` 或 `date` 时同时核对输入身份。标准输出是原审计 JSON 结构。
- `snapshot report-range` 沿用 `--summary-path`、`--output-path`、`--dates` 和全局 `--output-root`，读取 CSV 及相邻事件证据并生成 Markdown。`snapshot grid --grid-ms 100` 与 `snapshot_grid 100` 输出同一组日内毫秒偏移。原生竞价命令读取 `policy`、`bids`、`asks` 等字段，按行输出定价、成交量和不平衡量。

续跑后的验证产物和临时目录在当前 worktree 的 `.local-build/` 内，保留到总控验收。续跑前外部 `c3-verify` 下已生成的早期 Windows 编译输出由总控处理。C3 的原入口全量验收仍需完成实时输入接入、两市整日快照与比较、低延迟证据链、ClusterLOB 拟合及图表。

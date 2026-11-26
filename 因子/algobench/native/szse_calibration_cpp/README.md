# 深市开盘五分钟 C++ 定参

## 数据与复用

引擎以日期和股票为输入身份，沿用深市频道序号和开盘窗口。输入包含委托、成交和撤单。六核先按股日、日期、区间归约，结构参数和 F40 再使用冻结六核。固定上游试算在股日三表到齐后估计区间六核，同时用已签收的 601 日上游计算结构支持和四个 F40 阶段。局部重估保留至多五个交易日的回放。全期从头重估按依赖阶段重读，每次核对首轮的逐股输入签名，并逐日释放回放和原始支持。

| 实现 | 本入口的用途与契约 |
| --- | --- |
| A1 `Plan::from_json`、`replay_source`、`doris_source`、`stream`、`input_identities` | 单日三表范围页、有序输入身份、重试与按股交付。股票页完成后直接传原生 Arrow 表。 |
| 深市 `page_core.cpp::append_events`、`keep_opening_events`、`make_replay_plan` | 表类型、0.0001 元价格单位、稳定同序号次序、右端排除及截断订单。通过局部编译适配复用内部入口。 |
| 深市 `visit_opening_candidates`、原生评分扫描、`BboState`、`opening_bbo_moves` | 六核候选、同分决胜、最优链边及全量 BBO 正支持。F42 估计读取报价侧最大值，正式打分使用的 BBO 最终指派边另有用途。 |
| 深市 `opening_f40_episodes`、`visit_f40_positions`、`match_f40_opening` | 交易段、候选评分和匹配。共享 `f40_assignment_v1` 保留行列轴和私有虚拟列。 |
| 注册表 `bbo_sweep_v1`、`response_pruning_v1` | `earliest_bbo_quotes` 在报价窗口证明无有效历史报价时跳过 F42 访问。P03 使用 `causal_window_v1` 保留严格先行时间、序号和回看边界。 |
| `fit_open5m_kernel_scales.cpp::fit`、`calibration_stock_support_v1`、`calibration_merge_support_v1`、`calibration_support_quantiles_v1` | 冻结等权层级、中位数、支持压缩和分位数。 |
| `stock_structural_scales.cpp::resolve` | 用因子侧既有的按股结构尺度解析器回读已知股票和未见股票的回退值。 |
| `calibrate_szse_interval.cpp`、`calibration_assignment.cpp` | 旧区间入口提供运行和回读合同及独立对照。新编排直接在进程内调用计算函数，精确指派沿用深市现行的共享内核和冻结 SciPy 小图入口。 |
| A2 `canonical_json`、`publish_bytes`、`read_object` | 与 Python 合同一致的 JSON 编码、创建条件和按字节 SHA-256 独立回读。 |
| A3 `sirui_guard` | 上层资源约束、交易窗口和看门狗。离线使用 `--dry-run` 核对命令。 |

三表到齐的股票按工作量代理优先派发，股日结果写回其日期和股票位置。A1 取数使用队列限额与独立页预算。取数时为它预留工位，取数结束后把工位交给计算。F40 匹配和评分使用已有空闲工位，F42 按撤单分片归并报价最大值和原有决胜顺序，P03 使用严格因果窗口及单调队列。F40 的四阶段使用 P99、P99.9、P5 和 P50，保留每阶段输入、分位数、观测数、日收据和匹配汇总。

预算通过清单中的 `retained_input_bytes`、`graph_bytes_per_worker`、`support_memory_bytes` 和 `support_spill_bytes` 设置。后三项的默认值分别是 1 GiB、4 GiB 和 32 GiB。逐日支持沿用股票等权归并，超过常驻支持分额的有序支持写入 `TMPDIR`。最终按日期归并，沿用同值权重求和、补偿前缀和及最后位置的精确总权重。暂存只包含六核摘要与日级支持，用完即释放。源页、排队输入、回放、图预留和支持的合计必须在作业预算内，超出则拒绝继续。

## 离线构建与回归

在仓库根运行。Linux 使用支持 AVX-512 的 x86-64 C++20 工具链。SciPy 1.18.0 LSAP 源码和 NumPy 2.4.6 SVML 源码由现有深市因子构建提供，CMake 核对每个文件的 SHA-256。Arrow、Parquet、OpenSSL、libcurl、libxml2 和 zlib 使用原生开发库。Arrow/Parquet 使用同一 SDK。

```sh
src='因子/algobench/native/szse_calibration_cpp'
build="$PWD/.local-build/scratch/szse-calibration"
mkdir -p "$build/tmp"
export TMPDIR="$build/tmp" TMP="$build/tmp" TEMP="$build/tmp"
cmake -S "$src" -B "$build" -DCMAKE_BUILD_TYPE=Release \
  -DSZSE_CALIBRATION_TESTS=ON -DDORIS_STREAM_BUILD_LIVE=OFF \
  -DSCIPY_LSAP_SOURCE="$SCIPY_LSAP_SOURCE" -DSVML_SOURCE="$SVML_SOURCE" \
  -DDORIS_ARROW_SDK="$ARROW_SDK" -DSIRUI_ARROW_ROOT="$ARROW_SDK"
cmake --build "$build" --parallel 4 --target szse-calibration szse_calibration_reference_test szse_calibration_performance_test szse_calibration_fetch_test sirui_guard
env -i PATH=/nonexistent TMPDIR="$TMPDIR" TMP="$TMP" TEMP="$TEMP" /usr/bin/ctest --test-dir "$build" -V
ldd "$build/szse-calibration"
```

`fixtures/job.json.in` 是可执行的作业清单模板。每个交易日提供 A1 `plan`、当日股票池的元数据和最小价位。离线源使用无表头 TSV，列顺序与 `columns_by_table` 相同。可提供 `expected_input_sha256` 按股核对三表输入身份。需要跨股票频道证据时，`channel_evidence` 按股票提供 `[sequence,bid,ask]`。正式版用 `doris.calendar` 与 `doris.prepared_client` 代替日级 `replay_tables`。参数合同、源码、输入股池和发布目标由清单确定。

```sh
env -i PATH=/nonexistent TMPDIR="$TMPDIR" "$build/szse-calibration" run /absolute/job.json
env -i PATH=/nonexistent TMPDIR="$TMPDIR" "$build/szse-calibration" verify /absolute/object_directory
```

一次成功运行产生 `kernel.json`、`structural.json`、`f40_stages.json`、`runtime.json` 和 `receipt.json`。最后一份收据绑定其余四个对象的字节数和 SHA-256，独立验证还会核对 F40 阶段收据和按股回退尺度。设置 `output.backend=s3` 时，使用 A2 的 S3 传输，配置 `endpoint`、`bucket`、`region`、`key_prefix` 及凭据环境变量。该模式的 `root` 指向对应持久挂载根，供现有因子消费者读取参数来源。

## 验收边界

- 冻结参考为 `cdf0b6d2fdb0974d7dd25ff7e135523ca0900203`。两天、两股的合成三表均在 `fixtures/`。Python 参考直接运行 `CalibrationStockDayConsumer`、`calibrate_hierarchical_kernel_scales`、`StructuralCalibrationConsumer` 和 `collect_f40_stage`，其中 NumPy 1.26.4、SciPy 1.13.1、Arrow 16.1.0。六核计数及逐日中位数、七项结构支持计数及参数、F40 四阶段阈值及 15 条入选边的身份和权重全部一致。
- WSL2 Debian 12 / GCC 12.2 / Arrow 24.0.0。引擎和独立验证均在 `env -i PATH=/nonexistent` 下通过，`ldd` 全部依赖解析且无 `libpython`。回归验证篡改后的包成功被拒绝，同时运行 A3 的 `sirui_guard run --name b3-offline --dry-run -- /absolute/szse-calibration run /absolute/job.json`。
- 现有因子入口 `PreregisterCatalog.from_path` 按有界参数包的 SHA-256 读入，加载 69 项评分规范。通过原生和 Python 尺度解析器核对 `000001`、`300001` 和未见股票 `000002`。Windows 另用 MSVC 构建仓库原生 `stock_structural_scales.cpp` 并读入同一包，`where.exe python python3 py` 返回 1，`dumpbin /dependents` 只列 `KERNEL32.dll`。Windows 完整引擎的编译和 PE 依赖核对仍缺，MSVC 19.29 在复用的深市源上拒绝 GNU 的 `__builtin_cpu_supports`、`__int128`，现有冻结数学对象使用 Linux SVML 汇编。
- 离线验收覆盖两日四股日的有界重估，以及 683 个合成日支持的分位数和合并摘要。当前深市正式定参合同签名覆盖 601 日。真实行情、固定上游实际包、全历史工期和中断后的分阶段恢复仍需验收。
- 构建日志、`ldd`、A3 干跑、独立因子消费者日志和本轮输出保留在 worktree 的 `.local-build/`，供合入复核。本目录里的合成三表和冻结参数参考为可重复的版本化保留源。

## wenjie 固定上游验收

在 `main` 合入、GitHub 推送和服务器同步后执行。从已签收试算配置准备 `p75-job.json` 和 `interval-job.json`。前者使用 `2026-04-22` 的完整深市股票池，后者使用 `2024-12-27`、`2024-12-30`、`2024-12-31` 的逐日股票池。两个清单都从服务器已有 `FROZEN_KERNEL_SCALE_BUNDLE.json` 和 `f40_stages.json` 填写 `fixed_upstream.kernel`、`fixed_upstream.stages`，各自填写绝对路径和 SHA-256。使用与旧轮次相同的数据范围、账户 SQL 工位和冻结参数。结果和进度路径每轮独立。

```sh
cd /home/wenjie/src/sirui-quant-research
test "$(git rev-parse HEAD)" = "$SIGNED_MAIN_REVISION"
test -z "$(git status --porcelain --untracked-files=no)"
cmake -S '因子/algobench/native/szse_calibration_cpp' -B "$BUILD" -DCMAKE_BUILD_TYPE=Release \
  -DDORIS_STREAM_BUILD_LIVE=ON -DSCIPY_LSAP_SOURCE="$SCIPY_LSAP_SOURCE" -DSVML_SOURCE="$SVML_SOURCE" \
  -DDORIS_ARROW_SDK="$ARROW_SDK" -DSIRUI_ARROW_ROOT="$ARROW_SDK"
cmake --build "$BUILD" --parallel 4 --target szse-calibration doris_stream_mysql sirui_guard
for trial in p75 interval; do
  "$BUILD/sirui-guard/sirui_guard" run --name "b3-szse-$trial" \
    --cpu-quota 1600% --memory-max 100G --memory-high 90G --memory-swap-max 0 \
    --manifest-out "$RUN/$trial.guard.pointer" --log "$RUN/$trial.log" --watchdog-cpu-progress \
    -- "$BUILD/szse-calibration" run "$RUN/$trial-job.json" || exit
done
```

两轮串行，使用与历史相同的交易时段和 guard 计时边界。逐轮读回对象及 guard，核对全部股票、有序输入、参数、F40 选边及正式因子消费结果。每项同时满足 ≤8 秒／交易日及较同口径旧实现 ≥15 倍。P75 已有 113.475 秒的最快签收基线和 117.093 秒的 Python 计算对照。连续三日固定上游历史记录为 282.186 秒／日，独立的同口径旧路径分母仍需测量。连续区间从首日取数计至最终参数持久回读，另记录普通股及全池核秒、峰值内存和恢复成本。[已有固定上游及核对收据](../../../../reports/2026-11/2026-11-22-project-python-migration.md)

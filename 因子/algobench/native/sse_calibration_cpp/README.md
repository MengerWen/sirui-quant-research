# 沪市开盘五分钟 C++ 定标定参

| 既有入口 | 复用决定 |
| --- | --- |
| A1 `Plan::from_json`、`stream`、`replay_source`、`doris_source`、`sse_input_sha256` | 直接接收沪市三表股票页和有序输入指纹。只读使用已签频道钟，时钟必须覆盖同日同频道的全部盘前及窗口内权益消息。 |
| `sse_page_envelope.cpp::read_events`、`sse_clock_map.cpp::align_clock`、`replay_opening` | 直接复用 Arrow 字段、价格、时间、频道和公开订单规则。通过同一翻译单元调用解码函数，避免把原生股票页重编码为 Arrow IPC。 |
| `prepare_opening_prestate`、`prepare_opening_candidate_stock`、`visit_opening_candidates`、`match_opening_candidates`、`opening_bbo_moves`、`opening_window_states` | 共用一份沪市回放、前后态、撤单生命周期及组候选。BBO 沿用原生扫描，定参保留每个报价的正得分最大值。 |
| `opening_f40_episodes`、`visit_f40_positions`、`match_f40_opening` | 四阶段观测按沪市公开价格和订单定义。精确指派由原入口调用注册表 `f40_assignment_v1::solve_v1`。 |
| 注册表 `bbo_sweep_v1`、`response_pruning_v1`、`response_query_v1`、`single_pass_replay_v1` | BBO 复用区间扫描。P03 复用因果窗口，并核对严格时间与序号边界。冲击排除查询用于单股冲击评分，P03 的查询随订单活动窗口滚动且允许自身触发，需使用自己的归约条件。单遍共享状态沿用沪市 `OpeningReplay`，深市盘口状态机使用不同的消息语义。 |
| `fit_open5m_kernel_scales.cpp::fit`、`calibration_stock_support_v1`、`calibration_merge_support_v1`、`calibration_support_quantiles_v1`、`calibration_assignment.cpp` | 层级中位数、股日支持压缩、等权日期分位及共享精确指派源码直接编入。 |
| `stock_structural_scales.cpp::resolve`、A2 `canonical_json`、`publish_bytes`、`read_object`、A3 `sirui_guard` | 参数解析、规范 JSON、原子对象和独立持久回读，以及系统资源和交易窗口合同。 |

三张表齐备的股票页进入按行数和成交撤单活动量排序的等待队列。消费工位共享 `OpeningWorkerSlots`，F40 扫描与匹配、F42 报价扫描和 P03 双侧归约可以借用空闲工位。A1 取数结束后，保留给两组页及生产者的工位归还计算。业务结果按股票代码归并，频道钟与有序行情指纹沿用原合同。

固定上游用一遍行情收集六核、结构和 F40 四阶段支持。从头重估用四遍独立扫描，依次收集六核与 episode、结构与 anchor、cost、match。后三遍按首遍逐股 SHA-256 和逐日时钟身份校验来源。这种做法增加三遍取数和回放，以便释放已完成股票的原始数据和回放。每日按股票顺序压缩支持。跨日保留至多 64 MiB 日级支持，超额部分写入临时目录。外部归并沿用逐日等权、相同值合并、补偿前缀和及端点校正，逐个指标计算后移除所属临时文件。

## 构建与运行

在仓库根目录执行。使用 Debian 12、GCC 15.2、Arrow/Parquet 25.0.0 和支持 AVX-512 的 x86-64 CPU。LSAP、SVML、PocketFFT 和 ILP64 OpenBLAS 的来源及 SHA-256 沿用 `sse340_cpp`。Arrow C++ SDK 需要 `include/` 和可由 CMake 查找的 `libarrow.so`、`libparquet.so`。

```bash
src='因子/algobench/native/sse_calibration_cpp'
build="$PWD/.local-build/scratch/sse-calibration"
mkdir -p "$build/tmp"
export TMPDIR="$build/tmp" TMP="$build/tmp" TEMP="$build/tmp"
cmake -S "$src" -B "$build" -DCMAKE_BUILD_TYPE=Release \
  -DSSE_CALIBRATION_TESTS=ON -DDORIS_STREAM_BUILD_LIVE=OFF \
  -DDORIS_ARROW_SDK="$ARROW_SDK" -DSIRUI_ARROW_ROOT="$ARROW_SDK" \
  -DARROW_INCLUDE="$ARROW_SDK/include" -DARROW_LIBRARY="$ARROW_SDK/lib/libarrow.so" \
  -DSCIPY_LSAP_SOURCE="$SCIPY_LSAP_SOURCE" -DSVML_SOURCE="$SVML_SOURCE" \
  -DPOCKETFFT_SOURCE="$POCKETFFT_SOURCE" -DOPENBLAS_LIBRARY="$OPENBLAS_LIBRARY"
cmake --build "$build" --parallel 6 --target sse-calibration sse_calibration_fixture \
  sse_calibration_reference_test sse_calibration_performance_test stock_structural_scales sirui_guard
env -i PATH=/nonexistent TMPDIR="$TMPDIR" TMP="$TMP" TEMP="$TEMP" OPENBLAS_NUM_THREADS=1 \
  /usr/bin/ctest --test-dir "$build" -R '^sse_calibration_' --output-on-failure -V
ldd "$build/sse-calibration"
```

作业清单由 `sse_calibration_fixture DIR` 给出完整离线实例。根字段 `revision`、`output_root`、`days` 必填。日记录包含 A1 三表 `plan`、`phase`、`clock` 及可选的逐股 `expected_input_sha256`。当阶段状态随股票变化时提供完整的 `phase_by_stock`，覆盖日级 `phase`。每份时钟以路径和原始字节 SHA-256 绑定，字段 `channels` 按频道提供 `observed`、`births`、`residuals`。离线提供 `replay_tables`，实时取数通过根字段 `doris.calendar` 和 `doris.prepared_client` 调用 A1。三表预窗口上下文由同一次股票页输入携带。一个日期只扫描一次三表，按频道对每股构造紧凑时钟切片。

`sse-calibration run JOB.json` 回读 `kernel.json`、`structural.json`、`f40_stages.json`、`runtime.json` 与最后发布的 `receipt.json`。独立进程使用 `sse-calibration verify OUTPUT_ROOT` 复验对象字节、嵌套合同、阶段日收据及按股结构尺度。指定 `timing_only: true` 运行有界重估。固定上游同时填写 `fixed_upstream.kernel`、`fixed_upstream.stages` 的路径及 SHA-256，选定最多五个连续的上游日期。区间六核和按冻结上游输入估计的结构与 F40 产物都有各自身份。

完整生产用途要求冻结的 601 个日期。默认按 32 GiB 预留在途输入，按 16 个工位各 512 MiB 预留图工作区，另允许一只达到大股行数门槛的股票额外使用 40 GiB。日级支持和日内归并各预留 2 GiB。作业以这些预算合计不超过 88 GiB 为准入条件，给 A1 页缓冲、输出对象和运行时预留 12 GiB。股票队列按在途字节及等待项数施加背压。跨日磁盘上限由 `temporary_support_bytes`（默认 8 GiB）控制。每个指标的日期片段共享一个临时文件，601 日归并最多需要 601 个 4 KiB 行缓冲，合计约 2.35 MiB。磁盘记录每个唯一日级值及其权重各 8 字节，另预留最坏情况下同样体积的合并输出。真实全期日级支持基数、重复取数工期及失败后恢复成本仍需有界样本核算。

复用输入需持有生产时钟和阶段准入证据。Windows 可用 `-DSSE_CALIBRATION_RESOLVER_ONLY=ON` 构建 `stock_structural_scales.exe`，并通过 `--binding runtime.json` 读取同一生产合同。完整 Linux 构建链接 GNU `__int128` 指派和 Linux ABI 的冻结 SVML。

## 离线验收范围

- 同平台冻结 Python 参考从 2024-07-22、23 两日三股的三表独立建钟和回放，调用 `run_sse_public340_calibration.py` 所用的六核、结构和 F40 科学函数。版本为 Python 3.13.18、NumPy 2.4.6、Pandas 3.0.3、SciPy 1.18.0、Arrow 25.0.0。固定参考记录了输入 TSV 哈希。回归逐项核对六核参数与逐日中位数、距离计数，七项结构支持及参数和两种 F42 响应分位数。四个 F40 阶段逐日、逐股核对阈值与计数，1,058 条入选边的身份和 binary64 权重逐位一致。
- CTest 在无 Python 的环境中覆盖重估、固定上游、阶段排除、坏频道钟、五个发布对象篡改拒收、原生按股回读与 A3 `--dry-run`。Linux 六个 ELF 的 `ldd` 核对包含校验器、夹具、尺度解析器、因子共享库与 guard。
- Windows MSVC 19.29 x64 构建的 `stock_structural_scales.exe` 在仅含 Windows 系统目录的 PATH 下通过两只沪市股票回读。`dumpbin /dependents` 零 Python DLL。
- 构建、独立环境日志和验收结果保留在本任务的 `.local-build/` 供合入复验。源码与冻结参考保留于本提交，临时区由总控随 worktree 回收。

## 正式因子联验

区间重估与固定上游的两份新包均通过 `formal_sse_production.build_production_engine(runtime, output_root, interval_probe=True, fixed_interval_upstream=...)`，冻结 `PreregisterCatalog` 生成 272 个旧因子列，逐股解析覆盖 6 个股日。B1-3-M1 工作树的授权入口已在本地读取新包并输出 340 列。合入后用签收收据里的运行包字节 SHA-256 再验。使用同一股票和对应日期的带认证频道钟 SHPAGES1。

```bash
probe="$build/sse340/sse340_page_probe"
sha=$(sha256sum "$run/runtime.json" | cut -d' ' -f1)
"$probe" opening-full "$run/runtime.json" --expected-runtime-sha256 "$sha" \
  --allow-calibrated-runtime \
  < "$stock_page" > "$run/factor.ipc"
```

## wenjie 固定上游速度验收

在已授权服务器运行前完成 `AGENT.md` 和正式运行前验收，逐项复核版本、股票池、已签时钟、阶段准入、账户 SQL 工位和 guard 预算。P75 使用 2024-10-29 的完整 2,266 股。连续日期含 2025-07-15、16、17，使用完整的逐日股票池和 7 月 16 日极端股。将同一正式 601 日六核和 F40 阶段对象按 SHA-256 填入两个作业清单，分别设定独立输出目录。

```bash
cd /home/wenjie/src/sirui-quant-research
test "$(git rev-parse HEAD)" = "$SIGNED_MAIN_REVISION"
test -z "$(git status --porcelain --untracked-files=no)"
# 使用上面的构建参数，实时构建增加 -DDORIS_STREAM_BUILD_LIVE=ON。
cmake --build "$build" --parallel 6 --target sse-calibration doris_stream_mysql sirui_guard
export OPENBLAS_NUM_THREADS=1
for trial in p75 interval; do
  "$build/sirui-guard/sirui_guard" run --name "b3-sse-$trial" \
    --cpu-quota 1600% --memory-max 100G --memory-high 90G --memory-swap-max 0 \
    --manifest-out "$run/$trial.guard.pointer" --log "$run/$trial.log" --watchdog-cpu-progress \
    -- "$build/sse-calibration" run "$run/$trial-job.json" || exit
  "$build/sse-calibration" verify "$run/$trial" || exit
done
```

用 guard 的有效墙钟，从取数至参数对象独立回读。P75 的已签固定上游基线为 178.896 秒，历史纯 Python 对照为 209.943 秒。七月三日已签从头估计为 1,901.753 秒，固定上游连续区间须补同口径旧实现分母。P75 与含极端日的连续区间平均均须 ≤8 秒／交易日且 ≥15 倍提速，并保留全池和普通股核秒、峰值内存以及断点恢复成本。[P75 原始凭证](../../../../reports/2026-11/2026-11-23-sse-p75-calibration-cpp.md) · [七月区间凭证](../../../../reports/2026-11/2026-11-23-sse-july-calibration-cpp-trial.md)

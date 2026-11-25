# 深市 344 列 C++ 日驱动

`szse344_driver run DAY.json --attempt NAME` 默认执行审计路径，完成 A1 三表取数、输入验签、Track S 按股计算、四来源发布、344 列合并、对象回读和日级签收。也可显式传 `--mode audit`。正式运行由 `run_guarded_day.sh` 交给 A3。驱动器、取数、计算、发布和恢复均使用原生程序。两种模式的面板均使用历史对象键 `model328/shards/date=YYYY-MM-DD.parquet`。

## 生产快路径与跨日调度

```bash
szse344_driver run DAY.json --mode production-fast --attempt first
szse344_driver verify DAY.json --mode production-fast
szse344_driver campaign CAMPAIGN.json
```

- 可在日配置写 `"driver_mode": "production-fast"`，让 `run`、`verify` 和 guard 启动器自动选用快路径。日配置的 `mode` 继续表示 `doris` 或 `replay`。从 `page_core` 提供共享库的 `path`、`sha256` 和生产依赖签名 `dependencies`。省略 `page_core` 或指定 `"fast_transport": "subprocess"` 时使用已签 `probe` 的四字段极速股票流。用独立对象前缀运行审计、快路径及不同运输方式的验收，收据包含各自的执行身份。
- `input_identities`、`stock_work` 和 `opening_envelope` 沿用 A1 和审计计算契约。股票任务在共享池内验签并调用 `szse344_page_run`，在响应租约期内将四个 Arrow 字段映射成注册列序的 `double[344]`。现有 ABI 接受连续的 SZPAGES 缓冲。直接调用仍编码页和紧凑响应，但省去管道传输和逐股面板 JSON。队列出入顺序不改变最终的日期、代码和因子列序。
- 快面板复用审计写入的 pandas dtype 元数据。NaN 按原合并器契约写为 Parquet null，其余值保留 binary64 位型。实时配置必须使用带 `fast_panel_row_sha256` 的签收参考。给 `prepare-reference` 增加已签 `feature_manifest` 引用，即可从已签全池的四来源 Parquet 按注册顺序生成为逐股 SHA-256。身份按 344 个 little-endian binary64 依次哈希，缺失用固定 quiet NaN 编码。
- 发布线程通过 A2 `publish_bytes` 创建面板并独立回读全部字节，随后创建并回读 `day_receipts/DATE/model328/COMMIT.json`。该收据绑定面板 SHA-256、文件长度和日配置身份。每个日期保留这两个对象。中断后仅对未签收的日期整日重算，已上传的同字节面板可复用。续跑及 `verify` 均重新回读 COMMIT 和完整面板，哈希不符立即停止。

Campaign 配置例：

```json
{
  "schema_version": "szse344-driver-campaign-v1",
  "attempt": "opening-344",
  "days": ["2024-01-02/day.json", "2024-01-03/day.json", "2024-01-04/day.json"],
  "memory_bytes": 80530636800,
  "light_stock_max_rows": 256
}
```

日期按升序登记，最多 683 日。全部日配置使用同一内核、输入模式和账户资源账本。用 `run_guarded_day.sh [--dry-run] --campaign ABS_BUILD ABS_CAMPAIGN ATTEMPT ABS_CONTROL` 在同一个 16 核、100 GiB、零 swap guard 中启动。A1 使用账户共享 SQL 闸门，每次提取一个日期。前一日排空待评分股后，才允许提取下一日或调度其轻股。旧日重股及收尾股优先。进程内重股可向同一工位池借用空闲许可，内核归还后即可调度其他任务。快速模式默认启用 `resources.parallel_iceberg`。并行 F40 预留两个工位，提前 BBO 还需一个可借工位和完整重叠工作区。轻股按输入行数和重股名单筛选，实际超过 50 毫秒的笔数单独报告。

提取、评分和发布共享最多 16 个工位。全局预留上限为 75 GiB，覆盖 A1 活跃页、仍被股票切片引用的底层 Arrow 缓冲、计算图估计和待发布面板。排队时按共享 Arrow 缓冲的实际容量计入内存，派出任务时才预留计算图，同时保留足够空间供最大的排队任务继续运行。日配置的 `resources.compute_bytes` 单独限制当日计算图，快路径默认 64 GiB。两个日期可同时评分和持有输入，另有一个已完成评分的日面板可待发布。汇总 JSON 提供每日耗时、零重算跳过、借核和优先级计数、跨日重叠时间、峰值工位和内存预留。业务墙钟按 A3 日志扣除冻结，重叠计数用单调时钟观测。可用 `"prefetch_days": 1` 测量禁用跨日预取时的对照墙钟。正式工期和实际 cgroup 峰值仍以代表日和极端日验收为准。

## 复用与执行边界

| 公共入口 | B2 使用方式 |
| --- | --- |
| A1 `Plan::from_json`、`stream`、`replay_source`、`doris_source` | 使用原 QueryPlan 投影和显式过滤窗。按 L1 成交笔数对三表独立分页，保留股票内源行顺序、重股优先顺序、页预算、SQL 账户锁和资源账本。收据中的股票池按代码升序。 |
| A1 `input_identities`、`identities_sha256`、`opening_envelope` | 先对完整三表逐股验签，再逐段写入 `SZPAGES1/2/3`。选择 `SZPAGES2` 时，仅有 `channel_rows` 的股票带频道段，其余沿用冻结入口的 `SZPAGES1`。stdin/stdout 使用 Track S 的四个小端 64 位字段。 |
| Track S `szse344_page_probe opening-stock-stream` | 直接运行签收二进制，复用原调度、重股内存准入、算子和输出。B2 只解释七个 Arrow list 字段并生成派生面板和审计。 |
| `stock_structural_scales` 和冻结 Python 的选项绑定、面板解码及日审计 | 原 C++ CLI 解析有效日期和回退组。B2 按冻结 argv 排列和四来源注册表编排，保留逐格缺失、方向、F40 逻辑指纹、15 行订单最大值和原 G3 日审计。F40 的 `code` 用普通字符串 dtype，沿用 Python 审计身份的规则。 |
| A2 `publish_source`、`merge_factor_sources`、`ReceiptStore` | 原样使用文件和 S3 后端，绑定四份来源收据及完整字节 SHA-256。A2 核对来源列序、覆盖和所有载荷。B2 写兼容的 Parquet dtype 元数据，供原生合并器、Python 结果读者及审计读者使用。 |
| A3 `sirui_guard`、`guard::active_clock`、`guard::Lock` | 启动器复用 `heavy_task` 及交易冻结，驱动器读取 scope 额度，业务完成时钟按 A3 日志扣除暂停。 |

默认提取期最多 3 个 A1 线程、12 个探针工作槽和 1 个交接槽，提取完成后探针最多 16 个工作槽。探针工作区默认 80 GiB，另给进程和交接保留 2 GiB。A1 单页上限默认 768 MiB，独立预留最多两个页和 SQL 缓冲。按原按股估计 20,000 字节／输入行，单个请求至少预留 16 MiB。实时模式按输入行数沿用冻结入口的重股工作区扩展。全池核秒、重股尾部和实际峰值以代表日及极端日的 guard 收据为准。

## 本地独立构建与复验

需要 CMake 3.20+、C++20、Arrow/Parquet C++、OpenSSL 3、libcurl（SigV4）、libxml2、zlib。Windows 使用 MSVC x64，Linux 实时模式使用 Oracle MySQL 8.x 的 `mysqlclient` SDK。Windows 只开放回放。原生 Arrow SDK 可来自已登记的发行包。若使用 Python wheel 附带的原生库，只需 C++ 头文件和无 Python 依赖的动态库。

```powershell
$build = Join-Path (Get-Location).Path '.local-build/win'
$temp = Join-Path (Get-Location).Path '.local-build/tmp'
New-Item -ItemType Directory -Path $temp -Force | Out-Null
$env:TMP = $env:TEMP = $env:TMPDIR = $temp
$sdk = 'D:/miniconda/Library'
$arrow = 'D:/miniconda/Lib/site-packages/pyarrow'
$nativePath = "$arrow;$arrow.libs;$sdk/bin"
cmake -S '因子/algobench/experiments/szse344_cpp_driver' -B $build `
  -G 'Visual Studio 16 2019' -A x64 "-DCMAKE_PREFIX_PATH=$sdk" `
  "-DSIRUI_ARROW_ROOT=$arrow" "-DCURL_INCLUDE_DIR=$sdk/include" `
  "-DCURL_LIBRARY=$sdk/lib/libcurl.lib" "-DLIBXML2_INCLUDE_DIR=$sdk/include" `
  "-DB2_TEST_PATH=$nativePath"
cmake --build $build --config Release --parallel 3
ctest --test-dir $build -C Release -V --output-on-failure
dumpbin /dependents "$build/Release/szse344_driver.exe"
```

Linux 回放可加 `-DDORIS_STREAM_BUILD_LIVE=OFF`。提供 `-DB2_REAL_PROBE=/absolute/szse344_page_probe` 和 `-DB2_REAL_CORE=/absolute/libszse344_page_core.so`，用同版 Track S 程序复验两种运输方式与审计合并的 344 列位型及元数据。三日测试给真内核加一段重股延时，核对跨日调度、日级恢复及篡改拒收。Windows 用原 `page_stock_stream.cpp` 和只替换算子调用的协议夹具，检查三个封包版本和冻存响应。测试子进程使用 `B2_TEST_PATH`，Linux 可设 `/nonexistent`。以绝对路径启动 CTest，必要时用 `-DB2_REAL_LIBRARY_DIRS=...` 指定原生 ELF 动态库搜索目录，`-DB2_TEST_WORK=...` 指定验收临时载荷根。

`tests/frozen/oracle.json` 绑定原始三表、冻结参数、Track S 响应和 Python 参考版本。合成池含一股成交及 F40 选中边、一股缺成交表、一股无行情。开盘窗口截点、独立三表分页、1,032 个因子位置、各审计列、旧模型对象键及日级收据分别核对。测试在股票、来源和日级 COMMIT 后中断，核对恢复保留的哈希和独立冷跑的合并面板字节，另检查坏输入及损坏对象。临时产物全部留在构建目录供复核。

## wenjie 构建与全池签收命令

以下命令从 `/home/wenjie/src/sirui-quant-research` 执行。运行前按仓库 `AGENT.md` 核对已同步的目标提交、账户空闲和产物位置。选定的 P75 代表日和极端日分别使用签收的参数、股票池、输入签名及专属结果前缀。

```bash
src="$PWD/因子/algobench/experiments/szse344_cpp_driver"
: "${B2_BUILD:?approved build directory on local ext4}"
: "${ARROW_SDK:?native Arrow and Parquet SDK directory}"
mkdir -p "$B2_BUILD/tmp"
export TMPDIR="$B2_BUILD/tmp" TMP="$B2_BUILD/tmp" TEMP="$B2_BUILD/tmp"
cmake -S "$src" -B "$B2_BUILD" -DCMAKE_BUILD_TYPE=Release \
  -DBUILD_TESTING=OFF -DSIRUI_ARROW_ROOT="$ARROW_SDK" -DDORIS_MYSQL_PKG=mysqlclient && \
cmake --build "$B2_BUILD" --parallel 3
ldd "$B2_BUILD/szse344_driver"
ldd "$B2_BUILD/doris/doris_stream_mysql"
ldd "$B2_BUILD/publication/merge_factor_panels"
ldd "$B2_BUILD/guard/sirui_guard"
ldd "$SIGNED_TRACK_S_PROBE"
```

使用 Track S 已签收的 `szse344_page_probe`、同版 `libszse344_page_core.so` 及 BUILD 记录中的数学依赖。用 `ldd` 核对实际加载路径、原生依赖和文件 SHA。配置中 `probe.dependencies` 列入这些已签依赖，`input.prepared_mysql_sha256` 绑定本次 A1 Oracle MySQL 客户端。Doris 走现有登录配置和交易日历，S3 使用现有的 `AWS_ACCESS_KEY_ID`、`AWS_SECRET_ACCESS_KEY` 及可选 `AWS_SESSION_TOKEN` 环境变量。

### 准备日配置

驱动配置及两个准备子命令的输入用 UTF-8 JSON。文件引用采用 `{"path":"…","sha256":"…"}`，相对路径相对所引用的配置文件。先用已验签材料填写引用，生产路径为每日期绑定同一份计划、冻结参数和签收结果。

1. `input.json` 沿用 A1 配置。将 `plan.codes` 设为有序、唯一的正式全池，传 `plan.l1_trade_counts`、三表投影和原窗口。提供 `expected_input_sha256` 时须覆盖全池，可从已签 `comparison.json.stock_metrics[code].input_tables` 算出规范 JSON SHA-256。用新版 `prepare-reference` 保留逐表期望身份，或在输入配置的 `expected_input_tables` 中传入这些身份，供逐表报错使用。省略或留空时，快速日级 COMMIT 仍按股记录实测 `input_tables_sha256`。传入 `trading_calendar`、`prepared_mysql`、`prepared_mysql_sha256` 和 `resource_ledger`（`path/workers/memory_bytes`）。回放时改填 `replay_tables`。完整合成例见 `tests/frozen/input.json`。
2. `szse344_driver prepare-options OPTIONS_PREP.json` 将冻结 corrected344 v2/v3 业务 runtime 转换为每股 47 个参数。指数取冻结内核的 `estimator.p`，回放绑定保留参数包原文中的全局参数。准备请求采用 `schema_version: szse344-prepare-options-v1`，含 `input`、`runtime`、`scales_binary` 三个文件引用及 `scratch_root`。使用本构建的 `stock_structural_scales`。已验签的逐股额外工作区可用 `stock_workspace_bytes` 传 `{"代码":[响应字节,F40字节]}`。标准为 2 GiB 与 1 GiB。额外工作区应沿用 Track S 对该日的实测设置。
3. `szse344_driver prepare-reference REFERENCE_PREP.json` 读取冻结的全池通过凭证及同轮资产。请求采用 `schema_version: szse344-prepare-reference-v1`，含 `comparison`、`order_maxima`、`f40_matching_digests`、`production_audit` 文件引用，以及 `sources` 下 `old/cancel_buy/cancel_sell/depth` 各自的 `panel` 和 `audit` 文件引用。它复核已有比较中的面板、审计、最大值和 F40 哈希，并输出每股科学结果摘要。对照材料来自通过的旧入口或已经等价签收的 Track S 日，不需要在 B2 命令里运行 Python。
4. 填写 `DAY.json`。必填项见下例。将 `prepare-*` 输出落入相应文件，按实际字节填写 SHA-256。设定日期、`priority_date`、独立 S3 前缀和恢复目录。

冻结顺序漂移时，可在 `input.json` 的 `order_certificates` 数组填写历史排列证书的 `{"path":"…","sha256":"…"}`。证书绑定日期、股票、比较文件 SHA-256 和股票三表有序输入 SHA-256。驱动核对证书、行键和多集合，恢复后再核对完整三表指纹。实时快速模式可在资源许可时对不超过 65,536 行的未匹配股票补读一次，逐表核对原读和补读的逻辑多集合。

单股图工作区上限为响应 48 GiB、F40 24 GiB。两图完整重叠时需至少 76 GiB 计算预留，另计提取、保留的 Arrow 页与日级发布。快速 campaign 默认共享内存 75 GiB，可按实测调高 `memory_bytes` 至 90 GiB，并以账户账本额度为限。已签 48/24 GiB 重股若要启用提前 BBO，可用 80 GiB 日计算预算及 85 GiB campaign 账本额度，并按实际页预算复核准入。

```json
{
  "schema_version": "szse344-driver-day-v1",
  "mode": "doris",
  "date": "YYYY-MM-DD",
  "priority_date": false,
  "input": {"path": "input.json", "sha256": "<input SHA-256>"},
  "stock_options": {"path": "options.json", "sha256": "<options SHA-256>"},
  "reference": {"path": "reference.json", "sha256": "<reference SHA-256>"},
  "feature_manifest": {"path": "<repo>/因子/algobench/configs/open5m_corrected_344_scope_v3.json", "sha256": "<manifest SHA-256>"},
  "probe": {
    "path": "<Track S bin>/szse344_page_probe",
    "sha256": "<binary SHA-256>",
    "dependencies": [{"path": "<Track S bin>/libszse344_page_core.so", "sha256": "<core SHA-256>"}]
  },
  "merger": "<build>/publication/merge_factor_panels",
  "scratch_root": "<approved local scratch>/<run>",
  "artifact_root": "/home/wenjie/hdd-store/outputs/sirui/<run>",
  "key_prefix": "<account prefix>/outputs/sirui/<run>",
  "store": {"backend": "s3", "endpoint": "<S3 endpoint>", "bucket": "<bucket>", "region": "<region>"},
  "resources": {"workers": 12, "final_workers": 16, "compute_bytes": 85899345920, "parallel_iceberg": true}
}
```

```bash
"$B2_BUILD/szse344_driver" prepare-options "$OPTIONS_PREP" > "$OPTIONS_OUT"
"$B2_BUILD/szse344_driver" prepare-reference "$REFERENCE_PREP" > "$REFERENCE_OUT"
bash "$src/run_guarded_day.sh" --dry-run "$B2_BUILD" "$DAY_CONFIG" "$ATTEMPT" "$CONTROL"
bash "$src/run_guarded_day.sh" "$B2_BUILD" "$DAY_CONFIG" "$ATTEMPT" "$CONTROL"
"$B2_BUILD/szse344_driver" verify "$DAY_CONFIG"
```

`SIRUI_SCRATCH_ROOT` 和 `SIRUI_OUTPUT_ROOT` 与账户现役 guard 一致。运行日志和 guard 指针用每次尝试唯一的 `ATTEMPT`。先核对 dry-run 的 scope、freeze/thaw 及业务 argv，正式运行后读取指针对应的 guard 收据。记下源表页数、取数等待、计算核秒、普通股和最慢股完成时间、内存峰值及完整业务墙钟。

## 恢复与容量

- 重新运行同一日配置，使用新的 `--attempt`。先逐个回读 A2 已签对象，已完成来源保持原始收据。模型 COMMIT 后若只缺完成计时，补写恢复阶段计时，标为未覆盖完整首跑墙钟。
- 股票检查点以运行身份和 SHA-256 绑定，仅保留面板值、逐股审计和摘要。进程中断保留本地 scratch，恢复按原页布局处理未完成股票，以保留签名所依赖的源行顺序。主机 scratch 丢失时从已有来源收据恢复，再计算必要的股票。已发布对象由 A2 创建条件保护，异常前缀和待回收的分片会话按账户现有生命周期处理。
- 文件和 S3 后端均复用完整载荷回读。正式验收另核对 S3 身份、容量、阶段切换和连续多日稳定性。业务日历、持久容量登记、月度审计和留存归档由原生产体系管理。冻结辅助日入口要求的完整有序输入和无注册缺口仍适用。签名不符会拒绝日级签收，依赖重排补证的日期应先产出新的已签输入。

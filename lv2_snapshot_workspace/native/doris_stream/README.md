# Doris C++ 流式取数

A1 提供静态库 `sirui::doris_stream`、CLI `doris-stream` 和 Linux 预处理语句客户端 `doris_stream_mysql`。CMake 启动点在本目录。运行依赖为 Arrow C++、OpenSSL Crypto、原生线程库。Linux 实时取数还使用 MySQL C 客户端和已有的 `mysql_config_editor` 登录配置。

## 编译与离线验收

在本目录运行。

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build --parallel 4
ctest --test-dir build --output-on-failure
ldd build/doris-stream
ldd build/doris_stream_mysql
```

CMake 默认使用 `Arrow::arrow_shared`。无 Arrow CMake 配置时，`-DDORIS_ARROW_SDK=<目录>` 可指定已有的 Arrow C++ 头文件和共享库。Windows 构建只提供 plan、mock 和回放。Windows MSVC 多配置生成器使用 `--config Release` 和 `ctest -C Release`。Windows 可以用 `dumpbin /DEPENDENTS` 核对 DLL。测试进程的 `PATH` 只需系统命令和实际加载的原生库。

`fixtures/` 中的三份 TSV 只有合成行情。冻结参考来自基准 `f9a2335dadce1fccc28468ba7ad60ab28b92233a` 的 `QueryPlan.code_range_pages`、`_reference_select_sql`、`process_code_range_payload`、`probe_szse344_cpp_pages.envelope` 和 `formal_exactness`，生成环境是 pandas 2.3.3 和 Arrow 24.0.0。测试读取固化的页成员、SQL 和逐表 v1 身份，每次运行用 Arrow C++ 回读发出的 IPC。深市覆盖补零、间隙代码丢弃、重复行、截点排除、保序分组、缺表和整表整数升型。沪市覆盖 `str` 空值哈希和带 phase 的输入签名。预算故障、指数退避、L1 分页和资源冲突用原生 mock 或回放验证。

构建目录只保存可再生的产物。线下样本和协议证据随本目录提交。实时模式下，逐股原始数据通过回调或 stdout 传给消费者。

## CLI

```sh
./build/doris-stream plan fixtures/szse.json
./build/doris-stream replay fixtures/szse.json
./build/doris-stream doris config.json
```

- `plan` 将初始页成员和完整 SQL 输出为 JSON。启用 L1 时，页成员代表有界的合并窗口，`sql` 中每张表对应各自的 SQL 列表。
- `replay` 从 `replay_tables` 指定的本地 UTF-8 TSV 读入，路径相对于配置文件。每张表的文件使用计划要求的列顺序，无表头。它按代码范围和源时间条件筛选，再走实际 Arrow 解析、分组和封包。
- `doris` 接收 `trading_calendar` 和 `prepared_mysql`。日历使用已有 `lv2_snapshot_workspace/src/trading_holidays.json`，客户端使用随本项目构建的 `doris_stream_mysql` 绝对路径。通过既有 guard 环境运行，沿用账户的 `SIRUI_DB_LOGIN_PATH`、`SIRUI_DB_NAME`、交易时段和共享 SQL 配置。对生产 SQL 固定使用 100 万行、64 MiB、120 秒硬限。
- `query_workers` 支持 1–3 个本地 worker，实时上限再取已有账户 `/tmp/sirui-doris-sql-<uid>.json`。该文件的 `limit` 是整个账户的上限，缺省值 2，多个实例均参与同一组 `.slot-<n>.lock`。使用现有账户控制入口调整配额。
- `expected_input_sha256` 按代码传入完整覆盖，成功校验后才发该股封包。指定 `sse_phase` 时校验沪市的 `stock_input_identity`。`pandas_infer_string` 显式选择冻结环境的字符串 dtype 契约。
- `resource_ledger` 接收 `path`、`workers`、`memory_bytes`。它使用同一个 `lock`、`state.json`、租约和重股准入字段，可与现役调度器共享。请在外层 guard 中为解析临时内存、消费者持有的数组和下游计算留出配额。

`replay` 和 `doris` 的 stdout 是连续的 `uint64 LE 封包字节数 + 封包`。stderr 每股输出 ordinal、股票代码、字节数、输入 SHA 与是否校验，结束时输出日级完成与计数。消费者仅在退出成功且收到 `complete: true` 后签收全日覆盖。测试样例可将 stdout 重定向到本地临时目录。

## C++ 接口

链接 `sirui::doris_stream`，包含 `doris_stream.hpp`。使用 `Plan::from_json` 解析单日计划，使用 `stream(plan, fetch, consumer, options, ledger)` 逐股消费。内置 `doris_source` 和 `replay_source`，`Fetch` 可注入 mock。回调接收三表 Arrow `Stock`，每股数据按源返回行序保留，优先股先按给定次序交付，其余按代码升序交付。空表附有 `missing`，可空整数的旧身份契约由 `promoted_integers` 表达。调用方如保留 Arrow 切片，须在下游资源租约内计入其共享页生命周期。

B2 使用 `input_identities`、`identities_sha256` 和 `opening_envelope`。封包前三段按 order、trade、cancel 写 Arrow IPC。头部是 8 字节 magic、6 字节代码和 LE int64 的日期纳秒。表段均有 LE int64 字节数。`SZPAGES1` 为完整字段，`SZPAGES2` 再加 LE int64 频道行数及每行 5 个 LE int64，`SZPAGES3` 使用冻结的紧凑列投影。下游可直接传 `Envelope::segments`，或按深市 `opening-stock-stream` 自己附已有的 ordinal、内存预估和参数头。CLI 的外层定长封包便于逐个转交。

B1-4A 可用 `sse_input_sha256(stock, phase, infer_string, input_recovery)` 核对冻结沪市原始身份，用 `opening_envelope(..., shpages1, channel_rows)` 发射本次约定的 `SHPAGES1`。该格式使用同样的三表 IPC，频道切片是尾部的 5×int64 紧凑行，语义为 channel、sequence、timestamp_ns、bid_id、ask_id。调用方提供已有频道索引的切片。当前基准中尚无 B1 沪市消费者的可执行解码器，格式仍待与 B1 入口联验。

B3 可直接读取回调中的 Arrow 数组或消费同一封包，无需为每股启动子进程。深市 Track S 可将日级 `l1_trade_counts`（代码到成交笔数）传给 `Plan::from_json`。三表默认独立预算 52 万、88.5 万、175 万笔，可用 `l1_page_budgets` 覆盖；合并窗口按 240 万笔、至多 64 股规划。每股权重至少 2,000，对重股仍执行实际 SQL 预算和时间二分。该模式沿用预检工具的权重和分表布局，具体吞吐随投影和下游消费变化。

## 复用与资源边界

| 既有入口 | 本目录的用法 |
| --- | --- |
| `doris_select` | 原样编译并调用有界范围 SQL 渲染器 |
| `ResearchGateway::read` | 复用账户锁、旧独占锁兼容、交易日历、有界读管及查询超时 |
| `doris_prepared_mysql.cpp` | 同源构建预处理客户端，MySQL 二进制结果在 C++ 客户端转为有界 TSV 管道 |
| `code_page_group32` | 一次稳定分组排列，Arrow 对所需行执行一次 gather 再逐股切片 |
| `ResourceLedger` Python 合同 | 同一锁、状态与重股准入协议。C++ 所有者异常退出时由部署侧处理残留租约 |
| `load_bounded_code_range` | 先沿代码二分，单股在显式时间窗内按左后右合并。不可分的页直接报错 |
| `collect_szse_intraday_workload.cpp` 的 `workload_width` | 沿用笔数预算、重股独立页、代码隔离和三表合并窗口 |
| `formal_exactness` 和 `exact_object_hash.cpp` | 复用身份布局和逐单元哈希规则，采用不依赖 CPython ABI 的实现 |

每个实例同时最多持有一个消费页和一个在建页。查询 worker 同时负责本表解析，单个 worker 内使用单线程 Arrow CSV。默认给每个在途合并页 768 MiB 逻辑保留上限，超出时终止并提示缩短页或窗口。账本另计原始 SQL 及解析临时空间。可重试的数据库进程错误有默认两次指数退避，SQL 超时、解析错误、非法计划和无可用切分的预算错误直接上报。合成验收覆盖逻辑与失败路径。实盘 Doris 吞吐、核秒、cgroup 内存峰值和现役消费入口的端到端性能属于业务联验。


## 本地验收记录

Windows x64 使用 MSVC 19.29、Arrow C++ 24.0.0 和 OpenSSL 3.5.7，在 Release 构建上以无 `python.exe`、`python3.exe`、`py.exe` 的 PATH 运行 CTest，2 项均通过。PE 依赖检查覆盖 CLI、测试程序、Arrow、Crypto 及其附带的两份 C++ runtime DLL，Python 导入数为 0。CLI 在错误签名时退出，错误发生在首股时 stdout 为 0 字节。

独立用冻结 Python 路径读取新 CLI 输出，对齐深市 15 张、沪市 3 张 Arrow IPC 的 schema、行序、值和空值。新封包不写 pandas metadata，深市因此与冻结 Python 的成包字节不同。两个新 stdout 文件的 SHA-256 为 `a0d3754617595260843cee2f18d137f114d428dac35cfba7bad9ef32794c04ee`（深市紧凑）及 `6ba9b3387b37070e31850d8462294d21fcaf37ed42e6930341a83c784eb2a225`（沪市）。

自适应分页按当前日观察到的字节和行数调整。冻结样例使用固定页计划，以固定解析时可空整数的 dtype 边界。旧跨日 `page_density_history_path` 文件入口及并发时序驱动的动态物理页布局仍由原有调用方管理。本次验收未读取生产 Doris，Linux ELF 依赖、账户 SQL 锁联验和业务全池吞吐仍待 Linux 环境验证。

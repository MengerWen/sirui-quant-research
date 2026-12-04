# Doris C++ 流式取数

静态库 `sirui::doris_stream` 和 CLI `doris-stream` 依赖 Arrow C++、OpenSSL Crypto 和原生线程库。Linux 实时取数使用 Oracle `libmysqlclient` 并沿用 `mysql_config_editor` 的登录配置。若本机 `mysqlclient.pc` 指向 MariaDB，可以验证原生 LIVE 构建与离线测试。旧 CLI `doris_stream_mysql` 需要 Oracle 的绑定 ABI。

## 编译与离线验收

在本目录运行。

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DDORIS_STREAM_BUILD_LIVE=ON
cmake --build build --parallel 4
/usr/bin/env -i PATH=/nonexistent /usr/bin/ctest --test-dir build --output-on-failure
ldd build/doris-stream
ldd build/doris_stream_mysql
```

CMake 默认使用 `Arrow::arrow_shared`。无 Arrow CMake 配置时，`-DDORIS_ARROW_SDK=<目录>` 可指定 Arrow 头文件和共享库。用 `-DDORIS_STREAM_BUILD_LIVE=OFF` 构建 plan、mock 和回放，无需 MySQL 开发库。Windows MSVC 多配置生成器使用 `--config Release` 和 `ctest -C Release`，可用 `dumpbin /DEPENDENTS` 核对 DLL。

`fixtures/` 中的三份 TSV 只有合成行情。冻结参考来自基准 `f9a2335dadce1fccc28468ba7ad60ab28b92233a` 的 `QueryPlan.code_range_pages`、`_reference_select_sql`、`process_code_range_payload`、`probe_szse344_cpp_pages.envelope` 和 `formal_exactness`，生成环境是 pandas 2.3.3 和 Arrow 24.0.0。测试读取固化的页成员、SQL 和逐表 v1 身份，每次运行用 Arrow C++ 回读发出的 IPC。深市覆盖补零、间隙代码丢弃、重复行、截点排除、保序分组、缺表和整表整数升型。沪市覆盖 `str` 空值哈希和带 phase 的输入签名。预算故障、指数退避、L1 分页和资源冲突用原生 mock 或回放验证。

构建目录只保存可再生的产物。线下样本和协议证据随本目录提交。实时模式下，逐股原始数据通过回调或 stdout 传给消费者。

## CLI

```sh
./build/doris-stream plan fixtures/szse.json
./build/doris-stream replay fixtures/szse.json
./build/doris-stream doris config.json
```

- `plan` 将固定参考页成员和 SQL 输出为 JSON。启用 L1 时，`sql` 中每张表对应各自的 SQL 列表。在线自适应边界要等实际页样本返回后才能确定。
- `replay` 从 `replay_tables` 指定的本地 UTF-8 TSV 读入，路径相对于配置文件。每张表的文件使用计划要求的列顺序，无表头。它按代码范围和源时间条件筛选，再走实际 Arrow 解析、分组和封包。
- `doris` 接收 `trading_calendar`，使用仓库的 `lv2_snapshot_workspace/src/trading_holidays.json`。默认 `DORIS_STREAM_TRANSPORT=text_fast`，用 `mysql_real_query` 和 `mysql_use_result` 将文本字段解码进逐股定型列缓冲，Arrow 接收缓冲所有权。设为 `binary` 可对照进程内 prepared 路径。设为 `legacy_tsv` 时，`prepared_mysql` 填 `doris_stream_mysql` 的绝对路径。三种模式均通过既有 guard 执行，沿用 `SIRUI_DB_LOGIN_PATH`、`SIRUI_DB_NAME`、MySQL TLS 默认配置和账户 SQL 锁。
- `query_workers` 支持 1–3 个本地 worker，实时上限再取已有账户 `/tmp/sirui-doris-sql-<uid>.json`。该文件的 `limit` 是整个账户的上限，缺省值 2，多个实例均参与同一组 `.slot-<n>.lock`。使用现有账户控制入口调整配额。
- `inflight_bytes` 限制在建查询的工作内存预留，`page_bytes` 限制窗口中留存的列缓冲。`first_row_target_seconds` 可登记首行服务目标，含账户 gate 等待。省略时用同投影单流首行的观测范围生成上界。
- `expected_input_sha256` 按代码传入完整覆盖，成功校验后才发该股封包。指定 `sse_phase` 时校验沪市的 `stock_input_identity`。`pandas_infer_string` 显式选择冻结环境的字符串 dtype 契约。
- `audit_input_multiset: true` 在每股回执中附加 `input_multiset_sha256` 和逐表 `input_multiset_tables`。`expected_input_multiset_sha256` 按代码提供完整签名时自动启用该审计，且在发包前校验。旧 `expected_input_sha256` 仍按原有序契约校验。两种凭证可同时使用。
- `doris-arrow-row-multiset-v1` 将 Arrow 原始字段按列顺序编码。每格先写空值标记，非空值写为定长小端字节或长度加 UTF-8 字节。每行做 SHA-256，排序后全数写入表摘要，重复行保留。表摘要同时绑定列名、Arrow 类型、缺表标志和行数，股级摘要另绑定表名、日期、代码与 `sse_phase`。计算额外使用每行 32 字节的排序空间。
- `resource_ledger` 接收 `path`、`workers`、`memory_bytes`。它使用同一个 `lock`、`state.json`、租约和重股准入字段，可与现役调度器共享。请在外层 guard 中为解析临时内存、消费者持有的数组和下游计算留出配额。

`replay` 和 `doris` 的 stdout 是连续的 `uint64 LE 封包字节数 + 封包`。stderr 每股输出 ordinal、股票代码、字节数、输入 SHA 与是否校验，结束时输出日级完成与计数。消费者仅在退出成功且收到 `complete: true` 后签收全日覆盖。测试样例可将 stdout 重定向到本地临时目录。

## C++ 接口

链接 `sirui::doris_stream`，包含 `doris_stream.hpp`。使用 `Plan::from_json` 解析单日计划，使用 `stream(plan, fetch, consumer, options, ledger)` 逐股消费。内置 `doris_source` 和 `replay_source`，`Fetch` 可注入 mock。C++ 可用 `DorisTransport` 显式选择传输。回调接收三表 Arrow `Stock`，每股数据按源返回行序保留，优先股先按给定次序交付，其余按代码升序交付。空表附有 `missing`，可空整数的旧身份契约由 `promoted_integers` 表达。调用方须在下游资源租约内计入其持有的 Arrow 数组。调用方可以用 `Options::stop` 取消取数。

B2 使用 `input_identities`、`identities_sha256` 和 `opening_envelope`。封包前三段按 order、trade、cancel 写 Arrow IPC。头部是 8 字节 magic、6 字节代码和 LE int64 的日期纳秒。表段均有 LE int64 字节数。`SZPAGES1` 为完整字段，`SZPAGES2` 再加 LE int64 频道行数及每行 5 个 LE int64，`SZPAGES3` 使用冻结的紧凑列投影。下游可直接传 `Envelope::segments`，或按深市 `opening-stock-stream` 自己附已有的 ordinal、内存预估和参数头。CLI 的外层定长封包便于逐个转交。

B1-4A 可用 `sse_input_sha256(stock, phase, infer_string, input_recovery)` 核对冻结沪市原始身份，用 `opening_envelope(..., shpages1, channel_rows)` 发射本次约定的 `SHPAGES1`。该格式使用同样的三表 IPC，频道切片是尾部的 5×int64 紧凑行，语义为 channel、sequence、timestamp_ns、bid_id、ask_id。调用方提供已有频道索引的切片。当前基准中尚无 B1 沪市消费者的可执行解码器，格式仍待与 B1 入口联验。

B3 可直接读取回调中的 Arrow 数组或消费同一封包，无需为每股启动子进程。深市 Track S 可将日级 `l1_trade_counts`（代码到成交笔数）传给 `Plan::from_json`。在线启用 `adaptive_page_size` 时，L1 笔数只决定相对权重。页宽按同表投影返回的行数、字节、首行等待和持续速率调整，同时受交易保护时间、查询截止余量和实际页预算约束。显式设为 `false` 时沿用旧 L1 分页和 `l1_page_budgets`。签名依赖旧页范围内的 NULL 或 NaN 时，复验应沿用该固定分页。

## 复用与资源边界

| 既有入口 | 本目录的用法 |
| --- | --- |
| `doris_select` | 原样编译并调用有界范围 SQL 渲染器 |
| `doris_research_page.cpp` 的 `account_lock`、`account_limit`、`dispatch_limit`、`prepared_environment` | 三种传输共用账户工位、旧独占锁兼容和隐藏口令的登录配置读取，等待工位时支持取消 |
| `trading_window::evaluate` | 查询须在 120 秒预算内避开实盘窗口。连接池于 08:48 起释放空闲连接，09:35 起按需重连 |
| `doris_prepared_mysql.cpp`、`bounded_page_read`、`parse_groups` | 旧传输和回放保留有界 TSV、单线程 Arrow CSV、稳定分组及切片，用作对照 |
| `timestamp_ns`、`schema_for`、`BinaryPage` | 文本与二进制共用数值解析规则、时间纳秒和列类型。两者按同一 SQL 页处理间隙代码、可空整数与 NaN |
| `detail::bisect`、`Plan::table_pages`、`schema_for` | 分页边界、超预算后按代码或时间二分及 Arrow 类型定义 |
| `ResourceLedger` Python 合同 | 同一锁、状态与重股准入协议。C++ 所有者异常退出时由部署侧处理残留租约 |
| `load_bounded_code_range` | 先沿代码二分，单股在显式时间窗内按左后右合并。不可分的页直接报错 |
| `Plan::blocks`、`detail::weighted_width` | 保留优先重股与代码区间隔离，固定模式继续使用原 L1 权重分页 |
| `formal_exactness` 和 `exact_object_hash.cpp` | 复用身份布局和逐单元哈希规则，采用不依赖 CPython ABI 的实现 |

每个实例最多同时持有一个消费窗口和一个在建窗口。共享优先级队列调度窗口内所有表的范围页及二分子页。股票收齐且轮到交付时即可回调。实时调度从单流开始，在同投影、相近页量上用 ABBA 对照聚合吞吐和首行延迟再升档。账户工位、账本可用核数和内存三个条件共同限制并发。预算溢出、重试和延迟劣化会退档。早盘保护期间停止派发、释放闲置连接，结束后从单流恢复。首个致命异常停止派发，并通过 `Deadline` 中断在途连接或旧客户端。

每页最多 100 万行、64 MiB，查询限时 120 秒。二进制模式记录兼容旧 TSV 口径的 `bytes_read` 供自适应分页使用，并以 `binary_wire_bytes` 单独记录及限制二进制行包的字节上界。预算失败丢弃该次结果并把两个子页重新入队。断线关闭连接，下次重试新建连接。价格的 DECIMAL 按十进制原文转 binary64，普通 DOUBLE 使用原生 binary64，FLOAT 和固定小数位的 DOUBLE 保留原客户端的显示精度。Doris LARGEINT 的字符串表示严格检查 int64 范围。时间戳按库中存储的本地时间解释。

三种传输的离线合同测试覆盖按股交付、空值、间隙代码、精确数值和冻结身份。可按 `binary`、`text_fast`、`text_fast`、`binary` 顺序分别启动 `doris-stream-binary-tests`，对照同一合成页的组装吞吐和进程峰值 RSS。Arrow 自身的分配统计不包含文本模式交由 Arrow 持有的 C++ 向量。


## 本地验收记录

Windows x64 使用 MSVC 19.29、Arrow C++ 24.0.0 和 OpenSSL 3.5.7，在 Release 构建上以无 `python.exe`、`python3.exe`、`py.exe` 的 PATH 运行 CTest，2 项均通过。PE 依赖检查覆盖 CLI、测试程序、Arrow、Crypto 及其附带的两份 C++ runtime DLL，Python 导入数为 0。CLI 在错误签名时退出，错误发生在首股时 stdout 为 0 字节。

独立用冻结 Python 路径读取新 CLI 输出，对齐深市 15 张、沪市 3 张 Arrow IPC 的 schema、行序、值和空值。新封包不写 pandas metadata，深市因此与冻结 Python 的成包字节不同。两个新 stdout 文件的 SHA-256 为 `a0d3754617595260843cee2f18d137f114d428dac35cfba7bad9ef32794c04ee`（深市紧凑）及 `6ba9b3387b37070e31850d8462294d21fcaf37ed42e6930341a83c784eb2a225`（沪市）。

自适应分页按当前日观察到的字节和行数调整。冻结样例使用固定页计划，以固定解析时可空整数的 dtype 边界。旧跨日 `page_density_history_path` 文件入口及动态物理页布局仍由原有调用方管理。生产 Doris 全池吞吐、核秒、cgroup 内存峰值和消费入口端到端墙钟在业务联验中测量。

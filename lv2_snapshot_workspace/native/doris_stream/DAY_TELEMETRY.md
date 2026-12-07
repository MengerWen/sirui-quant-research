# P1-E：全天 L2 原生吞吐标定

## 编码前复用评核

目标是测量真实三表全字段读取，不输出任何逐笔、逐股记录，不制作历史缓存。单日覆盖沪深 A 股数字代码区间，按北京时间事件时钟 09:15:00 至 15:00:00（含端点）。不是策略样本试验，`trial_count = 0`。

| 已有函数 / 入口 | 约束与证据 | 本任务决定 |
| --- | --- | --- |
| `plan.cpp`: `Plan::from_json`, `blocks`, `Query::spec/sql`, `detail::bisect`; `../doris_select.cpp`: `select_sql/time_filter` | 单日、显式列、范围页无 ORDER BY；自适应或超限后二分，单股须有时间窗。`tests.cpp` 的冻结 SQL、双二分及预算合同 | 原样复用；独立构造稠密代码区间及全天显式时间窗 |
| `stream.cpp`: `stream`, `PageWork::execute/take/advance/retry`, `PageCursor`, `adaptive.hpp`: `PageSizer/Concurrency` | 双消费窗口、共享 SQL gate、自适应密度与并发、失败页丢弃、完成股票只交付一次；`adaptive_tests.cpp` | 原样调度；极薄可选的页完成遥测回调，区分每表、每市场取数成本；不包装 `Fetch`（否则丢失 `LiveFetch` 自适应识别） |
| `mysql_pool.cpp`: `Gateway::read/admit/window`, `TextCursor::read`; `deadline.hpp`, `idle_pool.hpp` | 共享账户 SQL slot、120 秒截止、交易时段、默认 text_fast；有界连接池；不写数据文件 | 原样调用 `doris_source`，固定最多 2 worker、正常预算，不另设账户 SQL gate |
| `text_page.cpp`: `TextPage::append/finish`; `binary_page.cpp`: `BinaryPage::append/finish`; `stock.cpp`: `schema_for/parse_groups`; `cell_parsing.hpp` | 严格数据类型、NULL、北京时间纳秒，内存 Arrow 列，行/字节预算，按代码路由；`binary_tests.cpp` | 复用默认完整投影及 Arrow 时钟数组；不另外解码、缓存或重读 |
| `cli.cpp`, `stock.cpp`: `opening_envelope`; `identity.cpp`: `input_identities/input_multiset_identities` | 既有业务原始封包和逐股签名 stdout/stderr 不满足零落盘遥测要求 | 不调用、不增加输出封包模式；独立轻量 CLI，仅完成后 stdout 聚合 JSON |
| `ledger.cpp`: `ResourceLedger/scope_memory_headroom` | 可选跨消费者资源租约、scope 内存余量；`tests.cpp` 验资源释放 | 仅使用 guard 独占任务和内置 scope 准入；无额外资源账本 |

16 核 / 100 GiB 预算：最多两条 SQL，沿用 64 MiB/100 万行查询硬预算，768 MiB 窗口与 384 MiB 在建查询预算；消费线程按列扫描两时钟，不保留输入。累计 drain（含增量解码）、group、parse、consume 与总墙钟分别计时。并发阶段及增量解码重叠，不能简单相加。仅写单日聚合 JSON 与外层 guard 回执；本地测试使用合成数据，真实三表只驻公司服务器进程内存。

## 执行入口及口径

`doris-day-telemetry YYYY-MM-DD <trading_holidays.json>`，只能执行 Dev 日期（不晚于 2025-09-30）。只用 `text_fast` 实时入口，最多两条共享 SQL，不接收原始输出路径、不接受替代传输或用户自定义 SQL。错误仅输出失败标记；Linux 禁止进程内存 dump。须经 `run_guarded.py` 运行并遵守冻结窗，guard `memory.peak` 独立于 CLI 自身 `getrusage` RSS。

- 代码口径：XSHE `000001–009999`、`300000–309999`；XSHG `600000–605999`、`688000–689999`。这是稠密代码区间扫描，非按当天仍上市的证券列表过滤。沪市沿用 `formal_sse_inputs.COMPONENTS`，深市 30 段按深交所《证券代码区间表（2024年12月修订）》创业板股票/存托凭证区间；不含北交所、B 股、ETF 和其他产品范围。共有 27,999 个候选号码，空号照样完成并计入候选覆盖数。
- 沿用默认完整字段投影（order/trade 各十列，cancel 八列）；不同的窄投影不能直接比较其吞吐。现有范围 SQL 只支持秒级排他上界，为纳入收盘整秒，查询至 `<15:00:01`，消费者严格排除 `data_time > 15:00:00` 的分数秒记录，并单列 `event_outside_window`。传输成本含该极窄的过取；`rows` 是严格窗口计数，`scanned_rows` 同 `stream.retained_rows` 对账。
- `received_non_null_fraction` 仅表示非空；`received_same_day_causal_fraction` 表示同日且 R≥E；`received_in_window_causal_fraction` 另要求 R≤15:00:00。NULL、跨日、R<E、R=E 分开统计（跨日与 R<E 可能重叠）。R=E 不证明实收时钟来源独立，不用事件时钟补缺。分位数为同日非负时差的固定直方图区间（上界包含，首箱精确零），非精确分位值；空分母报 null。
- 每表/市场的 `query.metrics` 含失败重试和预算终止尝试；其中 `bytes_read` 是 TSV 兼容计量，`text_wire_bytes` 为网关估算的 MySQL 行包字节，不含连接/TLS 等协议外开销；`retained_rows` 是查询层暂存量，窗口内存回退重读可能使其大于最终消费量。`query_tasks` 与宽度统计每个任务一次（重试不重复宽度），SQL 次数计全部尝试。`sql_budget_splits` 与总 `stream.splits` 的差额为窗口内存回退次数。
- `parse_seconds` 在 `text_fast` 路径为零，不代表解析无代价，解析已融合到 `drain_seconds`；`group_seconds` 单列 Arrow 缓冲封装。消费耗时单独记录。所有输出只有日、表、市场粒度的聚合计数和时间，不记录证券、行、原始时戳、序号或哈希。

# 深市 344 列生产极速模式 v1

| 入口 | Arrow IPC 顶层字段，按输出顺序 |
| --- | --- |
| `opening-four-sources`、`opening-four-sources-parallel-iceberg` | `factors`、`proxies`、`order_maxima`、`matching`、`f40_matching_edges`、`cancel`、`depth` |
| `opening-four-sources-fast`、`opening-four-sources-fast-parallel-iceberg` | `factors`、`proxies`、`cancel`、`depth` |

四个入口都接收原始三表封包和相同顺序的 47 个冻结参数。极速模式供消费四个正式来源的调用方显式启用。B2 当前解码器要求七字段协议，继续使用原入口。

```text
szse344_page_probe opening-stock-stream <workers> <bytes> [final_workers] [parallel-iceberg] [production-fast]
```

`parallel-iceberg` 与 `production-fast` 两个尾标可交换位置。请求还可在 NUL 分隔的 47 项参数尾部携带 `production-fast`，单独为该股启用；它可与 `allow-heavy-overlap`、`allow-early-bbo` 同时携带。并行仍由原来的字节预算、请求标记和空闲工位决定。`SIRUI_SZSE344_TRACE_PAGE_COST=1` 同时追踪两种模式。

## 复用和输出范围

| 函数 | 本阶段的用法 |
| --- | --- |
| `run` | 共用 Arrow 校验、按 `(channel_no, seq)` 逐表排序和归并、开盘事件裁剪、回放计划及 IPC 编码。 |
| `encode_scored_orders`、`prepare_opening_prestate` | 共用前态、打分和正式来源构造。极速模式向 `opening_scored_orders` 传 `evidence = nullptr`，省去匹配审计和 F40 已选边的证据拷贝。打分所需的匹配及用途因子所需的撤退记录照常计算。 |
| `reduce_opening_proxies`、`encode_opening_auxiliary` | 保留共识、上下文、窗口、用途、撤单和深度归约。四来源分别含 130、142、48、24 个因子值。 |
| `opening_attribution`、`source_rows` | 旧路径照常生成三张审计表。极速路径省去逐单最大值 SHA-256、匹配审计与 F40 入选边构表和序列化。 |
| `StockStream::execute` | 共用请求帧、内存准入、借核、输出帧和错误回传。按进程选项或逐股尾标选取对应入口。 |

对同一股有效输入记录的重排，规范排序会复原同一事件序列。同一时间戳由频道内的序号排序。回放要求开盘事件位于同一频道且序号严格递增。离线验收覆盖完整记录集合内的行置换；源记录缺失、内容变化及重复事件键仍按原有输入合同处理。

## 离线验收方法

[独立 C++ 回归](../../../experiments/szse344_cpp/tests/s3a_production_fast_check.cpp) 读取真实探针产生的 Arrow IPC，逐字段核对嵌套 schema、字段和行顺序、整数、别名、空值及每个浮点值的 64 位表示。完整响应还核对逐单最大值和 F40 入选边，匹配审计中的计时字段用于性能观察。测试用固定随机种子逐表重排同股订单、成交和撤单，覆盖 `SZPAGES1` 与 `SZPAGES3`、串行与并行四种入口、旧股票流调用和新尾标组合。单进程计时采用完整、极速、极速、完整的交替顺序，从原始封包传入到结果 IPC 返回。

复验沿用 `scripts/probe_szse344_cpp_pages.py` 登记的 Arrow、OpenSSL、冻结 SVML、LSAP、PocketFFT 和 ILP64 OpenBLAS 编译输入。探针和测试按 `-O3 -std=c++20 -fno-fast-math -ffp-contract=off -Wall -Wextra -Werror` 启用 `SZSE344_OPENING_CANDIDATES`、`SZSE344_F40_MATCHING`、`SZSE344_DEPTH_SVML`、`SZSE344_OPENING_PHASE`。测试链接原生页面共享库和 Arrow 后运行。命令末尾可追加基线探针的绝对路径，用于对照旧股票流。

```bash
env -i PATH=/nonexistent /absolute/path/s3a_production_fast_check /absolute/path/szse344_page_probe
```

## 本地结果

在 `SiruiGuardA3Systemd`（Debian 12、GCC 12.2、Arrow 25、OpenSSL 3）完成严格编译、链接和回归。GCC 12 对未修改的 `opening_candidates.cpp` 报出 AVX-512 内建头文件的 `maybe-uninitialized` 诊断，仅该编译单元禁用此诊断。页面入口、股票流、CLI 和回归测试使用上列严格参数，零告警。页面共享库、探针、测试程序及基线探针的 `ldd` 与 `readelf -d` 均无 `libpython`。回归与其探针子进程在 `PATH=/nonexistent` 下退出 0，子进程按测试需要额外打开页面和评分阶段追踪。

密集匹配夹具含 9,218 条委托、3,072 条成交和 6,144 条撤单，完整响应含 3,072 条 F40 入选边。四来源的 344 个因子值及其余字段逐位一致。测试覆盖密集和稀疏输入，分别有 32 和 344 个缺失因子值。两种封包各以两个种子打乱三表，四种模式均通过。四种历史股票流用法与 `6299d3d31` 探针逐字段一致，匹配表的运行计时字段除外。

| 单核合成股票日 | 完整 → 极速 IPC 字节 | 完整 → 极速墙钟中位数 | 配对节省中位数 |
| --- | ---: | ---: | ---: |
| 密集匹配 | 183,720 → 29,136（−84.1%） | 159.835 → 153.590 ms（−3.9%） | 8.441 ms |
| 较小匹配组 | 174,504 → 29,136（−83.3%） | 62.077 → 58.404 ms（−5.9%） | 3.008 ms |

每组计时 10 对，使用同一进程、同一输入和同一组参数。在密集夹具的一次完整 CLI 追踪中，逐单最大值构造耗时 3.050 ms，匹配证据构造耗时 0.617 ms，极速路径的两个阶段均未执行。初次四核密集夹具试跑的中位数为 150.702 → 151.385 ms，单股墙钟收益受运行条件影响。

本地合成股票日结果只覆盖离线协议与逐位一致性。真实全池、Doris 补读耗时和全期墙钟由后续生产验收测量。

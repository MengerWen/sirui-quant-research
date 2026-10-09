# 后续任务的取数与计算规约

所有新建或续跑的公司服务器计算任务执行本规约。目标是在固定 16 核、128G 账户配额和公司 IT 查询要求下，减少重复取数、SQL 开销及客户端处理成本。源码分发、服务器位置和数据安全继续执行根目录 `AGENT.md`。

## 共同方式

1. 任务开始先列出真正需要的表、字段、股票池和时间窗。SQL 使用单日 `date = …`、互不重叠的代码区间和必要的时间条件；排序、股票池过滤、聚合及计算在 Python 中处理。原始公司数据留在公司服务器。
2. 后续 L2 任务使用 `QueryPlan.for_research`。每个代码段从 80 个代码开始，用已返回页估算下一页宽度，目标约 80 万行或 48 MiB，最多 512 个代码；硬上限为单 SQL 100 万行、64 MiB、120 秒。80 是起始样本宽度，实际页宽随密度变化。
3. 达到行数或字节预算后，终止该次读取并丢弃该次 SQL 页，按股票池二分重读；只交付完整页。单只股票仍超预算时停止，要求任务配置更短的显式时间窗。查询超时和其他错误直接失败，不能无上限重试。失败尝试也计入查询次数和传输量。
4. 同账户的公共范围页读取一次只发一条 SQL，使用 `/tmp/sirui-doris-sql-<uid>.lock`，不能为不同任务换锁名。4 线程 Arrow `read_csv` 解析完整有界页，parser block 为 4 MiB，再用本地哈希分组保留每股输入行序、列类型和重复行。`side` 等源字段保留，交易所差异交给已有事件规范化处理。
5. 预取和计算可以重叠。父进程同时持有的消费页、预取页和在建页合计最多两页；计算进程、IPC 队列与解析副本另计入内存。使用 scheduler 的字节准入和全 scope 内存证据，不能把 Queue 的项目数当作总内存预算。
6. 混合取数计算阶段的起始配置为 parser 4 线程、计算进程最多 12 个、各进程内部线程 1；纯计算阶段可在总 16 核预算内调整。该分配是配额设计，不是所有模型的已测最优值。新增模型须用代表样本验证进程数、队列和吞吐，不能直接按整机核数开并发。
7. scope memory.max 100G，监控整个进程树；热数据、字节码和频繁更新的进度用内存或经检查的本地暂存，持久结果和恢复点存 S3。复用已验收结果时核对代码、数据范围、配置、契约版本和文件哈希，不能只看文件存在。
8. 每个阶段启动前估算能否避开北京时间 08:50–09:35。SQL 入口连同 120 秒预算留出余量，纯计算任务自己安排阶段与检查点；跨窗任务必须在 08:50 前结束阶段或保存后停止，09:35 后再恢复。单靠查询网关不能让训练自动避开早盘。
9. 记录实际完整调用耗时、drain、parse、grouping、查询次数、返回/保留/丢弃行和字节。默认 buffered 路径能分开测这三段；增量解析的 parse 与 drain 重叠，不能把它们强行相加。RSS 是主进程指标，总内存以 guard 的 cgroup memory.peak 为准。

页宽默认自适应，以减少共享数据库查询次数。完整任务启动前，用代表样本比较页宽和吞吐；自适应没有收益时，可设置 `adaptive_page_size=False` 和经验证的固定 `code_range_page_size`，其余预算与查询纪律不变。较大的固定页仍会在超预算后自动二分。两轮配对样本中，自适应查询次数稳定减少 25%–50%，耗时变化为快 24% 至慢 6%，不能作为所有任务的固定加速承诺。

这些页大小、线程和时间预算是项目实现参数；公司原始要求是单日、分页、简单 SQL、避开实盘时段及账户配额。参数的实测依据见 [2026-10-09 验收报告](../../reports/2026-10/2026-10-09-general-compute-efficiency.md)。

## L2 接入示例

```python
from snapshot.io import DataTimeInterval
from snapshot.query_plan import QueryPlan, iter_raw_day_by_code

day = "2026-06-30"
plan = QueryPlan.for_research(
    day,
    codes,
    tables=("trade",),
    columns_by_table={"trade": ("seq", "channel_no", "code", "qty", "price", "data_time")},
    data_time_intervals_by_table={
        "trade": (DataTimeInterval(f"{day} 09:30:00", f"{day} 09:35:00"),),
    },
)
for stock in iter_raw_day_by_code(plan, arrow_threads=4):
    consume(stock.code, stock.trade)
```

正式并行计算优先用已有 `DailyScheduler`，配置所需消费函数和内存准入。调用 `load_raw_day` 会主动累计完整日，不能用它代替逐页入口。

## 历史入口与其他数据族

`QueryPlan.create` 的非范围排序流保留历史调用兼容性，新增或续跑任务须先接入研究入口。正式面板的 priority_codes、三表并发和相应审计要一并迁移；仅换 page_size 会破坏这些旧参数的契约。

L1 日线、官方快照、证券信息、复权因子等按各自 schema 实施简单取数与客户端处理，并复用账户查询锁、页预算和静默窗口原则。当前 `_doris_daily_bar.py` 的 `MARKET_SQL` 仍含数据库聚合，`anchors/l1_io.py` 仍有历史区间和排序查询；不能原样用于新增计算。迁移须核对退市证券、稀疏 as-of 历史、NULL、整数精度和来源字段。近似分位数改为本地精确中位数会改变指标契约，应单独版本化并验收。

禁止用 parser block、fetchmany 或读取 socket 的小块替代 SQL 分页；这些动作不会缩小数据库返回结果。也不能用放大股票池 IN、ORDER BY、OFFSET 或增加 Doris 查询并发来补偿计算速度。

# 后续任务的取数与计算规约

所有新建或续跑的公司服务器计算任务执行本规约。目标是在固定 16 核、128G 账户配额和公司 IT 查询要求下，减少重复取数、SQL 开销及客户端处理成本。源码分发、服务器位置和数据安全继续执行根目录 `AGENT.md`。

## 共同方式

1. 任务开始先列出真正需要的表、字段、股票池和时间窗。SQL 使用单日 `date = …`、互不重叠的代码区间和必要的时间条件；排序、股票池过滤、聚合及计算在 Python 中处理。原始公司数据留在公司服务器。
2. 后续 L2 任务使用 `QueryPlan.for_research`。每个代码段从 80 个代码开始，用已返回页估算下一页宽度，目标约 80 万行或 48 MiB，最多 512 个代码；硬上限为单 SQL 100 万行、64 MiB、120 秒。80 是起始样本宽度，实际页宽随密度变化。
3. 达到行数或字节预算后，终止该次读取并丢弃该次 SQL 页，按股票池二分重读；只交付完整页。单只股票仍超预算时停止，要求任务配置更短的显式时间窗。查询超时和其他错误直接失败，不能无上限重试。失败尝试也计入查询次数和传输量。
4. 同账户的公共范围页读取一次只发一条 SQL，使用 `/tmp/sirui-doris-sql-<uid>.lock`，不能为不同任务换锁名。4 线程 Arrow `read_csv` 解析完整有界页，parser block 为 4 MiB，再用本地哈希分组保留每股输入行序、列类型和重复行。`side` 等源字段保留，交易所差异交给已有事件规范化处理。
5. 预取和计算可以重叠。父进程同时持有的消费页、预取页和在建页合计最多两页；计算进程、IPC 队列与解析副本另计入内存。使用 scheduler 的字节准入和全 scope 内存证据，不能把 Queue 的项目数当作总内存预算。
6. 混合取数计算阶段的起始配置为 parser 4 线程、计算进程最多 12 个、各进程内部线程 1；纯计算阶段可在总 16 核预算内调整。该分配是配额设计，不是所有模型的已测最优值。新增模型须用代表样本验证进程数、队列和吞吐，不能直接按整机核数开并发。
7. scope memory.max 100G，监控整个进程树；热数据、字节码和频繁更新的进度用内存或经检查的本地暂存，持久结果和恢复点存 S3。执行 commit 单独记录用于审计；缓存身份绑定科学代码与契约版本、输入字段、数据范围、来源更新标志、参数和文件哈希。页宽、路径等执行设置调整后，先验证科学输出等价再复用已有结果，不能只看文件存在。
8. 早盘限制只在执行当天是交易日时生效（见 `AGENT.md`）。新 guard 默认 `--trading-window freeze`：窗口内先等待，scope 建好后预约一对用户 systemd 定时器，每个工作日北京时间 08:50 冻结、09:35 解冻。helper 查官方日历，休市日跳过冻结；解冻始终执行。guard 正常退出或收到停止信号会清理定时器。`--trading-window off` 显式关闭这一机制，不能据此扩大交易时段计算授权。

   - helper 递归检查本 scope 的 `cgroup.procs` 和进程 `comm`，等待 mysql 排空到 08:55；仍在运行的客户端先 SIGTERM，5 秒后 SIGKILL。账户 SQL 锁的可用性不代表没有在途 SQL。08:58 还未达到 `frozen 1` 时记录 `freeze_incomplete` 并继续等待；解冻会取消尚未完成的冻结。
   - 定时器和立即冻结服务用基础解释器加 `-I`，当前服务器为 `/usr/bin/python3.14`，启动时不读取 hdd-store 上的 venv 配置或 site-packages。guard 启动前拒绝不可用或解析后仍位于 hdd-store 的基础解释器，实际路径写入 manifest。helper 在解析 scope 和排空前写 `freeze_started`。
   - 交易日 08:52 后没有当天 `freeze_started`，或 08:57 后没有 `freeze_requested` 时，guard 用独立线程调用相同 helper 逻辑。兜底事件标记 `source=guard_backup`；失败每 30 秒重试，09:35 后停止发起冻结。当天已有结束的冻结区间时不再兜底冻结。09:36 后，本机制区间仍未结束且 `cgroup.freeze=1` 时，guard 兜底解冻；没有对应日志的手动冻结不操作。冻结、解冻线程独立，解冻可以取消正在等待 `frozen 1` 的冻结。
   - `--trading-test-window` 的检查点为覆盖冻结时间加 2 秒、加 4 秒，以及覆盖解冻时间加 2 秒，重试间隔 2 秒；时间和尝试写入 manifest。`--trading-test-skip-timer freeze|thaw` 可测试缺失定时器，`--trading-test-pause-grace-seconds` 可缩短计时恢复上限，均须同时指定测试窗口。测试覆盖不能用于真实早盘窗口内开展验收。
   - 看门狗暂停计算冻结期间的空闲时间，解冻后恢复计时，新 guard 无需为了 45 分钟冻结而把超时提高到 3600 秒。内存事件仍然监控。sentinel 及页读取的共享超时也使用扣除冻结的时钟；研究脚本自己的墙钟截止时间须按报告排查，不能假定全部已支持冻结。
   - 手动解冻新版 guard 的 scope 用 helper 的 `thaw` 动作。先核对目标 unit 和 manifest 日志路径，再从账户运行仓库执行以下完整命令；`unit` 替换成要操作的 scope：

     ```bash
     unit='guard-任务名-标识.scope'
     if [ -n "${SIRUI_GUARD_RUNTIME_ROOT:-}" ]; then
       log="${SIRUI_GUARD_RUNTIME_ROOT%/}/trading-events/${unit}.jsonl"
     else
       log="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/sirui-trading-events/${unit}.jsonl"
     fi
     /usr/bin/python3.14 -I scripts/_trading_window.py thaw --unit "$unit" --log "$log"
     ```

     `thaw` 可重复执行。直接执行 `systemctl --user thaw "$unit"`，或 helper 写 0 后未及写日志时，存活 guard 会看到 `cgroup.freeze=0` 并补记 `source=guard` 的 `thaw_observed`，共享计时随之恢复；`cgroup.events` 尚为 `frozen 0`、请求状态仍为 1 的冻结未完成过程不会被当作解冻。guard 已死时，未结束区间最多扣到计划解冻时间加 15 分钟；旧日志没有计划时间时最多扣 60 分钟。迟到的结束事件不会使运行时间倒退。该上限恢复计时，不能代替实际解冻；manifest 的已确认冻结时长仍保留实际区间。
   - 冻结不释放内存和显存。早盘若有他人要用 A6000，GPU 任务另行错开。用户 systemd 管理器和定时器的生命周期沿用现有账户配置，不修改 linger 或系统设置。
   - 事件日志由 guard 指定路径，manifest 保存冻结区间、冻结总秒数、扣除冻结的运行墙钟时间和 helper 事件，原有资源字段含义不变。guard 被 SIGKILL 时没有最终 manifest，独立解冻定时器仍可执行；helper 发现 scope 已消失时清理自身定时器，最迟在下一次触发时检查。
   - 标准运行使用 systemd。POSIX fallback 用进程组 SIGSTOP/SIGCONT；它依赖 guard 存活。其他平台在 freeze 模式下拒绝启动。
   - 官方日历当前录入 2025、2026 年。2025 只用于交叉核对；2026 全年用于当前和未来运行。尚无已录入官方公告的年份按每个工作日交易处理并警告，禁止用法定调休上班日推断交易日。新年度沪深公告发布后，更新 `lv2_snapshot_workspace/src/trading_holidays.json`，核对来源、交易日列表和边界测试，再分发到服务器。

   手动预约仅用于旧版 guard 启动且仍在运行的任务。先查实际 scope 和下一个交易日，确认没有 mysql 客户端，再预约：

   ```bash
   unit=guard-<name>-<id>.scope
   day=YYYY-MM-DD
   systemd-run --user --unit="trading-freeze-${day}-${unit%.scope}" \
     --on-calendar="${day} 08:50:00 Asia/Shanghai" systemctl --user freeze "$unit"
   systemd-run --user --unit="trading-thaw-${day}-${unit%.scope}" \
     --on-calendar="${day} 09:35:00 Asia/Shanghai" systemctl --user thaw "$unit"
   ```

   旧 guard 的看门狗仍需至少 3600 秒，并检查内部短超时。读 `/sys/fs/cgroup$(systemctl --user show -p ControlGroup --value "$unit")/cgroup.events` 确认 `frozen 1/0`，记录实际时间；任务提前结束或被要求停止时，停掉对应 `trading-*.timer`。

   测试覆盖用 `--trading-test-window <带时区冻结时间> <带时区解冻时间>`，mysql 测试排空预算用 `--trading-test-drain-seconds`。manifest 会标注覆盖；测试仍须避开真实交易日 08:50–09:35，限于本任务新建的 scope。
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

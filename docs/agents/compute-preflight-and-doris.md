# 开发前评核、资源设计与 Doris 共同方式

新写或修改取数、回放、拟合、估计、验证、持久化或调度代码时，执行本规约。在固定 16 核、128G 账户配额、100G guard 上限与公司 IT 查询要求下充分利用可用资源，正确性与效率共同验收。长跑准入/内存/恢复见 [正式运行前验收、内存准入与断点恢复](long-run-memory-recovery.md)，全期速度门与检查缩减见 [速度门与比例原则](speed-gate-and-proportionality.md)，服务器与源码分发仍执行根 [AGENT.md](../../AGENT.md)。

## 开发前的复用评核

1. 先明确输入输出、研究范围、数值精度、时间边界、订单身份、未知状态及随机性契约，确定可核对的参考结果。性能优化保持这些契约；需要改变科学含义时，单独版本化并按任务授权验收。
2. 用 `rg` 搜索本仓库及已登记的相关仓库中的相似功能。详细阅读候选函数的实现、调用链、测试、配置和已有真实运行证据，核对字段语义、边界行为、异常传播、并行能力、内存和 IO 成本；仅找到名称或接口不算完成评核。
3. 在既有任务文档或提交说明中记录函数级复用清单：代码路径与入口、能够覆盖的需求、契约与测试证据、已知性能限制，以及直接复用、扩展或新增的决定。重计算任务在编码前形成该清单，并给出分阶段成本与主要瓶颈的依据。
4. 优先使用已有公共取数、事件规范化、回放、验证、调度、资源准入及持久化入口，通过参数、消费函数或小范围扩展满足新需求。新增同类实现须记录已有实现不能满足的具体契约或实测性能限制，明确公共能力的维护位置，并覆盖差异的正确性验证。
5. 写 PLAN 和评审保存逻辑时，按 [产物生命周期准则](storage-lifecycle.md) 明确每类文件的消费者、全期保留量、临时峰值及阶段清理条件。结果正确、计算快并不意味着应保存所有中间数据；验收同时检查实际输出规模及清理完成情况。

## 资源设计与性能验收

1. 按阶段区分 CPU 计算、取数、解析、汇总、压缩、持久化和等待，先选择合适的算法与数据结构，再设计并发。批量数值计算优先使用已有向量化、索引、精确归约及编译内核；热循环保持列式或数值表示，减少逐行 Python 对象、格式转换和重复扫描。
2. 可并行的 CPU 重阶段以充分利用账户可用的 16 核为目标。按独立股票、日期、订单批次或可精确归约的似然批次拆分工作，优先复用已有 scheduler 和字节准入。股票内的消息因果顺序、模型拟合契约和稳定身份保持不变；随机数绑定稳定任务或订单身份，结果不依赖完成顺序。大型只读输入优先按已有共享方式传递，核对复制、IPC 和队列的总内存成本。
3. 把工作进程、进程内原生线程、解析、压缩及并行阶段的同时核需求计入统一预算，避免嵌套并行超额。账户上已有任务的资源占用同时纳入安排；scope 上限沿用 100G。必须串行的部分记录依赖或瓶颈依据，先检查能否批量化、归约或与独立工作重叠。
4. 完整重计算启动前，在已授权范围内用代表性小样本（含最重的股票）对串行基线与候选并发配置做有界对照，覆盖适用的 4、8、16 核配置，记录样本规模、分区粒度、内存、吞吐及结果一致性。根据实测选择配置，检查规模按 [检查的比例原则](speed-gate-and-proportionality.md#检查的比例原则) 确定；性能探索沿用原任务的查询、存储和执行预算。
5. 逐阶段记录有效墙钟、累计 CPU 秒、平均有效核数、scope 内存峰值、读写量、队列或发布等待，以及交易冻结和其他等待。平均有效核数用该阶段 CPU 秒除以扣除已确认冻结的阶段墙钟计算。并行机会充足的 CPU 阶段应接近用满可用核预算；持续低利用率时定位串行汇总、同步 IO、IPC、负载不均或任务不足，完成相应优化或记录经测量的限制依据。16 核配置须同时有实际核利用率和吞吐证据，可直接取自正式运行记录。
6. 在相同输入和科学配置下核对参考输出：订单身份、覆盖范围、整数计数和离散结果精确一致；浮点归约使用契约明确的误差界并核对拟合收敛标准；固定种子的抽样可复现。正确性检查与包含读取、计算、汇总、压缩、保存、回读及收尾的端到端耗时共同通过后，才验收性能。微基准和局部加速分别标注，完整运行后复核预估成本与实际成本。
7. 提速、优化日期序列任务时，按 [速度门：全期墙钟](speed-gate-and-proportionality.md#速度门全期墙钟) 设定目标和测量。核对相邻日期的供给、计算、发布及资源竞争；重股名单等调度规则按代理量或实测动态决定，不按固定日期写死。端到端包含父入口交接及完整持久回读；各阶段的并发统一计入 16 核、内存和 IO 预算，使用已签收结果恢复剩余日期。


## 共同方式

1. 任务开始先列出真正需要的表、字段、股票池和时间窗。SQL 使用单日 `date = …`、互不重叠的代码区间和必要的时间条件；排序、股票池过滤、聚合及计算在 Python 中处理。原始公司数据留在公司服务器。
2. 后续 L2 任务使用 `QueryPlan.for_research`。每个代码段从 80 个代码开始，用已返回页估算下一页宽度，目标约 80 万行或 48 MiB，最多 512 个代码；硬上限为单 SQL 100 万行、64 MiB、120 秒。80 是起始样本宽度，实际页宽随密度变化。
3. 达到行数或字节预算后，终止该次读取并丢弃该次 SQL 页，按股票池二分重读；只交付完整页。单只股票仍超预算时停止，要求任务配置更短的显式时间窗。查询超时和其他错误直接失败，不能无上限重试。失败尝试也计入查询次数和传输量。
4. 同账户的公共范围页受统一 SQL 并发上限约束，实测默认 **2 条**，计数覆盖同账户全部任务。`/tmp/sirui-doris-sql-<uid>.json` 保存共享上限，原 `.lock` 协调配置变更及旧客户端，`.slot-<n>.lock` 为在途 SQL 保留名额；不能为不同任务换锁名或各设 N 条。`snapshot.account_sql.configure_account_sql` 等当前 SQL 排空后原子更新配置，后续调用读取同一上限。4 线程 Arrow `read_csv` 解析完整有界页，parser block 为 4 MiB，再用本地哈希分组保留每股输入行序、列类型和重复行。`side` 等源字段保留，交易所差异交给已有事件规范化处理。
5. 预取和计算可以重叠。父进程同时持有的消费页、预取页和在建页合计最多两页；计算进程、IPC 队列与解析副本另计入内存。使用 scheduler 的字节准入和全 scope 内存证据，不能把 Queue 的项目数当作总内存预算。
6. 混合取数计算阶段的起始配置为每路 parser 4 线程、各计算进程内部线程 1；2 路取数时计算进程最多 8 个，1 路时最多 12 个。纯计算阶段可在总 16 核预算内调整（取数路数设 0）。该分配是配额设计，不是所有模型的已测最优值。新增模型须用代表样本验证进程数、队列和吞吐，不能直接按整机核数开并发。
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

L1 日线、官方快照、证券信息、复权因子等按各自 schema 实施简单取数与客户端处理，并复用账户查询锁、页预算和静默窗口原则。当前 `_doris_daily_bar.py` 的 `MARKET_SQL` 仍含数据库聚合，`anchors/l1_io.py` 仍有历史区间与排序查询——**新计算与重算模块不得直接复用其区间/排序 SQL 模板，也不得在下游评价阶段直连调用**；迁移须核对退市证券、稀疏 as-of 历史、NULL、整数精度、显式布尔/数值类型解析（严禁对字符串 `'0'`/`'1'` 直接 `astype(bool)`）和来源字段。近似分位数改为本地精确中位数会改变指标契约，应单独版本化并验收。

在离线参考数据缓存拉取阶段（仅限 `fetch` 落入 `anchors/raw/reference/`，下游只读缓存），交易日历、股票基础信息、日线、复权与 ST 沿用 `因子/algobench/src/algobench/anchors/l1_io.py` 从同一 Doris 实例的 `l1` 库执行 `SELECT`（不触碰 L2 三表；米筐 rqdatac 保留为回退数据源）。reference cache 的每个 batch manifest 必须记录实际 provider；正式 Doris L1 值为 `DorisL1`。一次 fetch 为所有新 shard 冻结同一个 `fetched_at`，preflight 若发现跨生成日混合即 fail-closed。provider 或 cache 目录变化不参与正式因子列命名。

服务器 Doris 的 naive `data_time` DATETIME 已实测为交易所北京时间裸值：naive 值原样解释，tz-aware 值转换到 `Asia/Shanghai` 后去时区。`seq` 是 channel 内因果顺序，`data_time` 仅用于交易窗口和自然时间差；禁止对 naive 北京时间再次做 UTC→上海转换。

多日列表必须来自研究配置、RQData 或交易所日历，并在进入网关前展开为精确日期；不能从 Doris 发现日期。

禁止 `SELECT *`、日期范围或日期列表查询、批量导出数据库，以及把 Doris 原始 `order`/`trade`/`cancel` 行缓存为 Parquet。快照、生命周期、因子面板、可用性清单和报告属于可复用的中间产物，可以写入 `SIRUI_OUTPUT_ROOT`。预取、解析与计算通过有界页和内存准入衔接，不能把整日数据全部读入内存后再启动计算。

禁止用 parser block、fetchmany 或读取 socket 的小块替代 SQL 分页；这些动作不会缩小数据库返回结果。也不能用放大股票池 IN、ORDER BY 或 OFFSET 来补偿计算速度。SQL 并发只能在账户共享上限内使用；提高默认上限须逐档实测并证明输入逐位一致，不能绕开公共网关或按任务叠加额度。2026-10-26 的 H1 三认证日依次测试 1、2、3 条，三路相对双路缩短不足 10%，因此默认采用双路，详见[实测报告](../../reports/2026-10/2026-10-26-factor-computation-speed.md)。

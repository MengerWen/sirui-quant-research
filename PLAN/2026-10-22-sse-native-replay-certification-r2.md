# 沪市原生回放第二轮认证执行计划

**目标**：只在 wenjie 对指定 13 日、600/601/603/605/688、开盘前至 09:35 排他截止完成 W1–W7。正确性不设速度门；单项缺输入、单股失败分别登记，其余继续。wangly 不访问。

**执行约束**：共享 main；每次提交前 fetch、快进，只暂存本任务文件。发布后核对 GitHub 祖先关系、wenjie main/HEAD/工作区/进程引用，再用默认环境和 run_guarded.py（1600%、100G、swap 0、交易窗口 freeze）执行。主会话原始日志已确认 gpt-6.1-sol / xhigh；不启动辅助模型或子代理。不改指定回放文件；开始和结束比较上一轮 Git blob 清单及工作区内容。

## 输入、补取及空间

上一轮 input-audit.json 的 SHA-256 固定为 1504ea32f14444066c7c06ad3af1079c5877fb19b24fd0b3fc95af0cc982ee6a。复用 39 个 manifest 的准入结论；每次把三表分片读入本轮热工作集时调用 audit_sse_native_certification_inputs.read_verified，任何哈希冲突立即停止整轮。三表不新增持久副本。

先 DESCRIBE l2.official_snapshot_history_raw，必要时 DESCRIBE l2.snapshot；元数据命令无日期过滤，实际 SELECT 每条均单日、代码区间、显式时段。优先直接补取历史表最新价及累计值，09:25–09:30 取十档；历史表无最新价时改用 snapshot，09:30 部分同时取十档，逐行验证十档及累计值后才合并最新价。不把三表价格冒充外部最新价。SQL 只取数，不 ORDER BY、OFFSET 或聚合。复用 QueryPlan.for_research、snapshot.io 有界页、账户 SQL 锁、四线程解析和超预算二分；初始 80 代码，按实际返回量调整，最大 512、100 万行、64 MiB、120 秒。

10-14 登记的 416 个快照分片实际为 122,481,927 字节、2,972,194 行，约 41.21 压缩字节/行。两段各按同等行数估算，共约 594 万行；按 9 列完整投影估计约 263 MiB，再为字段差异、较密竞价帧和重试留余量，预计 512 MiB，新增快照输入硬上限 1 GiB。保存在新任务目录 `/home/wenjie/hdd-store/outputs/sirui/sse-native-certification-r2-20261022/supplement`，不覆盖旧缓存。逐页登记表、列、日期、时段、查询和返回行字节、文件 SHA。保留到认证验收，最晚 2026-10-29 复查；报告建议验收后保留 manifest 和身份、删除可重取的正文，实际删除另按授权执行。

认证派生产物上限 256 MiB：股票日收据、字段比较计数、分层、最多每类 20 个样本、身份和运行证据。逐日热工作集 `/tmp/wenjie-sse-native-certification-r2-20261022` 上限 4 GiB，内存和 tmpfs 合计受 100G guard；默认环境另沿用已有不超过 8 GiB 的热环境。个人 ext4 仅代码及报告预计不超过 10 MiB。现场个人配额占用 6,576,108 KiB / 10,000,000 KiB，余量约 3.26 GiB；wenjie 没有其他业务计算，其他任务预计新增 0。S3 当前配额/摘要须现场核验，不能把历史值或 S3FS df 当作可用量；先完成有界核验，再准入新增数据。最坏持久新增 1.25 GiB，加压缩发布的一个有界页；临时数据按日到期。

## 函数级复用决定

|函数/模块|已核对契约、测试和实测|决定|
|---|---|---|
|audit_sse_native_certification_inputs.read_verified / remove_restored|可读冲突直接失败；8 项准入/删除测试；上一轮 1,044 分片 188.774 秒|直接复用单片校验，不重跑整体验收|
|sse_original_v2_replay.stage_inputs / sse_original_v2_pages.stock_group|原函数复制并读取分片，带代码谓词；10-14 双顺序行值完全一致|按日一次校验和热复制后读取；避免每股从 S3 重读；由独立驱动保证 4 GiB 边界|
|szse_quiet_snapshots.snapshot_gateway / read_snapshots、snapshot.io.load_table_code_range|显式临时 schema、QueryPlan、账户锁及四线程解析|复用网关结构，新增历史表列名和整数时刻映射；不改公共三表配置|
|certify_native_replay_foundation.offset_fit / diagnose_szse_snapshots.align_positions|训练仅看成交区间，奇偶三秒格；latest 必须外部提供|直接复用固定偏移与区间方法；另写预登记整秒窗口范围交集，不看盘口拟合|
|sse_original_v2_snapshot_audit.audit_stock / SnapshotCutAudit|10-14 共 2,972,194 快照，16 worker 779.518 秒、6.016 GiB 峰值；43 个无原生股票日和四个案例|复用历史逐股耗时排序和身份对照；本轮重新算存在性，不把历史结论计入本轮|
|SSEOrderBook / reconstruct_sse_orders / build_event_prestate / build_depth_checkpoints|逐行阅读沪市路径、ObservedOrder 和 LogicalOrder 字段、34 个前态列及 FIFO/公式；原生规则和前态测试|只作被测对象；额外独立标准库账本不得导入上述模块或项目依赖|
|sse_visible_v3.public_order_facts|quantity/has_add/initial_quantity/display_price/execution_price/first_time/initial_end_seq/complete 的结构|仅认证对应公开字段，不调用评分或适配器|
|run_guarded.py / server-env.sh|100G、1600%、交易窗口自动冻结、CPU/内存/IO 证据|直接复用；真实业务和合成测试只在 wenjie|

## 实施与验收

1. 保存模型、源码、输入收据和服务器现场身份；核对存储及进程引用。发布计划和补取脚本，wenjie 同步后查询 schema、取两段外部快照，逐页复用，累计对齐情况独立登记。
2. 新增纯标准库独立模块：直接从原始三表去重、标准化，构造数量账本、价格时间 FIFO、十档、公式与闭合事实。用 AST 白名单及无动态导入检查证明隔离。新增驱动模块调用生产接口并逐字段比较。合成用例覆盖部分成交、吃空后余量、FIFO、竞价、N、取消和截止闭合；不得为通过用例修改受保护模块。
3. W2 一条消息可累计多个违反项；连续竞价的 B/S 成交检验最优/FIFO，N 在交易时段单列为竞价式双限价事实，并报告 W6。独立账本可继续记录已不可用股票日；严格生产路径失败后只比较可取得的前缀，后续不冒充已认证。W1 的全量代数守恒仍可独立计算。
4. W3 以 top_n=10、lookback=1000ms 认证 34 个实际列；生产默认证据窗口只输出 09:30–09:35 的动作行，开盘前用于恢复盘口且不种入最近成交。成交两个 action leg 分别比较。build_depth_checkpoints 为逐事件后态；一秒网格显式用 searchsorted(side=right)-1 取不晚于网格的最后后态，独立核对来源时刻和八个两档字段。
5. W4 累计量、累计笔数、外部最新价分别计不等及无法比较数；不匹配外部行不合并。零成交快照可做空成交区间存在性，主偏移拟合沿用有成交三元组的原标准，单列 no_training。固定偏移无公共交集照实计 no_fixed_offset。整秒辅助范围为各训练成交区间与 [S+d,S+1s+d) 有交集的 d 范围之交，奇数格候选后态在成交区间和时间窗口内枚举；相同盘口状态去重，唯一和多状态子集分开。区间存在性另列。
6. W5 独立数量、首次公开、最深价及初始成交终点逐订单比较；完整闭合证明与生产字段分别登记，未知不强填。从当日完整缓存三表求截止前各通道最大原生序号，后续消息可来自同通道其他股票；不读取截止后的消息。W6 六类逐日期/板块计数、每类最多 20 个含前后买一卖一的事实样本。W7 四案例保留首个失败位置、最小消息片段与盘口，不修实现。
7. 先运行代表股票的有界 1/4/8/16 worker 一致性与耗时检查，再以 16 worker 一股一日运行，按历史耗时降序派发；进程内线程 1。逐日持久恢复点，不持久完整订单或逐事件状态；记录有效墙钟、总 CPU、平均核数、吞吐及最后五分钟 CPU。
8. 归并 29,622 原生股票日及 43 个集合差，逐身份对照 10-14 原收据；逐项报告通过、不等、不可用或缺输入阻塞，未执行不能记零。交付五项开头、取数统计和四项发布状态。验收后检查本任务热目录身份及运行引用，单独删除并保留收据。结束再次核对 protected blob。

W7 源完整性另做四个指定证券日的 Doris 三表只读取数核对：每股每表一条单日、单代码范围、09:35 排他截止的查询，预计 12 条、约 20 万源行以内，单条仍受 100 万行/64 MiB/120 秒硬限额。取与冻结缓存相同的原始列，客户端独立规范化后比较事件集合和身份哈希；不持久原始行，不替换本轮冻结输入。新增只保留计数、查询遥测、哈希及每股至多六条差异消息，预计不超过 256 KiB，纳入原 256 MiB 派生产物预算。查询安排在正式 16 worker 计算结束后，避免四线程解析与 16 worker 重叠；源不可取只阻塞该项，不中断其他交付。有界闭合复现和撤单价格核对复用同一逐日校验/热工作集入口，最多 16 worker，完成后单独清理样本热目录并留收据。

有界复核的复用决定：`inspect_sse_certification_r2_samples.inspect_stock` 复用独立 ReferenceBook 和只读 SSEOrderBook，以签收差异的订单身份定位最后成交与盘口，不重复计算 34 字段长表；`check_source_stock` 复用 QueryPlan、load_table_code_range、canonical_raw 和查询预算，并按缓存内容 SHA 幂等复用来源收据。`preopen_time_page` 复用逐片校验；原 inspect_page 只给全片时间界，不能提供逐证券 09:30 前最大时刻，因此新增两列元数据读取。`snapshot_frame_page` 按 SnapshotCutAudit 的完整源字段重复口径只计去重帧，不重跑回放。元数据读阶段 16 个线程，每条 Parquet 读取关闭内部并行；返回只含时间界和计数，不导出逐笔。闭合、撤单价格、开盘时刻和重复帧证据合计预计低于 1 MiB，纳入 256 MiB 派生产物预算。

连续资源尾窗使用 `record_sse_certification_r2_tail.py` 包装既有认证入口，对 2026-05-06、2026-06-01、2026-06-30 三日作同输入复验，按 0.5 秒间隔读取同一 guard scope 的 cpu.stat，覆盖完整末五分钟。逐股票日除执行时间外的全部收据字段与正式结果精确比较；不新增取数，不改变正式分母。只复制约几十 KiB 的快照目录 manifest，正文仍原位复用；另存三日股票收据、计数和资源记录，预计新增不超过 18 MiB，仍在原 256 MiB 派生产物预算。热工作集仍按日不超过 4 GiB，guard 100G、1600%、线程 1；结束清理复验热目录并留收据。正式 13 日与资源复验的耗时分别报告。

开盘因果截点复核复用 `stage_day`、`load_day`、`canonical_raw` 和只读 `SSEOrderBook`：现有 `ExternalAudit.auction_book` 为 09:30 前最终后态，不能单独证明早于最后源消息的首张竞价快照。因此按 09:25:00 和首张严格晚于 09:25 的快照标签分别截取原生前缀；非单调源时刻不重排，记为该项不可比较。每股日一个任务、16 worker、线程 1，继续按历史耗时降序；每片仍验 SHA，只保存逐股计数、20 个聚合样本和清理收据，预计不超过 4 MiB。热目录 `/tmp/wenjie-sse-cert-r2-opening-20261022` 仍按日 4 GiB 上限；不新增 Doris 查询，完成后清理。

仅三表哈希失败或必须修改受保护回放才可取得核心证据时整轮停止。脚本错误修复续跑；个股错误和外部输入缺口不停止整轮。

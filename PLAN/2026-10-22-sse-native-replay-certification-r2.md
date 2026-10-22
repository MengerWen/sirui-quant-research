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
6. W5 独立数量、首次公开、最深价及初始成交终点逐订单比较；完整闭合证明与生产字段分别登记，未知不强填。只用截止前本股票同通道消息证明后续，保守处理跨股票未加载的后续消息，不扩展原生取数。此保守选择可能多报末端未闭合，将在报告说明。W6 六类逐日期/板块计数、每类最多 20 个含前后买一卖一的事实样本。W7 四案例保留首个失败位置、最小消息片段与盘口，不修实现。
7. 先运行代表股票的有界 1/4/8/16 worker 一致性与耗时检查，再以 16 worker 一股一日运行，按历史耗时降序派发；进程内线程 1。逐日持久恢复点，不持久完整订单或逐事件状态；记录有效墙钟、总 CPU、平均核数、吞吐及最后五分钟 CPU。
8. 归并 29,622 原生股票日及 43 个集合差，逐身份对照 10-14 原收据；逐项报告通过、不等、不可用或缺输入阻塞，未执行不能记零。交付五项开头、取数统计和四项发布状态。验收后检查本任务热目录身份及运行引用，单独删除并保留收据。结束再次核对 protected blob。

仅三表哈希失败或必须修改受保护回放才可取得核心证据时整轮停止。脚本错误修复续跑；个股错误和外部输入缺口不停止整轮。

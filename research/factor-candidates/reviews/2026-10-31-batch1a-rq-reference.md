# 1a米筐参考数据签收

用户2026-10-31单独授权：仅在wenjie准备沪深申万一级历史月末快照及沪深300日线，现有来源优先复用；先留wenjie，正式D开始后再按既有传输合同传wangly。不查Doris、不计算因子、不操作沪市生产。全期取数已有连接或额度耗尽时停止本子步骤，等全期取数结束。

## 连接与额度检查

12:29:19北京时间，全期首日pilot已完成，现场未见该取数进程。12:30:19检查同账户进程、rqdatac映射及连接，未见米筐同类进程，随后单连接查询额度；12:30:20记录已用33,706,918 B、上限10,737,418,240 B、剩余10,703,711,322 B。额度探针退出后连接结束，未发数据请求。实际下载前再核对；任何同类进程出现即停止参考请求，不终止对方。

## 实施与复用

入口`scripts/fetch_factor_candidates_references.py`只编排既有公共能力：

| 入口 | 已读契约与测试 | 决定 |
| --- | --- | --- |
| `RQDataRequests.request` | 每批前后额度、估算不足拒绝、请求身份及耗时；全期取数首日实测已使用 | 直接复用，参考数据单连接，不修改米筐任务独占代码 |
| `normalize_industry` | 申万一级名称作规范键、保留供应商代码、缺失保留、重复键拒绝；`test_normalization_preserves_missing_and_rejects_duplicate_keys` | 直接复用；不调用会latest回填的`download_industries`/`complete_industry_coverage` |
| `daily_a_share_codes` | 上市日包含、退市日排除，保留后来退市沪深A股；全期取数已验收 | 读取历史月末证券表后直接筛选，不用今天存续名单回填 |
| `SocketBudget/load_paced_client` | 交易日窗口与共享带宽，周末不节流；既有network测试及首日实测 | 直接复用，原生及Arrow线程各1；不做16核测速 |
| `_atomic_write_parquet/_sha256_file/durable_json` | 原子写、逐值持久回读、完整SHA | 直接复用，按月一个Parquet，不按股票造小文件 |

依据交易日历定位2024-01-02之前81个交易日的热身起点，月末快照包含满足首个决策日`snapshot_date < D-1`所需的前置月末。只使用历史`sws/level=1`，无latest回填。逐月历史证券表覆盖沪深，缺少分类保持missing并分月记录。已有10-29行业来源仅复用同一月末、历史模式、键一致且完整SHA通过的记录；其余证券才调用接口。指数固定000300.XSHG，保存open/close和完整交易日日历；T日close仅供下个交易日读取。

## 位置、容量与生命周期

唯一服务器结果源拟为`/home/wenjie/hdd-store/outputs/sirui/factor-candidates/reference/fc-batch1a-rq-20261031-r01/`，供之后1a取数/计算与传输签收使用。初始参考载荷预算32 MiB、约40个月分片和一个指数文件，另有有界日历/请求/manifest；不复制原有行业整库，不生成任何因子值。参考预算已包含全期取数并发准入的1a参考输入预留，不重复计量；启动前读取最新账户摘要和现行capacity-latest重新核对。

临时detached检出仅用于已推送源码运行，拟`/tmp/wenjie-fc-rqref-01a1901c`，上限512 MiB、计入tmpfs及账户内存；沿用共享本地Python环境，不安装。系统盘只放少量控制文件且仍保留1 GiB。任务结束且manifest完整持久回读后清理本任务检出；参考结果留wenjie供D使用，复查2026-11-07。删除参考结果将失去这批原始分类/日线字节，需要重新消耗额度；D开始前不删除。

本地只保存本报告、同名JSON和正式脚本，不下载服务器数值。必要临时材料如有生成，使用`D:/MG/_TaskRuntime/sirui/fc-rq-reference-20261031/`，预算2 MiB，签收后释放。

## 当前结果

准备入口与运行前条件；实际数据签收尚未完成。下载前连接状态以当次现场为准，不能用12:30的空闲状态授权后续并发连接。

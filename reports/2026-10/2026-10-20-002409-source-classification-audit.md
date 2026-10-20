# 002409源表与R_c分类核查

本次核查 `2025-04-02/002409` 的源字段、同源版本及实际分类条件。证据仍严格止于09:35排他截止，盘前输入仅用于盘口初始化；原股票池及未知引用、分类歧义、终端闭合拒绝保持原合同。Task5–7仍以完整普通日和各阶段资源准入为前置。

## 函数级复用与核查方法

| 既有入口 | 本次使用及边界 |
| --- | --- |
| `QueryPlan.for_research`、`build_calibration_query_plan`、`iter_raw_day_by_code` | 直接读取原三表002409窗口输入，保留全部原字段、原生整数、盘前上下文、parser4及账户SQL锁；不增加原始行持久化入口。 |
| `bounded_snapshot_sql`、`Budget`、`query_slot` | 仅用于固定catalog/schema、导入清单和`source_sha256`元数据；继承账户锁、交易窗口、120秒、百万行及64MiB上限。哈希查询没有事件字段，不替代正式三表读取。计账写到本任务热暂存，再原生发布汇总。 |
| `diagnose_source`、`classification_evidence` | 复用三表与规范事件身份比较、公共严格分类、独立数量账本及参考簿完整深度比较；不复制状态机，不指定撤单原因。 |
| `ReplayPlan.from_tables` | 提取实际R_c的原生顺序、成交引用、价格tick及余量条件，只输出布尔值；不保存订单ID、原始消息或候选行。 |
| `ObjectPublication`、`publish_file` | 规范汇总从正式对象接口完整回读核对SHA；日志、元数据、运行身份分别记录。 |

`scripts/audit_open5m_002409_source.py`补充现有诊断未覆盖的源分片逐行身份和原生分支条件。固定单股单日，三表业务读取3条SQL；来源哈希和导入清单共6条元数据查询。预算为384MiB元数据返回、原网关每页64MiB、100G/1600% guard、默认交易冻结和heavy_task锁。单股小负载串行，不把16核上限当实际利用率。

本轮核查产物供源分类判定和恢复使用：S3新增预算8MiB、热暂存32MiB、系统盘新增5MiB；仅保留schema、导入元数据、不可逆源身份、布尔证据和guard。原始L2行只驻服务器内存。复查日期2026-10-27；诊断不构成日期完成receipt或全期冻结包。

## 已核对的源表范围

当前账户可见数据库为`factors/information_schema/l1/l2/mysql`。l2目录52张表已实际取得；核心`order/trade/cancel`的schema和建表定义均已读取。三表只有公开L/M/U类型，没有独立市价子类型、撤单原因或更正指针列；另有`source_sha256`，注释为已验证源Parquet分片的SHA-256。

已检查`ingest_manifest`、`order_rq_received`、`kafka_receive_identity_v1`、`zt_kafka_receive_map_v1`、两张native stock暂存/探针表及`native_snapshot_ingest_manifest`的schema。接收时间表只含原生身份和接收时刻；Kafka映射提供版本及接收身份；native stock表是快照字段及原payload载体，不能据此认定存在这笔委托的子类型或撤单真值。当前目录中没有明确的逐笔委托/撤单更正表。

`l2.ingest_manifest`对该日沪深三表返回6条已加载记录，深市每表各一条；当前可见清单未见第二个深市源分片版本。这只说明当前目录和清单，不证明外部不存在未入库更正。

清单记录源路径为`mydisk1/rql2_tick_l2/date=2025-04-02/event=A/T/D/tick_sz_20250402_A/T/D.parquet`。当前账户没有`mydisk1`对象别名，`/mnt/mydisk1`存在，但逐一核对这三个精确文件均返回不存在。未读取源事件，也未验证导入前schema或整文件SHA；不能把Doris字段清单冒充原文件核验。

最小R_c案例及新增来源检查的Windows回归已通过。实际服务器来源绑定、逐条件分类结果和运行资源按对应回读证据记录；在证据完成前不据此放行完整普通日或Task5–7。

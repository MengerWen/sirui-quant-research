# 2026-09-22 沪市公司源档案可读性与字段核查

本次只读访问公司服务器 `sirui-server`（主机 `dataserver-1`）及研究仓库。服务器版本为 `0cedf22d5d531d6ac3e88e87966d6afae1429c0b`，工作区干净。未调用外部行情，未保存或输出原始逐笔行，未扫描全市场行情或递归扫描大目录。以下数字来自数据库聚合或入库元数据。

## 已确认的结论

1. 公司数据库仍保留普通股票 A/T/D 的来源路径、源 Parquet 哈希、源/目标行数及入库状态。可以把样本订单追到指定源分片。
2. 当前可读的普通股票逐笔表没有 A.TradeMoney、S 产品状态、保护限价、额外原始申报类型或原始全量申报数。`l2.tick` 是三表 UNION ALL 视图，没有独立的原始消息。
3. 本次未读到入库前 Parquet 文件，未核验其原始 schema。因此不能声称这些字段在公司所有存档中都不存在，也不能声称读取一次原始文件就一定能补齐。
4. 缺少原始意图字段不等于盘口无法重建。原生盘口是否准确，应独立用原生 A/T/D、初始化、序号和真实快照验收；原始申报意图要求则需另立字段合同，不能拿有效价格代替原限价并宣称因子语义不变。

## 1. 来源追踪的实测结果

`l2.ingest_manifest` 按市场和事件聚合，沪、深 A/T/D 各有1,630个分片，最早2020-01-02，最晚2026-09-21。此统计证明清单覆盖日期范围，不证明每个分片的上游文件现在仍能读到。

| 来源日期 | 事件 | 来源路径 | 清单行数与状态 |
|---|---|---|---|
| 2024-01-02 | 沪市 A | `mydisk1/rql2_tick_l2/date=2024-01-02/event=A/tick_sh_20240102_A.parquet` | 42,846,353；源/目标相等；loaded |
| 2026-06-30 | 沪市 A | `mydisk2/rql2_tick_l2/date=2026-06-30/event=A/tick_sh_20260630_A.parquet` | 96,680,553；源/目标相等；loaded |
| 2026-06-30 | 沪市 T | `mydisk2/rql2_tick_l2/date=2026-06-30/event=T/tick_sh_20260630_T.parquet` | 77,996,851；源/目标相等；loaded |
| 2026-06-30 | 沪市 D | `mydisk2/rql2_tick_l2/date=2026-06-30/event=D/tick_sh_20260630_D.parquet` | 46,437,592；源/目标相等；loaded |

`source_path` 的数据库注释为相对于已审计归档根的 Parquet 路径；清单本身没有提供当前归档根的绝对地址。

2026-06-30 沪市 A 的 `source_sha256` 是 `cdca04e4e8b83dcc3236ef50196bd0c543d5778e5e576fb511f3c9dfa1e4df93`。600000当天09:35之前4,814条订单均引用该哈希，与清单匹配。

2024-01-02 沪市 A 的清单哈希为 `cd2b678b2044e65a1093fd97e978d8ad17eeb5e5cbe2ca2123c17c4b9aaf8ef0`。本次未重读该 Parquet 计算哈希；数据库里的哈希是入库谱系证据，并非本次源文件可读性证据。

## 2. 原始档案可读性

精确检查结果：

- `/mydisk1`、`/mydisk2`、`/mnt/mydisk2`、`/mnt/mydisk1/mydisk2`不存在。
- `/mnt/mydisk1`与`/home/wenjie/hdd-store/data`当前为空。
- `SHOW CATALOGS`仅返回Doris内部catalog，没有当前账号可见的外部归档catalog。
- 现有配置对象存储客户端执行`mc ls quota/sirui/`返回`Access Denied`。未切换凭证或绕过此限制。
- 只检查了少量根目录与候选路径，没有对磁盘或对象存储做递归扫描。

因此本次没有成功读取上游原始Parquet footer/schema，也没有定位到普通股票逐笔的清洗前StockTick或更完整交易回报。报告的否定范围只限于当前账户可读数据库与本次核查路径。

自主追查所需的后续证据是上述来源分片的当前归档映射及对应入库解析器版本。本次没有从允许读取的数据库元数据与源码找到这项映射，不要求用户代为寻找，也不承诺源分片一定包含所需字段。当前行情读取继续使用既有Doris入口。

## 3. 当前数据库实际提供的字段

`information_schema.COLUMNS`及`SHOW CREATE VIEW l2.tick`实查：

| 对象 | 可用的相关字段 | 明确边界 |
|---|---|---|
| `l2.order` | date/code/data_time/channel_no/seq/qty/price/received_time/side/order_id/ord_type/source_sha256 | 无A已成交量、保护限价、额外原始申报量/类型列；ord_type注释仅称保留供应商编码 |
| `l2.trade` | date/code/data_time/channel_no/seq/qty/price/received_time/side/bid_id/ask_id/source_sha256 | side注释为主动方向；没有原订单价格/类型/原始总量 |
| `l2.cancel` | date/code/data_time/channel_no/seq/qty/received_time/side/order_id/source_sha256 | 无撤单原因与原订单价格 |
| `l2.tick` | A/T/D三表统一列 | 只是视图；T的ord_type写死N；D的price写死0；无S分支，无额外源字段 |
| `l2.ingest_manifest` | source_path/source_sha256/source_date/event/market/target_table/source_rows/target_rows/status等 | event说明仅A/T/D；无原始归档根或逐股票事件完整性证明 |

在当前可见l1/l2列元数据中按TradeMoney、保护限价、原始订单、ord_type和来源路径检索，带`trademoney`的结果来自`cb_md_transaction`。这是可转债数据对象，不能将其字段可用性当作普通沪股已有同等原始源的证据。

另发现`l2.official_snapshot_history_raw`保留交易状态、成交累计值、channelno、多档价格/数量队列、接收时刻、source_object等快照字段；`l2.snapshot`有payload、原始/解码JSON及Kafka谱系。这些是快照证据候选，不是原始订单意图字段的替代来源。其样本覆盖和准确对齐由独立盘口验证检查，本报告没有重复扫描。

## 4. 一个股票日前缀的字段实查

范围固定为`date='2026-06-30' AND code='600000' AND data_time<'2026-06-30 09:35:00'`，只查订单聚合：

| 项目 | 实测 |
|---|---|
| 订单条数 | 4,814 |
| data_time范围 | 09:15:00.000—09:34:59.890 |
| received_time范围 | 09:25:27.342000—09:35:33.643000 |
| ord_type | 只有L一种 |
| channel_no | 只有5 |
| seq范围 | 394,517—3,807,351 |
| 唯一seq数 | 4,814 |

这里确认了两点：第一，`ord_type=L`是当前供应商载荷的实际编码，但缺少上游编码说明，不能把它进一步解释为原始交易指令均为限价。第二，事件时刻截止于09:35的数据包含收到时刻在09:35之后的消息；只限定data_time无法证明实时收到时间边界。

4,814个seq没有重复，只证明该股票A前缀的唯一性。一个频道可能包含其他股票和T/D事件，不能用上述首尾序号差判断丢包；更不能据此证明整个频道连续、S未丢失或所有主动单原始委托均可观察。

## 5. 研究仓库源代码范围

公司行情从已清洗Doris表进入当前项目，相关位置为：

- `/home/wenjie/src/sirui-quant-research/lv2_snapshot_workspace/src/snapshot/io.py:28`：只允许order/trade/cancel，字段白名单自第31行开始。
- 同文件第75—76行：字符串和时间字段处理集合。
- `/home/wenjie/src/sirui-quant-research/lv2_snapshot_workspace/src/snapshot/events.py:22`：构建统一事件，按channel_no/seq排序。
- 同文件第34—47行：order/trade/cancel的归一化；trade/cancel此层side置空，原始received_time也不进入统一事件公共字段。
- 同文件第63行：公共字段映射。
- `/home/wenjie/src/sirui-quant-research/CONTEXT.md:50`附近：执行环境与仓库边界。

本次搜索了受版本控制的ingest/schema/parser/doris文件名，以及README、docs、scripts、snapshot中的rql2_tick_l2、StockTick、TradeMoney、ingest_manifest、归档根等关键词。未发现公司原始Parquet到Doris的入库解析器；已有snapshot归一化器只解释Doris后的映射。不能把这部分代码冒充上游供应商清洗流程。

## 6. 对“不损害原逻辑”的验收含义

准确公开盘口和准确原始订单属性应分别验收：

- 公开盘口：以真实A/T/D驱动簿态，核验开盘初始化、被动成交扣量、主动成交后残量入簿、撤单、序号及快照对齐。该目标可继续用当前公司数据检验，不因某个意图字段缺失而停止。
- 原始订单属性：如果现有因子依赖全成交主动单的原限价、真实申报类型或原始总量，必须找到直接字段或能证明唯一恢复的证据。当前库未提供这些直接字段，上游Parquet尚不可读，验收状态应写“未建立”，不能用成交极值、有效价格或已观察成交量直接替代。
- 字段在当前库缺失，只说明当前读取合同不够；本次没有证实公司所有原始存档都缺失。后续应先定位精确源分片及解析器，仍限定为公司既有数据。

## 7. 当前可读源的限定追查结果

补充检查仍使用`mysql --login-path=l2`，未更换账号、读取系统账号内容或读取Minio底层块。

### 数据库和视图范围

`information_schema.TABLES`逐表枚举当前可见业务对象，只有`factors`、`l1`、`l2`三个业务库；`factors`仅test_table，l1为参考数据。`mysql`中只有user/procs_priv两张系统视图，未读取其内容，不是额外行情源。`SHOW CATALOGS`仅internal，没有可见外部MySQL或文件catalog。

普通股票可见逐笔仍为order/trade/cancel及tick视图。更详细的`cb_order`、`cb_md_order`、`cb_md_transaction`等属于cb对象；虽然其schema含raw_trade_money、raw_order_type、payload等字段，不能据此认定普通股票存在同一份更完整源。当前没有可见的普通股票stock_order、stock_transaction或原始StockTick表。

### snapshot payload的实际schema

`native_snapshot_ingest_manifest`按source_topic/asset_class聚合：

- 股票主题为`MD_L2_SNAPSHOT_SSE`和`MD_L2_SNAPSHOT_SZ`。
- 两个股票主题清单覆盖2026-09-09—2026-09-21，各21条分区入库记录，schema为`native-snapshot-v1`。这不是21个交易日，也不代表2024—2026H1有同源payload。
- 查询600000/2026-06-30未取到snapshot行。
- 在内存读取600000/2026-09-09一条payload的JSON，只输出键名和schema信息：`raw_fields_json`含field_count/fields/topic；field_count为72。解码依据为`MarketDataSnapshotSse`，映射标识为`SSE72_EMPIRICAL_V1`。
- 已命名字段含sequence、msgSeqID、status、phase、timeStamp、receiveTimestamp、numTrades、totalVolumeTrade、totalValueTrade、十档价格数量及委买委卖累计量。位置24—29明确列为unverified_positions，未擅自赋予原始订单语义。

这份快照payload保留的序列和状态字段可以继续用于其实际日期内的快照对齐研究。它不是逐笔原始委托消息，当前命名字段没有提供全成交主动单原限价/申报类型/原始总量；六个未验证位置也不能作为这些字段已经存在的证据。

### 源码搜索范围

本地先用`rg -l`、服务器相同HEAD先用`git grep -l`，限定README、CONTEXT、docs、PLAN、scripts、lv2_snapshot_workspace，匹配`rql2_tick_l2|mydisk2|ingest_manifest|StockTick|TradeMoney|native_snapshot|official_snapshot_history`，均仅命中：

1. `PLAN/2026-07-28-真实报价Tick重新定标至Task17正式计算前实施计划.md`
2. `PLAN/factor_preregister.yaml`
3. `PLAN/L1参考数据切换方案_2026-07-16.md`
4. `PLAN/最初构建因子.md`
5. `PLAN/evidence/quote_tick_source_decision_v1.md`
6. `scripts/validate_preregister.py`

随后只读相关命中内容：均为Doris覆盖、字段合同或注册要求，没有原始归档根、原始StockTick解析器或上游仓库映射。另核对`scripts/bench_parse_backends.py`，它比较的是Doris查询结果的pandas/Arrow解析方式，不是供应商原始行情入库代码。

本次限定搜索范围已经完成，没有找到新增可读的普通股票原始订单源。可继续推进的是现有Doris下的原生盘口验证；对原限价等字段的未满足要求保留明确缺口，不以代理值替代后宣称原逻辑无损。

## 可复现的只读查询

```sql
SELECT market,event,MIN(source_date),MAX(source_date),COUNT(*)
FROM l2.ingest_manifest GROUP BY market,event;

SELECT source_sha256,source_path,source_date,event,market,
       source_rows,target_rows,status
FROM l2.ingest_manifest
WHERE source_date IN ('2024-01-02','2026-06-30')
  AND market='sh' AND event='A';

SHOW CREATE VIEW l2.tick;
SHOW CATALOGS;
```

上述查询读取元数据与清单。报告没有保存实际逐笔记录、payload、凭证或原始行情缓存。

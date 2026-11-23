# LV2 Snapshot Workspace

该项目通过唯一 Apache Doris 网关读取精确单日 Level-2 事件，在内存中重放订单簿并生成
100ms、3s 或其他频率的派生快照。默认登录项和数据库均为 `l2`，分别由
`SIRUI_DB_LOGIN_PATH`、`SIRUI_DB_NAME` 覆盖。

## 数据访问契约

- 生产原始入口只有 `src/snapshot/io.py`；业务模块和 notebook 不接收任意 SQL。
- 研究入口使用 `QueryPlan.for_research`：每条 SQL 指定单日、必要字段及代码范围，
  不写排序或聚合；显式股票池在 Python 中过滤。
- 全天按 09:15–09:30、09:30–10:30、10:30–13:00、13:00–14:00、14:00–15:05
  五个互不重叠的半开区间取三表。该范围覆盖常规竞价消息，不包括盘后定价交易。
- 单 SQL 上限 100 万行、64 MiB、120 秒，账户共用查询锁；超限范围页二分，
  单股仍超限则停止并要求更短时段。完整页以 4 线程解析，排序和分组在内存进行。
- 日期来自配置、RQData 或交易所日历；禁止通过 Doris 查询发现日期。
- 原始三表和标准化事件只驻留内存。允许保存快照、验证结果、查询遥测和报告；详见
  [`docs/storage-boundary.md`](../docs/storage-boundary.md)。

## 环境与安装

从仓库根目录执行：

```bash
source scripts/server-env.sh
python -m pip install -e 'lv2_snapshot_workspace[dev]'
python -m snapshot.cli --help
```

输出默认写到 `$SIRUI_OUTPUT_ROOT/lv2_snapshot_workspace`，临时数据写到
`$SIRUI_SCRATCH_ROOT/lv2_snapshot_workspace`。程序只读取显式配额
`SIRUI_CPU_QUOTA`、`SIRUI_MEM_QUOTA_GIB`，不探测整机资源。

## 运行

单票入口只用于调试：

```bash
python -m snapshot.cli build-day --code 000001 --date 2024-01-02 \
  --grid-ms 100 --prev-close 9.39
```

批量入口按日共享三表读取，并逐股从已配置的参考数据或其缓存取得前收盘价：

```bash
# 明确子集
python -m snapshot.cli build-day-universe --date 2024-01-02 \
  --codes 000001,300750 --grid-ms 100
```

多个日期必须显式列出；`build-range` 仍是单票验证工具，不是全市场生产调度器：

```bash
python -m snapshot.cli build-range --code 000001 \
  --dates 2024-01-02,2024-01-03,2024-01-04 --compare-ref --skip-existing
```

测试不需要连接 Doris：

```bash
python -m pytest tests -m 'not slow' -q
```

真实 Doris smoke/benchmark 只能在另行批准的精确日期、表、universe 和窗口内执行。

## 回放与续用合同

`build_snapshots`、`build_snapshots_from_tables`、`build_day_snapshots` 默认使用
`native-corrected-v1`，要求严格输入与 10000 价格比例。深市先完成主动初始撮合，
再发布留簿余量；成交价来自逐笔成交。正式 `EngineConfig` 和事件前后态入口也采用
相同的正确默认，工作进程保留调用者指定的版本。

原版本只用于显式历史复现：快照传 `replay_version='original'`，正式回放传
`replay_options=ReplayOptions()`。省略参数会使用正确默认；不要把 `ReplayOptions()`
误当成该默认的构造方式。

`sample_times` 可指定同一交易日内严格递增、互不重复的快照时刻。普通网格在源收盘
消息晚于 15:00 时追加其真实时间，不把消息提前到整点。上午、午间、下午、收盘集合
按不同阶段处理。深市集合价不唯一且缺少前收盘参考价时会报错，应提供 `prev_close_i`；
`build-day` 可用 `--prev-close` 或已配置的参考数据取得该值。

沪市输入须具有已核验的原生顺序、A/D 语义和成交方向，回放使用原生剩余簿。
不能把转成深市字段的可见流、缺失顺序或缺失引用视为已认证输入。本次真实全天认证
范围为深市；沪市规则与合成测试通过不等于其真实全天数据已认证。

`--skip-existing` 核对科学源码身份、回放合同、日期、股票、价格比例、档数、网格、
指定采样时刻及已提供的前收盘参考价。缺少身份的历史文件不能直接续用。未知引用、
分类歧义、未闭合截断或撮合规则违规均会拒绝，不返回标为正确的近似盘口。

验收范围与真实数据证据见
[2026-10-19 入口迁移报告](../reports/2026-10/2026-10-19-native-replay-entry-migration.md)。

`snapshot.native_replay` 为辅助消费者提供相同的状态机。algobench 的逐事件最优价、
一秒网格和生命周期报单前盘口，以及 lowlat、clusterlob 的历史盘口，都通过该入口
回放。输入须保留恢复盘口所需的集合竞价上下文。默认一秒网格取截至标签时刻的后态，
clusterlob 的时间持有序列也使用事件后态；报单特征仍读取到达前状态。

本轮真实数据认证覆盖深市常规竞价。沪市全天、盘中临时停牌/临时集合、新股特殊
撮合和盘后定价交易须另行核验。合成插单会改变历史状态，不能混入原生历史认证；
clusterlob 的这类仿真必须显式选择原版本，并单独解释仿真假设。

### 集合竞价单簿计算

在研究仓库根目录运行 `make -C 因子/algobench/native`。可执行文件 `.local-output/native/bin/indicative_auction` 逐行读取 UTF-8 JSON，逐行输出整数价格、可撮合股数与有符号的买卖剩余量。以下一行的结果为价格 90000、成交 100 股、剩余量 0。

```json
{"policy":"XSHG","tick_size_i":100,"bids":[[100000,100]],"asks":[[80000,100]]}
```

每档为整数价格和非负股数。重复价格自动加总。研究盘口使用 `XSHE` 或 `XSHG`，前者遇到多个同等价位须提供 `reference_price_i`。根项目历史盘口使用 `legacy`，可传入非挂单的 `market_buy` 和 `market_sell`。三种规则均独立返回 `price_i`、`matched_vol` 和 `imbalance`。语义错误按行输出 `error_code`，1 表示参数无效，2 表示缺少正参考价，3 表示参考价无法唯一选价，4 表示超出 64 位整数，5 表示无法分配价位缓冲区。JSON 或字段类型错误使进程返回非零。构建的共享库供快照与逐事件校验调用。

### 深市快照时间网格

运行 `make -C 因子/algobench/native snapshot-grid`。独立命令 `.local-output/native/bin/snapshot_grid 100` 输出六段深市快照时间，逐行给出距交易日零点的毫秒数。正常快照构建入口加载同源 C++ 库，补上调用方给定的日期。默认 100 毫秒步长生成 150,003 个时间点，09:25 和 15:00 各对应一个独立撮合点。未安装原生库时自动使用原时间网格实现。

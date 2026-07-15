# LV2 Snapshot Workspace

该项目通过唯一 Apache Doris 网关读取精确单日 Level-2 事件，在内存中重放订单簿并生成
100ms、3s 或其他频率的派生快照。默认登录项和数据库均为 `l2`，分别由
`SIRUI_DB_LOGIN_PATH`、`SIRUI_DB_NAME` 覆盖。

## 数据访问契约

- 生产原始入口只有 `src/snapshot/io.py`；业务模块和 notebook 不接收任意 SQL。
- 每个交易日、每张表只有一条 SQL：明确字段、精确 `date =`、
  `ORDER BY code, channel_no, seq`。
- 全市场整日任务省略 code 条件；子集任务使用完整、显式的 code universe。
- 同日三表顺序抽取，pyarrow 流式解析并全速抽干 stdout；不存在固定 code 分批、动态拆批
  或向数据库传导的消费背压。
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

批量生产入口按日共享三表读取：

```bash
# 明确子集
python -m snapshot.cli build-day-universe --date 2024-01-02 \
  --codes 000001,600000 --grid-ms 100 --non-strict

# 全市场；大规模运行前必须先完成存储容量核算
python -m snapshot.cli build-day-universe --date 2024-01-02 \
  --grid-ms 100 --non-strict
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

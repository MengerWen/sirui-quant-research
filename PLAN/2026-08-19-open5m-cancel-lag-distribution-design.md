# Open5m 沪深 A 股撤单时间差分布研究实施计划

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 使用 2026-01-05 至 2026-06-30（2026 年上半年全部已接受交易日）的沪深 A 股逐笔数据，在严格的 `[09:30:00,09:35:00)` 信息边界内，复用现有生命周期重建代码计算每条窗口内撤单相对原始下单的时间差，并输出 10ms 原生网格的深市、沪市及沪深合计分布与研究报告。

**Architecture:** 复用 `snapshot` 的沪深事件标准化、`QueryPlan`、`DailyScheduler`、`EventWindows` 和 `FormalLifecycleReplay`；新增的研究消费者只从生命周期的 `cancel_events` 派生 `delta_t` 并在股票日内立即归约为 10ms 直方图，不保存原始 L2 或逐订单生命周期。正式运行分为本地实现与验证、服务器沪深 canary、116 个交易日全量运行、原始分布检查点和基于实际结果的报告分析五个阶段。

**Tech Stack:** Python 3.14（服务器统一环境）、pandas、NumPy、PyArrow/Parquet、PyYAML、matplotlib、pytest、Apache Doris 只读访问、现有 snapshot/AlgoBench 调度与生命周期组件、Bash、systemd guard wrapper。

---

## 1. 已冻结的研究契约

### 1.1 研究问题

本研究只回答以下描述性问题：

1. 在开盘后五分钟内完成的订单提交—撤单对，其时间差 `delta_t` 如何分布？
2. 深市、沪市及沪深合计的分布分别是什么？
3. 数据实际呈现出哪些集中、离散或随时间变化的结构？

研报《当大单不再可靠：基于撤单行为的机构交易识别》只提供“观察下单至撤单时间差”的研究思路，不提供本研究的预设峰值、标签或判定规则。

### 1.2 日期、市场和证券范围

- 日历区间：`2026-01-05` 至 `2026-06-30`，即 2026H1 的首个至最后一个已接受交易日。
- 预期交易日：从现有 Open5m `INTERVAL_CONTRACT.json` 接受的 359 日全历史日历中冻结 2026H1 的 116 个交易日。
- 原正式因子输出只有 354 日，因为排除了五个校准日；本描述性研究不读取收益标签，故纳入：
  - `2026-03-23`
  - `2026-03-24`
  - `2026-03-25`
  - `2026-03-26`
  - `2026-03-27`
- 深市 A 股：点时点股票基础信息确认的 XSHE 普通 A 股，代码通常以 `0`、`3` 开头。
- 沪市 A 股：点时点股票基础信息确认的 XSHG 普通 A 股，代码通常以 `6` 开头，包括主板及科创板。
- 排除基金、债券、可转债、B 股、指数及其他非普通 A 股品种。
- 不使用研究期末证券列表倒推历史股票池；每个交易日使用点时点有效证券状态。

### 1.3 时间边界和研究对象

- 信息窗口：`[09:30:00,09:35:00)`，左闭右开。
- 下单与撤单必须都处于该窗口。
- `09:35:00` 及之后事件属于 `future_forbidden`，不得读取或影响结果。
- 研究总体是“窗口内完成撤单的订单—撤单对”，不是开盘订单的完整最终生命周期。
- 因此报告不得把结果表述为“09:30–09:35 所有订单最终何时撤单”。

### 1.4 时间差、计数单位和网格

对生命周期中的每一条撤单消息：

```text
delta_t_ms = cancel_ts - submit_ts
```

- 主计数单位：撤单消息数。
- 同一订单多次部分撤单时，每条 `cancel_events` 分别产生一个观察。
- 时间源：交易所 `data_time` 标准化后的北京时间裸值 `ts`。
- 事件因果顺序：`channel_no, seq`；时间戳相同不等于无因果顺序。
- 原生时间精度：10ms。
- 分箱宽度：10ms。
- 允许范围：`0 <= delta_t_ms < 300000`。
- 不建立 1ms 分箱，也不把 10ms 网格插值为更细粒度。
- 不预设 1 秒、3 秒、5 秒或任何其他特殊时点。
- 不预设 ±10ms、±20ms、±50ms 等峰值窗口。

### 1.5 本研究明确不做的事项

- 不复现研报的 2025 年 7 月图形。
- 不运行现有 490 因子、标签或 IC 评价。
- 不将某个 `delta_t` 事先标记为算法撤单。
- 不做 Bootstrap 置信区间。
- 不做安慰剂时点或随机平移窗口。
- 不做分箱宽度、首次撤单或峰值容差的敏感性分析。
- 不从时间集中直接推断机构身份。
- 不修改历史源码归档。
- 不创建额外本地 worktree。

## 2. 已核实的复用边界

### 2.1 可以直接复用

1. `lv2_snapshot_workspace/src/snapshot/io.py`
   - 唯一生产 Doris 网关；
   - 明确字段、单交易日、结构化半开时间区间；
   - 原始行不落盘。
2. `lv2_snapshot_workspace/src/snapshot/query_plan.py`
   - 每日每张 L2 表只生成一次查询计划。
3. `lv2_snapshot_workspace/src/snapshot/scheduler.py`
   - 日级抽取并发、股票日内存分发、进程池计算、进度与失败记录。
4. `lv2_snapshot_workspace/src/snapshot/events.py`
   - 沪深通用事件标准化；
   - `seq` 排序和 `order_id` 身份分离；
   - Doris 北京时间裸值不做错误的 UTC 偏移。
5. `lv2_snapshot_workspace/src/snapshot/orderbook.py`
   - 沪深订单簿状态机；
   - 沪市主动方委托缺失时支持 `strict=False`。
6. `因子/algobench/src/algobench/event_windows.py`
   - Open5m `[09:30,09:35)` 与 `future_forbidden` 隔离。
7. `因子/algobench/src/algobench/formal_lifecycle.py`
   - `FormalLifecycleReplay`；
   - 订单提交时间、每条 `cancel_events`、撤单顺序和数量守恒；
   - 本研究不得复制其订单—撤单匹配逻辑。
8. 现有 Open5m 日期契约、数据 readiness 和点时点参考数据缓存。

### 2.2 不能直接复用

- 已完成 Open5m 全历史结果：
  `/home/wenjie/hdd-store/outputs/sirui/open5m_count_proxy_bank/open5m_full_history_20250102_20260630_20260808T205904CST_f80a443`
- 该结果有 354 个日级因子 shard，但没有 `lifecycle.parquet`、逐笔撤单或 `delta_t` 分布。
- 其 scratch 已不存在，因此不能通过 scratch 恢复生命周期。
- 490 因子股票日面板不能反推出逐撤单 `delta_t`。
- 正式任务仍需重新读取 L2，但只执行“事件标准化—生命周期—10ms 归约”，不执行因子银行和标签评价。

### 2.3 沪深差异的正确处理

- 深市：`seq` 在通道内排序，`order_id` 通常等于委托序号；取消引用在已有样本中完整。
- 沪市：`order_id != seq`，不得混用二者。
- 沪市即时成交主动单可能没有委托表记录，因此 `trade missing_refs > 0` 是正常现象。
- 本研究不能以 `trade missing_refs == 0` 作为沪市正确性要求。
- 本研究的关键完整性指标是：纳入 `delta_t` 的撤单是否由现有生命周期关联到窗口内、因果上更早的订单提交。
- 不以 `observable_for_lifecycle` 过滤合法撤单；该字段可能因沪市交易对手方缺失而为假，但不影响本订单提交—撤单的时间差。
- `FormalLifecycleReplay` 要求单次输入只有一个 `channel_no`；若股票日出现多个通道，按 `(date, code, channel_no)` 分别重放并在股票日层相加。
- 沪市订单号可能复用是已知待核实项。canary 和全量质量表都必须统计重复提交。发现会改变撤单归属的复用时，停止全量运行并修复共享生命周期层；不得在研究脚本中另写隐蔽匹配器。

## 3. 目标数据流

```text
审核交易日 + 点时点沪深 A 股 universe
                    │
                    ▼
         snapshot.QueryPlan（每日每表一次）
                    │
                    ▼
       snapshot.DailyScheduler 内存按 code 分发
                    │
                    ▼
       snapshot.events.build_event_stream
                    │
                    ▼
     EventWindows(open5m_v1, [09:30,09:35))
                    │
                    ▼
 FormalLifecycleReplay（按 code/channel，复用现有逻辑）
                    │
                    ▼
 lifecycle.cancel_events → delta_t_ms → 10ms bincount
                    │
             ┌──────┴──────┐
             ▼             ▼
      股票日质量记录   股票日/市场直方图 payload
             │             │
             └──────┬──────┘
                    ▼
          日级原子提交 + 运行 manifest
                    │
                    ▼
     SZSE / SSE / combined 全区间归约与报告
```

## 4. 输出契约

### 4.1 日级直方图

每个市场日输出非负整数列：

```text
date: string
market: szse | sse | combined
lag_bin_ms: int64              # 0, 10, ..., 299990
cancel_message_count: int64
```

- 可使用定长 30,000 元素 NumPy `int64` 数组在内存归约。
- 落盘允许稀疏保存非零格点，但最终 aggregate 必须补齐完整 30,000 格。
- `combined` 必须逐格严格等于 `szse + sse`。

### 4.2 日级质量表

至少包含：

```text
date
market
stock_count
channel_count
order_messages_in_window
cancel_messages_in_window
target_orders_in_window
matched_cancel_messages
zero_lag_count
negative_lag_count
off_10ms_grid_count
lag_ge_300s_count
duplicate_order_id_count
orphan_cancel_count
multi_cancel_order_count
trade_missing_ref_count
cancel_histogram_sum
status
```

解释约束：

- `trade_missing_ref_count` 在沪市是诊断项，不是自动失败项。
- `negative_lag_count`、`off_10ms_grid_count`、`lag_ge_300s_count` 必须为 0。
- `cancel_histogram_sum == matched_cancel_messages`。
- `combined` 的可加字段必须等于两市场之和。
- `duplicate_order_id_count > 0` 时必须检查是否影响撤单归属，不得只记录不处理。

### 4.3 全区间产物

服务器运行目录：

```text
RUN_ROOT=/home/wenjie/hdd-store/outputs/sirui/open5m-cancel-lag/<RUN_ID>
SCRATCH_ROOT=/home/wenjie/hdd-store/scratch/sirui/open5m-cancel-lag/<RUN_ID>
```

固定产物：

```text
<RUN_ROOT>/launcher.sh
<RUN_ROOT>/launcher.log
<RUN_ROOT>/launcher.pid
<RUN_ROOT>/formal.log
<RUN_ROOT>/guard_manifest.json
<RUN_ROOT>/progress/scheduler.jsonl
<RUN_ROOT>/progress/completed_dates.json
<RUN_ROOT>/scheduler_manifest.jsonl
<RUN_ROOT>/daily/market=szse/date=YYYY-MM-DD.parquet
<RUN_ROOT>/daily/market=sse/date=YYYY-MM-DD.parquet
<RUN_ROOT>/daily/market=combined/date=YYYY-MM-DD.parquet
<RUN_ROOT>/quality/daily_quality_by_market.parquet
<RUN_ROOT>/aggregate/delta_t_szse_10ms.parquet
<RUN_ROOT>/aggregate/delta_t_szse_10ms.csv
<RUN_ROOT>/aggregate/delta_t_sse_10ms.parquet
<RUN_ROOT>/aggregate/delta_t_sse_10ms.csv
<RUN_ROOT>/aggregate/delta_t_combined_10ms.parquet
<RUN_ROOT>/aggregate/delta_t_combined_10ms.csv
<RUN_ROOT>/report/open5m_cancel_lag_2026h1.md
<RUN_ROOT>/report/figures/*.png
<RUN_ROOT>/OPEN5M_CANCEL_LAG_RESULT.json
<RUN_ROOT>/evidence/SHA256SUMS
```

- `formal-results` 不直接写实体计算结果。
- 完整验收后才允许创建一个易读符号链接：

```text
/home/wenjie/hdd-store/outputs/sirui/formal-results/03_derived_research/
  5m_sse_szse_cancel_lag_20260105_20260630__complete
    -> <RUN_ROOT>
```

## 5. 实施任务

### Task 1: 固化配置、市场和日期契约

**Files:**
- Create: `因子/algobench/configs/open5m_cancel_lag_2026h1_v1.yaml`
- Create: `因子/algobench/tests/test_cancel_lag_distribution.py`
- Reuse: `因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml`

**Step 1: 写失败测试**

测试配置必须固定：

```yaml
schema_version: open5m-cancel-lag-study-v1
study_id: open5m_cancel_lag_sse_szse_2026h1_v1
start: "2026-01-05"
end: "2026-06-30"
factor_window_id: open5m_v1
window_token: win_0930_0935
evidence_start: "09:30:00"
evidence_end_exclusive: "09:35:00"
bin_width_ms: 10
lag_end_exclusive_ms: 300000
markets: [szse, sse, combined]
include_calibration_dates: true
predefined_peak_times: []
```

测试必须拒绝：

- 09:35 后随访；
- 非 10ms 网格；
- 缺少任一市场；
- 非空 `predefined_peak_times`；
- 排除五个校准日；
- 日期上界超过 `2026-06-30`。

**Step 2: 运行测试并确认失败**

Run:

```powershell
python -m pytest 因子/algobench/tests/test_cancel_lag_distribution.py -q
```

Expected: FAIL，原因是配置和加载器尚不存在。

**Step 3: 添加最小配置加载与验证**

实现只解析本研究合同，不修改旧 Open5m 评价配置。

**Step 4: 运行测试并确认通过**

Expected: PASS。

### Task 2: 建立纯生命周期撤单时间差归约器

**Files:**
- Create: `因子/algobench/src/algobench/cancel_lag_distribution.py`
- Modify: `因子/algobench/tests/test_cancel_lag_distribution.py`
- Reuse: `因子/algobench/src/algobench/formal_lifecycle.py`

**Step 1: 写失败测试**

构造包含以下事件的合成股票日：

1. 09:29:59.990 下单，09:30后撤单——不纳入目标订单。
2. 09:30:00.000 下单，09:30:00.000 同时间戳但更大 `seq` 撤单——进入 `0ms`。
3. 09:30:00.010 下单，两次部分撤单——产生两条观察。
4. 09:34:59.990 下单并同窗口撤单——纳入。
5. 09:34:59.990 下单，09:35:00.000 撤单——撤单不得进入。
6. 两个通道——分别重放，最后相加。

断言：

```python
assert histogram.sum() == matched_cancel_messages
assert histogram[0] == expected_zero_lag_count
assert histogram[1] == expected_10ms_count
assert result.negative_lag_count == 0
assert result.off_10ms_grid_count == 0
```

**Step 2: 写生命周期一致性测试**

- 使用同一事件输入调用现有 `FormalLifecycleReplay`。
- 直接展开其 `cancel_events` 得到参考 `delta_t`。
- 新归约器的 30,000 格计数必须与参考 `np.bincount` 逐格相等。
- 测试禁止 monkeypatch 掉现有生命周期并实现另一套订单映射。

**Step 3: 运行测试并确认失败**

Expected: FAIL，原因是归约器未定义。

**Step 4: 实现最小纯函数**

计划接口：

```python
@dataclass(frozen=True)
class CancelLagReduction:
    histogram: np.ndarray
    quality: Mapping[str, int | str]


def reduce_cancel_lags_from_lifecycle(
    lifecycle: pd.DataFrame,
    *,
    date: str,
    market: str,
    bin_width_ms: int = 10,
    lag_end_exclusive_ms: int = 300_000,
) -> CancelLagReduction:
    ...
```

实现要求：

- 从 `submit_ts` 和每条 `cancel_events[*].ts` 计算差值；
- 不读取 `first_cancel_ts` 或只保留首次撤单；
- 不按 `observable_for_lifecycle` 过滤；
- 发现负值、非 10ms 网格或越界时记录并 fail closed；
- 返回的数组必须为 `int64`、长度 30,000。

**Step 5: 运行测试并确认通过**

### Task 3: 增加沪深通用股票日消费者

**Files:**
- Modify: `因子/algobench/src/algobench/cancel_lag_distribution.py`
- Modify: `因子/algobench/tests/test_cancel_lag_distribution.py`
- Reuse: `lv2_snapshot_workspace/src/snapshot/events.py`
- Reuse: `因子/algobench/src/algobench/event_windows.py`
- Reuse: `因子/algobench/src/algobench/formal_lifecycle.py`

**Step 1: 写沪深失败测试**

- 深市样本：`order_id == seq`。
- 沪市样本：`order_id != seq`。
- 沪市成交的主动方引用不存在，但被动挂单及撤单引用存在。
- 断言沪市 `trade_missing_ref_count > 0` 不会排除合法撤单。
- 断言取消引用缺失会进入 `orphan_cancel_count` 并使股票日失败。

**Step 2: 实现消费者**

计划接口：

```python
@dataclass(frozen=True)
class CancelLagConsumer:
    config_path: str
    output_root: str

    def __call__(self, item: CodeDayInput) -> ConsumerOutput:
        ...
```

消费者步骤：

1. 使用 `snapshot.events.build_event_stream` 标准化三表。
2. 使用 Open5m `FactorWindowSpec` 切出 context/evidence/future。
3. 按 `channel_no` 分组。
4. 每组调用现有 `FormalLifecycleReplay`；不复制 `_Ledger` 或取消关联逻辑。
5. 从生命周期 `cancel_events` 调用 Task 2 归约器。
6. 返回小型 histogram/quality payload；不返回生命周期 DataFrame。
7. 释放股票日事件和生命周期对象。

**Step 3: 验证沪深订单簿适配未被修改**

Run:

```powershell
python -m pytest lv2_snapshot_workspace/tests/test_orderbook.py 因子/algobench/tests/test_formal_lifecycle.py 因子/algobench/tests/test_cancel_lag_distribution.py -q
```

Expected: 全部 PASS。

### Task 4: 增加日级原子归约和可恢复输出

**Files:**
- Modify: `因子/algobench/src/algobench/cancel_lag_distribution.py`
- Modify: `因子/algobench/tests/test_cancel_lag_distribution.py`
- Reuse: `lv2_snapshot_workspace/src/snapshot/scheduler.py`
- Reuse: `因子/algobench/src/algobench/formal_artifact_commit.py`

**Step 1: 写失败测试**

- 两只深市和两只沪市股票日 payload 归约。
- `combined == szse + sse` 逐格相等。
- 同一日期重复 finalization 不能部分覆盖。
- 完整日可 resume，缺文件或 manifest 不一致的日不能伪装完成。
- 输出不包含订单、成交或撤单原始行。

**Step 2: 实现日级 finalizer**

计划接口：

```python
def finalize_cancel_lag_day(
    date: str,
    task_records: Sequence[TaskRecord],
    *,
    output_root: str | Path,
    config_hash: str,
) -> tuple[Path, ...]:
    ...
```

要求：

- 先在 staging/generation 写三市场日级产物及质量记录；
- 校验后原子发布 manifest；
- 任一股票任务失败则该日不提交；
- resume 仅认完整 manifest，不认孤立 parquet；
- 将完成日写入真实 watchdog progress 路径。

### Task 5: 增加 CLI、日期/universe 契约和结果构建器

**Files:**
- Create: `scripts/run_open5m_cancel_lag.py`
- Create: `scripts/build_open5m_cancel_lag_result.py`
- Modify: `因子/algobench/tests/test_cancel_lag_distribution.py`
- Reuse: `lv2_snapshot_workspace/src/snapshot/query_plan.py`
- Reuse: `lv2_snapshot_workspace/src/snapshot/scheduler.py`
- Reuse: `因子/algobench/src/algobench/anchors/l1_io.py`

**Step 1: CLI 合同测试**

命令必须显式要求：

```text
--config
--output-root
--scratch-root
--start
--end
--execute
--extract-workers
--compute-workers
--parser-threads
--progress-path
```

默认不执行真实查询；缺少 `--execute` 只生成研究清单。

**Step 2: 日期契约**

- 优先复用已接受的 Open5m 日期契约及其 hash。
- 从 359 个 accepted full-history dates 中只使用 2026H1 的 116 日；不使用 evaluation dates 代替完整性日历。
- 不从 Doris 发现日期。
- 清单中保存日期列表、来源路径、来源 SHA-256 和数量。

**Step 3: universe 契约**

- 从已审核 L1 点时点缓存构造每日 XSHE/XSHG 普通 A 股集合。
- 配置和 manifest 分别记录深市、沪市及合计股票数和 hash。
- 查询形状遵守仓库网关红线：每日每张所需 L2 表最多一次；全市场日任务不按股票拆 SQL。
- 原始 Doris 行不落盘。

**Step 4: 结果构建器**

`OPEN5M_CANCEL_LAG_RESULT.json` 至少包含：

```text
schema_version
status
business_revision
run_id
start/end
expected_date_count
completed_date_count
market_date_counts
stock_day_counts
histogram_sums
quality_failure_counts
query_counts_by_table
wall_seconds
cpu_seconds
peak_rss_bytes
guard_exit_code
oom_kill_count
output_inventory
config/date/universe hashes
report path
```

`status=complete` 仅在所有业务门禁和 guard 门禁通过时产生。

### Task 6: 增加原始分布报告生成器

**Files:**
- Create: `scripts/render_open5m_cancel_lag_report.py`
- Modify: `因子/algobench/tests/test_cancel_lag_distribution.py`
- Runtime output: `<RUN_ROOT>/report/open5m_cancel_lag_2026h1.md`
- Later tracked copy: `reports/2026-08/open5m_cancel_lag_2026h1.md`

**Step 1: 写报告合同测试**

报告必须包含：

1. 数据和信息边界；
2. 116 日覆盖情况；
3. 深市数据质量；
4. 沪市数据质量及 `trade missing_refs` caveat；
5. 深市完整 10ms 分布；
6. 沪市完整 10ms 分布；
7. 沪深合计完整 10ms 分布；
8. 原始分布检查点状态；
9. 运行 revision、配置/日期/universe hash 和证据路径。

**Step 2: 禁止预设峰值**

测试报告模板不得出现预写的：

```text
1秒算法撤单
3秒整数倍
5秒算法撤单
±20ms
```

除非这些文字来自全量原始结果完成后的人工分析段落，且明确标记为“数据后观察”。

**Step 3: 第一阶段报告只呈现事实**

- 每个 10ms 格点的 count/share；
- 全区间分布和累计分布；
- 可按日期/月度保存基础聚合，但不预先圈定峰值窗口；
- 不输出显著性、Bootstrap 或安慰剂结果。

### Task 7: 本地完整验证、commit 和 push

**Files:**
- All files from Tasks 1–6.

**Step 1: 执行前记录本地状态**

```powershell
git branch --show-current
git rev-parse HEAD
git status --short
```

- 不创建 worktree。
- 不 reset、clean、stash 或删除已有修改。
- 若出现与本任务重叠的用户修改，停止并请求确认。

**Step 2: 运行焦点测试**

```powershell
python -m pytest `
  lv2_snapshot_workspace/tests/test_orderbook.py `
  因子/algobench/tests/test_formal_lifecycle.py `
  因子/algobench/tests/test_event_windows.py `
  因子/algobench/tests/test_cancel_lag_distribution.py `
  -q
```

**Step 3: 运行相关完整离线测试**

```powershell
python -m pytest `
  lv2_snapshot_workspace/tests `
  因子/lowlat/tests `
  因子/algobench/tests `
  -m "not slow" -q
```

**Step 4: 静态检查**

```powershell
python -m py_compile `
  因子/algobench/src/algobench/cancel_lag_distribution.py `
  scripts/run_open5m_cancel_lag.py `
  scripts/build_open5m_cancel_lag_result.py `
  scripts/render_open5m_cancel_lag_report.py
git diff --check
```

**Step 5: 本地提交并 push**

只提交本任务文件：

```powershell
git add -- `
  docs/plans/2026-08-19-open5m-cancel-lag-distribution-design.md `
  因子/algobench/configs/open5m_cancel_lag_2026h1_v1.yaml `
  因子/algobench/src/algobench/cancel_lag_distribution.py `
  因子/algobench/tests/test_cancel_lag_distribution.py `
  scripts/run_open5m_cancel_lag.py `
  scripts/build_open5m_cancel_lag_result.py `
  scripts/render_open5m_cancel_lag_report.py
git commit -m "feat: add open5m SSE and SZSE cancel-lag study"
git push origin main
$expectedRevision = git rev-parse HEAD
```

记录 `EXPECTED_REVISION`，不得用工作区未提交代码运行服务器任务。

### Task 8: 服务器部署精确 revision

**Files:**
- Server checkout only: `/home/wenjie/src/sirui-quant-research`

**Step 1: 认证和 clean 检查**

使用 PowerShell literal here-string，避免 Bash `$变量` 被本地展开：

```powershell
$remoteScript = @'
set -euo pipefail
cd /home/wenjie/src/sirui-quant-research
git ls-remote --exit-code origin refs/heads/main
git status --short
'@
$remoteScript | ssh sirui-server bash -s
```

认证失败或服务器 checkout 不 clean 时立即停止；不使用 scp、bundle、reset 或手工复制绕过。

**Step 2: 部署**

```bash
git fetch --prune origin
git switch main
git pull --ff-only origin main
test "$(git rev-parse HEAD)" = "<EXPECTED_REVISION>"
test -z "$(git status --porcelain=v1)"
```

**Step 3: 重任务冲突检查**

```bash
pgrep -af 'run_guarded.py|run_formal_panel|run_open5m_cancel_lag' || true
```

发现重任务时不抢占、不终止，等待或请求用户决定。

### Task 9: 沪深服务器正确性 canary

**Files:**
- Runtime only under a fresh canary `RUN_ROOT` and `SCRATCH_ROOT`.

**Step 1: canary 范围**

- 明确一只深市 A 股和一只沪市 A 股，例如 `000001` 与 `600000`。
- 使用同一个已接受交易日。
- canary 只验证管线和沪深生命周期一致性，不作为研究子期间或研报复现。

**Step 2: canary 硬门禁**

- 两市场都有有效窗口订单和撤单；
- `histogram.sum == matched_cancel_messages`；
- 负 lag、非 10ms 网格、超 300 秒均为 0；
- `combined == szse + sse`；
- 沪市 `trade missing_refs` 可非零且不吞掉合法撤单；
- 撤单引用缺失必须解释；
- 重复 `order_id` 若出现，必须确定是否影响撤单归属。

**Step 3: canary 性能记录**

记录抽取、生命周期、归约、写盘的 wall/CPU/RSS 和行数。该记录用于机械估算 full run 的 watchdog timeout，但不得称为精确全历史耗时预测。

### Task 10: 渲染并启动 2026H1 的 116 日正式任务

**Files:**
- Runtime: `<RUN_ROOT>/launcher.sh`

**Step 1: 冻结运行身份**

```text
RUN_ID=open5m_cancel_lag_20260105_20260630_<TIMESTAMP>_<SHORT_REVISION>
RUN_ROOT=/home/wenjie/hdd-store/outputs/sirui/open5m-cancel-lag/<RUN_ID>
SCRATCH_ROOT=/home/wenjie/hdd-store/scratch/sirui/open5m-cancel-lag/<RUN_ID>
```

资源沿用现有 Open5m 正式合同：

```text
extract_workers=2
compute_workers=16
compute_queue_depth=32
parser_threads=4
materialized_day_limit=2
worker_internal_threads=1
guard_memory_max=100G
```

如 canary 证明这些设置不安全，只能生成新的资源合同并说明，不能静默修改。

**Step 2: guard launcher**

```bash
python scripts/run_guarded.py \
  --name "$RUN_ID" \
  --memory-max 100G \
  --manifest-out "$RUN_ROOT/guard_manifest.json" \
  --log "$RUN_ROOT/formal.log" \
  --lock-name heavy_task \
  --watchdog-timeout "$APPROVED_TIMEOUT" \
  --watchdog-check-interval 30 \
  --watchdog-path "$RUN_ROOT/progress/completed_dates.json" \
  --watchdog-cpu-progress \
  -- python -u scripts/run_open5m_cancel_lag.py \
       --config 因子/algobench/configs/open5m_cancel_lag_2026h1_v1.yaml \
       --output-root "$RUN_ROOT" \
       --scratch-root "$SCRATCH_ROOT" \
       --start 2026-01-05 \
       --end 2026-06-30 \
       --extract-workers 2 \
       --compute-workers 16 \
       --parser-threads 4 \
       --progress-path "$RUN_ROOT/progress/completed_dates.json" \
       --execute
```

`APPROVED_TIMEOUT` 根据 canary 机械外推后冻结；若未经人工批准，最终报告必须把它列为默认值而不是既定事实。

**Step 3: nohup 启动**

```bash
nohup bash "$RUN_ROOT/launcher.sh" \
  > "$RUN_ROOT/launcher.log" 2>&1 < /dev/null &
printf '%s\n' "$!" > "$RUN_ROOT/launcher.pid"
```

启动后立即返回：PID、RUN_ROOT、SCRATCH_ROOT、launcher/formal log、guard manifest、result JSON 预期路径和运行 revision。

### Task 11: 监控正式运行

**Files:**
- Runtime logs and progress only.

每 30–50 秒使用短 SSH 检查：

- launcher PID；
- `run_guarded.py` 和业务子进程；
- CPU/RSS；
- `formal.log` 尾部；
- guard manifest；
- `completed_dates.json`；
- 日级产物数量。

判定规则：

- 日志短暂无新增不等于失败；
- watchdog、OOM、非零退出或长期无 CPU/进度才判失败；
- 可复用完整日期 shard；
- 不复用缺 manifest 的半成品；
- 不删除或覆盖失败证据。

### Task 12: 全量业务验证和原始分布检查点

**Files:**
- Runtime result, aggregates, quality and report.

**Step 1: 覆盖与守恒**

- `completed_date_count == 116`；
- 每日有 `szse/sse/combined` 三个产物；
- 每日及全区间 `combined == szse + sse`；
- 每市场直方图总数等于匹配撤单消息总数；
- 所有 count 为非负整数；
- 30,000 个 lag 格点完整；
- 不存在 09:35 后输入。

**Step 2: 数据质量**

- 负 lag、off-grid 和超界数量为 0；
- 沪深每日股票数和股票日数与点时点 universe 对齐；
- 沪市 trade missing refs 单独披露；
- cancel orphan 和 duplicate order ID 逐日披露并解释；
- 任一会改变撤单归属的异常使结果 `stop_failed`，不能发布 complete。

**Step 3: 资源和运行正确性**

- guard exit code 为 0；
- OOM kill 为 0；
- launcher 和业务进程均已退出；
- scratch 无未登记的在途产物；
- 服务器 checkout clean 且仍为业务 revision。

**Step 4: 原始分布检查点**

在任何峰值解释前先冻结：

- 三市场完整 10ms aggregate；
- 全部 daily histogram；
- quality 表；
- 配置、日期、universe 和代码 revision hash；
- 第一阶段事实报告。

随后才阅读具体分布并决定报告分析内容。不得回头更改分箱、样本或峰值规则来迎合观察结果。

### Task 13: 基于真实分布完成分析报告

**Files:**
- Runtime: `<RUN_ROOT>/report/open5m_cancel_lag_2026h1.md`
- Create after validation: `reports/2026-08/open5m_cancel_lag_2026h1.md`

报告按以下层次写作：

1. 研究对象与条件分布边界；
2. 沪深数据质量和覆盖；
3. 深市原始分布；
4. 沪市原始分布；
5. 沪深合计分布；
6. 从实际数据观察到的集中、离散或时间变化；
7. 可能的交易机制解释；
8. 哪些结论只是观察，哪些可能支持自动化交易解释；
9. 不把自动化痕迹直接等同于机构身份；
10. 运行、性能、默认值、未执行事项和证据路径。

只有全量数据确实出现相应结构时，报告才可以描述具体时间位置；所有位置必须来自冻结的原始分布，而非研报先验。

### Task 14: 证据哈希和正式结果入口

**Files:**
- Runtime: `<RUN_ROOT>/evidence/SHA256SUMS`
- Symlink only: `/home/wenjie/hdd-store/outputs/sirui/formal-results/03_derived_research/...`

**Step 1: 哈希实际存在的证据**

```bash
EVIDENCE_FILES=(
  "$RUN_ROOT/launcher.sh"
  "$RUN_ROOT/guard_manifest.json"
  "$RUN_ROOT/OPEN5M_CANCEL_LAG_RESULT.json"
  "$RUN_ROOT/report/open5m_cancel_lag_2026h1.md"
)

mkdir -p "$RUN_ROOT/evidence"
for f in "${EVIDENCE_FILES[@]}"; do test -f "$f"; done
sha256sum "${EVIDENCE_FILES[@]}" > "$RUN_ROOT/evidence/SHA256SUMS"
sha256sum --check "$RUN_ROOT/evidence/SHA256SUMS"
```

不无条件假设 evidence tar 存在。SHA-256 只证明文件未被改动，不替代业务验证。

**Step 2: 创建易读符号链接**

- 仅在结果 `complete` 且所有检查通过后创建。
- 先解析并记录已有同名链接；不删除旧真实结果。
- `formal-results` 中只创建 symlink，不复制报告或 parquet。

## 6. 最终验收标准

1. 使用 2026-01-05 至 2026-06-30 的 116 个已接受交易日。
2. 同时包含深市和沪市点时点普通 A 股。
3. 订单和撤单均严格位于 `[09:30,09:35)`。
4. 复用 `FormalLifecycleReplay`；不存在第二套订单—撤单匹配实现。
5. 每条 `cancel_events` 都按消息计数，多次部分撤单不会被折叠。
6. `delta_t` 使用 10ms 原生网格，完整范围为 `[0,300000ms)`。
7. 深市、沪市、combined 三套结果完整，且 combined 逐格可加。
8. 所有直方图和匹配撤单消息总数守恒。
9. 负 lag、非 10ms 网格和超窗口 lag 为 0。
10. 沪市 trade missing refs 被正确视为交易所结构 caveat，不误删合法撤单。
11. 全量原始分布冻结前不预设或标注任何特殊撤单时点。
12. 不运行现有 490 因子、收益标签和 IC 评价。
13. 原始 L2 和逐订单生命周期不落盘。
14. 本地修改已测试、commit、push；服务器运行精确已推送 revision。
15. 重任务由 100G guard、heavy-task 锁、watchdog 和持久 launcher 管理。
16. 服务器 checkout 在运行前后均 clean，历史源码归档未修改或运行。
17. `formal-results` 只增加验收结果的易读 symlink。
18. 最终报告区分业务运行 revision、服务器 HEAD、本地 HEAD、正确性证据、实测性能、未执行项、机械外推、未经人工批准的默认值和全部证据路径。

## 7. 计划阶段已知事实

- 计划写入前本地仓库：
  - branch: `main`
  - HEAD: `5ac0da5159faa1bc68a095f8b0398750f44c74e9`
  - status: clean
- 只读服务器核查时：
  - checkout branch: `main`
  - HEAD: `9145ecaef84290bb1af4b4c3aaa7992daaf72d28`
  - status: clean
- 已完成 Open5m source run：
  - `FORMAL_STUDY_RESULT.json` status: `complete`
  - 354 个正式 panel 日；
  - interval contract 接受 359 个全历史交易日，其中 2026H1 冻结为 116 日；
  - 5 个校准日未进入正式 panel；
  - output/scratch 中没有可复用的 lifecycle 或 cancel-lag 产物。
- 本计划写入本身不授权 commit、push、部署或启动真实数据任务。

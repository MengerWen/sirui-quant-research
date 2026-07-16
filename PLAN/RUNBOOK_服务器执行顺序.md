# 正式因子服务器执行顺序

本 RUNBOOK 只适用于服务器仓库 `/home/wenjie/hdd-store/sirui-quant-research` 的用户同步副本。业务代码不依赖这个绝对路径；所有命令先通过 `scripts/server-env.sh` 设置 `SIRUI_REPO_ROOT` 与 `SIRUI_OUTPUT_ROOT`。不得改用另一条 Doris 连接、小时 SQL 或同日多份 QueryPlan；不得加 `--force` 覆盖历史 `outputs/attention` 27 列。

## 0. 一次性环境与只读预检

```bash
cd /home/wenjie/hdd-store/sirui-quant-research
source scripts/server-env.sh
cd "$SIRUI_REPO_ROOT"

python scripts/validate_preregister.py --json
python -m pytest 因子/algobench/tests/test_formal_panel_runner.py \
  因子/algobench/tests/test_build_formal_notebooks.py -q
df -h "$SIRUI_OUTPUT_ROOT" "$SIRUI_SCRATCH_ROOT"
```

预期：validator 必须以当前 `factor_preregister.yaml` 的实际库存通过，并同时打印 `stock_day_scorer / stage2_processor / blocked / rejected` 四类执行身份；不得把本 RUNBOOK 历史文字中的列数作为门禁。2026-07-16 本地基线实际为 53 main、5 ctrl、71 specifications、213 columns，执行身份为 stock-day 63 specs/189 columns、stage-2 4/12、blocked 3/9、rejected 1/3；后续追加版本时以脚本的新输出为准。以下任一步失败时保留已有 shard，不删目录，修复后只用对应的 resume 命令。

## 1. Pilot：约 10 股票 × 2020/2023/2026 各 5 日

```bash
source scripts/server-env.sh
cd "$SIRUI_REPO_ROOT"
python scripts/run_pilot.py --workers 4 --kernel rq
```

脚本从 `anchors/raw/reference/` 的 provider-neutral L1 缓存取得 SZSE 日历/instruments；公司 Doris `l1` 只在 fetch 阶段使用，RQData fetch 只作回退。因子消费者和 D1 10:30 标签价格消费者注册在同一个 `DailyScheduler` 日计划内；每天每表只有一个带显式深市 codes 的 SQL。

**历史状态不能当验收证据：** 时区修复后的服务器 pilot 曾由人工在 27/150 stock-days 中止。它只证明 L1 cache/audit 与真实因子计算能够启动；未形成完整 panel、formal9 labels、notebook 或 coverage，因此状态仍是“未通过 pilot”。继续运行时必须从既有 fingerprint/resume 续跑并重新完成全部门。

预期产物：

- `$SIRUI_OUTPUT_ROOT/pilot_win0930_1030/algobench/panel_win0930_1030/shards/date=*.parquet`；
- 同目录 `.telemetry.json`，含 universe version/fingerprint/count、三表行数和股票日耗时；
- `$SIRUI_OUTPUT_ROOT/pilot_win0930_1030/algobench/labels_d1_1030/shards/` 的九标签；
- `$SIRUI_OUTPUT_ROOT/pilot_win0930_1030/notebooks/` 的代表 notebook。

验收：15 个日 shard；每个 shard 恰有所选股票数行；所有 code 为六位且只以 `0/3` 开头；正式列顺序必须逐列等于当前 engine/YAML 生成顺序，不使用固定列数；检查清单逐列打印非 NaN coverage、当前 validator 执行身份差异、三个年份的单股票日耗时和九标签 coverage。当前尚无 frozen theta 时，pending 列为 NaN 且 notebook 只生成、不执行，是如实的工程启动结果，不得当成有效因子或 pilot 通过。

断点：pilot 是小样本一致性门，任一步不完整时原命令重跑；它只覆盖独立 pilot 根，不触碰正式 panel 或历史 attention。

放行条件：三年份耗时均被打印；2026 年平均耗时用于重负载外推；RQData VWAP 单位审计通过；没有沪市 code、缺列或标签消费者失败。

## 2. 2026 重负载单日全深市中试

冻结中试日为 `2026-06-30`。该日按已知重负载口径约有 1.7 亿条 trade；runner 仍只查询当日 RQData instruments 给出的全深市股票，绝不因“全市场”取消深市过滤。

```bash
source scripts/server-env.sh
cd "$SIRUI_REPO_ROOT"
python scripts/run_formal_panel.py \
  --start 2026-06-30 --end 2026-06-30 \
  --phase holdout --workers 4 --resume

jq '{date, universe, table_rows, output_rows, timing_seconds,
     stock_day_factor_timing_seconds}' \
  "$SIRUI_OUTPUT_ROOT/algobench/panel_win0930_1030/shards/date=2026-06-30.telemetry.json"
```

预期产物：一个正式 raw panel shard/telemetry，以及每股票一个 `pair_candidates/win_0930_1030/code=*/date=2026-06-30/components.parquet` 和一个 `placebo_sufficient/placebo_sufficient_v1/win_0930_1030/code=*/date=2026-06-30/{anchors,orders,manifest}`。未定标时 panel share 可为 NaN，但两个派生 artifact 必须存在；它们都不含原始 L2 行。

验收：telemetry 的 `universe.version=rqdata_instruments_szse_cs_l2_v1`；`universe.code_count=output_rows`；`table_rows.trade` 与服务器重日统计约 1.7 亿的量级对账（若显式深市过滤后的口径不同，记录两者口径，不得放宽过滤）；error date 为 0；内存峰值未触碰 128 GiB 配额；候选体积和股票日 p50/p95/max 已记录。

断点：相同命令保留 `--resume`；完整 fingerprint shard 被跳过，不完整/旧 fingerprint 的整日重跑。不得使用小时切片规避重日。

## 3. 训练期候选构建、θ 定标、人工审核冻结

先用正式 pending 参数运行训练期。引擎仍单遍构建 lifecycle/prestate/pair candidates；pending scorer 只写 NaN/telemetry，不读取收益标签。

```bash
source scripts/server-env.sh
cd "$SIRUI_REPO_ROOT"
python scripts/run_formal_panel.py \
  --start 2020-01-02 --end 2022-12-31 \
  --phase train --workers 4 --resume

python scripts/calibrate_kernel_scales.py
python scripts/validate_preregister.py --json
sha256sum \
  因子/algobench/configs/params_set01_frozen.yaml \
  因子/algobench/reports/PARAMS_SET01_CALIBRATION.md \
  因子/algobench/reports/calibration/params_set01_frozen_distributions.png
```

预期产物：完整训练期候选；`params_set01_frozen.yaml`、定标 Markdown 和三联分布图。定标文件必须声明 `train_start=2020-01-02`、`train_end=2022-12-31`、`return_labels_read=false`。

验收与冻结门：人工审核候选数量、时间/事件/数量/价格分布、置换 placebo、参数数量和 hash；确认脚本输入列不含 return/label/target/forward/future/IC；审核人明确批准前不得进入第 4 步。审核后的 frozen YAML 要同步回本地工作区供代码审查，不能只留在服务器临时目录。

断点：候选构建继续用同一 `--resume` 命令；定标脚本原子覆盖自己的三个派生产物，但不能回写 preregister 旧记录。参数审核不通过时保留报告，修订定标代码/新版本后重跑，不手改数值。

## 4. 全量第一阶段正式因子

```bash
source scripts/server-env.sh
cd "$SIRUI_REPO_ROOT"
python scripts/run_formal_panel.py \
  --start 2020-01-02 --end 2026-07-01 \
  --phase all --workers 4 --resume
```

frozen overlay 会改变 registry fingerprint，所以训练期先前的 pending panel 会自动失效并按日重算；不需要也禁止先删除 shard。

预期产物：`$SIRUI_OUTPUT_ROOT/algobench/panel_win0930_1030/shards/` 覆盖研究窗口 2020-01-02—2026-07-01 内的全部 SZSE 交易日；每个日 shard 一行/当日 eligible 股票。数据源的 1,579 日覆盖统计延伸到 2026-07-10，不能误当成本步预期 shard 数。第一阶段还必须在同一次整日回放中写出 `algobench/pair_candidates/` 和 `algobench/placebo_sufficient/placebo_sufficient_v1/`；后者只含不可逆的最小锚点、订单生命周期终态和预状态充分统计，不含原始 L2 行。正式 panel 只发布当前 `stock_day_scorer` 身份的列，stage-2 列不得在这里伪造。

验收：逐日 fingerprint、universe count、输出行数和正式列顺序一致；所有 code 只以 `0/3` 开头；非 blocked 且已 frozen 的首批列不应全期全 NaN；逐列 count/qty/amount coverage 和 `H_k` 诊断存在；失败日为 0。随机抽取首、中、尾三年各 5 日复核窗口边界和 vendor side 不影响 score_v1。

断点：同命令 `--resume`。单个坏日不会取消其他日期；修复后只重跑失败/旧 fingerprint 日。

## 5. 历史 27 列基准与第二阶段因子

历史 `outputs/attention` 27 列只读复用，禁止 `--force` 重跑或覆盖。先做只读库存检查：

```bash
source scripts/server-env.sh
cd "$SIRUI_REPO_ROOT"
python - <<'PY'
from pathlib import Path
import os
import pyarrow.parquet as pq

root = Path(os.environ['SIRUI_OUTPUT_ROOT']) / 'algobench' / 'attention' / 'panel' / 'shards'
files = sorted(root.glob('date=*.parquet'))
if not files:
    raise SystemExit(f'no historical attention shards: {root}')
names = pq.ParquetFile(files[0]).schema_arrow.names
legacy = [name for name in names if name.startswith('attn__') and name.endswith('_share')]
if len(legacy) != 27:
    raise SystemExit(f'historical attention column drift: {len(legacy)} != 27')
print({'shards': len(files), 'legacy_columns': len(legacy), 'root': str(root)})
PY
```

只有在某日 raw panel shard 与其 telemetry 都完成、pair candidates 与 placebo sufficient 对该日的所有 eligible 股票写完后，才能启动二阶段。先准备预注册的严格历史流动性分组文件；分组只能由当前日期之前的信息构造，列为 `date/code/liquidity_group`，不得由当日未来信息、收益或标签构造。

```bash
source scripts/server-env.sh
cd "$SIRUI_REPO_ROOT"
LIQUIDITY_GROUPS="$SIRUI_OUTPUT_ROOT/algobench/anchors/liquidity_group_strict_prior_v1.parquet"
test -r "$LIQUIDITY_GROUPS"

for shard in "$SIRUI_OUTPUT_ROOT"/algobench/panel_win0930_1030/shards/date=*.parquet; do
  day="$(basename "$shard" .parquet)"
  day="${day#date=}"
  python scripts/build_nonrandom_placebo.py \
    --date "$day" --output-root "$SIRUI_OUTPUT_ROOT/algobench" --resume
  python scripts/build_idio_decomposition.py \
    --date "$day" --liquidity-groups "$LIQUIDITY_GROUPS" \
    --output-root "$SIRUI_OUTPUT_ROOT/algobench" --resume
done
```

`build_nonrandom_placebo.py` 用四种条件空样本生成 f48/f49；`build_idio_decomposition.py` 用同时点横截面生成 f53 raw/idio 成对列。二者只能读取第一阶段允许落盘的 panel、telemetry、pair candidates、placebo sufficient 及严格历史分组文件；严禁重新调用 `DailyScheduler`、Doris L2 或任何第二条/小时切片 L2 网关。第一阶段整日回放每个股票日只做一次。

预期产物：`$SIRUI_OUTPUT_ROOT/algobench/stage2/nonrandom_placebo_v1/shards/date=*.parquet`、`$SIRUI_OUTPUT_ROOT/algobench/stage2/idiosyncratic_active_v1/shards/date=*.parquet` 及逐日 manifest。每个 manifest 记录 schema version、输入 fingerprint、config hash、样本数、有效置换数/分组覆盖和失败原因；parquet 与 manifest 均原子替换。f53 必须同时保留 raw 与 idio 的 count/qty/amount 三口径，不能只发布残差。

验收与资源门：

- f48/f49 的四类 placebo 都保留股票、交易日、频道、方向、局部时段、盘口状态和消息强度条件；有效置换不足时为 NaN/blocked，不能回退到全市场分布。
- f49 必须由多边链的链长、边质量、数量守恒、价格路径和完成度共同识别；单边不能冒充链。
- f53 的 common benchmark 只来自同一时点、流动性组和 observable state 的其他股票；横截面不足时 idio 为 NaN，raw 仍保留。
- 所有正式分数只能为 `[0,1]` 或 NaN；二阶段输入列不得含 return/label/target/forward/future/IC。
- 正式全量前用训练期样本和重日实测 pair/placebo sufficient 与 stage-2 产物体积、峰值内存和有效置换率；本地合成测试不构成真实分布、coverage、耗时或磁盘验收。

断点：常规续跑只用 `--resume`。已有 shard 的 schema、输入 fingerprint、config hash 与当前完全一致时跳过；raw shard、telemetry、任一充分统计 artifact、严格历史分组或配置变化时旧产物自动失效并原子重建。失败日保留其他日产物；不得通过删历史 27 列、补零或重抽 L2 解锁。

## 6. 全量九标签与 2026-07-10 价格余量

因子 D1 截止 `2026-07-01`；参考数据 raw/pre-adjusted/calendar 缓存必须覆盖到 `2026-07-10`。这段余量只供 D2/D3/D4 目标价格、停牌和复权批次完整性，不允许进入 D1 因子。参考数据默认从公司 Doris `l1` 库拉取（`anchors.l1_fetch`，只读、缓存布局与米筐版逐列一致，manifest 里 `provider=DorisL1`）；米筐 `rqdata-fetch` 保留为回退。先刷新/确认缓存，再做单位审计和标签构建：

```bash
source scripts/server-env.sh
cd "$SIRUI_REPO_ROOT/因子/algobench"
python -m algobench.cli l1-fetch --config configs/default.yaml
# 回退路径（仅当 l1 库不可用时，需米筐 license）：
# python -m algobench.cli rqdata-fetch --config configs/default.yaml
cd "$SIRUI_REPO_ROOT"
python scripts/audit_rqdata_vwap_units.py
python scripts/build_labels_d1_1030.py \
  --start 2020-01-02 --end 2026-07-01 \
  --extract-workers 1 --compute-workers 4
```

预期产物：`$SIRUI_OUTPUT_ROOT/algobench/labels_d1_1030/shards/date=*.parquet`、manifest 和 `audits/rqdata_vwap_units.json`。每行包含 10 个可审计价格和 9 个从 D1 10:30 出发的简单收益标签（含 D2/D3/D4 VWAP）。

验收：缓存最大日期至少为 2026-07-10；价格 batch fingerprint 单一；VWAP audit `passed=true` 且绑定相同 fingerprint；D1 只到 2026-07-01；停牌、无成交或缺 volume 保持 NaN；九标签列完整。相同 fingerprint 的日 shard默认跳过；如价格 batch 改变，builder 自动判旧 fingerprint 失效。不要用 `--force` 作为常规续跑方式。

## 7. 全量 notebook 生成与执行

先重新生成以吸收最终 YAML 布局，再执行：

```bash
source scripts/server-env.sh
cd "$SIRUI_REPO_ROOT"
python scripts/build_formal_notebooks.py
python scripts/build_formal_notebooks.py --execute --kernel rq
```

分层续跑示例：

```bash
python scripts/build_formal_notebooks.py --execute --kernel rq --only-layer layer2
```

预期产物：`因子/algobench/research/新factors/` 下为当前 YAML 中非 rejected/blocked 的全部正式列各一本 `<短别名>.ipynb`；每本为 1 个说明 markdown + 4 个 code cells，并固定 `fl.evaluate(..., labels="formal9")`。f53 notebook 的标题元数据必须注明 reciprocal raw/idio 配对，并展示 raw 高/低 × idio 高/低四象限解释。

验收：生成数与分层计数必须从当前 `factor_preregister.yaml` 和 `scripts/validate_preregister.py --json` 动态取得，禁止把历史库存数字写成门禁；执行失败数为 0；每本输出九标签 summary/weekly/groups/diagnostics/availability。f48/f49/f53 对应日的 stage-2 shard 未完成前，不得通过这些 notebook 的全量执行验收。

断点：生成器逐本原子写文件；失败汇总后返回非零。用 `--only-layer` 重跑失败层，不删除已成功 notebook。

## 磁盘预算与放行阈值

已知服务器事实：三表原始分区合计约 1.5 TB；2026 单月分区约 23–42 GB；重日 trade 约 1.7 亿行。流水线不落原始逐笔副本，最大不确定项是 33 列的撤单—替代候选边，它可能相对原始事件扩张，不能只按最终股票日 panel 估算。

| 派生产物 | 初始预算 | 依据 |
|---|---:|---|
| pilot 全部 | 10–50 GB | 150 股票日，主要由候选边决定 |
| 全期 pair candidates | 0.75–2.25 TB | 暂按 1.5 TB 原始体积的 0.5–1.5 倍情景；必须用 pilot/重日更新 |
| 正式 panel + diagnostics/telemetry | 20–60 GB | 数百万股票日、约百列 share 与数百诊断列，Parquet 压缩 |
| 九标签 + manifest/audit | 5–15 GB | 每股票日 10 价格 + 9 收益及元数据 |
| 第二阶段派生产物 | 待服务器实测 | 已实现原子/resume 入口；本地合成数据不能提供真实体积 |
| notebooks/图表/执行输出 | 待服务器实测 | 数量由当前 preregister 动态决定，体积受图表和 cell output 影响 |
| 小计 | 待服务器重新估算 | stage-2 与 notebook 未实测，旧小计不再作为门禁 |
| 含 40% 安全系数 | 待服务器重新估算 | 以完成的 pilot/重日及 stage-2 样本实测为输入 |

另给 `$SIRUI_SCRATCH_ROOT` 保留至少 300 GB 运行余量；如果重日进程峰值显示更高临时需求，按实测上调。

pilot 与重日后执行：

```bash
du -sh "$SIRUI_OUTPUT_ROOT/pilot_win0930_1030"
du -sh "$SIRUI_OUTPUT_ROOT/algobench/pair_candidates"
du -sh "$SIRUI_OUTPUT_ROOT/algobench/placebo_sufficient"
du -sh "$SIRUI_OUTPUT_ROOT/algobench/panel_win0930_1030"
du -sh "$SIRUI_OUTPUT_ROOT/algobench/stage2"
df -h "$SIRUI_OUTPUT_ROOT" "$SIRUI_SCRATCH_ROOT"
```

用三个年份各 5 日 pilot 的候选字节/日，分别乘对应年份实际 SZSE 交易日数后求和；再以 2026-06-30 重日比值校正 2026 段。更新后的 `候选 + panel + 标签 + 二阶段预留 + notebook` 乘 1.4 必须小于可用空间的 80%；否则停止在第 2 步，不开始训练期/全量运行。任何清理候选或历史产物的动作都需另行人工批准，本 RUNBOOK 不授权删除。

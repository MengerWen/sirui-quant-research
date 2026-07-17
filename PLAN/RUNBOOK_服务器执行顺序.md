# 正式因子服务器执行顺序

本 RUNBOOK 把“本地代码完成”“服务器 smoke”“服务器正式验收”“参数人工冻结”“全量生产”分成五道门。第 8 步以后按**人工启动块**计数：每个编号中的 bash block 整块复制执行，以尽量少的人工启动完成尽量多的可还原工作；块内仍保留有依赖顺序的原子命令和 fail-closed 校验，不用后台并发掩盖失败。业务代码不得依赖示例服务器路径。每个新 shell 先把 `SIRUI_REPO_ROOT` 指向实际 checkout，`cd` 到仓库根后再 `source scripts/server-env.sh`；不得在 `因子/algobench` 等子目录直接使用相对 `source`。

## 当前证据边界（2026-07-17）

- 本地代码、合成测试、动态 preregister validator 已完成；服务器真实结果不在本地伪造。
- 第一轮完整 pilot 存在 `data_time` 双重时区偏移，D1 10:30 和九标签异常；其 coverage 与耗时全部作废，不得用于外推。
- 修复后的旧 pilot 在 27/150 stock-days 人工中止，状态固定为 **`ABORTED`**；它只证明 L1 cache/audit 和真实因子计算能启动，不代表 panel、formal9、notebook、完整 coverage 或最终 pilot 通过。
- 最终代码 revision 的紧凑验收只用于证明跨年份端到端链路正确，不用于全量时间、内存和磁盘外推。2026-06-30 全深市重日不再单独预跑，而是在全量第一阶段先以 `--phase all` 作为 production canary；canary 通过后，其完整日 shard 由同 fingerprint 的全量 `--resume` 直接复用。smoke 不能替代紧凑验收，紧凑验收和 production canary 都不能替代 theta 人工审核；theta 未人工批准不得进入全量阶段。
- 本 RUNBOOK 不授权自动删除任何中止、历史、smoke 或正式产物。旧产物、时区错误产物、v2 smoke、v2 紧凑验收和正式输出必须分根保存。
- 所有 `【用户回填】` 项必须来自真实服务器命令；不得编造耗时、coverage、磁盘、placebo 分布或 idio 分布。

通用资源门：日级抽取并发不超过 scheduler 上限 16；不得改变 scheduler/query-plan 并发语义。第 1–5 步不以本地 scratch 挂载为前置条件：它们使用现有可写的 `$HOME/hdd-store`，缺少的默认目录可直接创建；不探测、不尝试写入未授权的受管挂载。从第 6 步 smoke 开始再执行数据量和性能磁盘门：检查 `$SIRUI_OUTPUT_ROOT` 与 `$SIRUI_SCRATCH_ROOT` 可写，并由存储服务实际配额或运维记录证明空间；`s3fs df` 的虚拟 `64P` 不是容量证据。进入全量日期区间前仍须满足：scratch 至少保留 300 GiB，按 production canary 外推的全期产物 × 1.4 后小于实际配额剩余空间的 80%。L2 始终只经 `lv2_snapshot_workspace/src/snapshot/io.py` 和 `DailyScheduler`，一日一表一条整日 SQL，不做小时切片、不落原始 L2 行。

---

## 1. 环境、revision、配置、磁盘与 preregister 预检

**命令**

```bash
export SIRUI_REPO_ROOT="${SIRUI_REPO_ROOT:-$HOME/hdd-store/sirui-quant-research}"
cd "$SIRUI_REPO_ROOT"
source scripts/server-env.sh
git rev-parse HEAD
git status --short
python scripts/validate_preregister.py --json | tee /tmp/preregister_inventory.json
sha256sum /tmp/preregister_inventory.json
python -m pytest \
  因子/algobench/tests/test_validate_preregister.py \
  因子/algobench/tests/test_formal_e2e_2x2.py \
  因子/algobench/tests/test_run_pilot.py -q
nproc
free -h
mkdir -p "$SIRUI_OUTPUT_ROOT" "$SIRUI_SCRATCH_ROOT"
findmnt -T "$SIRUI_OUTPUT_ROOT"
findmnt -T "$SIRUI_SCRATCH_ROOT"
test -w "$SIRUI_OUTPUT_ROOT" && echo "OUTPUT_WRITE=PASS" || echo "OUTPUT_WRITE=BLOCKED"
test -w "$SIRUI_SCRATCH_ROOT" && echo "SCRATCH_WRITE=PASS" || echo "SCRATCH_WRITE=BLOCKED"
df -h "$SIRUI_OUTPUT_ROOT" "$SIRUI_SCRATCH_ROOT"
```

**输入**：待部署 Git revision、`PLAN/factor_preregister.yaml`、配置和环境变量。**输出路径**：`/tmp/preregister_inventory.json` 仅为本次预检副本；正式输出根不写数据。**schema/manifest**：validator JSON 必须含动态 inventory、execution classes/mappings、blocked reasons 与 reference provenance。**验收**：测试全绿；Git revision、Python 环境、配置 hash、CPU/memory quota 和 mount 均留档；`OUTPUT_WRITE=PASS` 与 `SCRATCH_WRITE=PASS`；正式数量只认当前 JSON，不抄历史 198/204/210/213。**blocked/fail-closed**：validator、测试或环境变量失败即停止；第 1 步只创建现有 `$HOME/hdd-store` 下的默认目录，不尝试受管挂载。`s3fs df` 的虚拟容量不能代替真实配额证明，但它不阻断第 1–5 步的代码/reference/timezone 验收。**resume 粒度**：预检无 resume，修复后整步重跑。**资源门**：不打开真实数据连接。**磁盘门**：第 1–5 步只记录 mount/可写性；第 6 步前再核对实际存储配额和实测产物。**失败排查**：先核对 revision、venv、`SIRUI_REPO_ROOT`、相对配置工作目录和 hdd-store 可写性；禁止删 shard“解决”schema 漂移。**【用户回填】**：revision、validator JSON hash、测试结果、CPU/内存、mount、hdd-store 可写性；真实配额留待第 6 步前回填。

## 2. L1 reference cache 刷新或确认

**命令**

```bash
export SIRUI_REPO_ROOT="${SIRUI_REPO_ROOT:-$HOME/hdd-store/sirui-quant-research}"
cd "$SIRUI_REPO_ROOT"
source scripts/server-env.sh
cd "$SIRUI_REPO_ROOT/因子/algobench"
python -m algobench.cli l1-fetch --config configs/default.yaml
# 现有正式五数据集存在多 generation 且用户明确批准完整覆盖刷新时：
# python -m algobench.cli l1-fetch --config configs/default.yaml --force --skip-availability
# 仅在 Doris l1 不可用且人工批准回退时：
# python -m algobench.cli rqdata-fetch --config configs/default.yaml
```

**输入**：公司 Doris `l1` 的 SELECT-only 表、`configs/default.yaml`；RQData 只作人工批准回退。**输出路径**：`$SIRUI_OUTPUT_ROOT/algobench/anchors/raw/reference/`，以及稳定的 `attention/prices/adjusted_daily/`。**schema/manifest**：五数据集 `trading_calendar/instruments/daily_price/daily_price_adjusted/st_status`；provider 必须精确为 `DorisL1`（回退时为 `RQData`）；`batch_manifest.jsonl` 与 adjusted manifest 记录 schema、hash、fetched_at。**验收**：无 failed/duplicate/abnormal batch，五数据集所有 current shard 只有一个完整 UTC `fetched_at` 时间戳，日期覆盖 D1 至 D4 余量。**blocked/fail-closed**：混合 provider、同日不同秒也属于混合 generation、schema 漂移或日期不足均阻断；不得把缺失 baseline 填 0。**resume 粒度**：相同内容 hash 的 batch 复用；部分刷新造成多代混合时 fail-closed。`--force --skip-availability` 会完整覆盖正式五数据集 cache，但不重查 L2 availability，只能在用户审核旧 cache 与磁盘门后明确批准执行。**资源门**：本步是唯一 L1 SQL fetch 阶段；不碰 L2 三表。**磁盘门**：刷新前后记录 reference/adjusted 体积。**失败排查**：核对只读 login-path、`SIRUI_L1_DB_NAME=l1`、SQL 白名单和 manifest error；不得通过改写旧 parquet 的 `fetched_at` 冒充重新 fetch，不得另写 L1 业务直连。**【用户回填】**：provider、日期范围、dataset 行数、精确 generation、manifest hash、cache 体积。

## 3. L1 manifest、schema、日期与 fetched_at 验收

**命令**

```bash
export SIRUI_REPO_ROOT="${SIRUI_REPO_ROOT:-$HOME/hdd-store/sirui-quant-research}"
cd "$SIRUI_REPO_ROOT"
source scripts/server-env.sh
set -o pipefail
python scripts/validate_reference_cache.py \
  --config 因子/algobench/configs/default.yaml --json \
  | tee /tmp/l1_reference_validation.json
sha256sum /tmp/l1_reference_validation.json
```

**输入**：第 2 步 cache、raw `batch_manifest.jsonl` 与独立 adjusted manifest。**输出路径**：`/tmp/l1_reference_validation.json`，建议连同 hash 归档到 `$SIRUI_OUTPUT_ROOT/algobench/reports/acceptance/`。**schema/manifest**：只选择四个 raw 正式数据集和 adjusted 正式数据集的 latest manifest 记录；`doris_l2_availability`、其他 provider 数据和未被 latest manifest 引用的游离文件不参与正式 L1 provider/generation 判定。consumer schema 与 `anchors.rqdata_fetch.SCHEMAS` 一致。**验收**：`passed=true`、`formal_batches` 与五数据集统计一致、provider/date/schema/hash/完整 fetched_at 全一致。**blocked/fail-closed**：旧 `anchors/raw/rqdata/` 被业务消费者引用、正式 provider 丢失、精确时间戳多代混合、shard 越界、schema 或 manifest hash 不匹配即停止。**resume 粒度**：回到第 2 步；不得只改 metadata。**资源门**：脚本只读本地 cache，不访问 Doris/RQData。**磁盘门**：不得同时复制一份完整旧路径 cache。**失败排查**：按 JSON `issues` 和 manifest batch_key 定位；不删除来源不明文件。**【用户回填】**：五数据集 batch/rows/date、精确 generation、provider、两个 manifest hash、validation JSON hash。

## 4. VWAP 单位审计

**命令**

```bash
export SIRUI_REPO_ROOT="${SIRUI_REPO_ROOT:-$HOME/hdd-store/sirui-quant-research}"
cd "$SIRUI_REPO_ROOT"
source scripts/server-env.sh
python scripts/audit_rqdata_vwap_units.py
jq . "$SIRUI_OUTPUT_ROOT/algobench/labels_d1_1030/audits/rqdata_vwap_units.json"
```

**输入**：同一 locked reference price batch。**输出路径**：`labels_d1_1030/audits/rqdata_vwap_units.json`。**schema/manifest**：审计 v2、price batch fingerprint、anchor date、coverage、容差与 samples。**验收**：`passed=true` 且 audit fingerprint 与后续 labels 使用的 batch 相同。**blocked/fail-closed**：单位错误、coverage 不足、fingerprint 漂移即停止；历史 audit 不替代最终 revision 新结果。**resume 粒度**：cache 不变可重跑审计；cache 变更必须重跑。**资源门**：只读 cache。**磁盘门**：小文件，不影响总门。**失败排查**：区分分币截断噪声与 100x/1000x 单位错误，不放宽规则掩盖异常。**【用户回填】**：fingerprint、coverage、越界数、passed、真实运行时间。

## 5. data_time naive 北京时间抽查

**命令**

```bash
export SIRUI_REPO_ROOT="${SIRUI_REPO_ROOT:-$HOME/hdd-store/sirui-quant-research}"
cd "$SIRUI_REPO_ROOT"
source scripts/server-env.sh
mysql --login-path="$SIRUI_DB_LOGIN_PATH" -D "$SIRUI_DB_NAME" -e "
SELECT MIN(data_time) mn, MAX(data_time) mx, COUNT(*) n
FROM trade WHERE date='2026-06-30' AND code='000001';"
mysql --login-path="$SIRUI_DB_LOGIN_PATH" -D "$SIRUI_DB_NAME" -e "
SHOW COLUMNS FROM trade LIKE 'data_time';"
python -m pytest \
  lv2_snapshot_workspace/tests/test_orderbook.py::test_event_stream_keeps_naive_beijing_timestamps_and_converts_aware \
  因子/algobench/tests/test_formal_labels.py::test_d1_close_accepts_naive_beijing_data_time \
  -q
```

**输入**：一只已批准深市股票的一日只读抽查及本地时区测试。**输出路径**：SQL/pytest 日志归档到 acceptance report。**schema/manifest**：记录数据库 DATETIME 是否 naive；`seq` 是 channel 内权威因果顺序，`data_time` 只用于窗口/自然时差。**验收**：naive 值直接呈现北京时间；等价 tz-aware 输入转上海后与 naive 相同。**blocked/fail-closed**：出现再次 +8、D1 10:30 全 NaN、证据窗口为空或时间范围异常即停止。**resume 粒度**：抽查整步重跑。**资源门**：只查一股一日，不新增网关。**磁盘门**：不落原始行。**失败排查**：核对客户端 dtype、`snapshot.events._to_exchange_local_naive`、`formal_labels`；禁止对 naive 值强加 `utc=True`。**【用户回填】**：SQL 最早/最晚时间、测试结果、数据库/客户端 dtype。

## 6. 小型服务器 smoke（工程启动门）

**命令**

```bash
source scripts/server-env.sh
cd "$SIRUI_REPO_ROOT"
python scripts/run_pilot.py --smoke --workers 16 --no-execute-notebook
# 显式参数优先于 preset，例如：
# python scripts/run_pilot.py --smoke --years 2020,2026 --days-per-year 2 --stocks 3 --execute-notebook
```

**输入**：代表年份各 1 个缓存交易日、共同 universe 最多 2 股；显式 `--years/--days-per-year/--stocks/--[no-]execute-notebook` 覆盖 smoke 默认。**输出路径**：`$SIRUI_OUTPUT_ROOT/pilot_win0930_1030_v2/smoke/{algobench,notebooks}`。**schema/manifest**：启动立即打印 run kind、年份、具体日期、股票数、预期 stock-days、workers、root、notebook；阶段进度覆盖 reference batch/VWAP/L2/factor/panel/labels/notebook。**验收**：所有选定股票日完成、panel/label schema 与 manifest 一致、checklist 无失败。smoke 仅验证机制，不验证真实 idio/placebo 分布。**blocked/fail-closed**：任一日/consumer/manifest/label 失败停止。**resume 粒度**：pilot 不提供名不副实的 `--resume`；中断后整组选定日期重算，scheduler 内部部分股票日不能恢复。**资源门**：workers≤16。**磁盘门**：smoke 根与 full/旧中止根隔离，空间不足停止。**失败排查**：依进度事件定位 reference、VWAP、日抽取、stock-day、panel、labels 或 notebook。**【用户回填】**：日期/codes、真实耗时/内存/磁盘、coverage、失败项；不得用它做全量外推。

## 7. 训练期候选与 theta 定标

**命令**

```bash
source scripts/server-env.sh
cd "$SIRUI_REPO_ROOT"
set -e -o pipefail
python scripts/run_formal_panel.py \
  --start 2020-01-02 --end 2022-12-31 \
  --phase train --workers 16 --resume
python scripts/calibrate_kernel_scales.py
python scripts/validate_preregister.py --json
```

**输入**：训练期 scale-free pairing/component 派生产物；禁止收益、formal9、target/future/forward/IC/holdout。**输出路径**：`pair_candidates/...`、`因子/algobench/configs/params_set01_frozen.yaml`、校准 Markdown 与分布图。**schema/manifest**：frozen overlay 写固定 train split、seed、输入 hash、`return_labels_read=false`。**验收**：候选/分布/参数可审计，未静默把 pending 变常数，validator 通过；生成的 frozen overlay 是第 8 步正式因子与 notebook 验收的前置输入。**blocked/fail-closed**：输入含禁词、训练范围外、候选不足或 hash 不全即停止。**resume 粒度**：panel 按完整日 resume；校准产物原子重建。**资源门**：第 6 步 smoke 只用于发现明显工程异常，训练期按完整日 resume 并持续记录真实资源增长。**磁盘门**：训练候选完成前持续记录增长。**失败排查**：按 candidate manifest/列 schema，禁止用标签调参。**【用户回填】**：候选数量/体积、theta 分布、输入/输出 hash、真实耗时。

## 8. 紧凑服务器正式验收与证据封存

**一个人工启动块**

```bash
cd "$SIRUI_REPO_ROOT"
source scripts/server-env.sh
set -euo pipefail

ROOT="$SIRUI_OUTPUT_ROOT/algobench"
ACCEPT="$ROOT/reports/acceptance"
mkdir -p "$ACCEPT"

test -r 因子/algobench/configs/params_set01_frozen.yaml
python scripts/run_pilot.py \
  --years 2020,2023,2026 \
  --days-per-year 1 \
  --stocks 3 \
  --workers 16 \
  --execute-notebook --kernel rq \
  2>&1 | tee "$ACCEPT/compact_acceptance_v2.log"
awk '
  /status=executed/ { notebook_executed=1 }
  /^factor_non_nan_coverage:/ { in_factor=1; next }
  /^year_single_stock_day_factor_seconds:/ { in_factor=0 }
  in_factor && ($NF + 0) > 0 { found=1 }
  END { exit(notebook_executed && found ? 0 : 1) }
' "$ACCEPT/compact_acceptance_v2.log"

sha256sum \
  因子/algobench/configs/params_set01_frozen.yaml \
  因子/algobench/reports/PARAMS_SET01_CALIBRATION.md \
  因子/algobench/reports/calibration/params_set01_frozen_distributions.png \
  > "$ACCEPT/theta_artifacts.sha256"
python scripts/validate_preregister.py --json \
  > "$ACCEPT/preregister_after_compact.json"
sha256sum \
  "$ACCEPT/compact_acceptance_v2.log" \
  "$ACCEPT/theta_artifacts.sha256" \
  "$ACCEPT/preregister_after_compact.json" \
  > "$ACCEPT/compact_acceptance_bundle.sha256"
```

**合并内容**：一次 pilot 已把冻结参数加载、跨年正式 stock-day 因子、D1/formal9 标签、代表 notebook 执行和证据 hash 合在同一块；pilot 内 factor consumer 与 label consumer 共享整日 trade 抽取。**证据边界**：正式根的 strict-prior baseline 尚未在 pilot 根生成时，本步只验收不依赖该 baseline 的主因子；f08/f09/f50、依赖 activity baseline 的 control 及 f48/f49/f53 必须由第 10 步 production canary 验收。**验收**：3 个日 shard、预期约 9 stock-days、键/列序/formal9/notebook 全通过，可执行正式列不允许全部 NaN。**fail-closed**：任一命令、hash 输入、coverage 或 notebook 执行失败即停；旧时区结果、旧 27/150、smoke 和正式根不得互相拼接。**【用户回填】**：revision、完成数、coverage、formal9、notebook、timing/RSS/磁盘及 acceptance bundle hash。

## 9. 人工审核并批准 production inputs

本步是**纯人工门，不再重复跑命令**。审核第 7 步校准报告和第 8 步 `theta_artifacts.sha256`、`preregister_after_compact.json`、`compact_acceptance_bundle.sha256`，在仓库外审批系统或只追加的 acceptance record 中写入独占一行的 `decision: APPROVED`，并绑定审核人、时间、Git revision、训练期和全部 hash。服务器进入第 10 步前，由操作人把该不可变记录导出为可读文件并设置：

```text
SIRUI_APPROVAL_RECORD=/absolute/path/to/approved-record
```

无记录、非 `APPROVED`、hash 漂移、手工改 theta、参数不成对，均不得进入 production。任何参数或校准输入变化都回到第 7 步，重跑第 8 步并重新审批。

## 10. production 前置、全链路 canary 与输入锁

**一个人工启动块**

```bash
cd "$SIRUI_REPO_ROOT"
source scripts/server-env.sh
set -euo pipefail

ROOT="$SIRUI_OUTPUT_ROOT/algobench"
ACCEPT="$ROOT/reports/acceptance"
OBS="$ROOT/hist_observations/hist_observation_v1"
LIQ="$ROOT/anchors/liquidity_group_strict_prior_v1.parquet"
RAW_REFERENCE_MANIFEST="$ROOT/anchors/raw/reference/batch_manifest.jsonl"
ADJUSTED_REFERENCE_MANIFEST="$ROOT/attention/prices/adjusted_price_manifest.jsonl"
VWAP_AUDIT="$ROOT/labels_d1_1030/audits/rqdata_vwap_units.json"
APPROVAL_RECORD="${SIRUI_APPROVAL_RECORD:?export SIRUI_APPROVAL_RECORD=/absolute/path/to/approved-record}"
mkdir -p "$ACCEPT"

for input in \
  "$OBS/activity.parquet" \
  "$OBS/cancel_intensity.parquet" \
  "$OBS/lifetime.parquet" \
  "$OBS/response_latency.parquet" \
  "$LIQ" \
  "$RAW_REFERENCE_MANIFEST" \
  "$ADJUSTED_REFERENCE_MANIFEST" \
  "$VWAP_AUDIT" \
  "$APPROVAL_RECORD"; do
  test -r "$input"
done
grep -Eq '^decision:[[:space:]]*APPROVED[[:space:]]*$' "$APPROVAL_RECORD"
test -z "$(git status --porcelain --untracked-files=no)"

# baseline 必须先于任何可复用的 production panel；否则 f08/f09/f50 等会被固化为 NaN。
python scripts/build_hist_baselines.py \
  --observation-root "$OBS" \
  --output-root "$ROOT"
BASELINES="$ROOT/hist_baselines/hist_baseline_v1"
test -d "$BASELINES"
test -n "$(find "$BASELINES" -type f -print -quit)"

{
  sha256sum \
    PLAN/factor_preregister.yaml \
    因子/algobench/configs/params_set01_frozen.yaml \
    因子/algobench/configs/attention_ic_1d3d.yaml \
    因子/algobench/configs/labels_d1_1030.yaml \
    "$APPROVAL_RECORD" \
    "$LIQ" \
    "$RAW_REFERENCE_MANIFEST" \
    "$ADJUSTED_REFERENCE_MANIFEST" \
    "$VWAP_AUDIT" \
    "$OBS/activity.parquet" \
    "$OBS/cancel_intensity.parquet" \
    "$OBS/lifetime.parquet" \
    "$OBS/response_latency.parquet"
  find "$BASELINES" -type f -print0 | sort -z | xargs -0 -r sha256sum
} > "$ACCEPT/production_inputs.sha256"
read -r INPUT_LOCK_SHA256 _ < <(sha256sum "$ACCEPT/production_inputs.sha256")

# 旧 phase=all shard 若没有同一 input lock 的生产锁，禁止被 --resume 静默复用。
PANEL_TEL="$ROOT/panel_win0930_1030/shards/date=2026-06-30.telemetry.json"
if test -e "$PANEL_TEL"; then
  test -r "$ACCEPT/production_lock.json"
  test "$(jq -er '.input_lock_sha256' "$ACCEPT/production_lock.json")" = \
    "$INPUT_LOCK_SHA256"
fi

python scripts/run_formal_panel.py \
  --start 2026-06-30 --end 2026-06-30 \
  --phase all --workers 16 --resume
jq -e \
  --arg revision "$(git rev-parse HEAD)" \
  --arg approval_record "$APPROVAL_RECORD" \
  --arg input_lock_sha256 "$INPUT_LOCK_SHA256" \
  '
    if (
      .date == "2026-06-30"
      and .phase == "all"
      and .output_rows == (.expected_codes | length)
    ) then {
      revision: $revision,
      approval_record: $approval_record,
      input_lock_sha256: $input_lock_sha256,
      date,
      phase,
      fingerprint,
      registry_hash,
      scorer_registry_hash,
      engine_config_hash,
      formal_columns_hash,
      expected_codes_hash,
      universe_fingerprint,
      output_rows
    } else error("production canary telemetry failed validation")
    end
  ' "$PANEL_TEL" > "$ACCEPT/production_lock.json"

# 当前 production label CLI 仍是独立 scheduler；先把这一条剩余的重复 L2 路径纳入 canary。
python scripts/build_labels_d1_1030.py \
  --start 2026-06-30 --end 2026-06-30 \
  --extract-workers 16 --compute-workers 16
python scripts/build_nonrandom_placebo.py \
  --date 2026-06-30 --output-root "$ROOT" --resume
python scripts/build_idio_decomposition.py \
  --date 2026-06-30 --liquidity-groups "$LIQ" \
  --output-root "$ROOT" --resume

CANARY_ROWS="$(jq -er '.output_rows' "$PANEL_TEL")"
LABEL_MANIFEST="$ROOT/labels_d1_1030/shards/date=2026-06-30.manifest.json"
NONRANDOM_MANIFEST="$ROOT/stage2/nonrandom_placebo_v1/shards/date=2026-06-30.manifest.json"
IDIO_MANIFEST="$ROOT/stage2/idiosyncratic_active_v1/shards/date=2026-06-30.manifest.json"
jq -e -s --argjson rows "$CANARY_ROWS" '
  length == 3
  and .[0].date == "2026-06-30"
  and .[0].output_rows == .[0].expected_code_count
  and .[0].output_rows >= $rows
  and all(.[1:][];
    .date == "2026-06-30"
    and .stock_rows == $rows
    and .l2_replay_count == 0
    and .return_labels_read == false
  )
' "$LABEL_MANIFEST" "$NONRANDOM_MANIFEST" "$IDIO_MANIFEST" >/dev/null
python - "$ROOT" 2026-06-30 <<'PY'
from pathlib import Path
import sys

import pandas as pd

root, day = Path(sys.argv[1]), sys.argv[2]
panel = pd.read_parquet(
    root / "panel_win0930_1030" / "shards" / f"date={day}.parquet",
    columns=["date", "code"],
)
labels = pd.read_parquet(
    root / "labels_d1_1030" / "shards" / f"date={day}.parquet",
    columns=["date", "code"],
)
for name, frame in (("panel", panel), ("labels", labels)):
    if frame.duplicated(["date", "code"]).any():
        raise SystemExit(f"{name} has duplicate keys on {day}")
panel_codes = set(panel["code"].astype(str).str.zfill(6))
label_codes = set(labels["code"].astype(str).str.zfill(6))
missing = sorted(panel_codes - label_codes)
if missing:
    raise SystemExit(f"labels miss {len(missing)} panel codes on {day}: {missing[:10]}")
print(f"label-key-coverage date={day} panel_codes={len(panel_codes)} missing=0")
PY

sha256sum \
  "$PANEL_TEL" \
  "$LABEL_MANIFEST" \
  "$NONRANDOM_MANIFEST" \
  "$IDIO_MANIFEST" \
  > "$ACCEPT/canary_outputs.sha256"
sha256sum -c "$ACCEPT/production_inputs.sha256"
jq . "$ACCEPT/production_lock.json"
```

**合并内容与依赖顺序**：原第 11 步 baseline 提前到首次 production panel 之前；同一 canary 块再顺序完成 stock-day 全因子、formal9、f48/f49 和 f53。primary stock-day 因子由 `run_formal_panel.py` 在同一股票日回放内共享 lifecycle、prestate、pair、market-impact、placebo 等中间产物后统一计算，不再逐因子启动。f48/f49 与 f53 保留各自原子 shard/manifest，但都只读第一阶段产物，`l2_replay_count=0`。**当前唯一不能仅靠改 RUNBOOK 消掉的重复**：正式 `build_labels_d1_1030.py` 尚无“挂到 formal panel scheduler”的 CLI，所以标签仍会做第二次整日 trade 抽取；pilot 已共享，production 要完全共享需另改入口代码。**fail-closed**：baseline 来源/normalizer 未批准、历史 observation 缺失、审批记录或 hash 漂移、旧未锁定 shard、canary 任一 manifest/资源/磁盘门失败，都不得进入第 11 步。**【用户回填】**：baseline 覆盖、input lock、canary 行数/三表行数、factor coverage/H_k、标签 coverage、stage-2 分布、timing/RSS/磁盘投影。

## 11. 全量生产流水线

**一个人工启动块；块内按 panel → labels → stage-2 的依赖顺序执行**

```bash
cd "$SIRUI_REPO_ROOT"
source scripts/server-env.sh
set -euo pipefail
shopt -s nullglob

ROOT="$SIRUI_OUTPUT_ROOT/algobench"
ACCEPT="$ROOT/reports/acceptance"
LIQ="$ROOT/anchors/liquidity_group_strict_prior_v1.parquet"
test -r "$ACCEPT/production_lock.json"
test -r "$ACCEPT/canary_outputs.sha256"
sha256sum -c "$ACCEPT/production_inputs.sha256"
read -r INPUT_LOCK_SHA256 _ < <(sha256sum "$ACCEPT/production_inputs.sha256")
IFS=$'\t' read -r \
  LOCKED_INPUT_SHA256 \
  APPROVED_REGISTRY_HASH \
  APPROVED_SCORER_HASH \
  APPROVED_ENGINE_HASH \
  APPROVED_COLUMNS_HASH \
  < <(jq -er '[
    .input_lock_sha256,
    .registry_hash,
    .scorer_registry_hash,
    .engine_config_hash,
    .formal_columns_hash
  ] | @tsv' "$ACCEPT/production_lock.json")
test "$LOCKED_INPUT_SHA256" = "$INPUT_LOCK_SHA256"

# 首次 full run 只允许已锁定 canary 这一份 phase=all；marker 让同一 input lock 的中断任务可安全 resume。
FULL_RUN_MARKER="$ACCEPT/full_run_input_lock.json"
if test -e "$FULL_RUN_MARKER"; then
  test "$(jq -er '.input_lock_sha256' "$FULL_RUN_MARKER")" = \
    "$INPUT_LOCK_SHA256"
else
  EXISTING_TELEMETRIES=("$ROOT"/panel_win0930_1030/shards/date=*.telemetry.json)
  for telemetry in "${EXISTING_TELEMETRIES[@]}"; do
    day="$(basename "$telemetry" .telemetry.json)"
    day="${day#date=}"
    phase="$(jq -er '.phase' "$telemetry")"
    if [[ "$phase" == "all" && "$day" != "2026-06-30" ]]; then
      echo "unlocked phase=all shard exists: $telemetry" >&2
      exit 1
    fi
  done
  jq -n \
    --arg revision "$(git rev-parse HEAD)" \
    --arg input_lock_sha256 "$INPUT_LOCK_SHA256" \
    '{revision: $revision, input_lock_sha256: $input_lock_sha256}' \
    > "$FULL_RUN_MARKER.tmp"
  mv "$FULL_RUN_MARKER.tmp" "$FULL_RUN_MARKER"
fi

# 一次 full panel 启动覆盖全部已注册 stock-day 因子；canary 同 fingerprint 自动 resume。
python scripts/run_formal_panel.py \
  --start 2020-01-02 --end 2026-07-01 \
  --phase all --workers 16 --resume

# 只把经过 phase/hash/完整行数校验的 production telemetry 写入 stage-2 白名单。
TELEMETRIES=("$ROOT"/panel_win0930_1030/shards/date=*.telemetry.json)
(( ${#TELEMETRIES[@]} > 0 ))
: > "$ACCEPT/production_dates.txt"
for telemetry in "${TELEMETRIES[@]}"; do
  day="$(basename "$telemetry" .telemetry.json)"
  day="${day#date=}"
  if [[ "$day" < "2020-01-02" || "$day" > "2026-07-01" ]]; then
    continue
  fi
  jq -e \
    --arg day "$day" \
    --arg registry "$APPROVED_REGISTRY_HASH" \
    --arg scorer "$APPROVED_SCORER_HASH" \
    --arg engine "$APPROVED_ENGINE_HASH" \
    --arg columns "$APPROVED_COLUMNS_HASH" '
      .date == $day
      and .phase == "all"
      and .registry_hash == $registry
      and .scorer_registry_hash == $scorer
      and .engine_config_hash == $engine
      and .formal_columns_hash == $columns
      and .output_rows == (.expected_codes | length)
    ' "$telemetry" >/dev/null
  printf '%s\n' "$day" >> "$ACCEPT/production_dates.txt"
done
sort -u -o "$ACCEPT/production_dates.txt" "$ACCEPT/production_dates.txt"
test -s "$ACCEPT/production_dates.txt"

# 当前正式入口的第二次、也是唯一剩余的 L2 trade 抽取。
python scripts/build_labels_d1_1030.py \
  --start 2020-01-02 --end 2026-07-01 \
  --extract-workers 16 --compute-workers 16

# labels 是 szse_all，panel 是有 L2 的子集；一次扫描确认每个 panel 键都有对应 label 键。
python - "$ROOT" "$ACCEPT/production_dates.txt" <<'PY'
from pathlib import Path
import sys

import pandas as pd

root = Path(sys.argv[1])
dates = [
    value.strip()
    for value in Path(sys.argv[2]).read_text(encoding="utf-8").splitlines()
    if value.strip()
]
for day in dates:
    panel = pd.read_parquet(
        root / "panel_win0930_1030" / "shards" / f"date={day}.parquet",
        columns=["date", "code"],
    )
    labels = pd.read_parquet(
        root / "labels_d1_1030" / "shards" / f"date={day}.parquet",
        columns=["date", "code"],
    )
    for name, frame in (("panel", panel), ("labels", labels)):
        if frame.duplicated(["date", "code"]).any():
            raise SystemExit(f"{name} has duplicate keys on {day}")
    panel_codes = set(panel["code"].astype(str).str.zfill(6))
    label_codes = set(labels["code"].astype(str).str.zfill(6))
    missing = sorted(panel_codes - label_codes)
    if missing:
        raise SystemExit(
            f"labels miss {len(missing)} panel codes on {day}: {missing[:10]}"
        )
print(f"label-key-coverage dates={len(dates)} missing=0")
PY

# 两个 stage-2 processor 合并在同一日期循环，不扫 phase=train 或未批准 shard，也不重放 L2。
while IFS= read -r day; do
  telemetry="$ROOT/panel_win0930_1030/shards/date=$day.telemetry.json"
  rows="$(jq -er '.output_rows' "$telemetry")"
  python scripts/build_nonrandom_placebo.py \
    --date "$day" --output-root "$ROOT" --resume
  python scripts/build_idio_decomposition.py \
    --date "$day" --liquidity-groups "$LIQ" \
    --output-root "$ROOT" --resume

  label_manifest="$ROOT/labels_d1_1030/shards/date=$day.manifest.json"
  nonrandom_manifest="$ROOT/stage2/nonrandom_placebo_v1/shards/date=$day.manifest.json"
  idio_manifest="$ROOT/stage2/idiosyncratic_active_v1/shards/date=$day.manifest.json"
  jq -e -s --arg day "$day" --argjson rows "$rows" '
    length == 3
    and .[0].date == $day
    and .[0].output_rows == .[0].expected_code_count
    and .[0].output_rows >= $rows
    and all(.[1:][];
      .date == $day
      and .stock_rows == $rows
      and .l2_replay_count == 0
      and .return_labels_read == false
    )
  ' "$label_manifest" "$nonrandom_manifest" "$idio_manifest" >/dev/null
done < "$ACCEPT/production_dates.txt"

sha256sum -c "$ACCEPT/production_inputs.sha256"
```

**合并结果**：操作人只启动一次全量块。全部 primary stock-day 因子共用第一阶段回放和 shared artifacts；formal9 作为当前独立入口完成第二次 trade 抽取；f48/f49 与 f53 在同一逐日循环内消费已批准的 raw panel，保持独立产物但不访问 L2。第 7 步 `phase=train` shard 即使留在同一根，也不会进入 stage-2 白名单。**验收**：full panel 命令失败日为 0；白名单内每日电报码、四项 hash、行数一致；labels 自身行数等于其 `szse_all` expected count 且覆盖全部 panel 键；两类 stage-2 每日行数等于 raw panel；分数仅 `[0,1]`/NaN，NaN 有原因；末尾 input lock 复核通过。**resume 粒度**：panel、labels、两个 stage-2 都按完整日 resume；canary 自动跳过，输入变化则对应完整日失效。**资源/磁盘门**：workers≤16；按 canary 投影持续记录真实 p50/p95/max、RSS 和每日 bytes，超门立即停止，不拆小时、不删除 raw。**【用户回填】**：生产日期数/股票日、失败/blocked、factor/formal9 coverage、H_k、置换有效率、idio 分组覆盖、timing/RSS/磁盘。

## 12. notebook 全 inventory、最终验收与归档

**一个人工启动块**

```bash
cd "$SIRUI_REPO_ROOT"
source scripts/server-env.sh
set -euo pipefail

ROOT="$SIRUI_OUTPUT_ROOT/algobench"
ACCEPT="$ROOT/reports/acceptance"
mkdir -p "$ROOT/reports"
sha256sum -c "$ACCEPT/production_inputs.sha256"

# --execute 会先生成再执行，不再重复调用一次无 --execute 的 dry run。
python scripts/build_formal_notebooks.py --execute --kernel rq
python scripts/validate_preregister.py --json \
  > "$ROOT/reports/final_preregister_inventory.json"

# 一次顺序扫描锁定最终日 shard/manifest；不重算因子，也不访问 L2。
: > "$ACCEPT/production_artifacts.sha256"
while IFS= read -r day; do
  sha256sum \
    "$ROOT/panel_win0930_1030/shards/date=$day.parquet" \
    "$ROOT/panel_win0930_1030/shards/date=$day.telemetry.json" \
    "$ROOT/labels_d1_1030/shards/date=$day.parquet" \
    "$ROOT/labels_d1_1030/shards/date=$day.manifest.json" \
    "$ROOT/stage2/nonrandom_placebo_v1/shards/date=$day.parquet" \
    "$ROOT/stage2/nonrandom_placebo_v1/shards/date=$day.manifest.json" \
    "$ROOT/stage2/idiosyncratic_active_v1/shards/date=$day.parquet" \
    "$ROOT/stage2/idiosyncratic_active_v1/shards/date=$day.manifest.json" \
    >> "$ACCEPT/production_artifacts.sha256"
done < "$ACCEPT/production_dates.txt"
find 因子/algobench/research/新factors -type f -name '*.ipynb' -print0 \
  | sort -z | xargs -0 -r sha256sum \
  > "$ACCEPT/notebooks.sha256"
test -s "$ACCEPT/notebooks.sha256"

du -sh \
  "$ROOT/anchors/raw/reference" \
  "$ROOT/panel_win0930_1030" \
  "$ROOT/pair_candidates" \
  "$ROOT/placebo_sufficient" \
  "$ROOT/hist_baselines" \
  "$ROOT/stage2" \
  "$ROOT/labels_d1_1030"
df -h "$SIRUI_OUTPUT_ROOT" "$SIRUI_SCRATCH_ROOT"

sha256sum \
  "$ACCEPT/production_inputs.sha256" \
  "$ACCEPT/production_lock.json" \
  "$ACCEPT/canary_outputs.sha256" \
  "$ACCEPT/full_run_input_lock.json" \
  "$ACCEPT/production_dates.txt" \
  "$ACCEPT/production_artifacts.sha256" \
  "$ACCEPT/notebooks.sha256" \
  "$ROOT/reports/final_preregister_inventory.json" \
  > "$ACCEPT/final_acceptance_bundle.sha256"
```

**合并内容**：原 notebook 生成、执行和最终 inventory/hash/磁盘归档合成一块，并删除了会被 `--execute` 再生成一次的冗余 dry-run 命令。每本 notebook 仍读取完整 panel/labels；要进一步把多 notebook 的重复读取合成一次，需要修改 notebook builder/执行架构，不应在 RUNBOOK 中伪装成已完成。**验收**：生成/执行数量动态等于 active inventory，失败 0；f53 有 raw×idio 四象限；最终 panel/labels/stage-2 日产物和 notebooks 均写入 hash inventory；input lock、production lock、日期白名单、canary 和 final inventory 可相互追溯；真实磁盘/RSS/耗时来自 telemetry、manifests 和服务器日志。当前仓库没有单独的“coverage/failure/resource 总报告 finalizer”，因此不得仅凭文件名声称这些报告已自动生成。**fail-closed**：notebook、hash、inventory、磁盘门或未解释的 NaN/失败任一不通过，均不放行。**【用户回填】**：generated/executed/failed、分层计数、最终 coverage/失败/blocked、资源、报告路径及 final bundle hash。

## 放行结论模板

只有第 1–12 步的真实结果均满足门禁，且第 9 步人工批准、第 10 步 production/input lock 与全链路 canary、第 11 步完整日期白名单、第 12 步最终 bundle 均存在，才可写 `PRODUCTION ACCEPTED`。否则写 `PARTIAL` 或 `BLOCKED` 并列出精确原因。旧时区错误 pilot、27/150 `ABORTED`、本地 2×2 合成结果和 smoke 均不得填入生产统计栏；第 8 步紧凑验收只能作为跨年端到端正确性证据，不得代替第 10 步 canary 或填入全量行数、coverage、耗时和磁盘统计。

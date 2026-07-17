# 正式因子服务器执行顺序

本 RUNBOOK 把“本地代码完成”“服务器 smoke”“服务器正式验收”“参数人工冻结”“全量生产”分成五道门。业务代码不得依赖示例服务器路径。每个新 shell 先把 `SIRUI_REPO_ROOT` 指向实际 checkout，`cd` 到仓库根后再 `source scripts/server-env.sh`；不得在 `因子/algobench` 等子目录直接使用相对 `source`。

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

## 8. 紧凑服务器正式验收（加载冻结参数；重日并入生产 canary）

**命令**

```bash
source scripts/server-env.sh
cd "$SIRUI_REPO_ROOT"
set -e -o pipefail
test -r 因子/algobench/configs/params_set01_frozen.yaml
sha256sum 因子/algobench/configs/params_set01_frozen.yaml
python scripts/run_pilot.py \
  --years 2020,2023,2026 \
  --days-per-year 1 \
  --stocks 3 \
  --workers 16 \
  --execute-notebook --kernel rq \
  2>&1 | tee /tmp/compact_acceptance_v2.log
grep -q 'status=executed' /tmp/compact_acceptance_v2.log
awk '
  /^factor_non_nan_coverage:/ { in_factor=1; next }
  /^year_single_stock_day_factor_seconds:/ { in_factor=0 }
  in_factor && ($NF + 0) > 0 { found=1 }
  END { exit(found ? 0 : 1) }
' /tmp/compact_acceptance_v2.log
```

**输入**：第 7 步 frozen overlay，2020/2023/2026 各 1 个缓存交易日、共同 universe 最多 3 股、执行代表 notebook，共约 9 stock-days。**输出路径**：`$SIRUI_OUTPUT_ROOT/pilot_win0930_1030_v2/full/{algobench,notebooks}`；`full` 是脚本现有 run kind/目录名，此处只代表“非 smoke 验收”，不再表示旧版 150 stock-days 完整 pilot。不得复用旧 `pilot_win0930_1030`、v2 smoke 或正式根。**schema/manifest**：checklist 覆盖 frozen overlay、factor coverage、panel rows、YAML/engine 列关系、formal9 coverage、timing 与 notebook。**验收**：3 个日 shard、9 个预期股票日全部完成，股票日键唯一，formal 列顺序动态一致；可执行正式列不能全部为 NaN，formal9 完成，代表 notebook 状态必须为实际执行成功而非仅 `generated_not_executed`，checklist 无失败。**blocked/fail-closed**：frozen overlay 缺失/hash 漂移、全部可执行正式列仍为 NaN、notebook 未实际执行时立即停止；pending/blocked 列只能 NaN 且有原因，不可用 smoke、旧 27/150 或旧时区结果补齐。**resume 粒度**：紧凑验收按整组选定日重跑，不恢复 scheduler 内部部分股票日；第 7 步 frozen overlay 变化后必须整组重跑。**资源门**：workers≤16，记录 p50/p95/max 和 RSS；该小样本只作异常预警，不作全市场线性外推。**磁盘门**：只确认验收根隔离和空间可写；全市场容量证据延后到第 10 步 production canary，canary 产物直接复用于全量。**失败排查**：先核对 frozen overlay 是否被引擎加载，再查 coverage、notebook、失败根和日志；禁止删除或拼入旧结果。**【用户回填】**：最终 revision、frozen overlay hash、9/9 实际完成数、三个年份 timing/coverage、formal9、notebook、磁盘/RSS。

## 9. 人工审核并冻结参数

**命令**

```bash
cd "$SIRUI_REPO_ROOT"
sha256sum \
  因子/algobench/configs/params_set01_frozen.yaml \
  因子/algobench/reports/PARAMS_SET01_CALIBRATION.md \
  因子/algobench/reports/calibration/params_set01_frozen_distributions.png
python scripts/validate_preregister.py --json
```

**输入**：第 7 步 frozen overlay、报告、图和候选统计，以及第 8 步紧凑验收结果。**输出路径**：人工签署的 revision/hash/审核记录（仓库外审批系统或 acceptance report）；不回写旧 preregister record。**schema/manifest**：审核记录绑定 Git revision、overlay hash、训练期、validator inventory 与紧凑验收结果。**验收**：审核人明确 `APPROVED`，必要公式/参数变化通过追加版本和 `supersedes_record_id`。**blocked/fail-closed**：无签名、hash 漂移、手改数值、参数不成对或第 8 步未通过即禁止第 10 步。**resume 粒度**：参数或校准输入变化回第 7 步重新定标，再重跑第 8 步并重新审核。**资源门**：只读审查。**磁盘门**：保留校准和紧凑验收证据，不删除失败版本。**失败排查**：对比 hash/revision/报告输入和紧凑验收日志；紧凑验收通过不等于批准。**【用户回填】**：审核人、时间、决定、三项 hash、紧凑验收结果、批准 revision。

## 10. 全量第一阶段 stock-day 因子（先 production canary，后全日期区间）

**命令**

```bash
source scripts/server-env.sh
cd "$SIRUI_REPO_ROOT"
# 先跑正式根中的一个全深市重日；通过后该完整日 shard 直接复用于下方全量。
python scripts/run_formal_panel.py \
  --start 2026-06-30 --end 2026-06-30 \
  --phase all --workers 16 --resume
jq . "$SIRUI_OUTPUT_ROOT/algobench/panel_win0930_1030/shards/date=2026-06-30.telemetry.json"

# canary 验收通过后，再启动全日期区间。
python scripts/run_formal_panel.py \
  --start 2020-01-02 --end 2026-07-01 \
  --phase all --workers 16 --resume
```

**输入**：批准的 frozen overlay、正式 universe/L2、reference cache；一股票日一次整日回放。**输出路径**：canary 与全量均写正式 `$SIRUI_OUTPUT_ROOT/algobench/panel_win0930_1030/`、`pair_candidates/`、`placebo_sufficient/`，不再建立独立重日中试根。**schema/manifest**：逐日 fingerprint、formal engine/scorer/preregister hash、expected codes、telemetry/availability/coverage/H_k；canary 与后续命令都使用 `--phase all`，因此相同输入下 fingerprint 一致。**验收**：先要求 2026-06-30 canary 的 eligible codes=panel rows、失败 0、列序一致、无 OOM、RSS 不越 128 GiB、artifact bytes 投影满足通用磁盘门；通过后才启动全日期区间。最终要求全研究日完整、键唯一、列序匹配动态 stock-day mapping、分数仅 `[0,1]`/NaN、失败日 0；stage-2 列不得伪装为 stock-day。**blocked/fail-closed**：canary 出现沪市 code、小时切片、重复抽取、OOM、缺 artifact、不完整日或磁盘投影超门时，不得启动全日期区间；历史 baseline 缺失的规格保留 NaN/明确 reason，不得填 0 或 fallback。**resume 粒度**：只恢复完整日 shard；canary 完成且 fingerprint 匹配时，全日期命令直接跳过该日，不重复抽取 L2；输入 fingerprint 改变则整日重算。**资源门**：不得更改 scheduler 并发语义；以 canary 的三表行数、p50/p95/max 和 RSS 决定是否保持 workers=16。**磁盘门**：先按 canary 的 pair/placebo/panel bytes 做全期投影并留 40% 安全系数，之后每批复核，超门停止。**失败排查**：先看 canary date/task telemetry，再看全量 daily/task/factor telemetry；不拆小时规避重日，绝不新增第二条 L2 网关。**【用户回填】**：canary 行数/三表行数/p50/p95/max/RSS/artifact bytes/磁盘投影，以及全量完成日/股票日、失败日、coverage、H_k、timing/RSS/磁盘。

## 11. strict-prior 历史 baseline

**命令**

```bash
source scripts/server-env.sh
cd "$SIRUI_REPO_ROOT"
OBS="$SIRUI_OUTPUT_ROOT/algobench/hist_observations/hist_observation_v1"
test -r "$OBS/activity.parquet"
test -r "$OBS/cancel_intensity.parquet"
test -r "$OBS/lifetime.parquet"
test -r "$OBS/response_latency.parquet"
python scripts/build_hist_baselines.py \
  --observation-root "$OBS" \
  --output-root "$SIRUI_OUTPUT_ROOT/algobench"
```

**输入**：四个已标准化、无结果字段的 observation parquet；当前仓库只提供 baseline builder，**没有授权从真实数据自动生成这四个输入的生产命令**，因此输入来源/normalizer 未经人工批准时本步保持 blocked。**输出路径**：`hist_baselines/hist_baseline_v1/date=.../`。**schema/manifest**：activity/cancel_intensity/lifetime/response_latency，每行 `version_date < effective_date`、calibration、history count；manifest `strict_prior_day=true`。**验收**：禁词扫描通过，strict prior 与训练边界成立，股票/流动性组 fallback 身份不混写。**blocked/fail-closed**：任一 observation 缺失、来源未审、条件样本不足即相关 f08/f09/f50 NaN；baseline 缺失不视为 0。**resume 粒度**：builder 以完整 baseline artifact 原子写；输入变更整套重建。**资源门**：只读派生 observation，不访问 Doris/RQData。**磁盘门**：实测 observation/baseline 体积后纳入总门。**失败排查**：先查输入 schema、禁词、严格日期；不得跳过 response_latency 解锁 f50。**【用户回填】**：input producer/revision/hash、四类行数、baseline 覆盖/失败原因、体积/耗时。

## 12. placebo 与 raw/idiosyncratic 正式二阶段

**命令**

```bash
source scripts/server-env.sh
cd "$SIRUI_REPO_ROOT"
LIQ="$SIRUI_OUTPUT_ROOT/algobench/anchors/liquidity_group_strict_prior_v1.parquet"
test -r "$LIQ"
for shard in "$SIRUI_OUTPUT_ROOT"/algobench/panel_win0930_1030/shards/date=*.parquet; do
  day="$(basename "$shard" .parquet)"; day="${day#date=}"
  python scripts/build_nonrandom_placebo.py --date "$day" \
    --output-root "$SIRUI_OUTPUT_ROOT/algobench" --resume
  python scripts/build_idio_decomposition.py --date "$day" \
    --liquidity-groups "$LIQ" \
    --output-root "$SIRUI_OUTPUT_ROOT/algobench" --resume
done
```

**输入**：完成的 raw panel/telemetry、pair candidates、placebo sufficient、strict-prior liquidity groups、批准参数；不读收益/标签。**输出路径**：`stage2/nonrandom_placebo_v1/`（f48/f49）与 `stage2/idiosyncratic_active_v1/`（f53 raw/idio）。**schema/manifest**：执行阶段、输入 fingerprint/config hash、seed/置换/失败原因、cross-section coverage、`return_labels_read=false`、`l2_replay_count=0`。**验收**：raw/idio count/qty/amount 成对、范围合法、条件不足 NaN、同输入 resume 幂等、任一输入变化自动失效。**blocked/fail-closed**：参数/分组/完整 raw 日缺失、有效置换/横截面不足时不得宽松 fallback；两只股票合成机制不能替代真实分布验收。**resume 粒度**：完整 stage-2 日 shard；绝不重抽 L2。**资源门**：用第 10 步 production canary artifact 规模和小批 stage-2 实测设内存。**磁盘门**：每日记录 stage2 bytes，超门停止。**失败排查**：manifest failure reasons、source specification IDs（f10_both/f03_hybrid）、输入 hash；不删 raw。**【用户回填】**：置换有效率、失败原因、idio 分组覆盖、四象限统计、耗时/RSS/磁盘。

## 13. 全量 formal9 标签

**命令**

```bash
source scripts/server-env.sh
cd "$SIRUI_REPO_ROOT"
python scripts/build_labels_d1_1030.py \
  --start 2020-01-02 --end 2026-07-01 \
  --extract-workers 16 --compute-workers 16
```

**输入**：同一 reference price batch 与 scheduler 整日 trade 内存切片；D1 只取 `[09:30,10:30)` 最后一笔有效成交，D2/D3/D4 来自 cache。**输出路径**：`labels_d1_1030/shards/`、逐日 manifest 与 audit。**schema/manifest**：10 个价格、9 个收益、price batch fingerprint、label schema/config hash。**验收**：键唯一、D1 终止 2026-07-01、cache 覆盖 D4、naive/aware 语义一致、停牌/不可成交边界 NaN、formal9 coverage 如实记录。**blocked/fail-closed**：VWAP audit/fingerprint/date coverage 不一致或 10:30 全 NaN 异常即停止。**resume 粒度**：相同 fingerprint 日 shard跳过；batch 变化日 shard失效。常规不使用 `--force`。**资源门**：extract/compute workers 均为 16，并继续记录 RSS。**磁盘门**：记录 labels 总量并纳入总门。**失败排查**：先查第 4/5 步和 manifest，不以全天 close 代替。**【用户回填】**：完成日/行数、九列 coverage、NaN 原因、fingerprint、耗时/磁盘。

## 14. notebook 全 inventory 生成与执行

**命令**

```bash
source scripts/server-env.sh
cd "$SIRUI_REPO_ROOT"
python scripts/build_formal_notebooks.py
python scripts/build_formal_notebooks.py --execute --kernel rq
```

**输入**：当前 active 非 blocked/rejected inventory、正式 `panel_win0930_1030`（含 stage-2 merge）与 formal9 labels。**输出路径**：`因子/algobench/research/新factors/<layer>/<short_alias>.ipynb`。**schema/manifest**：每本 1 markdown + 4 code cells，元数据含完整列/logic/layer/version/params/aggregation/decomposition/splits/execution identity；固定 `fl.evaluate(..., labels="formal9")`。**验收**：生成数动态等于 active inventory，别名/路径唯一安全，执行失败 0；f53 含 raw×idio 四象限。**blocked/fail-closed**：stage-2 尚未产出或列全 NaN 时 notebook 明确失败，不能生成看似有效评价；禁止读历史 attention 27 列。**resume 粒度**：可用 `--only-layer` 重跑失败层；单本原子写。**资源门**：按层执行，kernel/内存峰值留档。**磁盘门**：notebook output/plots 纳入预算。**失败排查**：先核对 panel/labels/inventory 和 stage2，不跳过失败 notebook。**【用户回填】**：generated/executed/failed、分层计数、kernel、耗时/RSS/磁盘。

## 15. coverage、fingerprint、磁盘、失败任务与报告归档

**命令**

```bash
source scripts/server-env.sh
cd "$SIRUI_REPO_ROOT"
python scripts/validate_preregister.py --json > \
  "$SIRUI_OUTPUT_ROOT/algobench/reports/final_preregister_inventory.json"
du -sh \
  "$SIRUI_OUTPUT_ROOT/algobench/anchors/raw/reference" \
  "$SIRUI_OUTPUT_ROOT/algobench/panel_win0930_1030" \
  "$SIRUI_OUTPUT_ROOT/algobench/pair_candidates" \
  "$SIRUI_OUTPUT_ROOT/algobench/placebo_sufficient" \
  "$SIRUI_OUTPUT_ROOT/algobench/hist_baselines" \
  "$SIRUI_OUTPUT_ROOT/algobench/stage2" \
  "$SIRUI_OUTPUT_ROOT/algobench/labels_d1_1030"
df -h "$SIRUI_OUTPUT_ROOT" "$SIRUI_SCRATCH_ROOT"
```

**输入**：第 1–14 步所有 manifests/telemetry/reports。**输出路径**：`$SIRUI_OUTPUT_ROOT/algobench/reports/` 下 final inventory、coverage、fingerprint、failure、resource 和 acceptance 索引。**schema/manifest**：每个报告绑定 Git revision、config/preregister/frozen/reference fingerprints；库存从 validator 动态生成。**验收**：失败任务 0 或明确 blocked map；日/code/列 schema 一致；raw/idio pair 完整；所有磁盘/RSS/耗时为真实值；归档可追溯到 manifests。**blocked/fail-closed**：缺报告、hash 漂移、未解释 NaN/失败、磁盘超门或人工 theta 记录缺失均不放行全量结论。**resume 粒度**：回到对应最小完整日/batch/layer重跑；不自动删除任何历史或中止产物。**资源门**：最终实测不越 quota。**磁盘门**：实测总量 × 1.4 < 可用空间 80%，否则停止扩展。**失败排查**：按 revision→config→reference→raw day→baseline→stage2→labels→notebook 顺序核对 fingerprint。**【用户回填】**：最终 acceptance 决定、所有真实数字、失败/blocked 清单、报告路径和 hash。

## 放行结论模板

只有第 1–15 步的真实结果均满足门禁，且第 9 步人工批准存在，才可写 `PRODUCTION ACCEPTED`。否则写 `PARTIAL` 或 `BLOCKED` 并列出精确原因。旧时区错误 pilot、27/150 `ABORTED`、本地 2×2 合成结果和 smoke 均不得填入生产统计栏；第 8 步 9 stock-days 紧凑验收只能作为端到端正确性证据，不得代替第 10 步 canary 或填入全量行数、coverage、耗时和磁盘统计。

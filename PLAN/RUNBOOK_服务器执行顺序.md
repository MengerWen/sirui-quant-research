# 正式因子服务器执行顺序

> **2026-07-24 response acceptance 覆盖规则：** 本轮 2026Q2 日内 response
> 剩余验收只执行
> `2026-07-24-Task12核对与单日正式测速最高效率续跑实施计划.md`。原 RUNBOOK
> 中的训练 benchmark、完整 handoff copy、旧 canary 保留和旧单日 wrapper 命令
> 均不得用于本轮 Task 12/13。三股 legacy/optimized 只在 `/tmp` 临时根核对；
> 正式 2026-04-01 optimized output 写
> `/home/wenjie/hdd-store` 的 S3FS，scratch 写 `/tmp`。两份 compact JSON
> 回传本地并验证后删除本轮服务器 raw results、runtime 和旧无效 canary。
> 中等股票重复验收继续删除；正式 Q2 未获批准，必须停在用户 Gate。

本 RUNBOOK 把“本地代码完成”“服务器 smoke”“服务器正式验收”“参数人工冻结”“全量生产”分成五道门。第 8 步以后按**人工启动块**计数：每个编号中的 bash block 整块复制执行，以尽量少的人工启动完成尽量多的可还原工作；块内仍保留有依赖顺序的原子命令和 fail-closed 校验，不用后台并发掩盖失败。业务代码不得依赖示例服务器路径。每个新 shell 先把 `SIRUI_REPO_ROOT` 指向实际 checkout，`cd` 到仓库根后再 `source scripts/server-env.sh`；不得在 `因子/algobench` 等子目录直接使用相对 `source`。

## 当前证据边界（2026-07-22）

> **当前正式状态：STEP7A blocked by real 100 GiB OOM；7B 禁止启动。**

- revision `1da6f17898ff07ad413f295698b9f90e5c24da93` 的正式 7A 已被拒绝：scope `MemoryPeak=100 GiB`，正好达到 `MemoryMax=100G`；`memory.events` 为 `oom=6`、`oom_kill=2`；业务退出 `137`；`killed_by_guard=false`。这是内核 cgroup OOM，不是 watchdog 主动终止。人工停止 scope 只用于清理残留 worker、让旧 guard 最终发布失败 manifest，不是 OOM 原因。
- 该失败 RUN_DIR、partial panel shards、pair candidates 和 placebo sufficient 必须永久保留，禁止删除、覆盖或复用。失败 RUN_DIR 不得出现 `STEP7A_SUCCESS.json`，不得写入 `CHAIN.jsonl.d/7A.tsv`；禁止手工修补 marker 或 CHAIN。
- OOM 前已通过的门保持有效事实记录：VWAP audit `passed=true`、`eligible_rows=4186515`、`valid_vwap_rows=4186515`、`coverage=1.0`、`out_of_range=0`；data_time gate、current revision smoke、L1 cache validation、728 个训练交易日（2020-01-02 至 2022-12-30）、no L2 queries/no RQData preflight 与 acceptance lock 均通过。因此本次失败归因于正式 7A 的真实内存驻留和 OOM 后进程回收，不归因于数据门、VWAP 或 preflight。
- 修复 revision 在真实服务器通过四日训练 canary 前，不得启动完整 7A；完整 7A 的新 `STEP7A_SUCCESS.json` 正确进入 CHAIN 前，不得启动 7B。不得通过提高 100G、修改 4/8/8、减少训练日期或用单日 smoke 规避。

- 本地代码、合成测试、动态 preregister validator 已完成；服务器真实结果不在本地伪造。
- 第一轮完整 pilot 存在 `data_time` 双重时区偏移，D1 10:30 和九标签异常；其 coverage 与耗时全部作废，不得用于生产估算。
- 修复后的旧 pilot 在 27/150 stock-days 人工中止，状态固定为 **`ABORTED`**；它只证明 L1 cache/audit 和真实因子计算能启动，不代表 panel、formal9、notebook、完整 coverage 或最终 pilot 通过。
- 最终代码 revision 的紧凑验收只用于证明跨年份端到端链路正确，不用于估算全量时间、内存或磁盘。2026-06-30 全深市重日作为 `--phase all` production canary；canary 通过后，其完整日 shard 仅在 fingerprint 与 input lock 一致时由全量 `--resume` 复用。smoke 不能替代紧凑验收，紧凑验收和 production canary 都不能替代 theta 人工审核；theta 未人工批准不得进入全量阶段。
- 本 RUNBOOK 不授权自动删除任何中止、历史、smoke 或正式产物。旧产物、时区错误产物、v2 smoke、v2 紧凑验收、OOM 失败 RUN_DIR、partial shards/candidates 和正式输出必须分根保存。
- 所有 `【用户回填】` 项必须来自真实服务器命令；不得编造耗时、coverage、磁盘、placebo 分布或 idio 分布。

### 2026-07-22 零全量 pair 单日 Gate B（覆盖旧“待执行”描述）

- revision `c11eba7` 已完成五股和完整 `2020-01-02` 的
  `shadow/store` 对 `sufficient/stream` 比较。完整日 funnel 为
  `1,531,997,551 / 678,339,937 / 660,181,415`，2,196 份 calibration
  与 placebo manifest 逐字段相同，1,221 个业务 panel 列逐值相同。
- `sufficient/stream` 的 `pair_candidate_materialized_stock_count=0`，没有
  `pair_candidates` 和 `.pair-candidate-staging`；scope peak
  `23,265,878,016` bytes，OOM/max/watchdog 均未触发。完整证据和 hash 见
  `PLAN/formal-streaming-rollout-checklist.md`。
- 安全默认继续固定为
  `--train-artifact-mode full --pair-scoring-mode store --event-replay-mode legacy`。
  Gate B 不等于参数人工批准，不自动切换默认值。
- 正式三年 frozen parameters 仍不存在。任何仅为 scorer 代码路径审计生成的
  单日覆盖层必须标记 `production_frozen=false`，不得进入 Git、正式 output root、
  notebook 或研究结论。
- `event_prestate + lifecycle` 已成为剩余主要纯计算热点，因此提供
  `legacy|shadow|fused`；首次真实 canary 必须显式使用 `shadow`，差异立即失败。
- 每次服务器报告必须归档 revision、dirty 状态、完整命令、universe/config hash、
  artifact/scoring/storage/commit schema、cache retained bytes、shadow 对比和冻结
  基线对比。发布状态以 rollout checklist 为准。

### 2026-07-22 Task 14 三模式单日实测（覆盖后续“待测”描述）

- revision `0c3ca6efa0f3102e121dc17972b991cfce09fa59` 已在三个独立新根完成
  `full/store/legacy`、`shadow/shadow/shadow`、`sufficient/stream/fused` 的完整
  `2020-01-02` 单日运行；wall 为 `1154.305 / 1361.677 / 829.836s`，scope peak
  为 `18,452,070,400 / 23,530,426,368 / 17,522,593,792 B`。
- 三轮均为 2,196 股、CPU quota 16、extract 2、compute 16、queue 32、parser 4、
  table parallelism 3、MemoryMax 100G；swap/throttle/OOM/max/watchdog 均为 0。
- 三模式 panel 除 `config_hash` 外的 1,221 个业务列逐值相同，pair funnel/facts、
  calibration、placebo 与 L2 query identity 精确相同。正式模式只有 200 个输出文件，
  pair/staging root 均不存在，Parquet sink、materialized stock、durable pair file
  均为 0。
- 精确比较留在
  `/home/wenjie/hdd-store/scratch/sirui/task14-final/three_mode_comparison.json`；三个
  不可变运行根、完整 absolute/delta/ratio、sink 和剩余热点见
  `PLAN/formal-streaming-rollout-checklist.md`。
- 三组组合同时改变 artifact、pair scoring 和 event replay，只是观察性比较，不是
  逐变量因果 A/B，也没有性能 PASS/FAIL。正式参数仍缺失，完整日 active scorer 门
  和默认值切换仍须人工决定。

### DEFERRED：本阶段不执行多日服务器测试

只有用户审阅单日三模式结果并明确授权后，才可运行本 RUNBOOK 中任何四日、五日、
20 日或 728 日命令。旧章节保留的是未来正式流程和历史事故证据，不构成本轮执行
授权。当前允许的服务器范围只有独立新 output root 的单日和明确列出的五股单日
canary。

零全量落盘修复后的单日与未来多日运行还必须遵守以下边界：

- 每个交易日的三条 L2 SQL 都固定使用同日 exclusive upper bound
  `<date> 10:30:00`，不得只在客户端读取完整日后裁剪；query telemetry 必须恰有
  order/trade/cancel 三条，并记录 upper bound、table parallelism、rows、bytes、
  first-row、elapsed 和 peak RSS；
- 单日内 order/trade/cancel 最多三路并行。启动前验证
  `table_parallelism × parser_threads <= CPU quota`，否则 fail-closed；
- 多日 scheduler 只允许下一日提取与当前日计算重叠。当前日完成 callback、原子发布
  日 manifest、释放重 payload 和 materialized-day permit 后，才允许继续推进；
- scheduler 只保留受 `compute_queue_depth` 限制的在途 task 和受
  `materialized_day_limit` 限制的日切片；callback 返回后丢弃已完成日的 task result，
  因此父进程 payload 上界由这两个限制决定，不随请求的总日期数线性增长；
- `sufficient/stream` 不创建 pair root、staging 或全量 pair Parquet；日级 calibration、
  placebo 与 summary 只通过固定 hash bucket 写入 scratch，再由父进程原子发布；
- 每日 bucket 先写 run-owned fragment，再写不可变 generation，最后原子更新日 manifest
  指针。未完成 generation 没有 canonical 指针，所以读者不可见；resume 只认已发布且
  identity/hash 校验通过的日 manifest，不把存在 fragment 当作完成；
- scratch 只允许放可重建的受控派生工件和审计覆盖层。正式 output、冻结参数、失败
  guard manifest 与 acceptance chain 不得搬入 scratch，也不得自动清理历史证据。
  失败时保留该 run-owned fragment 供诊断；只有日提交成功后才能清理该运行精确拥有的
  fragment，清理前必须确认解析后的路径仍位于本次 scratch 子树，禁止通配符、跨运行
  清理或删除 scratch/output 根。

未来经用户授权的多日运行必须采用两遍语义：第一遍按日生成训练充分统计并提交，完成
全局校准和人工参数批准后，第二遍按日正式评分；允许重新枚举候选边，但两遍均不得
重新落盘全量 pair。任一日失败时该日 manifest 不发布，已成功日保持可读，resume
只从首个未提交日继续。以上是代码/运行契约，不构成本轮真实多日执行授权。

通用资源门：panel、labels 与 pilot 固定使用 `extract pool=4 / compute=8 / Arrow parser threads=8`，运行期间不得改变这三项参数。`extract_workers=4` 是 executor pool 配置，不等于允许四个完整交易日驻留；`materialized_day_limit=1` 是独立硬门。scheduler manifest 必须记录 `materialized_day_limit=1`、`max_materialized_days_observed<=1` 和 `max_compute_tasks_in_flight_observed<=8`。当前日所有 compute future 排空、`RawDaySlice` 引用清除并释放 permit 后，下一完整日才可物化。第 1–5 步不以本地 scratch 挂载为前置条件：它们使用现有可写的 `$HOME/hdd-store`，缺少的默认目录可直接创建；不探测、不尝试写入未授权的受管挂载。从第 6 步 smoke 开始检查 `$SIRUI_OUTPUT_ROOT` 与 `$SIRUI_SCRATCH_ROOT` 可写；`s3fs df` 的虚拟 `64P` 不是容量证据。第 6 步起所有 `df/du` 只作非阻断 advisory，不设剩余 GiB 下限；实际 `ENOSPC` 或其他写盘失败由命令非零退出和 `set -Eeuo pipefail` 自然停止，且不得写成功 marker/CHAIN。内存峰值与父 slice `memory.high` 只记录、不作为验收失败条件；`run_guarded`、`MemoryMax=100G`、OOM/非零退出检查、guard manifest 与数据完整性检查仍是硬门。guard 必须区分 `cgroup_oom`、`memory_max_guard_cleanup`、`no_progress_watchdog` 和普通命令非零退出；OOM 后自动清空整个 scope 并发布 manifest，不依赖人工 `systemctl stop`，也不使用 `ps --pgroup`。长任务启用 7200 秒无进展 watchdog；日志、query telemetry、stock-day progress 或指定文件树持续两小时均无变化时终止当前命令。L2 始终只经 `lv2_snapshot_workspace/src/snapshot/io.py` 和 `DailyScheduler`，一日一表一条整日 SQL，不做小时切片、不落原始 L2 行。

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
```

**输入**：公司 Doris `l1` 的 SELECT-only 表、`configs/default.yaml`；正式链不允许 RQData 回退，也不运行 `rqdata-fetch`。**输出路径**：`$SIRUI_OUTPUT_ROOT/algobench/anchors/raw/reference/`，以及稳定的 `attention/prices/adjusted_daily/`。**schema/manifest**：五数据集 `trading_calendar/instruments/daily_price/daily_price_adjusted/st_status`；provider 必须精确为 `DorisL1`；`batch_manifest.jsonl` 与 adjusted manifest 记录 schema、hash、fetched_at。**验收**：无 failed/duplicate/abnormal batch，五数据集所有 current shard 只有一个完整 UTC `fetched_at` 时间戳，日期覆盖 D1 至 D4 余量。**blocked/fail-closed**：混合 provider、同日不同秒也属于混合 generation、schema 漂移或日期不足均阻断；不得把缺失 baseline 填 0。**resume 粒度**：相同内容 hash 的 batch 复用；部分刷新造成多代混合时 fail-closed。`--force --skip-availability` 会完整覆盖正式五数据集 cache，但不重查 L2 availability，只能在用户审核旧 cache 与磁盘门后明确批准执行。**资源门**：本步是唯一 L1 SQL fetch 阶段；不碰 L2 三表。**磁盘门**：刷新前后记录 reference/adjusted 体积。**失败排查**：核对只读 login-path、`SIRUI_L1_DB_NAME=l1`、SQL 白名单和 manifest error；不得通过改写旧 parquet 的 `fetched_at` 冒充重新 fetch，不得另写 L1 业务直连或改用 RQData。**【用户回填】**：provider、日期范围、dataset 行数、精确 generation、manifest hash、cache 体积。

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
SMOKE_RUN="$(mktemp -d)"
df -B1 "$SIRUI_OUTPUT_ROOT" "$SIRUI_SCRATCH_ROOT" \
  > "$SMOKE_RUN/storage_advisory.log" 2>&1 || true
python scripts/run_guarded.py \
  --name smoke_pilot --memory-max 100G \
  --manifest-out "$SMOKE_RUN/smoke.manifest_path" \
  --log "$SMOKE_RUN/smoke.log" \
  --watchdog-timeout 7200 \
  --watchdog-path "$SIRUI_OUTPUT_ROOT/pilot_win0930_1030_v2/smoke/algobench/performance/query_telemetry.jsonl" \
  --watchdog-path "$SIRUI_OUTPUT_ROOT/pilot_win0930_1030_v2/smoke" -- \
  python -u scripts/run_pilot.py \
    --smoke --workers 4 --compute-workers 8 --parser-threads 8 \
    --no-execute-notebook
jq -e '
  (.exit_code == 0) and (.killed_by_guard == false)
  and (.scope.events_delta.oom_kill == 0)
  and (.scope.events_delta.oom == 0)
  and (.scope.events_delta.max == 0)
  and (.parent_slice.events_delta.oom_kill == 0)
' "$(cat "$SMOKE_RUN/smoke.manifest_path")" >/dev/null
# 显式参数优先于 preset，例如：
# 在同一 run_guarded 包装内传：
# python -u scripts/run_pilot.py --smoke --years 2020,2026 --days-per-year 2 --stocks 3 --workers 4 --compute-workers 8 --parser-threads 8 --execute-notebook
```

**输入**：代表年份各 1 个缓存交易日、共同 universe 最多 2 股；显式 `--years/--days-per-year/--stocks/--[no-]execute-notebook` 覆盖 smoke 默认。**输出路径**：`$SIRUI_OUTPUT_ROOT/pilot_win0930_1030_v2/smoke/{algobench,notebooks}`。**schema/manifest**：启动立即打印 run kind、年份、具体日期、股票数、预期 stock-days、workers、root、notebook；阶段进度覆盖 reference batch/VWAP/L2/factor/panel/labels/notebook。**验收**：所有选定股票日完成、panel/label schema 与 manifest 一致、checklist 无失败。smoke 仅验证机制，不验证真实 idio/placebo 分布。**blocked/fail-closed**：guard、任一日/consumer/manifest/label 失败停止。**resume 粒度**：pilot 不提供名不副实的 `--resume`；中断后整组选定日期重算。**资源门**：固定 4/8/8。**磁盘检查**：只记录 advisory；实际 `ENOSPC` 才通过命令非零退出停止。**失败排查**：依进度事件定位 reference、VWAP、日抽取、stock-day、panel、labels 或 notebook。**【用户回填】**：日期/codes、guard manifest、真实耗时/内存/磁盘、coverage、失败项；不得用它替代生产统计。

## 7. 训练期候选与 theta 定标（7A → 7B）

第 7 步拆成两个独立人工启动块。当前 P0 覆盖层优先于本节后方保留的事故前内联文本。只有修复 revision 的完整本地测试、真实小配额 OOM integration、L1-only preflight 和四日真实服务器 canary 全部通过，才允许执行新的正式 7A。7A 固定为 `extract=4 / compute=8 / Arrow parser threads=8 / materialized_day_limit=1`；7B 当前禁止启动。

### 7.0 P0 覆盖层：只执行版本化脚本

禁止使用 `sed -n '203,295p'` 或任何固定行号从 RUNBOOK 抽取命令。每个由 RUNBOOK 发起的 shell 必须先 fail-closed 验证 RUNBOOK；`$RUNBOOK` 未设置、文件不存在或为空时不得继续，更不得在失败后输出 PASS：

```bash
export SIRUI_REPO_ROOT="${SIRUI_REPO_ROOT:-$HOME/hdd-store/sirui-quant-research}"
export RUNBOOK="$SIRUI_REPO_ROOT/PLAN/RUNBOOK_服务器执行顺序.md"
: "${RUNBOOK:?RUNBOOK is not set}"
test -s "$RUNBOOK"
cd "$SIRUI_REPO_ROOT"
source scripts/server-env.sh
set -Eeuo pipefail
```

以下命令按顺序执行；PASS 只由脚本内部最后一个已验证分支打印。真实结果全部写入新的证据目录，不覆盖旧失败 RUN_DIR。

1. 修复 revision 的 L1-only preflight：

```bash
: "${RUNBOOK:?RUNBOOK is not set}"
test -s "$RUNBOOK"
export EXPECTED_REVISION="$(git rev-parse HEAD)"
export STEP7A_PREFLIGHT_DIR="$SIRUI_OUTPUT_ROOT/algobench/reports/acceptance/preflight/$(date -u +%Y%m%dT%H%M%SZ)-$(git rev-parse --short HEAD)"
bash scripts/step7a_preflight.sh
export STEP7A_PREFLIGHT_JSON="$STEP7A_PREFLIGHT_DIR/step7a_preflight.json"
test -s "$STEP7A_PREFLIGHT_JSON"
```

2. Linux/systemd 真实小配额 OOM integration（工作负载有意 OOM，测试命令自身必须返回 0）：

```bash
: "${RUNBOOK:?RUNBOOK is not set}"
test -s "$RUNBOOK"
OOM_IT_DIR="$SIRUI_OUTPUT_ROOT/algobench/reports/acceptance/guard-oom/$(date -u +%Y%m%dT%H%M%SZ)-$(git rev-parse --short HEAD)"
python scripts/run_guarded_oom_integration.py \
  --memory-max 512M --timeout 120 --evidence-dir "$OOM_IT_DIR"
jq -e '
  (.passed == true)
  and (.guard_returncode == 4)
  and (.scope_events_delta.oom > 0)
  and (.scope_events_delta.oom_kill > 0)
  and (.scope_empty_after_cleanup == true)
  and (.remaining_processes == [])
' "$OOM_IT_DIR/integration_result.json" >/dev/null
```

3. 四个连续训练交易日的真实服务器 canary。`CANARY_OUTPUT_ROOT` 必须是新建的独立派生输出根，脚本拒绝复用已存在目录；只读 accepted L1 cache 继续来自 canonical config，冻结 `hist_baselines` 只读链接进新根，任何正式 partial panel/candidate/telemetry 均不链接、不读取。命令不含 `--resume`，四日全部真实计算：

```bash
: "${RUNBOOK:?RUNBOOK is not set}"
test -s "$RUNBOOK"
CANARY_STAMP="$(date -u +%Y%m%dT%H%M%SZ)-$(git rev-parse --short HEAD)"
export CANARY_OUTPUT_ROOT="$SIRUI_OUTPUT_ROOT/algobench-canary/step7a-p0-$CANARY_STAMP"
export CANARY_RUN_DIR="$SIRUI_OUTPUT_ROOT/algobench/reports/acceptance/canary/$CANARY_STAMP"
bash scripts/step7a_canary.sh
export STEP7A_CANARY_RESULT="$CANARY_RUN_DIR/canary_result.json"
jq -e '
  (.passed == true)
  and (.revision == $revision)
  and (.dates == ["2020-01-02","2020-01-03","2020-01-06","2020-01-07"])
  and (.resume == false)
  and (.extract_workers == 4)
  and (.compute_workers == 8)
  and (.parser_threads_per_stream == 8)
  and (.memory_max == "100G")
' --arg revision "$EXPECTED_REVISION" "$STEP7A_CANARY_RESULT" >/dev/null
```

canary 任一 guard、scheduler、telemetry、shard 或日期断言失败时，状态继续为 `STEP7A blocked by real 100 GiB OOM；7B 禁止启动。` 不得提高 100G、修改 4/8/8、增加 materialized-day limit、使用 `--resume`、改成单日 smoke，或启动完整 7A。

4. 只有前三项全部通过后，才可把同一精确 revision 同步到正式 checkout，验证 HEAD 精确匹配且 worktree clean，重跑最终 revision 全部测试与 preflight，然后创建新的正式 RUN_DIR 并恢复 canonical 7A：

```bash
: "${RUNBOOK:?RUNBOOK is not set}"
test -s "$RUNBOOK"
test "$(git rev-parse HEAD)" = "$EXPECTED_REVISION"
test -z "$(git status --porcelain)"
test -s "$STEP7A_PREFLIGHT_JSON"
test -s "$STEP7A_CANARY_RESULT"
bash scripts/step7a_formal.sh
```

`step7a_formal.sh` 固定使用 100G、4/8/8、`materialized_day_limit=1` 和 `--resume`。由已有 fingerprint/完整性门决定跳过或重算；它不删除旧 partial shards/candidates，不复用或覆盖旧失败 RUN_DIR。只有所有月度 guard 与新 scheduler manifest gate 通过后才原子发布新 `STEP7A_SUCCESS.json` 并追加 CHAIN。新 marker 入链后才允许另行审议 7B。

### 7.1 每个人工块内联的公共门

以下函数必须原样内联到每个人工启动块，不能在交互 shell 中临时改写。生成物 allowlist 只包含校准三产物、校准报告目录和正式 notebook 目录；新增 allowlist 项必须先修改并审议本 RUNBOOK。所有块统一使用非阻断 `record_storage_advisory`；它只留存容量和用量证据，不设 300 GiB 或其他剩余空间阈值。

```bash
export SIRUI_GEN_ALLOWLIST='^(因子/algobench/configs/params_set01_frozen\.yaml$|因子/algobench/reports/PARAMS_SET01_CALIBRATION\.md$|因子/algobench/reports/calibration/|因子/algobench/research/新factors/)'
check_guard() {
  local pointer="$1" manifest
  test -s "$pointer"
  manifest="$(cat "$pointer")"
  test -s "$manifest"
  jq -e '
    (.exit_code == 0) and (.killed_by_guard == false)
    and (.scope.events_source == "memory.events")
    and (.parent_slice.events_source == "memory.events.local")
    and (.scope.events_delta.oom_kill == 0)
    and (.scope.events_delta.oom == 0)
    and (.scope.events_delta.max == 0)
    and (.parent_slice.events_delta.oom_kill == 0)
  ' "$manifest" >/dev/null
}
record_storage_advisory() {
  {
    printf 'utc=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    df -B1 "$SIRUI_OUTPUT_ROOT" "$SIRUI_SCRATCH_ROOT"
  } >> "$RUN_DIR/storage_advisory.log" 2>&1 || true
}
clean_gate() {
  git -c core.quotepath=false status --porcelain | tee "$RUN_DIR/git_porcelain.txt"
  awk -v allow="$SIRUI_GEN_ALLOWLIST" '
    { path=substr($0,4); if (path !~ allow) bad=1 }
    END { exit bad }
  ' "$RUN_DIR/git_porcelain.txt"
}
snapshot_tree() {
  local output="$1"; shift
  {
    for root in "$@"; do
      if test -d "$root"; then
        find "$root" -type f -print0
      fi
    done
  } | sort -z | xargs -0 -r sha256sum > "$output"
}
```

### 7A.0 事故前内联 preflight（历史审计文本，禁止执行）

以下内联内容只用于追溯 revision `1da6f178...` 事故前流程，不是当前可执行命令。当前 preflight 只调用 `scripts/step7a_preflight.sh`。

```text
export SIRUI_REPO_ROOT="${SIRUI_REPO_ROOT:-$HOME/hdd-store/sirui-quant-research}"
cd "$SIRUI_REPO_ROOT"
source scripts/server-env.sh
set -Eeuo pipefail

REVISION="$(git rev-parse HEAD)"
printf 'REVISION=%s\n' "$REVISION"
test -z "$(git status --porcelain)"
test "$SIRUI_L1_DB_NAME" = l1
test "$SIRUI_DB_NAME" = l2
command -v jq >/dev/null
command -v flock >/dev/null
test -x /usr/bin/time
/usr/bin/time --version | head -n 1
python scripts/run_guarded.py --help >/dev/null

python scripts/validate_reference_cache.py \
  --config 因子/algobench/configs/default.yaml --json \
  | tee /tmp/step7a_l1_reference_validation.json
jq -e '.passed == true' /tmp/step7a_l1_reference_validation.json >/dev/null
jq -e '
  (.datasets.trading_calendar.date_min <= "2020-01-02")
  and (.datasets.trading_calendar.date_max >= "2022-12-31")
' /tmp/step7a_l1_reference_validation.json >/dev/null

python - <<'PY'
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys

repo = Path(os.environ["SIRUI_REPO_ROOT"]).resolve()
sys.path.insert(0, str(repo / "因子" / "algobench" / "src"))

from algobench.config import load_config
from algobench.formal_reference import load_formal_dates, load_formal_universe
from algobench.formal_panel import _universe_identity

cfg = load_config(repo / "因子" / "algobench" / "configs" / "default.yaml")
dates = load_formal_dates(
    cfg,
    start_date="2020-01-02",
    end_date="2022-12-31",
)
assert dates, "formal L1 calendar returned no training dates"
assert dates[0] == "2020-01-02", dates[0]
assert dates[-1] >= "2022-12-30", dates[-1]
assert len(dates) >= 700, len(dates)
jan = [day for day in dates if day.startswith("2020-01-")]
assert jan, "formal loader returned no 2020-01 trading dates"
first = load_formal_universe(cfg, [jan[0]])
assert not first.empty, f"formal universe is empty on {jan[0]}"
assert not first.duplicated(["date", "code"]).any()
assert first["exchange"].astype(str).eq("XSHE").all()
assert first["security_type"].astype(str).eq("CS").all()
assert first["code"].astype(str).map(
    lambda value: re.fullmatch(r"[03]\d{5}", value) is not None
).all()
universe_identity = _universe_identity(first)
assert universe_identity["code_count"] == int(first["code"].nunique())
assert len(str(universe_identity["fingerprint"])) == 64
print(json.dumps({
    "status": "PASS",
    "source": "accepted DorisL1 cache only",
    "training_date_count": len(dates),
    "training_first": dates[0],
    "training_last": dates[-1],
    "january_2020_date_count": len(jan),
    "first_universe_date": jan[0],
    "first_universe_code_count": int(first["code"].nunique()),
    "first_universe_fingerprint": universe_identity["fingerprint"],
    "availability_prerequisite": False,
    "l2_queries": 0,
    "rqdata_access": False,
}, sort_keys=True))
PY

mkdir -p "$SIRUI_OUTPUT_ROOT" "$SIRUI_SCRATCH_ROOT"
for target in "$SIRUI_OUTPUT_ROOT" "$SIRUI_SCRATCH_ROOT"; do
  probe="$(mktemp "$target/.step7a-preflight.XXXXXX")"
  rm -f "$probe"
done
ACCEPT="$SIRUI_OUTPUT_ROOT/algobench/reports/acceptance"
mkdir -p "$ACCEPT"
(
  exec 8>"$ACCEPT/acceptance-chain.lock"
  flock -n 8
  echo "ACCEPTANCE_LOCK=PASS"
)
echo "STEP7A_PREFLIGHT=PASS revision=$REVISION"
```

任何 assertion、Git clean gate、L1 validator、可写探针、lock 或 guard 工具检查失败都必须先修复并重跑 preflight。这里不得补跑 `rqdata-fetch`，不得生成 1,579 日 availability，也不得以任何形式预读训练期 L2。

### 7A.1 事故前正式 7A 内联块（历史审计文本，禁止执行）

以下内联内容保留为原始执行逻辑的审计上下文，已被 `scripts/step7a_formal.sh` 取代，禁止复制执行。旧失败 RUN_DIR 与 partial artifacts 不得删除或覆盖。

```text
export SIRUI_REPO_ROOT="${SIRUI_REPO_ROOT:-$HOME/hdd-store/sirui-quant-research}"
cd "$SIRUI_REPO_ROOT"
source scripts/server-env.sh
set -Eeuo pipefail
trap 'echo "STEP7A=FAIL line=$LINENO cmd=$BASH_COMMAND" >&2' ERR

ROOT="$SIRUI_OUTPUT_ROOT/algobench"
ACCEPT="$ROOT/reports/acceptance"
mkdir -p "$ACCEPT/runs" "$ACCEPT/CHAIN.jsonl.d"
exec 9>"$ACCEPT/acceptance-chain.lock"
flock -n 9
RUN_DIR="$ACCEPT/runs/$(date -u +%Y%m%dT%H%M%SZ)-$(git rev-parse --short HEAD)"
mkdir "$RUN_DIR"
GUARDS="$RUN_DIR/guards"
LOGS="$RUN_DIR/logs"
mkdir "$GUARDS" "$LOGS"

export SIRUI_GEN_ALLOWLIST='^(因子/algobench/configs/params_set01_frozen\.yaml$|因子/algobench/reports/PARAMS_SET01_CALIBRATION\.md$|因子/algobench/reports/calibration/|因子/algobench/research/新factors/)'
check_guard() {
  local pointer="$1" manifest
  test -s "$pointer"; manifest="$(cat "$pointer")"; test -s "$manifest"
  jq -e '
    (.exit_code == 0) and (.killed_by_guard == false)
    and (.scope.events_source == "memory.events")
    and (.parent_slice.events_source == "memory.events.local")
    and (.scope.events_delta.oom_kill == 0)
    and (.scope.events_delta.oom == 0)
    and (.scope.events_delta.max == 0)
    and (.parent_slice.events_delta.oom_kill == 0)
  ' "$manifest" >/dev/null
}
record_storage_advisory() {
  {
    printf 'utc=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    df -B1 "$SIRUI_OUTPUT_ROOT" "$SIRUI_SCRATCH_ROOT"
    du -sb \
      "$ROOT/panel_win0930_1030" \
      "$ROOT/pair_candidates" \
      "$ROOT/placebo_sufficient" 2>/dev/null || true
  } >> "$RUN_DIR/storage_advisory.log" 2>&1 || true
}
clean_gate() {
  git -c core.quotepath=false status --porcelain | tee "$RUN_DIR/git_porcelain.txt"
  awk -v allow="$SIRUI_GEN_ALLOWLIST" '
    { path=substr($0,4); if (path !~ allow) bad=1 }
    END { exit bad }
  ' "$RUN_DIR/git_porcelain.txt"
}
snapshot_tree() {
  local output="$1"; shift
  {
    for root in "$@"; do
      if test -d "$root"; then
        find "$root" -type f -print0
      fi
    done
  } | sort -z | xargs -0 -r sha256sum > "$output"
}

clean_gate
record_storage_advisory
snapshot_tree "$RUN_DIR/canonical_pre.sha256" \
  "$ROOT/panel_win0930_1030" \
  "$ROOT/pair_candidates" \
  "$ROOT/placebo_sufficient"

EXTRACT_WORKERS=4
COMPUTE_WORKERS=8
PARSER_THREADS=8
mapfile -t CHUNKS < <(python - <<'PY'
from datetime import date, timedelta
start, end = date(2020, 1, 2), date(2022, 12, 31)
cur = start
while cur <= end:
    nxt = date(cur.year + (cur.month == 12), cur.month % 12 + 1, 1)
    print(cur.isoformat(), min(nxt - timedelta(days=1), end).isoformat())
    cur = nxt
PY
)

for chunk in "${CHUNKS[@]}"; do
  read -r CSTART CEND <<< "$chunk"
  record_storage_advisory
  du -sb "$ROOT/pair_candidates" 2>/dev/null \
    | tee -a "$LOGS/candidate_growth.log" || true
  python scripts/run_guarded.py \
    --name "train_panel_${CSTART}" --memory-max 100G \
    --manifest-out "$GUARDS/train_panel_${CSTART}.manifest_path" \
    --log "$LOGS/train_panel_${CSTART}.log" \
    --watchdog-timeout 7200 \
    --watchdog-path "$ROOT/performance/query_telemetry.jsonl" \
    --watchdog-path "$ROOT/panel_win0930_1030/shards" -- \
    python -u scripts/run_formal_panel.py \
      --start "$CSTART" --end "$CEND" \
      --phase train --workers "$EXTRACT_WORKERS" \
      --compute-workers "$COMPUTE_WORKERS" \
      --parser-threads "$PARSER_THREADS" --stock-day-progress --resume
  check_guard "$GUARDS/train_panel_${CSTART}.manifest_path"
done

while IFS= read -r -d '' pointer; do
  manifest="$(cat "$pointer")"
  sha256sum "$manifest"
done < <(find "$GUARDS" -name '*.manifest_path' -print0 | sort -z) \
  > "$RUN_DIR/guard_manifests.sha256"
sha256sum \
  "$RUN_DIR/canonical_pre.sha256" \
  "$RUN_DIR/guard_manifests.sha256" \
  "$RUN_DIR/git_porcelain.txt" \
  "$RUN_DIR/storage_advisory.log" \
  "$LOGS/candidate_growth.log" \
  > "$RUN_DIR/step7a_artifacts.sha256"

jq -n \
  --arg revision "$(git rev-parse HEAD)" \
  --arg run_dir "$RUN_DIR" \
  --arg git_porcelain "git_porcelain.txt" \
  --arg guard_manifests_sha256 "$(sha256sum "$RUN_DIR/guard_manifests.sha256" | cut -d' ' -f1)" \
  --arg artifacts_sha256 "$(sha256sum "$RUN_DIR/step7a_artifacts.sha256" | cut -d' ' -f1)" \
  '{step:"7A", genesis:true, utc:(now|todate), revision:$revision,
    run_dir:$run_dir, git_porcelain:$git_porcelain,
    guard_manifests_sha256:$guard_manifests_sha256,
    artifacts_sha256:$artifacts_sha256}' \
  > "$RUN_DIR/STEP7A_SUCCESS.json.tmp"
mv "$RUN_DIR/STEP7A_SUCCESS.json.tmp" "$RUN_DIR/STEP7A_SUCCESS.json"
STEP7A_MARKER_SHA256="$(
  sha256sum "$RUN_DIR/STEP7A_SUCCESS.json" | cut -d' ' -f1
)"
printf '%s\t%s\n' "$RUN_DIR/STEP7A_SUCCESS.json" \
  "$STEP7A_MARKER_SHA256" \
  >> "$ACCEPT/CHAIN.jsonl.d/7A.tsv"
test "$(tail -n 1 "$ACCEPT/CHAIN.jsonl.d/7A.tsv" | cut -f1)" \
  = "$RUN_DIR/STEP7A_SUCCESS.json"
test "$(tail -n 1 "$ACCEPT/CHAIN.jsonl.d/7A.tsv" | cut -f2)" \
  = "$STEP7A_MARKER_SHA256"
echo "STEP7A=PASS run_dir=$RUN_DIR"
```

若训练候选已经完整，`--resume` 可以逐月快速跳过，但仍必须产生新的 guard manifest 与 genesis marker。中断重跑必须创建新 RUN_DIR，旧目录永不复用或覆盖。

### 7B. 校准与硬失败门（当前 forbidden）

> `STEP7A blocked by real 100 GiB OOM；7B 禁止启动。` 只有修复 revision 的四日 canary 真实通过、同一 revision 的新完整 7A 成功 marker 正确进入 CHAIN 后，才能解除本门；当前以下内容仅为后续审议保留。

```bash
cd "$SIRUI_REPO_ROOT"
source scripts/server-env.sh
set -Eeuo pipefail
trap 'echo "STEP7_GATE=FAIL line=$LINENO cmd=$BASH_COMMAND" >&2' ERR

ROOT="$SIRUI_OUTPUT_ROOT/algobench"
ACCEPT="$ROOT/reports/acceptance"
mkdir -p "$ACCEPT/runs" "$ACCEPT/CHAIN.jsonl.d"
exec 9>"$ACCEPT/acceptance-chain.lock"
flock -n 9
RUN_DIR="$ACCEPT/runs/$(date -u +%Y%m%dT%H%M%SZ)-$(git rev-parse --short HEAD)"
mkdir "$RUN_DIR"

export SIRUI_GEN_ALLOWLIST='^(因子/algobench/configs/params_set01_frozen\.yaml$|因子/algobench/reports/PARAMS_SET01_CALIBRATION\.md$|因子/algobench/reports/calibration/|因子/algobench/research/新factors/)'
check_guard() {
  local pointer="$1" manifest
  test -s "$pointer"; manifest="$(cat "$pointer")"; test -s "$manifest"
  jq -e '
    (.exit_code == 0) and (.killed_by_guard == false)
    and (.scope.events_source == "memory.events")
    and (.parent_slice.events_source == "memory.events.local")
    and (.scope.events_delta.oom_kill == 0)
    and (.scope.events_delta.oom == 0)
    and (.scope.events_delta.max == 0)
    and (.parent_slice.events_delta.oom_kill == 0)
  ' "$manifest" >/dev/null
}
record_storage_advisory() {
  {
    printf 'utc=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    df -B1 "$SIRUI_OUTPUT_ROOT" "$SIRUI_SCRATCH_ROOT"
    du -sb "$ROOT/panel_win0930_1030" 2>/dev/null || true
  } >> "$RUN_DIR/storage_advisory.log" 2>&1 || true
}
clean_gate() {
  git -c core.quotepath=false status --porcelain | tee "$RUN_DIR/git_porcelain.txt"
  awk -v allow="$SIRUI_GEN_ALLOWLIST" '
    { path=substr($0,4); if (path !~ allow) bad=1 }
    END { exit bad }
  ' "$RUN_DIR/git_porcelain.txt"
}

clean_gate
record_storage_advisory
PREV_7A="$(tail -n 1 "$ACCEPT/CHAIN.jsonl.d/7A.tsv" | cut -f1)"
PREV_7A_SHA="$(tail -n 1 "$ACCEPT/CHAIN.jsonl.d/7A.tsv" | cut -f2)"
test -r "$PREV_7A"
test "$(sha256sum "$PREV_7A" | cut -d' ' -f1)" = "$PREV_7A_SHA"
test "$(jq -er '.revision' "$PREV_7A")" = "$(git rev-parse HEAD)"

RUN_START="$(date +%s)"
YAML=因子/algobench/configs/params_set01_frozen.yaml
REPORT=因子/algobench/reports/PARAMS_SET01_CALIBRATION.md
PLOT=因子/algobench/reports/calibration/params_set01_frozen_distributions.png
mkdir "$RUN_DIR/superseded"
for f in "$YAML" "$REPORT" "$PLOT"; do
  if test -e "$f"; then
    sha256sum "$f" >> "$RUN_DIR/calibration_pre.sha256"
    cp --parents "$f" "$RUN_DIR/superseded/"
  fi
done
touch "$RUN_DIR/calibration_pre.sha256"

python scripts/run_guarded.py \
  --name calibrate_kernel_scales --memory-max 100G \
  --manifest-out "$RUN_DIR/calibrate.manifest_path" \
  --log "$RUN_DIR/calibrate_kernel_scales.log" \
  --watchdog-timeout 7200 \
  --watchdog-path "$ROOT/panel_win0930_1030/shards" \
  --watchdog-path "$RUN_DIR/calibration_stdout.txt" -- \
  python -u scripts/calibrate_kernel_scales.py \
  | tee "$RUN_DIR/calibration_stdout.txt"

RUN_HASH="$(python - "$RUN_DIR/calibration_stdout.txt" <<'PY'
import json, sys
lines = [line for line in open(sys.argv[1], encoding="utf-8").read().splitlines() if line.strip()]
print(json.loads(lines[-1])["candidate_hash"])
PY
)"
test -n "$RUN_HASH"
GUARD_MANIFEST="$(cat "$RUN_DIR/calibrate.manifest_path")"
check_guard "$RUN_DIR/calibrate.manifest_path"

for f in "$YAML" "$REPORT" "$PLOT"; do
  test -s "$f"
  test "$(stat -c %Y "$f")" -ge "$RUN_START"
done
grep -Fq "candidate_hash: $RUN_HASH" "$YAML"
grep -Fq "$RUN_HASH" "$REPORT"
mkdir "$RUN_DIR/artifacts"
cp "$YAML" "$REPORT" "$PLOT" "$RUN_DIR/artifacts/"

python scripts/validate_preregister.py --json \
  > "$RUN_DIR/preregister_after_calibration.json.tmp"
python -m json.tool "$RUN_DIR/preregister_after_calibration.json.tmp" >/dev/null
mv "$RUN_DIR/preregister_after_calibration.json.tmp" \
  "$RUN_DIR/preregister_after_calibration.json"
sha256sum \
  "$RUN_DIR/artifacts/"* \
  "$GUARD_MANIFEST" \
  "$RUN_DIR/preregister_after_calibration.json" \
  "$RUN_DIR/calibration_pre.sha256" \
  "$RUN_DIR/storage_advisory.log" \
  "$RUN_DIR/git_porcelain.txt" \
  > "$RUN_DIR/step7_artifacts.sha256"

jq -n \
  --arg revision "$(git rev-parse HEAD)" \
  --arg run_dir "$RUN_DIR" \
  --arg prev_marker "$PREV_7A" \
  --arg prev_sha256 "$PREV_7A_SHA" \
  --arg git_porcelain "git_porcelain.txt" \
  --arg candidate_hash "$RUN_HASH" \
  --arg guard_manifest_sha256 "$(sha256sum "$GUARD_MANIFEST" | cut -d' ' -f1)" \
  --arg artifacts_sha256 "$(sha256sum "$RUN_DIR/step7_artifacts.sha256" | cut -d' ' -f1)" \
  '{step:"7", utc:(now|todate), revision:$revision, run_dir:$run_dir,
    prev_marker:$prev_marker, prev_marker_sha256:$prev_sha256,
    git_porcelain:$git_porcelain, candidate_hash:$candidate_hash,
    guard_manifest_sha256:$guard_manifest_sha256,
    artifacts_sha256:$artifacts_sha256}' \
  > "$RUN_DIR/STEP7_SUCCESS.json.tmp"
mv "$RUN_DIR/STEP7_SUCCESS.json.tmp" "$RUN_DIR/STEP7_SUCCESS.json"
printf '%s\t%s\n' "$RUN_DIR/STEP7_SUCCESS.json" \
  "$(sha256sum "$RUN_DIR/STEP7_SUCCESS.json" | cut -d' ' -f1)" \
  >> "$ACCEPT/CHAIN.jsonl.d/7.tsv"
echo "STEP7_GATE=PASS candidate_hash=$RUN_HASH run_dir=$RUN_DIR"
```

7B 的 scope/父 slice 峰值与 `memory.events.high` 只在 guard manifest 中记录，不因数值较高而失败。只有真实 OOM、100G hard max 事件、watchdog、命令非零退出或校准三产物/数据证据不完整才停止，且不得写 STEP7 marker。固定路径三产物只是当前版本；旧版与新版本副本均封存在本轮 RUN_DIR。

## 8. 紧凑服务器正式验收与证据封存

本步 pilot 固定使用 `extract=4 / compute=8 / Arrow parser threads=8`，运行期间不改变并发参数。所有证据写入唯一 RUN_DIR，并以 STEP8 marker 接到 STEP7。

```bash
cd "$SIRUI_REPO_ROOT"
source scripts/server-env.sh
set -Eeuo pipefail
trap 'echo "STEP8=FAIL line=$LINENO cmd=$BASH_COMMAND" >&2' ERR

ROOT="$SIRUI_OUTPUT_ROOT/algobench"
ACCEPT="$ROOT/reports/acceptance"
mkdir -p "$ACCEPT/runs" "$ACCEPT/CHAIN.jsonl.d"
exec 9>"$ACCEPT/acceptance-chain.lock"
flock -n 9
RUN_DIR="$ACCEPT/runs/$(date -u +%Y%m%dT%H%M%SZ)-$(git rev-parse --short HEAD)"
mkdir "$RUN_DIR"

export SIRUI_GEN_ALLOWLIST='^(因子/algobench/configs/params_set01_frozen\.yaml$|因子/algobench/reports/PARAMS_SET01_CALIBRATION\.md$|因子/algobench/reports/calibration/|因子/algobench/research/新factors/)'
check_guard() {
  local pointer="$1" manifest
  test -s "$pointer"; manifest="$(cat "$pointer")"; test -s "$manifest"
  jq -e '
    (.exit_code == 0) and (.killed_by_guard == false)
    and (.scope.events_source == "memory.events")
    and (.parent_slice.events_source == "memory.events.local")
    and (.scope.events_delta.oom_kill == 0)
    and (.scope.events_delta.oom == 0)
    and (.scope.events_delta.max == 0)
    and (.parent_slice.events_delta.oom_kill == 0)
  ' "$manifest" >/dev/null
}
record_storage_advisory() {
  {
    printf 'utc=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    df -B1 "$SIRUI_OUTPUT_ROOT" "$SIRUI_SCRATCH_ROOT"
    du -sb "$SIRUI_OUTPUT_ROOT/pilot_win0930_1030_v2" 2>/dev/null || true
  } >> "$RUN_DIR/storage_advisory.log" 2>&1 || true
}
clean_gate() {
  git -c core.quotepath=false status --porcelain | tee "$RUN_DIR/git_porcelain.txt"
  awk -v allow="$SIRUI_GEN_ALLOWLIST" '
    { path=substr($0,4); if (path !~ allow) bad=1 }
    END { exit bad }
  ' "$RUN_DIR/git_porcelain.txt"
}

clean_gate
record_storage_advisory
PREV_7="$(tail -n 1 "$ACCEPT/CHAIN.jsonl.d/7.tsv" | cut -f1)"
PREV_7_SHA="$(tail -n 1 "$ACCEPT/CHAIN.jsonl.d/7.tsv" | cut -f2)"
test -r "$PREV_7"
test "$(sha256sum "$PREV_7" | cut -d' ' -f1)" = "$PREV_7_SHA"
test "$(jq -er '.revision' "$PREV_7")" = "$(git rev-parse HEAD)"
STEP7_RUN_DIR="$(jq -er '.run_dir' "$PREV_7")"
test -d "$STEP7_RUN_DIR/artifacts"

python scripts/run_guarded.py \
  --name compact_acceptance --memory-max 100G \
  --manifest-out "$RUN_DIR/compact.manifest_path" \
  --log "$RUN_DIR/compact_acceptance.log" \
  --watchdog-timeout 7200 \
  --watchdog-path "$SIRUI_OUTPUT_ROOT/pilot_win0930_1030_v2/full" -- \
  python -u scripts/run_pilot.py \
    --years 2020,2023,2026 \
    --days-per-year 1 \
    --stocks 3 \
    --workers 4 --compute-workers 8 --parser-threads 8 \
    --execute-notebook --kernel rq \
  | tee "$RUN_DIR/compact_acceptance_stdout.log"
check_guard "$RUN_DIR/compact.manifest_path"

awk '
  /status=executed/ { notebook_executed=1 }
  /^factor_non_nan_coverage:/ { in_factor=1; next }
  /^year_single_stock_day_factor_seconds:/ { in_factor=0 }
  in_factor && ($NF + 0) > 0 { found=1 }
  END { exit(notebook_executed && found ? 0 : 1) }
' "$RUN_DIR/compact_acceptance_stdout.log"

sha256sum "$STEP7_RUN_DIR/artifacts/"* \
  > "$RUN_DIR/theta_artifacts.sha256"
python scripts/validate_preregister.py --json \
  > "$RUN_DIR/preregister_after_compact.json.tmp"
python -m json.tool "$RUN_DIR/preregister_after_compact.json.tmp" >/dev/null
mv "$RUN_DIR/preregister_after_compact.json.tmp" \
  "$RUN_DIR/preregister_after_compact.json"
COMPACT_MANIFEST="$(cat "$RUN_DIR/compact.manifest_path")"
sha256sum \
  "$RUN_DIR/compact_acceptance.log" \
  "$RUN_DIR/compact_acceptance_stdout.log" \
  "$RUN_DIR/theta_artifacts.sha256" \
  "$RUN_DIR/preregister_after_compact.json" \
  "$RUN_DIR/storage_advisory.log" \
  "$COMPACT_MANIFEST" \
  "$RUN_DIR/git_porcelain.txt" \
  > "$RUN_DIR/step8_artifacts.sha256"

jq -n \
  --arg revision "$(git rev-parse HEAD)" \
  --arg run_dir "$RUN_DIR" \
  --arg prev_marker "$PREV_7" \
  --arg prev_sha256 "$PREV_7_SHA" \
  --arg git_porcelain "git_porcelain.txt" \
  --arg guard_manifest_sha256 "$(sha256sum "$COMPACT_MANIFEST" | cut -d' ' -f1)" \
  --arg theta_artifacts_sha256 "$(sha256sum "$RUN_DIR/theta_artifacts.sha256" | cut -d' ' -f1)" \
  --arg artifacts_sha256 "$(sha256sum "$RUN_DIR/step8_artifacts.sha256" | cut -d' ' -f1)" \
  '{step:"8", utc:(now|todate), revision:$revision, run_dir:$run_dir,
    prev_marker:$prev_marker, prev_marker_sha256:$prev_sha256,
    git_porcelain:$git_porcelain,
    guard_manifest_sha256:$guard_manifest_sha256,
    theta_artifacts_sha256:$theta_artifacts_sha256,
    artifacts_sha256:$artifacts_sha256}' \
  > "$RUN_DIR/STEP8_SUCCESS.json.tmp"
mv "$RUN_DIR/STEP8_SUCCESS.json.tmp" "$RUN_DIR/STEP8_SUCCESS.json"
printf '%s\t%s\n' "$RUN_DIR/STEP8_SUCCESS.json" \
  "$(sha256sum "$RUN_DIR/STEP8_SUCCESS.json" | cut -d' ' -f1)" \
  >> "$ACCEPT/CHAIN.jsonl.d/8.tsv"
echo "STEP8=PASS run_dir=$RUN_DIR"
```

一次 pilot 在同一 guard 内完成冻结参数加载、跨年 stock-day 因子、D1/formal9、代表 notebook 与证据 hash。旧时区结果、旧 27/150、smoke 和正式根不得拼接。真实 OOM、100G hard max、watchdog、命令非零、coverage、notebook 或 hash 校验失败都不得产生 marker；峰值与父 slice `memory.high` 只记录。**【用户回填】**：STEP8 RUN_DIR、guard manifest 路径与实测峰值、完成数、coverage、formal9、notebook、timing 和磁盘；不得用本步数字代替 production canary。

## 9. 人工审核并批准 production inputs

本步是**纯人工门，不重复跑业务命令**。审批记录必须是机器可解析 YAML，且精确包含以下字段：

```yaml
decision: APPROVED
approver: <真实审核人>
utc_time: <UTC ISO-8601>
git_revision: <STEP8 与当前 HEAD 的完整 revision>
train_period: 2020-01-02..2022-12-31
step8_marker_sha256: <链上 STEP8 marker 实测 sha256>
theta_artifacts_sha256: <STEP8 marker 中同名值>
bundle_sha256: <STEP8 marker 的 artifacts_sha256>
```

审核第 7 步 RUN_DIR 内校准三产物与报告，以及第 8 步 `theta_artifacts.sha256`、`preregister_after_compact.json`、`step8_artifacts.sha256` 后，由审批系统导出不可变记录并设置：

```text
SIRUI_APPROVAL_RECORD=/absolute/path/to/approved-record
```

无记录、非 `APPROVED`、hash 漂移、手工改 theta、参数不成对，均不得进入 production。任何参数或校准输入变化都回到第 7 步，重跑第 8 步并重新审批。

## 10. production 前置、全链路 canary 与输入锁

本步先验证四类 observation 与人工审批，再按 kind 独立构建 baseline。panel 与 labels 固定 `extract=4 / compute=8 / Arrow=8`；两个 stage-2 命令保持逐日单进程。各命令独立包 guard，固定并发参数不随运行结果变化，也不做跨工作负载资源推断。

```bash
cd "$SIRUI_REPO_ROOT"
source scripts/server-env.sh
set -Eeuo pipefail
trap 'echo "STEP10=FAIL line=$LINENO cmd=$BASH_COMMAND" >&2' ERR

ROOT="$SIRUI_OUTPUT_ROOT/algobench"
ACCEPT="$ROOT/reports/acceptance"
OBS="$ROOT/hist_observations/hist_observation_v1"
BASELINES="$ROOT/hist_baselines/hist_baseline_v1"
LIQ="$ROOT/anchors/liquidity_group_strict_prior_v1.parquet"
RAW_REFERENCE_MANIFEST="$ROOT/anchors/raw/reference/batch_manifest.jsonl"
ADJUSTED_REFERENCE_MANIFEST="$ROOT/attention/prices/adjusted_price_manifest.jsonl"
VWAP_AUDIT="$ROOT/labels_d1_1030/audits/rqdata_vwap_units.json"
APPROVAL_RECORD="${SIRUI_APPROVAL_RECORD:?export SIRUI_APPROVAL_RECORD=/absolute/path/to/approved-record}"
mkdir -p "$ACCEPT/runs" "$ACCEPT/CHAIN.jsonl.d"
exec 9>"$ACCEPT/acceptance-chain.lock"
flock -n 9
RUN_DIR="$ACCEPT/runs/$(date -u +%Y%m%dT%H%M%SZ)-$(git rev-parse --short HEAD)"
mkdir "$RUN_DIR"
mkdir "$RUN_DIR/guards" "$RUN_DIR/logs" "$RUN_DIR/superseded"

export SIRUI_GEN_ALLOWLIST='^(因子/algobench/configs/params_set01_frozen\.yaml$|因子/algobench/reports/PARAMS_SET01_CALIBRATION\.md$|因子/algobench/reports/calibration/|因子/algobench/research/新factors/)'
check_guard() {
  local pointer="$1" manifest
  test -s "$pointer"; manifest="$(cat "$pointer")"; test -s "$manifest"
  jq -e '
    (.exit_code == 0) and (.killed_by_guard == false)
    and (.scope.events_source == "memory.events")
    and (.parent_slice.events_source == "memory.events.local")
    and (.scope.events_delta.oom_kill == 0)
    and (.scope.events_delta.oom == 0)
    and (.scope.events_delta.max == 0)
    and (.parent_slice.events_delta.oom_kill == 0)
  ' "$manifest" >/dev/null
}
record_storage_advisory() {
  {
    printf 'utc=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    df -B1 "$SIRUI_OUTPUT_ROOT" "$SIRUI_SCRATCH_ROOT"
    du -sb \
      "$ROOT/panel_win0930_1030" "$ROOT/labels_d1_1030" \
      "$ROOT/hist_baselines" "$ROOT/stage2" 2>/dev/null || true
  } >> "$RUN_DIR/storage_advisory.log" 2>&1 || true
}
clean_gate() {
  git -c core.quotepath=false status --porcelain | tee "$RUN_DIR/git_porcelain.txt"
  awk -v allow="$SIRUI_GEN_ALLOWLIST" '
    { path=substr($0,4); if (path !~ allow) bad=1 }
    END { exit bad }
  ' "$RUN_DIR/git_porcelain.txt"
}
snapshot_tree() {
  local output="$1" root="$2"
  if test -d "$root"; then
    find "$root" -type f -print0 | sort -z | xargs -0 -r sha256sum
  fi > "$output"
}
chain_knows_sha() {
  local wanted="$1" marker recorded run_dir
  while IFS=$'\t' read -r marker recorded; do
    test -r "$marker" || return 1
    test "$(sha256sum "$marker" | cut -d' ' -f1)" = "$recorded" || return 1
    run_dir="$(jq -er '.run_dir' "$marker")"
    if grep -R -F -q \
      --include='*.sha256' --include='STEP*_SUCCESS.json' \
      "$wanted" "$run_dir"; then
      return 0
    fi
  done < <(find "$ACCEPT/CHAIN.jsonl.d" -type f -name '*.tsv' -exec cat {} +)
  return 1
}
archive_file() {
  local path="$1" digest
  if test -e "$path"; then
    digest="$(sha256sum "$path" | cut -d' ' -f1)"
    chain_knows_sha "$digest" || {
      echo "unchained fixed-path evidence: $path sha256=$digest" >&2
      return 1
    }
    sha256sum "$path" >> "$RUN_DIR/superseded.sha256"
    cp "$path" "$RUN_DIR/superseded/$(basename "$path").superseded"
  fi
}

clean_gate
record_storage_advisory
PREV_8="$(tail -n 1 "$ACCEPT/CHAIN.jsonl.d/8.tsv" | cut -f1)"
PREV_8_SHA="$(tail -n 1 "$ACCEPT/CHAIN.jsonl.d/8.tsv" | cut -f2)"
test -r "$PREV_8"
test "$(sha256sum "$PREV_8" | cut -d' ' -f1)" = "$PREV_8_SHA"
test "$(jq -er '.revision' "$PREV_8")" = "$(git rev-parse HEAD)"

for input in \
  "$OBS/activity.parquet" \
  "$OBS/cancel_intensity.parquet" \
  "$OBS/lifetime.parquet" \
  "$OBS/response_latency.parquet" \
  "$LIQ" "$RAW_REFERENCE_MANIFEST" "$ADJUSTED_REFERENCE_MANIFEST" \
  "$VWAP_AUDIT" "$APPROVAL_RECORD"; do
  test -s "$input"
done
du -sb "$OBS" > "$RUN_DIR/observation_du_bytes.txt"
python - "$OBS" > "$RUN_DIR/observation_inputs.json.tmp" <<'PY'
from __future__ import annotations
import hashlib, json, sys
from pathlib import Path
root = Path(sys.argv[1])
items = []
for name in ("activity", "cancel_intensity", "lifetime", "response_latency"):
    path = root / f"{name}.parquet"
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    items.append({"kind": name, "path": str(path), "bytes": path.stat().st_size, "sha256": digest})
print(json.dumps({"schema_version": "observation_inputs_v1", "items": items}, indent=2, sort_keys=True))
PY
python -m json.tool "$RUN_DIR/observation_inputs.json.tmp" >/dev/null
mv "$RUN_DIR/observation_inputs.json.tmp" "$RUN_DIR/observation_inputs.json"

cp "$APPROVAL_RECORD" "$RUN_DIR/approval_record.yaml"
python - "$RUN_DIR/approval_record.yaml" "$PREV_8" "$PREV_8_SHA" \
  > "$RUN_DIR/approval_validation.json.tmp" <<'PY'
from __future__ import annotations
import json, subprocess, sys
from pathlib import Path
import yaml

record_path = Path(sys.argv[1])
marker_path = Path(sys.argv[2])
marker_sha = sys.argv[3]
record = yaml.safe_load(record_path.read_text(encoding="utf-8"))
marker = json.loads(marker_path.read_text(encoding="utf-8"))
required = {
    "decision", "approver", "utc_time", "git_revision", "train_period",
    "step8_marker_sha256", "theta_artifacts_sha256", "bundle_sha256",
}
if not isinstance(record, dict) or not required.issubset(record):
    raise SystemExit("approval record is missing required fields")
head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
assert record["decision"] == "APPROVED"
assert record["approver"] and record["utc_time"]
assert record["git_revision"] == head == marker["revision"]
assert record["train_period"] == "2020-01-02..2022-12-31"
assert record["step8_marker_sha256"] == marker_sha
assert record["theta_artifacts_sha256"] == marker["theta_artifacts_sha256"]
assert record["bundle_sha256"] == marker["artifacts_sha256"]
print(json.dumps({"passed": True, "record": record}, indent=2, sort_keys=True))
PY
python -m json.tool "$RUN_DIR/approval_validation.json.tmp" >/dev/null
mv "$RUN_DIR/approval_validation.json.tmp" "$RUN_DIR/approval_validation.json"

snapshot_tree "$RUN_DIR/baselines_pre.sha256" "$BASELINES"
jq -n \
  '{schema_version:"baseline_memory_decision_v1",
    decision:"kind_independent_streaming",
    estimate_bytes:null,
    reason:"four BASELINE_KINDS are loaded, built, written, and released independently"}' \
  > "$RUN_DIR/baseline_memory_decision.json"
python scripts/run_guarded.py \
  --name build_hist_baselines --memory-max 100G \
  --manifest-out "$RUN_DIR/guards/baseline.manifest_path" \
  --log "$RUN_DIR/logs/baseline.log" \
  --watchdog-timeout 7200 \
  --watchdog-path "$BASELINES" -- \
  python -u scripts/build_hist_baselines.py \
    --observation-root "$OBS" --output-root "$ROOT"
check_guard "$RUN_DIR/guards/baseline.manifest_path"
test -n "$(find "$BASELINES" -type f -print -quit)"
snapshot_tree "$RUN_DIR/baselines_post.sha256" "$BASELINES"

archive_file "$ACCEPT/production_inputs.sha256"
{
  sha256sum \
    PLAN/factor_preregister.yaml \
    因子/algobench/configs/params_set01_frozen.yaml \
    因子/algobench/configs/attention_ic_1d3d.yaml \
    因子/algobench/configs/labels_d1_1030.yaml \
    "$RUN_DIR/approval_record.yaml" "$LIQ" \
    "$RAW_REFERENCE_MANIFEST" "$ADJUSTED_REFERENCE_MANIFEST" "$VWAP_AUDIT" \
    "$OBS/activity.parquet" "$OBS/cancel_intensity.parquet" \
    "$OBS/lifetime.parquet" "$OBS/response_latency.parquet"
  find "$BASELINES" -type f -print0 | sort -z | xargs -0 -r sha256sum
} > "$RUN_DIR/production_inputs.sha256"
cp "$RUN_DIR/production_inputs.sha256" "$ACCEPT/production_inputs.sha256.tmp"
mv "$ACCEPT/production_inputs.sha256.tmp" "$ACCEPT/production_inputs.sha256"
INPUT_LOCK_SHA256="$(sha256sum "$RUN_DIR/production_inputs.sha256" | cut -d' ' -f1)"

snapshot_tree "$RUN_DIR/canary_pre.sha256" "$ROOT/panel_win0930_1030"
PANEL_TEL="$ROOT/panel_win0930_1030/shards/date=2026-06-30.telemetry.json"
if test -e "$PANEL_TEL"; then
  test -r "$ACCEPT/production_lock.json"
  test "$(jq -er '.input_lock_sha256' "$ACCEPT/production_lock.json")" = "$INPUT_LOCK_SHA256"
fi
python scripts/run_guarded.py \
  --name canary_panel --memory-max 100G \
  --manifest-out "$RUN_DIR/guards/canary_panel.manifest_path" \
  --log "$RUN_DIR/logs/canary_panel.log" \
  --watchdog-timeout 7200 \
  --watchdog-path "$ROOT/performance/query_telemetry.jsonl" \
  --watchdog-path "$ROOT/panel_win0930_1030/shards" -- \
  python -u scripts/run_formal_panel.py \
    --start 2026-06-30 --end 2026-06-30 \
    --phase all --workers 4 --compute-workers 8 --parser-threads 8 \
    --stock-day-progress --resume
check_guard "$RUN_DIR/guards/canary_panel.manifest_path"

archive_file "$ACCEPT/production_lock.json"
jq -e \
  --arg revision "$(git rev-parse HEAD)" \
  --arg approval_record "$RUN_DIR/approval_record.yaml" \
  --arg input_lock_sha256 "$INPUT_LOCK_SHA256" '
    if (.date == "2026-06-30" and .phase == "all"
      and .output_rows == (.expected_codes | length))
    then {revision:$revision, approval_record:$approval_record,
      input_lock_sha256:$input_lock_sha256, date, phase, fingerprint,
      registry_hash, scorer_registry_hash, engine_config_hash,
      formal_columns_hash, expected_codes_hash, universe_fingerprint, output_rows}
    else error("production canary telemetry failed validation") end
  ' "$PANEL_TEL" > "$RUN_DIR/production_lock.json"
cp "$RUN_DIR/production_lock.json" "$ACCEPT/production_lock.json.tmp"
mv "$ACCEPT/production_lock.json.tmp" "$ACCEPT/production_lock.json"

python scripts/run_guarded.py \
  --name canary_labels --memory-max 100G \
  --manifest-out "$RUN_DIR/guards/canary_labels.manifest_path" \
  --log "$RUN_DIR/logs/canary_labels.log" \
  --watchdog-timeout 7200 \
  --watchdog-path "$ROOT/performance/query_telemetry.jsonl" \
  --watchdog-path "$ROOT/labels_d1_1030/shards" -- \
  python -u scripts/build_labels_d1_1030.py \
    --start 2026-06-30 --end 2026-06-30 \
    --extract-workers 4 --compute-workers 8 --parser-threads 8 \
    --stock-day-progress
check_guard "$RUN_DIR/guards/canary_labels.manifest_path"
python scripts/run_guarded.py \
  --name canary_nonrandom --memory-max 100G \
  --manifest-out "$RUN_DIR/guards/canary_nonrandom.manifest_path" \
  --log "$RUN_DIR/logs/canary_nonrandom.log" \
  --watchdog-timeout 7200 \
  --watchdog-path "$ROOT/stage2/nonrandom_placebo_v1" -- \
  python -u scripts/build_nonrandom_placebo.py \
    --date 2026-06-30 --output-root "$ROOT" --resume
check_guard "$RUN_DIR/guards/canary_nonrandom.manifest_path"
python scripts/run_guarded.py \
  --name canary_idio --memory-max 100G \
  --manifest-out "$RUN_DIR/guards/canary_idio.manifest_path" \
  --log "$RUN_DIR/logs/canary_idio.log" \
  --watchdog-timeout 7200 \
  --watchdog-path "$ROOT/stage2/idiosyncratic_active_v1" -- \
  python -u scripts/build_idio_decomposition.py \
    --date 2026-06-30 --liquidity-groups "$LIQ" \
    --output-root "$ROOT" --resume
check_guard "$RUN_DIR/guards/canary_idio.manifest_path"

CANARY_ROWS="$(jq -er '.output_rows' "$PANEL_TEL")"
LABEL_MANIFEST="$ROOT/labels_d1_1030/shards/date=2026-06-30.manifest.json"
NONRANDOM_MANIFEST="$ROOT/stage2/nonrandom_placebo_v1/shards/date=2026-06-30.manifest.json"
IDIO_MANIFEST="$ROOT/stage2/idiosyncratic_active_v1/shards/date=2026-06-30.manifest.json"
jq -e -s --argjson rows "$CANARY_ROWS" '
  length == 3
  and .[0].date == "2026-06-30"
  and .[0].output_rows == .[0].expected_code_count
  and .[0].output_rows >= $rows
  and all(.[1:][]; .date == "2026-06-30" and .stock_rows == $rows
    and .l2_replay_count == 0 and .return_labels_read == false)
' "$LABEL_MANIFEST" "$NONRANDOM_MANIFEST" "$IDIO_MANIFEST" >/dev/null

while IFS= read -r -d '' pointer; do
  sha256sum "$(cat "$pointer")"
done < <(find "$RUN_DIR/guards" -name '*.manifest_path' -print0 | sort -z) \
  > "$RUN_DIR/guard_manifests.sha256"
sha256sum \
  "$RUN_DIR/observation_inputs.json" "$RUN_DIR/observation_du_bytes.txt" \
  "$RUN_DIR/approval_record.yaml" "$RUN_DIR/approval_validation.json" \
  "$RUN_DIR/baseline_memory_decision.json" \
  "$RUN_DIR/baselines_pre.sha256" "$RUN_DIR/baselines_post.sha256" \
  "$RUN_DIR/production_inputs.sha256" "$RUN_DIR/production_lock.json" \
  "$PANEL_TEL" "$LABEL_MANIFEST" "$NONRANDOM_MANIFEST" "$IDIO_MANIFEST" \
  "$RUN_DIR/storage_advisory.log" \
  "$RUN_DIR/guard_manifests.sha256" "$RUN_DIR/git_porcelain.txt" \
  > "$RUN_DIR/step10_artifacts.sha256"

jq -n \
  --arg revision "$(git rev-parse HEAD)" --arg run_dir "$RUN_DIR" \
  --arg prev_marker "$PREV_8" --arg prev_sha256 "$PREV_8_SHA" \
  --arg git_porcelain "git_porcelain.txt" \
  --arg observation_inputs_sha256 "$(sha256sum "$RUN_DIR/observation_inputs.json" | cut -d' ' -f1)" \
  --arg input_lock_sha256 "$INPUT_LOCK_SHA256" \
  --arg guard_manifests_sha256 "$(sha256sum "$RUN_DIR/guard_manifests.sha256" | cut -d' ' -f1)" \
  --arg artifacts_sha256 "$(sha256sum "$RUN_DIR/step10_artifacts.sha256" | cut -d' ' -f1)" \
  '{step:"10", utc:(now|todate), revision:$revision, run_dir:$run_dir,
    prev_marker:$prev_marker, prev_marker_sha256:$prev_sha256,
    git_porcelain:$git_porcelain,
    observation_inputs_sha256:$observation_inputs_sha256,
    input_lock_sha256:$input_lock_sha256,
    guard_manifests_sha256:$guard_manifests_sha256,
    artifacts_sha256:$artifacts_sha256}' \
  > "$RUN_DIR/STEP10_SUCCESS.json.tmp"
mv "$RUN_DIR/STEP10_SUCCESS.json.tmp" "$RUN_DIR/STEP10_SUCCESS.json"
printf '%s\t%s\n' "$RUN_DIR/STEP10_SUCCESS.json" \
  "$(sha256sum "$RUN_DIR/STEP10_SUCCESS.json" | cut -d' ' -f1)" \
  >> "$ACCEPT/CHAIN.jsonl.d/10.tsv"
echo "STEP10=PASS run_dir=$RUN_DIR"
```

如果 `hist_observations/hist_observation_v1` 或任一 observation parquet 缺失，本步状态就是 `BLOCKED`；不能创建空文件或回填数字。baseline、panel、labels、两个 stage-2 的 guard 与 `check_guard` 缺一不可。**【用户回填】**：panel/labels canary guard manifest 路径和各自实测峰值、baseline 覆盖、input lock、行数、coverage、stage-2 分布、timing 与磁盘；不得做跨工作负载比较。

## 11. 全量生产流水线

panel 与 labels 全期固定 `extract=4 / compute=8 / Arrow parser threads=8`，运行期间不改变并发参数。每月块严格执行：存储 advisory → guard/watchdog → `check_guard` → 数据完整性校验。stage-2 逐日单进程；所有峰值只记录，真实 OOM、100G hard max、watchdog、命令失败或数据不完整才停止。

```bash
cd "$SIRUI_REPO_ROOT"
source scripts/server-env.sh
set -Eeuo pipefail
shopt -s nullglob
trap 'echo "STEP11=FAIL line=$LINENO cmd=$BASH_COMMAND" >&2' ERR

ROOT="$SIRUI_OUTPUT_ROOT/algobench"
ACCEPT="$ROOT/reports/acceptance"
LIQ="$ROOT/anchors/liquidity_group_strict_prior_v1.parquet"
mkdir -p "$ACCEPT/runs" "$ACCEPT/CHAIN.jsonl.d"
exec 9>"$ACCEPT/acceptance-chain.lock"
flock -n 9
RUN_DIR="$ACCEPT/runs/$(date -u +%Y%m%dT%H%M%SZ)-$(git rev-parse --short HEAD)"
mkdir "$RUN_DIR"
mkdir "$RUN_DIR/guards" "$RUN_DIR/logs" "$RUN_DIR/superseded"

export SIRUI_GEN_ALLOWLIST='^(因子/algobench/configs/params_set01_frozen\.yaml$|因子/algobench/reports/PARAMS_SET01_CALIBRATION\.md$|因子/algobench/reports/calibration/|因子/algobench/research/新factors/)'
check_guard() {
  local pointer="$1" manifest
  test -s "$pointer"; manifest="$(cat "$pointer")"; test -s "$manifest"
  jq -e '
    (.exit_code == 0) and (.killed_by_guard == false)
    and (.scope.events_source == "memory.events")
    and (.parent_slice.events_source == "memory.events.local")
    and (.scope.events_delta.oom_kill == 0)
    and (.scope.events_delta.oom == 0)
    and (.scope.events_delta.max == 0)
    and (.parent_slice.events_delta.oom_kill == 0)
  ' "$manifest" >/dev/null
}
record_storage_advisory() {
  {
    printf 'utc=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    df -B1 "$SIRUI_OUTPUT_ROOT" "$SIRUI_SCRATCH_ROOT"
    du -sb \
      "$ROOT/panel_win0930_1030" "$ROOT/labels_d1_1030" \
      "$ROOT/pair_candidates" "$ROOT/placebo_sufficient" \
      "$ROOT/stage2" 2>/dev/null || true
  } >> "$RUN_DIR/storage_advisory.log" 2>&1 || true
}
clean_gate() {
  git -c core.quotepath=false status --porcelain | tee "$RUN_DIR/git_porcelain.txt"
  awk -v allow="$SIRUI_GEN_ALLOWLIST" '
    { path=substr($0,4); if (path !~ allow) bad=1 }
    END { exit bad }
  ' "$RUN_DIR/git_porcelain.txt"
}
snapshot_tree() {
  local output="$1" root="$2"
  if test -d "$root"; then
    find "$root" -type f -print0 | sort -z | xargs -0 -r sha256sum
  fi > "$output"
}
chain_knows_sha() {
  local wanted="$1" marker recorded run_dir
  while IFS=$'\t' read -r marker recorded; do
    test -r "$marker" || return 1
    test "$(sha256sum "$marker" | cut -d' ' -f1)" = "$recorded" || return 1
    run_dir="$(jq -er '.run_dir' "$marker")"
    if grep -R -F -q \
      --include='*.sha256' --include='STEP*_SUCCESS.json' \
      "$wanted" "$run_dir"; then
      return 0
    fi
  done < <(find "$ACCEPT/CHAIN.jsonl.d" -type f -name '*.tsv' -exec cat {} +)
  return 1
}
archive_file() {
  local path="$1" digest
  if test -e "$path"; then
    digest="$(sha256sum "$path" | cut -d' ' -f1)"
    chain_knows_sha "$digest" || {
      echo "unchained fixed-path evidence: $path sha256=$digest" >&2
      return 1
    }
    sha256sum "$path" >> "$RUN_DIR/superseded.sha256"
    cp "$path" "$RUN_DIR/superseded/$(basename "$path").superseded"
  fi
}

clean_gate
record_storage_advisory
PREV_10="$(tail -n 1 "$ACCEPT/CHAIN.jsonl.d/10.tsv" | cut -f1)"
PREV_10_SHA="$(tail -n 1 "$ACCEPT/CHAIN.jsonl.d/10.tsv" | cut -f2)"
test -r "$PREV_10"
test "$(sha256sum "$PREV_10" | cut -d' ' -f1)" = "$PREV_10_SHA"
test "$(jq -er '.revision' "$PREV_10")" = "$(git rev-parse HEAD)"
STEP10_RUN_DIR="$(jq -er '.run_dir' "$PREV_10")"
INPUT_LOCK_SHA256="$(jq -er '.input_lock_sha256' "$PREV_10")"
test "$(sha256sum "$ACCEPT/production_inputs.sha256" | cut -d' ' -f1)" = "$INPUT_LOCK_SHA256"
test "$(sha256sum "$STEP10_RUN_DIR/production_inputs.sha256" | cut -d' ' -f1)" = "$INPUT_LOCK_SHA256"

IFS=$'\t' read -r \
  LOCKED_INPUT_SHA256 APPROVED_REGISTRY_HASH APPROVED_SCORER_HASH \
  APPROVED_ENGINE_HASH APPROVED_COLUMNS_HASH \
  < <(jq -er '[.input_lock_sha256, .registry_hash, .scorer_registry_hash,
    .engine_config_hash, .formal_columns_hash] | @tsv' \
    "$STEP10_RUN_DIR/production_lock.json")
test "$LOCKED_INPUT_SHA256" = "$INPUT_LOCK_SHA256"

FULL_RUN_MARKER="$ACCEPT/full_run_input_lock.json"
archive_file "$FULL_RUN_MARKER"
jq -n \
  --arg revision "$(git rev-parse HEAD)" \
  --arg input_lock_sha256 "$INPUT_LOCK_SHA256" \
  '{revision:$revision, input_lock_sha256:$input_lock_sha256}' \
  > "$RUN_DIR/full_run_input_lock.json"
cp "$RUN_DIR/full_run_input_lock.json" "$FULL_RUN_MARKER.tmp"
mv "$FULL_RUN_MARKER.tmp" "$FULL_RUN_MARKER"

mapfile -t CHUNKS < <(python - <<'PY'
from datetime import date, timedelta
start, end = date(2020, 1, 2), date(2026, 7, 1)
cur = start
while cur <= end:
    nxt = date(cur.year + (cur.month == 12), cur.month % 12 + 1, 1)
    print(cur.isoformat(), min(nxt - timedelta(days=1), end).isoformat())
    cur = nxt
PY
)

snapshot_tree "$RUN_DIR/panel_pre.sha256" "$ROOT/panel_win0930_1030"
EXTRACT_WORKERS=4
COMPUTE_WORKERS=8
PARSER_THREADS=8
for chunk in "${CHUNKS[@]}"; do
  read -r CSTART CEND <<< "$chunk"
  record_storage_advisory
  pointer="$RUN_DIR/guards/panel_${CSTART}.manifest_path"
  python scripts/run_guarded.py \
    --name "panel_${CSTART}" --memory-max 100G \
    --manifest-out "$pointer" \
    --log "$RUN_DIR/logs/panel_${CSTART}.log" \
    --watchdog-timeout 7200 \
    --watchdog-path "$ROOT/performance/query_telemetry.jsonl" \
    --watchdog-path "$ROOT/panel_win0930_1030/shards" -- \
    python -u scripts/run_formal_panel.py \
      --start "$CSTART" --end "$CEND" --phase all \
      --workers "$EXTRACT_WORKERS" --compute-workers "$COMPUTE_WORKERS" \
      --parser-threads "$PARSER_THREADS" --stock-day-progress --resume
  check_guard "$pointer"
done

: > "$RUN_DIR/production_dates.new"
TELEMETRIES=("$ROOT"/panel_win0930_1030/shards/date=*.telemetry.json)
(( ${#TELEMETRIES[@]} > 0 ))
for telemetry in "${TELEMETRIES[@]}"; do
  day="$(basename "$telemetry" .telemetry.json)"
  day="${day#date=}"
  if [[ "$day" < "2020-01-02" || "$day" > "2026-07-01" ]]; then
    continue
  fi
  jq -e \
    --arg day "$day" --arg registry "$APPROVED_REGISTRY_HASH" \
    --arg scorer "$APPROVED_SCORER_HASH" --arg engine "$APPROVED_ENGINE_HASH" \
    --arg columns "$APPROVED_COLUMNS_HASH" '
      .date == $day and .phase == "all"
      and .registry_hash == $registry and .scorer_registry_hash == $scorer
      and .engine_config_hash == $engine and .formal_columns_hash == $columns
      and .output_rows == (.expected_codes | length)
    ' "$telemetry" >/dev/null
  printf '%s\n' "$day" >> "$RUN_DIR/production_dates.new"
done
sort -u "$RUN_DIR/production_dates.new" > "$RUN_DIR/production_dates.txt"
test -s "$RUN_DIR/production_dates.txt"
archive_file "$ACCEPT/production_dates.txt"
cp "$RUN_DIR/production_dates.txt" "$ACCEPT/production_dates.txt.tmp"
mv "$ACCEPT/production_dates.txt.tmp" "$ACCEPT/production_dates.txt"

snapshot_tree "$RUN_DIR/labels_pre.sha256" "$ROOT/labels_d1_1030"
for chunk in "${CHUNKS[@]}"; do
  read -r CSTART CEND <<< "$chunk"
  record_storage_advisory
  pointer="$RUN_DIR/guards/labels_${CSTART}.manifest_path"
  python scripts/run_guarded.py \
    --name "labels_${CSTART}" --memory-max 100G \
    --manifest-out "$pointer" \
    --log "$RUN_DIR/logs/labels_${CSTART}.log" \
    --watchdog-timeout 7200 \
    --watchdog-path "$ROOT/performance/query_telemetry.jsonl" \
    --watchdog-path "$ROOT/labels_d1_1030/shards" -- \
    python -u scripts/build_labels_d1_1030.py \
      --start "$CSTART" --end "$CEND" \
      --extract-workers "$EXTRACT_WORKERS" \
      --compute-workers "$COMPUTE_WORKERS" \
      --parser-threads "$PARSER_THREADS" --stock-day-progress
  check_guard "$pointer"
done

python scripts/run_guarded.py \
  --name label_key_validation --memory-max 100G \
  --manifest-out "$RUN_DIR/guards/label_keys.manifest_path" \
  --log "$RUN_DIR/logs/label_keys.log" \
  --watchdog-timeout 7200 -- \
  python -u - "$ROOT" "$RUN_DIR/production_dates.txt" <<'PY'
from pathlib import Path
import sys
import pandas as pd
root = Path(sys.argv[1])
dates = [v.strip() for v in Path(sys.argv[2]).read_text(encoding="utf-8").splitlines() if v.strip()]
for day in dates:
    panel = pd.read_parquet(root / "panel_win0930_1030" / "shards" / f"date={day}.parquet", columns=["date", "code"])
    labels = pd.read_parquet(root / "labels_d1_1030" / "shards" / f"date={day}.parquet", columns=["date", "code"])
    for name, frame in (("panel", panel), ("labels", labels)):
        if frame.duplicated(["date", "code"]).any():
            raise SystemExit(f"{name} has duplicate keys on {day}")
    missing = sorted(set(panel["code"].astype(str).str.zfill(6)) - set(labels["code"].astype(str).str.zfill(6)))
    if missing:
        raise SystemExit(f"labels miss {len(missing)} panel codes on {day}: {missing[:10]}")
print(f"label-key-coverage dates={len(dates)} missing=0")
PY
check_guard "$RUN_DIR/guards/label_keys.manifest_path"

while IFS= read -r day; do
  record_storage_advisory
  rows="$(jq -er '.output_rows' \
    "$ROOT/panel_win0930_1030/shards/date=$day.telemetry.json")"
  for processor in nonrandom idio; do
    pointer="$RUN_DIR/guards/stage2_${day}_${processor}.manifest_path"
    if [[ "$processor" == "nonrandom" ]]; then
      command=(python -u scripts/build_nonrandom_placebo.py
        --date "$day" --output-root "$ROOT" --resume)
    else
      command=(python -u scripts/build_idio_decomposition.py
        --date "$day" --liquidity-groups "$LIQ" --output-root "$ROOT" --resume)
    fi
    python scripts/run_guarded.py \
      --name "stage2_${day}_${processor}" --memory-max 100G \
      --manifest-out "$pointer" \
      --log "$RUN_DIR/logs/stage2_${day}_${processor}.log" \
      --watchdog-timeout 7200 \
      --watchdog-path "$ROOT/stage2" -- \
      "${command[@]}"
    check_guard "$pointer"
  done
  jq -e -s --arg day "$day" --argjson rows "$rows" '
    length == 3 and .[0].date == $day
    and .[0].output_rows == .[0].expected_code_count
    and .[0].output_rows >= $rows
    and all(.[1:][]; .date == $day and .stock_rows == $rows
      and .l2_replay_count == 0 and .return_labels_read == false)
  ' \
    "$ROOT/labels_d1_1030/shards/date=$day.manifest.json" \
    "$ROOT/stage2/nonrandom_placebo_v1/shards/date=$day.manifest.json" \
    "$ROOT/stage2/idiosyncratic_active_v1/shards/date=$day.manifest.json" \
    >/dev/null
done < "$RUN_DIR/production_dates.txt"

while IFS= read -r -d '' pointer; do
  sha256sum "$(cat "$pointer")"
done < <(find "$RUN_DIR/guards" -name '*.manifest_path' -print0 | sort -z) \
  > "$RUN_DIR/guard_manifests.sha256"
sha256sum \
  "$RUN_DIR/full_run_input_lock.json" "$RUN_DIR/production_dates.txt" \
  "$RUN_DIR/panel_pre.sha256" "$RUN_DIR/labels_pre.sha256" \
  "$RUN_DIR/storage_advisory.log" "$RUN_DIR/guard_manifests.sha256" \
  "$RUN_DIR/git_porcelain.txt" "$STEP10_RUN_DIR/production_inputs.sha256" \
  > "$RUN_DIR/step11_artifacts.sha256"

jq -n \
  --arg revision "$(git rev-parse HEAD)" --arg run_dir "$RUN_DIR" \
  --arg prev_marker "$PREV_10" --arg prev_sha256 "$PREV_10_SHA" \
  --arg git_porcelain "git_porcelain.txt" \
  --arg input_lock_sha256 "$INPUT_LOCK_SHA256" \
  --arg guard_manifests_sha256 "$(sha256sum "$RUN_DIR/guard_manifests.sha256" | cut -d' ' -f1)" \
  --arg production_dates_sha256 "$(sha256sum "$RUN_DIR/production_dates.txt" | cut -d' ' -f1)" \
  --arg artifacts_sha256 "$(sha256sum "$RUN_DIR/step11_artifacts.sha256" | cut -d' ' -f1)" \
  '{step:"11", utc:(now|todate), revision:$revision, run_dir:$run_dir,
    prev_marker:$prev_marker, prev_marker_sha256:$prev_sha256,
    git_porcelain:$git_porcelain, input_lock_sha256:$input_lock_sha256,
    guard_manifests_sha256:$guard_manifests_sha256,
    production_dates_sha256:$production_dates_sha256,
    artifacts_sha256:$artifacts_sha256}' \
  > "$RUN_DIR/STEP11_SUCCESS.json.tmp"
mv "$RUN_DIR/STEP11_SUCCESS.json.tmp" "$RUN_DIR/STEP11_SUCCESS.json"
printf '%s\t%s\n' "$RUN_DIR/STEP11_SUCCESS.json" \
  "$(sha256sum "$RUN_DIR/STEP11_SUCCESS.json" | cut -d' ' -f1)" \
  >> "$ACCEPT/CHAIN.jsonl.d/11.tsv"
echo "STEP11=PASS run_dir=$RUN_DIR"
```

panel、labels 与两个 stage-2 都按完整日 resume；canary 仅在 fingerprint/input lock 一致时复用。每月/每日均有独立 log 与 manifest pointer，所有 manifest 聚合入链。panel/labels 的 scheduler manifest 必须记录 `extract_workers=4`、`compute_workers=8`、`parser_threads_per_stream=8`。**【用户回填】**：生产日期数/股票日、固定 4/8/8 配置、失败/blocked、coverage、H_k、置换有效率、idio 分组覆盖、真实 timing/RSS/磁盘与 watchdog 状态。

## 12. notebook 全 inventory、最终验收与归档

builder 运行前必须把现有 notebook hash inventory 封存进本轮 RUN_DIR；生成与执行整体包 guard。最终 preregister JSON、生产日派生产物、notebook post inventory、磁盘记录和放行证据全部留在 RUN_DIR。

```bash
cd "$SIRUI_REPO_ROOT"
source scripts/server-env.sh
set -Eeuo pipefail
trap 'echo "STEP12=FAIL line=$LINENO cmd=$BASH_COMMAND" >&2' ERR

ROOT="$SIRUI_OUTPUT_ROOT/algobench"
ACCEPT="$ROOT/reports/acceptance"
mkdir -p "$ACCEPT/runs" "$ACCEPT/CHAIN.jsonl.d"
exec 9>"$ACCEPT/acceptance-chain.lock"
flock -n 9
RUN_DIR="$ACCEPT/runs/$(date -u +%Y%m%dT%H%M%SZ)-$(git rev-parse --short HEAD)"
mkdir "$RUN_DIR"
mkdir "$RUN_DIR/guards" "$RUN_DIR/logs"

export SIRUI_GEN_ALLOWLIST='^(因子/algobench/configs/params_set01_frozen\.yaml$|因子/algobench/reports/PARAMS_SET01_CALIBRATION\.md$|因子/algobench/reports/calibration/|因子/algobench/research/新factors/)'
check_guard() {
  local pointer="$1" manifest
  test -s "$pointer"; manifest="$(cat "$pointer")"; test -s "$manifest"
  jq -e '
    (.exit_code == 0) and (.killed_by_guard == false)
    and (.scope.events_source == "memory.events")
    and (.parent_slice.events_source == "memory.events.local")
    and (.scope.events_delta.oom_kill == 0)
    and (.scope.events_delta.oom == 0)
    and (.scope.events_delta.max == 0)
    and (.parent_slice.events_delta.oom_kill == 0)
  ' "$manifest" >/dev/null
}
record_storage_advisory() {
  {
    printf 'utc=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    df -B1 "$SIRUI_OUTPUT_ROOT" "$SIRUI_SCRATCH_ROOT"
    du -sb 因子/algobench/research/新factors 2>/dev/null || true
  } >> "$RUN_DIR/storage_advisory.log" 2>&1 || true
}
clean_gate() {
  git -c core.quotepath=false status --porcelain | tee "$RUN_DIR/git_porcelain.txt"
  awk -v allow="$SIRUI_GEN_ALLOWLIST" '
    { path=substr($0,4); if (path !~ allow) bad=1 }
    END { exit bad }
  ' "$RUN_DIR/git_porcelain.txt"
}

clean_gate
record_storage_advisory
PREV_11="$(tail -n 1 "$ACCEPT/CHAIN.jsonl.d/11.tsv" | cut -f1)"
PREV_11_SHA="$(tail -n 1 "$ACCEPT/CHAIN.jsonl.d/11.tsv" | cut -f2)"
test -r "$PREV_11"
test "$(sha256sum "$PREV_11" | cut -d' ' -f1)" = "$PREV_11_SHA"
test "$(jq -er '.revision' "$PREV_11")" = "$(git rev-parse HEAD)"
STEP11_RUN_DIR="$(jq -er '.run_dir' "$PREV_11")"
STEP10_MARKER="$(jq -er '.prev_marker' "$PREV_11")"
STEP10_RUN_DIR="$(jq -er '.run_dir' "$STEP10_MARKER")"
INPUT_LOCK_SHA256="$(jq -er '.input_lock_sha256' "$PREV_11")"
test "$(sha256sum "$ACCEPT/production_inputs.sha256" | cut -d' ' -f1)" = "$INPUT_LOCK_SHA256"
test "$(sha256sum "$STEP10_RUN_DIR/production_inputs.sha256" | cut -d' ' -f1)" = "$INPUT_LOCK_SHA256"

find 因子/algobench/research/新factors -type f -name '*.ipynb' -print0 \
  | sort -z | xargs -0 -r sha256sum \
  > "$RUN_DIR/notebooks_pre.sha256"

python scripts/run_guarded.py \
  --name build_formal_notebooks --memory-max 100G \
  --manifest-out "$RUN_DIR/guards/notebooks.manifest_path" \
  --log "$RUN_DIR/logs/notebooks.log" \
  --watchdog-timeout 7200 \
  --watchdog-path 因子/algobench/research/新factors -- \
  python -u scripts/build_formal_notebooks.py --execute --kernel rq
check_guard "$RUN_DIR/guards/notebooks.manifest_path"

find 因子/algobench/research/新factors -type f -name '*.ipynb' -print0 \
  | sort -z | xargs -0 -r sha256sum \
  > "$RUN_DIR/notebooks.sha256"
test -s "$RUN_DIR/notebooks.sha256"
python scripts/validate_preregister.py --json \
  > "$RUN_DIR/final_preregister_inventory.json.tmp"
python -m json.tool "$RUN_DIR/final_preregister_inventory.json.tmp" >/dev/null
mv "$RUN_DIR/final_preregister_inventory.json.tmp" \
  "$RUN_DIR/final_preregister_inventory.json"

: > "$RUN_DIR/production_artifacts.sha256"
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
    >> "$RUN_DIR/production_artifacts.sha256"
done < "$STEP11_RUN_DIR/production_dates.txt"

du -sb \
  "$ROOT/anchors/raw/reference" "$ROOT/panel_win0930_1030" \
  "$ROOT/pair_candidates" "$ROOT/placebo_sufficient" \
  "$ROOT/hist_baselines" "$ROOT/stage2" "$ROOT/labels_d1_1030" \
  > "$RUN_DIR/final_disk_usage.txt"
df -B1 "$SIRUI_OUTPUT_ROOT" "$SIRUI_SCRATCH_ROOT" \
  > "$RUN_DIR/final_filesystems.txt"

python - "$ACCEPT" "$(git rev-parse HEAD)" > "$RUN_DIR/chain_validation.json.tmp" <<'PY'
from __future__ import annotations
import hashlib, json, sys
from pathlib import Path

accept = Path(sys.argv[1])
head = sys.argv[2]
steps = ("7A", "7", "8", "10", "11")
markers = {}
hashes = {}
for step in steps:
    line = (accept / "CHAIN.jsonl.d" / f"{step}.tsv").read_text(encoding="utf-8").splitlines()[-1]
    marker_text, recorded = line.split("\t")
    marker = Path(marker_text)
    actual = hashlib.sha256(marker.read_bytes()).hexdigest()
    if actual != recorded:
        raise SystemExit(f"CHAIN sha mismatch at step {step}")
    document = json.loads(marker.read_text(encoding="utf-8"))
    if document["revision"] != head or str(document["step"]) != step:
        raise SystemExit(f"CHAIN revision/step mismatch at step {step}")
    markers[step], hashes[step] = marker, actual
if json.loads(markers["7A"].read_text(encoding="utf-8")).get("genesis") is not True:
    raise SystemExit("7A is not the genesis marker")
for child, parent in (("7", "7A"), ("8", "7"), ("10", "8"), ("11", "10")):
    document = json.loads(markers[child].read_text(encoding="utf-8"))
    if Path(document["prev_marker"]) != markers[parent] or document["prev_marker_sha256"] != hashes[parent]:
        raise SystemExit(f"broken prev link at step {child}")
approval = json.loads((Path(json.loads(markers["10"].read_text(encoding="utf-8"))["run_dir"]) / "approval_validation.json").read_text(encoding="utf-8"))
if approval.get("passed") is not True or approval["record"]["decision"] != "APPROVED":
    raise SystemExit("approval validation is not APPROVED")
print(json.dumps({"passed": True, "revision": head, "steps": list(steps), "hashes": hashes}, indent=2, sort_keys=True))
PY
python -m json.tool "$RUN_DIR/chain_validation.json.tmp" >/dev/null
mv "$RUN_DIR/chain_validation.json.tmp" "$RUN_DIR/chain_validation.json"
printf '%s\n' "PRODUCTION ACCEPTED" > "$RUN_DIR/production_acceptance.txt"

NOTEBOOK_MANIFEST="$(cat "$RUN_DIR/guards/notebooks.manifest_path")"
sha256sum \
  "$STEP10_RUN_DIR/production_inputs.sha256" \
  "$STEP10_RUN_DIR/production_lock.json" \
  "$STEP11_RUN_DIR/full_run_input_lock.json" \
  "$STEP11_RUN_DIR/production_dates.txt" \
  "$RUN_DIR/production_artifacts.sha256" \
  "$RUN_DIR/notebooks_pre.sha256" "$RUN_DIR/notebooks.sha256" \
  "$RUN_DIR/final_preregister_inventory.json" \
  "$RUN_DIR/storage_advisory.log" \
  "$RUN_DIR/final_disk_usage.txt" "$RUN_DIR/final_filesystems.txt" \
  "$RUN_DIR/chain_validation.json" "$RUN_DIR/production_acceptance.txt" \
  "$NOTEBOOK_MANIFEST" "$RUN_DIR/git_porcelain.txt" \
  > "$RUN_DIR/final_acceptance_bundle.sha256"

jq -n \
  --arg revision "$(git rev-parse HEAD)" --arg run_dir "$RUN_DIR" \
  --arg prev_marker "$PREV_11" --arg prev_sha256 "$PREV_11_SHA" \
  --arg git_porcelain "git_porcelain.txt" \
  --arg input_lock_sha256 "$INPUT_LOCK_SHA256" \
  --arg guard_manifest_sha256 "$(sha256sum "$NOTEBOOK_MANIFEST" | cut -d' ' -f1)" \
  --arg artifacts_sha256 "$(sha256sum "$RUN_DIR/final_acceptance_bundle.sha256" | cut -d' ' -f1)" \
  '{step:"12", utc:(now|todate), revision:$revision, run_dir:$run_dir,
    prev_marker:$prev_marker, prev_marker_sha256:$prev_sha256,
    git_porcelain:$git_porcelain, input_lock_sha256:$input_lock_sha256,
    guard_manifest_sha256:$guard_manifest_sha256,
    artifacts_sha256:$artifacts_sha256}' \
  > "$RUN_DIR/STEP12_SUCCESS.json.tmp"
mv "$RUN_DIR/STEP12_SUCCESS.json.tmp" "$RUN_DIR/STEP12_SUCCESS.json"
printf '%s\t%s\n' "$RUN_DIR/STEP12_SUCCESS.json" \
  "$(sha256sum "$RUN_DIR/STEP12_SUCCESS.json" | cut -d' ' -f1)" \
  >> "$ACCEPT/CHAIN.jsonl.d/12.tsv"
LAST_12_SHA="$(tail -n 1 "$ACCEPT/CHAIN.jsonl.d/12.tsv" | cut -f2)"
test "$(sha256sum "$RUN_DIR/STEP12_SUCCESS.json" | cut -d' ' -f1)" = "$LAST_12_SHA"
test "$(jq -er '.prev_marker' "$RUN_DIR/STEP12_SUCCESS.json")" = "$PREV_11"
test "$(jq -er '.prev_marker_sha256' "$RUN_DIR/STEP12_SUCCESS.json")" = "$PREV_11_SHA"
echo "STEP12=PASS PRODUCTION_ACCEPTED run_dir=$RUN_DIR"
```

生成/执行数量必须动态等于 active inventory，失败为 0；f53 必须有 raw×idio 四象限。notebook、hash、inventory、存储 advisory 记录、CHAIN、revision、审批字段或未解释的 NaN 任一不通过，都不得写 `production_acceptance.txt` 或 STEP12 marker；磁盘余量数值本身不阻断，实际 `ENOSPC` 仍通过命令失败阻断。当前没有单独的 coverage/failure/resource 总报告 finalizer，不能仅凭文件名声称已生成。**【用户回填】**：generated/executed/failed、分层计数、最终 coverage/失败/blocked、guard manifest、资源、RUN_DIR 与 final bundle hash。

## 派生工件写入基准矩阵

该基准只重放已经验证的 pair candidate store 和 placebo sufficient 工件；不得传入原始 L2 路径，也不得在运行前后查询数据库。每个组合使用新的 `$DERIVED_SCRATCH` 子目录：

```bash
python scripts/benchmark_formal_artifact_writes.py \
  --pair-store "$PAIR_STORE" \
  --placebo-root "$PLACEBO_ROOT" \
  --destination-root "$DERIVED_SCRATCH/write-bench" \
  --codec zstd \
  --zstd-level 3 \
  --writer-concurrency 1 \
  --repeat 3 \
  --result-json "$DERIVED_SCRATCH/write-bench-zstd3-c1.json"
```

对 `zstd`、`snappy`、`lz4` 以及 `--writer-concurrency 1/2/4/8` 运行矩阵。JSON 必须保留每次原始重复、median、schema/行数/fingerprint 回读验证、逻辑字节数和文件数量。只有端到端墙钟至少改善 5% 或受影响写入阶段至少改善 20%，同时输出不超过基线 1.5 倍且回读下降不超过 20% 时，才允许修改生产默认 codec/并发；否则保留当前默认值并封存结果。

## 证据链、不可变目录与覆盖规则

- **A 原始输入**：L1/L2、reference cache、observation 永不修改。
- **B 不可变验收证据**：`acceptance/runs/`、CHAIN 记录、guard manifest 永不覆盖。每个人工块用不带 `-p` 的 `mkdir "$RUN_DIR"`；已存在即失败。CHAIN 在独占 `acceptance-chain.lock` 持有期间 append。
- **C canonical 派生产物**：panel、labels、stage-2、baseline、校准三产物、notebooks、`production_lock.json`、`production_inputs.sha256`、`full_run_input_lock.json`、`production_dates.txt` 只允许原子更新。更新前必须把旧文件或旧 hash inventory 封存到当前 RUN_DIR。
- 固定路径旧证据若其 sha256 无法在已验证 CHAIN marker 所指 RUN_DIR 中找到，立即停止并人工处置；不得覆盖。marker 引用 C 类产物时只引用 RUN_DIR 副本的 hash。
- 链条固定为 `7A(genesis) → 7 → 8 → (9 人工审批) → 10 → 11 → 12`。7A 是唯一没有 `prev_marker` 的节点；其余 marker 缺失 `prev_marker/prev_marker_sha256` 即无效。
- 每个 marker 必含 `step, utc, revision, run_dir, git_porcelain`，7A 以外还含 `prev_marker, prev_marker_sha256`；并含本步 guard manifest(s)、关键输入锁和产物 inventory 的 sha256。任何 marker 只在整块成功后由 `.tmp → mv` 生成。
- `clean_gate` 的 allowlist 只允许校准三产物、`reports/calibration/` 与 `research/新factors/`。任何其他脏文件（包括未跟踪代码）阻断正式块。修改 allowlist 必须先在本节记录理由。

## 放行结论模板

只有 STEP7A/7/8/10/11/12 六个 marker 齐全、CHAIN 每环 sha256 与 prev 链验证通过、全链 revision 一致、第 9 步审批记录逐字段验证通过，才可写 `PRODUCTION ACCEPTED`。否则只能写 `PARTIAL` 或 `BLOCKED` 并列出精确原因。旧时区错误 pilot、27/150 `ABORTED`、本地 2×2 合成结果和 smoke 均不得填入生产统计栏；第 8 步只证明跨年端到端正确性，不能代替第 10 步 canary 或全量统计。

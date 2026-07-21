# 正式流水线 I/O 与流式归约实施计划

> **给 Claude：** 必须使用子技能 `superpowers:executing-plans`，逐项实施本计划。
>
> **给 Codex：** 允许在一次执行会话中连续完成全部任务；每个任务仍须保持独立实现、独立验证和独立提交，每次提交前运行该任务指定的测试。遇到决策闸门时，记录本地可获得的证据并继续实现保持安全默认值的后续任务；需要外部审批或正式服务器实测才能切换的默认值不得擅自改变，也不得伪造闸门通过。不得把多个任务合并成一次大范围重写。

**目标：** 在保持已注册因子定义、候选边精确语义、精确决胜顺序和当前存储边界不变的前提下，把目前单日耗时 25 分 59 秒、每天生成 4.50 GiB 工件的正式训练流程，重构为内存有界、能够实际扩展到 728 个训练日的流式流水线。

**架构：** 保留现有 NumPy/Arrow 候选枚举器，继续将其作为唯一事实来源。先让大工件提交适配对象存储并按阶段控制持久化，再通过有界 sink 把候选边生产与消费解耦。训练阶段消费精确的“每个撤单一条”的校准充分统计工件；评分阶段消费精确的在线归约结果；只有在相关人员仍要求持久化每一条已接受候选边时，才实现规范化审计存储。只有完成这些高收益改造并重新进行性能分析后，才替换 pandas 嵌套对象列。

**技术栈：** Python 3.10+、NumPy、仅在兼容边界使用 pandas、PyArrow/Parquet、沿用 SQLite 完成现有精确校准聚合、pytest，以及仓库中已有的 cgroup 基准测试工具。

> 本文的自然语言均使用中文；文件路径、函数名、命令行参数、schema 名称、模式枚举值及可直接复制执行的命令保持代码原样。

---

## 0. 制定本计划的原因

### 0.1 冻结的基准证据

使用下列运行作为性能基线。后续结果不得与没有记录的临时运行进行比较。

| 项目 | 基线值 |
| --- | ---: |
| Revision | `72ff7d27d0878f8259937241e430bf202e717084` |
| Baseline revision | `0f96bd77649760e0342e39482f830a0b57d08179` |
| 日期 | `2020-01-02` |
| 墙钟时间 | `25m 59.0s` |
| 计算时间 | `16m 55.8s` |
| 提取时间 | `6m 21.0s` |
| cgroup 内存峰值 | `21.40 GiB` |
| 平均使用核心数 | 固定配额 16 核中的 `2.11` 核 |
| 输出 | `4.50 GiB`、`8,790` 个文件 |
| 已接受候选边行数 | `660,181,415` |
| 原始 / 完成重叠检查 / 已接受 | `1,531,997,551 / 678,339,937 / 660,181,415` |
| 最大股票 | `000725`，`21,351,615` 行，Arrow 字节数 `2.49 GiB` |
| 728 日朴素投影 | `13d 03h 15m`、`3.20 TiB`、约 `6.4M` 个文件 |

该基准没有运行完成校准的评分器：`computed=0`、`pending_calibration=124,374`、`skipped=140,544`。因此，它测量的是共享工件构建，而不是最终完整流水线。不得把 728 日的算术投影描述为完整流水线预测。

### 0.2 定量诊断

三个占比最高的写入阶段如下：

| 阶段 | Worker-seconds | 占 `worker_total` 比例 |
| --- | ---: | ---: |
| `placebo_write` | `5,306.629` | `32.8%` |
| `pair_parquet_write` | `3,957.178` | `24.5%` |
| `pair_finalize_write` | `1,328.828` | `8.2%` |
| **合计** | **`10,592.635`** | **`65.5%`** |

这与很低的平均核心使用量相符。当前系统的大部分 worker 时间用于序列化、压缩、等待挂载存储以及工件最终提交，而不是向量运算。

当前候选边路径可能执行两次大文件 rename：

1. `build_pair_candidate_store()` 写入临时 Parquet 文件，然后调用 `temporary.replace(target)`。
2. `write_pair_candidates()` 可能再次调用 `frame.path.replace(target)`。

在对象存储支持的挂载文件系统中，rename 可能退化为“复制后删除”。cgroup 报告的读写字节数为零，不能否定这一点；基准摘要已经说明，FUSE/s3fs 流量可能不会出现在这些计数器中。

评分路径还存在一个潜在内存问题。`_iter_scored_pair_edges()` 会深拷贝所有已评分批次，将其加入列表，然后把整个 tuple 存入 `ScoringWorkspace`。这使得每个唯一评分签名的内存占用都与全部候选边行数成正比。当前单日运行没有暴露这个问题，因为没有运行完成校准的评分器。

### 0.3 哪些措施应当优先，哪些不应当优先

优先执行：

- 消除大文件 rename/copy 最终提交；
- 不持久化阶段契约规定为临时的工件；
- 停止缓存全部已评分候选边批次；
- 在候选边批次仍驻留内存时计算校准充分统计行；
- 在线归约已评分候选边，不再写入并重新读取全部候选边；
- 只有仍然强制要求持久化全部已接受边时，才对重复边事实做规范化存储；
- 重新进行性能分析后，只替换已证实的 pandas/对象列热点。

不应优先执行：

- 在没有证据的情况下，把 worker 数量提高到 16 核配额以上；
- 全面替换所有 pandas 代码；
- 仅根据单文件微基准调整 Parquet codec；
- 增加第二次原始 L2 查询；
- 持久化原始 L2 或未经批准的源数据；
- 修改时间窗口、过滤条件、决胜顺序、已注册公式、抽样策略或分位数定义；
- 在前置单日闸门尚未通过时启动四日或全范围任务。

### 0.4 不可妥协的正确性契约

除非某个明确的相关人员决策闸门另有规定，每项任务都必须保持以下不变量：

1. 每个股票交易日最多执行一次原始 L2 提取。
2. 原始 L2 永远不得写入输出根目录或临时根目录。
3. 候选边接受规则、顺序、schema 兼容性和审计计数保持不变。
4. 结构性局部最优决胜顺序保持为：`abs_delta_t_seconds`、`abs_delta_event_count`、`replacement_submit_seq`、`replacement_order_id`。
5. 校准保持精确；本计划不引入抽样或近似分位数。
6. 已注册评分器数值和证据标识应尽可能逐位相等；无法逐位相等时，必须满足仓库现有数值容差。
7. 同时物化的交易日峰值不得超过配置上限。
8. 失败的 generation 永远不能作为已提交工件被读取。
9. 整个迁移期间必须继续支持读取旧版 `pair_candidates_v1` 和 `pair_candidates_v2`。

---

## 1. 目标数据流

```text
单次原始 L2 提取
          |
          v
类型化生命周期 / 预状态 / 候选窗口输入
          |
          v
已接受 PairCandidate RecordBatch 生产器
          |
          +--> 审计 + 精确候选哈希
          |
          +--> 训练：精确的每撤单校准充分统计归约器
          |
          +--> 评分：精确的局部最优 / 有界分组 / burst 归约器
          |
          +--> 可选审计：规范化全量边写入器
          |
          v
小型不可变 generation + 小型提交 manifest
```

生产器负责枚举和接受判定。消费者可以观察已接受批次，但不得重新实现候选规则。所有 sink 每次只能消费一个有界批次。

---

## 2. 性能与发布闸门

### 闸门 P0：监控开销

在确定性合成 fixture 上：

```text
开启 telemetry 的墙钟时间 / 关闭 telemetry 的墙钟时间 <= 1.02
```

如果失败，必须先修复 telemetry，再进行其他测量。

### 闸门 P1：不改变语义的存储修复

使用相同 universe/config/revision 输入运行 `2020-01-02`，必须满足：

```text
全部 validation PASS
pair/placebo 逻辑 fingerprint 不变
pair_parquet_write + pair_finalize_write + placebo_write 合计 worker-seconds 至少下降 40%
单日墙钟时间 <= 20 分钟，或者至少下降 25%
输出字节数 <= 基线
内存峰值 <= 24 GiB
```

如果写入时间没有下降，使用新增的子阶段 telemetry 区分序列化、压缩、close/footer、挂载存储上传和最终提交。不得直接转向大范围计算重写。

### 闸门 P2：精确训练充分统计工件

shadow 模式必须在合成案例、`000725`、`300803`、一只中位耗时股票以及完整日期 `2020-01-02` 上证明：

```text
训练行数相等
丢弃行数相等
候选哈希相等
每个撤单选中的 replacement 相等
校准分位数和冻结参数相等
```

只有获得相关人员批准后，`sufficient` 才能替代 `full` 成为训练默认值。

### 闸门 P3：精确在线评分

对于 `PLAN/factor_preregister.yaml` 中每个已注册 specification，以及其中出现的所有 sequence 模式，必须满足：

```text
因子状态相等
因子数值在现有容差内相等
证据行标识与顺序相等
matching/chain/cluster 输出相等
内存峰值不随已接受边数量增长
```

### 闸门 P4：端到端扩展

只能按以下顺序推进：

1. 合成测试套件；
2. `000725`、`300803`、`002503`、`300773`，再加一只中位耗时股票；
3. `2020-01-02` 单日；
4. 四个可比交易日；
5. 20 日 pilot；
6. 完整训练区间。

启动全范围任务前的主要通过/停止目标：

```text
单日训练墙钟时间 <= 15 分钟
四日任务无 validation 失败或 resume 漂移
728 日持久化输出投影 <= 400 GiB
投影文件数量在运维上可管理
内存峰值 <= 24 GiB，swap 为零，cgroup OOM 为零
```

`<=15 分钟` 是闸门，不是承诺。基线中的提取阶段本身就用了 6 分 21 秒。

---

## 3. 逐任务实施步骤

### 任务 1：冻结基线契约并增加基准对比测试

**涉及文件：**

- 新建：`因子/algobench/tests/fixtures/formal_perf_baseline_20200102.json`
- 修改：`scripts/single_day_benchmark.py`
- 修改：`因子/algobench/tests/test_single_day_benchmark.py`
- 仅参考：`PLAN/单日真实性能测量_服务器执行说明.md`

**步骤 1：编写失败测试**

增加一个测试，加载基线 fixture，并检查必需的标识字段和阶段名称。fixture 只能包含派生指标、哈希、计数和移除了机器特定前缀的路径；不得包含原始事件。

fixture 必须包含以下键：

```json
{
  "schema_version": "formal_perf_baseline_v1",
  "revision": "72ff7d27d0878f8259937241e430bf202e717084",
  "date": "2020-01-02",
  "universe_hash": "c8349a5b6128a9c86022e1ed60e7dc78cd3f936859638081313ae4588496ccaf",
  "config_hash": "aa1a4c0340eb5cb8b6ca2365766b581993f2adcea43ca418e79f9d5c62936fa0",
  "wall_seconds": 1559.0,
  "peak_memory_gib": 21.40,
  "average_cores": 2.1110882015348214,
  "output_gib": 4.504,
  "accepted_pair_rows": 660181415,
  "phase_worker_seconds": {
    "pair_parquet_write": 3957.178,
    "pair_finalize_write": 1328.828,
    "placebo_write": 5306.629,
    "worker_total": 16174.445
  }
}
```

在基准脚本中增加纯函数：

```python
def compare_to_baseline(
    current: Mapping[str, object],
    baseline: Mapping[str, object],
) -> dict[str, object]:
    """返回绝对值、差值和比率，不修改任何输入。"""
```

此时函数尚不存在，测试必须失败。

**步骤 2：运行聚焦测试**

```bash
python -m pytest 因子/algobench/tests/test_single_day_benchmark.py -q
```

预期：因无法导入或找不到 `compare_to_baseline` 属性而 FAIL。

**步骤 3：实现最小对比函数**

规则：

- 除数为零时返回 `null` 比率并附带原因；
- 按阶段名称比较阶段总量，不得依赖表格顺序；
- 输出基线 revision 和当前 revision；
- 不得自动把性能回退转换成正确性失败；
- 将闸门结果作为独立布尔值输出。

**步骤 4：运行测试并提交**

```bash
python -m pytest 因子/algobench/tests/test_single_day_benchmark.py -q
git add scripts/single_day_benchmark.py \
  因子/algobench/tests/test_single_day_benchmark.py \
  因子/algobench/tests/fixtures/formal_perf_baseline_20200102.json
git commit -m "test: 冻结正式性能基线"
```

预期：聚焦测试 PASS。

---

### 任务 2：把工件写入 telemetry 拆分为可操作的子阶段

**涉及文件：**

- 修改：`因子/algobench/src/algobench/formal_pairing.py`
- 修改：`因子/algobench/src/algobench/formal_placebo.py`
- 修改：`因子/algobench/src/algobench/formal_panel.py`
- 修改：`scripts/single_day_benchmark.py`
- 测试：`因子/algobench/tests/test_formal_pairing_columnar.py`
- 测试：`因子/algobench/tests/test_formal_placebo.py`
- 测试：`因子/algobench/tests/test_formal_panel_runner.py`
- 测试：`因子/algobench/tests/test_single_day_benchmark.py`

**步骤 1：编写失败的计时结构测试**

要求报告以下非负子阶段：

```text
pair_writer_open
pair_batch_encode
pair_batch_write
pair_writer_close
pair_internal_finalize
pair_external_finalize
placebo_anchor_encode
placebo_anchor_write
placebo_order_encode
placebo_order_write
placebo_manifest_write
placebo_data_finalize
```

同时增加日级编排阶段，使此前未归因的时间可见：

```text
day_preflight
day_universe_prepare
day_result_validation
day_manifest_finalize
day_cleanup
```

**步骤 2：运行聚焦测试并确认失败**

```bash
python -m pytest \
  因子/algobench/tests/test_formal_pairing_columnar.py \
  因子/algobench/tests/test_formal_placebo.py \
  因子/algobench/tests/test_formal_panel_runner.py \
  因子/algobench/tests/test_single_day_benchmark.py -q
```

**步骤 3：增加不会额外遍历数据的 telemetry**

使用 `time.perf_counter()`。不得仅为了计时而进行哈希、扫描、复制或重新读取 frame。应扩展现有 telemetry dataclass/mapping，不得创建第二套不兼容的报告通道。

为 `write_placebo_sufficient` 增加可选 sink，不改变现有返回类型：

```python
def write_placebo_sufficient(
    artifact: PlaceboSufficientArtifact,
    root: str | Path,
    *,
    telemetry: MutableMapping[str, float] | None = None,
) -> tuple[Path, Path, Path]:
    ...
```

将 `ParquetWriter.close()` 与批次写入分开计时。将当前每次 `replace`/`os.replace` 分开计时。使用现有汇总机制报告 sum、mean、p50、p90、p95 和 max。

**步骤 4：证明 telemetry 开销符合要求**

增加确定性合成基准测试，分别开启和关闭 telemetry。CI 中测试规模必须足够小；正式服务器闸门负责在代表性股票上执行 2% 上限。

**步骤 5：运行测试并提交**

```bash
python -m pytest \
  因子/algobench/tests/test_formal_pairing_columnar.py \
  因子/algobench/tests/test_formal_placebo.py \
  因子/algobench/tests/test_formal_panel_runner.py \
  因子/algobench/tests/test_single_day_benchmark.py -q
git add 因子/algobench/src/algobench/formal_pairing.py \
  因子/algobench/src/algobench/formal_placebo.py \
  因子/algobench/src/algobench/formal_panel.py \
  scripts/single_day_benchmark.py \
  因子/algobench/tests
git commit -m "perf: 暴露正式工件写入子阶段"
```

**记录并测量闸门 P0。** 若当前环境无法完成正式服务器测量，记录为待验证并继续实现保持安全默认值的后续任务。

---

### 任务 3：增加可复现的派生工件写入基准

**涉及文件：**

- 新建：`scripts/benchmark_formal_artifact_writes.py`
- 新建：`因子/algobench/tests/test_benchmark_formal_artifact_writes.py`
- 修改：`PLAN/RUNBOOK_服务器执行顺序.md`

**步骤 1：编写失败的 CLI 契约测试**

脚本必须接受：

```text
--pair-store PATH
--placebo-root PATH
--destination-root PATH
--codec zstd|snappy|lz4
--zstd-level INTEGER
--writer-concurrency INTEGER
--repeat INTEGER
--result-json PATH
```

当输入不是已识别的派生工件时，脚本必须拒绝运行。脚本不得接受原始 L2 路径，也不得查询数据库。

**步骤 2：实现有界重放**

- 通过 `PairCandidateStore.iter_batches()` 读取候选边；
- 保持批次和 row-group 上限；
- 每次重复使用新的唯一目标目录；
- 测量编码、压缩/写入、close/footer、最终提交、回读、字节数和 CPU 时间；
- 验证行数、schema、逻辑 fingerprint 和 metadata；
- 在可获得时记录文件系统类型和挂载信息；
- 不得硬编码凭据或 endpoint；
- 不改变 codec 默认值。

JSON schema 为 `formal_artifact_write_benchmark_v1`。既要包含中位数，也要包含每次原始重复结果，以便观察挂载存储的噪声。

**步骤 3：在服务器 runbook 中增加命令**

示例：

```bash
python scripts/benchmark_formal_artifact_writes.py \
  --pair-store "$PAIR_STORE" \
  --placebo-root "$PLACEBO_ROOT" \
  --destination-root "$DERIVED_SCRATCH/write-bench" \
  --codec zstd \
  --zstd-level 3 \
  --writer-concurrency 1 \
  --repeat 3 \
  --result-json "$DERIVED_SCRATCH/write-bench-zstd3.json"
```

对 codec 以及写入并发度 `1、2、4、8` 运行矩阵。只有满足以下全部条件时，才能修改生产默认值：端到端墙钟时间至少改善 5%，或者受影响写入阶段至少改善 20%；输出不超过基线的 1.5 倍；回读性能下降不超过 20%。

**步骤 4：测试并提交**

```bash
python -m pytest 因子/algobench/tests/test_benchmark_formal_artifact_writes.py -q
git add scripts/benchmark_formal_artifact_writes.py \
  因子/algobench/tests/test_benchmark_formal_artifact_writes.py \
  PLAN/RUNBOOK_服务器执行顺序.md
git commit -m "perf: 增加派生工件写入基准"
```

---

### 任务 4：引入不可变 generation 和小型提交 manifest

**涉及文件：**

- 新建：`因子/algobench/src/algobench/formal_artifact_commit.py`
- 新建：`因子/algobench/tests/test_formal_artifact_commit.py`
- 修改：`因子/algobench/src/algobench/paths.py`

**步骤 1：编写失败、可见性与旧版读取测试**

在本地临时文件系统上测试以下情况：

1. 已写入 component 但没有 manifest 时，该 generation 不可见；
2. manifest 完成后，恰好一个 generation 可见；
3. manifest 提交前失败时，之前已提交的 generation 仍然可见；
4. manifest 中的 component 路径必须是相对路径，且不得逃逸 artifact root；
5. manifest schema/version 不匹配时必须采取 fail-closed；
6. 旧版直接 Parquet 路径仍然能够解析；
7. 提交 generation 时不得 rename 大型 component；
8. 重复 resume 必须解析到同一个已提交 generation；
9. orphan 列举操作不得删除任何内容。

**步骤 2：定义最小 API**

实现以下公共接口：

```python
@dataclass(frozen=True)
class ArtifactComponent:
    name: str
    relative_path: str
    row_count: int
    byte_size: int
    logical_fingerprint: str | None = None


@dataclass
class ArtifactGeneration:
    artifact_root: Path
    generation_id: str
    generation_root: Path

    def component_path(self, name: str) -> Path: ...
    def commit(
        self,
        *,
        artifact_schema_version: str,
        components: Sequence[ArtifactComponent],
        metadata: Mapping[str, object],
    ) -> Path: ...


def begin_artifact_generation(root: str | Path) -> ArtifactGeneration: ...


def resolve_artifact_components(
    root: str | Path,
    *,
    expected_artifact_schema: str | None = None,
    legacy_components: Mapping[str, str] | None = None,
) -> Mapping[str, Path]: ...


def list_uncommitted_generations(root: str | Path) -> tuple[Path, ...]: ...
```

目录布局：

```text
artifact-root/
  manifest.json
  generations/
    <uuid>/
      <不可变 components>
```

Manifest schema：

```json
{
  "commit_schema_version": "formal_artifact_commit_v1",
  "artifact_schema_version": "...",
  "generation_id": "...",
  "components": [...],
  "metadata": {...}
}
```

**步骤 3：实现提交语义**

- 直接把 component 写入唯一 generation 路径；
- 发布 manifest 前关闭并验证每个 component；
- canonical key 只发布小型 manifest；
- 不得为了计算 checksum 而重新读取数 GiB 的 component；应在已有流中累积逻辑 fingerprint；
- 未提交 generation 可由未来独立的保留期操作清理，不得在失败任务中内联清理；
- 不得声称挂载对象存储具备 POSIX rename 原子性；
- 本任务不得增加删除命令。

**步骤 4：测试并提交**

```bash
python -m pytest 因子/algobench/tests/test_formal_artifact_commit.py -q
git add 因子/algobench/src/algobench/formal_artifact_commit.py \
  因子/algobench/src/algobench/paths.py \
  因子/algobench/tests/test_formal_artifact_commit.py
git commit -m "feat: 增加不可变正式工件提交"
```

---

### 任务 5：迁移候选边写入，消除大文件 rename

**涉及文件：**

- 修改：`因子/algobench/src/algobench/formal_pairing.py`
- 修改：`因子/algobench/src/algobench/formal_panel.py`
- 修改：`因子/algobench/src/algobench/paths.py`
- 测试：`因子/algobench/tests/test_formal_pairing.py`
- 测试：`因子/algobench/tests/test_formal_pairing_columnar.py`
- 测试：`因子/algobench/tests/test_pair_candidate_schema_migration.py`
- 测试：`因子/algobench/tests/test_formal_panel_runner.py`

**步骤 1：编写失败的 generation 路径测试**

要求：

- 生成的候选边 store 只有在 manifest 提交后才能读取；
- 大型 component 不得调用 `Path.replace()` 或 `os.replace()`；
- writer 失败时保留之前已提交的 generation；
- v1/v2 旧版直接文件仍然可读；
- manifest 提交前必须完成验证；
- `PairCandidateStore.close()` 不得删除已提交数据；
- 只有在显式请求时，才删除未提交且由当前对象拥有的 staging。

**步骤 2：显式表示构建目标**

不得增加 `skip_atomic=True` 之类含义松散的布尔参数。使用类型化目标：

```python
@dataclass(frozen=True)
class PairCandidateBuildTarget:
    path: Path
    is_uncommitted_unique_component: bool
```

当 `is_uncommitted_unique_component` 为 true 时，`ParquetWriter` 直接写入唯一 generation component，`close()` 即为最后一个数据操作。为 false 时，兼容调用方和测试继续使用原有本地文件原子行为。

**步骤 3：更新正式 consumer**

调用 `engine.run_stock_day()` 前：

1. 开始一个候选边 artifact generation；
2. 把唯一 component 路径传给 engine；
3. 验证返回 store 的 schema、行数、metadata 和 fingerprint；
4. 提交小型 manifest；
5. 把 manifest/root 加入 `artifact_paths`，不得加入临时路径。

`write_pair_candidates()` 改为兼容 façade。对于 generation 支持的 v2 store，它只提交 metadata，绝不移动 component；对于旧版直接调用方，它保留原有行为。

**步骤 4：测试输出完全兼容**

逐批比较旧版和新版 reader 的：

- 列名和 dtype；
- 行顺序；
- 行数；
- 审计 metadata；
- replacement-order ID 收集结果；
- 稳定逻辑 fingerprint。

**步骤 5：运行测试并提交**

```bash
python -m pytest \
  因子/algobench/tests/test_formal_pairing.py \
  因子/algobench/tests/test_formal_pairing_columnar.py \
  因子/algobench/tests/test_pair_candidate_schema_migration.py \
  因子/algobench/tests/test_formal_panel_runner.py -q
git add 因子/algobench/src/algobench/formal_pairing.py \
  因子/algobench/src/algobench/formal_panel.py \
  因子/algobench/src/algobench/paths.py \
  因子/algobench/tests
git commit -m "perf: 无大文件 rename 提交候选边 store"
```

---

### 任务 6：迁移 placebo 写入并消除重复 pandas 序列化

**涉及文件：**

- 修改：`因子/algobench/src/algobench/formal_placebo.py`
- 修改：`因子/algobench/src/algobench/formal_panel.py`
- 测试：`因子/algobench/tests/test_formal_placebo.py`
- 测试：`因子/algobench/tests/test_formal_panel_runner.py`

**步骤 1：编写失败的 generation 测试**

要求 anchors 和 orders 写入同一个未提交 generation，验证完成后再通过一个 manifest 使其可见。anchors 已完成但 orders 尚未完成时发生失败，必须让之前的 generation 继续可见。

**步骤 2：在写入边界显式使用 Arrow**

每个现有 frame 只转换一次：

```python
table = pa.Table.from_pandas(frame, preserve_index=False)
pq.write_table(
    table,
    generation.component_path(component_name),
    compression=selected_codec,
    row_group_size=configured_row_group_rows,
)
```

对于 generation component，不得再执行 `DataFrame.to_parquet(temp)` 后接 `os.replace(temp, final)`。保持当前 schema、稳定 identity 和行顺序。

**步骤 3：只提交一个 manifest**

现有 placebo 工件 manifest 字段移到通用提交 manifest 的 `metadata` 字段下。reader 必须同时支持新的已提交 generation，以及旧版 `anchors.parquet` / `orders.parquet` / `manifest.json` 布局。

**步骤 4：测试并提交**

```bash
python -m pytest \
  因子/algobench/tests/test_formal_placebo.py \
  因子/algobench/tests/test_formal_panel_runner.py -q
git add 因子/algobench/src/algobench/formal_placebo.py \
  因子/algobench/src/algobench/formal_panel.py \
  因子/algobench/tests/test_formal_placebo.py \
  因子/algobench/tests/test_formal_panel_runner.py
git commit -m "perf: 按 generation 提交 placebo 工件"
```

**记录并运行闸门 P1。** 正确性存在任何差异时先修复或回滚；若仅缺少正式服务器性能证据，保持安全默认值并继续后续实现。

---

### 任务 7：强制按阶段持久化并清理由当前对象拥有的 staging

**涉及文件：**

- 修改：`因子/algobench/src/algobench/formal_panel.py`
- 修改：`因子/algobench/src/algobench/formal_artifact_graph.py`
- 测试：`因子/algobench/tests/test_formal_panel_runner.py`
- 测试：`因子/algobench/tests/test_formal_engine.py`
- 测试：`因子/algobench/tests/test_run_formal_panel.py`

**步骤 1：编写失败的阶段矩阵测试**

预期持久化工件：

| 阶段 | 候选边 | Placebo |
| --- | --- | --- |
| `train` | 是，直到闸门 P2 批准的模式发生改变 | 是 |
| `score` | 否 | 否 |
| `all` | 是 | 是 |

同时测试有数据和 `skipped_no_data` 股票交易日。对于 `score`，断言股票交易日结果生成后不会残留候选边/placebo manifest 或 generation。

**步骤 2：使用 artifact graph 契约**

在 `FormalPanelConsumer.__call__()` 中计算：

```python
durable = persisted_artifacts(self.phase)
```

只提交 `durable` 中的工件。某个工件可能仍因评分器依赖而被构建；依赖构建和持久化是两个不同概念。

对于不持久化的候选边 store，调用：

```python
result.pair_candidates.close(remove_owned_staging=True)
```

对于已提交 store，close 时不得删除已提交 component。

**步骤 3：覆盖 resume 行为**

- resume 只能把有效的已提交 manifest 识别为完成；
- orphan generation 不得算作已完成工作；
- score-only resume 不得依赖未提交候选边路径；
- 空股票交易日遵循相同阶段规则。

**步骤 4：测试并提交**

```bash
python -m pytest \
  因子/algobench/tests/test_formal_panel_runner.py \
  因子/algobench/tests/test_formal_engine.py \
  因子/algobench/tests/test_run_formal_panel.py -q
git add 因子/algobench/src/algobench/formal_panel.py \
  因子/algobench/src/algobench/formal_artifact_graph.py \
  因子/algobench/tests
git commit -m "fix: 按阶段契约持久化正式工件"
```

---

### 任务 8：移除无界的已评分批次缓存

**涉及文件：**

- 修改：`因子/algobench/src/algobench/formal_scorers.py`
- 修改：`因子/algobench/src/algobench/formal_scoring_workspace.py`
- 测试：`因子/algobench/tests/test_formal_scoring_workspace.py`
- 测试：`因子/algobench/tests/test_formal_scorers.py`
- 测试：`因子/algobench/tests/test_formal_layer2_scorers.py`

**步骤 1：编写失败的有界内存测试**

构建一个至少产生三个批次的伪 `PairCandidateStore`。在 `ScoringWorkspace` 中迭代 `_iter_scored_pair_edges()`，每个批次处理后释放，并断言：

- workspace 不存储已评分批次的 tuple/list；
- `pair_score_cache` 保留字节数不随输入批次数增长；
- 最终 matching cache 只包含已归约的局部最优 frame；
- 输出与当前 reference 相等。

增加 workspace 诊断接口：

```python
def retained_bytes_by_cache(self) -> Mapping[str, int]: ...
```

该诊断可以根据现有对象 metadata 估算 pandas/Arrow 内存，但不得深拷贝缓存值。

**步骤 2：删除全批次存储**

删除 `frames` 累积，以及最终的 `workspace.store("pair_score", ..., tuple(frames))`。保留阶段计时。只有完成归约后，才允许通过现有 `matching`、`chain`、`cluster`、`aggregation` 或最终输出 cache 复用结果。

**步骤 3：检查特殊评分器的重复扫描**

统计候选边 store 的批次迭代次数。记录任何扫描超过一次的评分器。不得为了隐藏重复扫描而重新引入全量 cache；任务 11 将融合这些归约器。

**步骤 4：测试并提交**

```bash
python -m pytest \
  因子/algobench/tests/test_formal_scoring_workspace.py \
  因子/algobench/tests/test_formal_scorers.py \
  因子/algobench/tests/test_formal_layer2_scorers.py -q
git add 因子/algobench/src/algobench/formal_scorers.py \
  因子/algobench/src/algobench/formal_scoring_workspace.py \
  因子/algobench/tests
git commit -m "fix: 限制正式候选边评分 cache 内存"
```

---

### 任务 9：把已接受批次生产与存储消费者解耦

**涉及文件：**

- 新建：`因子/algobench/src/algobench/formal_pair_stream.py`
- 修改：`因子/algobench/src/algobench/formal_pairing.py`
- 修改：`因子/algobench/src/algobench/formal_engine.py`
- 测试：`因子/algobench/tests/test_formal_pair_stream.py`
- 测试：`因子/algobench/tests/test_formal_pairing_columnar.py`
- 测试：`因子/algobench/tests/test_formal_engine.py`

**步骤 1：编写 sink 契约测试**

定义 protocol：

```python
class PairCandidateSink(Protocol):
    def begin(self, *, schema: pa.Schema, metadata: Mapping[str, object]) -> None: ...
    def consume(self, batch: pa.RecordBatch) -> None: ...
    def finish(self, *, stats: PairCandidateBuildStats) -> object: ...
    def abort(self, exc: BaseException) -> None: ...
```

测试必须证明：

- 所有 sink 以相同顺序看到相同的已接受批次；
- 任一 sink 收到的行数都不超过 `max_pairs_per_batch`；
- 一个 sink 不得修改另一个 sink 观察到的批次；
- 任一 sink 失败时，所有已启动 sink 都会 abort，且不发布任何结果；
- 零行交易日仍能正确完成所有 sink；
- 枚举和 overlap 审计计数与当前 builder 完全相同。

**步骤 2：机械地抽取生产器循环**

只把批次分发逻辑从 `build_pair_candidate_store()` 中移出。以下函数和规则继续作为唯一事实来源：

- 候选窗口枚举；
- basic/segment 过滤；
- overlap lookup；
- Arrow 编码；
- 输出 anchor ID 分配；
- 审计计数。

第一个生产 sink 是 `ParquetPairCandidateSink`，它必须在逻辑层面精确复现当前 v2 文件。

**步骤 3：保留兼容 wrapper**

`build_pair_candidate_store()` 继续作为公共接口，并构造包含一个 Parquet sink 的生产器。本次提交不得改变现有调用方行为。

**步骤 4：比较 reference 输出**

运行合成 fixture 和现有 reference 实现。比较行、顺序、metadata 和审计 funnel。

**步骤 5：测试并提交**

```bash
python -m pytest \
  因子/algobench/tests/test_formal_pair_stream.py \
  因子/algobench/tests/test_formal_pairing.py \
  因子/algobench/tests/test_formal_pairing_columnar.py \
  因子/algobench/tests/test_formal_engine.py -q
git add 因子/algobench/src/algobench/formal_pair_stream.py \
  因子/algobench/src/algobench/formal_pairing.py \
  因子/algobench/src/algobench/formal_engine.py \
  因子/algobench/tests
git commit -m "refactor: 暴露有界候选边数据流"
```

---

### 任务 10：在候选边数据流中构建精确校准充分统计行

**涉及文件：**

- 新建：`因子/algobench/src/algobench/formal_calibration_sufficient.py`
- 新建：`因子/algobench/tests/test_formal_calibration_sufficient.py`
- 修改：`scripts/calibrate_kernel_scales.py`
- 修改：`因子/algobench/tests/test_calibrate_kernel_scales.py`
- 修改：`因子/algobench/src/algobench/formal_pair_stream.py`

**步骤 1：抽取唯一共享的精确选择定义**

将以下逻辑从 `scripts/calibrate_kernel_scales.py` 移到新模块，行为不得改变：

- 必需列和禁止列验证；
- 训练区间过滤；
- 正数量过滤；
- 候选哈希更新顺序；
- 结构性局部最优排序键；
- 跨批次局部最优合并；
- 实际校准列投影。

旧版全量 store reader 和新版流式 sink 必须调用同一组函数。不得维护两套独立的决胜规则实现。

**步骤 2：编写失败的等价性测试**

覆盖：

- 同一撤单分布在多个批次中；
- 时间距离相同时由事件距离决胜；
- 时间和事件距离均相同时，依次由 replacement submit sequence 和 order ID 决胜；
- 零、负数和缺失数量过滤；
- 固定训练区间内外日期；
- 空批次；
- 禁止的 label/return/target/IC 列；
- v1 和 v2 兼容输入；
- 任意批次边界下候选哈希一致。

全量 store 路径与流式 sink 必须生成相同的选择行、计数和哈希。

**步骤 3：实现有界精确 sink**

```python
@dataclass(frozen=True)
class CalibrationSufficientResult:
    rows: pa.Table
    candidate_hash: str
    training_rows_before_qty: int
    training_rows_after_qty: int
    dropped_nontraining_rows: int


class CalibrationSufficientSink(PairCandidateSink):
    ...
```

在一个股票交易日内，每个 `(date, code, cancel_order_id, cancel_seq)` 最多保留一条当前最优记录。在合适位置使用整数/NumPy key array。不得保留全部已接受候选边。按数据流顺序，用每一条符合条件的已接受行更新精确哈希。

**步骤 4：持久化带版本的充分统计工件**

使用 generation commit 层。Schema version：`calibration_pair_sufficient_v1`。Component：

```text
local_best.parquet
```

Manifest metadata 必须包含候选哈希、源 pair schema version、计数、日期、代码、决胜规则 version 和训练区间 version。

**步骤 5：增加显式训练工件模式**

暴露：

```text
--train-artifact-mode full|shadow|sufficient
```

初始默认值：`full`。

- `full`：当前全量候选边 store 加当前 placebo 输出；
- `shadow`：同时写入全量 store 和充分统计工件，然后比较两者；
- `sufficient`：写入充分统计工件，以及下游确实需要的其他工件。

模式、schema 和批准状态必须写入 run manifest/config hash。不同模式之间 resume 时必须 fail-closed。

**步骤 6：让校准脚本读取充分统计工件**

`scripts/calibrate_kernel_scales.py` 接受旧版/全量候选边 store 或 `calibration_pair_sufficient_v1`。继续使用当前精确 SQLite 聚合/分位数行为。脚本不得根据局部最优行推断缺失的全量候选哈希。

**步骤 7：测试并提交**

```bash
python -m pytest \
  因子/algobench/tests/test_formal_calibration_sufficient.py \
  因子/algobench/tests/test_calibrate_kernel_scales.py \
  因子/algobench/tests/test_formal_pair_stream.py -q
git add 因子/algobench/src/algobench/formal_calibration_sufficient.py \
  因子/algobench/src/algobench/formal_pair_stream.py \
  scripts/calibrate_kernel_scales.py \
  因子/algobench/tests
git commit -m "feat: 流式生成精确校准充分统计行"
```

**记录并以 `shadow` 模式运行闸门 P2。** 即使校准结果精确一致，把默认值从 `full` 切换到 `sufficient` 仍会改变持久化审计工件契约，因此必须获得相关人员明确批准；在批准前继续实现后续任务但保持 `full` 默认值。

---

### 任务 11：把精确评分归约器融合进候选边生产

**涉及文件：**

- 新建：`因子/algobench/src/algobench/formal_pair_reducers.py`
- 新建：`因子/algobench/tests/test_formal_pair_reducers.py`
- 修改：`因子/algobench/src/algobench/formal_engine.py`
- 修改：`因子/algobench/src/algobench/formal_scorers.py`
- 修改：`因子/algobench/src/algobench/formal_scoring_workspace.py`
- 测试：`因子/algobench/tests/test_formal_scorers.py`
- 测试：`因子/algobench/tests/test_formal_layer2_scorers.py`
- 测试：`因子/algobench/tests/test_formal_chain_scorers.py`
- 测试：`因子/algobench/tests/test_factor_lab_formal9.py`

**步骤 1：盘点唯一归约签名**

在候选边生产前，根据 preregistered catalog 和 frozen parameters 构建纯 `PairReductionPlan`。按照现有 `pair_score_key`、matching 模式、transform identity 和特殊归约器参数对 specification 分组。在 telemetry 中输出各组数量。

多个 specification 共享一个签名时，不得为每个 specification 实例化重复归约器。

**步骤 2：先实现局部最优归约**

```python
class LocalBestPairReducer(PairCandidateSink):
    def __init__(self, signature: PairScoreSignature): ...
    def consume(self, batch: pa.RecordBatch) -> None: ...
    def finish(self, *, stats: PairCandidateBuildStats) -> pd.DataFrame: ...
```

对每个已接受批次：

1. 只派生并评分该签名需要的列；
2. 应用 sequence 过滤；
3. 在批次内归约；
4. 使用完全相同的现有决胜规则，与每个撤单的一条当前最优边合并；
5. 丢弃已评分批次。

保留状态必须与撤单 anchor 数量成正比，而不是与已接受边数量成正比。

**步骤 3：实现有界分组归约器**

把 split/merge 逻辑迁移为每组有界 heap/array，上限为当前 `group_max_orders`。保持顺序和所有阈值语义。测试跨越批次边界的分组。

**步骤 4：实现 burst 归约**

把当前 union-find 和充分统计扫描迁移为每个唯一 burst 签名一个可合并归约器。测试连接边分布在不同批次的 component，并比较最终 component ID、得分和证据顺序。

**步骤 5：与 engine 集成**

只有在 frozen parameters 和所需工件均可用后，engine 才构建 reducer sink。评分器从 `ScoringWorkspace` 请求已完成的归约工件，不得重新打开候选边 Parquet 文件。在等价性得到证明前，保留旧版 store-based 评分路径作为显式兼容模式。

暴露：

```text
--pair-scoring-mode store|shadow|stream
```

初始默认值：`store`。在 `shadow` 中比较全部归约输出。resume/config hash 必须包含该模式。

**步骤 6：证明内存有界**

生成撤单 anchor 数固定、已接受边倍数不断增加的合成输入。断言归约器保留字节数只在固定 anchor 数的一个较小常数倍范围内。使用 `ScoringWorkspace.retained_bytes_by_cache()`；不得把进程 RSS 作为唯一单元测试断言。

**步骤 7：测试并提交**

```bash
python -m pytest \
  因子/algobench/tests/test_formal_pair_reducers.py \
  因子/algobench/tests/test_formal_scorers.py \
  因子/algobench/tests/test_formal_layer2_scorers.py \
  因子/algobench/tests/test_formal_chain_scorers.py \
  因子/algobench/tests/test_factor_lab_formal9.py -q
git add 因子/algobench/src/algobench/formal_pair_reducers.py \
  因子/algobench/src/algobench/formal_engine.py \
  因子/algobench/src/algobench/formal_scorers.py \
  因子/algobench/src/algobench/formal_scoring_workspace.py \
  因子/algobench/tests
git commit -m "perf: 在线归约已评分候选边"
```

**记录并以 `shadow` 模式运行闸门 P3。** 只有通过后才能把评分默认值切换为 `stream`；在正式闸门通过前继续实现后续任务但保持 `store` 默认值。

---

### 任务 12：仅在确有需要时增加规范化全量边审计存储

**进入条件：** 只有相关人员在闸门 P2 后仍要求持久化每一条已接受边时，才执行本任务。如果获批的训练契约使用精确充分统计工件和在线评分，则跳过本任务。

**涉及文件：**

- 新建：`因子/algobench/src/algobench/formal_pairing_v3.py`
- 新建：`因子/algobench/tests/test_formal_pairing_v3.py`
- 修改：`因子/algobench/src/algobench/formal_pairing.py`
- 修改：`因子/algobench/tests/test_pair_candidate_schema_migration.py`

**步骤 1：把 `pair_candidates_v3` 定义为规范化 CSR 类 component**

每个股票交易日 generation 的 component：

```text
orders.parquet
cancels.parquet
cancel_offsets.arrow
replacement_positions.arrow
```

- `orders.parquet` 中每个 order position 只存一次 replacement-order 事实；
- `cancels.parquet` 中每个 cancel position 只存一次 cancel-anchor 事实；
- `cancel_offsets` 长度为 `cancel_count + 1`；
- `replacement_positions` 对每条已接受边保存一个整数 position；
- 只有经过边界检查后才使用 `uint32`，否则使用 `uint64`；
- 不存储六个派生列，reader 以有界批次方式派生；
- manifest 记录 component schema、计数、边界和逻辑 v2 fingerprint。

**步骤 2：编写逻辑视图等价性测试**

`PairCandidateStoreV3.iter_batches(columns=...)` 必须重构现有 v2 逻辑视图，并满足：

- 行顺序和行数相同；
- 公共边界上的值和 dtype 相同；
- metadata 和审计相同；
- 列投影不得物化未使用字段；
- 批次有界；
- calibration 和 scoring 兼容路径均接受 v1/v2/v3 reader。

**步骤 3：增加 shadow writer**

暴露 `--pair-storage-schema v2|shadow-v3|v3`，初始默认值为 `v2`。`shadow-v3` 同时写入两种格式，比较逻辑 fingerprint，并报告物理字节数和读取/派生时间。

**步骤 4：应用采纳闸门**

只有满足以下全部条件时才采纳 v3：

```text
v3 物理字节数 <= v2 的 35%
v3 的 728 日字节投影在批准的存储预算内，并至少保留 20% 余量
v3 投影文件数量可接受
v3 读取+派生墙钟时间 <= 1.20 * v2 读取墙钟时间
全部逻辑等价性检查 PASS
```

**步骤 5：测试并提交**

```bash
python -m pytest \
  因子/algobench/tests/test_formal_pairing_v3.py \
  因子/algobench/tests/test_pair_candidate_schema_migration.py \
  因子/algobench/tests/test_formal_pairing.py -q
git add 因子/algobench/src/algobench/formal_pairing_v3.py \
  因子/algobench/src/algobench/formal_pairing.py \
  因子/algobench/tests
git commit -m "feat: 增加规范化候选边审计 store"
```

---

### 任务 13：用类型化列替换已证实的嵌套对象生命周期热点

**进入条件：** 只有完成任务 5—11，并且新的性能分析表明 lifecycle/event conversion/prestate 至少占剩余计算墙钟时间的 15%，才执行本任务。

**涉及文件：**

- 新建：`因子/algobench/src/algobench/formal_lifecycle_columns.py`
- 新建：`因子/algobench/tests/test_formal_lifecycle_columns.py`
- 修改：`因子/algobench/src/algobench/formal_lifecycle.py`
- 修改：`因子/algobench/src/algobench/event_prestate.py`
- 修改：`因子/algobench/src/algobench/formal_pairing.py`
- 修改：`因子/algobench/src/algobench/formal_placebo.py`
- 测试：`因子/algobench/tests/test_formal_lifecycle.py`
- 测试：`因子/algobench/tests/test_event_prestate.py`
- 测试：`因子/algobench/tests/test_formal_placebo.py`

**步骤 1：增加类型化主要表示**

```python
@dataclass(frozen=True)
class LifecycleColumns:
    order_id: np.ndarray
    submit_ts_ns: np.ndarray
    submit_seq: np.ndarray
    side_code: np.ndarray
    price: np.ndarray
    qty: np.ndarray
    terminal_ts_ns: np.ndarray
    terminal_seq: np.ndarray
    traded_qty: np.ndarray
    cancelled_qty: np.ndarray
    trade_offsets: np.ndarray
    trade_ts_ns: np.ndarray
    trade_seq: np.ndarray
    trade_qty: np.ndarray
    cancel_offsets: np.ndarray
    cancel_ts_ns: np.ndarray
    cancel_seq: np.ndarray
    cancel_qty: np.ndarray

    def validate(self) -> None: ...
    def to_compat_frame(self) -> pd.DataFrame: ...
```

对缺失时间戳使用显式 mask/sentinel 并进行验证。必须记录并测试精确 dtype 选择。

**步骤 2：只构建一次 CSR 子事件**

停止先构建嵌套 `trade_events` / `cancel_events` Python 对象，再在 `_prepare_order_columns`、`_flatten_cancel_columns` 和 `_build_child_event_csr` 中重新遍历。生命周期构建期间只生成一次扁平数组和 offset。

**步骤 3：逐步迁移消费者**

顺序：

1. 候选边枚举器；
2. event prestate；
3. placebo builder；
4. 其余评分器；
5. 只在旧公共/测试边界生成兼容 DataFrame。

不得在热点循环内部把类型化结构转换回 pandas。

**步骤 4：证明一致性并测量**

比较生命周期 frame、terminal state、子事件顺序、prestate 输出、候选边和 placebo 充分统计工件。只有目标剩余阶段至少改善 10%，或者内存峰值显著下降且墙钟时间不回退时，才能采纳。

**步骤 5：以小粒度测试和提交**

类型化 container、pair consumer、prestate consumer 和 placebo consumer 分别提交。第一个提交示例：

```bash
python -m pytest \
  因子/algobench/tests/test_formal_lifecycle_columns.py \
  因子/algobench/tests/test_formal_lifecycle.py -q
git add 因子/algobench/src/algobench/formal_lifecycle_columns.py \
  因子/algobench/src/algobench/formal_lifecycle.py \
  因子/algobench/tests/test_formal_lifecycle_columns.py \
  因子/algobench/tests/test_formal_lifecycle.py
git commit -m "refactor: 增加类型化生命周期列"
```

---

### 任务 14：只有计算/写入达到提取下限后，才进行多日提取流水化

**进入条件：** 单日墙钟时间 `<=15 分钟`、同时物化交易日峰值仍为 `<=2`，且提取阶段至少占墙钟时间 35%。

**涉及文件：**

- 修改：`lv2_snapshot_workspace/src/snapshot/scheduler.py`
- 修改：`lv2_snapshot_workspace/tests/test_scheduler.py`
- 修改：`因子/algobench/tests/test_formal_panel_runner.py`

**步骤 1：编写确定性 scheduler 测试**

当 `extract_workers=2` 且 `materialized_day_limit=2` 时，证明：

- 最多提交/物化两个交易日的提取；
- 第 N 日计算可与第 N+1 日提取重叠；
- 结果以确定性日期顺序 yield/commit；
- 一次提取失败时，安全地取消或排空有界 pending work；
- resume 跳过已提交交易日，同时不增加物化数量；
- 继续强制执行 in-flight 批次峰值和内存 guard。

**步骤 2：维护有界预取窗口**

只按填满两个提取 worker 的需要替换当前/下一日提交模式。不得预取整个日期区间。物化交易日 semaphore 继续作为硬上限。

**步骤 3：测量四个交易日**

只有四日墙钟时间至少下降 10%、内存峰值保持在 24 GiB 以下、没有 swap、输出顺序和哈希不变时，才采纳。

**步骤 4：测试并提交**

```bash
python -m pytest \
  lv2_snapshot_workspace/tests/test_scheduler.py \
  因子/algobench/tests/test_formal_panel_runner.py -q
git add lv2_snapshot_workspace/src/snapshot/scheduler.py \
  lv2_snapshot_workspace/tests/test_scheduler.py \
  因子/algobench/tests/test_formal_panel_runner.py
git commit -m "perf: 流水化有界多日提取"
```

---

### 任务 15：完整正确性测试、服务器闸门与发布文档

**涉及文件：**

- 修改：`scripts/single_day_benchmark.py`
- 修改：`PLAN/RUNBOOK_服务器执行顺序.md`
- 修改：`PLAN/单日真实性能测量_服务器执行说明.md`
- 新建：`PLAN/formal-streaming-rollout-checklist.md`

**步骤 1：运行非 slow 测试套件**

```bash
python -m pytest \
  lv2_snapshot_workspace/tests \
  因子/algobench/tests \
  -m "not slow" -q
```

预期：PASS。记录测试数量、耗时、revision 和 config hash。

**步骤 2：运行重股票验证**

每个股票交易日只通过正式 gateway 提取一次。测试：

```text
000725
300803
002503
300773
一只接近基线 p50 worker 时间的股票
```

对于 `shadow` 模式，删除任何派生 shadow 工件前，先比较新旧输出。不得持久化原始事件。

**步骤 3：运行隔离单日基准**

使用现有 guarded benchmark。要求：

- 所有 validation PASS；
- 日期/universe/config 契约相同；
- swap 为零且 throttled seconds 为零，除非有明确说明；
- 包含写入子阶段表；
- 运行评分器时包含 cache 保留字节表；
- 包含 artifact mode 和 scoring mode；
- 包含与冻结基线的对比。

**步骤 4：运行四日和 20 日 pilot**

不得根据单日结果推断全范围就绪。必须包含日期间 universe/activity 分布、注入 worker 失败后的 resume、orphan generation 可见性检查，以及带余量的输出/存储投影。

**步骤 5：更新发布检查清单**

检查清单必须包含：

```text
[ ] 已获得训练持久化工件模式的相关人员批准
[ ] shadow 校准等价性 PASS
[ ] shadow 评分等价性 PASS
[ ] 旧版 reader 兼容性 PASS
[ ] 单日性能闸门 PASS
[ ] 四日性能/resume 闸门 PASS
[ ] 20 日存储/文件数量投影 PASS
[ ] cgroup 内存/swap guard PASS
[ ] 原始 L2 未持久化审计 PASS
[ ] 已记录回滚参数
```

回滚参数必须保留 `full`/`store`/`v2` 兼容路径，直至新路径经过约定的保留期。

**步骤 6：提交文档**

```bash
git add scripts/single_day_benchmark.py \
  PLAN/RUNBOOK_服务器执行顺序.md \
  PLAN/单日真实性能测量_服务器执行说明.md \
  PLAN/formal-streaming-rollout-checklist.md
git commit -m "docs: 增加正式流式发布闸门"
```

---

## 4. 每个阶段必须提供的基准报告

每份服务器报告必须包含以下内容。

### 标识信息

- revision 和工作树是否 dirty；
- baseline revision；
- 日期范围；
- universe hash；
- config hash；
- train artifact mode；
- pair scoring mode；
- pair storage schema；
- artifact commit schema。

### 正确性

- validation 列表和失败项；
- 已接受行数和 funnel；
- 逻辑 fingerprint；
- candidate hash；
- 每撤单选择行数；
- scorer/factor/evidence 对比摘要；
- 旧版读取对比。

### 资源

- 墙钟秒数和 CPU 秒数；
- 平均/峰值 busy core；
- 内存峰值和 swap；
- cgroup throttling/pressure；
- 挂载文件系统 metadata；
- 应用 telemetry 报告的逻辑读写字节；
- 物理输出字节数和文件数量。

### 阶段计时

- 提取；
- 事件转换；
- lifecycle/prestate；
- enumeration/overlap/encode；
- writer open/batch write/close/finalize；
- placebo component encode/write/finalize；
- calibration sufficient reduction/write；
- 按唯一签名统计的 scoring reduction；
- scheduler queue wait；
- day preflight/finalization/cleanup。

### 分布

- 每个阶段的 sum/mean/p50/p90/p95/max；
- 按总耗时、候选行数、写入时间和 cache 保留字节列出的 top-20 股票；
- 每日输出/存储投影，并明确注明算术投影与预测的区别。

---

## 5. 供实施 Codex 使用的决策表

| 完成监控后观察到的情况 | 下一步行动 |
| --- | --- |
| 大型 component 最终提交占主导 | 执行任务 4—6 |
| 压缩占主导且 CPU core 繁忙 | 运行任务 3 的矩阵；只有通过闸门才修改 codec |
| 挂载存储写入阻塞且 CPU core 空闲 | 测试有界写入并发；只保留端到端获胜配置 |
| `score` 阶段仍写入候选边/placebo | 任务 7 属于正确性修复，不是可选调优 |
| 评分器内存随候选边行数增长 | 在任何完成校准的完整单日运行前执行任务 8 |
| 训练输出仍由全量候选边主导 | 执行任务 10 shadow 模式和相关人员闸门 P2 |
| 评分对每个签名都重新读取候选边 | 执行任务 11 在线归约器 |
| 强制要求全量已接受边审计 | 执行任务 12 规范化 store |
| lifecycle/prestate 达到剩余墙钟时间的 15% | 执行任务 13 类型化列 |
| 提取达到墙钟时间的 35% | 执行任务 14 有界多日流水化 |
| 某项任务未达到采纳阈值 | 恢复其默认值，保留证据并重新分析；不得叠加推测性改动 |

---

## 6. 谨慎表述的预期影响

当前三个写入阶段占 worker 累计时间的 65.5%。如果完全消除这三部分，将剩余约 5,582 worker-seconds；但这只是算术下限：没有计入提取、编排、剩余序列化、文件系统波动和完成校准后的评分。

最大的结构性收益预计来自改变持久化训练数据的单位：在完成 shadow 等价验证并获批后，从“每一条已接受候选边”改为“精确校准充分统计行，加哈希和计数”。评分阶段的下一项主要收益预计来自候选批次仍驻留内存时立即归约，只保留与撤单 anchor 数量成正比或组大小有界的结果。

在相同 guarded 单日基准、四日 pilot 和所有正确性闸门全部通过前，不得宣传加速倍数。实际成功标准不是微基准倍数，而是完整训练区间投影在时间、存储、内存、文件数量和 resume 约束上均具备余量。

---

## 7. 最终实施顺序

严格按以下顺序执行：

1. 任务 1：基线对比。
2. 任务 2：写入子阶段 telemetry 和闸门 P0。
3. 任务 3：写入基准。
4. 任务 4—6：不可变 generation 提交和闸门 P1。
5. 任务 7：按阶段持久化。
6. 任务 8：评分器 cache 内存修复。
7. 任务 9：生产器/sink 重构。
8. 任务 10：精确校准充分统计 shadow 和闸门 P2。
9. 任务 11：精确评分归约器 shadow 和闸门 P3。
10. 只有仍强制要求全量边持久化时，才执行任务 12。
11. 只有新的性能分析满足进入条件时，才执行任务 13。
12. 只有提取阶段满足进入条件时，才执行任务 14。
13. 任务 15：完整验证和发布。

在每个暂停闸门处，将基准 JSON、摘要 Markdown、revision、config hash 和完整命令行附到实施任务中。如果证据未通过，必须先修复或回滚该阶段，再继续实施。

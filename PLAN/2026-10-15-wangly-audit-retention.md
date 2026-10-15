# wangly 存储盘点与审计保留方案

**目标：** 回收能证明冗余的对象，量化订单审计的长期保留成本，恢复持久化写入后继续验收 2025-11-18 的完整单日计算。

**范围：** 仅 wangly 账户。本轮不读取桶配额或管理员接口；系统盘使用 `quota -s`。复用另一清理任务已经取得的分页清单和删除回执，避免重复扫描、重复计数或交叉删除。完整 601 日生产保持暂停。

## 函数级复用评核

| 既有实现 | 当前行为与调用关系 | 本轮决定 |
| --- | --- | --- |
| `cleanup_wangly_s3.Objects.page/head/hash/delete` | 普通对象接口；分页、身份核对、完整 SHA-256、If-Match 删除及删除后 HEAD | 复用，不新增签名器或删除器 |
| `cleanup_wangly_s3.apply/allowed_target` | 固定清单 SHA、属主、白名单、保护前缀、进程引用、逐项恢复回执；`apply` 通过 `account()` 检查版本桶 | 复用；本轮适配器仅用普通 S3 GetBucketVersioning 提供所需的版本状态，不调用管理员或配额接口 |
| `cleanup_calibration_storage.no_references` | 检查当前账户进程参数、cwd、exe、maps、fd，拒绝未核实的读取错误 | 复用；删除前再次检查 |
| `run_grouped_calibration_precheck_analysis.run_analysis` | 同一表同时写 Parquet 和 CSV；预测表另有完整 Parquet 阶段恢复点 | 保留恢复点及其 manifest；仅在完整哈希和 CSV 可逐字节重建的证明成立后清理两份导出 |
| `_grouped_calibration_checkpoints.AnalysisCheckpoints` | 恢复读取 checkpoint Parquet，校验 SHA、行数、列序；不读取 tables CSV | 保留恢复所需全部 checkpoint 文件，不删除 selected_predictions 或输入 panel |
| `formal_factor_run_schedule.ReceiptStore.load/validate_receipt` | 验证四源及合并面板的提交、制品哈希和科学契约 | 作为生产日保留依赖；不改写已有 receipt |
| `formal_model328_sources.ModelSources.merge` 与 `ml/open5m_330_data` | 下游模型读取因子矩阵；四类逐订单审计主要用于验收和排错 | 长期保留因子矩阵和科学凭证；完整审计的到期策略须单独列出失去的深度复核能力 |
| `build_open5m_raw_bank_acceptance`、`verify_published_order_audits`、`day_bucket_committed` | 深度复核仍依赖逐订单组件及其大清单 | 当前生产明细继续保护，先核算逐日占用和可保留的验收证据，不能仅据目录名删除 |

## 执行与验收

1. 对已保存分页结果按对象键去重，扣除已确认删除回执；完整与部分清单分别标注，不把部分清单当作桶总量。
2. 对旧校准预测导出核实完成状态、checkpoint manifest、完整源哈希、导出 Parquet 哈希和逐字节 CSV 重建。只输出元数据证据，行情及预测明细留在公司服务器。
3. 固定两份导出的对象身份、SHA 和删除预算；保存可恢复的清单、重建命令和验证版本。只删除明确对象键，保留 canonical checkpoint，复核删除结果和保留源完整哈希。
4. 分别核算因子矩阵、四源面板、订单审计组件、大清单、冻结参数、校准输入、历史复核证据和临时副本。保护未验收日期、续跑依赖、最优性能基准、必要运行时、归档和正式索引。
5. 生产审计按用途确定生命周期：普通已验收日期可考虑保存小型完整性证明及确定性样本；压力日、异常日和待验收日期保留完整明细。删除唯一明细前须有明确的逐日清单、保留材料及复核能力变化说明。
6. 代码执行相关单元检查及双代理只读审阅，按完整改动提交、推送；核对服务器既有扫描引用后再同步。清理执行和释放字节另行记录，推送不代表清理完成。

## 当前证据边界

2026-10-15 02:58 UTC 的缓存分页合并记录了 52,404 个尚未出现在三份删除回执中的对象，逻辑大小约 47.65 GB。这是部分目录的观察下界，不是全桶剩余用量。另一任务当日已确认删除 1,474 个对象、11,102,382,940 字节，不能在本轮再次计入新增回收。

已核实旧校准任务的 `tables/predictions.csv` 为 2,731,295,277 字节；导出及 checkpoint 的两份预测 Parquet 各 400,052,535 字节。checkpoint manifest 记录 42,990,300 行、六列和完整 SHA-256。完整重建证明通过，两份导出已于 2026-10-15 11:19 删除，共回收 3,131,347,812 字节。保留源及小型控制记录再次通过完整 SHA-256 检查。

## 导出恢复命令

需要恢复时，在 wangly 服务器、pandas 2.3.3 / PyArrow 25.0.0 环境中执行。证明原始字节的 SHA-256 为 `ad209a67a5d59cc75648b118ad6603f1081f7acae1bee74c65f365cac663d338`，须先核对；Git 的 JSON 文本检出可能转换换行，原始 LF 字节保存在 Git blob 中。仅在新的本地任务目录重建，不覆盖持久结果；运行时继续使用 8 GiB 内存、2 核和 8 GiB 暂存预算的 guard。恢复后的数据仍留在公司服务器。

```python
from pathlib import Path
import hashlib, json, shutil
import pandas as pd
import pyarrow, pyarrow.parquet as pq

proof_path = Path('/home/wangly/.cache/sirui-audit-retention-20261015/prediction-exports-proof.json')
proof_bytes = proof_path.read_bytes()
assert hashlib.sha256(proof_bytes).hexdigest() == 'ad209a67a5d59cc75648b118ad6603f1081f7acae1bee74c65f365cac663d338'
proof = json.loads(proof_bytes)
assert pd.__version__ == proof['versions']['pandas']
assert pyarrow.__version__ == proof['versions']['pyarrow']
target = Path('/tmp/wangly-precheck-prediction-exports-restored')
target.mkdir(exist_ok=False)
source = Path('/home/wangly/hdd-store') / proof['identities']['canonical']['key']
parquet = target / 'predictions.parquet'
shutil.copyfile(source, parquet)
def sha256(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(8 * 1024**2), b''):
            h.update(block)
    return h.hexdigest()
assert sha256(parquet) == proof['sha256']['parquet']
csv = target / 'predictions.csv'
rows = 0
with csv.open('x', encoding='utf-8', newline='') as stream:
    for batch in pq.ParquetFile(parquet).iter_batches(batch_size=65536, use_threads=False):
        frame = batch.to_pandas()
        frame.to_csv(stream, index=False, header=rows == 0, lineterminator='\n')
        rows += len(frame)
assert rows == proof['regenerated_csv']['rows']
assert csv.stat().st_size == proof['identities']['csv']['bytes']
assert sha256(csv) == proof['sha256']['csv']
```

该配方与 `7a65861c1eec9f4245490f5adeccdd1fd6c28258` 的证明工具使用相同的批次和 CSV 参数。正常计算不需要重建这两份导出。

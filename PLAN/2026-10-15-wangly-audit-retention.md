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
| `build_open5m_raw_bank_acceptance`、`verify_published_order_audits`、`day_bucket_committed` | 深度复核仍依赖逐订单组件及其大清单 | 已验收明细按固定清单释放；保留大清单和完整历史凭证，新深度复核明确要求重新计算 |

## 执行与验收

1. 对已保存分页结果按对象键去重，扣除已确认删除回执；完整与部分清单分别标注，不把部分清单当作桶总量。
2. 对旧校准预测导出核实完成状态、checkpoint manifest、完整源哈希、导出 Parquet 哈希和逐字节 CSV 重建。只输出元数据证据，行情及预测明细留在公司服务器。
3. 固定两份导出的对象身份、SHA 和删除预算；保存可恢复的清单、重建命令和验证版本。只删除明确对象键，保留 canonical checkpoint，复核删除结果和保留源完整哈希。
4. 分别核算因子矩阵、四源面板、订单审计组件、大清单、冻结参数、校准输入、历史复核证据和临时副本。保护未验收日期、续跑依赖、最优性能基准、必要运行时、归档和正式索引。
5. 生产审计按用途确定生命周期：完整日四来源与 328 列签收并持久回读后，普通日期保存完整性证明及关键统计，订单明细到期；实际占用的对照/研究样本、异常日和待验收日期继续保护。删除唯一明细前须有明确的逐日清单、保留材料及复核能力变化说明。
6. 代码执行相关单元检查及双代理只读审阅，按完整改动提交、推送；核对服务器既有扫描引用后再同步。清理执行和释放字节另行记录，推送不代表清理完成。

## 盘点证据边界

完整 601 日 F40 缓存及来源身份已核查；273 个已发现生产日期中，271 日验收凭证通过，另两日继续保护。12:17 的分页、缓存身份及删除回执合并覆盖 112,442 个对象、约 461.94 GB，仍是部分目录的观察下界，不是全桶剩余用量。其他任务的删除只从盘点中扣除，不能再次计入本轮新增回收。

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

## F40 可重建缓存

`calibrate_open5m_f40_stages._prepared_day` 使用原始 `f40_sources.tar`、来源清单及两个 episode 门槛，生成 `episodes.tar`。`prepare_f40_source` 记录逐成员源哈希；`archive_f40_sources` 固定成员顺序、uid、gid、时间。2024-01-02 的 2,834 个成员及完整归档已从保留来源逐字节重建，未查询 Doris。样本证明、完整 601 日占用和依赖已核对，证据见结果报告。

缓存生命周期执行器只处理首段 601 日定标的 `f40_episode_cache/date=…/<identity>/episodes.tar`；保留原始包、全部来源与 prepared manifest、最终参数、充分统计量和验收文件。保留被既有恢复索引引用的 45 个归档及压力/基准输入，不能用“cache”名称替代依赖检查。过期归档如需再次使用，应先在独立目录按原门槛重建、核对原 SHA，再恢复；旧的不可变复用入口不会把缺失归档静默当作完整输入。

复用 `cleanup_completed_calibration_hot.terminal_proof` 验证 601 日定标已完成封存，复用 `cleanup_wangly_s3.Objects` 的完整哈希、身份和条件删除，以及 `cleanup_wangly_model328_storage.save` 的原子回执。通用 `cleanup_wangly_s3.apply` 将整个定标来源树保护，且不验证“原始来源—加工缓存”的重建关系，不能直接承担缓存到期；本轮新增固定命名空间的执行器，保留通用保护策略，不修改其他清理任务的代码。

缓存清理前逐项完整回读原始包及两个 manifest，核对 prepared 中每个 `source_sha256` 与原始清单一致，再核对目标完整 SHA。删除使用固定身份与 If-Match，保留断点回执；任何来源变化、归属不符、引用未核实或封存状态变化均停止。该处理不包含唯一订单审计，订单审计的保留范围仍等待用户选择。

### 缓存重建配方

已验证的重建代码为 `420c8a11a5d12335e7c7c528313681a52ef9bec1`，环境为 Python 3.14.4、numpy 2.4.6、pandas 2.3.3、PyArrow 25.0.0。在该版本检出、公司服务器的既有依赖环境中，使用 CPU 12 核、内存 8 GiB、swap 0 和 8 GiB 暂存上限的 guard；不查询 Doris。下面只在新建临时目录恢复一日，检查完整来源与结果哈希，不覆盖持久目录。`row` 从本次已固定 SHA 的清理计划中选择。

```python
import hashlib, json, os, tempfile
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import pyarrow as pa
from calibrate_open5m_f40_stages import _prepared_day, StructuralCalibrationParameters

def sha256(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(8 * 1024**2), b''):
            h.update(block)
    return h.hexdigest()

mount = Path('/home/wangly/hdd-store')
raw_manifest = mount / row['raw_manifest']['key']
prepared_manifest = mount / row['prepared_manifest']['key']
assert sha256(raw_manifest) == row['raw_manifest_sha256']
assert sha256(prepared_manifest) == row['prepared_manifest_sha256']
assert sha256(mount / row['raw_archive']['key']) == row['raw_archive_sha256']
raw = json.loads(raw_manifest.read_text())
original = json.loads(prepared_manifest.read_text())
gates = original['sources'][0]
parameters = replace(StructuralCalibrationParameters(),
    f40_episode_wall_seconds=gates['episode_wall_seconds'],
    f40_episode_event_gap=gates['episode_event_gap'])
pa.set_cpu_count(1)
pa.set_io_thread_count(1)
os.umask(0o002)
with tempfile.TemporaryDirectory(prefix='wangly-f40-restored-', dir='/tmp') as work:
    root = Path(work)
    with ThreadPoolExecutor(max_workers=12) as pool:
        manifest, restored = _prepared_day(root, row['date'], raw_manifest, raw,
            parameters, pool, root / 'progress.json', reuse_roots=())
    assert restored['identity_sha256'] == original['identity_sha256']
    assert restored['sources'] == original['sources']
    assert sha256(manifest.parent / 'episodes.tar') == row['prepared_archive_sha256']
    assert (manifest.parent / 'episodes.tar').stat().st_size == row['prepared_archive']['bytes']
```

需要重新启用历史不可变复用入口时，在上述校验通过后再按普通对象发布规则将归档恢复至计划中的原键；先确认存储预算和当前对象缺失，再发布、独立回读。正常使用冻结参数及充分统计量不需要恢复这些缓存。

保护日期包括五个压力日、2024-01-02、2024-04-22、2025-04-02 和正式普通日基准 2026-04-22，以及旧恢复索引指向的 45 个完整归档。两个 run 根目录的进程命令、打开文件和工作目录引用均在删除前检查。实际封存索引共 2,433 行，未直接列入任何 `f40_episode_cache` 归档，保留的 `f40_reuse` 引用共 2,404 行；封存清单 SHA 为 `75b491a12d8cc5292647081fd0e89b585c0904be08da0c4641e82e7d6f15633d`。

完整回读复用同一 `Objects.hash` 与 `read_document`，以最多四个线程、四个待处理日期预取来源证明，不改变哈希、来源绑定或删除预算。S3 读不属于 CPU 重计算，不按 16 核机械放大请求数。删除、原子回执和进程引用检查仍按计划顺序串行执行；预取与删除之间再次核对全部保留身份，防止异步读取扩大可变窗口。已完成项只核对缺失，未完成的预取只读数据，不产生独立删除职责。

本批已删除 548 个加工缓存归档、106,345,738,240 字节；全部目标缺失、来源身份及封存状态通过后置检查。另对 53 个保护日期的五类保留对象逐项核对身份。连同预测导出，此两批回收 S3 109,477,086,052 字节。12:27 的小写入仍被桶配额拒绝，原 601 日计算保持暂停。完整结果、回执、压缩样本及临时目录清理记录见 [结果报告](../reports/2026-10/2026-10-15-wangly-audit-retention.md)。

## 已授权的订单明细生命周期

释放范围为完整日四源与 328 列签收、持久回读通过，且没有运行引用或研究保留标记的四类订单 Parquet。保留原 COMMIT、验收、因子矩阵、原始输入凭证、参数、日桶清单和遥测。未验收的 2024-04-02、2025-02-17 不进入清理。实际使用中的日期在使用期间保留。

| 函数与调用链 | 复用或扩展决定 | 验证及成本依据 |
| --- | --- | --- |
| `ReceiptStore.load/receipt_hash` → 四来源递归校验 | 复用，删除前后加载整日，不修改已有身份及 COMMIT | 两日只读验证 71 对象、55.28 MB、8.97 秒 |
| `verify_published_order_audits` → 原 `FACTOR_BANK_RESULT.json` | 保留完整验收证明；深度复核遇释放记录明确要求重新计算 | 日桶清单的完整 SHA、每组件 SHA、行数均保留 |
| `Objects.hash/delete`、`VersioningObjects.account` | 复用普通对象完整读取及 If-Match 删除；仅检查桶版本，不读管理员或配额接口 | 先前 548 个缓存删除已实测；读并发最多 4，删除和回执串行 |
| `no_references` | 历史清理复用整日原始运行目录及对象别名检查；自动释放排除拥有该日的控制进程，仅检查其他进程 | 自动释放必须在来源异步验收全部结束后；显式保留文件阻止删除 |
| `_completed_day_matches` | 读取绑定原清单、验收及保留文件哈希的释放凭证，继续复用已验收面板 | 不把缺失的任意文件视为可复用；新深度审计不接受历史释放凭证代替实测 |
| `FactorController`、单日 benchmark | 在完整日签收回读后调用同一释放入口，已有日续跑也补齐未完成释放 | 单日后处理及最终回读仍包含在 guard 完整命令计时内 |

共用实现为 `formal_order_audit_retention.py` 与 `release_model328_order_audits.py`。生产调度和单日 benchmark 在完整日 COMMIT 回读后调用同一入口；首次计时处于收尾待完成状态，释放及最终计时回读成功后才认可完整性能。续跑补齐释放不恢复为新的完整性能成绩。服务器持久磁盘的凭证使用原子写入、fsync 和回读，先于任何删除；S3 写入恢复后补存同一凭证。每个组件在删除前有持久准备记录，删除后记录缺失，崩溃恢复只接受有准备记录的缺失对象。只处理列明的 generation/组件路径，保留原始来源与所有非订单组件。逐项检查进程引用与研究保留标记；祖先仅忽略包含本任务路径的启动参数，其 fd、maps、cwd、exe 继续检查。

凭证绑定完整验收、源和合并面板、四源与最终 COMMIT、原始因子面板、大遥测及 availability 文件的哈希。旧面板续跑逐项回读保留身份；深度订单审计和订单分布读取明确要求在新目录重新计算。Windows 相关日桶、科学验收、调度及性能测试已通过 103 项、平台跳过 8 项；服务器实物清理按一日验证、历史批次执行、全量缺失及保留身份回查的顺序进行。

2024-01-02 首日已释放 256 组件、959,512,402 字节；完整命令 66.29 秒、CPU 15.04 秒、平均 0.226 核、内存峰值 451,301,376 字节、swap 0，guard 正常退出。该阶段为对象 IO，不增加 CPU 计算或 SQL。历史执行器复用同一按日释放函数，最多同时推进四个独立日期，各日组件读取一路（总计四路），每日日志与删除串行。`mc` 发布与引用扫描共用锁，避免把本任务的发布当作外部使用者；已经启动的日期在退出前结束，不积压全部历史日期。`--verify-only` 独立核对四源、合并签收、全部目标缺失及旧 runner 的正常续跑。

已释放日的旧 runner 续跑使用完整凭证绑定的真实分页查询计数，逐表必须是正整数，并与 availability 的逐表及合计计数一致。2024-01-02 原始记录为 cancel 14、order 16、trade 14，共 44 次；这属于已经签收的单日范围页记录，复用时不新增 SQL。完整遥测原 SHA 和保留因子 SHA 在该判断之前检查。

| 性能复用入口 | 决定与依据 |
| --- | --- |
| `Objects.hash`、`read_document` → `CleanupPublication` | 控制文件直接复用普通 S3 请求、完整 SHA 与条件读取，不为每个文件启动 CLI；只在确认 404 时返回可选缺失，保留前后 HEAD 身份检查。MC 发布仍受控制锁保护。首个四日批次 116.89 秒、CPU 58.98 秒、内存 1.03 GB，为后续有界比较基线 |
| `formal_panel._read_json`、`formal_day_manifest_codec.restore_day_manifest` | 公共科学读取默认完整恢复。释放日续跑只消费顶层记账字段，在原始整文件 SHA 绑定后使用未展开的 envelope；独立核验先释放大 envelope 再调用续跑。完整科学数据仍由既有默认入口恢复，避免为头部判断展开整份内容池；同日核验基线 25.18 秒、8.59 GB 峰值 |

普通日 2024-02-27 与压力日 2026-01-13 的只读验证已通过：拒绝访问订单日桶及大型 gzip 遥测时，现有来源签收、科学凭证及 328 列精确对照仍可完成。具体读取边界与证据见结果报告的“已验收订单的保留边界”。历史 271 日批次已全部完成，未验收日保持保护。

| 收尾函数与调用链 | 复用决定与边界 |
| --- | --- |
| `release_lock` → `release_day`、`publish_completed_certificate` | 共用原日级锁，补存不触发删除；持久凭证限定账户 home 的同一设备、归属当前 UID、路径无链接，目录权限 0700。服务器已核对 home 为 ext4 |
| `publish_control` → `publish_record`、`publish_completion` | 共用原发布及独立回读；不可变意图和完成摘要分开，完成摘要必须绑定全部删除键、字节及原证书 SHA。相同内容幂等，不覆盖冲突凭证 |
| `probe_write` → `VersioningObjects`、`ObjectPublication` | 在独立任务命名空间写 1 KiB，完整 SHA 回读后 If-Match 删除并复查缺失；PUT 前用标准 GetBucketVersioning 拒绝版本桶，不读取账户管理接口 |
| `evaluate_retained_order_distributions` → 原 `evaluate_order_distributions` | 独立只读复用入口；原科学模块和整体评估 CLI 字节及代码身份不变。订单已释放时仅复用完整日/年度统计，检查原身份、全部来源清单、日与年度产物哈希；不完整结果明确要求重新取数，创建输出前退出 |

完整生命周期回归 Windows 85 项通过、5 项平台跳过，服务器 90 项通过；四来源发布重叠相关回归 Windows、服务器各 101 项通过。历史回收在固定版本 `2053570f` 的独立检出执行，收尾核验使用主目录 `c1b6250b`；源码均已推送 GitHub。全部计算退出、guard 归档且确认无运行引用后，临时检出及运行暂存已清理。

旧续跑兼容指日级因子 runner 与完整订单统计的独立只读复用函数。整套 601 日统计评估的外层 `evaluation_code` 身份仍严格检查原 CLI 完整代码 SHA；不修改此入口或放宽跨代码版本的整体评估身份，也不启动完整历史评估。

进程引用检查复用 `no_references` 的完整扫描：实际引用立即停止；仅在没有匹配引用而存在不可读进程时，最多重扫三次，两次间隔各 0.1 秒。读取 nondumpable 进程角色信息时，已经退出的进程按 procfs 缺失处理，持续不可读或未知角色继续拒绝。验证覆盖短暂消失、持续不可读、实际引用及无关错误。

`checked_targets` 复用线程池和 FIFO，在交付已验证目标前补充下一项读取，使完整哈希与当前条件删除重叠。总读取最多四路，数据缓冲不传出读取线程，删除与持久断点顺序不变。事件测试验证读取与消费者重叠、提前关闭时等待已经启动的读取且不继续排队；机制测试不代替真实吞吐测量。

## 完成交付

271 日、69,376 个订单组件、300,064,813,550 字节全部释放。独立固定键核对确认全部目标缺失、10,570 个保留对象存在，271 日的四源及合并签收制品完整哈希通过。四个旧 runner 样本 2024-01-02、2024-12-30、2025-02-14、2026-01-13 均按原指纹复用，未重算、未发 SQL。连同预测导出和 F40 缓存，本任务合计回收 S3 409,541,899,602 字节。

16:18:21 普通 1 KiB 上传仍返回 `XMinioAdminBucketQuotaExceeded`，探针对象已确认缺失；没有读取配额或管理员接口。271 日的完整释放凭证和断点保存在服务器 ext4，S3 侧车证书及完成摘要尚待存储恢复后用 `--publish-certificates-only` 补存。601 日生产保持暂停，2025-11-18 的全新持久化四分钟验收尚未完成。

服务器 guard、测试暂存及两个临时隔离检出已清理；本机测试目录共 23,532,908 字节因自动审批拒绝删除而保留。全量对象检查、guard、旧续跑、模型配置与遗留清单见[结果报告](../reports/2026-10/2026-10-15-wangly-audit-retention.md)及其证据目录。

最终集成版本 `ef812de9` 已同步 wangly，相关回归 191 项通过（pytest 10.14 秒；guard 11.53 秒、CPU 11.18 秒、内存峰值 347,660,288 字节、swap 0）。原始 guard 已归档，新增 24,787,213 字节测试与运行暂存已清理；没有启动业务重算。

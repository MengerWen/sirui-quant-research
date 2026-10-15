# wangly 存储保留优化 Implementation Plan

**Goal:** 在保留研究结果、可用恢复链和原始身份的条件下，核验并清理重复材料，对大诊断和统计做有界优化验证，防止后续持续累积低价值载荷。

**Architecture:** 复用现有对象接口和条件删除器。字节副本以完整双源 SHA 和最终来源复核验收；唯一材料先明确读者与研究能力，优先保留原值或原字节的可恢复表示。每个独立范围有固定计划、保留集合、持久回执和后置检查。

**Tech Stack:** Python、现有 S3 对象接口、PyArrow、项目 guard、Windows 隔离 pytest。

## 授权与边界

用户已授权对六项材料重新审查，并在安全条件成立后实施优化，同时继续排查其他候选。不扩大到 SQL、全历史因子重算、训练或服务变更；不删除 Python 环境、唯一冻结参数、未验收日期和正在使用的对照。

F40 来源事实和 uncertainty 优先验证无损优化；不能仅凭现行模型不读取而删除其独立研究内容。后续接口需要历史正文时，必须支持恢复或明确报告到期，不能把缺失当作成功验收。

本项目在既有 main 和主目录执行。服务器另有订单释放任务；其已验收文件在原任务结束及完成回执闭合前不做原地变更。本地其他任务的 ML330 修改不纳入。

## 函数级复用评核

| 入口 | 现有覆盖与证据 | 决定 |
| --- | --- | --- |
| `scripts/cleanup_wangly_s3.py::Objects.head/hash/delete` | 前后身份、完整流式 SHA、If-Match、删除后不存在；已有拒绝变更、身份与路径测试 | 直接复用对象访问与删除，不自建 S3 客户端 |
| `cleanup_wangly_s3.apply` | 白名单、属主、计划哈希、prepared 断点、保留源不可同删、后置完整源 SHA | 直接用于机械118日副本与新增等价副本；读取串行是 IO 成本，先观察实际吞吐 |
| `cleanup_precheck_prediction_exports.VersioningObjects` | 普通 S3 GetBucketVersioning，仅返回删除器所需版本状态 | 复用，不读配额或管理接口 |
| `cleanup_precheck_prediction_exports.read_document` | If-Match、完整大小、重查身份、文档 SHA | 复用小型封存与验收来源读取 |
| `cleanup_calibration_storage.no_references` | 检查账户进程命令、cwd、maps、fd；无法核实即停止 | 删除前复用；针对退出竞态复用已验收的完整重查模式 |
| `cleanup_completed_calibration_hot.terminal_proof` | 核对601日验收、封存、runtime 与 guard | 校准清理前后复用，不能只看日期或目录名 |
| `cleanup_f40_episode_cache.verify_inputs/verified_rows/retire` | 原始事实、prepared清单、复用索引、完整SHA、最多四路预读、原恢复保护集合 | 复用身份与校验；53个保护缓存需先迁移恢复合同，不移除硬保护绕过检查 |
| `formal_order_audit_retention.durable_json/release_record/released_day_matches` | fsync持久凭证、完整日释放和续跑保留检查 | 控制材料优化须兼容该合同，不能覆盖旧SHA |
| `durable_json` 与 `prescreen_runtime.write_json` | 前者含文件及目录fsync；后者只有原子替换。订单模块导入会加载数值依赖，不适合基础Python清理入口 | 将既有durable_json原算法移至标准库模块并保留原导入接口；删除器通过内部writer参数复用，不改变其他发布器性能 |
| `cleanup_wangly_s3.allowed_target/apply` 的固定保护范围 | 默认入口继续保护完整校准根；新到期范围只有601日成功scheduler_progress | 提取共用归属校验，内部策略回调额外限定根、文件名、完整终态和保留集合；不增加CLI绕过保护开关 |
| `formal_day_manifest_codec.pack_day_manifest` | schema、feature scope和数值摘要的无损结构池 | 优先复用编码，新增读取表示前验证现有reader及旧凭证 |
| `formal_f40_stages._archive_reader/file_sha256` | 原归档读取、完整原字节SHA、页缓存释放 | 若使用无损归档，扩展统一读取入口并验证恢复，避免并列自定义读取器 |
| `calibrate_open5m_f40_stages._day_stage` 的 `np.savez` 与既有 `np.load` | 数值支持已归约并需原样保留；NPZ为ZIP_STORED，stage回执绑定原文件SHA | 复用标准库zipfile逐成员无损编码；样本按原ZIP元数据和ZIP64重建，核对原文件SHA，不重写数组或部署第二套参数计算 |
| `cancel_phase_prescreen_output.start_parquet_stream` | uncertainty当前SNAPPY、字典编码；24列、float64 | 有界比较Zstd与字节流分离，保持schema、行序、原值和NaN位；不降浮点精度 |

## Task 1: 核验并清理机械118日历史副本

**Files:** 使用现有 `scripts/cleanup_wangly_s3.py`、`cleanup_precheck_prediction_exports.py`；元数据与执行凭证存服务器独立任务目录及本轮报告证据。

1. 核对 final TRANSFER_MANIFEST、_SUCCESS、118日 acceptance/archive_files 的完整哈希映射。
2. 构建旧 `output/runs` 到 final `reused_days` 的固定计划；只纳入3080个非空已映射对象，保留零字节标记、旧控制与失败尾日。
3. 当前HEAD核对属主、模式、大小及来源；计划先持久保存。目标预算12,905,970,926字节，不叠加其他任务删除。
4. 在已发布服务器代码的独立guard内调用既有apply，每份目标与来源完整SHA一致后条件删除，回执逐项保存。
5. 全量目标缺失、保留源完整SHA及封存控制通过后才报告完成；记录吞吐、墙钟、CPU与内存。

## Task 2: 对唯一材料做有界无损对照

**Files:** 原始数据仅在公司服务器；对照证据存本轮报告目录。需要持久化工具时在本地主目录实施、测试并推送后部署。

1. 读取2025-04-02和2024-12-30 uncertainty代表样本，先核对原身份与schema。
2. 保留所有列、float64、原行序及row group边界，对Zstd设置、字节流分离和线程预算做对照。
3. 逐列核对类型、null bitmap及值的底层位表示；新文件完整回读，保存字节、耗时、CPU、内存和版本。单日收益不冒充全期实测。
4. 复核F40 tar成员是否存在可逆冗余；原事实和可修改定义的研究能力继续保护，未证明的列冗余不直接删除。

## Task 3: 控制、进度与恢复缓存的保留合同

**Files:** 优先复用上表公共入口；相关回归包括 `scripts/tests/test_release_model328_order_audits.py`、`test_cleanup_f40_episode_cache.py` 和对应reader测试。

1. 对大清单、telemetry、stock_audit及progress分别列所有当前读取者，不把全部JSONL都称为progress。
2. 在代表样本验证摘要或无损归档与普通续跑、历史深度验收、报价验证和完整结果签收的边界。
3. 只有新表示已持久回读且恢复/读取合同已验收，才逐项释放旧正文。保持因子面板、参数、来源统计与原验收身份。
4. 剩余53个episode先验证恢复映射、归档配方和实际benchmark消费者，迁移凭证不得改写旧清理回执。
5. 对仍被原订单清理任务使用的对象，等待其任务闭合；不能同步修改其被校验文件。

### 已封存校准的成功进度到期

`retire_completed_calibration_progress.py` 在四路IO预核验中完整绑定所有601日的进度、数值day pack、F40来源与调度manifest。逐股启动/完成集合必须一致，且与已验收日总结的有效股票数相符；未知事件、异常或失败、重复/缺失终态均停止。保留日总结、输入和日回执、数值包、来源清单、调度manifest及空失败记录，前后完整SHA核验。只到期中间执行详情，参数归约和普通已完成日复用的输入保持原字节。

该进度文件不被 `_validate_completed_day`、冻结参数归约或F40 stage复用入口读取。校准逐股audit仍参与stage恢复正文SHA，单独保护。删除前prepared回执和事后验收凭证写持久文件系统并fsync；默认通用删除保护不变。

## Task 4: 新候选与交付

1. 利用既有完整对象元数据定向排查新副本、历史性能材料及重复source telemetry；执行前重新HEAD和完整SHA，避免重复计算已回收字节。
2. 代码使用 `scripts/run_windows_pytest.py --log <本次独立日志> --timeout 300 -- <相关测试> -v --tb=short` 验证；Linux在guard内验证。禁止触碰共享控制台信号。
3. 每项完整改动仅暂存本项文件，检查暂存diff与所有待推送提交，及时commit/push；执行前核对服务器main与已发布SHA及运行引用。
4. 报告分别列原始容量、候选上限、实测净释放、已完成/未实施项和保留原因。主会话与研究代理运行记录核对gpt-6.1-sol/xhigh。

## 执行验收

- 机械118日副本和precheck 14个CSV完整去重，删除12,905,970,926及761,965,316字节；保留源最终完整SHA通过。
- 601日成功进度到期完成，删除15,451,530,285字节；4,207个保留文件及最终runtime/封存身份通过后验收。合计3,695对象、29,119,466,527字节。
- uncertainty两日无损样本减少17.39%–19.26%；支持NPZ两日四阶段8份样本减少51.18%，8份均能恢复原文件SHA。正式唯一材料未替换。
- 大清单/telemetry、stage audit和53日episode仍有现行恢复或验收依赖，本轮没有绕过；事实和逐股误差内容继续保留。未实施项的理由和下一步合同见最终报告。
- 为隔离活跃主检出，在服务器使用了本任务临时detached检出。运行凭证已归档并核验，临时检出已通过Git移除；未创建分支或推送临时refs。

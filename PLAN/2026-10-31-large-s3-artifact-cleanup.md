# 大型 S3 产物退役与数值支持无损迁移实施计划

目标：完成用户已同意的 82.09 GB 审计/episode 退役、63.14 GB 原料到期、26.05 GB 旧 v2 订单级材料退役及 43.10 GB 数值支持压缩，并核对先前小项；保留冻结评分、数值复核及必要异常证据。所有数字均为准备范围，实际以执行回执为准。

架构：复用现有对象客户端、路径及属主检查、进程引用检查、条件删除和断点回执。为本次固定对象范围增加显式的摘要、原字节压缩与退役凭证；原签收及 SHA 不改写。维护代码先提交并发布，再在两账户独立 detached 维护检出中执行，不改变正在运行的生产检出。

技术：Python、现有 MinIO 对象 API、gzip、NumPy、durable_control、run_guarded。主会话沿用 gpt-6.1-sol / xhigh；不启动其他模型或子代理。

## 范围、预算与保留

- 精确范围以 `reports/2026-10/2026-10-31-s3fs-large-artifact-review-evidence/candidate-review.json` 及前次盘点为定位依据，再回到当次对象和签收。不得删除整个结果根。
- 新证据和小型报告保留于仓库，预算 8 MiB；Windows 测试暂存使用 `D:/MG/_TaskRuntime/sirui/large-s3-cleanup-20261031`，预算 256 MiB，验收后释放可重建文件并保存日志。
- 服务器控制/摘要根使用 `/home/<账户>/.local/state/sirui/large-s3-cleanup-20261031`；凭证注册表使用 `.local/state/sirui/large-artifact-retention`。每账户控制与摘要预算 1 GiB，并始终保留个人 ext4 至少 1 GiB。
- S3 摘要和凭证保存于 `outputs/sirui/storage-cleanup/2026-10-31-large-artifacts/`。数值支持以原路径加 `.gz` 保存原始 NPZ 字节的 gzip，不改 dtype、数组、ZIP 成员或原始签收 SHA；读取时有界恢复原字节。
- 热暂存 `/tmp/<账户>-large-s3-cleanup-20261031`，上限 1 GiB，逐对象提交与回读后释放；计入 tmpfs 内存。先用一日样本测实际压缩、恢复与吞吐，再确定批次工期和并发。
- wenjie 无活动业务的现场允许有限并行维护；wangly 正式生产仍在运行，维护采用低优先级、独立存储锁和有界 CPU/8 GiB 内存，持续核对生产推进与账户内存。两账户各自记录 guard、吞吐及完整墙钟，不拿 HEAD 耗时外推正文迁移。
- 大型正文已获准到期，不再全量归档一份；保留身份、科学/资源摘要、异常、冻结参数、数值支持及处置凭证。原料和旧 v2 的完整历史重演义务通过新凭证结束；旧回执保持原文。

## 函数级复用决定

| 既有能力 | 使用决定 |
| --- | --- |
| `cleanup_s3_retired_trials.client`、`filesystem_check`、`validate` | 直接复用账户认证、S3FS 路径/属主和白名单校验；不另建认证或放宽权限 |
| `cleanup_wangly_s3.Objects.page/head/hash/delete`、`apply` | 直接复用元数据、完整 SHA、If-Match 删除及 prepared/removed 断点；本次固定类别另行严格校验 |
| `cleanup_calibration_storage.no_references` | 删除前核对命令、cwd、exe、maps、fd；只检查目标子范围，保护生产及参数来源 |
| `UnverifiedProcessReferences` 与固定账户别名表 | 保留原引用检查；只在所有不可读 PID 已经消失时最多重新完整检查两次，真实引用、仍存活的不可读进程及探测权限错误均停止。规范挂载路径同时展开为当前账户的原生客户端前缀 |
| `retire_wangly_historical_artifacts.PrefetchedHashes` | 有界预读删除所需 SHA；删除与回执提交仍由公共 apply 串行完成 |
| `formal_artifact_retirement.HistoricalArtifactRetiredError` | 复用明确到期错误，避免原料/订单正文缺失触发重算 |
| `formal_f40_stages._archive_reader/file_sha256`、`calibrate_open5m_f40_stages._day_stage` | 扩展读取有身份凭证的原字节压缩支持和审计摘要；不改变计算、权重和归约 |
| `formal_accepted_detail_retention`、`retire_completed_trial_payloads.telemetry_summary` | 复用摘要和原签收身份分离的合同；既有固定根不覆盖本次审计，新增固定范围的凭证实现 |
| `durable_control.durable_json/durable_bytes`、`run_guarded.py` | 直接复用持久提交和资源/交易时段保护 |
| `local_artifact_archive.prepare/verify/restore` | 直接复用控制材料和注册表的成员清单、去重归档、完整回读及实际恢复；仅枚举本次明确根，持续追加的空间账本单独封存，活跃注册表继续保留 |
| `read_document`、`validate_entry`、`verify_preserved`、`put` 与逐批最终回执 | 空间封存复用原始签收、缺失检查和持久发布；另以有界 HEAD 对写入意图去重，扣除实际新增对象及封存账本自身大小。封存重入复用原正文，新增写入或控制篡改须拒绝 |
| 旧 v2 的 `ResearchBudget`、`stage_inputs`、`source_order_page`、`verified_first_stage` 和公共 `server_inputs.sha` | 在预算、缓存别名和取数前检查退役身份；保留模型和验收元数据，不因正文缺失重新收集旧输入 |

旧 v2 的精确正文清单为固定 SHA 登记中的 1,632 份 Parquet、26,045,511,379 字节；目录聚合中其余约 2.26 MB 为验收元数据，继续保留。S3 审计迁移峰值按全部选中正文上界预算，摘要不复制到个人系统盘；本地仅保存小型身份注册表，读取时验证 S3 摘要。

处置凭证按已设定的 1–4 个工作线程有界提交，整批凭证就绪后才删除。恢复时核对已提交凭证的精确计划绑定、替代对象身份和 S3 凭证完整 SHA；删除前仍完整回读替代正文并核对原字节恢复。每阶段记录凭证提交、正文处理、复验和进程检查停止的累计成本。补充恢复测试使用仓库外 `D:/MG/_TaskRuntime/sirui/large-s3-cleanup-recovery-20261031`；空间封存测试使用同级 `large-s3-cleanup-closeout-20261031`，各预算 32 MiB，成功证据保存后释放。

## 执行与完成条件

1. 实现固定范围的凭证校验、审计摘要、数值原字节恢复及清理入口。测试越界/属主不符、摘要或压缩篡改、任意缺失拒绝、签收复用、崩溃断点及保留源失效时停止删除。通过后独立提交、推送，并核对 GitHub SHA。
2. 建立两账户维护检出，记录原 main、工作区、活动任务和资源预算。用已有环境测试；一日真实样本完成原始 SHA、压缩后 SHA、恢复 SHA、全部 NPZ 成员及数组位模式、审计科学计数和异常保留验收，更新实际工期。
3. 分别准备审计、数值、episode/原料、旧 v2 的精确白名单；依据 COMPLETE、原 receipt、source manifest 或 storage.json 绑定原 SHA。保留源和替代正文持久回读成功，处置凭证就绪后才进入删除阶段。每批可单独恢复，不重复上传完整旧正文。
4. 逐批调用公共 apply 条件删除，保存 prepared 回执再删除、检查缺失并提交 removed。压缩对象先完整回读并恢复原 SHA；摘要逐股保留科学标量与身份、对大型展开保存计数与哈希，保留 2025-07-16/600930 必要原文。
5. 每批完成后核对原冻结参数及保留支持、真实旧读取/阶段复用、当前生产预检与推进。原科学结果与签收 SHA 必须保持；旧完整重演入口明确报到期，不默认从头取数。
6. 对此前重复小项先做完整 SHA 去重，对旧遥测复用摘要合同；Git 临时 pack 和损坏安装包重新核对精确身份与引用后独立删除。不扩展到未列出的环境、研究根或工作区。
7. 汇总原正文删除、新增压缩/摘要/凭证及 S3 逻辑净变化；账户后台摘要、系统配额及 tmpfs 单列。记录剩余目标、实际限制及恢复能力；正式证据提交推送后，核对维护检出无独有/未保存成果再移除，释放本任务测试暂存。通过全部条件才报告完成。

## 验收与保留状态

已批准的两账户清单完成删除、独立复验、真实读取及归档恢复。共删除 9,075 个原对象；扣除全部实际新增及封存开销后，S3 逻辑净减少 185,421,272,494 字节。8 个系统盘/tmpfs 小项完成，两个账户的本任务控制目录、封存目录、热暂存和维护 worktree 均已释放，Windows 三个专属暂存根均已释放。共享 pytest 根仍因操作系统 PermissionDenied 保留，未修改权限或审批配置。

正式结果、完整口径、实际版本和遗留项见[双账户清理验收](../reports/2026-10/2026-10-31-large-s3-cleanup.md)。保留源为 GitHub main 中的源码、报告及小型补充证据，以及 S3 的控制归档、实际新增索引和封存回执；两份控制归档分别实际恢复 14,220 和 4,178 个文件。两账户的 large-artifact-retention 注册表继续由历史读取入口使用，复查事件为读取合同或迁移变化，最长复查日期为 2026-11-07，不按日期自动删除。

当前生产工作区保留所属任务的运行版本。wangly 后续历史读取须先使用包含 7a27f2f098e1f2228b454066c398919bbd76be45 的源码；该提交已在 GitHub 发布并进入服务器 Git 对象库。正式证据预算 8 MiB 内，服务器原始业务数据未下载到本机。

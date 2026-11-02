双账户精确清理执行计划

用户已同意按盘点清单在安全前提下完成清理。以 `reports/2026-11/2026-11-02-two-account-storage-audit-evidence/candidate-assessment.json` 为起点，逐批重新取得现场，不沿用旧进程、文件或容量状态。当前正式成果、参数、断点、运行环境和权威摘要保持原合同。

1. 先准备并持久回读wangly两个无效Git临时包及8个已有S3归档副本的精确计划，分开执行普通删除、缺失检查和保留源复验。无效包若已由其他任务处理，记录为本次未删除。
2. 对19组重复热文件复用 `local_artifact_archive.prepare/verify/restore` 按内容去重归档；完整回读S3、实际恢复核对原路径和字节，保存旧路径映射后，只释放计划中的重复副本。
3. 核对6个已结束RQ测试目录、旧17e9a303 worktree、旧生产热副本及日志。合成载荷最后消费者结束后释放；研究/代码先有可恢复保留源，旧worktree按Git正式接口清理。没有获得安全证据的项目保留并说明具体依赖。
4. 3份旧S3 JSON及r05库沿用原读取和科学退役合同。读取兼容或Z5未通过时不删除，当前清理不能把缺失当验收通过。活动任务已自行处理的热根不重复计入收益。
5. 每批记录执行前后配额、目标分配量、S3新增量、实际删除与保留源；确认业务仍推进。报告和小型证据进入main并推送后交付，不额外接管浏览器或桌面。

复用决定：引用检查使用 `cleanup_calibration_storage.no_references`；精确文件身份使用 `checked_stat/digest`；归档使用现有 `local_artifact_archive`；S3读取、发布和回读使用 `cleanup_s3_retired_trials.client` 与 `ObjectPublication`。维护使用已发布服务器代码及直接文件运维命令，不更新活动生产检出，不启动Doris、定参、模型或全期因子计算。

控制根 `/home/<账户>/.local/state/sirui/storage-cleanup-20261102-01a19b08`，证据正文预算128MiB；热暂存 `/tmp/<账户>-storage-cleanup-20261102-01a19b08`，峰值2GiB；S3新保留根 `outputs/sirui/storage-cleanup/2026-11-02-exact-files-01a19b08/<账户>/`，每账户新增上限1GiB。个人ext4保留至少1GiB余量；已知RQ K5最新包络483.224GB按原任务凭证核对，不因本轮清理重置其他任务容量基数。归档临时副本在持久回读和实际恢复后释放。保留源消费者为历史恢复、旧路径核验和清理审计，2026-11-09复查。

本地报告及有界元数据证据预算50MiB，无需新环境或worktree。所需本地暂存仅保存元数据，不下载研究正文。恢复/压缩CPU阶段限1核、2GiB、nice19；先核对同账户其他任务，避免干扰测速。准备、发布、删除、校验分别执行；拒绝或失败保留现场，不改变权限或策略。

本次参考：shuorenhua、Code、writing-plans、brainstorming。

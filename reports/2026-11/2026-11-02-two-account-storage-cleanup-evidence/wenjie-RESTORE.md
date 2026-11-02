# 清理材料恢复

本目录是 2026-11-02 双账户清理的持久凭证及归档。旧路径已在各 selection、prepared 和 ZIP 内 manifest 中逐项保存。

需要使用旧 benchmark 或生产热目录时：先下载对应 ZIP 和 manifest，完整校验归档 SHA-256，将 manifest 的 archive 字段改为下载后的 ZIP 路径；再从正式已发布源码运行 scripts/local_artifact_archive.py restore --manifest <manifest> --destination <新目录>。核对所有成员后，按原 relative path 恢复所需文件。不要在未恢复时把旧文件缺失解释为科学验收通过。

重复组各保留一个原文件，所有旧路径都能从去重 ZIP 还原。旧生产日志及热副本可逐字节恢复；r05 因子库仍保留。已成功结束的 RQ 合成测试载荷已到期，不保留载荷重放能力，测试代码、日志、退出记录和处置清单保留。

历史沪市源码在 code-archives/2026-11-02/storage-cleanup-01a19b08/，Git 历史复用已验证的 2026-10-29 独立 bundle。控制文件本地副本若已释放，按本目录同名对象恢复。恢复目的为历史复核和清理审计，2026-11-09 复查；日期不自动授权删除。

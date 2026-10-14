# 深市单日基准的存储清理

按用户授权清理本次性能任务的冗余产物。账户为 `wangly`（UID 1007）；对象前缀为 `sirui-wangly/wangly/outputs/sirui/published/szse-model328-factor-bank/perf-20251118-20261014T0235Z`。

清理 10 次已被替代的基准中 320 个日桶审计 Parquet 对象，合计 **15,114,028,680 字节**，约 14.08 GiB。这是被删除对象的逻辑大小，不代表 MinIO 后端实际物理空间或配额统计已经更新。逐运行结果见 [清理证据](2026-10-14-szse-model328-four-minute-performance-evidence/cleanup-object-result.json)。

执行前核对逐文件绝对路径白名单、对象类型、大小、etag、UID 和账户运行引用。执行后重新列举指定运行前缀，确认所有目标对象不再存在。清理没有递归扫描或删除整个桶。

保留基线、`optimized-r09`、最佳完整结果 `optimized-r12` 及当前失败运行 `optimized-r13` 的完整数据；保留其他基准的配置、清单、面板、回执、资源证据与耗时记录。已清理运行的审计大表不再支持再次完整回读；后续数值和科学身份比较使用完整保留的基线与最佳结果。原 601 日生产任务、准备输入、冻结参数及其他任务未纳入清理。

系统盘 `quota -s` 实测使用 3424 MB，配额和硬限额均为 9766 MB。系统盘与 S3FS 对象存储分别记录。清理后的对象上传仍返回 `XMinioAdminBucketQuotaExceeded`；因此尚未确认对象存储恢复写入。清理清单和结果保存在公司服务器本任务暂存中，本报告及精简清理证据同时保存到 Git。此后配额检查仅使用用户指定的 `quota -s`。

后续每次完整基准验收后，保留基线、最佳结果、当前运行及必要诊断证据，及时清理已被替代的大表和已验证持久副本对应的本地回读文件。

另清理 16 个已验证持久副本的临时文件，共删除 4,279,418,880 字节实际分配空间，其中 322,867,200 字节是本轮完整回读时创建并释放的验证暂存。原有临时文件减少 3,956,551,680 字节。两份未压缩清单已按完整逻辑 SHA-256 核对，与保留的持久副本一致，均已删除。详见 [暂存清理证据](2026-10-14-szse-model328-four-minute-performance-evidence/cleanup-hot-files-result.json) 和 [完整逻辑核验](2026-10-14-szse-model328-four-minute-performance-evidence/cleanup-expanded-manifests-result.json)。

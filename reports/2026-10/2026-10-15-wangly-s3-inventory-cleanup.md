# 2026-10-15 wangly S3FS 全量研究目录盘点与清理

截至北京时间 **13:50:16**，本任务累计删除 **2,623 个对象、13,156,618,812 字节（13.157 GB）**。同期其他任务有独立完成回执的清理合计 150.433 GB；去重后，当日这些任务共删除 **13,669 个对象、163,589,861,783 字节（163.590 GB）**。这些是确认删除的逻辑字节，不能冒充实时可用空间。

**持久写入仍未恢复。** 13:50:16 实际上传 1 KiB 新对象仍返回 `XMinioAdminBucketQuotaExceeded`，未进入回读成功状态；探针对象和本地临时文件均已确认不存在。此后另一个订单释放任务仍在推进，报告固定使用上述时点，不计入未完成日期或推测容量。

盘点覆盖 **53 个登记的研究范围**，按对象键合并、检查身份冲突并扣除已完成删除回执后，剩余观察为 **193,538 个对象、706,566,490,703 字节（706.566 GB）**。这不含整体保护、未逐包枚举的 Python 环境；账户接口给出的环境容量另为约 5.70 GB。研究材料本身已超过 500 GB 硬配额，因此仅删除已确认冗余仍不足以恢复写入。

**14:09:02 复测仍然拒写**：新的 1 KiB 普通对象上传再次返回同一配额错误，目标和本地临时文件均不存在。[复测原始记录](2026-10-15-wangly-s3-inventory-cleanup-evidence/write-probe-closing.json)单独保存；目录统计及删除汇总仍以 13:50 的固定回执集合为准。

## 删除的具体材料

| 执行范围 | 对象数 | 逻辑字节 | 依据与保留材料 |
| --- | ---: | ---: | --- |
| 本任务第一批重复副本 | 1,131 | 9,454,923,200 | 完整 SHA-256 相同，311 个保留来源 |
| 本任务第二批重复、淘汰中间数据及旧探针 | 343 | 1,647,459,740 | 重复副本保留完整来源；32 个 R09 DDB 中间文件淘汰，最终矩阵与 R12 完整相同 |
| 本任务第三批历史试验副本 | 489 | 1,357,623,928 | 完整 SHA-256 相同，138 个保留来源 |
| 本任务末轮历史副本 | 660 | 696,611,944 | 旧校准试验、旧性能与单日试验重复文件，删除前后完整回读来源 |
| 其他任务：预测导出 | 2 | 3,131,347,812 | 保留完整 checkpoint，CSV 字节重建与 Parquet 完整哈希通过 |
| 其他任务：F40 加工缓存 | 548 | 106,345,738,240 | 原始恢复包与映射保留，601 日来源身份核对，单日完整重建证明 |
| 其他任务：已完成订单释放 41 日 | 10,496 | 40,956,156,919 | 读取持久完成回执，证书哈希、目标集合和字节绑定一致；本任务没有删除生产目录 |
| 合计 | 13,669 | 163,589,861,783 | 各批目标集合不重叠 |

此前各批细节见[重复副本清理](2026-10-15-wangly-s3-duplicate-cleanup.md)、[中间数据清理](2026-10-15-wangly-s3-intermediate-cleanup.md)、[历史副本清理](2026-10-15-wangly-s3-historical-duplicate-cleanup.md)与[存储用途及审计保留](2026-10-15-wangly-audit-retention.md)。系统 `/tmp` 清理不计入 S3；此前日期的清理也不重复计数。

## 占用原因与保留边界

剩余三大研究目录为模型 328 **365.275 GB**、结构校准 **239.379 GB**、机械撤单历史 **85.828 GB**，合计约 690.48 GB。模型运行的大量逐订单组件、约 27.69 GB 的已验收日大清单及约 42.56 GB 的遥测是主要增长来源；模型数值矩阵本身不能代表整个运行目录。校准目录还保有原始来源包、充分统计量、阶段材料和恢复所需缓存；机械撤单包含正式历史产物及复用日包。

这些用途决定了不能把 `cache`、`tmp`、旧日期或“大文件”直接当作垃圾。逐订单明细在完整日签收后按另一个任务的释放规则到期处理，原始科学验收和因子结果保留；当前未完成日期不纳入。本文不把已到期订单明细描述为有相同副本，恢复它们需要从原始输入另行重算。R09 的淘汰中间文件也不承诺原字节恢复。

本次完整观察中，排除保护集合、已有恢复来源及归属不明对象后，已没有尚未处理的等长同 ETag 重复候选；ETag 仅用于筛选，实际删除依赖完整 SHA-256。一个 730 字节的 C3.3 `DETAIL_RETENTION.json` 缺少 UID、mode，继续保留。六个正式索引、已封存结果、参数、输入依赖、当前基准、原始恢复包和 Python 环境继续保护。其余唯一材料不能据本次元数据盘点判定“以后不会再用”。

## 覆盖与核验方法

从桶根浅层列举开始，随后只扫描登记的任务前缀，未执行整个桶的递归统计命令。53 个范围由普通 S3 分页、分层目录列举和原生客户端的完整返回共同覆盖；父子范围、分页哈希、对象键唯一性、字节数及 ETag 冲突都通过离线核对。直接 API 与原生客户端曾对同一生产日期 313 个对象核对一致。

对五个慢目录，完整列举包含该目录的更宽键前缀，再按原目录边界过滤；保留原始完整响应与游标，闭合全部 9,906 个对象、48,115,883,733 字节，不把超时或空响应当作目录为空。整个结果是分时观察与已完成回执的合并，**不是原子时点桶快照，也不是 MinIO 物理计费空间**。

最终交叉检查确认前七份清理回执的 **3,173 个目标全部不存在，766 个保留来源身份不变**，六个正式索引的对象身份和链接目标不变，生产 input-preflight 身份不变，607 条输入引用均未命中本任务删除目标。另一个订单释放任务的 41 日证书按独立完成回执核算，10,496 个目标均与全量清单一致并扣除，不混入本任务执行数量。

桶根两份工具源码、零字节旧标记、`home/` 影子目录和目录标记保留；`outputs/sirui/` 根两份小型查询日志共 393 字节保留。正式索引单独读取，Python 环境整体保护，没有为了节省少量空间删除工具或破坏运行环境。

## 配额与程序运行

13:50 的账户接口仍报 **877,770,272,859 字节、251,792 个对象**，硬配额为 **500,000,000,000 字节**。该账面数与分时列举和已确认删除不一致，本次没有权限范围内的证据解释 MinIO 内部何时更新。实际写入失败和仍大于 500 GB 的研究材料共同证明问题尚未解除，不能只归因于统计延迟。

系统 ext4 配额为 **4036M / 9766M**，与 S3 配额分别核对；`quota` 两条 tmpfs stat 提示原样保存在证据中。13:22 的依赖启动检查中，环境 Python 加 `-S` 在 0.011 秒启动，正常入口 2.990 秒进入脚本、4.190 秒加载 NumPy；随后等待超过 40 秒，未到 pandas 完成标记，记录到 FUSE 请求及页面等待。只终止本次检查子进程，不能由此判断依赖包损坏，亦不能宣称研究程序已恢复正常。没有启动 SQL、训练、生产续算或四分钟验收。

## 代码、资源与证据

末轮和最终核验使用已提交、推送并同步到 wangly main 的 `d8145c200e29f05ff8d8800252299f3fbc384144`。本次分页工具相关检查在 Windows 通过 41 项；Linux 基础解释器此前通过 27 项。末轮 guard 退出码 0，耗时 **181.745 秒**，CPU 约 **0.156 核**，内存峰值 **57,323,520 字节**，swap 为零；按确认删除逻辑字节除完整命令时长约 **3.833 MB/s**，这不是网络读取吞吐。完整内容读取和删除串行，元数据最多四路；该阶段为 IO 等待主导。最终交叉检查 guard 退出码 0，耗时 3.517 秒，内存峰值 118,947,840 字节。

没有修改配额、账户、服务、挂载或 MinIO 内部文件，没有切换账户或桶，没有发送消息给 IT，也没有中断其他任务。另一清理任务仍运行，其后续释放量不由本报告代报。

证据见[汇总](2026-10-15-wangly-s3-inventory-cleanup-evidence/summary.json)和[完整元数据包](2026-10-15-wangly-s3-inventory-cleanup-evidence/metadata.tar.gz)。包内包含全部覆盖证据、固定计划、恢复映射、回执、账户与写入探针、保护核验、实际 guard、离线复核程序、`manifest.json`、逐成员 SHA-256 及 `RESTORE.md`。包 SHA-256 为 `507acf50a56a90c406034cba52e14a6d7ad830dc88a160db6979bfcb8325f42b`，共 21,683,366 字节；行情、订单和因子正文未导出服务器。

## 53 个研究范围的剩余观察

对象数包含零字节目录标记；容量单位为字节。全部范围的闭合核对通过，表中数值已扣除本报告固定时点的完成回执。

| 研究范围 | 对象数 | 逻辑字节 |
| --- | ---: | ---: |
| `published/szse-model328-factor-bank/` | 105,151 | 365,275,462,116 |
| `published/structural-calibration-grouped-v1/` | 29,233 | 239,378,929,806 |
| `published/mechanical-cancel-prescreen/` | 24,200 | 85,827,792,447 |
| `published/grouped-calibration-precheck/` | 6,162 | 8,130,108,687 |
| `published/old-factor-binding-regression/` | 411 | 2,191,414,284 |
| `published/open5m-depth-match/` | 4,592 | 1,846,633,479 |
| `published/open5m-cancel-phase-directions/` | 7,278 | 1,057,863,124 |
| `published/open5m-cancel-phase-2024-2026q2/` | 5,526 | 952,724,350 |
| `cleanup-archives/` | 72 | 635,705,545 |
| `published/c7-exact-depth-pattern/` | 4,465 | 481,908,917 |
| `published/label-soft-compression-c/` | 615 | 298,041,699 |
| `code-archives/` | 10 | 193,881,999 |
| `algobench/` | 909 | 186,010,633 |
| `published/open5m-order-qty-distribution/` | 3,040 | 58,627,523 |
| `published/grouped-kernel-parameter-table/` | 630 | 24,141,951 |
| `scratch/sirui/open5m-order-qty-distribution/` | 7 | 17,784,517 |
| `environment/` | 30 | 5,001,419 |
| `published/calibration-storage-cleanup/` | 62 | 2,116,522 |
| `storage-cleanup/` | 14 | 881,453 |
| `published/grouped-kernel-calibration/` | 169 | 565,471 |
| `doris-query-shapes-20261009T071158Z/` | 75 | 240,904 |
| `open5m-cancel-phase-benchmark-20260630-16f3b1e20dd8-20260905T114244Z/` | 19 | 204,129 |
| `open5m-cancel-phase-30s-20260630-c0cd21bf2334-20260905T121118Z/` | 18 | 72,074 |
| `open5m-cancel-phase-benchmark-20260630-6257c2aa82ef-20260905T113259Z/` | 17 | 67,796 |
| `open5m-cancel-phase-30s-20260630-c0cd21bf2334-20260905T121009Z/` | 17 | 67,209 |
| `open5m-cancel-phase-30s-20260630-593bda452989-20260905T120102Z/` | 18 | 67,196 |
| `open5m-cancel-phase-benchmark-20260630-db405a9cd117-20260905T113735Z/` | 17 | 67,066 |
| `published/open5m-order-qty-distribution-canary/` | 24 | 46,049 |
| `published/open5m-order-qty-distribution-preflight/` | 7 | 41,283 |
| `acceptance/` | 39 | 13,016 |
| `open5m-cancel-phase-benchmark-20260630-b55d89e2d1b3-20260905T113108Z/` | 8 | 3,694 |
| `diagnostics/` | 10 | 3,615 |
| `published/c33-cross-stock-prescreen/` | 1 | 730 |
| `published/acceptance/` | 1 | 0 |
| `published/old-factor-readiness-grouped-v1/` | 1 | 0 |
| `scratch/sirui/c7-exact-depth-pattern/` | 20 | 0 |
| `scratch/sirui/grouped-kernel-calibration/` | 10 | 0 |
| `scratch/sirui/grouped-kernel-parameter-table/` | 3 | 0 |
| `scratch/sirui/guard-tmp/` | 1 | 0 |
| `scratch/sirui/locks/` | 2 | 0 |
| `scratch/sirui/mechanical-cancel-prescreen/` | 621 | 0 |
| `scratch/sirui/old-factor-binding-regression/` | 2 | 0 |
| `scratch/sirui/open5m-cancel-phase-2024-2026q2-e4f11f940374-20260905T122117Z/` | 1 | 0 |
| `scratch/sirui/open5m-cancel-phase-30s-20260630-593bda452989-20260905T120102Z/` | 1 | 0 |
| `scratch/sirui/open5m-cancel-phase-30s-20260630-c0cd21bf2334-20260905T121009Z/` | 1 | 0 |
| `scratch/sirui/open5m-cancel-phase-30s-20260630-c0cd21bf2334-20260905T121118Z/` | 1 | 0 |
| `scratch/sirui/open5m-cancel-phase-benchmark-20260630-16f3b1e20dd8-20260905T114244Z/` | 1 | 0 |
| `scratch/sirui/open5m-cancel-phase-benchmark-20260630-6257c2aa82ef-20260905T113259Z/` | 1 | 0 |
| `scratch/sirui/open5m-cancel-phase-benchmark-20260630-db405a9cd117-20260905T113735Z/` | 1 | 0 |
| `scratch/sirui/open5m-cancel-phase-directions/` | 2 | 0 |
| `scratch/sirui/open5m-depth-match/` | 7 | 0 |
| `scratch/sirui/structural-calibration-grouped-v1/` | 1 | 0 |
| `scratch/sirui/szse-model328-factor-bank/` | 14 | 0 |

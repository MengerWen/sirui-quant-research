# 2026-10-12 深市定参完成后的存储清理

601 日结构定标完成并封存后，已清理 wangly 账户下本任务的临时材料和历史测速副本。此次删除 17 个 `/tmp` 文件或目录中的 **153,031 个普通文件**，回收 **9.637 GiB，约 9.64 GiB 的 tmpfs 分配空间**；另删除 S3 上 **16 个相同数据副本**，扣除恢复归档、审计材料及元数据预留后，S3 逻辑占用净减少至少 **0.491 GiB，约 0.49 GiB**。

正式结果、三段定标来源、核参数表和 R19 输入保留。2026-10-12 10:40 北京时间复核，正式结果的 **2,433 个封存文件**全部通过哈希检查，正式入口与参数哈希未变化。全部 **139 条累计恢复索引**对应的 **40 个保留来源文件**也已通过完整文件哈希检查。

## 检查范围与删除条件

本轮承接 [10 月 10 日清理记录](2026-10-10-calibration-storage-cleanup.md)，检查本次定标、剩余阶段优化、最终验收和测速产生的服务器材料。执行账户为 `wangly`，uid `1007`，主机 `dataserver-2`，通过 `sirui-server-wangly` 登录。核对历史输出登记、正式封存与运行结束证据后，逐项检查文件大小、完整 SHA-256、属主、文件系统和进程引用。

删除前检查进程命令、cwd、exe、映射与打开文件，保留正在使用的路径；删除前再次核对目标与恢复来源。相同数据按完整内容比较，未用日期、文件名或计算退出状态判断冗余。只删除本任务登记的目标，保留其他任务的文件与未提交源码。

本轮存储操作使用已发布的清理工具，在 wangly 的 `main` 运行；未发 Doris SQL，未启动因子库重算、训练或就绪试算。wenjie 的结果和环境未纳入本轮删除范围。

## 存储账目

| 项目 | 字节 | 口径 |
| --- | ---: | --- |
| 删除的 tmpfs 普通文件 | 10,027,545,976 | 文件逻辑大小，9.339 GiB |
| 回收的 tmpfs 普通文件分配空间 | **10,348,130,304** | `st_blocks × 512`，**9.637 GiB** |
| 删除的 S3 历史测速副本 | **813,358,116** | 对象逻辑大小，0.758 GiB |
| 新增恢复归档和审计目录 | −285,403,817 | 全目录文件逻辑大小快照 |
| 新增三个恢复索引 | −7,249 | `PRUNED_DUPLICATE_FILES.json` |
| 最终账目、校验清单与元数据预留 | −1,048,576 | 实际追加文件为 10,579 字节，余量仍扣除 |
| **S3 净减少下界** | **526,898,474** | **0.491 GiB** |

tmpfs 已核对 153,031 个不同 inode，无硬链接重复计量。S3FS 的 `df` 容量为合成值，因此 S3 只按具体文件的逻辑字节记账，不据此宣称后台物理容量或管理员配额已释放。tmpfs、S3 和 ext4 分别计量。

wangly 的 ext4 quota 在删除前为 2,786,452 KiB，最终为 2,786,588 KiB，账户限额为 10,000,000 KiB，剩余约 **6.88 GiB**。这轮主要回收 tmpfs 和 S3，未产生可申报的 ext4 配额净回收。共享 `/tmp` 最终可用 271,889,465,344 字节；其他任务会改变总量，因此回收量以已删除文件的分配空间为准。

此前 10 月 10 日的 123 个 S3 副本清理和至少 7.621 GiB 净减少属于上一轮，未重复计入本轮。

## 临时材料逐项清理

以下路径均在 `/tmp/` 下。表中记录普通文件数量及分配空间；所有目标在最终复查时均已不存在。

| 文件或目录名 | 普通文件数 | 分配 MiB | 内容及处理 |
| --- | ---: | ---: | --- |
| `wangly-structural-resume-full-601d-exact-20261011T1209Z` | 1 | 0.01 | 最终续算进度；归档 |
| `wangly-launch-full-601d-exact-20261011T1209Z.log` | 1 | <0.01 | 启动日志；归档 |
| `wangly-layered-reuse-acceptance-20261011T1210Z` | 886 | 7.03 | 分层复用验收的测试输出及 Numba 缓存；归档 |
| `wangly-exact-date-quantile-linux-20261011T1205Z` | 140 | 1.47 | 日期分位数验收的测试输出及缓存；归档 |
| `wangly-structural-resume-full-601d-remaining-20261011T0927Z` | 1 | <0.01 | 剩余阶段进度；归档 |
| `wangly-full-601d-remaining-20261011T0927Z-launcher.log` | 1 | <0.01 | 剩余阶段启动日志；归档 |
| `wangly-remaining-stage-acceptance-20261011T0910Z` | 11,709 | 778.63 | baseline、results、r2/r5/r6/r7/r8 输出和字节码缓存；按内容去重归档 |
| `wangly-grouped-formal-full-601d-20261010T1330Z` | 128,095 | 8,382.33 | 128,080 个已解包缓存文件引用持久归档恢复；其余普通文件归档 |
| `wangly-grouped-formal-full-601d-20261010T1325Z` | 169 | 0.97 | 启动前检查与进度材料；归档 |
| `wangly-normal-60s-f010bbbc-20261010T1035Z` | 8,793 | 594.53 | 已退出任务使用的临时 site-packages 副本；归档，保留规范 Python 环境 |
| `wangly-global-estimate-summary-12b3ef2b.tar` | 1 | 0.10 | 历史测速摘要包；归档 |
| `wangly-collection-overlap-summary-bd174420.tar` | 1 | 0.12 | 集合复用摘要包；归档 |
| `wangly-f40-pipeline-summary-bd174420.tar` | 1 | 12.25 | F40 流水线摘要包；归档 |
| `wangly-action-projection-summary-c3b70dc9-20261010.tar` | 1 | 0.09 | action projection 摘要包；归档 |
| `wangly-structural-normal-3184ee9f-20261010` | 3,229 | 91.21 | 已退出任务的字节码缓存；归档 |
| `wangly-old-factor-parameters-b1e88253-full` | 1 | <0.01 | 已结束发布进度；归档 |
| `wangly-old-factor-parameters-b1e88253-canary` | 1 | <0.01 | 已结束发布进度；归档 |

128,080 个缓存文件共 8,526,868,040 逻辑字节，对应 **45 个日期，2024-12-26 至 2025-03-07**。已逐个核对持久归档、归档成员和临时文件的哈希，确认可从原定标来源恢复；主要内容为准备后的 episode Parquet，持久缓存及其 manifest 保留。

其他普通文件按完整 SHA-256 合并为 **12,091 个归档成员**。删除前重新读取归档，逐成员核对内容哈希。另删除 **75 个导航链接**，在清单保留原链接目标，其中 10 个指向持久 episode 缓存的链接只删链接本身；删除 **1 个已退出进程的 IPC socket**，核对其未登记在 `/proc/net/unix`。持久目标未删除。

## 历史测速数据去重

正式验收后检查此前完整保留的四个基准目录。数据候选清单为 44 个文件、1,922,955,570 字节；去重工具对满足大小门槛的 34 个候选计算完整哈希，删除其中 16 个相同副本。各次计时、配置、日志、验收及不同内容的数据继续保留。

| 运行目录 | 删除文件数 | 删除逻辑字节 | 处理 |
| --- | ---: | ---: | --- |
| `best-pressure-702325e9-20261010T1245Z` | 0 | 0 | 保留压力日结果及 canonical 数据来源 |
| `final-canary-01c81273-20261010T0920Z` | 1 | 242,114,560 | 重复压力日 `f40_sources.tar`，映射至保留来源 |
| `normal-60s-702325e9-20261010T1130Z` | 3 | 376,066,578 | 重复 `day_pack.arrow` 及两个 `f40_sources.tar` |
| `normal-60s-53d56dfe-20261010T1200Z` | 12 | 195,176,978 | 重复 `day_pack.arrow` 及 11 个 `f40_sources.tar.part-*` |
| **合计** | **16** | **813,358,116** | 三个目录写入恢复索引 |

上述目录均位于 wangly 的 `published/structural-calibration-grouped-v1`。每条删除记录保存原路径、大小、完整哈希和保留来源；执行后再次核对保留副本。全部 28 个累计恢复索引共 139 条引用、40 个唯一来源，来源路径及 SHA-256 均复核通过。复现历史目录的原发布清单时，先按索引向新目录恢复文件，再核对原清单。

此外删除 **11 个空运行根目录，共 13 个空目录**：结构定标 scratch 的 9 个根目录（其中 2 个各有一个空子目录），以及两次已结束启动的 readiness 空根目录。普通文件字节为 0，未将空目录计为数据容量回收。

## 保留成果与完整性

以下路径在 `/home/wangly/hdd-store/outputs/sirui/published/` 下继续保留：

| 路径 | 保留原因 |
| --- | --- |
| `structural-calibration-grouped-v1/full-601d-exact-20261011T1209Z` | 最终 601 日结构参数、运行参数、验收与封存证据 |
| `structural-calibration-grouped-v1/full-601d-remaining-20261011T0927Z/calibration` | 最终结果依赖的剩余阶段定标来源 |
| `structural-calibration-grouped-v1/full-601d-20261010T1330Z/calibration` | 最终结果依赖的原始定标来源及 45 日 episode 归档 |
| `grouped-kernel-parameter-table/full-601d-b1e88253-20261010T0145Z/table` | 固定核参数输入 |
| `old-factor-binding-regression/regression-20260422-v2-20261010T0213Z/inputs` | R19 参数及核对输入 |

正式入口 `/home/wangly/hdd-store/outputs/sirui/formal-results/structural-parameters-grouped-v1` 仍指向最终运行目录。规范 Python 环境、ext4 运行仓库、GitHub transport、SSH 和 VS Code 组件保留。

| 复核对象 | SHA-256 |
| --- | --- |
| 正式封存文件 `SEALED.json` | `783289276023960a4340d9f584592fb57d5fc063f4d41b45010137afbd9a41a2` |
| 正式 2,433 文件清单 | `75b491a12d8cc5292647081fd0e89b585c0904be08da0c4641e82e7d6f15633d` |
| `runtime_parameters_v2.json` | `b9571e893fe92a514731dcfbd73c2ac9a976391122b62a63777d59959fcd5461` |
| 核参数表 `manifest.json` | `ee9d01e99e606e946c00f28e7bceef98a4efcee300ccfd3367310017b512d6f7` |
| R19 `runtime_parameters.json` | `d7d50a0d5535ba8ef4536720985e468b7f721bc439ba8b3a21f04e94580637cc` |

2,433 项封存检查覆盖参数、验收、来源与 receipt 元数据；科学原始数组继续保留在服务器。此次对删除缓存涉及的 45 个原归档另外执行了完整包及全部成员哈希检查。

## 恢复材料与审计证据

服务器恢复目录：

`/home/wangly/hdd-store/outputs/sirui/cleanup-archives/terminal-601d-20261012T0157Z`

| 材料 | 大小 | SHA-256 |
| --- | ---: | --- |
| `hot-files.tar.gz` | 272,056,845 字节 | `7687776934faf658c16cef473f427c63bb60c8789414dd382fce6bac5878e472` |
| `plan.json.gz` | 13,082,847 字节 | `513ff9873b940fc6c2739ce92ff28a72266ca08f186d25cc1962fc9bce768eb1` |
| 解压后的恢复清单 `plan.json` | 142,575,082 字节 | `cdf9e8dcd24ffb7ca645500b7e0261d257dbe01d3dc9adb30f97ae00581bb3e1` |

恢复前先核对 `SHA256SUMS`；解压清单后按 `compressed-plan.json` 核对原清单哈希。普通文件按 `archive_member` 从恢复包取回；`retained_source` 文件从清单登记的持久归档成员取回，先核对包与成员哈希。只向新目录恢复，映射并核对链接目标后重建导航链接。IPC socket 没有可恢复的数据内容。

恢复包与完整清单保留在服务器。59 个小型审计文件已传回本地，每个文件均核对传输前后大小和 SHA-256。主要证据：

- [逐路径统计](2026-10-12-calibration-storage-cleanup-evidence/per-root-summary.json)、[临时材料删除回执](2026-10-12-calibration-storage-cleanup-evidence/cleanup-receipt.json)、[inode 与分配空间核对](2026-10-12-calibration-storage-cleanup-evidence/allocation-before.json)。
- [历史测速删除回执](2026-10-12-calibration-storage-cleanup-evidence/benchmarks-deletion-receipt.json)、[累计恢复来源检查](2026-10-12-calibration-storage-cleanup-evidence/restore-index-verification.json)及其 [哈希检查日志](2026-10-12-calibration-storage-cleanup-evidence/restore-check.log)。
- [最终结果与存储复核](2026-10-12-calibration-storage-cleanup-evidence/final-verification.json)、[存储账目](2026-10-12-calibration-storage-cleanup-evidence/storage-accounting.json)、[guard 退出检查](2026-10-12-calibration-storage-cleanup-evidence/control-final-verification.json)、[传输哈希回执](2026-10-12-calibration-storage-cleanup-evidence/TRANSFER.json)。

## 代码版本与执行验证

科学结果仍对应业务版本 `dba0d3a01b1548e81fc247c7560d3c40896a3fe3`。本轮清理工具最终发布版本为 `7997b63b1bdd38955cdf0a96f0daa1d4bbb0f481`；已分别核对本地提交、GitHub main 包含该提交、wangly 拉取到该提交，以及服务器 `main` 工作区清洁。报告入库另行提交，不改变科学结果版本。

Linux 通过 19 项测试，覆盖路径、属主、进程引用、链接、归档和成员哈希、来源身份、删除前变更、恢复映射及正式结果保护边界。Windows 通过 9 项，10 项 Linux 专用检查跳过。服务器 [测试日志](2026-10-12-calibration-storage-cleanup-evidence/benchmark-tests.log)保存了实际结果。

计划、归档删除、测速去重和最终哈希检查均通过 guard 执行，CPU 配额 200%，内存上限 32 GiB。临时材料计划和执行的实测内存峰值分别约 8.55、9.02 GiB；最终执行均为 exit 0，未出现 OOM kill。最终核对本轮 guard scope 和相关定时器均已退出，没有留下监控自动任务。

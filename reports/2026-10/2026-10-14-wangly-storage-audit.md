# 2026-10-14 wangly 服务器与对象存储清理排查

已核实执行的删除、实际回收量与保留项见[清理结果](2026-10-14-wangly-storage-cleanup.md)。本页及其证据保留为清理前快照。

本轮重点检查 wangly（dataserver-2，UID 1007），截至北京时间 2026-10-14 21:51。**没有删除文件，没有恢复 601 日生产计算，也没有修改或同步服务器源码。**

目前最明确的回收方向有三项，空间口径分别计算：

| 优先事项 | 已测量大小 | 判断 |
| --- | ---: | --- |
| 对象存储中的重复大表线索 | **3,905,419,325 字节，3.637 GiB** | 265 组大小、etag 相同的大对象，按每组保留一份估算有 527 份额外副本；尚未完成完整 SHA-256 校验，不能当作已确认可删量 |
| 两次失败运行的热暂存 | **17,565,925,376 字节，16.360 GiB** | 无运行引用；需要先保留失败证据、核对完整恢复来源，存在唯一材料时须归档回读后再删 |
| 一个多余的 VS Code 旧版本 | **670,715,904 字节，0.625 GiB** | 已检查版本、属主、文件系统、占用稳定性和运行引用；保留最新版本及上一版回退版本后，可列入下一次清理白名单 |

tmpfs、ext4 和 S3 不相加成一个“可释放磁盘空间”。清理前两类本地文件不会解除对象存储的桶配额限制。

## 当前空间状况

| 存储 | 实测 | 含义 |
| --- | --- | --- |
| wangly 系统盘 ext4 | 21:23 精确用户配额：已用 3,589,738,496 字节，剩余 6,650,261,504 字节，约 **6.194 GiB** | 21:51 再次执行 quota -s 为 3424M / 9766M，inode 41826；暂未低于项目 3 GiB 日常预留目标 |
| wangly 的 /tmp | 21:23 个人使用量 22,756,274,176 字节，约 **21.193 GiB** | tmpfs 占用计入内存资源；该账户其他任务随后仍在清理，不能把这个早期快照当成最终用量 |
| wangly 的 /dev/shm | 21:23 个人使用量 61,440 字节 | 没有值得冒险回收的大量空间 |
| 对象存储 | 按指定任务前缀统计对象逻辑字节 | S3FS 的 df 容量是合成值；本轮未取得可确认的桶总占用、硬配额或后台物理回收量 |

quota -s 返回 0，同时有两条 Cannot stat() mounted device tmpfs 报错。因此它只用于上述系统盘判断，不能据此声称 /tmp 和 /dev/shm 已由该命令完整核验。21:23 的精确值另由只读配额接口取得；两种检查的原始记录均保存在证据中。

[最新基准清理记录](2026-10-14-szse-model328-benchmark-storage-cleanup.md)已记载删除 15,114,028,680 字节、约 14.08 GiB 的旧日桶对象，但之后上传仍报 XMinioAdminBucketQuotaExceeded。本轮没有重复计算该回收量，也没有以新写入测试桶是否恢复。

## 可以优先安排的系统盘清理

精确候选路径：

`/home/wangly/.vscode-server/cli/servers/Stable-07f806f999227108933c2e30515b26eecc1fda74`

这是 VS Code **1.140.0**，分配空间 670,715,904 字节。普通文件检查为 UID 1007，设备号 2178，目录不是符号链接；前后占用一致，文件最新修改时间仍在 9 月。21:43 复用仓库的 `cleanup_calibration_storage.no_references` 检查通过，覆盖命令参数、cwd、exe、打开文件和映射，并按原有规则处理不可直接读取的登录/用户管理进程。

保留：

- `Stable-7baac39ec3ca969dab74ac12c097f6a486e46593`：1.141.1。
- `Stable-2a59476c9bfcb90b3ddc372c36762471b7dfad1c`：1.141.0，回退版本。
- 正在使用的根目录 CLI `/home/wangly/.vscode-server/code-645f29cc3176500b4b5762ba887cf2a7f0ffdf2c`。
- IDE 的 User、workspace/globalStorage、会话、配置和状态数据库。

wangly 没有发现类似 wenjie 的大体积 obsolete ChatGPT 扩展或 VSIX 安装包。不能把 wenjie 的清理收益套用到 wangly。

## 两份失败暂存：量大，但先处理证据和恢复

| 绝对路径 | 普通文件数 | 分配字节 | 主要内容 |
| --- | ---: | ---: | --- |
| `/tmp/wangly-szse-model328-baseline-20260113-1cca10f9-r01` | 11,808 | 8,784,441,344 | Arrow 约 6.275 GB、Parquet 约 2.509 GB，以及失败记录 |
| `/tmp/wangly-szse-model328-full-601d-20261012T1345Z` | 7,035 | 8,781,484,032 | Arrow 约 8.779 GB，包括约 2.208 GB 和 1.311 GB 的 F40 候选文件，以及资格验收、失败记录 |

两者都保留了 hot_staging_byte_limit 失败记录，限制为 8,589,934,592 字节。后一次是 13:45 启动的失败尝试，与仍需保留的 14:20 生产运行不同；已有生产启动报告确认前一次没有接受正式生产日期。

21:38 检查两处目录和普通文件均属 UID 1007、位于同一 tmpfs 设备，未发现跨文件系统文件；21:43 严格运行引用检查通过。它们不应继续常驻热内存，但**“没有运行引用”不等于“已有完整持久副本”**：当前尚未逐文件证明 Arrow 片段可从已保留材料恢复。

后续删除条件是：保留失败原因、配置、代码版本、资格验收和必要样本；对其余文件逐项证明有完整保留来源，或先归档并回读验证。不能仅因持久目录里存在部分 Parquet，就把整份热目录当成已备份。

## 对象存储：先核实同内容副本

完整列举了以下四个旧运行。它们均位于：

`/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/`

| 运行目录 | 对象数 | 逻辑字节 |
| --- | ---: | ---: |
| baseline-20260113-1cca10f9-r01 | 462 | 2,425,331,107 |
| baseline-20260422-1cca10f9-r01 | 505 | 2,255,031,621 |
| optimized-20260422-8a188a19-r01 | 504 | 2,255,747,657 |
| optimized-20260422-bb09717e-r01 | 504 | 2,255,713,949 |
| 合计 | 1,975 | **9,191,824,334，8.561 GiB** |

对象数包含零字节目录标记。上述总量是四个运行的占用，**不是建议把四个目录整体删除**。

对其中至少 1 MiB 的对象按大小和 etag 分组，发现 265 组重复线索，额外副本 527 份、3,905,419,325 字节。etag 可能是分段上传标记，不能代替完整 SHA-256；不同代码版本的整份运行也不能仅凭日期相同认定科学结果一致。

下一次清理应优先保留两份基线和所需 canonical 来源，只对经完整哈希核实的大表副本生成逐对象白名单。保留各次配置、面板、清单、回执、耗时及资源证据；为被去重的对象建立恢复索引，注明恢复后才能重新验证原发布清单。实际收益以白名单及删除后的对象复查为准，不能承诺一定释放全部 3.637 GiB。

已有 `scripts/cleanup_calibration_storage.py` 提供 `digest`、`checked_stat`、`no_references`、`verify_row` 和恢复索引模式。但它的计划、执行入口明确限定 10 月 10 日 structural-calibration 路径，**不能直接拿来删除本轮 model328 目录**。本轮只复用只读引用检查，没有调用其计划执行或删除入口；后续如扩展清理能力，应先按项目要求完成函数级复用评核和范围测试。

## 必须保留的材料

| 对象 | 保留原因 |
| --- | --- |
| `full-601d-20261012T1420Z` 的持久输出 | 271 个已验收日、暂停断点、来源回执、科学审计和后续续算材料 |
| `/tmp/wangly-szse-model328-full-601d-20261012T1420Z`，约 78.32 MiB | 2025-02-17 未完成发布，以及 2024-04-02 局部缺口仍须处理 |
| `/tmp/wangly-szse-model328-preparation-20261012T0328Z`，约 769.91 MiB | 实际 site-packages/JIT 运行环境；21:38 有 python3.14 进程映射其动态库 |
| `perf-20251118-20261014T0235Z` 的热目录与持久结果 | 当前优化任务的基线、最佳结果、失败记录和诊断，仍在变化 |
| `structural-calibration-grouped-v1/full-601d-exact-20261011T1209Z` | 最终结构参数和封存结果；本轮重新读取正式入口确认仍指向此处 |
| `structural-calibration-grouped-v1/full-601d-remaining-20261011T0927Z/calibration`、`full-601d-20261010T1330Z/calibration` | 最终结果的两段科学来源及原始归档，历史恢复索引仍可能引用 |
| `grouped-kernel-parameter-table/full-601d-b1e88253-20261010T0145Z/table` | 冻结核参数表；正式入口指向该目录 |
| `old-factor-binding-regression/regression-20260422-v2-20261010T0213Z/inputs` | R19 参数和对照输入 |
| c7、委托量分布、机械撤单的正式历史目录 | 重新读取正式入口确认仍被登记；日期早不能证明失效 |
| `outputs/sirui/cleanup-archives`，约 0.592 GiB | 前次删除的恢复归档，继续保留 |
| 当前源码、Git、rql2_venv、.venvs/sirui、动态库、认证配置与 IDE 用户状态 | 运行、恢复或用户状态依赖 |

当前优化热目录在本轮快照间从约 4.23 GB 下降到 1.48 GB，说明同账户其他任务仍在清理。本轮没有执行这些删除，也不把这一变化计为本轮成果。

scratch 名称也不能用于判断容量：`scratch/sirui/szse-model328-factor-bank/` 完整列举仅 **43 字节**业务内容及目录标记；`scratch/sirui/structural-calibration-grouped-v1/` 只有目录标记；机械撤单 scratch 的 621 个对象均为零字节。清理这些目录几乎不释放容量。另一个委托量 scratch 约 17.0 MiB，也不是大头。

## 项目范围与未完成的容量统计

系统盘已完成 home 的单文件系统分层统计，主要占用为 .vscode-server 2.169 GB、.cursor-server 606.8 MB、源码仓库 362.4 MB、rql2_venv 328.5 MB。Cursor 仅发现一套服务版本；其约 201.7 MB 的 globalStorage 属于用户状态，保留。

对象层先浅列举桶顶层，确认有 .venvs、home、outputs、scratch；没有递归统计整个桶。随后按研究项目的 **53 个指定任务/类别前缀**分批检查，**43 个完成完整列举，10 个仍未得到完整容量**。另对四个旧 model328 运行完成了独立列举和重复元数据比对。

未完成容量统计的前缀为：

- outputs/sirui/algobench/
- published 下的 c7-exact-depth-pattern、grouped-calibration-precheck、mechanical-cancel-prescreen、open5m-cancel-phase-2024-2026q2、open5m-cancel-phase-directions、open5m-depth-match、open5m-order-qty-distribution、structural-calibration-grouped-v1、szse-model328-factor-bank（均为 outputs/sirui/published/ 下的完整类别）。

这些请求发生了读取超时或仅取得部分分页。证据中标记 complete=false，字节数只表示已读到的下界，**0 不表示目录为空**。不能据此报告对象存储已全量盘清，也不能判断这些目录全部不再需要。四个已完成的旧运行位于 model328 类别内部，与其父前缀不能重复相加。

对象存储的清理重点应继续放在已被替代运行的重复科学大表；正式 601 日结果、定参来源和恢复归档继续按依赖保护。若需要准确的全项目桶占用，应继续按独立运行和日期分批核算上述未完成前缀，不能扩大为整桶递归操作。

## 证据、执行边界与下一步

21:51 末次读取服务器源码为 main 的 `b7e30afd0d44440bb4bfef33aeb76ffab6f935be`，跟踪文件工作区清洁；没有遗留本轮标记的统计进程或 mc 子进程。[末次只读复查](2026-10-14-wangly-storage-audit-evidence/final-readonly-check.json)记录了版本、配额输出和进程退出检查。这是读取到的其他任务运行版本，本轮没有执行源码同步。

[候选白名单及条件](2026-10-14-wangly-storage-audit-evidence/cleanup-candidates.json)、[系统盘与热目录快照](2026-10-14-wangly-storage-audit-evidence/storage-snapshot.json)、[53 个对象前缀的统计及完整性标记](2026-10-14-wangly-storage-audit-evidence/object-prefix-inventory.json)、[重复线索汇总](2026-10-14-wangly-storage-audit-evidence/duplicate-summary.json)和[完整重复元数据](2026-10-14-wangly-storage-audit-evidence/duplicate-metadata.json.gz)均保存于仓库。gzip 中只有对象键、大小、etag、修改时间和分组，没有行情或因子数值。

实际删除前重查绝对路径、属主、文件系统、运行引用、增长及保留来源；研究材料须满足恢复或归档回读条件。执行后分别复查 ext4 配额、tmpfs 路径与分配量、S3 对象存在性和保留副本。当前候选的 delete_authorized 均为 false，本报告没有执行删除。

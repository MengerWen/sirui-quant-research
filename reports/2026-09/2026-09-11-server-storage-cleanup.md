# 2026-09-11 双服务器存储检查与清理

本次删除 **1,508 个既有文件或对象，共 84,439,789,146 字节（84.44 GB）**。扣除新增的远端审计文件和 wenjie 扫描证据包后，文件逻辑大小合计净减少 **84,423,089,743 字节（84.42 GB）**：对象存储净减少 36,701,694,704 字节，`/tmp` 减少 47,020,855,344 字节，系统盘文件净减少 700,539,695 字节。三类存储分别计量，不能解释为同一块硬盘增加了 84.42 GB 可用空间；系统盘的实时可用量还受其他任务影响。逐项计量见 `closure.json`。

| 账户 | 存储与内容 | 删除数量 | 删除字节 |
|---|---|---:|---:|
| wenjie | 对象存储：旧候选对暂存 Parquet | 740 | 1,408,284,574 |
| wenjie | ext4：pip HTTP 缓存、VS Code 插件安装包缓存 | 206 | 624,089,934 |
| wangly | 对象存储：C3.3 R07 未完成关系明细 | 508 | 35,307,593,824 |
| wangly | `/tmp`：机械撤单共享 bootstrap 数组、废弃历史投影 | 24 | 47,020,855,344 |
| wangly | ext4：pip HTTP 缓存 | 30 | 78,965,470 |

扫描遍历了两个账户各自的 home、所属 `/tmp` 文件以及整个对象存储桶。wenjie 检查 124,482 个本地常规文件、164,187 个对象存储枚举条目；wangly 检查 37,749 个本地常规文件、96,183 个对象存储枚举条目。没有扫描或清理其他账户、系统服务的数据。符号链接只记录目标，不沿链接跨目录删除。

对象存储枚举期间，wenjie 的条目大小合计约 287.22 GB，wangly 约 132.95 GB。这是枚举期间的逻辑大小统计：两台机器存在并行业务任务，扫描不是原子快照，也不是清理后的剩余容量。S3FS 返回的 64P 不代表真实桶配额。wenjie 全桶枚举耗时 1,129.4 秒；文件清单逐项保存在对应证据包中。

删除判断来自文件用途、终态记录、代码的恢复规则及实时引用检查，未按目录年龄或名字中含有 `scratch` 就直接删除。

**机械撤单临时数组和投影。** 单日入口每次都新建 `bootstrap.npy`，已有同名文件会直接拒绝启动；数组不是恢复入口。历史恢复通过验证过的持久日包重新建立 `history-projections`。本次删除的 16 个共享数组合计 45,189,257,216 字节，8 个旧 Arrow 投影合计 1,831,598,128 字节。相关单日任务均有 guard 结束记录；旧历史任务有非零退出记录，新历史任务已有 601 日完成及封存记录。正式日包、单日比较结果、旧历史任务的 118 个复用来源、日志、guard 和结果 JSON 均保留。

**C3.3 R07 的保留价值。** `c33-20260909-r07-144519` 的 `RESULT.json` 明确记录 `complete_business_run=false`、`correctness_passed=false`、`sealed=false`，业务退出码为 -15，scope 已 inactive。当前代码和配置没有引用该运行；日级恢复要求完整且正确性通过的结果，基准任务使用新运行根目录。因此这些不完整关系明细不能直接续算，也不能充当整日验收证据。

完整明细仍有查看格式、局部数值和排查历史问题的价值。本次各保留一个完整 Parquet 分片，共 **138,874,028 字节**，保留参考表、质量检查、性能记录、日志和全部原有小型审计文件。两个示例分片的 footer、列结构和行组元数据均可读，分别有 1,715,298 行和 1,058,487 行；它们只用于诊断，不具有完整总体覆盖或正确性验收含义。

其余 508 个分片已删除，释放 35.31 GB。原有 18 个保留对象的键、大小、ETag 和修改时间在删除前后完全一致。原 `PRESERVE_PROGRESS.json` 作为历史记录继续保留，新增 `DETAIL_RETENTION.json` 明确该目录当前仅保留诊断示例和审计材料，不能作为完整日或续算来源。

**wenjie 候选对暂存文件。** `.pair-candidate-staging` 下的 `.pair-<随机标识>.parquet` 由每次调用生成；`PairCandidateStore.close(remove_owned_staging=True)` 正常关闭时删除所属文件。本次明确列出了 740 个最后修改日期早于 2026-09-10、且未被进程引用的历史遗留对象。较新的 36 个对象全部保留，删除前后的对象身份未变。

**安装下载缓存。** pip HTTP 下载缓存和 VS Code `CachedExtensionVSIXs` 中的安装包可以重新下载。已安装扩展、Python 环境、动态库、源码、IDE 工作区记录和凭据文件均保留。删除前检查了账户进程的命令行、工作目录、打开文件和内存映射，没有候选文件正在被使用。

以下大目录保留。大小来自本次枚举，不能单凭体积较大或运行较早认定无用。

| 账户 | 目录或结果 | 大小约 GB | 保留依据 |
|---|---|---:|---|
| wenjie | `calibration-benchmarks/frozen-parameters-200-6cbeb48-r16` | 110.77 | R19 定标来源与支持事实，现有交接明确保留 |
| wenjie | `open5m_count_proxy_bank/open5m_full_history_20250102_20260630_20260808T205904CST_f80a443` | 45.22 | 5 分钟正式全历史结果，正式入口引用 |
| wenjie | `calibration-benchmarks/calibration-nine-l1regime200-d4ab0ca-r01` | 29.71 | F85/Z12 定标来源与验收依据 |
| wenjie | `open3m-fixed-history/...20260803T093900Z...405cfc8c` | 19.35 | 正式结果依赖的历史面板和标签 |
| wenjie | `open3m-directional/...20260805T164201Z_6a9a06c` | 9.38 | 正式研究结果，正式入口引用 |
| wenjie | `open3m-continuous-feasibility/...20260729T205508Z_a429f9f9` | 8.71 | 历史正式结果及运行依赖 |
| wenjie | 六通用核校准 scratch 候选归档 | 5.11 | 季度审计样本，已有明确保留合同 |
| wenjie | `ml-norf-performance-v2/real_dataset` | 4.37 | 缺少已退役或可由其他副本完整替代的证据 |
| wenjie | `old-factor-bank/full-55289d47-20260113-...-r02` | 4.15 | 完整压力日结果和比较依据 |
| wenjie | 暂停压力日 `bb832b7e/20260113/r03` 的 `/tmp` 热目录 | 3.83 | 可复用现场；11,574 个文件的大小、mtime、inode 未变 |
| wangly | 机械撤单 `history-...5c17a7db6b54-20260910T031937Z` | 71.99 | 601 日已封存结果，尚未在本任务同步到 wenjie |
| wangly | 机械撤单 `history-...8e448a69d12c-20260910T012642Z` | 13.00 | 新结果仍依赖其中 118 个已完成日包 |
| wangly | `open5m-depth-match/20260908T100452Z-full-history-i01-147ab55` | 1.84 | 既有全历史研究结果，未证明冗余 |
| 两个账户 | Python 环境、其他正式面板、标签、定标参数和历史源码 | — | 运行或审计依赖；未删除 |

全部正式入口的目标保持不变：wenjie 45 个、wangly 7 个。没有向 `formal-results` 写入计算结果，也没有删除其中的链接。R19 runtime、六通用核来源、历史源码归档和当前任务的运行环境均未清理。

本次删除使用明确文件/对象清单。普通文件核对绝对路径、所有者、inode、设备号、大小及 mtime；对象核对键、大小、ETag 和修改时间，确认桶未开启版本保留后执行删除。候选对象先做 dry-run，随后按同一清单删除；删除后的直接对象枚举确认 1,248 个指定键均已消失。260 个本地文件也逐项确认不存在。保留文件的身份检查、删除回执及证据哈希均保存成文件；哈希不替代业务正确性验证。

文件清理本身的实测耗时：wenjie 11.08 秒、wangly 12.36 秒；对象清理为 wenjie 43.94 秒、wangly 38.99 秒。这些是本次操作记录中的阶段耗时，不是业务性能指标，也不用于推断后续计算加速多少。

本次没有启动因子计算、重新定标、标签任务或跨账户同步；没有修改或部署业务代码。两台机器在扫描期间存在其他任务，因此保留它们的运行现场。本次清理进程均已退出；不能将这一事实写成“两台机器所有重任务均已退出”。最终进程快照见 `*-handoff-state.txt`。

| revision 类型 | 记录 |
|---|---|
| 本次清理涉及的 R07 原业务 revision | `b3c02e8aa62a819ff9de04cac17d83babca54f81` |
| wenjie 首次扫描时 HEAD | `c54c066cca643e520448d7bbe3a108bffe75b760` |
| wenjie 执行清理及最终核查时 HEAD | `4a69de0aecb3f8558de8e7f3146c87293c1163d7`，clean |
| wangly 执行清理时 HEAD | `931697771c6e5ec0b95a662a08d40b319e192abc`，clean |
| wangly 最后交接核查时 HEAD | 同上；checkout 已出现未提交变化，见下文 |
| 本地初始 HEAD | `59dac63465d59be0283b3c5cada92f75645db8d6`，main |
| 本地整理报告前 HEAD | `4a69de0aecb3f8558de8e7f3146c87293c1163d7` |
| 本次报告与证据提交 | 以本报告所在提交为准；精确交付 revision 随最终回复给出 |

扫描期间其他任务推进了本地和 wenjie 的 HEAD。本任务只提交本报告及本任务证据目录，不把业务代码变化纳入清理提交。原有两份未提交 PLAN 文档的 SHA-256 完全一致；同步记录的三个 C3.3 文件中，一个被其他任务修改，两个内容哈希未变。这些并行修改均未被回退、暂存覆盖或清理。

wangly 在删除结束、回执下载和首次最终核验时仍为 clean。后续交接检查发现一份 C3.3 PLAN 文档被修改、若干仓库内 C3.3 历史证据文件显示删除；再次只读检查时仍未恢复 clean，也没有发现正在执行的 Git 部署命令。本次全部删除目标都在对象存储旧明细、`/tmp` 或安装下载缓存，清单中没有 `/home/wangly/src/` 路径。变化的发起者未在本任务查明，不把它归因于本次清理。按账户规则停止后续写入，未执行 reset、clean、stash 或恢复覆盖。这一最终条件未通过，不能报告 wangly checkout clean。

未经单独指定的处理选择包括：历史 staging 截止日期取 2026-09-10；每类 R07 明细保留第一份完整分片；其余用途不明的数据继续保留。没有机械外推。没有重新验证所有正式结果的科学正确性，也没有对整个桶重新计算内容哈希；本次确认的是删除范围、相关终态、保留依赖及文件身份。

远端证据根目录分别为：

- `/home/wenjie/hdd-store/outputs/sirui/storage-cleanup/cleanup-20260911-r01/`
- `/home/wangly/hdd-store/outputs/sirui/storage-cleanup/cleanup-20260911-r01/`

各目录的 `deletion-plan.json`、`preflight.json`、`deletion-receipts.json`、`summary.json` 和 `SHA256SUMS` 记录本地文件清理；`objects/` 保存对象清理计划、dry-run、删除回执、删除前后清单及哈希。wenjie 的 `audit-evidence.zip` 保存该账户的完整扫描和执行材料，封存信息见 `audit-closure.json`。wangly 的删除回执已持久保存，完整扫描包因最终 checkout 不 clean 留在本地，未继续上传。未把研究结果跨账户同步。

本地[核验摘要](2026-09-11-server-storage-cleanup-evidence/summary.json)、[最终计量](2026-09-11-server-storage-cleanup-evidence/closure.json)、[wenjie 证据包](2026-09-11-server-storage-cleanup-evidence/wenjie-evidence.zip)和[wangly 证据包](2026-09-11-server-storage-cleanup-evidence/wangly-evidence.zip)与本报告一并提交。原始扫描文件继续保存在本地同名证据目录中，压缩包包含逐文件路径与大小、逐项删除依据、执行脚本、回执和最终核验。

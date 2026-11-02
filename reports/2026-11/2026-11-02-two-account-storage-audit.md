2026-11-02 wenjie与wangly存储盘点及清理顺序

本轮新增确认的优先处理项是：wangly系统盘约77.76MB的无效Git临时文件及已有归档的重复副本，以及两账户tmpfs中约435.57MB的逐字节重复测速文件。另有约82.77MB的测试暂存可核对收尾。进一步腾出数十GB的主要机会是旧r05因子库退役，但本轮未取得其Z5完成凭证，不能直接删除。

本次按“扫描并形成具体清单”交付，实际删除、压缩迁移和释放空间均为0，没有中断其他任务、更新服务器检出、修改配置或查询Doris。清单中的候选规模不是已释放量。[候选评估JSON](2026-11-02-two-account-storage-audit-evidence/candidate-assessment.json)列出绝对路径、内容身份、保留源和执行前条件，标记为不可直接执行的审阅清单。

**当前占用。** 现场窗口为北京时间2026-11-02约16:46—17:10；GB/MB使用十进制，GiB/MiB另行注明。系统盘取个人quota，tmpfs取本账户自有顶层路径，S3取账户摘要和指定任务清单，三者分别计量。

| 存储 | wenjie | wangly | 解释 |
| --- | ---: | ---: | --- |
| 个人ext4末次已用 | 6,885,609,472 B，6.886GB | 6,687,223,808 B，6.687GB | 两账户个人硬限均为10,240,000,000 B |
| 个人ext4末次余量 | 3,354,390,528 B，3.354GB | 3,552,776,192 B，3.553GB | 均高于项目日常至少1GiB余量要求；其他任务仍在写入 |
| 首次自有/tmp顶层分配量 | 3,076,935,680 B，3.077GB | 17,449,988,096 B，17.450GB | /tmp是共享tmpfs；不是两个账户的个人限额，也不能加到ext4/S3释放量中 |
| S3账户摘要 | 218,848,659,186 B，218.849GB | 289,819,207,187 B，289.819GB | 摘要没有内容扫描水位，不据此承诺实时可用空间 |
| S3硬配额 | 644,245,094,400 B | 500,000,000,000 B | 没有用S3FS合成df容量做预算，也未做写入探针 |

两次quota对tmpfs均提示无法统计该挂载，ext4行正常返回。首次主目录du与quota、末次quota之间的差异保留原口径，不把同期变化归因于本次只读扫描。完整现场见[wenjie首次](2026-11-02-two-account-storage-audit-evidence/wenjie-initial.json)、[wangly首次](2026-11-02-two-account-storage-audit-evidence/wangly-initial.json)及两份 `*-final-state.json`。

**可以优先进入清理准备的明确项目。** 下列范围互不重叠，执行时仍需以逐文件白名单重查身份、运行引用及保留源，不能整根删除父目录。

| 账户、存储及具体范围 | 已核对规模 | 证据和处置方式 |
| --- | ---: | --- |
| wangly/ext4：`/home/wangly/src/sirui-quant-research/.git/objects/pack/tmp_pack_x3ogw1`、`tmp_pack_qoisrn` | 2文件；5,898,238逻辑字节、5,898,240分配字节 | Git将这两个确切名称报告为garbage；PACK尾部SHA-1均不符，无对应idx，无运行引用，间隔2秒后完整SHA和元数据稳定。只清这两个，不做全库prune/gc |
| wangly/ext4：`/home/wangly/.local/state/sirui/preproduction-cleanup-20261029`中的8个文件 | 71,844,597逻辑字节、71,860,224分配字节 | 与 `outputs/sirui/system-disk-archive/2026-10-29/preproduction-cleanup/` 同名S3对象完整SHA一致；无运行引用。保留S3源及恢复指向后可释放本地副本 |
| wenjie/tmpfs：`/tmp/wenjie-sse-h2-h3-speed-20261027`内的重复文件 | 12组；保留每组一份时多余365,140,698逻辑字节 | 完整SHA、不同inode、读取前后大小及mtime一致；多份F40审计及来源Parquet相同，无运行引用 |
| wenjie/tmpfs：`/tmp/wenjie-sse-calibration-60s-20261025`内的重复文件 | 4组；多余52,632,443逻辑字节 | 同上；不能因处于测速目录就把整个目录一起删除 |
| wangly/tmpfs：`/tmp/wangly-szse-z3-speed-20261027`内的重复文件 | 3组；多余17,797,615逻辑字节 | 包括相同的response_template_winners、raw_consensus_orders和f63_scale_comparison Parquet；完整SHA一致，无运行引用 |

系统盘两项合计77,742,835逻辑字节、77,758,464分配字节；tmpfs三项合计435,570,756逻辑字节。它们属于不同存储，不合并成同一个配额的收益。重复热文件需先选定保留源、确认其持久性或保存唯一内容，再记录每个旧路径到源的映射；净收益另扣新增归档或凭证，不能把当前上界直接当作执行后的净释放。

8个已归档的本地文件为：`ide-plan.json`、`ide-receipt.json`、`pytest-residue-plan.json`、`legacy-hot-plan.json`、`legacy-hot-receipt.json`、`historical-cache-plan.json`、`historical-cache-receipt.json`、`final-receipt.json`。同目录的 `probe-plan.json` 和 `runtime-check.json` 没有找到匹配归档，本轮保留，不允许随父目录删除。

重复热文件的例子：H2/H3中7份 `2025-02-10-audit.jsonl` 每份24,769,583字节，SHA同为 `cb319eff7d6f…`；此组只保留一份可减少148,617,498字节。完整SHA、每份路径、inode和其他分组见[wenjie重复明细](2026-11-02-two-account-storage-audit-evidence/wenjie-local-duplicates.json)、[wangly重复明细](2026-11-02-two-account-storage-audit-evidence/wangly-local-duplicates.json)。[归档副本核验](2026-11-02-two-account-storage-audit-evidence/wangly-verified-retained-sources.json)和[无效pack核验](2026-11-02-two-account-storage-audit-evidence/wangly-invalid-packs.json)保存精确对象身份。

**需要先收尾用途的暂存。**

| 范围 | 当前分配量 | 决定 |
| --- | ---: | --- |
| wenjie的6个 `/tmp/wenjie-rq1m-memory-regression-r02/r03/r04/r07/r08/r09` 目录（名称中各有完整前缀） | 合计82,771,968 B | 均无运行引用；先由原测试记录确认合成载荷、退出状态及必要异常样本，保留日志后逐目录释放。RQ任务仍有封存/传输消费者，不扩大到其正式源、下载检出或传输材料 |
| `/tmp/wenjie-sse-formal-17e9a303-20261029-01a18845` | 26,943,488 B | 是登记中的detached worktree；本次Git工作区干净，无ignored文件。仍须按旧检出规约核对已发布历史、自包含归档及恢复记录，再用git worktree remove收尾 |
| `/tmp/wangly-corrected344-v3-production-20261029T160636Z` | 625,266,688 B | 原601日生产已完成，目录含约2万份源清单、签收、调度和编译缓存；需按S3保留源逐类对账，不能把所有metadata/numba同等处理 |
| wangly两个旧生产控制根：`corrected344-v3-production-20261029T160636Z`、`corrected344-production-20261024T1547Z` | 日志正文分别446,483,153 B、237,863,248 B | 这是保留日志的唯一性/归档候选，不是已确认重复。旧r05合同明确要求保留日志；先保存可回读归档及恢复入口，再处理ext4副本，不直接删日志 |

前述生产控制根均位于 `/home/wangly/.local/state/sirui/`。本轮没有测试运行、压缩试验或归档新增，因此没有给日志压缩率和净收益编造数值。

**S3大项与可退役范围。** 本轮有界原生列表完成9个具体前缀，其中4个旧ML scratch前缀未列出文件正文，另外5个非空前缀合计998,140,239逻辑字节。零正文前缀不提供有效容量收益；目录标记与实体文件分开解释。

| 完整列举的非空前缀 | 当前文件数/字节 | 结论 |
| --- | ---: | --- |
| wenjie：`outputs/sirui/sse-calibration-speed-20261025/` | 133 / 342,742,823 | p75-r20的两份大副本已在旧清理中移除；p75-r19的事实及支持仍在。它们还可能承担旧恢复映射，不重新计作新增可删副本 |
| wangly：`outputs/sirui/published/szse-model328-factor-bank/szse-z3-speed-20261027/speed-baseline-r02/` | 204 / 202,603,609 | 三份旧大遥测已经被替代；当前剩余对象按现有保留合同处理 |
| wangly：`outputs/sirui/published/szse-model328-factor-bank/full-601d-20261012T1345Z/` | 192 / 152,136,842 | 旧大遥测已经替代，仍有103,886,148 B的资格运行manifest，可评估无损迁移，但不能因大而直接删除 |
| wangly：`outputs/sirui/szse-model328-performance-20261018/` | 38 / 115,839,844 | 旧性能结果/来源材料；仅文件列表完整，不表示研究保留义务已结束 |
| wangly：`outputs/sirui/szse-z3-speed-20261027/` | 69 / 184,817,121 | 注意此根与published下的Z3因子库是不同位置，不混算或整根退役 |

上述列表共发现3份较大JSON元数据正文：wenjie两份p75 summary合计29,014,928 B，wangly一份资格manifest为103,886,148 B。共132,901,076 B可进入无损压缩或受契约约束的摘要评估。没有做完整内容压缩和旧读取验收，已验证节省量为0，不声称这3份逐字节相同。具体键、ETag、大小和修改时间见两份 `*-native-inventories.json`。

**进一步腾出约20GB的重点是旧r05因子库。** 本轮重新读取了
`/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/corrected344-production-20261024T1547Z/factor-bank/production_progress.json`，其历史进度仍记323日和20,122,985,327 B。该值是本次读到的旧库存记录，不是本次完整重新扫描根目录得到的实时字节；其中 `status=running` 也不能证明旧业务在运行，实际进程另行核对。

[原PLAN的Z5](../../PLAN/2026-10-26-factor-computation.md)明确规定：Z4验收、旧新结果逐列对照及全规模回归门通过、诊断持久回读后，退役r05日级载荷及原未签收对象；身份、收据、逐日指标、日志和诊断继续保留。本轮确认新v3原601日进度为complete、留存记录39,493,160,895 B，但没有取得Z5比较已完成的凭证，不能用“新601日完成”替代Z5。建议把“完成Z5并按现存精确对象清单退役r05”列为后续S3清理的首要大项；20.12GB只是规划参考，实际删除量须重新按对象核对。

沪市正式定参根仍被新生产作为参数来源。10月31日验收曾明确保留结构日支持约39.29GB、核日支持约1.71GB及必要F40数值支持；本轮核实原根和冻结参数引用仍在，没有重新HEAD全体支持对象。这些历史数字只用于定位大项，不是本次可释放量。若未来决定结束重新定参/阶段重演能力，需单独核查恢复合同及读者；当前不把科学支持、日历、phase、workload、冻结参数和断点当垃圾。

10月30—31日的既有删除不重复计算：旧报告记录10月31日两账户S3逻辑净减少185.421GB，本次已确认多个旧大正文不再存在；不能再次报为新机会。本轮确认可直接进入删除准备的S3对象字节为0，不等于已证明整个桶没有其他可退役文件。

**当前必须保护的材料。**

- wenjie已在新会话恢复沪市计算。首轮看到A-r08预检，末轮看到评分worker，规范main仍为 `444603a16cbd7ca73ebcbf6a066a650de2dd903c`。原生产的输出、控制、热恢复、BBO/F40断点、三只旧股签收和本会话前半段生成的兼容凭证均是实际消费者使用的源，不再沿用先前“暂停时无进程”的快照判断可删性。
- wangly的B1–B5模型测速末次正在运行。`/tmp/wangly-szse344-b-20261102-01a1901d`约7.750GB，其中分箱缓存约3.829GB、benchmark-inputs约3.396GB；属于当前实验的复用输入。默认热环境约5.822GB，两个因子候选worktree合计约1.593GB，相关验收尚在继续，全部保留。
- wangly的 `accepted-detail-summaries`约1.045GB、`trial-retirements`约429.27MB、`order-audit-releases`约152.52MB是历史读取与退役解析的权威材料。当前没打开文件不使其到期，S3恢复副本也不自动替代本地权威源。
- wenjie `.cache`约1.041GB中约1.006GB实际上是 `sirui-f40/python-runtime-cp314-20260911-r02` 旧Python环境，仍未取得停用及替代恢复验收；普通pip缓存仅约4.67MB。wangly整个 `.cache`约1.38MB。不能把cache名称当删除理由。
- 两账户实际都只保留两个大VS Code Server，分别为当前与回退版本；旧obsolete标记中多数目录已不存在。没有发现新的可整批删除的大obsolete版本。用户状态、SDK、扩展、Cursor、SSH/配置/凭据、Python环境、LightGBM/NCCL组件、有效Git pack继续保护。
- RQData分钟线及月末成分任务仍有K5传输消费者，因子1c仍在验收修正；相关正式源、工作区及恢复材料继续保留。已通过read_thread核对四个相关活动会话，见[保留上下文](2026-11-02-two-account-storage-audit-evidence/thread-retention-context.json)。

**扫描覆盖和限制。** 本轮完成两账户主目录排除跨挂载统计、同设备大文件发现、自有/tmp顶层及重点子目录、IDE安装/obsolete注册、Git工作区/worktree/垃圾pack、账户摘要、重点任务浅层发现、完整小任务列表、SHA重复组和具体候选的cmdline/cwd/exe/fd/maps引用核对。没有递归统计整个S3桶，没有读取其他账户命名空间。大小/ETag相同未被单独作为重复结论。

三个原生列表在22秒截止时未完成：wenjie的 `sse-h2-h3-speed-20261027/`、`sse-public340-calibration-20261026/`，以及wangly旧r05根。辅助mc进程均由有界subprocess正常退出或在超时后回收；返回0行不解释为空。wenjie整个 `outputs/sirui/` 的浅层请求也曾超时，改为SSE、published、algobench等明确分类前缀发现，未声称覆盖了全部outputs。具体缺口在候选JSON和原始证据中保留。

建议执行顺序是：先按精确清单处理2个无效pack及8个归档副本；再保留源和路径映射后处理19组重复热文件；随后由原任务收尾测试、过时worktree和日志副本；需要GB级S3收益时优先完成r05的Z5退役条件，而不是削减环境、权威摘要或当前数据源。

本次复用了 `cleanup_s3_retired_trials.client`、`cleanup_wangly_s3.Objects.account/page/head/hash`、原生mc只读列表与 `cleanup_calibration_storage.no_references`。未新建服务器脚本、环境、长期目录或worktree；未启动模型、因子或SQL。所有新增材料约1.7MB，仅为本地报告和有界元数据证据，低于50MiB预算，消费者是本次清理复查及后续执行，2026-11-09复查用途。报告和清单通过内容、SHA及引用核对后提交推送；不额外做浏览器/桌面验收。

本次参考：shuorenhua。

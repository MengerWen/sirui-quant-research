# 深市 328 列单日四分钟性能验收实施计划

**Goal:** 2025-11-18 全股票池、四来源、328 列在新业务进程中完成计算、持久发布、独立回读、签收及清理，guard 有效命令耗时不超过 240 秒。

**Architecture:** 延续 [原计划](2026-10-14-szse-model328-four-minute-performance.md)，复用现有 benchmark、来源适配、调度、完整审计和清理入口。保持候选、精确匹配、冻结参数、科学身份和所有数值合同，根据新基线测量减少重复计算与 I/O。

**Tech Stack:** Python 3.14、NumPy、pandas、Numba、PyArrow、Doris 单日范围页、S3 对象接口、systemd guard。

## 范围与已核对现场

- 仅开展 2025-11-18 完整日与必要的有界诊断；原 601 日生产保持暂停，不启动训练、定参或全历史计算。
- 2026-10-16，wangly main 为 `165ced3a22af1b4294a87506004a9a6f25324253`，工作区清洁；公共 `references` 核对运行检出无进程引用，没有研究业务进程。
- 当前会话原始 `turn_context` 为 `gpt-6.1-sol / xhigh`。本任务不续跑历史子代理，不引入其他模型请求。
- 依赖继续使用 `/tmp/wangly-szse-model328-preparation-20261012T0328Z/site-packages` 及其 RECORD 绑定清单；基础 `/usr/bin/python3.14` 可在 0.23 秒导入主要科学库。正式启动仍执行原文件完整校验。
- 历史完整有效成绩 407.21 秒；313.31 秒属于未完成持久发布的临时输出诊断，不能验收为达标。新基线须包含当前收尾逻辑。

## 函数级复用与测量决定

| 入口 | 已阅读的合同、调用和性能证据 | 决定 |
| --- | --- | --- |
| `run_szse_model328_factor_benchmark.run`、`complete_process_sample`、`guard_business_acceptance` | 新进程/输出/attempt；四来源、独立回读、命令退出；原完整日及临时诊断记录 | 直接复用，240 秒单列判定，不调整既有 300 秒合同 |
| `build_input_preflight`、`model_runtime_identity` | 601 日冻结参数与 L1/quote 身份、依赖 RECORD/文件哈希、执行 revision | 每次科学版本重新预检，继续复用已验收依赖及 JIT 缓存；不复用业务计算输入或中间结果 |
| `ModelSources.old`、`publish_source`、`ReceiptStore.accept/load` | 四来源共享 L2、完整来源提交；已优化辅助发布并发 | 保留完整合同；按阶段实测决定是否扩展公共入口 |
| `QueryPlan.for_research`、`DailyScheduler`、`FormalFactorEngine.run_stock_day` | 范围页、串行 SQL 锁、4 线程解析、12/16 计算进程、字节准入；原 profile 与回归 | 直接复用；保留科学算法，优先减少普通股票累计工作和重股关键路径 |
| `merge_day_fragments`、`verify_published_order_audits`、`collect_evidence` | 32 个日桶、完整持久 GET/SHA、逐股公式和科学证据；原日桶/审计测试 | 保留全部校验；结合实际编码/解码/验证成本改进复用或布局 |
| `finalize_accepted_day`、`release_day`、`compact_day` | 完整日签收后条件删除、保留源校验、持久凭证、失败续跑；摘要策略目前限定原生产 BANK | 计入完整时间；性能样本保留比较必需的大清单/遥测，替代样本确认后及时清理；原生产日继续遵循摘要合同 |
| `FormalRunScheduler.run` 的 existing 分支 | 已完成日会再次调用收尾，`_release_day_locked` 重读保留源并检查已删对象 | 单独测量续跑成本；任何快速路径仍须核对签收/凭证身份和未完成收尾，不把任意缺失视为成功 |

## 存储与资源预算

- 系统盘：本次 `quota -s` 为 5156 MiB / 9766 MiB，约余 4.50 GiB；本任务新增持久控制证据和释放凭证上限 100 MiB，保留至少 3 GiB 余量。权威历史摘要不作为 cache 清理。
- S3：最近已获准保存的后台摘要为 451.82 GB / 500 GB，仅作为有时点的保守参考，不再次访问被禁止的配额/管理员接口，不把约 120 GB 材料账当作实时占用。先用既有小对象发布、完整回读、条件删除确认当前写入；本轮只做有界试验。
- 按历史同日 1.51 GB 订单组件及大清单/遥测估计，每个完整日试验新增峰值预算 3 GB，试验期间最多两个本轮业务样本共存，额外峰值不超过 6 GB；发布失败时停止新的业务输出。对照完成后订单明细释放，大清单/遥测只保留当前参考和当前候选所需的有限集合；每轮核对实际对象字节及待清理项。
- 未来 330 日最终保留量以新完整日实测和既有偏重日账核算。当前没有全期续跑授权，不能用本轮 6 GB 预算批准全历史生产。
- `/tmp` 可用空间本次约 274.94 GB，属于共享热暂存，不能当个人 S3 或系统盘空间。每次业务热派生仍限制 8 GiB；依赖缓存复用 580,046,356 字节。tmpfs 驻留与进程内存共同受 100 GiB scope、swap 0 限制。
- 计算上限 16 核；混合取数为 parser 4 + compute 12，取数结束 compute 16，原生内部线程 1。其他任务启动时重新核对资源，不能中断其计算或改写其检出。

## 执行与验收

预检的 `validate_szse_quote_reference_inputs` 在 S3FS 上逐项解析 1,264 个 L1 证据路径并读取原文件，实测多次堆栈停在 `Path.resolve` 和四路 `Path.read_bytes`。该入口扩展显式对象读取参数，直接复用 `ObjectPublication.target/read_json/readback_sha256`；保持原证明字节 SHA、collection SHA、632 日覆盖、精确对象集合及四路完整内容哈希，不创建原始 L1 的新增持久副本。默认本地路径继续按文件系统解析，已有调用兼容。对象模式覆盖挂载完全不可读、四路有界读取、原字节变化、重复/越界对象、错误清单哈希和缺少证明的回归。

完整业务入口在首次直接上传前复用 `ReceiptStore.root` 与标准 `Path.mkdir` 建立账户目录。该运行既使用对象控制记录，也有旧因子及面板的挂载读取方；新目录的属主与可遍历权限是运行前提。基线现场新隐式根目录显示为 `root:root / 0750`，旧因子入口创建子目录被拒绝。benchmark 保持新输出条件，生产保持已有恢复身份检查；创建目录计入业务命令耗时。两入口的回归在首次真实 `publish_file` 调用处验证目录已就绪，不改变普通对象存储或其他账户权限。

日级收尾复用 `formal_raw_bank_startup` 管理的 forkserver。完整四来源计算和审计池已退出后，确认当前业务没有活动子进程、forkserver 的 PPid 属于当前进程，再用已核对的 Python 3.14 停止入口关闭存活 fd 并等待退出；随后执行原完整引用扫描和释放。基线现场空闲 forkserver 的启动命令仍携带原业务参数，被完整引用扫描拒绝；不能据此跳过引用检查。Linux 回归验证退出、下一日重新启动及活动工作进程保护。

F40 继续复用 `match_f40_sources/_match_f40_sources`、`F40Execution`、`cached_f40_matching`、`index_matching_cache` 及完整独立订单审计。当前正式单日新建结果、共享工作区内只计算一次匹配；匹配缓存仅供其他执行复用，已有日级恢复入口不消费尚未签收股票的缓存。本轮基线生成 13 份缓存引用，`post_compute_validation` 为 34.61 秒，部分重股票 scorer 出现约 50 秒等待。新增显式持久缓存设置，深市 328 资源默认关闭新建缓存；保持完整精确匹配、全部科学计数和 F40 审计桶。显式给出的旧缓存仍按原身份完整校验并保留引用；其他旧入口默认保存。资源配置、原入口绑定和结果说明记录该设置，先验收数值及科学证据，再判定完整日实际收益。

因子块发布继续复用 `formal_artifact_commit.write_factor_block_generation`、`begin_artifact_generation`、`ArtifactGeneration.commit` 和 `publish_file`。完整样本 `optimized-r01` 的面板与因子块阶段为 12.82 秒；四个 64 列因子块仍直接经 S3FS 写入、回读和检查目录，其余面板已使用对象发布。为既有因子块入口补齐相同的对象参数与本地暂存，沿用原 Parquet 编码、块列序、元数据及完整上传回读 SHA，再用既有已验证组件合同提交 manifest。默认文件系统行为保持兼容；对象回读失败不能提交新 manifest，保留失败暂存。该扩展避免新增同类发布器，也不减少因子块或独立验收。

日桶发布复用 `merge_day_fragments` 的原组件编码、`read_derived_fragment`、`publish_file` 和 generation 提交，将组件函数改为可序列化的模块级入口；线程与进程执行器消费完全相同的任务，主进程仍独占最终 manifest 提交及成功后的原片段清理。`optimized-r01` 的 32 桶合计读取拼接 340.53 个任务秒、编码 165.87 个任务秒，实际合并发布 57.72 秒。先比较 4/8/16 个进程与线程的有界实测，检验 Python 容器及 IPC 读取是否受共享解释器限制；不把累计任务墙钟当 CPU 秒。工作项只投影组件实际读取的片段字段，完整 entry metadata 保留在父进程清单。Linux 复用股票阶段已启动的 forkserver，其他平台使用 spawn；每个工作进程原生线程为 1，发布仅在评分任务结束后开始。进程数、执行器、阶段吞吐及全部 Parquet 字节一致性记录在验收证据中，最终是否启用由实测决定。

原生内存配置复用 `run_szse_model328_factor_recompute.build_run_identity` 的 NumPy 环境绑定和 `formal_raw_bank_startup` 的启动身份。服务器 PyArrow 25.0.0 默认使用 mimalloc，系统 THP 为 madvise；只关闭 NumPy 的大页不足以覆盖 Arrow。已验收整日 98,339,665 行重建出的 11,500 个片段为 1,704,964,320 字节，在同一 16 线程编码器、本地发布与完整回读下，默认设置为 22.709 秒、309.664 CPU 秒（内核态 272.415 秒）；`MIMALLOC_ALLOW_THP=0` 为 5.802 秒、44.473 CPU 秒（内核态 6.838 秒），32 个 Parquet 组件逐字节相同。关闭该设置后的 4/8/16 线程分别为 10.839/6.499/5.802 秒；16 个进程为 5.638 秒，完整业务先保留既有线程发布器。两种其他分配器的局部结果为 system 5.683 秒、jemalloc 5.376 秒，不据此更换正式分配器。CPU 从本 scope 的 cpu.stat 取差值，包含 forkserver 孙进程；旧诊断的进程 CPU 只按 guard 全树证据解释。上述均为复用派生输入的诊断，不是完整日成绩。

正式入口在任何 pandas/Arrow 导入前设置 `MIMALLOC_ALLOW_THP=0`，将布尔资源配置与环境值绑定，启动时记录分配器、环境及 Linux `THP_enabled`，要求本进程实际关闭 THP；forkserver 和审计子进程继承。保持系统全局设置及原 NumPy 合同。依据：[Arrow 25 内存管理](https://arrow.apache.org/docs/cpp/memory.html)、[mimalloc 运行选项](https://github.com/microsoft/mimalloc#environment-options)，并已在当前二进制确认 `allow_thp` 选项及进程 `THP_enabled: 0`。完整业务以新输出重新测试，所有科学合同及清理成本照常验收。

对象传输复用 `ObjectPublication.upload` 和原 `publish_file` 全量 GET/SHA。对同一份 113,943,076 字节遥测，以四个独立键交错测量默认分片和单次 PUT，均核对完整字节、账户属性并条件删除：默认上传 5.872/5.772 秒，单次 PUT 为 4.269/1.716 秒。普通对象发布在 512 MiB 内使用 `mc cp --disable-multipart`，超过上限沿用分片；可显式配置为零关闭，配置身份随原 dataclass 写入运行证据。上限校验为整数且不超过 S3 单次 PUT 的 5 GiB，失败仍保留源暂存，不减少独立回读。

清单验收复用原 `resolve_day_manifest`、`validate_factor_statuses` 和 `factor_diagnostics_identity`。`optimized-r02` 的完整遥测解压后为 495,012,977 字节；原 runner 的完整持久回读、解压解析及股票校验完成后，通过进程内回调交给同一次来源验收。后续仍完整读取持久文件并核对原 SHA、日期、路径、压缩方式及原 reference，只复用已完成的解压解析结果；该复用不跨进程或尝试，来源结束即清除。独立订单审计仍绑定完整科学身份及日桶 SHA，但在验收真正使用审计结果时等待，让清单读回与审计重叠。直接调用的离线验收继续完整读取并解析原文件；没有提供已验证内容时沿用原路径。回归同时覆盖审计延后等待、全局失败、参考或日期变化及持久字节损坏。

主进程诊断复用标准 `cProfile`、完整 benchmark 和原 guard，不引入另一个计算入口。启动记录同时检查传统 `getprofile/gettrace` 回调和 CPython monitoring 工具注册表，并记录实际 CPU affinity；插桩运行继续完成科学验收和清理，但完整性能样本拒绝使用该成绩，guard 命令中的 `-m cProfile/profile/trace` 也独立拒绝。依据当前 Python 3.14.4 的 `_lsprof.c` 和现场启停对照，cProfile 使用 monitoring ID 2，不依赖 `sys.getprofile()`。依据：[Python monitoring](https://docs.python.org/3.14/library/sys.monitoring.html)、[CPython 3.14.4 profiler](https://github.com/python/cpython/blob/v3.14.4/Modules/_lsprof.c)。Windows 和 Linux 使用真实 cProfile 启停核对判定；历史运行原记录保留，通过绑定 guard 命令、原记录及 profile SHA 的补充凭证标记诊断资格。

共享定义复用 `dependency_inventory/scoped_registry`、`PreregisterCatalog.from_path` 和已有清单内容池。实测 `optimized-r03` 的完整 `stock_proxy_bank_telemetry.feature_scope` 重复展开 308,849,184 字节；内容已由父子引擎各自读取的同一冻结清单确定。引擎构建时计算一次定义 SHA，股票 IPC 仅携带该 SHA，日级归约核对父引擎的定义身份后复原同一个完整对象；原 JSON 继续写内容池，公开读取默认恢复相互独立的完整定义。当前业务内部的只读回读可显式共享已校验内容池中的定义，避免逐股重复解析；日清单、公式、审计、科学比较及持久 SHA 验证保持完整。未知引用、同时提供正文与引用、父定义缺失或不符均失败，未限定特征作用域的旧入口继续原传递合同。

对象控制读取复用 `ObjectPublication.target` 的桶映射、`VersioningObjects.head/hash` 及 `read_document` 的既有签名 HTTP 读取。客户端按发布器的完整已绑定命名空间处理冻结参数、输入证据和结果，不复用订单清理器专用的因子库键限制；订单删除范围仍由原清理器独立校验。相同已签收日的 old/model328 两次读取及侧车核对，mc 为 1.592 秒，原生读取为 0.314 秒。`ObjectPublication` 以显式、可序列化的布尔设置选择读取适配器，仅 wangly 的规范挂载与桶映射允许启用；设置随原身份及样本传递。适配器读取前后核对 HEAD，GET 使用 If-Match，继续完整 SHA 和字节数验证；不存在只按 404 解释，网络失败继续传播。上传和大组件有界暂存沿用原公共能力及并发，不经过历史清理上传锁。客户端复用只存在进程内，凭据不进入配置、repr 或数据记录；不调用账户或管理员接口。

### 已完成股票与日桶发布重叠

当前完整日数学计算稳定约 215 秒，日桶发布另占 20–24 秒，独立订单审计约 21 秒。按完成顺序将完整股票的派生片段组成有界桶，复用 `_publish_day_component` 的原编码、完整持久 GET/SHA 和 generation 提交。发布工作提交给 `DailyScheduler` 已有的计算进程池，只有提取结束后才进入该池；与评分共享最多 16 个进程，各进程原生线程为 1。父进程仅接收完成通知和维护片段清单，不另开 CPU 发布池。科学运算顺序、订单身份、列式数值和股票归约合同保持原样。

`DailyScheduler` 新增完成记录观察入口，在原结果接收、状态与内存记账后通知消费方，并提供当前执行器及提取结束状态；默认入口无观察方。`DayBucketPipeline` 拥有同一日、同一窗口、同一 generation 的分桶与发布状态，按片段实际字节成批，保留完整股票。日末 `merge_day_fragments` 核对全部片段身份与完整覆盖后复用已发布组件，仍由一个主进程提交最终 manifest，随后才清除原片段。发布失败或覆盖不符不提交日清单，保留未提交 generation 与本地恢复输入。

物理桶号按完成批次分配，使用清单中显式的股票到桶映射，科学身份继续绑定股票键及原逻辑指纹。该布局须明确记录分配方式和字节预算，默认历史哈希布局继续兼容。初始目标每批 256 MiB 派生片段，最多 64 桶，整个热暂存仍为 8 GiB，完整尝试峰值与两个样本共存预算沿用上文；桶内原片段在整个日清单提交前保留。验证须覆盖提取期间不提交发布工作、发布早于最后股票完成、共享池资源限制、值与逻辑指纹一致、最终覆盖、异常保留和新旧布局读取。

设计技能按当前全局清单、项目入口和已启用插件核对，已读用户列出的全部设计 SKILL.md，并补读新清单中的 `improve-codebase-architecture`、`setup-ts-deep-modules`、`to-spec`、`wayfinder`、`writing-shape`、`vercel:react-best-practices`、`sites:sites-remix`、Google Docs/Sheets 和 `vercel:create-a-backend`。本次采纳 `architecture-designer` 的资源与失败合同、`codebase-design` 的小接口与公共能力复用，以及 `domain-modeling` 的稳定术语。界面、艺术、演示稿、宠物和网页创建流程没有本任务的适用对象，不创建这些产物；现有 main、授权实施及提交顺序遵从项目规则。架构参考进一步读取 `architecture-patterns.md`、`DEEPENING.md`、`DESIGN-IT-TWICE.md` 和现有对象发布决策；本次不进入用户探索多种接口的分代理流程。

1. 运行正常发布路径的 1 KiB 小探针，确认上传、完整回读、条件删除及缺失；保存时间、身份和退出状态。
2. 在已发布 main 上重新生成预检，以新进程、新输出、新 scratch、新 hot、新 attempt 执行现有完整日 benchmark。记录 guard 原始命令、有效/原始墙钟、阶段 CPU、有效核数、吞吐、内存峰值、I/O 和清理成本。
3. 以完整耗时大于 240 秒为失败反馈。复用旧 profile 缩小热点，在实测基础上提出可证伪假设；必要诊断不计作完整日成绩。
4. 每个独立优化先记录具体公共函数与复用理由，按真实合同补回归；本地测试走 `scripts/run_windows_pytest.py`，Linux 重计算走现有 guard。检查通过后独立 commit、push，核对 GitHub main 包含目标 SHA。
5. 每次服务器同步前核对工作区、ignored 文件和运行引用，快进到目标 main；业务计算结束前不修改其依赖的检出。wangly 是本任务执行账户；wenjie 只核对版本与运行依赖，报告同步范围。
6. 完整重测必须独立核对 2875 股票键、328 列序、全部数值、NaN 位置、四来源审计和老库科学证据。性能最终口径取 guard sentinel 从建业务子进程到退出的 active wall，包含完整发布、回读、签收和收尾。
7. 最终保存带日期的报告及必要元数据，不将行情或因子数值传出公司服务器。报告实际成绩、240 秒判定、版本和路径，以及本地提交、GitHub 推送、服务器同步、业务运行四项状态；清理本任务到期载荷和临时材料，保留必要可复现证据。

## 最终选择与保留边界

交付采用已验收最快的 `optimized-r02`：代码 `af7a83e8d225986b57f99b66c92398ffa66ea20a`、完整单日337.622秒、2875股票与328列精确一致。资源参数与当前默认配置相同，4分钟不作本次交付门槛。正式601日任务保持暂停。完整配置、版本与原始SHA见 `reports/2026-10/2026-10-16-szse-model328-fastest-verified.md`。

性能样本的大载荷累计条件删除913,177,989字节；临时诊断片段、遥测副本及到期预检输入释放2,603,381,695字节，缺失检查通过。保留冻结基线、最近已验收比较来源、最佳样本控制证据和约53.4 MB热元数据，复查日期2026-10-23；已退役样本不再作为续跑缓存。选择记录及清理凭证已通过正常对象发布路径完整回读。

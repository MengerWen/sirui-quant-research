# 深市 328 列单日四分钟性能优化实施计划

**Goal:** 2025-11-18 完整股票池、完整 328 列单日业务进程通过科学等价性验收，并将端到端有效耗时控制在 240 秒以内。

**Architecture:** 沿用四来源适配器、单次 L2 页流、公共因子引擎、DailyScheduler 和已提交制品独立回读验收。优化依据同日实测的取数、CPU 计算、发布、验收及退出成本；输入、冻结参数、候选资格、精确匹配与订单审计合同均须保持。

**Tech Stack:** Python 3.14、NumPy、pandas、Numba、PyArrow、SciPy、systemd guard、Doris 范围页、S3 对象接口。

## 范围与验收

- 仅运行 2025-11-18 的基线、必要的股票级诊断和优化完整日复测。601 日生产保持暂停。
- 两次完整日均使用新进程、新输出、新 scratch、新 attempt；不复用正式来源面板或计算中间制品。现有依赖与 JIT 缓存采用同一口径并记录文件身份。
- 完整业务以 guard sentinel 的 active wall clock 为准，包含启动、取数、计算、压缩、持久发布、独立回读与验收、收尾及退出。冻结时间另记。
- 全部股票键、列序、数值、NaN 位置、四来源审计与老库科学身份精确对照。目标 240 秒独立于既有 300 秒指标，不能以修改指标阈值验收。
- 账户上限 16 核，scope 上限 100 GiB、swap 0、派生热暂存 8 GiB。SQL 仍为单日、账户锁串行、完整有界代码范围页。

## 函数级复用决定

完整链路的成本、五份历史提速记录的适用边界、各层机会和后续实施顺序见 [优化分析](../reports/2026-10/2026-10-14-szse-model328-optimization-analysis.md)。编码前按该清单核对复用入口、性能限制及精确性条件，先处理关键股票与大型证据表，再用完整日判定实际收益。

| 能力与入口 | 契约、测试及性能依据 | 决定 |
| --- | --- | --- |
| `scripts/run_szse_model328_factor_benchmark.py::run`、`formal_factor_performance_contract.complete_process_sample` | 新进程、四来源、最终 guard 退出；`test_szse_model328_factor_performance.py`；2026-10-12 完整日 471.17 秒 | 直接复用完整日测量和结果对照 |
| `formal_model328_sources.ModelSources.old`、`source_adapters`、`merge` | 256+24+24+24 列、L1 股票键、共享原始输入、冻结身份；`test_formal_model328_sources.py` | 保留四来源和共享输入链路，仅扩展实测确认的等待环节 |
| `scripts/run_open5m_raw_bank.py` → `formal_engine.FormalFactorEngine.run_stock_day` | 因子范围、订单生命周期、候选配对、F40/BBO、原始归因审计；既有老库及 scorer 测试；历史长股票共享准备与打分占主要成本 | 保留引擎及科学算法，在已确认热点中复用索引、批量数值和缓存能力 |
| `snapshot.query_plan.QueryPlan.for_research`、`snapshot.scheduler.DailyScheduler` | 单日范围页、4 线程解析、字节准入、重股票调度及纯计算 16 核；计算效率规约和调度测试 | 直接复用，不增加数据库并发或扩大单 SQL 预算 |
| `formal_raw_bank_diagnostics.verify_published_order_audits`、`_verify_order_audit_component` | 每个持久桶回读并核对订单、F40 匹配、响应赢家和 f63；有界暂存、单进程单 Arrow 线程、最多 12 个验收进程 | 保留独立持久回读及验证，可依据实测扩展调度和数值验证 |
| `ReceiptStore`、`ObjectPublication`、`prescreen_runtime.publish_file` | COMMIT 与制品 SHA、对象上传后回读、来源独立恢复；已有发布和来源测试 | 保留完整提交语义，优化前检查重复 IO 与串行等待 |
| `formal_day_buckets.merge_day_fragments` → `formal_artifact_commit.ArtifactGeneration.commit`、`resolve_artifact_components` | 2025-11-18 日桶合并发布实测 74.38 秒；每个已完整回读的对象仍经挂载解析、mkdir、is_file、stat，manifest 经挂载写入；既有日桶、失败保留和 generation 越界测试 | 扩展既有 generation 的对象入口，沿用完整回读的 SHA 与字节数提交 manifest，独立验收通过对象接口读取 manifest 并逐桶核验持久数据 |
| `formal_bbo_matching.BboEdgeAccumulator.append_indexed_event_ranges`、`formal_bbo_range_index.BboRangeIndex` → `formal_bbo_interval.BboIntervalAccumulator` | 301638 单股 profile：BBO 消费 36.64 秒，区间候选遍历 9.43 秒；已有索引按原始 float64 乘积、动作优先级和源序号选择每条完整图边的获胜来源，已有随机、下溢和同分测试；区间存储尚无索引消费接口 | 复用原精确索引和哈希累加器接入区间存储；混合批次按源序号合并重复图键，保持完整候选计数、原始整数身份和匹配图一致 |
| `formal_raw_bank_diagnostics.verify_published_order_audits` → `_verify_order_audit_component` | 单日遥测展开为 1,047,575,964 字节；进程工作项只使用 entry.row_count，F40 验证只使用匹配列表长度和 matched_edge_count，却携带完整候选度数及边距描述 | 投影进程实际读取的字段，完整遥测及所有验证条件保留；避免传递无用途的大对象 |
| `formal_day_buckets.merge_day_fragments` → `read_day_bucket_table` | 2025-11-18 日桶 manifest 为 103,164,652 字节；同一股票的四类派生片段共享完整 metadata，读取入口返回原 metadata | 按规范 JSON 的 SHA-256 对 entry metadata 无损去重，读取单个 entry 时校验引用并还原全部字段，保持旧 manifest 兼容 |
| `formal_bbo_range_index._active_rows` → `query_row_upper_bound` | 301638 profile 中 137,400,422 个候选未达到按 bin 行数累加的密度门槛；实际 compact 查询按 bin 的行根并集遍历，部分 bin 有交集 | 提取公共 `_collect_bin_rows`，准入按同一并集计数，用事件序号标记复用有界行根缓冲；沿用既有密度阈值、精确查询、float64 比较和来源优先级 |
| `formal_response_audit._response_winner_summary`、`verify_response_winners` | 全日 31,113,453 行；by-factor-side 仅读取 12 个数值列，规格分组仅读取四个标识列，替换资格统计只读取两个距离列 | 在原分组、摘要和资格检查前投影实际使用的列，减少大触发列表及无关字段的复制；完整身份和触发资格仍在原验证入口核对 |
| `formal_raw_bank_diagnostics._verify_order_audit_component` → `canonical_table_frame` | 响应桶 pandas 展开实测 11.59–34.48 秒；已提交桶按股票片段顺序拼接，单桶约 350 个股票 | 先用 Arrow 的股票字典和行段 slice 划分，再逐股票复用同一 pandas 验收；分块和交错行段保持各股票的原始行序，不展开整个桶的 Python 对象 |
| `formal_day_buckets.merge_day_fragments` → 既有 16 任务发布池 | 32 个任务按类型排队；响应桶单任务 50–51 秒，读取拼接 27–31 秒，在较小的 F40/f63 桶之后启动 | 复用 scratch 峰值核对时已读取的实际字节数，让大桶先开始；最终组件清单仍按名称排序，桶内原始行序与 Parquet 内容保持 |
| `ReceiptStore.write_json` → `ObjectPublication` | 三个已有辅助来源只发布与验收回执仍各用 10.82–17.85 秒；控制回执已通过对象接口读回，写入却逐次解析挂载路径并建立目录 | 控制回执沿既有对象命名空间做范围核对、发布和完整 SHA-256 回读；本地文件路径继续解析文件系统，对外 Parquet 目录仍保留账户权限 |
| `formal_bbo_range_index._kernel_range_maxima`、`_bound` → `BboRangeIndex.query` | 每个事件重复构建 G log G 的核最大值表；索引准入已核对非零核按动作优先级不增，资格空洞仍保留 | 每次查询再次核对单调性；单调时用首个非零核后继表精确求任意区间最大值，非单调时沿用完整稀疏表；原候选乘积、舍入同分与来源优先级保持 |

## 实施步骤

老库收尾复用 `resolve_day_manifest` 的清单 SHA 校验和 `ObjectPublication.stage_verified` 的有界持久回读。日面板 SHA 从已验证的日清单取得，同一清单同时用于面板检查与因子状态检查；本地模式沿用原 Parquet 读取。2025-11-18 完整实测的收尾检查为 9.47 秒，当前对象发布后仍经过挂载读取，需消除新对象阴性缓存造成的失败，并避免重复展开同一日清单。

派生审计暂存复用 `write_derived_fragment`、`read_derived_fragment` 和 `merge_day_fragments`。日桶读入拼接累计约 250 CPU 墙钟秒，最长单桶 23.35 秒；原 IPC 在 zstd 解压后展开每行重复的股票、日期和规格字符串。对已有原始审计 schema 中的股票、日期和规格等字符串列采用 Arrow 字典编码，公共默认读取还原原逻辑 schema，日桶发布消费字典缓冲并保持 Parquet 的原逻辑字符串类型。完整列、行序、空值、科学指纹、持久回读与独立审计均保留；收益以完整日复测判定。

日遥测编码复用 `formal_exactness.EXACTNESS_IDENTITY_SCHEMA_VERSION` 和 `identities_sha256` 的规范 JSON 哈希，以及日桶 metadata 的 SHA 引用、校验和旧格式兼容规则。实际日遥测中 88,908 个科学身份仅有 19 种结构头，重复头共 98,581,605 字节；每股还重复完整的冻结特征依赖清单。新增公共日清单编码模块只在持久边界汇集这两类内容，读入口校验引用并还原独立的原字典，全部科学 SHA、列序、dtype 和未知值保持。原日桶 entry 池未覆盖该遥测树，不能直接复用其 entry 专用接口。

范围页调度扩展 `QueryPlan.for_research`、`code_range_pages` 与 `_iter_code_range_pages` 共用的代码区间布局。当前研究入口禁止旧流式 `priority_codes`，普通区间布局按代码升序，不能把旧 SQL 排序入口直接接回。实测 301638 单股 190.33 秒，全日计算 228.10 秒；允许在执行资源配置中指定已测重股票的日期与代码，把对应完整股票区间排到前面，其他区间按原顺序读取。优先区间与剩余区间互不重叠，全部原股票和有界范围页保留；账户 SQL 锁、两页准入、4 线程解析与单 SQL 预算不变。该配置只影响执行顺序，四来源结果与全部科学身份须再次精确核对。

来源失败恢复复用 `ReceiptStore.accept/load/state` 的完整验收、COMMIT 和来源状态合同。共享发布池在老库验收异常时先结束全部工作，再逐项提交成功辅助回执、保存失败来源的状态，并传播原老库异常；致命失败不再令已验证辅助成果只留在内存 Future 中。回执保存错误记在原异常的附注中，不能覆盖老库原失败归属。

重股票的批次并行复用 `PairReducerSink` 中两份独立 BBO collector 和 `ResponseBatchEvaluator`，保留批次原顺序及每个原数值内核。301638 profile 中两 collector 合计 37.41 秒、Response 35.99 秒；它们的输出与更新状态独立。仅相同评分数组、相同动作尺度、直接区间存储的两个 collector 可并行，主线程先完成实际可达的共享缓存。资源捕获沿 `FormalPanelConsumer` 已有的可序列化 worker 资源模式，新 `PairBatchExecution` 负责配对批次；F40 专用资源不承担新的配对合同。扩展公共本地文件锁为非阻塞准入，每个任务至多一个股票取得额外两核；并行模式的核预算为混合阶段 10 worker + parser 4 + 额外 2 核、纯计算 14 worker + 额外 2 核。完整日默认使用串行批次和 12/16 个主工作进程，保持混合阶段 4 个 parser 线程；批次并行作为显式资源选项。其余股票和不足 250k 行的批次走原串行计算；原生数值线程仍为 1。全部 Future 结束后才清共享缓存和释放锁，消费后的异常直接传播。实测核利用、新增同时存活数组及完整日收益仍须验收。

响应审计按当前股票实际出现的 factor/side 归约。持久组件的字典可包含其他股票的规格，摘要保留正计数组，验证仅处理非空组，确保不同 pandas 分组后端下仍只核验当前股票的正分数证据及空表。

审计字符串复用 Arrow 字典缓冲和 `formal_exactness._hashable_series` 已有的唯一 token 哈希。4939318 行的独立响应组件 profile 中值指纹累计 11.37 秒，字符串类型检查产生 39517952 次 Python 调用；原生读取及转换仅约 1.76 秒。派生证据准备和持久回读均保留字符串列的原生缓冲，v1 dtype 和缺失 token 遵循部署 pandas 的原读取，空值、字典顺序、Unicode、分块与原始列序精确保持。Parquet 持久 schema 和全部公式验证不变。

BBO 的直接寻址区间默认使用已有编译区间遍历，通用哈希图继续使用精确索引准入。301638 的独立 profile 中索引查询耗时 16.04 秒，约 9614 万索引候选仍评估 8868 万次并访问 1.39 亿节点；直接寻址格已能线性累计每个精确图键，无需额外树遍历和混合图重排。独立索引接口及其精确合并合同保留，完整日复测核验实际净收益。

冻结参数读取复用 `formal_preregister_loader` 已有的内容缓存和 C 安全 YAML 解析器，注册表与参数各得到独立可变副本。普通股票首次 worker profile 中冻结参数解析约 5.09 秒；保持原 YAML 类型、整数身份、浮点位型和文件更新行为，避免每个 worker 再执行纯 Python 解析。

完整日比较通过来源验收回执绑定的 SHA-256 读取日桶清单，以每个 kind/code 的行数、schema、完整逻辑指纹及稳定元数据比较科学内容。分桶数量、组件分组与对象目录可见性不承担科学身份；组件的持久内容和完整回读仍由独立订单验收核对。

响应证据复用 `canonical_table_frame`、`frame_exactness_identities` 和已安装 pandas 约定下验证过的 `int64_ragged_array_hashes`。单日 31,113,453 行的触发订单列表保留 Arrow 缓冲，完整值指纹仍按 v1 的 int64 ndarray 和 object 列编码；空值、分块和切片均需与旧读取完全一致。响应验收继续复用 `verify_response_winners` 的公式、触发订单、生命周期、冻结规格及完整内容身份检查。日桶 IPC 的解码线程设为每个发布任务一条，与最多 16 个发布任务的资源合同一致。

F40 候选内存复用沿用 `_CandidateMemoryReplay` 的完整 float64 候选、只读自有缓冲和超限重新生成合同。301638 保留 53,815,929 条候选，紧凑行列轴与权重共约 861 MB，超过默认 16 MiB；任务资源显式给出每股票 1 GiB 上限。最多 16 个股票进程共增加 16 GiB，纳入既有 80 GiB 工作集准入和 100 GiB guard，完整复测核验真实峰值与收益。

1. 核对原任务暂停状态、服务器 main/revision、GitHub 来源、依赖身份、配额、运行引用和恢复材料。
2. 用既有 benchmark 运行完整日基线，保存 guard、启动器、阶段遥测和完整科学参考结果。建立“完整业务 >240 秒即未通过”的反馈信号。
3. 根据基线细分 CPU 热点和 IO 等待，形成函数级成本；必要时用已有单股 profile 入口最小化诊断，诊断不作为完整日性能成绩。
4. 每个独立优化先补充真实差异对应的回归验证，再实施、运行必要检查，独立提交并推送。保留其他任务的未提交文件。
5. 每次部署前核对服务器没有运行引用，快进到已发布的 main SHA，重新生成绑定该 revision 的只读输入预检。原生产结果不覆盖。
6. 在固定同日与缓存口径下复测完整业务。记录实际有效核数、吞吐、峰值内存、IO、暂存、冻结与退出；用公共完整日比较核对全部结果和科学身份。
7. 最终报告列明基线与优化版本、真实完整耗时、阶段瓶颈、240 秒判定、结果位置和本地/GitHub/服务器状态。未达到目标时继续有依据的优化，不能把局部计时或外推写成通过。

响应订单身份批量查找继续复用 `IntColumnarLookup.from_frame/positions` 的排序唯一 int64 轴、缺失值 -1、任意查询形状和标量字典接口；原排序查找保留为直接构造对象的通用路径。301638 profile 中 `positions` 耗时 2.75 秒，本地 40 次 25 万查询实测：无重复时排序查询 0.333 秒、既有 pandas Index 哈希查询 0.153 秒，重复 10/100 次时分别为 0.107/0.066 秒与 0.077/0.055 秒。`from_frame` 一次创建并预热共享只读键轴的 Index，使用项目 BBO 已在用的 `get_indexer` 精确整数能力；额外哈希表计入 `retained_bytes`，完整单日确认实际收益和科学一致性。

共享辅助来源的独立验收继续复用 `publish_source` 和 `ReceiptStore.accept/load`，完成原三类持久文件、完整回读、receipt 与 COMMIT 之后才返回 Future。第 12 次完整日中三类辅助来源的串行交接共耗时 14.35 秒；辅助数据已由同一次 L2 流算完，可在既有 3 个发布线程内完成各自封存，与 12 个旧库验收 worker 和主线程共享 16 核。benchmark 使用 `load` 的完整合同识别同一 fresh attempt 的已封存来源，避免覆盖其状态和重复封存；其他 attempt 一律拒绝。原生产控制器的跳过逻辑保持完整重新核验。验收错误以 global_contract 传播，来源发布的 date_local 错误保持原分类；所有 Future 结束后先检查本次致命错误，再允许返回旧库回执。旧库错误仍等待所有辅助 Future 并保存已完成独立来源；旧库非致命时优先传播辅助致命错误，旧库本身致命时保留原异常。

日清单编解码继续复用 `pack_day_manifest/restore_day_manifest` 的结构池、完整哈希校验和每份独立 schema/feature_scope 字典。完整主进程诊断发现 pack 调用约 2893 万次、restore 约 5786 万次，多数是不可变标量；编解码器仅对子容器递归。公开 restore 默认维持独立恢复接口，`_read_json/resolve_day_manifest` 对自己刚解析得到的对象显式使用就地恢复，避免再次创建所有普通字典与容器。结构池内容和引用仍先验证，header 的列列表与 dtype 字典、每个 scope 仍独立复制。以完整旧日清单内容 SHA 和变异隔离回归验收；诊断剖析耗时不作完整日成绩。

候选固定文本枚举复用 `_evaluate_candidate_gates_vectorized` 的 cancelled/residual 选择条件和 `_candidate_record_batch` 的 cancel_first/replace_first 条件，保留原标签与 Arrow 字符串 schema。数量来源原代码在 Unicode 数组后逐行创建 Python 字符串；一百万行、10 次本地构建实测 0.848 秒，对象标量选择为 0.063 秒，前 1000 行的字符串对象数从 1000 降为 2。顺序枚举的一百万行哈希 10 次从 1.008 秒降为 0.369 秒，缓冲从 52 MB 降为 8 MB。直接让现有 `np.where` 选择不可变对象标量，复用所有 gate 算术、派生列、FingerprintSummarySink 与完整赢家合同；比较标量 gate、完整候选值、逻辑行哈希、Parquet 和完整日科学身份。局部基准不代替完整日性能验收。

数值摘要编码扩展 `pack_day_manifest/restore_day_manifest`，复用 `formal_raw_consensus_audit.value_summary` 的 count、total 和 `_SUMMARY_QUANTILE_NAMES` 固定顺序。第 12 次真实日清单中 1,626,240 份摘要占 225,016,051 字节；同一数值按固定位置保存为 117,931,183 字节，另需引用标记。摘要的 distinct 数量为 904,599，采用固定位置保存，避免大规模内容哈希与索引池。只编码精确匹配既有数值类型、字段和完整/空分位数 schema 的摘要；原有限值统计、排序、分位数运算、每个值、符号零及独立可变字典保持。沿用清单整体 SHA 和既有内容池的版本验证，公开读取恢复完整原字典；测试完整内容 SHA、未知结构、空摘要、大整数、浮点边界、变异隔离和非法编码。真实清单全内容核验及完整日计时决定收益。

暂存统计扩展 `formal_factor_resources.staging_bytes`，沿用 `HotStagingMonitor.observe/watch/close` 的 2 秒采样、8 GiB 上限、峰值记录和失败终止合同。原统计经 `os.walk` 枚举后，对每个路径分别检查 symlink、is_file 与 stat。11500 文件、2875 目录的本地五次测试中，原中位数 3.225 秒，Windows 每项一次 no-follow stat 的中位数 1.363 秒，两者均得 736000 字节。复用标准 `os.scandir` 的目录项元数据，在支持目录描述符的公司 Linux 上用 O_DIRECTORY/O_NOFOLLOW 按父目录描述符打开子目录、以有界深度优先栈遍历，确保实际打开时拒绝链接；迭代器和描述符在成功或异常时均关闭。Windows 使用每项一次新的 no-follow stat，避免枚举缓存影响删除与链接检查，保持普通文件逻辑大小、硬链接按路径计数、并发发布删除容错与任何暂存符号链接拒绝；容量不可观测时继续由已有 monitor 按 guard 失败终止，不改变资源上限或采样间隔。服务器实测及完整日决定实际收益。

独立订单验收复用 `verify_published_order_audits/_verify_order_audit_component` 的完整持久 GET、SHA、所有股票与四种订单证据检查。第 15 次临时全日诊断的计算阶段为 265.30 秒，其中股票计算 220.56 秒、日回调 24.41 秒；清单编码等其余工作仍与后续订单验收串行。扩展 `run_formal_windows` 的已完成日清单回调，在日桶提交、股票计算结束后启动最多 12 个验收进程，与主线程的清单打包、编码及发布重叠；线程负责协调，科学检查仍在既有进程池完成。`ModelSources.old` 保证退出前等待验收并传播错误，所有验收暂存按既有 finally 清理。`build_open5m_raw_bank_acceptance.build` 仅接收同次运行的验收结果；重新回读日清单后核对日桶清单路径与完整 SHA、当前科学证据 SHA 和各类行数，再复用该次已完成的独立验收，其他投影及面板检查照常执行。独立调用保持原验收入口，续算不加载历史验证缓存。测试覆盖回调顺序、重叠、验收失败、清单或科学证据变更及默认读取行为；临时诊断不计入四分钟成绩。

同次订单验收身份复用 `ObjectPublication.read_json` 的单次 GET 字节，为已解析清单提供同一份字节的 SHA；本地读取也只用一个字节快照。`resolve_artifact_components` 扩展为从已绑定清单快照解析，继续执行原 schema、generation、组件路径及大小检查，避免构造作业时另读到新 generation。验收完成时重查当前清单 SHA，消费验收结果时再次绑定已回读快照；验证期间或之后任何清单变动均拒绝接收。默认公共读取及 legacy 路径保留原合同。

四来源收尾复用 `ModelSources.old` 的订单验收线程池、`publish_shared_day` 的三个辅助来源任务和 `publish_accepted_old` 的 `_order_audit_result`。同一线程池的有效期覆盖辅助来源发布，使其与尚未结束的独立订单验收同时推进；旧来源的科学签收仍先等待订单验收，所有池与任务在返回或失败前结束。并发预算保持 12 个验收进程、3 个单文件发布任务与主线程共 16 核。r15 临时完整日为 313.31 秒，辅助来源封存尚有可重叠等待；同步事件测试要求辅助发布能解除正在等待的验收，并覆盖来源已签收、验收失败和 runner 错误优先级。四分钟成绩仍须由全新持久化完整日实测决定。

版本 `c1b6250b0b0883018b0f7967f99a9a487434d253` 已推送并同步 wangly；相关回归 Windows 101 项通过（45.17 秒），服务器 101 项通过（8.92 秒）。服务器完整 guard 10.02 秒、CPU 9.76 秒、内存峰值 318,504,960 字节、swap 0，guard 与业务退出码均为零；完整记录先归档后清理 24,339,899 字节测试暂存。两名只读审阅代理未发现阻断，其原始运行记录均为 `gpt-6.1-sol / xhigh`。证据见 [发布重叠验证](../reports/2026-10/2026-10-14-szse-model328-four-minute-performance-evidence/publication-overlap-validation.json)。这些结果验证并发关系和既有契约，尚未测得完整日提速。

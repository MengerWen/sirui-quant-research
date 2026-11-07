# 第 20 轮第 4a、4c 批计算方案

本方案执行[第 20 轮 PLAN](2026-11-06-factor-candidates-round20.md)的 C–E。科学身份由三份冻结注册表、A 部分审核提交 `7aa7ee7549d8a665c474087bd1086f9d8bec238f`、输入副本清单和实际消费对象的 SHA-256 共同确定。运行只用 wenjie。正式股票日采用已签收两市逐日 PIT 池，683 日、3,517,578 行。4a 每天只保存一份市场值，两市是广播别名。4c 和补充版 INSTABILITY 用不同目录和清单，原第 3a 批 RUN_ID 仍可读取。

## 复用评核

| 阶段 | 路径与函数 | 本轮做法与已有证据 |
|---|---|---|
| 源验签、分钟定位 | `scripts/check_factor_candidates_batch4.py` 的 `WenjieSource.{__init__,record,json,frame}`、`stock_minutes`、`price_at` | 复用 wenjie 原根的清单、覆盖索引和有界对象验签。按日缓存 coverage 索引，按签收分片定位 09:31 open/volume、09:35 close/volume，保持唯一键。V1 原入口只选 09:35，须扩为双端点且只保留需要的列。 |
| 期货选约与补源 | 同文件 `roll_selection`、`m2_l1`、`FuturesContracts.source_day` | 复用已核对的主力映射、近到期换约和同约补源，2026-10-30 后用官方休市配置扩展到已知到期日。M2 已复现四品种各 34 次切换，测试已有距到期 5 日边界和日历缺口。 |
| 4a 分钟端点及市场归约 | `scripts/factor_candidates_batch2.py` 的 `minute_summary`、`market_day`、`paired_returns`；`scripts/run_factor_candidates_batch2.py` 的 `minute_day`、`extract_days` | 沿用按日只归约一次及有限正价格的做法。已有入口分别要求五根或三十根，且收益类型、覆盖池不同。4a 只要求合同指定的端点，LEAD 用简单收益差，ABSORB 用单股对数收益中位数和 T−1 固定分母。读取和 CPU 阶段分别计时。 |
| 日历、池、行业、历史 | `algobench.factor_candidates_batch1a` 的 `lifecycle_grid`、`industry_relative`、`history_z`，`scripts/run_factor_candidates_batch1a.py` 的 `attach_industry`，`scripts/run_factor_candidates_batch1b.py` 的 `Inputs.stage`、`Inputs.pool` | 复用 PIT 成员、严格滞后行业快照、跨市同行剔除自身的中位数、先移位后滚动。1b 的 `Inputs` 入口还要求会话一的 683 个投影片，4a/4c 只消费批准的 114 份 copy_files 中所需的原件及独立签收参考源，沿用相同 SHA 与键验证。ABSORB 用已签收 T−1 停牌状态和 PIT 名单确定 N，T 日分钟只决定 n。 |
| 单日快照与时钟 | `snapshot.external_snapshot.{external_gateway,event_time_sql}`、`QueryPlan.for_research`、`load_table_code_range`；`algobench.factor_candidates_gap.normalized_snapshots`；`scripts/run_factor_candidates_batch3a.py::acquire` | 复用单日 code 区间、半开窗口和按 basis/run_id 转换的网关。一个正式日计划含两个区间，热身日仅一个。按约 80 万行和实际读字节调页，超页以股票边界二分，归一化页上限沿用 512 MiB。使用验签的 3a 映射，未知身份保留首因后停止对应采集。 |
| 竞价与盘口归约 | `scripts/factor_candidates_batch3a.py` 的 `canonical_page`、`auction_valid`、`bbo`、`opening_numpy`、`temporal` | 复用同一时间终态冲突判定、虚拟参考帧有效性和 09:25–09:30 内实际竞价成交确认。按 I1–I4 扩展严格向前匹配的网格，不走旧 15 秒门。GAP 另从允许的盘口窗口归约，使用能证明截止前到达的帧。若某来源只有事件时间（例如 `xtp_data_time;receiver_unavailable`），先核对能否从登记的原生字段证明到达。证明缺失不得用事件时间代替，超出审核所定范围的来源冲突停 GAP 交审核。 |
| 生产签收和恢复 | `scripts/run_factor_candidates_batch3a_round15.py::{source_batch,materialize}`、`ObjectPublication.{stage_verified,read_json}`、`native_readback` | 沿用签收后再复用的日量路径，绑定日期、市场、池键、窗口、时钟和归约版本。每批完成以 Parquet 加 SHA 收据和原生回读为准。允许源日量先完成，其身份与后续日线/分钟副本依赖分开。 |
| 独立验收 | `scripts/verify_factor_candidates_batch2.py::{scalar_z,choose_dates,stock_samples,correlation_pair}` 及第 3a 批验收的前缀/未来扰动原则 | 每列抽 10 个可重放样本，兼顾市场、年份、门控边界及缺失。以标量公式、严格截止的原始小样本或按时点保留的日量证据独立核对，再比较全量列。相关系数使用共同有值键，记录样本数及绝对值大于 0.95 的对。 |

第 2 批可复用分钟归约的测试与分阶段实测，4a 本轮改用不同端点、合约和合格池，速度门使用本轮冷季度。[第 2 批签收](../research/factor-candidates/reviews/2026-11-03-batch2-acceptance.md)

第 3a 批正式 764 个来源日累计 28,901 条查询、673,916,209 行和 235,949,686,842 读取字节。签收日量 Parquet 239,987,536 字节，三次生产及复验 scope 合计 4.511 小时、平均 5.175 核，首次启动至最终签收 5.331 小时。记录包含一次重页保护触发及续跑。该轮窗口、列和验收组合不同，只用于选样、容量和分阶段成本估算。[第 3a 批签收](../research/factor-candidates/reviews/2026-11-05-batch3a-acceptance-r3.md)

## 执行与速度门

- **4a** 用一个完整季度按正式数据路径计时，验签、分钟投影、并行归约、历史变换、写入和回读分别计时。季度原始日量通过 SHA 回读后在全期复用。按日源对象数、字节和股数估算剩余归约，另计全期广播验收、相关、压缩和回读开销。保守外推超过 6 小时停在季度。
- **4c** 683 个正式日只查 `[09:15,09:30)` 与 `[09:34:45,09:35)`，81 个热身日只查 `[09:15,09:25)`。从未签收日中选择代表批，含两个市场、正式和热身窗口及已知重日。按两类窗口的完整日周期和工作量分层外推。并发实测的取数墙钟直接使用，另计分钟投影、池拼接、股票历史、写出、回读和验收。保守外推超过 12 小时停在首批。只有快照归约可在 1a 副本到齐前启动，且须满足自身全部准入。
- 两路 SQL 为全账户共享上限，取数只走研究网关。单路页解码和 BLAS/Arrow 限原生线程，避免查询端和 worker 嵌套吃核。逐股历史按独立股票分块，市场按日归约，池和日量仅列式投影。满预算时 1 个父进程及最多 15 个计算 worker，取数阶段给两路页读取和解析预留核，压缩和发布同阶段计入 scope。
- 在代表日内用同一输入比较串行与 4/8/16 核配置，复用已验签日量，不为并发对照重复 Doris 查询。记录 wall、CPU 秒、平均核、cgroup 峰值、行/秒、字节/秒、页重试和发布等待。区分速度门连续运行外推与自然工期，冻结及恢复等待只计一次。仅受 2 路 SQL/存储等待约束的阶段单列实测利用率。
- 每次 launch 前和业务入口核对账户所有活动 guard 的 CPU 与硬内存。给计算 scope 最多 16 核/48 GiB，swap 0。其他任务预留加本作业超过 16 核或 100 GiB 时至少等 10 分钟再查。交易日 08:50–09:35 用 guard 默认冻结。记录 detached checkout SHA、锁定环境凭证、解释器、argv、线程数、worker、分配器变量和恢复命令。

## 容量与恢复

| 存储 | 规划峰值与放行依据 | 保留 |
|---|---|---|
| wenjie 个人系统盘 | `quota -w` 的剩余量须覆盖 1 GiB 保留线及 64 MiB 的 Git/guard 控制余量。复用已锁环境，不安装依赖。服务器时钟 2026-11-06 14:26:38 读到 9,052,988 / 10,000,000 KiB，仅余 969,740,288 字节，当前不具备启动条件。 | guard 短日志和小型控制凭证；结束后保留可审计凭证，释放本任务检出。 |
| hdd-store / S3 | 4a 日归约、季度证据及广播后输出预留 256 MiB；4c 的 764 日日量、回执预留 1 GiB（第 3a 批签收日量约 229 MiB，另计本次保留端点、时钟、空档和证据字段），10 列年度面板与验收 768 MiB。连同当批写入、失败或重试对象再预留 512 MiB，本任务峰值 2.5 GiB。启动须读取原生桶摘要和配额，另加会话一待写及按账差留出的余量；未获取实际数值不放行。 | 保留已签收结果、输入绑定及 4c 日量（含速度门复用），由下一轮审核决定日量到期。原始快照只流经内存。 |
| `/tmp` 热暂存 | 临时检出 0.75 GiB，瞬态验签分片、压缩与回读 3.25 GiB 合计 4 GiB，tmpfs 同时占账户内存。快照在途页以实际解码字节控量，父进程、worker、IPC、缓存与 tmpfs 合并预算 48 GiB。启动检查实际文件系统和并行占用。 | 有界缓存随消费释放。完成后核对检出和热目录的归属、链接、引用和发布回执，再按生命周期移除。 |

容量按 `max(A,B+K)+(E−C)+O+T+F` 核算。固定账户基数、配额、包络、签收覆盖和对象前缀随第一次准入收据持久化。未签收载荷计占用，不能抵扣剩余写量。恢复逐项核对已签收日期及对象 SHA，拒绝变更和重复键，按原身份续跑未签收日期。落盘前记录首个异常的阶段、日期、市场、code 区间、源身份和页统计。SSH 连续三次报错时保留断点并停止。作业运行时以进度回执、guard 和原生对象为据，资源或容量不再满足就停止新派发。

## 验收与启动状态

1. 科学正确性先本机验证边界、缺失、回放、恢复和签收规则。4a 验收每列按年及结构性缺失、日级广播、10 个独立前缀、未来扰动、相关对及 ABSORB 的 n/N；4c 按市场和年做同类检查，补报 GAP 排他缺失原因、VOL 对 RULESET-06、INSTABILITY 新旧缺失与相关、最长网格空档分布。09:35 结束标签按签收分钟定义保留，真实事件在 09:35:00 及以后的帧或未来分钟不得进入。源只签了结束标签时，报告可验证的扰动边界及其证据。
2. 规模为 683 正式日加 81 个仅供 INSTABILITY 的热身日。启动前验签逐日键、源日历及实际消费对象；截止前到达、未知时钟、越界价格等按冻结合同判定，无法解释的冲突停受影响项。每个失败列有验收证据且保持未签收，只有通过的族才按 PLAN 更新族文件和 OVERVIEW。
3. 当前冻结合同可回读。正式运行的执行身份、原生 S3 准入、全量输入 SHA、连续稳定性和速度门尚未验证。系统盘准入未通过。先完成本机实现与测试，待实际服务器和输入准入满足后才能启动。

## 2026-11-06 第 4c 批取数续跑

按用户 2026-11-06 确认，先为 2026-10-16 沪市供应商身份登记 0 小时。登记限于已核对日期与市场。当天的供应商和 XTP 各保留一份日量，待审核确定消费来源。工作止于取数和混源对照。 [时钟补充登记](factor_candidates_batch4c_clock_supplement_v1.json)

- 保持 764 个来源日和原有窗口。以日期、市场作为取数任务，以 `source_time_basis`、`run_id` 分流归约。使用 `QueryPlan.for_research`、`load_table_code_range`、`external_gateway` 和 R15 的 `event_time_sql`，把未知身份检查也限定在允许窗口的 0 小时、8 小时两种原生编码内。每页仅在内存保留原始帧。按身份记录查询返回行数、股票数及 `mapping_status` 和 `schema_version` 分布。遇未知身份，整市场日记入跳过清单，其他市场日继续。
- 复用 `normalized_snapshots`、`canonical_page`、`auction_valid`、`bbo`、`arrival_times` 和 `instability_arrays`。身份独立应用原有帧有效性和同钟终态检查。混源日另外保存每股 60 槽参考价、竞价确认价和最后双边报价、事件年龄。盘口分别记录满足截止前到达条件的字段和仅按事件时钟可观察的字段。混源身份分文件保存，汇总时逐日、逐对身份核对两路股票键、各字段共同有效样本的一致率及缺失分布，列差异样例。
- 沿用 `Store.frame`、`Store.read_frame` 和原生对象 SHA 回读。每批先发布日量，后写绑定科学身份、市场日和文件的不可变收据。恢复从收据复验并跳过已完成任务。没有提交收据的对象不能计为完成。混源对照从已签收日量读取，无额外 Doris 取数。结果写入同一 4c 运行根下的独立续跑前缀，与历史停止凭证共存。
- 首批覆盖两个热身日、普通正式日、偏重正式日和已知混源日。用真实两路 SQL 下的完成墙钟、市场与窗口分层长尾、发布和对照成本，外推全 764 日、1,528 市场日。保守外推超过 12 小时停在首批。计划 2 个采集 worker，scope 4 核、48 GiB、swap 0。每页原生线程限制 1，预算还包括有界归约、IPC、压缩及临时检出。按账户上限核对共享资源。
- S3 按已签收旧批日量的 229 MiB、当前新增的端点证据、混源 60 槽及索引预算。源日量、混源证据和控制对象合计预留 3 GiB，写入和失败另留 512 MiB，账户故障缓冲 2 GiB，另计并行任务待写。沿用既有保守基数和实时摘要中较大值，热暂存仍为 4 GiB，系统盘保留线不变。首批核对分层字节估算，运行中定期核对原生占用。已签收源日量保留至下一轮审核。

## 2026-11-07 第 4c 批来源选择与计算验收

按用户 2026-11-07 确认，沪市混源日选择冻结 4c 窗口内帧数多的身份：10-14、10-15 选 XTP，10-16 选供应商。选择记录为 `PLAN/factor_candidates_batch4c_source_selection_v1.json`。未选身份日量保留，不进入计算。10-14 XTP 先按 R15 的同股、同身份五个原始时钟样本核对；通过则补登记并只取该市场日，失败则保留该日 PIT 行、4c 快照列缺失，原因“时钟未核实”，其余继续。VOL 仍独立消费已签收分钟和限制价。三天沪市 GAP 依冻结截止前到达条件缺失，统一归入“到达时刻无法证实”。不因来源选择再次停下。

函数级复用：`check_factor_candidates_batch4_clock.probe` 调用 R15 的 `verify_page_clocks(force=True)`，本次只核五条时钟，不重复全市场清点；`factor_candidates_batch4_identity_source.acquire_market_day` 仅补 10-14，仍按身份独立保存；`Store.read_frame`、原生 SHA 和既有 source-only-summary 绑定全期 100 个源对象；`run_factor_candidates_batch4` 的分钟归约、历史计算、行业归约、逐列写出和验收汇总直接复用，增加源日量选择入口。逐列十个标量前缀及未来扰动沿用 `verify_factor_candidates_batch4.stock_prefixes`，另以十个单股有界快照重放核对签收日量。所有日量及旧 INSTABILITY 结果保留。

运行根为 wenjie `batch4c/fc-batch4c-20261107-r01`，临时 detached 检出 `/tmp/wenjie-fc-round20-compute-01a1b43c` 用于固定已发布 SHA，避免运行期间 main 改动；热缓存及控制目录使用同名 `-hot`、`-control`。时钟核对为 2 核/8 GiB，其余计算最多 16 核/48 GiB、swap 0；无活动竞争才启动，账户合计不超过 16 核/100 GiB。复用上一轮 12 小时取数速度门，补报恢复、分钟、计算、发布和验收耗时；正式计算前用代表日期比较 1/4/8/15 worker 的精确结果及 CPU/墙钟。S3 新结果预算 768 MiB，补日量、前缀证据及控制对象 64 MiB，临时失败峰值 512 MiB，故障余量 2 GiB，其他任务待写按现场核对；系统盘保留 1 GiB+64 MiB，热暂存 4 GiB。容量、执行身份和全部输入 SHA 由启动凭证记录。

本机任务目录 `D:/MG/_TaskRuntime/sirui/fc-batch4c-20261107-01a1b43c/` 用于隔离 pytest、SSH 控制和有界验收收据，预算 64 MiB。正式源码和报告以已推送 main 为唯一保留源，服务器科学证据以原生 SHA 回读的 S3 对象为保留源。本机测试载荷和服务器临时检出、热缓存、控制目录在报告及运行凭证回读后释放；日量保留至下一轮审核，复查日期 2026-11-14。

单列验收失败只拒签该列，其他列继续；自身代码缺陷修复并接续。冻结合同未覆盖、交易规则冲突或数据源异常按用户要求停止受影响项并汇报。完成 E3–E6、报告和推送后停下，不进模型。

正式科学面板采用 `fc-batch4c-20261107-r02`，从 r01 的不可变凭证复用源日量、十个单股快照前缀和 683 日分钟端点，不消费其因子值。`primitive_store` 核对注册表、时钟补充、来源选择、转入清单后，通过原 `Store.read_frame` 验签读取。INSTABILITY-05 同时满足 I2 的全网格至少 48 槽和 I3 的尾段至少 10 槽；原始日量中的尾段统计作为归约量保留，最终列在股票归约和独立标量验收中共同执行两道覆盖门。续算新增 Doris 查询预算为 0。原 r01 的 148,854,679 字节在新运行的保守账户基数中加回，仍使用既有 1,792 MiB 结果包络、512 MiB 临时峰值和 2 GiB 故障余量。两个运行根及旧源日量保留至下一轮审核。

相关性验收还纳入同日已推送 `d2f7cb08` 的第1b批六个股票层变体。沿用 `verify_factor_candidates_batch4.stock_pairs`、`Store.read_frame` 和 `factor_candidates_batch4_sources.stage`，读取原生manifest SHA `e021f6b8b744a4a7217fa3898ceb9d296705aec5e1a8bf85104e36aabef19a75` 的六个股票面板（140,952,975字节），逐文件验SHA并核对全量PIT键；只增加相关对，不改变因子定义或值，不读取wangly。该步骤使用2核/8 GiB guard，暂存 `/tmp/wenjie-fc-round20-comparison-01a1b43c`，沿用4 GiB热空间及64 MiB控制预算，验收后释放，结论留在r02原生运行证据。

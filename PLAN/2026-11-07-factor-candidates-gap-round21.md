# GAP 第 21 轮：事件时刻补充预注册与保留日量复算

（第 21 轮，用户 2026-11-07 确认）

GAP 的研究截止按 `research/factor-candidates/README.md` 第 87–91 行执行：只用严格早于 09:35:00 发生的信息，实盘接收和计算延迟不进入研究口径。补充合同只替换 GAP-01、03、05 的到达口径，ID、列名、15 秒事件鲜度、两 tick、竞价有效性、参考昨收、同业和历史变换均沿用原冻结定义。VOL、INSTABILITY 及原 r02 结果保持原版本。

## 输入与复用评核

| 既有入口 | 已核对的行为、证据与决定 |
| --- | --- |
| `run_factor_candidates_batch4.registrations`、`load_preregister_document` | 原冻结文件按 Git blob SHA 验签；沿用读取器，补充文件以 `replaces_registry`、原 SHA 和三条同 ID 记录建立替换关系，不修改原合同。 |
| `factor_candidates_batch4_selected_source.selection_document`、`validate_inventory`、`select_frame` | 来源登记限定三个沪市混源日，先按 source_identity 选路，再去身份键。复用登记和清单校验；读取时保留事件证据列，不调用其可回落到 `acquire_market_day` 的分支。 |
| `factor_candidates_batch4_sources.snapshot_page`、`event_auction_evidence`、`book_evidence` | 已逐句核对：`event_auction` 来自 [09:25,09:30) 正成交量帧；事件盘口保存双边有效价格、数量及距 09:35 的事件年龄，原始帧不落盘。生产时窗由已签收采集合同约束。先全量核对事件证据字段及可辨识的缺失原因；缺失必要字段时不得用接收侧首因推断事件侧状态。 |
| `run_factor_candidates_batch4.Store.read_frame`、`sources.stage`、`ObjectPublication` | 原生对象完整 SHA、字节、行数与不可变收据绑定；直接复用。只读两个指定日量根，共 102 对象、74,170,364 字节；未选路对象仍保留。 |
| `factor_candidates_batch4.gap_state`、`history_z`、`industry_relative` | 状态两 tick、方向和合法零沿用 `gap_state`；自身历史严格 60 槽、至少 40 有效值、ddof=1；行业剔除本股、至少 5 同业，行业快照严格早于 D−1。复用科学函数，不重算 VOL 或 INSTABILITY。 |
| `verify_factor_candidates_batch4.scalar_gap`、`scalar_z`、`missing_by_year`、`stock_pairs` | 复用独立标量、按年市场缺失和共同有效键相关系数；新口径单独核对十个前缀、截止与未来扰动及事件证据。相关对含本批和已有签收股票层列。 |
| `run_factor_candidates_batch4.admission`、`guard_resources`、`capacity`、`map_jobs` | 复用账户、锁环境、CPU/内存、容量及并行入口的适用部分。仅 GAP 三列的新入口不进入分钟读取、快照查询或其他族计算。 |

现有全期实测：r02 业务计算 182.42 秒，股票历史归约 8.31 秒；完整 scope 185.76 秒、202.34 CPU 秒、峰值 10.271 GiB。日量读取和相关验签为主要串行及 IO 成本。沿用已验证的线程限制和分股票并行；正式复算预计小于 30 分钟，按效率规约不另跑长时间速度门。正式运行仍记录实际各阶段墙钟、CPU、吞吐、scope 峰值和完整回读。

## 执行、验收与停止条件

1. 先提交并推送补充合同及本 PLAN，再分发正式入口。只使用 wenjie，运行前核对 GitHub main 已含目标 SHA，服务器 main、工作区和运行引用，必要时以已发布 SHA 建立本任务 detached 临时检出。
2. 对两个日量根只读验签，核对原生收据、时钟补充和来源选择。验证事件字段及其时间语义，缺字段或无法完成合同要求的验收时先记录缺口和最小新增查询规模；不发 Doris 查询。零新增查询是硬边界。
3. 以新 RUN_ID `fc-batch4c-20261107-r03` 保存 GAP 三变体、两市六列，保留全 683 日、3,517,578 个 PIT 股票日。原 r02 不覆盖。已签收参考昨收、历史行业和日历仍从 wenjie 原验签来源读取。
4. 按第 20 轮 E4 验收：每列十个独立前缀、09:35:00 及以后和未来日扰动、按年及市场缺失率、结构性缺失单列、|r|>0.95 的对；GAP 缺失原因分别计数。通过列才签收，更新 GAP 族和按规则重新生成 OVERVIEW；不改其他族。
5. 冻结合同未覆盖、与交易规则冲突、必须新增 Doris 查询时停止并报告。自身实现问题修复后继续，失败列拒签、其他列继续。完成报告、提交和推送后停止，不进模型。

## 资源、容量、恢复与保留

- 公司上限 16 核／128 GiB；guard 合计 CPU 不超过 16 核、硬内存不超过 100 GiB。计算最多 15 worker 加父进程，scope 48 GiB、swap 0，原生线程 1；有竞争按已有规则等待，不中断其他任务。全量源证据审计只需 2 核／8 GiB。
- 系统盘保留 1 GiB，加控制和 Git 64 MiB。S3 新 GAP 面板及证据预算 256 MiB，失败／在途 512 MiB、故障 2 GiB，另加同账户其他任务待写；原生账户摘要与保守账面基数取大。热暂存 4 GiB，含检出、解压和参考面板；账户总内存包含 tmpfs。
- 不复制整套旧运行。保留输入来源路径、原 SHA、选择登记、补充合同和新值清单；完整或部分结果只能按同一科学身份和输入哈希恢复，变更或损坏拒绝复用。中断证据保留原轮次和退出状态。
- **4c 日量长期保留，不按生命周期退役。** 两个指定根及未选路日量共 102 对象、74,170,364 字节；消费者是 GAP／INSTABILITY 后续定义复核与复算，重新查询约需 1.5 小时 Doris。用户 2026-11-07 明确确认本项保留，不设自动到期事件。
- 本机任务根 `D:/MG/_TaskRuntime/sirui/fc-gap-round21-20261107-01a1b49f/`，预算 64 MiB，消费者为本轮测试、SSH 控制和验收收据；正式源码与报告以已推送 main 为保留源。测试载荷结束后核对引用并普通删除，必要运行收据保留供本轮审核，复查日 2026-11-14。
- 服务器临时检出使用 `/tmp/wenjie-fc-round20-gap-round21-01a1b49f`，热目录和控制目录加 `-hot`、`-control`。结束后先持久回读结果、身份和运行证据，再核对属主、边界、链接、运行引用及未保存成果，分别清理、核对并报告。源日量绝不进入清理清单。

正式运行前的科学正确性、执行身份、全期规模、连续稳定性、恢复容量和工期，沿用旧路径已有凭证；本轮变更的事件字段、因果边界和源选择单独验证。未执行的环节保持未验证；源证据未满足完整验收前不签收结果。

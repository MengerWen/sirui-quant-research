# 2026-10-26 H1：沪市输入库存与内存取数

H0 系统盘准入已通过；H1 已核对 601 日参考库存。当前快照源缺少阶段码的停止凭证已保留，用户已授权仅对沪市阶段码投影使用 `l2.official_snapshot_history_raw`。按既有 13 日 Q1 对照、完整 601 日覆盖的顺序执行；三表内存适配及认证三日等价核对尚未完成，H2–H5 未启动。

## 入口复用与边界

阶段码覆盖执行复用 `load_sse_phase_codes` 原有单日区间分页、4 线程解析和 SQL 锁，保持其 [09:30,09:35) 口径。`read_projection` 先验证 Q1 每页原 SHA，再仅选择同一时段和三个投影字段；比较保留重复行，以证券代码、整数时间、整数阶段码规范化并稳定排序后的内容 SHA 为准。先处理 13 个认证日，全部通过后再按交易日顺序处理剩余日期；已验收的投影按 SHA 复用。缺失股票列入日收据，不填阶段码；整日来源为空立即停止，后续股票处理仍执行既有阶段合同。

此投影是 H2–H5 共用的唯一派生来源，提前计入 H2 的 5 GB 包络，其中阶段码子预算 1 GB，保留至本计划验收和复查。阶段码控制与查询日志计入 H2 原有 100 MiB，热读写副本最多 128 MiB，计入 H2 热暂存；每个日边界盘点账户、整个任务前缀、系统盘及热暂存，前五日后按第 5 节公式外推，前十日记录完整读写与 SHA 回读耗时。不保存原始三表。`ObjectPublication` 负责不可变日投影上传、SHA 回读和有界恢复；本次仅新增合同校验及日级协调，不复制网关或阶段判断实现。

`formal.reference.load_formal_dates`、`load_formal_universe` 及 `anchors.sse_reference.load_reference` 已校验正式日历、时点普通 A 股、月片 SHA 和接受凭证，直接复用；不以 L2 当天有无记录反向确定股票池。报价核对复用 `resolve_quote_tick_metadata` 和沪市规则目录，按每个日期检查 XSHG/A 股的唯一有效规则，代码范围按 `(?:600|601|603|605|688)\d{3}`。

`sse_original_v2_inputs.collect_day` 使用已认证的单日、排他 09:35 截止和完整代码区间，字段为 `TABLE_COLUMNS` 去掉 `received_time`；它会持久保存原始页，不能直接用于本计划。后续适配复用其范围划分、网关 `QueryPlan.for_research`、`load_table_code_range`、`StreamMetrics`，原始数据仅在内存中交接。认证比较按完整表规范化与稳定排序核对行内容 SHA，不用文件格式差异代替内容差异。

现有 `load_sse_phase_codes` 及认证 Q1 读取 `l2.official_snapshot_history_raw`；当前 `AGENT.md` 要求官方快照统一来自 `l2.snapshot`。准备阶段先用既有 `bounded_snapshot_sql` 的 SQL 锁、行字节上限与计时执行一次 `DESCRIBE l2.snapshot`，只取字段定义，判定是否存在符合原阶段语义的来源。既有 Q1 目录仅用于核对历史覆盖和来源身份，不能凭函数名认定可直接用于新增 601 日计算；缺少必要来源时按计划停止并记录。

本次元数据检查控制预算 8 MiB、S3 16 MiB，不生成三表原始页、标签或收益。只读参考的 CPU 计算主要是 SHA 和成员核对，正式三日取数阶段另记 SQL、分页、字节、墙钟和资源。全部服务器工作沿用 16 核、100G、swap 0 guard 和 `heavy_task` 锁；结果先保存在本任务 ext4 控制目录，再上传 S3 完整回读。

## 测试证据归档与容量恢复

`h1-inventory-r01` 在执行版本 `5cff4c64488685cb92d92acc3d4552d5eb030ac2` 完成 38 项 Linux 回归（43.25 秒），随后因系统盘准入失败而停止，未查询 Doris。实测可用 4,105,154,560 字节，低于 H0 加 H1 控制预算所需的 4,173,332,480 字节，缺口 68,177,920 字节。前后 ignored 清单核对发现本轮测试新增 103 份合成输入输出（101 份 JSON、2 份 Arrow），原字节 88,489,117、实际分配 88,768,512 字节。文件记录在 `h1-new-test-files.json`；其他既有测试材料、链接和运行环境保留。

按已授权的证据无损压缩规则归档这 103 份文件。函数复用：`portable_snapshot` 负责原文件身份、权限和 SHA；`verify_archive` 负责精确成员、权限和原字节核验，只扩展为同时识别未压缩及 gzip tar；`ObjectPublication.stage_verified` 负责持久对象完整 SHA 和有界回读；`remove_target` 负责删除前身份、运行引用及删除后缺失检查。现有 H0 入口固定为两份 IDE 安装，不能用于合成测试材料，故增加绑定本次库存 SHA 和 103 个精确路径的证据入口。归档单次压缩，16 MiB 持久包络、1 MiB 控制、64 MiB 热暂存；全部原字节回读后才允许释放。科学参数和真实输入身份不变。后续 Linux 测试显式使用本任务 `/tmp` 暂存，防止测试夹具继续占用研究检出配额。

恢复准入复用原生 `Objects.page/account` 和 `local_bytes`：有界盘点 H0 归档及本次 H1 两个指定前缀，将全部已知写入加到最新摘要上，保守处理摘要滞后；另验控制、热暂存和系统盘。准入结果在来源检查前写入收据，失败也保留读数，不派发 SQL。Windows 两项回归通过，覆盖已知写入计入、全部控制预算保留和重复分页拒绝；证据为 `h1-inventory-unit-r01.log`。

归档释放已在 `df62646267e02f5bd43d12210a135094d1498f56` 完成。103 份文件压为 2,861,507 字节，持久根为 `/home/wenjie/hdd-store/outputs/sirui/sse-public340-calibration-20261026/test-evidence`；manifest SHA 为 `e70782c61e7a47f0ca9c73c11cf8b6364737ee02fbb864815829cccb255faa37`。Windows 9 项通过、3 项 POSIX 检查跳过；Linux 12 项全部通过。每份原件删除前重核完整身份和运行引用，删除后确认不存在，整包随后从 S3 再次读取，全部原字节 SHA 和权限保持一致。仅合成测试证据发生存放位置变化。

释放 guard 耗时 77.141 秒、CPU 19.447 秒、有效核 0.252、峰值内存 75,386,880 字节、swap 0，退出码 0。该阶段逐文件执行引用检查和持久回执，不是 16 核计算阶段。系统盘可用 4,192,149,504 字节，比 H0 加 H1 的准入线多 18,817,024 字节。原字节与配额净变化存在同期 Git 和控制写入差额，以当前 quota 为准。归档准备和释放证据为 `h1-test-evidence-prepared.json`、`h1-test-evidence-release-result.json` 及对应启动记录；此前准备 r01 因不支持夹具子目录而在写入、删除前退出，r02 已补充嵌套目录回归并完成。

## 参考库存与当前快照字段

库存检查在 `b7c4e7283d93da184016a8861df22dda9ce7a7e4` 完成。Linux 16 项相关回归通过（27.08 秒），随后核对 601 日和 1,370,521 个 XSHG 普通 A 股股票日、月片 SHA、时点成员及逐日报价规则，均通过。H0 归档实存 1,324,516,481 字节，H1 归档及收据 2,975,008 字节；最新账户摘要 141,856,490,182 字节，加全部已知写入、H1 16 MiB 包络、8 GB 待验收峰值和 64 GB 余量，保守峰值 215,200,758,887 字节，低于 644,245,094,400 字节硬配额。系统可用 4,190,547,968 字节，控制 1,624,531 字节，热归档副本 11,446,028 字节，均通过。H1 是固定元数据检查，不据此替代 H2 的五日外推。

`DESCRIBE l2.snapshot` 显示当前表没有独立阶段码列，存在 `raw_fields_json`、`decoded_json`、`payload_b64`。认证 Q1 只有 13 日，来源为 `l2.official_snapshot_history_raw`，不能证明另外 588 日符合当前取数要求。下一项只检查首个必需股票日的当前快照：复用 `external_gateway(history=False)`、`QueryPlan.for_research`、`load_table_code_range`、`Budget.install`，单日单代码区间、09:30–09:35、有界结果，不在 SQL 中聚合或解析 JSON。仅记录字段非空数、元数据、行数和读取计时，用于判定是否存在可提取阶段码的原始载荷。尚未完成阶段码来源、三表等价验收或 H2 启动。

元数据 guard 总耗时 41.075 秒、CPU 31.401 秒、有效核 0.764、峰值内存 2,778,988,544 字节、swap 0，退出码 0；包含回归测试及只读参考核验。持久库存收据 SHA 为 `746752f803e7b4ebb0e4015a70b7b9d88ab34c69b6eaee6303276de4e9ded390`，证据为 `h1-inventory-r02-result.json` 与启动记录。

## 阶段码来源停止凭证与用途例外

2026-10-26 用户已批准下述阶段码用途例外，其他读取规则、通过条件和停止条件不变。授权已记入 PLAN 的 H1 一节；历史停止记录与原始查询证据保留。

在 `607a718f48925845ce36164ab073cf5e457d5051` 上检查首日 2024-01-02、代码 600000、09:30–09:35：`l2.snapshot` 返回 100 行，`raw_fields_json`、`decoded_json`、`payload_b64` 的非空行均为 0。来源元数据为 `OFFICIAL_MDDATE_MDTIME`、`OFFICIAL_NES_V1`、`official-history-v2`；表结构也没有阶段码列。因此不能从该必需股票日的当前快照投影恢复阶段码，H1 不签收，不继续派发新日期，不以默认阶段码填补。一次有界查询读取 10,500 字节，网关耗时 0.02586 秒、全调用 0.02707 秒；guard 1.514 秒、CPU 0.608 秒、峰值内存 203,079,680 字节。收据为 `h1-phase-probe-result.json`，完整 SQL 预算和持久结果保留在 `h1-inventory/phase-query-budget` 与 `h1-inventory/phase-probe.json`。

待处理方案是为**沪市阶段码投影这一用途**明确允许现有认证来源 `l2.official_snapshot_history_raw`：直接复用 `snapshot.external_snapshot.load_sse_phase_codes` 的单日代码区间、有界分页、SQL 锁和读取预算，只投影 `nescsecurityid`、`mdtime`、`tradingphasecode`，不在 SQL 中过滤阶段码。先与既有 13 日 Q1 已签收投影按行内容及 SHA 核对，再检查完整 601 日覆盖；有缺口继续按原停止条件处理。三表原始行仍仅驻留内存，其他官方快照读取继续按 `AGENT.md` 使用 `l2.snapshot`。这会对 `AGENT.md`“官方快照统一从 `l2.snapshot` 读取”增加一项明确的用途例外，因此在用户选择前不执行新历史表读取；另一种处理是等待当前表补齐可核验阶段码后按原来源继续。

本机提交、GitHub 分发及 wenjie/main 同步已核对到上述执行版本，字段检查已实际完成。wangly 为正在运行的 Z2 保持 `8fef5cad8105686ffdc02f7dd115d626cabb4962`，没有随沪市检查同步。

阶段码入口的 Windows 13 项回归全部通过，pytest 1.83 秒、完整命令 4.094 秒，见 `sse-phases-unit-r01.log`。覆盖 Q1 行内容对照、重复行计数、未知字段和冲突键拒绝、缺失股票显式记录、第五日容量外推、原 SHA 恢复及未签收对象禁止覆盖。真实 13 日对照和 601 日覆盖另行验收。

13 个认证日的 Q1 原始页 SHA、规范化后三字段行内容及重复行计数全部通过，见 `sse-phases-q1-accepted.json`。该检查只确认阶段码投影；完整 601 日覆盖仍在运行，三表等价核验尚未启动。阶段码控制按 H2 的原 100 MiB 包络计量；系统盘准入保留 3 GiB 加全计划剩余控制量，已经实存且计入 quota 的控制字节从 900 MiB 待写量中扣除，避免重复预留。元数据检查的原 8 MiB 默认保持；14 项相关回归通过，见 `sse-phases-capacity-unit-r01.log`。

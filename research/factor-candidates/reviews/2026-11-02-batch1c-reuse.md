# 1c-1实现的复用与准入

依据已推送计算PLAN。冻结29条，只计算1c-1中具备输入的11条；REOPEN四条缺合规完整停牌/09:35前状态，RULESET-04缺已核退市整理字段语义，均停在该项。total_a的三板块股票日小查询已返回同一行的流通/总A股股数；空证券日不作全缺失证明。

| 既有函数 | 本轮用途及必要扩展 |
|---|---|
| run_factor_candidates_batch1a::load_inputs/read_checked/reference_manifest | 直接复用1a签收输入与参考身份；原月片只有circulation_a、is_st，未保存instrument status/board/special_type或total_a，所需新增字段不能假定存在。 Doris单日页、39个月片SHA、764交易日/81热身日、逐日PIT股票池；1a正式输入manifest及8项既有测试；本轮B2已回读2026-07月片24样本 |
| run_factor_candidates_batch1a::lifecycle_grid/attach_industry/write_frame | 直接复用池规则、严格snapshot_date<D−1的行业合并和原子Parquet完整回读；新1c不改1a入口。 深市上市/退市区间端点含、沪市另需当日instrument成员；跨两市同业；1a签收601日两市名单和764日L1复核 |
| factor_candidates_batch1a::industry_relative/_deletion_medians | 复用精确剔除本股中位数；1c按用户P1a2.5另要求至少5个其他有效成员，不能原样忽略最小成员数。 正规模量先log，未知行业/小行业传播缺失；原signed peer测试及已读函数实现 |
| anchors/l1_io::sql_l1_day_page/read_l1_day_page/fetch_l1_day | 保留默认列和旧调用行为，必要时增加受白名单限制的可选投影，补total_a；不能复制网关或使用区间/JOIN/聚合SQL。 单日、代码范围、账户共享槽、百万行/64MiB/120s；已读完整取数函数、日线schema及1a 15280次查询实测 |
| verify_factor_candidates_batch1a::inspect_panel/verify_formal_pool/audit_samples | 复用逐年市场缺失、同族相关、正式池身份思路；固定33条和stock_features调用不可直接用于1c，需窄适配及独立标量复算。 每族10股票日，离散精确，浮点1e-6/1e-8；T日未来字段扰动；1a330项比较与报告；当前1a代码保持不改 |
| REGIME-REOPEN/LISTINGAGE数据准入 | D前先核新增L1字段、全上市历史完整性和T日09:35可交易状态；不得用T日全天volume或缺成交推定停牌/复牌，也不能把2023缓存起点当上市日。未满足的按本轮停止条件处理。 原始上市日起完整交易日历；is_suspended只可用于T−1及以前，T日须已核事前状态；现有族data均保留to_check，1a已知open可观测性缺口不能用于替代停牌证明 |

run_factor_candidates_batch1a的read_checked/write_frame/load_inputs/reference_manifest、lifecycle_grid/attach_industry直接调用；1a签收39月片及参考完全只读。新模块只实现冻结1c公式；每股完整交易日历计算可16进程，原生线程1，行业相对复用industry_relative并补至少5个其他成员。新验收器调用verify_formal_pool，独立标量/Decimal和逐股同业中位数复算，不用生产公式生成期望；十个审计日期可至10进程。1a固定33列入口不适合1c，故新增窄入口，未复制或改动1a业务公式。

L1可选投影及其默认兼容性见round7-checks-reuse；新增输入按39个月片、只留board/special/status和同一股本行，查询共享2个账户槽，每条单日/代码范围且分页预算不变。类别原生字典含未知/缺失，不生成有序整数。实际限价不足以判断无涨跌幅限制时保留未知，不从上市阶段或ST标签自动替代。

运行预算与停止条件沿计算PLAN；先首月池/列/缺失/类别检查，再全期和独立验收；scope总CPU1600%、memory.max100GiB、swap0、交易窗口冻结。人工停牌样本从wenjie已签收参考的一个有界分片抽样（无新RQ/SQL），只用于审计停牌例，不替代REOPEN完整输入。

测试覆盖投影注入拒绝/二分/旧签名、上市日龄边界与左截断、同版本股本shift、T日未来字段扰动、实际限价舍入、类别未知/缺失、同业成员阈值与独立标量对照。测试和全程资源实绩见验收凭证。

校验器允许单独指定已推送生产SHA，并逐字核对四个生产源码文件与当前版本相同；校验SHA与生产SHA分别记入验收。未来信息比较覆盖数值、原生类别及缺失，按列名比较；持久年片经ObjectPublication.readback_sha256完整原生GET/SHA核对。控制证据预算64MiB，覆盖guard日志和重定向同时保留的峰值；显式nullable Boolean转换避免逐股审计重复产生类型转换警告。

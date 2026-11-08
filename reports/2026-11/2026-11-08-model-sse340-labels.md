# 沪市 340 对手价标签

执行范围为 L1–L3；依据 `d20cb2d9` 的 PLAN 和 H1–H11。运行账户为 wenjie；输入只读，深市已签收对象不得写入。

## 开发前函数级复用评核

| 已有入口 | 覆盖的需求及证据 | 决定与限制 |
|---|---|---|
| `szse344_quotes.normalize_quotes`、`iter_snapshot_summaries` | 七列投影、稳定排序、相同重复合并、冲突拒绝、起点按需回溯至 09:25；已有合成测试和深市 V3 全期收据 | 原样调用；函数不限定市场，无须修改深市源码 |
| `szse344_quotes.build_quote_labels`、`szse344_data.label_reference/enforce_label_floor` | 四窗时间加权、无对方报价的限制价替代、排除原因、股票池及有效标签下限 | 原样调用；沪市参考适配只提供实际限制价、停牌、新股状态，不按代码推算涨跌幅 |
| `prepare_szse344_labels.reference_frame` | 严格验证 L1、简称、逐值停牌复核及上市交易日龄 | 复用其验证语义；沪市已有合并 universe，直接适配相同字段。深市特有的 U4 缺项名单不得套用于沪市 |
| `produce_szse344_quotes.verify_receipt/scientific_payload`、日级签收流程 | 四份载荷完整回读、科学身份、日级恢复、并行日期调度；深市 683 日实测约 43 分钟 | 复用完整回读和日级提交顺序；账户、参考来源和输出根由沪市入口绑定。原脚本的 wangly/B4 全局常量不直接用于沪市 |
| `produce_szse344_quotes.audit_day/size_bands`、`summarize_szse344_quotes.paired_moments/combine_moments` | 排除、封板、重复、容量分位和 VWAP 对照 | 直接调用纯归约；市值仍用 `lagged_float_a_market_cap` |
| `QueryPlan.for_research`、`snapshot.account_sql` | 单日范围分页、共享 SQL 上限、预算二分 | 通过原快照入口使用；不新建 SQL 配额或原始快照缓存 |

## 输入与资源登记

- 因子集合：`cbb07fd89a3a3a6c451bd81c34cf4834ad670cb688c07acdb7d86595b1cbd158`，683 日、340 列、1,560,216 股票日。
- 分钟价格清单：`94389dab41086c6bfbf6920f6b647699efd3049189baee274ebeb7e292dfeecf`；只用于来源及事后对照，不替代快照。
- 参考来源：已签收 XSHG/v1 的 601 日 universe，加已签收增量输入的 2026-07 至 2026-10 universe。来源逐文件 SHA 回读，股票池逐日核对生产身份。
- 先完整核对参考覆盖，再发 L2 查询。原始快照仅在内存；持久输出包络 2 GiB，控制记录 128 MiB，热暂存 8 GiB。搜索另预留 4 GiB 持久量；全账户其他任务保守预留 110 GB，故障余量 20 GB。启动时按账户实测占用核对，不用 S3FS 的 df。
- 本机专属目录：`D:/MG/_TaskRuntime/sirui/sse340-20261108-01a1bb92`，测试及有界操作证据预算 256 MiB。正式源码和报告保存在 Git；测试成功日志摘要进入报告，测试载荷验收后释放。阶段未完成时保留恢复材料，复查日 2026-11-12。
- 服务器：guard 16 核、100 GiB、swap 0，交易日 08:50–09:35 自动冻结。搜索期间独占 16 核；协调登记为 `sse340-wenjie-window.json`。

## 执行状态

L1 已通过：683 日、1,560,216 股票日无参考覆盖缺口。实际参考来源中，20 个非新股股票日为两侧零限制价，保留为无涨跌幅限制状态；不生成限制价格。原生审计路径为 `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/reference-audit-9722603df800.json`，SHA `9389a5c2d3de8342317f17b4da11106ba9862ea7bd2c1d75408fec20bc7a2c6f`，执行源码 `9722603df800dd59e41fa6e1b712e9672b15f41e`。

Windows 来源、无价格限制、深市标签回归共 33 项通过；日级恢复、速度门及生产回归 20 项通过。深市合同 SHA 仍为 `2d813985066d575f231032f8d25379eafcea45b88a2e9962ea668b16c4b21527`。

L2、L3 尚未签收。新入口先依次运行指定三日，以读取、解析和按股归约的实测墙钟均值外推 683 日，不再除 SQL 并发或 CPU 核数；超过 3 小时即停止。通过后使用正式起始日期的 4/8/14 进程批次选吞吐最快的配置，自动完成 Development 及其余日期；全部日级载荷完整回读后发布集合。

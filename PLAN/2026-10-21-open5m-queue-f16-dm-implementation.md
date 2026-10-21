# 沪深排队余量、f16 与 DM 实施计划

**目标：** 实施用户已决定的 A/B/C；本轮只做 2026-06-30 定义验收，业务只在 wenjie，16 核 / 100G，无 Doris 查询。

**实现与复用：**

| 入口 | 评核与决定 |
| --- | --- |
| formal_impacts._queue_dilution_arrays / _queue_dilution | 扩展公共数量合同，以 ReplayPlan.orders.initial_quantity 和 classifications.has_visible_add 提供原生证据；公开输入用 visible_initial_quantity/visible_has_add。旧申报量仅保留显式历史选项。全部冲击消费者共用此入口。 |
| formal_engine 的 IMPACTS builder、StructuralCalibrationConsumer | 向公共冲击入口传已有 ReplayPlan，避免重建原生回放；p03 的 liquidity_only 投影沿用原实现并更新参数观测身份。六核不消费冲击及 DM。 |
| formal_factor_input.parameters_for_input / score_queue_priority_component | 只取消 queueimp_same/frontkeep 的公开 display_only；公开输入已按 pX 表达纯成交价格、ahead=0，不改替换层。 |
| project_depth_match_events / aggregate_depth_match | 投影按原生分类筛掉 initial_quantity=0 且无 visible add 的订单；保留盘口、分数及归约；显式历史订单域用于复现。 |
| run_sse_visible_v3_acceptance.prepare / source.stock_inputs | 复用认证 manifest、全部分片 SHA、固定 v6、冻结 R19 定义验收入口；R19 不作为新生产参数准入。 |
| common.evaluate / compare_union、branch_reductions | 复用引擎评分、现有分支贡献与 union 充分统计；各股三遍为独立 CPU 任务，共享一次准备的只读输入。 |
| r2 full.json.gz / dm-domain.json / engine-timing.csv.gz | 直接读历史向量、W7 敏感性及统一域答案；按已测单遍耗时降序派发，不重算历史。 |

**执行：** W1 原生 A/C 与注册身份、相关测试形成一个完整提交；W2 沪市 B 与回归另提交；W3/W4 验收脚本提交后同步 wenjie。一次性派发全市场每股三遍，000725/300750 等重任务最先开始，无代表股阶段。三股双扰动仅核对 A/B 相关路径；p03 仅三股并报告正耗尽数和中位数。W5 只复用本轮已有贡献或引用原设计，不额外运行引擎。

**资源与产物：** 上轮主三遍 CPU=10,849.385 秒，预计本轮约 11,000 秒；16 核有效计算约 12–15 分钟，另计认证读取及准备。只在 tmpfs 共享本轮输入/union 比较的有界工作集，峰值上限 8 GiB；全 scope 100G。持久 S3 只保留规范三遍向量、充分统计、计时、测试/身份与比较 CSV，预算 64 MiB，报告证据预算 16 MiB。无新增原始缓存、逐笔或订单评分的长期副本；本任务热中间文件在比较验收后删除。认证缓存、r2 规范向量和参数保持保留，复查日期 2026-11-21。启动前核对 wenjie 系统配额、热暂存及指定 S3 前缀/活动任务预算；不查询 wangly，版本只引另一任务回执。

**验收与提交：** 每次提交前 fetch 并快进最新 main，只暂存本任务文件；提交后核对远端包含，wenjie 依赖检查后快进。记录本地、GitHub、wenjie 同步、业务运行四项状态；模型配置和实际 turn 均 gpt-6.1-sol / xhigh，无子代理或业务模型调用。

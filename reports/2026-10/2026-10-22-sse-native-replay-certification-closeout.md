# 沪市原生回放认证收尾

执行日期：2026-10-22。依据为 [r3 报告](2026-10-22-sse-native-replay-certification-r3.md)及其 `2026-10-22-sse-native-replay-certification-r3-evidence/`。本记录落实用户决定，不修改 r1–r3，也不实现适配器。

1. **版本。** 沪市适配器显式传入 `sse-native-resting-v2`，采用“截止前同时间戳撮合闭合”。全局默认是否切换留到适配器轮。依据：r3 第 1、6 节；`closure/`、`layered-analysis.json`、`report-metrics.json`。31,372,036 段时间跨度均为 0；v2 完整可比 29,620 个股票日，W5 不等为 0，截止闭合 7,477 单。
2. **停牌排除。** 采用候选 (a)：`[09:30, 09:35)` 任一快照阶段码不等于 3，整个股票日排除。四例为 `2024-10-08/688615`、`2026-06-01/600421、600599、600696`，均出现阶段 8、空盘口及冻结的累计成交；触发价格与开盘价 ±30% 吻合，其中 688615 开盘 390.00、成交 507.00，600696 开盘 0.66、成交 0.45。**推测**是无涨跌幅限制股票的盘中临时停牌，阶段码官方含义尚未核实。依据：r3 第 5 节、`known-phases.json`、`known-phase-flags.jsonl.gz`、`q1-alignment-and-phases.json`、`phase-report-audit.json`。候选在有逐笔母集额外排除 0，在全快照母集另命中 43 个仅快照股票日。
3. **同刻撤单。** 同刻相邻全额撤单按普通撤单处理，不加专门口径。依据：r3 第 4 节、`cancellation-samples.json`、`report-tables/`；登记的集中性和分布预测未成立，来源身份不能由现有字段确认。
4. **限制。** 快照没有亚秒时间；委托队列只核对 2 天；虚拟撮合帧仍有 6 个价格、23 个数量不等；纯顺序错误在外部检验中检出率低，FIFO 由成交消息中的被动方编号在内部核对。依据：r3 第 2、3、6 节及 `time-policy.json`、`queue-semantics.json`、`opening-rule-audit.json`、`power/`、`layered-analysis.json`。各层分母分别保留。

适配器轮须完成四件事：`formal_lifecycle.py` 等调用方目前不传 `replay_options`，需要显式选择 v2；`sse_order_research` 自有回放循环目前不认 v2；订单重建诊断尚未记录 v2 的截止闭合依据；对停牌股票日上的严格回放报错实施上述整日排除规则。性能轮保留现有输出、默认值和异常行为。

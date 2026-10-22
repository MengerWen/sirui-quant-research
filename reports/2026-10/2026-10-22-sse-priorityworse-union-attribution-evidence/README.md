# priorityworse、union 与订单归因证据

规范服务器目录：`wenjie:/home/wenjie/hdd-store/outputs/sirui/sse-priorityworse-union-attribution-20261022`。原始认证缓存及冻结 R19 参数仅在 wenjie 读取，本目录不包含原始逐笔或完整逐订单数组。

- `w1-selection.json`：b5c95384 对应向量的买卖各前十股及两只固定股，共 22 股；相对差分母沿 r2，代码升序打破并列。
- `w1.json.gz`：W1 44 遍参考向量逐位核对、逐股分方向配对变化、分差、离线置零、有限匹配样例、缓存和执行身份。scorer 返回值未修改。
- `w1-guard.json`、`w1.log`：W1 完整 scope 与业务计时、CPU、内存及退出状态；业务代码 ba08dd47。
- `unit-guard.json`、`unit.log`：f05a8ded 上 44 项相关测试通过。
- `unit2-guard.json`、`unit2.log`：ad623c57 上 86 项测试通过，包含统计、订单身份对齐、无证据混淆、调度和根分量回归；与首批有 3 项重复。
- `model-check.json`：主会话配置与本轮实际 turn_context 的 gpt-6.1-sol / xhigh 核验。没有子代理或业务模型调用；应用内部不可逐调用覆盖的辅助调用不在证明范围。

W1 采用实际 local-best 边比较。只计改配旧单自身与包含对应新单的双端分差分别保存；后者遵循正式双端最大分归属。`causal_status` 为字段差异分组的记录只证明观察到相应合同差别，不自动证明唯一原因。

完整结果的唯一来源为服务器 `market-final/full.json.gz` 及 136 个带哈希分片；完整股票日向量和所有逐股 union 充分统计由该入口读取。Git 中仅保存下列有界导出和验收凭证，不复制完整订单数组或认证输入。

|材料|用途|
|---|---|
|`delivery/summary.json`、`source-comparisons.csv`|2,888 股、三版、352 列的核对摘要和逐列相对差、缺失变化、受影响占比、秩相关|
|`delivery/priorityworse-before-after.csv`|静态受影响 132 个源列、px/act 改前改后的全部统计|
|`delivery/union.json`、`union-comparisons.csv`|全市场及原 30 股相关；板块、一阶二阶交叉矩、四族及成员赢家混淆计数|
|`delivery/order-attribution.csv`、`column-attribution-summary.csv`|逐股原因金额、订单数、观测/反事实标记、未解释残差|
|`delivery/order-examples.csv.gz`、`order-closure.csv`|每原因至多三个有限例子；90 项正式值重建和分差闭合检查|
|`delivery/attribution-selection.csv`、`attribution-coverage.json`、`class3-attribution-required.csv`|每列最大差异五股名次；修正后阈值和 14 个必查范围覆盖|
|`delivery/registration-identity-check.csv`|540 个旧 v4 身份核对、262 个新身份及未变身份|
|`delivery/engine-timings.csv`、`dispatch-order.json`|每条结果真实执行提交、各次运行独立时钟、000725 三任务最先启动证据|
|`delivery/resources.json`、`scope-resource-tail-final.tsv`|内存回收 telemetry、完整业务退出前五分钟 CPU 采样|
|`market-initial-guard.json`、`market-initial.log`|首次 scope 的 memory.high 停止、CPU/内存和已保存进度事实|
|`market-final-guard.json`、`market-final.log`|恢复 scope 完成、退出 0、100 GiB/16 核限制、总 CPU 与墙钟|
|`memory-unit-guard.json`、`memory-unit.log`|13 项测试通过，其中 6 项为新增的内存/恢复覆盖|
|`registration-unit-guard.json`、`registration-unit.log`|4 项重复登记回归通过|
|`export-closeout-guard.json`、`export-closeout.log`|666010f3 上的完整结果导出及回读|
|`export-repro-guard.json`、`export-repro.log`、`export-reproduction-check.json`|d1d5fac0 从冻结 v4 身份再次导出；所有数值统计文件 SHA 不变，清理凭证不被覆盖|
|`run-identity.json`|回放 v6、参数、解释器、包版本、认证输入清单及 60 个分片检查身份|
|`task-source-boundary.json`、`execution-source-equivalence.json`|本任务提交的保护路径检查；数值运行和最终导出时核心模块 Git blob 一致|
|`final-model-check.json`|交付前实际主会话模型/推理设置核验，不含会话指令或凭据|
|`delivery/cleanup-plan.json`、`cleanup-verified.json`、`cleanup-targets.txt`、`storage-closeout.json`|139 个重复进度文件的身份、删除前持久凭证、删除后缺失及保留源检查|

`delivery/manifest.json` 保留服务端导出清单原字节。清单中的两张登记 CSV 在本地分别映射至本证据目录同级的 `2026-10-21-sse-visible-v3-columns.csv`、`2026-10-21-sse-visible-v3-substitution-rules.csv`，不重复保存在 delivery 中；映射见 `artifact-layout.json`。其余 18 个清单文件仍位于 delivery。Git 按仓库规则规范文本换行，清单 SHA 对应下载回读时的原始 LF 字节。

进度入口已经按清理凭证退役，完整结果入口继续有效；不要把已删除 progress 当作损坏输入重新计算。后续复核从完整头读取或直接池化充分统计。材料复查日 2026-11-22。

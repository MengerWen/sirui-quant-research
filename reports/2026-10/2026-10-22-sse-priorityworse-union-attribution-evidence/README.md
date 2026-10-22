# priorityworse、union 与订单归因证据

规范服务器目录：`wenjie:/home/wenjie/hdd-store/outputs/sirui/sse-priorityworse-union-attribution-20261022`。原始认证缓存及冻结 R19 参数仅在 wenjie 读取，本目录不包含原始逐笔或完整逐订单数组。

- `w1-selection.json`：b5c95384 对应向量的买卖各前十股及两只固定股，共 22 股；相对差分母沿 r2，代码升序打破并列。
- `w1.json.gz`：W1 44 遍参考向量逐位核对、逐股分方向配对变化、分差、离线置零、有限匹配样例、缓存和执行身份。scorer 返回值未修改。
- `w1-guard.json`、`w1.log`：W1 完整 scope 与业务计时、CPU、内存及退出状态；业务代码 ba08dd47。
- `unit-guard.json`、`unit.log`：f05a8ded 上 44 项相关测试通过。
- `unit2-guard.json`、`unit2.log`：ad623c57 上 86 项测试通过，包含统计、订单身份对齐、无证据混淆、调度和根分量回归；与首批有 3 项重复。
- `model-check.json`：主会话配置与本轮实际 turn_context 的 gpt-6.1-sol / xhigh 核验。没有子代理或业务模型调用；应用内部不可逐调用覆盖的辅助调用不在证明范围。

W1 采用实际 local-best 边比较。只计改配旧单自身与包含对应新单的双端分差分别保存；后者遵循正式双端最大分归属。`causal_status` 为字段差异分组的记录只证明观察到相应合同差别，不自动证明唯一原因。

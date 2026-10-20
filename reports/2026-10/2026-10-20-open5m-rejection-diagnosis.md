# Open5m 普通日和压力日拒绝诊断

## 边界与复现

本次检查普通日 `2025-04-02` 的53股和压力日 `2024-12-30` 的45股。保持原股票池、严格修正合同和09:35排他截止，不读取窗口后的消息。原始三表、订单身份和逐事件状态只留在公司服务器内存；持久材料仅包含股票日汇总、不可逆输入身份和查询遥测。

正式核采集入口在 `6a6f1c73c1d45aa668167414b8d846945ebde9dd` 对 `2025-04-02/000037` 复现闭合拒绝，控制器墙钟50.700秒。规范记录位于 wangly 的 `outputs/sirui/corrected-replay-344-recalibration-20261020/kernel-diagnostic-000037-r01`；源行未落盘。现有三条源消息和一条其他证券后继消息的合成回归证明，缺失闭合证据时必须拒绝，证据合规时可以闭合；09:35消息不能作证。

## 函数级复用决定

| 现有函数与调用链 | 决定及检查范围 |
| --- | --- |
| `build_calibration_query_plan` → `QueryPlan.for_research` → `iter_raw_day_by_code` | 直接复用正式核入口的字段、范围分页、parser4及排他截止；完整股票池提供频道证据，不另建SQL入口。 |
| `build_calibration_event_block` → `ReplayPlan.from_events` | 与 `ReplayPlan.from_tables` 逐股票日比较不可逆身份和完整分类，核对规范化是否改变原生输入。 |
| `ChannelClosureEvidence.from_tables` → `ReplayPlan.with_channel_closures` | 直接复用公共同频道后继规则、冲突检查、日期和截止校验，不复制闭合算法。当前核采集调用链没有传入跨证券证据；是否构成实际拒绝原因由实测判定。 |
| `validate_replay_plan` | 修复前后使用同一严格验证，不改未知引用、歧义或终端闭合门。 |
| `certify_native_replay_foundation.raw_ledger` | 只复用无IO的独立数量账本函数，不调用该脚本的历史原始缓存、全天认证或快照查询。 |
| `observe_scope_resources`、`scientific_code_identity` | 直接复用实际guard和科学源码身份；不把进程数上限算作实际核利用率。 |

新增入口 `diagnose_open5m_replay_rejections.py` 只编排上述能力及98股的汇总比较。已有全天认证入口的固定日期、全天输入和缓存接口不符合此次范围，因此不直接运行。诊断最多两日，每日160条SQL，100G/1600% guard，12个单线程计算进程；混合取数阶段使用parser4，诊断计算在读完后开始。核验期沿用持久新增2GiB、热暂存8GiB、系统盘新增50MiB上限。

## 验证状态

Windows 的三项诊断回归通过：区分漏传频道证据和源窗口闭合不足、保留M型撤单歧义拒绝、拒绝截止外证明。完整98股的真实结果尚未签收；不能据此发布参数或启动601日阶段。

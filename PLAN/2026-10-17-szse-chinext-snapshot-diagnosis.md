# 2026-06-30 深市快照与回放差异诊断

范围为单日 `[09:30,09:35)`，包含开盘集合竞价初始化。只读诊断，原回放、A+C、因子及冻结面板均不修改、不重算。仅 wenjie 执行，wangly 不访问。主会话配置和实际 turn_context 已核对为 `gpt-6.1-sol / xhigh`；无子代理或额外模型请求。

## 函数级复用评核

|入口|实现、调用与证据|采用方式|
|---|---|---|
|`sse_stage1_common.load_raw/sha`|完整 manifest 的逐页 SHA 校验后读 parquet；上轮全量 2889 股认证；输入加载约数十秒|直接复用既有三表，不触发 collect，不复制输入|
|`szse_quiet_snapshots.read_snapshots/snapshot_gateway/quiet_frames`|上轮 8 个 code 范围页，284367 返回行；静默窗两侧严格超过 500ms、排除末 500ms；现函数只取十档字段|原函数和分页网关直接复用，通过任务局部列注册增加成交累计值、来源时间及 JSON。一次获取后只读 tmpfs 快照文件|
|`snapshot.events.build_event_stream`|按 channel、原生 seq 稳定排序；整数价格 10000 倍、数量 int64；已读 normalize_order/trade/cancel 和时区合同|直接复用身份与排序，不按时间重新排序逐笔流|
|`algobench.szse_replay.ReplayPlan.from_tables/SZSEReplayBook`|复用初始块分类、M 余量、U 定价、数量账本；上轮 2888 股严格成交通过；已有 finish_event 检查点采集|诊断子类在 finish_event 后按需要捕获十档与差异价位订单；状态转换只调用原类，不新增交易规则或修复开关|
|`audit_szse_replay_validation.audit_stock`|上轮静默对照逐笔 begin/apply/finish 及深度比较|沿用同一调用顺序和 quiet_frames，先复现 000/001 的 100%。新增累计成交三元组位置索引、档位差异及生命周期汇总，现函数没有这些输出|
|`audit_szse_replay_rules.execute`|fork 共享输入、股票并行、worker CPU 与输出身份；上轮 16 核连续性约 13.5 实际核|沿用 fork 股票并行与计时方式，30 股主板/创业板各 15 股，各含高中低活跃 5 股，4/8/16 进程对照|
|`run_guarded.py`、`run_windows_pytest.py`|100G/16核 scope、交易冻结、独立无窗口测试与资源凭证|所有真实运行受 guard 保护；本地提交推送后 wenjie 从 GitHub 快进同步|

## 对齐及验收

累计成交量从缓存第一笔集合竞价成交累加，每条 trade 消息只计一次，同时累计笔数和最后成交价。相同三元组对应的委托/撤单位置区间不能唯一识别；主指标在该区间内选择最接近快照时刻的因果位置，并另记区间宽度与范围，禁止用盘口相等来反选对齐位置。无精确三元组匹配的快照单列，不伪造匹配。

同一快照比较原回放与 A+C。分别报告全部与静默子集、全体与排除已知引用缺口 302132 的统计。按板块记录双侧一致、首个差异档位、价格/数量差、符号、tick 距离和差异价位订单的类型、时段、成交、发布价格与存续时长。新读数据按原口径不能重现 000/001 静默 100% 时停止全量诊断并查因。自己的实现错误修正后继续；数据差异保留并继续。

先用 30 股计时与确认输出身份，按事件量和 CPU 秒机械外推全量，审查后再全量运行。报告不能把成交三元组确定误写成全部委托事件位置唯一确定。官方条款只引用实际取得的原文。

## 存储与到期

- 唯一三表来源：`/home/wenjie/hdd-store/outputs/sirui/sse-reconstructed-seq-20261010/szse-input`，沿用上轮来源 SHA，不写新增原始逐笔。
- 快照暂存：`/tmp/wenjie-szse-chinext-diagnosis-20261017`，tmpfs，任务上限 2 GiB；快照原始 JSON 只在公司服务器。快照与三表共用内存不超过 100G。启动前实测 tmpfs 可用约 349 GiB，系统盘账户余约 2.13 GiB，系统盘只新增小型已提交源码；不安装依赖。
- 持久结果：`/home/wenjie/hdd-store/outputs/sirui/szse-chinext-snapshot-diagnosis-20261017`。聚合、身份、测试和资源摘要预算 32 MiB；服务器差异价位/订单派生明细预算 256 MiB；压缩峰值 512 MiB。未知 S3 硬余量单列，只执行有界单日任务，不扩大写入。
- 本地 evidence 仅聚合、派生分布、来源与资源证明，预算 32 MiB，不导出公司原始快照和逐笔身份。不重复保存冻结面板或上轮矩阵。
- 快照用于本任务各阶段重试与证据核对，验收、持久回读及摘要签收后删除本任务 tmpfs 暂存，保留输入 SHA、schema、覆盖、差异分类、代表性派生证据及删除凭证；删除后不能恢复当次原始快照字节，只能通过有身份校验的来源重新研究。持久派生证据 2026-10-24 复查用途；不创建定时任务。

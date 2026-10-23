# 沪市适配器收尾实施计划

目标：用三项决定后的参考核对深市默认，清理公开参照，完成真值时钟及 Q_equity 对照。

范围：wenjie，2026-06-30，认证深市缓存，排除 302132。不访问 wangly、Doris 或真实沪市输入；不定参、不生产、不做 IC。主会话已核对 gpt-6.1-sol / xhigh。用户指定直接实施，无交互确认、子代理或临时 worktree。

## 函数级复用决定

|函数|决定、合同及证据|
|---|---|
|server_inputs.load_raw / run_sse_visible_v3_acceptance.prepare|复用逐片 SHA 校验、冻结 R19、四类基线和原 352 列清单；原 A6 输入 471 秒、15.58 核；缓存分片哈希失败整轮停止|
|run_sse_visible_substitution_acceptance.native_worker|复用五股原生引擎及 DM/撤单列；原 A8 五股 273 秒；对齐 r2、v5 参考列，修正前后各跑一次|
|sse_visible_v3.public_order_facts|扩展零可见订单的自动撤单排除元数据；不导出隐藏类型，不改变原生深市默认|
|sse_visible_input.substitute_public_input|修正公开标签、自动撤单和动作公开价格的派生量；当前跳过 Qv≤0、保留原标签和部分后态派生值；针对实际调用链补回归|
|event_prestate._side_relative_prestate / _action_level_price|原函数在回放时读取当时完整盘口，但使用原动作价；替换层拿到的 top_n 不能回答任意公开价位查询。新增 public_price_level_quantities，仅以公开挂出/成交/撤单增量分组累计，保持整数数量和严格动作前查询；不改共享前态回放模块。合成价位账本测试与12条独立盘口样本验证其定义；000725 全部输入构造111.4秒是端到端实测，不作为该 helper 的单独耗时|
|event_prestate._PostStateFrame / replay_options.temporal_quote_frame|复用后态持有和盘口列投影；后态中的动作身份及 *_pre 字段仍对应同一动作前参照；公开成交价、逻辑入场前排量和价位量在公共替换层统一|
|sse_public_adapter.build_public_input|复用原生盘口和公共整数生命周期；仅在公开定义确实要求时修正派生字段|
|run_sse_adapter_acceptance.loop_inputs / publication / TruthClock / remap_input|复用认证深市转公开消息、真值及 Q_equity 端点映射；不调用 prepare/smoke，不读取退役沪市输入|
|run_sse_adapter_acceptance.pool_run / engine_values|沿用 16 worker、原生线程 1、64GiB 预留/76GiB scope 准入、重股 8GiB；完整向量仅在内存归约，000725 先完成|
|formal_exactness / frame_digest|复用精确身份；表行序和 dtype 均核对；白名单单独静态扫描及动态扰动，不用忽略列制造通过|
|substitute_public_input / build_formal_event_replay / engine_values / error_table|C2 的 act 全市场对 v5 复用同一 S 构建链和误差归约。C4 的30股若已逐位等于 v5 且向量哈希相符，复用已证明的数值；其余股票仅构造 S 并运行 act，不重复 H 或 Q。代码差异路径须只含验收脚本、计划及报告；该阶段纳入服务器累计两小时预算|

## 执行与提交

1. 提交验收入口，C1 用 r2/v5 逐位核对五股；旧 472 项逐列映射三项决定的全市场实际影响列。若新参考失配，对 a2e244a8 后的深市路径提交定位，保留原逻辑。
2. C2(a)、(b)、(c) 各自测试、提交、推送；每次共享文件变更及提交前 fetch；不暂存其他任务文件。
3. C3 测试单独提交：静态读点、10 只分层股票 px/act 单列扰动；输出变化的字段必须统一。
4. C1 修正后复跑；C4 真值输入全市场、px 全市场、act 原 A6 30 股，000725 先单独完成；有不等保存最多 30 个样本并继续。
5. C5 共用输入及 S 向量；稳健尺度 IQR/1.349→标准差→零尺度，逐列误差及 Spearman；不判断接受性。
6. 回读保留证据，删除本任务热暂存并留收据；报告四项状态和 SHA。

预算：开发约 2 小时；guard 有效墙钟累计≤2小时，C1≤20分钟、C4≤75分钟、C5约25分钟；冻结扣除按 guard 事件。沿用上轮正式并发，不做进程矩阵。报告≤20分钟。

## 存储准入

唯一持久目录 `/home/wenjie/hdd-store/outputs/sirui/sse-adapter-closure-20261023`，保留身份、哈希、差异计数、≤30个样本、误差表和资源计时；最终≤64MiB，发布/重试峰值≤128MiB。完整因子向量只驻内存，后续读取方是本轮比较归约器，不长期落盘。

热根 `/tmp/wenjie-sse-adapter-closure-20261023`，tmpfs，额外峰值≤4GiB，纳入100G。现有原始缓存和参考只读、不复制；输入和 Q_equity 同一进程持有，阶段结束释放。热副本消费者结束、持久摘要回读验收且无引用后删除，留精确收据；复查日2026-11-23。

起点个人 ext4 6,668,144 / 10,000,000 KiB，约3.18GiB余量；/tmp 可用约350GiB，但账户仍受100G guard约束。初检 wenjie 无业务进程；同账户新增任务启动前重查。S3FS 合成 df 不作为配额；本任务只进行有界小文件写入，单独记录实时配额不可得的限制。

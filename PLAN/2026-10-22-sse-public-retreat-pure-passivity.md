# 沪市公开撤退分、纯成交计入与余量被动性实施计划

**Goal:** 在 wenjie 的认证 2026-06-30 缓存上修正公开定义并验收，深市默认保持逐位不变。

**Architecture:** 沿用公共输入、原回放、配对、匹配、评分与归约。公开输入显式区分 v3 历史与 v4 当前定义；所有行为差异受 public_order_behavior 及版本控制。默认公开输入为 v4，v3 只作复现。

**Tech Stack:** Python、NumPy、pandas、既有 v6 回放、R19 冻结参数、run_guarded.py。

## 范围与保守选择

- 只连接 wenjie，不检查或更新 wangly。禁止修改 replay/、event_prestate*.py、BBO 图算法、深市默认；零 Doris 查询，不做定参、生产、IC、标签或模型研究。
- 用户已决定 C1–C3，按既有主目录 main 执行，不另建 worktree，不调用子代理。不设速度门或额外性能试验。模型配置与本轮实际记录已核对 gpt-6.1-sol / xhigh；应用内不可逐调用覆盖的辅助入口不在此证明范围内。
- 27 股采用原复核目录保存的 selection.json，不用重新运行选股算法产生的名单替换。30 股采用 r2 pilot 的成功股票。全市场排除 302132，每股只构造 px/act；深市全市场向量只读复用。
- 有限浮点比较 uint64 位模式，双方 NaN 等价。未受影响列按静态依赖确定，不能看到差异后放宽名单。现存沪深定义差据当前 r2 原始向量核实，不改深市以迎合相等要求。

## 函数级复用评核

|入口|实现、调用链和既有证据|决定|
|---|---|---|
|formal_factor_input.public_response_profiles；response_retreat_profile_array|四个经典调用点共用前者；后者验证尺度、数量有效性，使用原指数数量缩减核。r2 000725 px/act 单遍约 281/262 CPU 秒。|扩展公开入口，Qv 取公开 lifecycle.submit_qty，退价输入零；其余分量不动。v3 保留原撤量比。|
|parameters_for_input；PairReducerSink display_only|display_only 在候选归约之前屏蔽新单并进入缓存身份。|v4 只给 priorityworse 启用；f13/f33/f40/targetrepair 恢复全部公开候选。保留深市参数对象。|
|_compute_f40_path_score；match_f40_sources；score_f40_paths|先建成交片段、再全局匹配与路径评分。原 public 生命周期过滤会改变其他订单路径。|v4 使用完整公开生命周期；复用原 ord_type=L 门与价格核，不改匹配算法。|
|formal_response_actions 编码、formal_response_templates 参考准备|两个准备入口分别将纯成交标为 target 市价；active 分支另有初始成交标记。|仅 v4 target 资格使用公开有效价；保留 active、eventmatch retreat=0 和真实市价单原生门。|
|public_escalation_scores|公开 f36 价格分支要求两端挂出；其余使用原链质量、数量守恒与主动性分支。|v4 对所有有公开价格的边复用同一公式。|
|display_marketability；f06；x06|f06/x06 使用显示时盘口，其他上下文 x02/x15 有独立规则。|v4 改用入场前盘口，初始成交订单 marketability=1；v3 保留显示时计算。|
|registration_rows|逐列科学合同哈希，公开 union 库存和来源定义已经集中。|保留 v3 生成入口；潜在受影响根列和传播列产生 v4 身份，未变列保持原身份。|
|review_pure_execution_samples.inspect；common.prepare；source.stock_inputs|完整 60 分片哈希、频道见证、冻结环境、回放与公共事实。缓存约 568 MB；前轮 16 worker 峰值约 29 GB。|直接复用，禁止查询；只保存身份与摘要，不复制缓存。|
|read_acceptance_receipt；exact_equal；metrics；compare_union|支持分片 SHA 校验、352 列、订单充分统计、L/P/C/R 族赢家。r2 市场续跑实测平均 15.46 核、scope 峰值约 53.6 GB，含八遍构造。|直接复用比较与归约。新运行只两遍；订单证据限于抽样，union 以保存的充分统计和有界诊断验收。|

## 执行与检查

1. 预检缓存、参考头及分片、环境和空间；记录身份。已完成 60 分片哈希预检；新批次仍验证。
2. 实施 C1–C3、版本入口、注册和合成测试。每次提交前 fetch、快进 origin/main，只暂存本项文件；diff 检查后提交、推送并核对远端包含目标 SHA。
3. 检查 wenjie 的进程、cwd、maps、fd、工作区和忽略文件；无业务运行依赖时快进至已发布 SHA，记录实际解释器。所有测试和业务计算经 run_guarded.py，16 核/100 GiB、原生线程 1，保留早盘冻结。
4. 单测覆盖 C1 同量与减量、挂出不变；C2 五分量六列、f16 排除；C3 初始成交余量被动性为 0，兼顾 v3 重现和两个动作准备入口。
5. 30 股深市 352 列逐位复核；27 股公开回归复用在全市场任务中的结果，避免重复 px/act。代码错误修正续跑；合同拒绝单列；默认和未影响列不一致查清修正。
6. 全市场按 r2 单股耗时降序，一股一任务，000725 最先，16 worker。按已测两遍内存保守预算每活跃 worker 4 GiB、公共输入/父进程 16 GiB，总 80 GiB 内；100 GiB guard 为硬上限，逐样记录实际峰值。
7. 汇总各列改前/改后相对差、中位数/P99/最大、影响占比和秩相关。第 3 类逐列触发归因条件；具名原因、订单数和分差分别登记，未解释残差单列。union A 对照 r2 并按四族报告。更新两张逐列 CSV。
8. 报告开头分别给定义生效版本、深市默认检查、差异改善，随后列本地提交/GitHub/同步/运行状态。完整回读证据后核对空间和遗留。

## 存储预算与恢复

规范目录 `/home/wenjie/hdd-store/outputs/sirui/sse-public-retreat-pure-passivity-20261022`。持久保留压缩向量、身份、列比较、30 股检查、抽样订单充分统计与有界订单证据、日志、guard 和资源采样，最终预算 64 MiB、发布及失败重试峰值 128 MiB。读取方为本轮正确性、差异归因和报告。全期只此一日，不生成逐笔副本、完整订单长表或加工缓存；热数据仅驻内存。

现场个人 ext4 使用 6,596,504 / 10,000,000 KiB，余量约 3.25 GiB；源码及小凭证新增预算 8 MiB。/tmp 为 tmpfs，可用 367,390,552 KiB，驻留仍计入 100 GiB scope。未见其他 wenjie 业务任务；不占用 wangly 任务空间。S3 实时配额摘要暂缺，沿用前轮有界核验方式，仅启动本轮 128 MiB 峰值任务，不能以 S3FS df 推断余量。

认证输入、冻结参数、r2 参考和原抽样证据均为唯一来源，不清理。新结果供定义验收复现，2026-11-22 复查。删除本任务中间结果前须确认完整签收、持久回读及没有恢复依赖；不创建需清理的 worktree。重新研究需从认证缓存与已发布代码重建，本轮保留材料不提供任意逐笔回溯。

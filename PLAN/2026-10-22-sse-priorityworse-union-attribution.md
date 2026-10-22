# 沪市 priorityworse 匹配后置零与全市场验收计划

**Goal:** 核实 v4 的候选删边是否造成改配；满足至少一半解释比例后实施公开新版，完成 2026-06-30 全市场回归、union A 充分统计及剩余订单归因。

**Architecture:** 复用认证缓存、固定 v6 回放、冻结 R19、正式 scorer 和原聚合。诊断只观察正式调用并离线归约，不改生产返回值。公开新版只改变 priorityworse 的纯成交处理时点，v4 显式保留；深市默认及其他公开根分量不变。

**Tech Stack:** Python、NumPy、pandas、ProcessPoolExecutor、既有 run_guarded.py。

## 范围、选择与停止条件

- 仅 wenjie；不连接 wangly，不查询 Doris，不做 IC、标签、模型、沪市生产或定参。禁止修改 replay/、event_prestate*.py、匹配图和引擎算法。
- 主会话配置与实际 turn_context 已核实 gpt-6.1-sol / xhigh。无子代理或业务模型调用；应用内部不可逐调用覆盖的辅助调用不在此证明范围。
- 直接使用主目录 main。每次提交前 fetch 并快进 origin/main；只暂存本任务文件，保留其他任务修改。
- W1 按 r2 的相对差定义，在 b5c95384 对应全市场向量中每方向各取前 10 股，合并并补入 300750、000001。同时保留绝对差，避免相对尺度掩盖金额。W2 门槛按两方向合计的订单绝对分差解释比例，另列带符号量及逐股结果。
- W4 每个触发列至少取相对差最大的 5 股，按列分别登记，不以固定三股代替。无法证明原因的分差单列。
- 深市默认或静态未影响列不一致时定位修复并重跑相关任务；v6 拒绝单股记为不可用。认证清单或分片哈希失败、需要新增查询、修改禁止模块或深市默认时停止并报告。

## 函数级复用评核

|入口|已读实现、调用链、测试与实测依据|决定|
|---|---|---|
|common.prepare、source.stock_inputs、validate_stock_day|认证三表 manifest、load_raw 分片校验、频道闭合见证、冻结参数及事件合同；前轮 2888 股成功|直接复用；显式固定 szse-matching-episodes-v6，排除 302132，保留禁查询钩子|
|read_acceptance_receipt、exact_equal、metrics|头与 record_shards 校验、352 列 uint64 比较、双方 NaN 等价；r2 及 v4 已保存向量|直接复用；本轮重算深市全部股票逐位比较|
|score_queue_priority_component、_collect_local_best_pair_edges、_matched_pair_output|四分量共享不含价格的 local-best 边；v4 priorityworse 因 display_only 使用独立签名与缓存；输出按两端最大分及观察期处理|W1 观察匹配对象，复用 scorer 离线算不删边结果，再置零纯成交新单边；达到门槛才扩展公开版本|
|parameters_for_input、FactorInputOptions、substitute_public_input、registration_rows|v3/v4 显式合同及逐列注册哈希；test_sse_public_corrections 覆盖 v4 纯成交与历史选项|W2 增加新版，旧版入口保持；静态列依赖在运行前冻结|
|common.evaluate、diagnose_sse_public_columns.capture_products/products|正式聚合有效订单分数、上下文、union、用途贡献；订单归约按 5e-12/5e-14 闭合，正式向量另作逐位检查|复用评分与必要观察点；扩展匹配对象和 act 追价解释|
|common.compare_union、pooled_union|已有一阶、二阶、交叉矩与四族赢家计数；r2 全市场相关约 .913、赢家变化约 17.5%|沿用统计定义；新增有无证据状态的混淆矩阵和板块拆分；只传输内存中的紧凑数组，不持久化订单数组|
|run_sse_public_corrections.resource_sample 与进程池|前轮 16 worker 峰值 54.51 GB；000725 单遍约 261–326 秒，三遍串行导致尾部低核利用|复用资源采样；一股一版本一个任务，000725 三任务首先派发，其余按 v4 单遍 CPU 从重到轻；原生线程 1、16 worker|

## 执行与检查

1. 验证认证缓存清单与全部分片、r2/v4 参考结果、环境、账户空间和运行引用。只读诊断脚本先提交、推送、wenjie 快进后经 guard 运行。
2. W1 保存每股每方向匹配变化、纯成交转挂出数量、订单分差与离线置零残差；生产向量逐位核对参考。解释比例低于一半则跳过 W2，仍执行 W3/W4。
3. 达到门槛时，先增加真实匹配场景回归测试并确认可捕捉 v4 的改配，再实现公开新版、历史选项和注册身份。通过相关测试后独立提交推送。
4. W3 深市默认、公开 px/act 各一遍。每个版本独立任务；同股三个紧凑 union 捕获仅在内存会合，立即归约并释放。分片只保存股票日向量、充分统计、核对和计时。
5. 核对全部深市 352 列、静态未影响公开列及第 1/2 类 86 列。按族、板块归约 union 相关与赢家混淆；记录完整墙钟、CPU、平均核、000725 三遍及最后五分钟核利用。
6. W4 在每列最大差异股票上比较正式订单贡献，依次验证配对对象、可见价格/数量/队列和 act 追价定义；保留不能闭合的残差及有限例子。
7. 更新两张逐列登记 CSV，报告前四项结论及四项发布运行状态，核对持久回读和存储收尾。

## 存储与生命周期

规范输出 `/home/wenjie/hdd-store/outputs/sirui/sse-priorityworse-union-attribution-20261022`。最终压缩股票日向量、充分统计、逐股原因摘要、有界例子、身份、日志和 guard 预算 128 MiB，重试与发布峰值 256 MiB；系统盘源码/Git/回执预算 32 MiB。不生成逐订单持久数组、原始事件缓存或新加工缓存。临时数组只在内存，公共输入/父进程预算 16 GiB，每 worker 4 GiB，共 80 GiB，guard 硬上限 100 GiB、16 核。

启动前 wenjie ext4 为 6,606,564 / 10,000,000 KiB，余量约 3.24 GiB；/tmp 为 tmpfs，内存预算共同覆盖。未见其他 wenjie 研究业务任务，wangly 的任务不占用本账户预算。S3 实时可靠余量缺口沿用前轮有界核验方式，本轮仅单日 256 MiB 峰值；不能用 S3FS df 推断容量。

唯一输入及参考结果不清理。最终材料用于本轮正确性和结论复核，2026-11-22 复查。完整验收、持久回读及凭证保存后，按绝对路径和运行引用检查清理本任务重复进度分片与探针。保留材料支持重建结论，任意逐订单细节需从认证输入重算。

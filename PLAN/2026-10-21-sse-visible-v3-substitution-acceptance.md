# 沪市可见 v3 输入替换正确性验收

按 W1、W2、W3/W4、W5、W6 顺序执行。固定 2026-06-30、深市 v6 及 observable-immediate-residual 撤单合同；只在 wenjie 使用认证三表缓存和 run_guarded.py，16 进程、100G，保留交易窗口冻结。耗时只记录，不设门槛。禁止修改回放模块和 event_prestate*.py，不连接 wangly。

## 函数级复用决定

- `run_sse_visible_v3_acceptance.prepare`：复用认证清单、分片哈希检查、禁 SQL、完整频道闭合证据、冻结 R19 参数和生产引擎配置。全日三表只读取一次，父进程持有、fork 共享；不复制原始缓存。
- `run_sse_visible_substitution.stock_inputs`：复用显式 v6 计划、公开事实、历史基线。五股默认核对直接复用 `evaluate`，包含生产引擎和相位聚合，DM 用公共 `project_depth_match_events` 与 `aggregate_depth_match`。
- `differences`：复用浮点位模式比较，NaN 按双方缺失一致处理；不以容差替代逐位验收。
- `population`、`ProcessPoolExecutor`：复用活动量排序和 fork 调度，重股优先。现有 probe 带旧速度门且 DM 为占位，不能用于本轮完整验收；新增正确性验收入口，完整计算 DM。
- `compare_union` 与引擎 evidence sink：复用订单对齐、相关充分统计、族赢家和分支证据，不持久化逐订单数据。对照来源以规格为准，旧 v3 仅作差异线索。
- `build_market_impacts` / `_queue_dilution_arrays`：纯成交单投影成 L 后，L 类型本身不足以证明进入了显示队列。公开输入显式选项要求触发订单确有挂单，队列新增量使用 Qv 减初始成交量；生命周期及配对仍使用 Qv。默认路径不传该选项。此规则涉及所有消费 queue_dilution_strength 的响应分支，不能靠一份共用 qty 字段同时表达申报量和显示余量。

## 产物和空间

旧 `delivery/reference.json.gz` 保持不变。新目录 `/home/wenjie/hdd-store/outputs/sirui/sse-visible-substitution-acceptance-20261021` 保存配置、逐股三口径向量、汇总统计、受影响列和 guard 回执；预算 64 MiB，最终预计小于 32 MiB。父进程与子进程中间表和订单分数只在内存使用，完成股票后释放；不另存原始数据、候选边或订单分数。系统盘仅 Git 源码，热运行环境沿用现有目录。检查点采用有限批次更新；最终回读哈希后清理重复检查点，保留复现身份和异常证据。

## 执行项目

1. 当前已发布代码五股默认逐位核对；核实正式 344 列与旧参考的映射。旧参考保存 352 列但不含停用的 dm03/dm04，须明确补齐这四列的参考来源。
2. 审计剩余 policy/visibility 分支，证明默认路径不受影响。
3. 30 股第 1/2 类 86 列核对；300577 四成员逐分支定位，28 股旧参考逐列归因；修正后重测。
4. 全市场三遍引擎、真实隐藏字段双扰动、E2、逐列截面统计、union A；16 进程重股优先。
5. 单股/全市场 CPU、墙钟、平均核数及 000725 分阶段和 BBO profile；完成报告、CSV、证据回读与分项发布。

动态完整性核对在三次主构造之外，对两种隐字段编码分别重跑 px/act 共四次；同时逐表验证完整公开输入及后态持有表逐位相同。额外验收 CPU 单独记录，避免把七次计算报成三次。原始回放与分类固定，扰动不重新定义盘口状态。

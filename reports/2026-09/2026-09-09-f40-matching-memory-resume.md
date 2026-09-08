# F40 精确匹配内存与续算

F40 一次匹配按买卖侧分别生成候选并完成精确匹配，只合并被选中的边。同侧图独立性沿用现有合同；节点身份不能证明唯一时保留完整图处理。每条候选的资格、权重、成本扣除、节点排序、tie-break 和最终排序不变。

节点编码仅新建端点编码数组，共享候选的权重和序号列。对于已验证唯一的候选边，用“每个左节点最多一个匹配右节点”的结果按 100 万行批次查找原边，覆盖完整候选集，避免对全量候选做哈希连接；非唯一候选继续走带唯一性校验的连接。所有权重仍为 float64，没有截断、抽样或近似匹配。

F40 继续采用 4 个 worker、单日并发 1、各阶段独立进程池及归档缓存释放，内存上限保持 100 GiB。

## R16 证据

目录：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/frozen-parameters-200-6cbeb48-r16`；业务 revision 为 `6cbeb48adaf183658fe4a2eff564b2477f0ea83f`。

R16 已复制核验 4588 个文件，共 110751813684 字节，用时 1989.9489013785496 秒。全部 200 日日包及 episode、搜索门、成本尺度支持通过正式复用验证。一次匹配已完成 79 日，其中 65 日沿用 R15 receipt。

2024-11-01 的匹配正常完成，日阶段 wall 为 770.228213201277 秒；全日候选数 3841924650。股票 002456 保留 199076172 条候选，worker wall 为 630.2940547578037 秒，进程累计 RSS 峰值 48299130880 字节；000100 保留 150724583 条候选，worker wall 为 475.4779131319374 秒，进程累计 RSS 峰值 35943886848 字节。峰值字段不是单只股票独占内存。

2026-09-09 05:58:01（北京时间），处理 2024-12-30 时触及 100 GiB，由 guard 以 `memory_max_guard_cleanup` 停止。scope max 事件增加 11，OOM 和 OOM kill 为零，清理后 scope 为空。guard wall 为 3896.9035147409886 秒，外层 wall 为 3899.401523572 秒，内存峰值 107374182400 字节。该日已持久化的部分股票审计包含 2641 行，不能把信号停止后未刷出的审计行认定为遗漏股票。

R16 `evidence/hash_validation.txt` 的 4654 项全部通过。完整日包、200 日前三阶段和 79 日日级匹配 receipt 保留，未完成匹配日重新计算。

## 验证

本地定标及复用 32 项、因子及绑定 51 项通过。dense/sparse 分别覆盖 6 组双侧候选差分，逐值比较匹配表和完整匹配 JSON，核对总候选数、保留候选数和原输入不被修改；同权重 tie-break 回归通过。节点编码测试确认权重及序号列共享底层数组。新增内存测试在修改前失败。

注册数量测试与现有 54 个 scorer 对齐，未修改注册代码或增加因子。

真实续算仍需验证内存预算和业务结果。2024-12-30 完成后，应对照 R16 已保存的逐股审计，逐项比较重叠股票的候选数、保留数、匹配数、链边数、非零订单数和 matching_sha256；新增 PID、wall 和进程累计 RSS 为运行元数据。此前无法正常完成的重票没有完整旧版结果，不能声称存在完整旧版实测对照。

数学合同、实际参数依赖和输入身份未变，完整旧产物按正式 resume 校验复用，保留来源 revision。正式参数发布和最终验收仍未完成，不执行全时期完整因子计算。

## R17 执行身份

业务 revision 为 `43fb8581084683c596ba0a90160ee2c770c5488e`；部署时本地 HEAD、origin/main、服务器 HEAD 一致。认证和 clean 检查通过，旧进程均退出，按 fetch、switch main、pull --ff-only 完成精确部署。另有 13 项匹配字段精确比较及权重 uint64 逐位差分通过。

RUN_ROOT：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/frozen-parameters-200-43fb858-r17`。scratch：`/home/wenjie/hdd-store/scratch/sirui/frozen-parameters-200-43fb858-r17`。JIT：`/tmp/sirui-frozen-parameters-200-43fb858-r17/numba`。

准备进程 PID 为 2640456，launcher PID 为 2647725。结果复制按原封存 SHA256 逐文件核验，通过后才执行正式 resume。运行日志与证据均在 R17：`prepare.log`、`prepare_progress.json`、`reuse_copy_validation.json`、`launcher.log`、`formal.log`、`progress.json`、`guard_manifest.json`、`result.json`。

R16 的 2024-12-30 部分逐股审计已单独复制到 `comparison_sources/r16-2024-12-30-stock_audit.jsonl`，来源哈希回验通过。完成该日后进行真实重叠股票差分。30 分钟心跳 `200` 已切换至 R17；当前仍在结果准备阶段，尚无 R17 正式业务验收结论。

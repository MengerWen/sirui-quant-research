# 深市开盘重报与模板融合及 BBO 并行排序

对照基线为 `d3c98f6f0d6bc3e3e3606d3bdd26589f37ed6bf7`。入口为 `opening_scored_orders` 和 `reduce_opening_proxies`。本地样本包含完整 65 列、代理归约与模板证据。真实交易日全池留待 Track S 集成运行验收。

## 函数级复用

| 入口 | 保留的调用和契约 | 当前接线 |
| --- | --- | --- |
| `scan_opening_pair_rows` | `CandidateCursor::advance` 的候选可见性、原扫描顺序和 `ProductionScoreWorkspace` 的冻结 SVML | 获取残余数量门前的 log 距离，和同一行已生成的时钟差、事件间隔 |
| `opening_template_actions` | `update_local_winner` 的 tie 键、`pair_response_features` 的输出及撤单顺序 | 直接生成经核验的替代动作，仅对待复核的撤单走原标量扫描 |
| `solve_bbo_graph` | `component_csr_parallel_v1` 的组件和边序，原冻结 LSAP 和稀疏指派 | 按稠密分片或稀疏索引的工作区预算借用共享工位 |
| `score_cancel_shards` | 按整条撤单划界，动态尝试借位，按分片序归并证据 | 重股重报与冲击阶段最多 16 个工位，按重报订单缓冲预算收紧 |
| `opening_response_templates` | 原因果窗、动作强度、事件 tie 键 | 每个订单的动作在同一工位按原序取用，支持最多 16 个工位 |
| `reduce_opening_proxies` | 向量元素顺序、成对加总、缺失掩码及跨侧分母 | 复用正常订单轴，预留同侧向量容量 |

## 逐位一致性

重报与模板使用同一个准备后的股票对象、同一候选配置和完全相同的残余签名字节。重报扫描在量差通过通用候选门后访问每一行。记录量差边界时读取签名门之前的 log 距离，因而覆盖从签名门外逼近的候选。重报与 BBO 共扫时，BBO 专用筛选只改变送往 BBO 的行集。

对残余单位权重签名，记下 SVML 最高分、次高分和原 tie 键。并在同一遍候选访问中以相同输入执行原标量 `exp`、`log`、`sqrt` 和乘法。缓存键来自原操作输入，标量赢家继续走 `update_local_winner`。使用原上界剪枝，只有时间项严格低于已有分数时才可以跳过更新，等分保留原 tie 判断。

SVML 与标量赢家身份一致时，才允许用该身份复用原替代特征计算。最高与次高分间隔不超过 `1e-10`、标量或 SVML 量差距门不超过 `1e-10`，或两种评分选出不同赢家时，重新执行该撤单的原标量扫描。该阈值只决定复核，逐位保证来自原标量赢家核验。无有效种子、非单位权重、以及独立调用继续走完整标量路径。特征值完全由原 `pair_response_features` 生成。

BBO 每个 CSR 的帮工在构图和排序结束时归还给共享信号量，指派继续使用原求解器。独立求解工位通过同一个信号量计算上限，退出时归还各自的工位，多个大图共享剩余工位。测试在有效输入和构图抛出异常后核对许可数。

模板动作分组保持每个订单的原访问顺序。事件组属于全局单调轴时，原两次边界查询已经保证序号条件，组边界继续保持原包含关系。归约中的订单快路先核对身份，遇乱序回到原查找。预留向量容量和评分缓冲复用不改变浮点计算次序。

## 离线复测

本地工作树以 `.local-build/keep/` 为冻结输入和验收日志的唯一留存位置。构建、导出的基线源码和二进制位于 `.local-build/scratch/s4d/`。无网络构建使用 WSL2 Alpine GCC 14.2、冻结 NumPy SVML 和 SciPy LSAP。通过 `S4D_FROZEN_BLAS` 可链接额外提供的离线 BLAS。当前离线包的代理窗口点积由两臂共用的测试点积实现提供，分数、匹配和模板均使用原冻结数学和求解依赖。

```sh
testdir=因子/algobench/experiments/szse344_cpp/tests
build=.local-build/scratch/s4d
sh "$testdir/s4d_build.sh" common
sh "$testdir/s4d_build.sh" baseline
sh "$testdir/s4d_build.sh" current
sh "$testdir/s4d_build.sh" strict-current
sh "$testdir/s4d_build.sh" link baseline
sh "$testdir/s4d_build.sh" link current
sh "$testdir/s4d_build.sh" check
sh "$testdir/s4d_build.sh" dependencies
env -i PATH=/nonexistent "$build/s4d_check" "$build/baseline.so" "$build/current.so" verify 0 1
env -i PATH=/nonexistent "$build/s4d_check" "$build/baseline.so" "$build/current.so" verify 2 1
env -i PATH=/nonexistent "$build/s4d_check" "$build/baseline.so" "$build/current.so" verify 3 1
for workers in 1 4 16; do
    env -i PATH=/nonexistent "$build/s4d_check" "$build/baseline.so" "$build/current.so" verify-serial 5 "$workers"
    env -i PATH=/nonexistent "$build/s4d_check" "$build/baseline.so" "$build/current.so" verify 4 "$workers"
done
env -i PATH=/nonexistent "$build/s4d_check" "$build/baseline.so" "$build/current.so" abba 0 1 3
env -i PATH=/nonexistent "$build/s4d_check" "$build/baseline.so" "$build/current.so" abba 1 16 2
env -i PATH=/nonexistent "$build/s4d_check" "$build/baseline.so" "$build/current.so" abba 4 16 2
```

样本 0 是 24 只普通股，包括重报与 BBO 共扫和独立扫描。样本 1 是有 F40 并行工位预留的重股，样本 5 使用相同事件串并将整个预算交给当前阶段。样本 2 将响应与模板预算均设为 4 MiB。样本 3 让近同分替代提交相差 1 ns，并分别从残余数量门内外构造边界。样本 4 从有序输入生成 49,152,000 条 BBO 源边，另覆盖超过稠密阈值的事件轴和 CSR 异常返回。

## 两轮配对测量

每轮在同一进程按旧、新、新、旧交替，表内为各臂中位数。计时从开盘逐单评分到代理归约，行情构造和共享 prestate 制备在计时开始前完成。巨图计时覆盖 BBO 排序和指派。排序一栏累计各图的排序耗时。RSS 为每臂重置后的进程高水位，包含输入、公共库及两套已加载的实现。单股普通样本固定一个工位，16 工位样本优先选不同物理核心。

| 样本及对照 | 每臂次数 | 墙钟秒 | CPU 核秒 | 峰值 RSS KiB | BBO 排序秒 | 模板秒 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 普通股，基线 → 第一轮 | 4 | 1.122 → 1.052 | 1.111 → 1.044 | 29,862 → 30,096 | 0.0073 → 0.0077 | 0.136 → 0.069 |
| 普通股，第一轮 → 第二轮 | 6 | 1.806 → 1.516 | 1.517 → 1.380 | 29,996 → 28,732 | 0.0134 → 0.0120 | 0.121 → 0.109 |
| 普通股，基线 → 第二轮 | 6 | 1.673 → 1.624 | 1.514 → 1.418 | 29,768 → 28,874 | 0.0102 → 0.0124 | 0.210 → 0.111 |
| 普通股，基线 → 第二轮复测 | 6 | 1.758 → 1.538 | 1.409 → 1.282 | 29,750 → 28,962 | 0.0112 → 0.0123 | 0.208 → 0.106 |
| 重股，16 工位，预留 F40 | 4 | 8.875 → 6.779 | 79.489 → 74.179 | 931,754 → 1,027,482 | 0.2373 → 0.0872 | 1.677 → 0.321 |
| 重股，16 工位，阶段独占 | 4 | 8.907 → 7.332 | 76.842 → 75.782 | 892,712 → 1,024,732 | 0.1617 → 0.0927 | 1.487 → 0.338 |
| 49,152,000 源边，16 工位 | 6 | 1.562 → 0.451 | 1.562 → 2.579 | 779,898 → 779,992 | 1.3863 → 0.2464 | — |

第一轮将模板阶段墙钟约减半。剩余耗时集中在重报、BBO 及代理归约。第二轮复用评分缓冲和标量事件衰减，减少有序事件组的查窗次数，并利用归约订单轴和同侧容量。第二轮相对第一轮的重报墙钟从 0.617 降至 0.496 秒，代理归约从 0.192 降至 0.143 秒。两次直接对照的普通股整链 CPU 分别下降 6.3% 和 9.0%，墙钟分别下降 2.9% 和 12.5%，BBO 排序增加约 1–2 毫秒。轮次间绝对耗时随宿主负载波动。

重股预留 F40 时，BBO 排序下降约 63.2%，整链墙钟下降约 23.6%。平均有效利用从 8.96 核升至 10.94 核。49,152,000 边独立图的排序下降约 82.2%，排序并行用更多 CPU 时间换取墙钟。

第一轮的生产源码快照保留于 `.local-build/keep/s4d-round1-source.tar.gz`。先在 `$build/round1` 放入当前公共头文件，再解包快照覆盖 5 个切片文件，执行 `s4d_build.sh round1` 与 `s4d_build.sh link round1`。以 `round1.so` 作为 A 臂、`current.so` 作为 B 臂即可复测第二轮的增量收益。

## 验收结果

| 样本 | 逐位对照字段 | 模板证据 | 模板扫描省略率 |
| --- | ---: | ---: | ---: |
| 普通股 24 只，单工位 | 9,444,576 | 120,492 条 | 39,048 / 39,048 |
| 重股，1、4、16 工位，各自与串行基线同进程对照 | 每档 29,761,162 | 每档 716,910 条 | 105,558 / 107,280 |
| 紧预算 | 167,276 | 2,162 条 | 690 / 690 |
| 对抗边界 | 2,406 | 7 条 | 0 / 3 |
| 巨图及稀疏事件轴，1、4、16 工位 | 每档 2,054 | — | — |

所有对照字段及许可计数一致。边界样本检测到 1 条近同分、2 条数量门内外边界，三条均执行标量复核。重股 1,722 条待复核撤单全部来自数量门。重股阶段独占的 trace 显示重报与冲击使用 16 工位，模板事件打分使用 16 工位。生产形态的重股四个求解任务均接入并行 CSR。巨图 trace 显示单图可借满 16 工位。

正式宏及严格浮点编译在 GCC 14.2 下通过。验收程序和各共享库的 `ldd`、`readelf -d` 均无 `libpython` 依赖，验收命令在 `env -i PATH=/nonexistent` 下退出 0。逐位对照、阶段追踪、双轮 ABBA 原始记录与依赖哈希保留在 `.local-build/keep/`，由本地快照和提交源码重建。

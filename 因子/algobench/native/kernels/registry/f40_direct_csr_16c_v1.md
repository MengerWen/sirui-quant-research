# F40 16 工位与并行直写 CSR

冻结对照为 `a1775aa0947f2be23dea61edf311e5b397ee72e3`。深市开盘评分和定参调用 `match_f40_opening`。沪市 B1 已通过 `f40_assignment::solve_v1` 调用同一个精确指派内核。

## 入口与复用

| 入口 | 延续的契约 | 本次变更 |
| --- | --- | --- |
| `visit_f40_scored_tiles` | 沿用 `score_f40_tile`、冻结 NumPy SVML、时间与序号门槛、整 episode 切块及候选计数。 | 最多借用 15 个空闲工位，按位置对数动态派块。匹配器直接读取评分列。现有批回调由适配器提供。工位超过 8 时，各工位的数值暂存区和 tile 减半。 |
| `ChunkedCsrBuilderV2` | 完整源行、严格递增的列秩、64 位偏移、32 位列秩和原 64 位权重。沿用分量排序、预算和 `Csr::select_unique_row_maxima`。 | 利用块的行目录直接把正边写进最终分量 CSR，同时收集可用的逐行证书。任务按边数派发，独占行和输出区间。独占的源页用完立即释放，共享边界页在任务汇合后释放。 |
| `pair_f40_assignment_certified_priced64_32` | 原有活跃边预算、精确增广、整数尺度唯一性证书及同分原序回退。 | 允许 16 工位。按 CSR 行和边数分块验证及定价，先派大块，工作区按行独占。实边定价继续按原浮点运算顺序减罚、减列对偶和减基值。 |

单工位扫描仍使用 `CsrBuilderV1`。并行扫描保留每工位 DSU，16 份父节点共计至多 64 字节每节点，仍沿用 256 字节每节点准入。正边按批原子计数并维持 32 字节每边准入。块页和最终 CSR 各占 12 字节每边，除任务边界页外，源页在散写过程中释放。按 503,270,910 边计算，省去中转阶段约 6.04 GB 写入及随后的相应读回。两组性能样本的最大分量为 6,000 万和 3,318 万边。

逐行证书要求每行最佳边扣除惩罚后严格胜过次佳和私有虚边，而且所有最佳列互异。任何条件失败即交现有求解入口。复核了 `PackedAssignmentBounds` 对列对偶的保守界、活跃图的精确增广及反向证书。现有 100 万、800 万和 3,200 万边路由阈值沿用，P75 的阈值取舍仍需正式输入。沪市复用原生定价和 16 工位上限，其候选与构图调用保持原路径。

## 离线同进程验收

WSL2 `SiruiGuardA3Local`，GCC 14.2.0，严格浮点和零告警编译。两套对象同进程链接，冻结 SciPy LSAP 与五个 NumPy SVML 汇编文件的 SHA-256 与仓库清单一致。用 `ldd` 和 `readelf -d` 查验动态依赖，在 `env -i PATH=/nonexistent` 下执行。基线分别用 1、8 工位，新版用 1、8、16 工位。两组输入都含买卖两侧、稀疏小分量和稠密大分量。核对候选和分量计数、入选边顺序及端点、权重位型、逐单分数、方向汇总、逻辑指纹、空图、超预算异常及工位归还。

性能计时从 `match_f40_opening` 入口至 `score_f40_opening` 返回，含图释放。表中候选、构图、指派、总墙钟和 CPU 是两次旧版和两次新版的平均值，RSS 取各版本两次 4 毫秒采样的最大值。基线 8 工位，新版 16 工位。

| 最大分量 | 候选 s | 构图 s | 指派 s | 总墙钟 s | CPU s | 峰值 RSS MiB |
| --- | --- | --- | --- | --- | --- | --- |
| 60,000,516 边，列互异的逐行最优 | 0.722 → 0.414 | 0.262 → 0.265 | 0.434 → 0.006 | 1.526 → 0.816，降 46.5% | 6.675 → 5.121 | 1435 → 785 |
| 33,177,600 边，争用列且需原序回退 | 0.396 → 0.244 | 0.119 → 0.140 | 0.431 → 0.444 | 1.000 → 0.889，降 11.1% | 3.728 → 4.879 | 796 → 438 |
| 两组合计 | 1.117 → 0.658 | 0.381 → 0.404 | 0.865 → 0.450 | 2.526 → 1.705，降 32.5% | 10.403 → 10.000 | 1435 → 785 |

首轮仅扩展工位并直接散写，两个样本墙钟分别下降 16.6% 和 9.6%。第二轮去掉正边批的重复打包，调整源页大小和定价分块。第二轮主压力组和合计达到 25% 墙钟门，竞争样本单独未达到。基线候选计时包含串行中转拷贝，新版构图计时包含直接散写。技术收益以整个匹配和评分计时为准。真实 `001391`、P75 和沪市 B1 的业务墙钟须从各自正式入口验证。

独立定价测试覆盖 33,292,900 边的成功证书和 66,049 边的同分原序回退。两者在所有工位配置下的指派索引一致。成功证书的配对平均墙钟为 0.255 → 0.219 秒，下降 13.9%，平均 CPU 为 0.905 → 1.799 核秒。另核对交错分量与任务边界页的 2,340,000 条 CSR 边，所有行偏移、列秩、权重位型和逐行证书一致。

沪市匹配调用单元通过同一严格编译。现有 Stage 2c 的 F40 合成夹具中，2,097,152 条边、2,048 个选边的串行与并行结果逐位一致，单侧实际借到合计 15 个工位，工位全数归还。原仓库 `make check-assignment-bounds` 也通过。该测试直接包含 `pair_engine.cpp`，GCC 对基线已有的 `PairPartition` 成员报 `-Wsubobject-linkage`，生产编译单元及 S4c 回归独立链接时零告警。

## 复测

从工作树根目录执行。冻结依赖保存在 `.local-build/keep/frozen-deps/`。导出脚本从本地 Git 核对并复制冻结文件，Windows linked worktree 先用 Windows Python 和 Git 执行导出。

```powershell
New-Item -ItemType Directory -Path .local-build/scratch -Force | Out-Null
$env:TMP = (Resolve-Path -LiteralPath .local-build/scratch).Path
$env:TEMP = $env:TMP
$env:TMPDIR = $env:TMP
python -B -X utf8 '因子/algobench/experiments/szse344_cpp/tests/s4c_export_baseline.py'
```

```sh
sh 因子/algobench/experiments/szse344_cpp/tests/s4c_build.sh
env -i PATH=/nonexistent .local-build/scratch/s4c_check exact
env -i PATH=/nonexistent .local-build/scratch/s4c_check boundary
env -i PATH=/nonexistent .local-build/scratch/s4c_check solver
env -i PATH=/nonexistent SIRUI_SZSE344_TRACE_STAGES=1 .local-build/scratch/s4c_check bench
```

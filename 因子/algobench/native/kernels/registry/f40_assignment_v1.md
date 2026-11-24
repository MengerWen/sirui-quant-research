# F40 精确指派与紧凑 CSR

- **合入 Commit** 待合入主线。本卡与实现同次提交，检出后可用 `git log -1 --format=%H -- 因子/algobench/native/kernels/f40_assignment/f40_assignment_v1.hpp` 查询。深市冻结对照为 `44ae4bf5c`。
- **代码路径** `因子/algobench/native/kernels/f40_assignment/f40_assignment_v1.hpp`。回归源文件为同目录的 `f40_assignment_regression.cpp`。
- **可调用入口** `f40_assignment::solve_v1(CsrView, real_columns, penalty, selected, workers, origin)`，链接现有 `pair_engine.cpp` 的 C ABI。可用 `CsrBuilderV1::append` 录入正边，`compact` 按分量排定 CSR，`Csr::select_unique_row_maxima` 检查每行最优列互不冲突的证书。库只持有数组和数值参数。
- **正确性契约** 保留冻结行顺序、列顺序、私有虚拟列和权重位型。原序、倒序或补边的选择不改变目标值。同分或证书失败由 `pair_engine.cpp` 内原序解处理。逐行证书按减罚后的目标值检查严格间距，比较时包含虚拟列。
- **成立前提** 偏移为 64 位且从 0 开始，真实列排名为 32 位且在行内严格递增。构图器接收有限权重，每个非空源行一次输入，可按任意行顺序到达。调用方提供有效的稠密轴、同分量保序列映射和 1–8 个可用工位。深市对小图保留 SciPy 稠密求解，BBO 继续走已有求解器。
- **调度** 稀疏分量从 100 万边起尝试倒序，从 3,200 万边起尝试补边。多工位可用时，补边下限为 800 万边。100 万至 800 万边的多工位构图同时采集每行最佳和次佳边，供逐行证书使用。每次填图或指派完成后，调用方即归还借用的工位。
- **构图与内存** 候选只计算一遍。分块暂存与最终 CSR 均为 32 位列加 64 位权重，最终只做一次按行搬运。分片填图区间互不重叠。沿用深市 32 字节每边的准入口径，给暂存及求解工作区留余量。检查过沪市 `F40CostGroups` 的分组和位图推进。该接口要求候选窗口左端单调，并以内部门限和精确补验决定分组内前缀。深市访问顺序和计数契约没有满足直接替换的前提，本切片沿用 `pair_f40_finite_linear_features` 与冻结 SVML。
- **潜在受益方** `szse344_cpp` 已接入。`sse340_cpp`、B1-2c、B1-4B 及两市定参可复用，按各自正式入口验收。

## 同进程对照

本地 WSL2、GCC 12.2，冻结 SciPy 1.18.0 LSAP 与 NumPy 2.4.6 SVML。输入是可重建的合成股票日，覆盖乱序片段、多分量及买卖两侧。每次调用都使用相同候选参数和至多 7 个可借工位。表中沿用深市计时字段，构图从候选扫描及流式录入结束后开始，随后计入指派。时间单位为毫秒，按旧、新、新、旧排列。降幅使用同轮两次旧版和两次新版的平均数计算。

| 输入 | 正边 | 旧 1 | 新 1 | 新 2 | 旧 2 | 降幅 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 小图 | 1,875 | 0.210 | 0.213 | 0.189 | 0.192 | 0.10% |
| 中图 | 4,840,650 | 63.684 | 15.597 | 7.106 | 69.854 | 83.00% |
| 稠密大图 | 36,000,650 | 623.044 | 261.749 | 276.550 | 665.900 | 58.24% |
| 稀疏大图 | 11,599,625 | 148.339 | 115.984 | 118.580 | 164.171 | 24.94% |

稀疏图三个额外同进程组分别下降 26.76%、27.11%、24.20%，四组中位数为 25.85%，其中两组低于 25%。主组的每次匹配平均进程 CPU 时间约 585 → 692 毫秒，墙钟收益使用了空闲线程。中图和稠密大图含候选录入的匹配耗时分别下降 30.02% 和 30.21%，稀疏大图下降 13.21%。小图每个位置重复 20 次，首个旧版的候选计时受冷启动影响。

首轮只给 800 万边以上的分量分配构图工位，中图构图加指派慢 5.30%，稠密和稀疏两组大图分别快 51.59% 和 31.04%。第二轮从 100 万边起并行填图并采集逐行证书，减少中图完整求解和验证扫描。

四个输入的候选计数、每条入选边的顺序及权重、因子值、路径计数和逐单输出均逐位相同。独立求解覆盖 1,048,576 边同分回退、1,048,576 边唯一倒序证书、9,000,000 边多工位补边，以及 `nextafter(penalty, +∞)` 和 1.0 两个边界。真实 `001391` 和代表日全池仍需原始输入复测。

独立回归程序链接通过，`ldd` 无 `libpython`，在无 Python 的 PATH 下运行成功。原仓库 `make check-assignment-bounds` 通过。完整 `szse344_page_probe` 的匹配构建受冻结基线的 BBO 源码阻塞。启用 `SZSE344_F40_MATCHING` 时，`opening_candidates.cpp` 的 `solve_bbo_graph` 实例化调用 `OwnedBboGraph::at` 和 `OwnedBboGraph::score`，对应类型缺少这两个成员。

## 回归命令

从工作树根在 Bash 运行。SciPy 的 `rectangular_lsap.cpp/.h` 和 NumPy 的 5 个 `svml_z0_*_d_ha.s` 放入 `.local-build`，文件身份见现有 `scripts/probe_szse344_cpp_pages.py`。冻结对照取自 Git，两个版本链接到同一进程。Windows linked worktree 若由 Windows Git 创建，可在 PowerShell 中先导出冻结源码，再进入 WSL 编译。

```bash
mkdir -p .local-build/tmp
export TMPDIR="$PWD/.local-build/tmp" TMP="$PWD/.local-build/tmp" TEMP="$PWD/.local-build/tmp"
source_dir=因子/algobench/experiments/szse344_cpp
native_dir=因子/algobench/native
build=.local-build
flags=(-O3 -std=c++20 -Wall -Wextra -Werror -fno-fast-math -ffp-contract=off -pthread)
opening=(-DSZSE344_OPENING_CANDIDATES -DSZSE344_DEPTH_SVML -isystem "$build" -I"$source_dir" -I"$native_dir")
git show "44ae4bf5c:$source_dir/opening_f40_matching.cpp" > "$build/opening_f40_matching_baseline.cpp"
g++ "${flags[@]}" "${opening[@]}" -Dmatch_f40_opening=match_f40_opening_baseline \
    -Dscore_f40_opening=score_f40_opening_baseline -Dmatch_ranked_positive_graph=match_ranked_positive_graph_baseline \
    -c "$build/opening_f40_matching_baseline.cpp" -o "$build/opening_f40_baseline.o"
g++ "${flags[@]}" "${opening[@]}" "$native_dir/kernels/f40_assignment/f40_assignment_regression.cpp" \
    "$native_dir/pair_engine.cpp" "$source_dir"/opening_{f40,f40_matching,replay}.cpp \
    "$build"/{opening_f40_baseline.o,rectangular_lsap.cpp,svml_z0_{log,exp,exp2,expm1,pow}_d_ha.s} \
    -o "$build/s1a_check"
ldd "$build/s1a_check"
PATH=/nonexistent "$build/s1a_check"
```

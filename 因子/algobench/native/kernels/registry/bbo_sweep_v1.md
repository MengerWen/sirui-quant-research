# bbo_sweep_v1

- **合入 Commit** 查本卡首次提交的 SHA，`git log --diff-filter=A -1 --format=%H -- 因子/algobench/native/kernels/registry/bbo_sweep_v1.md`。对照基线为 `44ae4bf5c`。
- **代码路径** `因子/algobench/native/kernels/bbo_sweep/bbo_sweep.hpp`。包含头文件即可实例化，无额外链接依赖。
- **可调用入口** `linear_windows_v1(quotes, actions, lookback, consume)` 输出原动作下标和半开报价下标区间。`WindowExtremum::advance(window)` 滚动维护区间极值。`AmplitudeBounds::add(lane, kind, weight)` 维护两类幅度的权重范围和有效报价位图。`IncumbentTile::defeats(positions, upper)` 和 `defeats_window_v1(window, upper, lower_bound)` 分别验证单块和跨块剪枝。`component_csr_v1(left_count, right_count, source_count, penalty, endpoints, score)` 直接构建匹配用的分连通块 CSR，保留原边下标。
- **正确性契约** 保持候选来源顺序、同分决胜键、保留边计数与分数位型。只有请求位置全部已有边，且四舍五入后的候选乘积上界严格低于缓存分数下界时才裁剪。消费方可用 `supported_tile_count_v1` 对原始正分、过阈值数量精确批计数。返回 `-1` 时需要逐项计算。CSR 保留原始分数，连通块内行列按给定轴排序，同一对端点只能出现一次。
- **成立前提** 报价时间轴非降序，回看长度非负。动作乱序时按时间扫一遍，回填原下标。移动极值用于单调推进的非空区间及有限值。计算乘积上界使用有限非负的权重和幅度，尚无已写入边的位置不能裁剪。已有分数可能降低或变为非有限时，调用方同步更新下界。深市动作窗预剪枝沿用报价强度和衰减均不超过一的生产契约。
- **接线与复用** 线性区间继承 `pair_bbo_linear_windows` 的顺序与时间窗约定，下界证明参考 `feca7172d`，连通块 CSR 参考 `8df5a2b16`。深市保留 `OpeningBboWindow` 的价格和序号筛选及实际报价窗覆盖证明，CSR 继续调用冻结 SciPy 的稠密指派和 `pair_sparse_assignment_packed`。`opening_bbo_matches` 公开签名和上下游输出字段沿用原定义。
- **回归命令** 在无 Python 的 C++20 工具链上运行下面的测试。深市交替 A/B 的源码、冻结依赖、可执行文件和原始日志由本分支 worktree 的 `.local-build/` 保留。Windows 基准执行命令为 `./.local-build/benchmark-verified.exe 512 audit`。
- **潜在受益方** `szse344_cpp`、`sse340_cpp` 的 B1-2c/B1-4B、两市定参。深市已接入，其余入口待消费方验证。

## 本地实测

同一进程按旧、新、新、旧顺序执行，分别取两次旧和两次新的均值。基准使用仓库锁定的 NumPy SVML 汇编和 SciPy 1.18.0 稠密求解源码。Windows 测试给冻结汇编加了本地 ABI 接桥，给基线兼容 reducer 补了现有 `OwnedBboGraph` 的只读适配。Windows 运行时清除了 PATH 中的 Python，PE 导入列表只有系统和 C 运行库。

| 合成负载 | 计时范围 | 每轮保留边 | 旧耗时 | 新耗时 | 降幅 |
| --- | --- | ---: | ---: | ---: | ---: |
| 普通报价窗 | 构图及选边 | 36,864 | 7.010 ms | 2.481 ms | 64.6% |
| 高密度报价窗 | 构图及选边 | 33,554,432 | 4.113 s | 1.630 s | 60.4% |
| 14,402 条事件回放 | 公开重报及 BBO 入口 | 640,296 | 750.178 ms | 168.410 ms | 77.6% |

高密度负载逐条对账 33,554,432 个保留边身份、写入顺序及得分位型，131,072 条入选边完全一致。回放入口逐位核对两类 BBO 的 6,403 条入选边、249,000 条枚举候选、200,000 条评分候选，以及重报因子、撤单退让记录和逐单归因。单独的重报入口均值为 51.371 → 49.284 ms。打开诊断日志后，覆盖证明跳过了 194,000 条同动作候选，全部对账仍一致。兼容 reducer 通过同样的回放对账。公共内核独立检查 427,001 个乘积和支持计数，并沿用仓库既有 CSR 回归的四连通块拓扑。既有报价分块回归也通过，覆盖 10,000 个窗口和 19,887,879 个位置。

以上是本地离线内环。真实 `001391`、代表日全池和 344 列整链核对留待 Track S 外环。

```sh
mkdir -p .local-build
c++ -O2 -std=c++20 -ffp-contract=off 因子/algobench/native/kernels/bbo_sweep/bbo_sweep_test.cpp -o .local-build/bbo_sweep_test
./.local-build/bbo_sweep_test
```

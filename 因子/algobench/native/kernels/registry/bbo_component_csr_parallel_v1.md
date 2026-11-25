# bbo_component_csr_parallel_v1

## 函数级复用清单

| 已有实现 | 本次用法 | 已核对的契约与边界 |
| --- | --- | --- |
| `bbo_sweep::component_csr_v1` | 直接用于单线程和小图，也是离线逐位参考 | 原版扫描、连通分量编号、密集分支及排序行为由 `bbo_sweep_test.cpp` 覆盖。大图原版两遍扫描和逐行排序均为单线程。 |
| `bbo_sweep::root`、`CsrEdge`、`ComponentCsr` | 复用稠密并查集寻根、边和返回结构 | 最小节点为代表。分数、组件内列编号和原始源下标继续使用 16 字节边表示。 |
| `opening_bbo_matches` 的 `solve_bbo_graph` | 读取调用契约，接线交给消费方 | `source` 用于回读替换订单和撤单，稠密和稀疏指派均依赖原轴编号及严格递增的行内列。调用方的 `idle_slots` 负责总体工位预算。 |
| `opening_cpp::run_opening_workers`、`OpeningBlockQueue` | 沿用调用线程参与、RAII 等待、按块领取的做法 | 内核位于 `native/kernels`，供沪深多入口使用。内核内封装固定工位及按源分片顺序传递异常，无需依赖开盘业务层。 |

设计按同一图最多 16 工位验收。原路径的两轮边扫描和行排序各有独立的并行粒度。输入由调用方只读供给，临时目录只保留编译产物，验收后保留命令和日志，缓存依赖继续交给工作树使用方。

## 入口与正确性契约

`algobench::bbo_sweep::component_csr_parallel_v1(left_count, right_count, source_count, penalty, endpoints, score, workers = 1)` 位于 [`bbo_sweep.hpp`](../bbo_sweep/bbo_sweep.hpp)。`workers` 含调用线程，上限为 16。调用方按自己已取得的可用工位传值。默认配置、`workers <= 1` 或源数量小于 262,144 时直接走 `component_csr_v1`。

通用回调为 `endpoints(source)` 和 `score(source)`。块式输入可在 `endpoints` 对象上提供 `visit_range(first, last, visit)`，每次扫描以 `visit(source, endpoint)` 在半开区间内按原始下标升序交付端点。每条有效源恰好交付一次，负左端点可省略。对象仍提供 `operator()` 供串行入口使用。回调的结果须确定，同一个对象须支持多线程只读调用。得分仅对有效端点读取，并保留原浮点位型。

1. 每个连续源分片独立统计行长和构建并查集。合并各分片的森林后，连通分量仍以最小左节点为根。非根右节点即活跃右节点。随后按左轴、右轴的升序编号，保留 `whole_dense` 与组件内行列顺序。
2. 由各分片的行长在 CSR 中预分配互不相交的写区间。每个分片在自己的区间内保留源顺序，并标记局部列顺序。宽轴或稠密私表总额超过 64 MiB 时改用活跃节点哈希分桶。私有并查集在分配最终边数组之前释放。
3. 行排序按边数与行数划分小块并动态领取。局部有序且跨分片衔接严格递增的行直接保留，其余行按列编号排序并拒绝重复。源下标、边内容和返回结构沿用原契约。单行由一个工位处理。

新增入口的验证范围是离线公共内核。真实 `001391`、沪深业务调用方接线和端到端全池墙钟由后续集成验收覆盖。

## 复跑

在 WSL2 `SiruiGuardA3Local` 的仓库根目录执行。独立 C++ 测试不需要冻结 NumPy 或 SciPy。

```sh
mkdir -p .local-build/scratch
export TMPDIR="$PWD/.local-build/scratch" TMP="$PWD/.local-build/scratch" TEMP="$PWD/.local-build/scratch"
bin="$TMPDIR/s4b_component_csr"
g++ -O3 -std=c++20 -fno-fast-math -ffp-contract=off -Wall -Wextra -Werror -pthread \
    因子/algobench/experiments/szse344_cpp/tests/s4b_component_csr.cpp -o "$bin"
ldd "$bin"
readelf -d "$bin"
env -i PATH=/nonexistent "$bin" small
env -i PATH=/nonexistent "$bin" large 20000000 7
env -i PATH=/nonexistent "$bin" large 50000000 1
for shape in '20000000 7' '50000000 1'; do
    for workers in 4 8 16; do
        for implementation in 0 "$workers" "$workers" 0; do
            env -i PATH=/nonexistent "$bin" bench "$implementation" $shape
        done
    done
done
```

每次计时使用独立进程、同一确定性输入。墙钟和进程 CPU 统计覆盖完整 CSR 调用，包括启动工位、构图和行排序。峰值 RSS 包含输入和一份结果，使用进程自身的 `getrusage`。输入生成与逐字节验证在计时范围外。

## 本地验收

冻结对照 `a1775aa09`。WSL2 `SiruiGuardA3Local`、GCC 14.2.0、Ryzen 9 7945HX。新增测试及既有 `bbo_sweep_test.cpp` 均以相同严格参数零告警通过。`ldd` 和 `readelf -d` 均无 `libpython`，两个二进制在 `env -i PATH=/nonexistent` 下退出 0。

两张大图各有 31,445 个左节点、350,000 个右节点和 43,750 个跳过源，列顺序打乱并含热点行。七连通分量图保留 2,000 万条边，单连通分量图保留 5,000 万条边。两图均以 1、2、4、8、16 个工位核对 `offsets`、组件及各组件的左右轴顺序、`whole_dense`，并逐字节比较全部 16 字节边记录。小样本另覆盖空图、全跳过、次正规分数、块遍历、跨分片有序行、256/257 密集阈值、宽轴、越界端点和分片内外的重复边。

| 合成图 | 新工位 | 旧 → 新墙钟（秒） | 加速 / 降幅 | 旧 → 新 CPU（核秒） | 新版有效核数 | 旧 → 新峰值 RSS（MiB） |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 2,000 万边，7 分量 | 4 | 1.293 → 0.401 | 3.23× / 69.0% | 1.293 → 1.504 | 3.75 | 616.9 → 615.6 |
| 2,000 万边，7 分量 | 8 | 1.285 → 0.220 | 5.83× / 82.8% | 1.285 → 1.534 | 6.96 | 617.2 → 616.4 |
| 2,000 万边，7 分量 | 16 | 1.227 → 0.145 | 8.44× / 88.2% | 1.227 → 1.801 | 12.40 | 616.9 → 616.9 |
| 5,000 万边，1 分量 | 4 | 2.815 → 0.754 | 3.74× / 73.2% | 2.815 → 2.862 | 3.80 | 1,532.3 → 1,531.3 |
| 5,000 万边，1 分量 | 8 | 2.775 → 0.442 | 6.28× / 84.1% | 2.775 → 3.247 | 7.35 | 1,532.3 → 1,531.5 |
| 5,000 万边，1 分量 | 16 | 2.752 → 0.315 | 8.74× / 88.6% | 2.752 → 4.467 | 14.19 | 1,532.2 → 1,532.3 |

每组用两次旧版、两次新版的算术平均计算墙钟和 CPU，有效核数取平均 CPU 除以平均墙钟，RSS 取各自的进程峰值较大值。16 工位把两图的吞吐提高到 137.7、158.8 百万边/秒，同时增加了总核秒。工作树 `.local-build/keep/s4b-csr-acceptance.log` 保留命令、编译指纹、依赖检查、逐位对照和 24 次计时记录，供 Track S 集成复核。

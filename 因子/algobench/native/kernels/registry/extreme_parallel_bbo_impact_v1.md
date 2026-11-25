# 深市重股开盘 BBO 与冲击响应并行 v1

冻结对照为 `472028e6b3e0b2a69bd46f590b28efa2f30f08fb`。入口为
[`opening_scored_orders`](../../../experiments/szse344_cpp/opening_scored_orders.cpp) 和
[`opening_bbo_matches`](../../../experiments/szse344_cpp/opening_candidates.cpp)。

**状态为 `[TRACK_S_BLOCKED S2b]`。** 两轮完整单股墙钟均未达到 25% 降幅。保留本地候选和证据。

## 复用和执行边界

| 既有函数或结构 | 本次用法 |
| --- | --- |
| `prepare_opening_prestate`、`prepare_opening_response_index`、`complete_opening_chain_links` | F40 先启动并读取开盘前态。主线程构建冲击索引。时间、序号衰减参数和窗口一致时，链赢家沿用同一索引。 |
| `opening_repost_factors`、`score_cancel_shards`、`ImpactReducer` | 取消融合的 800 万对门槛，保留生产数学及签名核对。按撤单分片共用候选扫描，冲击归约器、订单贡献和赢家由各分片独立持有。共享的排除索引按规则和侧别用 `call_once` 构建。 |
| `CandidateCursor`、`scan_opening_pair_components`、`QuantityBuckets` | 按替代订单轴切分窗口，以重叠撤单窗口数为分片权重。量桶选择沿用未切分窗口的原始准入判断，每个工作线程只枚举、评分和构建所拥有的替代订单。 |
| `OpeningBboWindow`、`OpeningBboEdges`、`BboActionCandidate` | 同一替代订单由同一线程处理，保留原撤单顺序。紧凑目录、边胜出条件和逐报价下界继续使用。全满的 32 报价块被替换最小分后，下次读取时从当前赢家更新下界。 |
| `solve_bbo_graph`、`component_csr_v1` | 原指派及边输出顺序保持，两个因子在同一剩余工作区可拆分且能获得额外工位时并行。 |

重股 BBO 的线程只在各侧扫描开始时创建一次。每线程直接消费自己的 SIMD 评分，消除了候选级中转缓冲和批次线程创建。扫描工位在构图结束后归还，指派另行按剩余内存和空闲工位准入。BBO 可在融合重报结束后与尚未完成的 F40 重叠。所有未使用工位与临时借用的工位按作用域归还。兼容数学可沿用独立冲击路径。

下界只在候选幅度严格低于已占用报价的分数下界时剪枝。边分数并列时沿用动作时间、动作序号与旧订单 ID 的键。替代订单即使跨分片乱序完成，边以同一规则进入指派。离线压力测试另将 95 个动作按 128 种顺序输入，比较 240 个图槽的旧订单身份和浮点位型。

## 离线检查

测试驱动位于 [szse344_cpp/tests](../../../experiments/szse344_cpp/tests)。各组订单用固定种子打乱撤单顺序，含买卖双侧、替代先和撤单先、价格追赶及数量退让、F40 成交与补单。形状 0 为双侧均衡，形状 1 为买侧偏重，形状 2 额外触发数量桶选择。三组均使用 4 GiB 响应预算。逐位检查设 16 个空闲工位，打开 `parallel_iceberg` 和 `early_bbo`。64 位比较覆盖 65 个逐单列的贡献和观测位、BBO 所选边与保留边数、F40 所选边、冲击与链赢家及重报归约。

| 负载 | 逐单行 | BBO 评分候选 | 核对字段 | 其中浮点位型 |
| --- | ---: | ---: | ---: | ---: |
| 双侧均衡 | 93,200 | 101,869,728 | 19,859,800 | 6,996,604 |
| 买侧偏重 | 104,320 | 103,817,437 | 22,255,590 | 7,834,534 |
| 买侧偏重加数量桶 | 104,320 | 33,417,589 | 17,387,340 | 7,285,926 |
| 合计 | 301,840 | 239,104,754 | 59,502,730 | 22,117,064 |

全部逐位一致。核对了 18,176,205 条 BBO 保留边的计数、12,432 条 BBO 入选边、966 条 F40 入选边、705,084 条冲击赢家和 117,514 条链赢家。三组均实测两个侧并行以及两个 BBO 因子并行指派，买侧最高使用 12 个扫描线程。每次调用后核回输入工位数。上述样本的 F40 在融合扫描结束前已完成，因此未观察到 BBO 提前启动与 F40 重叠。

GCC 14.2.0 以三个正式宏及冻结 SVML、SciPy LSAP 链接通过。两套共享库和驱动的 `ldd` 无 `libpython`，`PATH=/nonexistent` 下各次比较的驱动退出码为 0。

计时在 WSL2 `SiruiGuardA3Local`、Ryzen 9 7945HX 下进行。独立 BBO 包含两个因子的候选枚举、评分、构图、指派和返回，复用测试开始时制备的候选输入。完整计时调用 `opening_scored_orders`，包含前态、F40、重报、冲击、链、BBO、模板及逐单输出。CPU 为整个进程的 CPU 时间。每轮每组按旧、新、新、旧运行，统计使用新旧各两次的均值。

### 两轮交替计时

两轮均使用 10 个空闲工位。首轮替换批次构图并启用冲击融合。第二轮加入退让幅度缓存、满报价块下界更新和按实测报价窗计入缓存预算，允许重侧在预算内取得更多扫描工位。

| 轮次和负载 | BBO 墙钟（秒） | BBO CPU（核秒） | 完整单股墙钟（秒） | 完整单股 CPU（核秒） |
| --- | ---: | ---: | ---: | ---: |
| 第一轮，双侧均衡 | 9.431 → 9.109（降 3.4%） | 46.869 → 62.748（增 33.9%） | 13.555 → 14.372（增 6.0%） | 87.444 → 97.160（增 11.1%） |
| 第一轮，买侧偏重 | 9.411 → 8.971（降 4.7%） | 58.640 → 74.815（增 27.6%） | 16.561 → 15.695（降 5.2%） | 115.256 → 119.552（增 3.7%） |
| 第二轮，双侧均衡 | 11.516 → 8.466（降 26.5%） | 56.745 → 83.797（增 47.7%） | 14.832 → 14.092（降 5.0%） | 96.796 → 121.601（增 25.6%） |
| 第二轮，买侧偏重 | 9.761 → 8.421（降 13.7%） | 55.034 → 76.294（增 38.6%） | 15.412 → 13.663（降 11.3%） | 106.143 → 110.341（增 4.0%） |

第二轮买侧偏重样本的 BBO 有效利用由 5.64 核升至 9.06 核，100 万评分候选消耗的 CPU 由 0.530 升至 0.735 核秒。两个因子累计的排序计时由 0.284 秒降至 0.257 秒。两组第二轮交替计时的进程最高 RSS 分别为 689,160 KiB 和 754,416 KiB。RSS 是同进程的最高水位，包含测试输入及两套已加载的库。真实 `001391` 的 60 秒门和 16–22 GiB 峰值都需要真实样本才能核验。

主任务可从本地提交恢复源码和测试。依工单保留未跟踪的 `.local-build/`，内含 52 个文件、12,179,145 逻辑字节，包括基线原始源码、两轮验证库、冻结依赖、`round*-*.log` 和 `ldd-final.log`。`tmp` 目录已空，本轮释放 0 个文件、0 字节。交接后由主任务复查保留范围。

## 复测

在当前 worktree 的 `.local-build/baseline/` 导出基线的 `opening_candidates.cpp/.hpp`、
`opening_scored_orders.cpp/.hpp`、`opening_response_templates.hpp`、`opening_chains.hpp`。
使用 `git cat-file blob` 保留源码原始字节，并用 `git hash-object --no-filters` 对照基线的 blob。
冻结依赖继续使用 `.local-build/frozen-deps/`。

```sh
set -eu
ulimit -c 0
build=.local-build
src=因子/algobench/experiments/szse344_cpp
native=因子/algobench/native
deps=$build/frozen-deps
mkdir -p "$build/tmp" "$build/common"
export TMPDIR="$PWD/$build/tmp" TMP="$PWD/$build/tmp" TEMP="$PWD/$build/tmp"
flags="-O3 -std=c++20 -fno-fast-math -ffp-contract=off -pthread -fPIC -fvisibility=hidden -fvisibility-inlines-hidden"
macros="-DSZSE344_OPENING_CANDIDATES -DSZSE344_F40_MATCHING -DSZSE344_DEPTH_SVML"
for unit in opening_replay opening_impacts opening_f40 opening_f40_matching opening_aggressive \
    opening_cancel_lifecycle opening_chains opening_response_templates; do
    g++ $flags $macros -isystem "$deps/scipy-lsap" -c "$src/$unit.cpp" -o "$build/common/$unit.o"
done
g++ $flags $macros -c "$native/pair_svml_math.cpp" -o "$build/common/pair_svml_math.o"
g++ $flags -c "$deps/scipy-lsap/rectangular_lsap.cpp" -o "$build/common/rectangular_lsap.o"
for assembly in "$deps"/numpy-svml/linux/avx512/*.s; do
    gcc -c "$assembly" -o "$build/common/${assembly##*/}.o"
done
for version in baseline current; do
    source=$src
    version_flag=-DS2B_CURRENT
    if [ "$version" = baseline ]; then source=$build/baseline; version_flag=; fi
    g++ $flags $macros $version_flag -I"$source" -I"$src" -isystem "$deps/scipy-lsap" \
        -c "$src/tests/extreme_parallel_bbo_impact_runner.cpp" -o "$build/$version-runner.o"
    g++ $flags $macros -I"$source" -I"$src" -isystem "$deps/scipy-lsap" \
        -c "$source/opening_scored_orders.cpp" -o "$build/$version-scored.o"
    g++ -shared -pthread -Wl,-z,defs,-Bsymbolic "$build/$version-runner.o" "$build/$version-scored.o" \
        "$build"/common/*.o -o "$build/$version.so"
    ldd "$build/$version.so"
done
g++ -O2 -std=c++20 "$src/tests/extreme_parallel_bbo_impact_check.cpp" -ldl -o "$build/extreme_parallel_bbo_impact_check"
ldd "$build/extreme_parallel_bbo_impact_check"
for shape in 0 1 2; do
    PATH=/nonexistent "$build/extreme_parallel_bbo_impact_check" "$build/baseline.so" "$build/current.so" verify "$shape" 16
done
for shape in 0 1; do
    PATH=/nonexistent "$build/extreme_parallel_bbo_impact_check" "$build/baseline.so" "$build/current.so" bench "$shape" 10
done
```

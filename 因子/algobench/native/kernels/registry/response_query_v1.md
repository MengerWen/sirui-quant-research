# 开盘冲击响应查询与归约 v1

- **版本** 以本卡首次提交为准。冻结对照为 `cdf0b6d2fdb0974d7dd25ff7e135523ca0900203`。
- **入口** `ExclusionIndexV1(TriggerAxis, scores)`、`query(left, right, excluded)`、`weighted_decay_upper_v1` 和 `ImpactChoiceV1`。头文件只借用整数触发者数组和单列浮点权重。调用方持有数组，索引构建后保持数组不变。[impact_query_v1.hpp](../response_pruning/impact_query_v1.hpp)
- **契约** 事件轴用 32 位下标。每个事件由偏移数组引用最多两个触发订单 ID。查半开区间，排除一个或两个 ID，返回正权重最高的事件，同分取较大下标，空结果返回 `-1`。零和 NaN 权重不参与排除后极值。每个区间最多保留七个下标。全局最大事件被排除时，沿它命中的禁止 ID 查替代事件。替代事件再命中剩余禁止 ID 时，查该分支的第二替代事件。每个稀疏表查询读取两个定长摘要，另扫两个不满 32 条的端块。
- **深市接线** `opening_impact_responses` 生产路径和 `opening_repost_factors` 融合扫描共用新归约器。沿用 `ResponseIndex::bounds`、原始无排除 RMQ、`response_time_value`、`response_saturation`、`update_local_winner` 和原分片归档顺序。撤单先与替代先分别缓存固定动作和固定排除 ID。时间与序号取自不同端点时，使用两者的原始独立最小值。尚未构建的长窗口按侧和规则惰性准备排除索引。128 条以内走有界直接扫描，非线性衰减、非微秒对齐或额外索引预算不足时沿用精确扫描。
- **舍入与决胜** 序号非降时，窗口末端事件给出所有规则共用的精确衰减上界，加舍入余量后裁剪。排除后权重最大值与窗口最小正相位权重给出强度上界，除法和乘法向外舍入。上界严格低于当前分数才跳过。候选仍按原始精确响应表达式计算。保留规则同分时的冲击序号和 kind 顺序，以及候选同分时的时间差、替代序号和订单 ID 顺序。序号乱序时衰减上界取一。
- **复用范围** 兼容模式继续使用 `NativePairPlan`，已选链赢家统一响应仍使用现有逐规则接口。两市可共用纯数组排除索引。接入其他响应定义时需核对事件下标同分规则、强度范围与衰减单调性。

## 本地离线核验

使用 WSL2 Alpine GCC 14.2.0、冻结 NumPy AVX-512 SVML 和 SciPy LSAP，启用 `SZSE344_OPENING_CANDIDATES`、`SZSE344_F40_MATCHING`、`SZSE344_DEPTH_SVML`。原生 Linux 链接通过，动态依赖检查无 `libpython`，在 `PATH=/nonexistent` 下实跑通过。主任务确认 Windows PE 项豁免。公司数据和全期墙钟留待外环。

独立 C++ 测试对照线性扫描核对 50,004 个区间，包含重复触发者、双排除、NaN、零强度、同分、边界与符号零。同一进程链接冻结源码和当前源码。五组合成行情共 35,764 条消息、567,144 对评分候选、45,882 条审计赢家和 470,280 个归约字段。单独和融合路径各核对 122,820 条逐单响应，另核对 266,110 条融合重报输出及两侧汇总。全部浮点数按 64 位位型比较，结果 0 ULP。额外样本覆盖 1,780 对时间与序号取自不同端点的候选、3 毫秒窗口边界及 `power=1.5` 精确回退。

第二轮按旧、新、新、旧顺序执行三组。单位为毫秒，表中为六次旧版和六次新版的中位数。查询加归约重放同一批已评分候选，重新分配归约器并复用上一阶段已使用的冲击索引。完整响应包含候选评分、查询、归约、审计与逐单输出，融合列包含共用扫描及重报输出。建索引加完整响应按每次运行的两段耗时相加后取中位数。

| 合成负载 | 候选对 | 替代先 | 旧版排除回扫 | 查询加归约 | 完整响应 | 融合重报 | 建索引加完整响应 |
| --- | ---: | ---: | ---: | --- | --- | --- | --- |
| 普通 | 5,400 | 4,600 | 24 | 1.850 → 1.157（降 37.5%） | 4.328 → 3.840（降 11.3%） | 8.003 → 6.615（降 17.3%） | 7.308 → 7.117（降 2.6%） |
| 高密 | 335,160 | 280,440 | 144 | 62.634 → 34.772（降 44.5%） | 97.530 → 66.496（降 31.8%） | 127.323 → 99.454（降 21.9%） | 124.758 → 99.864（降 20.0%） |
| 高频排除 | 223,488 | 168,192 | 248,064 | 138.401 → 27.612（降 80.1%） | 172.640 → 45.116（降 73.9%） | 173.545 → 66.577（降 61.6%） | 187.915 → 57.708（降 69.3%） |

首轮普通和高密查询加归约降 28.7% 和 40.4%，高密完整响应降 5.1%。第二轮按规则惰性构建排除索引，复用动作及事件衰减和相同输入的响应幅度。最终普通负载通过 25% 查询门，高密及高频排除负载的完整响应也超过 25%。

本切片由主任务消费。源码及可复测入口以本提交为保留源，`.local-build/` 保留冻结依赖、基线 blob、验证程序和日志 `round1-first.log`、`round2-final.log`。工作树交接后复查，合入和真实样本验收前保留本地证据。

## 复测

从工作树根运行。冻结依赖放在 `.local-build/frozen-deps` 的 `numpy-svml/linux/avx512` 和 `scipy-lsap`。SHA-256 清单见 `scripts/probe_szse344_cpp_pages.py` 和 `scripts/_numpy_svml_sources.py`。Windows linked worktree 可先用 Windows Git 将冻结文件的原始字节导出到 `.local-build/opening_candidates_baseline.cpp`。应与 `git rev-parse 'cdf0b6d2f:因子/algobench/experiments/szse344_cpp/opening_candidates.cpp'` 的 blob 哈希一致。

```powershell
New-Item .local-build/tmp -ItemType Directory -Force | Out-Null
$env:TMP = "$PWD/.local-build/tmp"
$env:TEMP = $env:TMP
$env:TMPDIR = $env:TMP
cmd.exe /d /c "git cat-file blob c5ac27d24be7d5be72aaf9c454f2796c2eeb8ea6 > .local-build\opening_candidates_baseline.cpp"
git hash-object --no-filters .local-build/opening_candidates_baseline.cpp
```

```sh
set -eu
ulimit -c 0
mkdir -p .local-build/tmp
build=.local-build
export TMPDIR="$PWD/$build/tmp" TMP="$PWD/$build/tmp" TEMP="$PWD/$build/tmp"
src=因子/algobench/experiments/szse344_cpp
native=因子/algobench/native
kernel=$native/kernels/response_pruning
deps=$build/frozen-deps
flags="-O3 -std=c++20 -fno-fast-math -ffp-contract=off -pthread"
formal="-DSZSE344_OPENING_CANDIDATES -DSZSE344_F40_MATCHING -DSZSE344_DEPTH_SVML -I$src -I$build -isystem $deps/scipy-lsap"
g++ $flags "$kernel/impact_query_test.cpp" -o "$build/impact_query_test"
PATH=/nonexistent "$build/impact_query_test"
for unit in "$src/opening_replay.cpp" "$src/opening_impacts.cpp" "$src/opening_f40.cpp" \
    "$src/opening_f40_matching.cpp" "$native/pair_svml_math.cpp" "$deps/scipy-lsap/rectangular_lsap.cpp"; do
    g++ $flags $formal -c "$unit" -o "$build/${unit##*/}.o"
done
for unit in "$deps"/numpy-svml/linux/avx512/*.s; do
    gcc -c "$unit" -o "$build/${unit##*/}.o"
done
g++ $flags $formal -DS1D_CANDIDATE -c "$kernel/impact_query_replay_test.cpp" -o "$build/new.o"
rename=""
for symbol in $(nm -g --defined-only --format=posix "$build/new.o" | awk '$2=="T" && $1 ~ /^(pair_|bbo_)/ {print $1}') \
    OpeningResponseIndex OpeningCandidateStock OpeningImpactLinkScan visit_opening_candidates score_opening_edges \
    prepare_opening_candidate_stock shares_opening_bbo_scan match_opening_candidates complete_opening_chain_links \
    prepare_opening_response_index opening_impact_responses opening_repost_factors opening_bbo_matches opening_template_actions; do
    rename="$rename -D$symbol=s1d_old_$symbol"
done
g++ $flags $formal $rename -DS1D_BASELINE -c "$kernel/impact_query_replay_test.cpp" -o "$build/old.o"
g++ $flags $formal "$kernel/impact_query_replay_test.cpp" "$build/new.o" "$build/old.o" \
    "$build"/*.cpp.o "$build"/*.s.o -o "$build/impact_query_replay_test"
ldd "$build/impact_query_replay_test"
PATH=/nonexistent "$build/impact_query_replay_test" 3
```

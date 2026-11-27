# 严格 PIT 定参

`pit_calibration` 是独立 C++20 静态库，`pit-calibration` 提供生产者和消费者可共用的 JSONL 入口。沪市 26 项、深市 25 项包括六核、F40 门限、结构标量和六个 f85 分层键。沪市另含 `lambda42_act`。运行依赖 C++ 标准库和 OpenSSL Crypto。

## 采集接入

1. 用作业签收的交易日历、股票主数据和已知可用的原始输入确定股票池。用 `catalogue(market)` 取得指标目录。每个 `Series` 对应一个市场、指标、阶段、上游参数 SHA-256、观测合同、截点及股票池合同。固定直方图边界和精确支持留存开关也是系列合同的一部分。
2. 在股票支持归约之前把 `StockRun` 交给 `summarize`。每个输入股票最多出现一次，代码保留前导零。结构支持由升序唯一的正有限点 `[value, weight, count]` 组成。核尺度交付零个或一个股票日中位数，可另外传 `zero_events`、`missing_events`。股票资格通过但指标缺失时传空 `points`。f85 分层使用同一时点的交易所、板块和流动性元数据先筛出该键的股票，再按本接口归约。
3. `DayIdentity` 绑定交易日、可用时刻、单调递增的修订号，以及原始输入、可用性证据和股票池 SHA-256。调用方用已有签收记录校验这三个来源摘要。从作业完成或发布规则取实际 `available_at`。没有可靠可用性证据的日留缺。
4. `verify` 校验合同、五桶结构、覆盖与内容 SHA-256。全市场独立做股票等权归一化，四桶加未分桶贡献恰好核对全市场的覆盖。覆盖字段按 `[合格股票, 有支持股票, 正值事件, 零值事件, 缺失事件]` 排列。固定直方图为左闭右开，包含两端溢出桶。每格依次存计数、质量、一阶矩、二阶矩。兼容的空桶返回 `null` 参数。

可接入的现有生产采集点和函数分工

| 入口 | 复用与接入位置 |
| --- | --- |
| `calibration_merge_support_v1`、`calibration_support_quantiles_v1` | 直接链接公共 C ABI。精确路径用原函数完成同值归并、等权日归一与分位数端点。 |
| `fit_open5m_kernel_scales.cpp` 的 `fit` 与 `median` | 六核沿用先股票日中位数、再桶日中位数、最后日期等权中位数的计算口径。偶数中位数沿用两中间点求和除二，再除 `ln(2)`。 |
| 沪市 `add_day_runs`、`DailySupports::estimate` | 生产者可在股票支持并入日支持前登记五桶。依赖型 F40 与结构指标按实际阶段及同一上游 SHA 组成系列。 |
| 深市 `StageRun::record`、`DepthReduction::append`、`stock_support` | 生产者可复用股票内去重和 f85 元数据，在写日支持前交付股票代码、支持列及质量计数。 |
| 沪市 `StageParameters::accept` 与深市 F40 阶段更新 | 参数值沿用门限向上取整。CLI 同时返回取整前的 `statistic` 和用于运行的 `parameter`。 |

本次通过新目录提供采集接入 API。沪深冻结套件直接对基线生产入口运行。

## 归约和恢复

`Reducer::offer` 验证日收据。相同日、版本和哈希可安全重传。不同系列无法合并，同版异内容和颠倒的版本可用顺序会被拒绝。一个已发布决策之后，只接收当时尚不可用于该决策的新收据。

`advance(t)` 使用上海时区日期和纳秒级绝对时刻，要求交易日与可用时刻分别严格早于决策日与决策时刻。交易日历支持 1992–2261 年的上海固定 UTC+8 时钟。扩张窗默认日等权。EWMA 支持 H=5、10、20、40、60、120，前一交易会话权重为 1，缺失会话仍计龄，晚到的旧日按原会话衰减。原始事件计数不衰减。

常规推进消费一遍已可用摘要。复杂度随摘要条数线性增长的条件是固定摘要宽度，外加乱序收据入队和键更新的对数成本。精确核尺度中位数由两组有序多重集合维护。离散支持随不同取值数增长。扩张窗精确分位数审计和临近分位边界时的原生回查都按实际支持量计费。

连续项采用 Phase 1 的固定对数网格，`alpha=0.00025`，用调和中心代表区间，保留完整离散支持。当前日质量用双精度，累计秩质量用 `long double`。Phase 1 归档采用 2⁵² 整数单位质量，实际归档的选秩一致性需要原始验证输入。默认保留精确轨，扩张窗靠近秩边界时可从原生分位数定位正确网格。连续系列可显式配置 `retain_exact=false` 只保存直方图和对数质量。该模式在数值秩边界无法用精确支持复核。

修订生效时从最近的未受影响检查点安全重放。内存保留最近八个检查点，默认每 32 次决策取一个。过早的修订从已签收摘要重建。持久化由调用方保存不可变收据和 `checkpoint()` 的 JSON。重启时先提供可核对的收据，再 `restore()`，并继续推进。恢复校验日历、系列、窗口、已生效收据集合、状态 SHA-256 和决策顺序。载荷包含支持分布与累计状态，使用经签收的运行目录保存。SHA-256 用于内容完整性，可用时间真实性依赖上游证据。

## CLI

`catalogue` 输出两市指标与估计定义。下面的接口以单系列为归约单位。按市场、指标、阶段和同源上游拆开 journal，独立系列可由调用方并发运行。

```bash
pit-calibration catalogue
pit-calibration summarize < stock-day.jsonl > summary.jsonl
pit-calibration reduce < journal.jsonl > decisions.jsonl
pit-calibration phase1-evidence /path/to/local/track-d-phase1
pit-calibration kernel-bootstrap /path/to/local/track-d-phase1 /path/to/daily_param_series_601d.json
```

`summarize` 读一行含 `series`、`identity`、`stocks` 的对象，输出一行带签收哈希的日摘要。系列字段为 `market`、`metric`、`stage`、`upstream_sha256`、`observation_contract`、`cutoff`、`universe_contract`、`edges` 和可选 `retain_exact`。日期用 `YYYY-MM-DD`，可用时刻用带显式偏移的 RFC 3339 `available_at` 或整数 `available_at_utc_ns`。支持例 `{"code":"600001.SH","points":[[2.0,1.0,20]],"zero_events":3,"missing_events":1}`。收据字段使用 `trading_day`、`revision`、`input_sha256`、`availability_sha256`、`stock_pool_sha256`。

`reduce` 首行接收 `series`、有序 `calendar`、可选 `window`，后续逐行接收下列记录。

- `{"summary": <完整日摘要>}` 提交日收据。
- `{"decision_at":"2026-10-30T09:30:00+08:00"}` 输出五桶估计。
- `{"checkpoint":true}` 输出 `{"checkpoint":{...}}`。
- `{"restore": <checkpoint 对象>}` 在已读入收据且尚未输出决策时恢复。

`window` 支持 `half_life`、`exact`、`checkpoint_every`，默认分别为 `0`、`false`、`32`。错误写入 stderr 并返回退出码 1。先前逐行发出的完整结果仍可按各自时点使用。

## 离线验收

```bash
cmake -S . -B /tmp/pit-build -DSIRUI_BUILD_POLISH=OFF \
  -DCMAKE_BUILD_TYPE=Release -DCMAKE_INTERPROCEDURAL_OPTIMIZATION=OFF \
  -DCMAKE_CXX_FLAGS='-march=x86-64 -mtune=generic -fno-fast-math -ffp-contract=off' \
  -DPIT_PHASE1_DIR=/path/to/local/track-d-phase1 \
  -DPIT_PHASE0_KERNEL_DAILY=/path/to/daily_param_series_601d.json
cmake --build /tmp/pit-build -j4
PATH= /usr/bin/ctest --test-dir /tmp/pit-build --output-on-failure
flock /tmp/sirui_wsl_abba.lock /tmp/pit-build/pit_calibration_tests benchmark /path/to/local/track-d-phase1
```

双编译器空 PATH 验收均为 PIT 11/11、沪市 13/13 加 Stage 4B 1/1、深市 3/3、Doris 4/4。沪市原生冻结夹具在 1、4、16 工位下分别复核 159 个数值和额外 7 个 F40 分位数，均为 0 ULP，工作集溢写 0 B。每个工具链审计六个目标文件，新增 ZMM、FMA 和 FMS 均为零。每个工具链 32 个动态 ELF 的 `ldd -r` 检查洁净。

`phase1-evidence` 直接读取本地六份报告和数据文件，复核两市 683 条时点记录、7 种窗口评分和各 10 组上游扰动。两市扩张窗有值单元分别为 11,132 和 17,050 个。深市研究窗仅 `c_queue` H=120 有 625 个数值变化。

| Phase 1 已签收的 601 日精度记录 | 六核和离散 | 连续项最大相对误差 |
| --- | ---: | ---: |
| 沪市 | 13 项 0 ULP | 0.0224002% |
| 深市 | 13 项 0 ULP | 0.0245642% |

`kernel-bootstrap` 从 Phase 0 本地签收文件读取前 601 日的全市场六核日中位数，用新引擎重算扩张窗并逐日对拍 Phase 1。沪市 3,602/3,606、深市 3,601/3,606 达到 0 ULP，两市各六个 601 日终值均为 0 ULP。其余 9 个早期估计相差 1 ULP。来源文件的日值已除以 `ln(2)`，重算前换回原单位会损失部分输入有效位。本检查为旧日报指定当日 15:00 可用。

Phase 1 日支持帧存放在报告登记的服务器归档，历史供应商实际送达时间尚未验证。新引擎对 683 日原始帧的扩张窗与 EWMA 端到端对拍尚待离线输入。当前 CTest 用独立合成支持覆盖每个指标，以及时点边界、晚到、修订、空桶和恢复。

单核持锁基准使用 Phase 1 的 683 个交易会话和合成股票支持，每市每项指标每个窗口执行 683 次决策。按两次样本均值报告推进及估计耗时，输入构造、验证和 JSON 读写不计入该列。

| GCC | 沪扩张 | 沪 H=120 | 深扩张 | 深 H=120 |
| --- | ---: | ---: | ---: | ---: |
| 12.2 | 432 ms | 328 ms | 413 ms | 323 ms |
| 15.2 | 401 ms | 353 ms | 385 ms | 331 ms |

每轮含两个市场和两种窗口，实际总墙钟 5.24–5.63 秒，峰值驻留约 20 MiB，无进程换页。输入和状态均在内存，无支持溢写。这组数值覆盖合成归约路径，真实全池常驻内存与吞吐仍需原始支持帧验证。

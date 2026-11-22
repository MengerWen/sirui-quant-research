# 沪深定参的逐股等权支持数组

沪市公开订单可成交性、沪深结构参数和深市 F40 阶段都调用 `reduce_stock_day`。输入是一只股票一天的一维观测，输出为升序唯一值、每个值的权重和有限观测总数。日期间的权重归约另由 `merge_equal_dates` 和 `equal_date_quantiles` 完成。

| 原函数或调用方 | C++ 迁移决定 |
| --- | --- |
| `reduce_stock_day`、`_rle` | 逐股输入的每项权重都是 1/N。C++ 对有限值排序一次，按重复次数乘以已舍入的 1/N，得到与等权项精确求和相同的 binary64 值。保留第一次出现的零的符号。非等权的旧 `_rle` 继续供多股归约使用。 |
| `stock_support_tolerance_comparison` | 原校验已经要求权重逐位等于上述乘积。本次回归直接比较每个值和权重的 64 位表示。 |
| `collect_public_marketability`、`formal_sse_calibration.collect_structural`、`formal_structural_calibration`、`formal_f40_stages` | 直接沿用逐股入口和 `WeightedSupportRun`，各市场的行情回放、样本选择和缺失语义由原调用方决定。 |
| `build_pair_native.build` | 复用冻结编译选项、源码和库的 SHA-256、编译日志与依赖记录。逐股调用在现有进程池中运行，每次只用一个工作线程。 |

在 Linux 研究仓库根目录、对应的研究环境中构建一次：

```sh
python scripts/build_pair_native.py --calibration-stock-support \
  --output-root .local-output/native/calibration-stock-support
```

后续新进程的定参入口会使用该库。也可把 `SIRUI_STOCK_SUPPORT_BUILD` 指向单独构建目录的 `BUILD.json`。发现已配置的构建身份与源码或库不符时，调用会报错。没有安装默认构建时，原有调用者仍可使用 Python 路径。

定参收据的科学代码身份同时记录两个支持分布内核的实际后端。使用原生库时记录源码、库、编译器及选项；冻结参考使用 `SIRUI_CALIBRATION_SUPPORT_ENGINE=python`，要求两个库都存在的试算使用 `native`。在新进程启动前设置，换后端会生成不同的恢复身份。

原生入口是 `calibration_stock_support_v1`，允许 C++ 直接传入 binary64 数组及两个容量为 N 的输出缓冲。返回唯一值数，另写有限观测数。该函数只依赖 C++ 标准库。历史 P75 与 601 日计时包含其他阶段，不能直接用于估算该函数带来的整日收益。

## 全池逐日归约

`merge_equal_stock_days` 把非空股票赋予相同权重，用各股票的有序分布生成当天全池分布。C++ 入口 `calibration_merge_support_v1` 直接归并这些数组，同值按输入股票顺序取第一个值的位表示。股票内部的权重和与同值的归一化权重和均按 binary64 精确求和后舍入。空分布、单股归一化和原有内存准入继续由公共入口处理。跨交易日的 `merge_equal_dates` 复用同一原生归并，单日权重相等。按原先每项 48 字节检查可物化的跨日数组；超过该范围的精确分位仍走三遍流式算法。

在研究仓库运行 `python scripts/build_pair_native.py --calibration-merge-support --output-root .local-output/native/calibration-merge-support` 后，新进程中的日级归约会载入已核对源码及库哈希的构建。Windows 的定向回归共 49 项通过，包括异尺度正权重、带符号的零、空股票和重复值的逐位核对。

## 沪市连续区间定参

在 `wenjie` 上，从 2024-10-28 至 10-30 的沪市正式结构定参归档读回三个 Arrow 包。逐日核对原始收据、文件长度、SHA-256 和数组位表示。表中秒数是相同进程、相同内存输入的三次配对实测中位数。日期按原归档顺序处理。

| 交易日 | 逐股抽样观测数 | 逐股旧 / C++ 秒 | 全池九组归约旧 / C++ 秒 | 全池归约加速 |
| --- | ---: | ---: | ---: | ---: |
| 2024-10-28 | 1,201,439 | 0.231 / 0.061 | 0.820 / 0.534 | 1.54 倍 |
| 2024-10-29 | 1,365,850 | 0.297 / 0.074 | 0.823 / 0.564 | 1.46 倍 |
| 2024-10-30 | 1,662,053 | 0.320 / 0.088 | 0.772 / 0.534 | 1.45 倍 |

逐股测试每天选 12 组，依据签收分布恢复各值出现次数，再固定种子打乱。全池测试使用当天全部归档股票，按九组参数计算，一共核对 27 份全池分布；每份都与历史签收的值、权重及观测数一致。九组分布统计的观测可重叠，不应视为独立的行情行数。两项试验的 guard 都是 16 核上限、100 GiB、零 swap，实用平均核数分别为 0.83 和 0.99，峰值内存分别为 350 MB 和 703 MB。三份输入共 215,985,870 字节，全池测试逐日取包、验签、解码及准备耗时 0.50、0.53、0.52 秒，单独列账。正式运行从行情取数开始，还包含结构和 F40 估计、跨日冻结及输出回读。

逐股和全池的原始三次计时、逐组哈希及 guard 记录位于[实测证据目录](2026-11-22-native-calibration-stock-support-evidence/)。

`run_sse_public340_calibration.py --timing-only --dates …` 支持 1 至 5 个交易日。在登记的试算目录给出独立的 output、control、hot 和代码版本，省略工程核参数时，第一遍使用整个区间估计六项参数，再用冻结值开始第二遍。区间参数包记录 `kernel_estimation_scope=selected_dates`，运行时校验输入包引用、六项实用值和内容哈希。需要重放某一阶段时，`--engineering-kernel` 与 `--engineering-kernel-sha256` 可配对指定独立的上游包。两种试算参数包都标记为 `timing_only`，601 日正式参数保持独立签收。

本次有界试算登记在 wenjie 的 `outputs/sirui/sse-cpp-calibration-20261122`，控制目录为 `~/.local/state/sirui/sse-cpp-calibration-20261122`，本地工作区为 `/tmp/wenjie-sse-cpp-calibration-20261122`。各次试算使用独立子目录，同一项目所有子目录合计占用持久载荷 20 GB、控制文件 64 MiB、本地工作区 16 GiB 的预算；每次准入还核对账户总占用、预留容量及系统盘余量。

因子入口 `scripts/run_sse_public340_factor_production.py interval-stock` 可在该区间内选一日、1 至 32 只股票，以 `--interval-complete` 和 `--interval-complete-sha256` 指定完成凭证。它复用正式取数、频道时钟、参数绑定和评分函数，将单股结果写到本次任务的 `factor-probes` 子目录。整日生产入口仍要求正式冻结包。

# 601 日分组定标预检：L2、米筐与分析的并行依赖研究

**L2 与米筐取数可以重叠。现行程序只要求米筐知道每个目标日的股票池和前一交易日，并不要求先得到 601 日的全部核中心。** 当前控制器把两个阶段串起来，是执行流程的选择。完整的预测中心、分档边界、留一评价等分析仍要使用同一份完整 601 日面板；分批产生的结果不能直接拼成全期结果。

本轮核对源码和计划，没有启动、停止或修改计算。当前业务版本为 `01c7e85b812f94605ccfca32a641f56ad6354008`；本地研究版本为 `a0e3fa249ee8da1a350c6f35000801bd6890b311`。下文涉及的米筐取数、面板、分析、L2 引擎、分析核心与股票池函数，在这两个已提交版本之间没有差异；接续控制器以本地版本为准。原计划的 200 日范围已按研究者要求扩为 601 日，实际配置记录日期文件路径、哈希和 `count: 601`。[601 日配置第 1–8 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/configs/grouped_calibration_precheck_szse_601_v1.yaml:1>)

## 1. 当前程序为什么串行

`continue_grouped_calibration_precheck.py` 先等待剩余 L2 的整个 guard 和 launcher 退出，再核验全部 601 日回执，之后才启动米筐前台 SSH 子进程。米筐结束且原始文件、规范化文件的哈希通过核验后，控制器生成全期面板，最后启动全期分析。这个顺序可直接在 `run()` 中看到。[控制器第 281–310 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/continue_grouped_calibration_precheck.py:281>)

原计划也按 Task 5“剩余日期”、Task 6“取数、面板与分析”的次序描述流程。但验收表明确禁止的是“L2 未完成时进入分析”；米筐的字段合同只要求日期为 t−1、股票池为 runner 输出的股票日，没有规定所有米筐请求必须在最后一个 L2 日期完成后开始。[计划第 49–56 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/PLAN/2026-10-08-grouped-calibration-bucket-precheck.md:49>)、[第 212–215 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/PLAN/2026-10-08-grouped-calibration-bucket-precheck.md:212>)、[第 327–337 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/PLAN/2026-10-08-grouped-calibration-bucket-precheck.md:327>)

因此可以调整取数的执行时间，同时保留“全期 L2 验收通过后才进入正式分析”的条件。历史数据的查询先后不决定是否存在未来信息；决定这一点的是请求和特征计算所用的日期。

## 2. 各阶段的真实依赖

| 阶段 | 必需输入 | 是否需要等待全部 601 日 L2 | 现有程序能否直接提前执行 |
|---|---|---|---|
| L1 日线、市场日线、证券与日历输入冻结 | accepted L1 缓存及 Doris 只读查询 | 不需要 | `--extract` 独立于 L2 和米筐，但已冻结的本次输入应直接复用 |
| 全 601 日的日线滚动特征与市场特征 | 冻结日线、完整交易日历、601 日清单 | 不需要 | 函数已独立；CLI 没有只生成特征缓存的入口 |
| 第 t 日米筐请求 | 第 t 日准确股票池、accepted 日历中的 t−1 | 只需该日股票池 | `--days` 可传已完成日期；程序没有等待未完成日期和增量恢复功能 |
| 第 t 日面板行 | 当日 L2 中心、对应 t−1 的米筐、日线特征、板块与市场特征 | 不需要 | `build(..., days)` 支持子集，但会覆盖同一个全局面板文件 |
| 正式全期预测、边界、中心与评价 | 完整 601 日面板及全期验收 | 需要 | 正式分析明确检查日期集合等于冻结清单 |
| 最终验收、哈希封存与正式索引 | 全部阶段退出、完整文件与回执 | 需要 | 应在全部写入结束后执行 |

输入提取与面板构造是两个独立函数；`main()` 也把 `--extract` 和 `--days` 分别处理。[面板脚本第 89–110 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/build_grouped_calibration_precheck_panel.py:89>)、[第 134–146 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/build_grouped_calibration_precheck_panel.py:134>)

米筐程序在循环中只读取 L2 股票日表的 `code` 列，随后按四个 API 请求 t−1。它不读取任何 `<kernel>__median` 或正值计数作为请求参数。因此“需要 L2 的股票池”和“需要 L2 的核中心”是两个不同依赖。[米筐脚本第 58–79 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/fetch_grouped_calibration_precheck_rqdata.py:58>)

正式分析检查 `l2_complete`、计时门槛、计数守恒、米筐日期，并要求面板日期集合完整；只有金丝雀模式接受日期子集。[分析核心第 71–77 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/grouped_calibration_precheck.py:71>)、[分析脚本第 355–364 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_grouped_calibration_precheck_analysis.py:355>)

建议的依赖图如下。图中“提前准备特征”和“按日追随取数”是可实现的流程，尚未表示现行控制器已经支持。

```mermaid
flowchart LR
  I[冻结日历、证券、日线] --> F[提前计算全期日线与市场特征]
  I --> L[逐日 L2 计算]
  L --> D[当天完整回执与股票日表]
  D --> R[单一前台米筐进程取 t−1]
  D --> P[当天面板分区]
  R --> P
  F --> P
  L --> V[全 601 日 L2 guard 与回执验收]
  P --> A[合并并核验全 601 日面板]
  V --> A
  A --> C[全期交叉拟合、分档、留一与支持评价]
  C --> S[验收与封存]
```

## 3. 已完成的 L2 日期可以怎样交给米筐

### 3.1 以完整日期回执作为就绪标志

L2 引擎要求当天每个 `expected_code` 都有完整股票日 marker，先写入 `stock_day_medians/date=<t>.parquet` 和 `date_medians/date=<t>.parquet`，再生成包含文件哈希、代码版本、配置哈希、股票日数和源股票池哈希的完整日期回执，最后清理本任务热数据。[L2 引擎第 1958–1966 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_open5m_kernel_calibration_szse_history.py:1958>)、[第 2048–2052 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_open5m_kernel_calibration_szse_history.py:2048>)、[第 2093–2127 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_open5m_kernel_calibration_szse_history.py:2093>)

Parquet 和 JSON 发布函数都先写临时文件，再调用 `os.replace`。本项目持久路径为 S3FS；消费者仍应通过回执和哈希核验读取完整性，不能只看到最终文件名就开始取数。[L2 引擎第 454–468 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_open5m_kernel_calibration_szse_history.py:454>)、[第 1831–1841 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_open5m_kernel_calibration_szse_history.py:1831>)、[存储规范](../../AGENT.md)

取数消费者应只处理“完整回执已经发布且通过核验”的日期。核验至少包括：

1. 日期在冻结 601 日清单内；回执为 `status=complete`，业务 revision 与冻结配置哈希正确，候选保留为 `none`。
2. 股票日 Parquet 和日期中心 Parquet 的 SHA-256 与回执一致。
3. 股票日键唯一，日期正确，股票日数和代码集合正确，L2 计数守恒。
4. 使用原 accepted 日历计算 t−1；查询代码来自该日完整股票日表，不根据 `status` 或米筐缺失情况减少股票池。

现有 `load_completed_date_receipt()` 已实现身份、保留策略和文件哈希核验；现行全期控制器另外检查键、日期、计数与输入快照。可将这些检查拆成可复用的单日验收，避免为提前取数降低验收要求。[L2 引擎第 590–630 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_open5m_kernel_calibration_szse_history.py:590>)、[控制器第 225–242 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/continue_grouped_calibration_precheck.py:225>)

L2 日回执允许启动该日取数，但不能代替全期 guard 的最终验收。如果 L2 最终发生 OOM、watchdog 或其他失败，已取的米筐文件可以保存为输入证据，正式分析仍不应开始。[控制器第 28–38 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/continue_grouped_calibration_precheck.py:28>)

### 3.2 股票池也可在重型计算前独立准备，但要复用准确来源

当前 L2 的股票池由 `load_cancel_lag_universe(reference_root, selected_dates)` 读取 accepted L1 缓存，按证券类型、交易所代码、上市日与退市日生成点时股票日；引擎再筛选深市和冻结配置的代码模式。它不是依据 L2 核中心的正值与否生成的。[股票池函数第 721–753 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/cancel_lag_distribution.py:721>)、[第 768–804 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/cancel_lag_distribution.py:768>)、[L2 引擎第 2141–2147 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_open5m_kernel_calibration_szse_history.py:2141>)

引擎对 `skipped_no_data` 股票也生成空股票日摘要；当天发布前必须核对 marker 代码集合等于全部 `expected_codes`。成功日期的股票日表因此覆盖该点时源池，不会因为某个核没有正值而删去股票。[L2 引擎第 1784–1816 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_open5m_kernel_calibration_szse_history.py:1784>)、[第 2358–2369 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_open5m_kernel_calibration_szse_history.py:2358>)

据此，可以给米筐增加一个“从同一 accepted 输入重建冻结股票池”的入口，使米筐不再等待 L2 日回执。但需要记录 accepted manifest、源文件哈希、日期和配置，并在每个 L2 日期完成后核验精确代码集合及 `source_universe_sha256`。源码表明重建路径存在；本轮没有执行这一等价验收。

不能把现成的 `inputs/instruments` 行数、今日上市股票列表或日线出现过的代码集合直接当成等价股票池。日线表会有缺失和停牌，现成证券文件是否保存上市、退市和证券类型字段也必须检查。先向一个更大的股票池取数、最终按 L2 股票日左连接，在理论上可行，但要单独证明米筐结果覆盖准确股票池，并核对额外股票的查询不会影响规范化与统计口径；当前脚本没有相应验收入口。

## 4. 日线特征与面板可以提前准备到哪一步

`daily_features()` 只使用冻结的日线、目标日期和 accepted 日历。它先把每只股票重排到完整交易日历，在 20 个交易日窗口上计算，至少 10 个有效日；滚动结果统一 `shift(1)`。`log_prev_close` 使用第 t 日的前收盘价。`market_features()` 独立计算市场日线及 5 日均值，再映射到 t−1。[面板脚本第 27–64 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/build_grouped_calibration_precheck_panel.py:27>)

这两个函数可以在 L2 运行时提前计算全 601 日，并把结果作为带输入哈希的特征缓存。滚动窗口必须保留 2023-11-01 起的历史和完整交易日历；不能把“当前批次的前 20 行”当作“前 20 个交易日”，也不能用前一个已处理日期代替 accepted 日历中的 t−1。

日面板由 L2 股票日左连接日线特征，再按 `(rq_date, code)` 左连接米筐，最后加板块和市场特征。这样会保留米筐缺失的 L2 股票日，而不是缩小样本。[面板脚本第 67–86 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/build_grouped_calibration_precheck_panel.py:67>)

现有 `build(run_root, days)` 可传日期子集，但每次都会读取整份日线并重复计算特征，而且每次都写回 `panel/precheck_panel.parquet` 和 `panel/manifest.json`。它尚不具备独立日分区和增量合并功能。若反复对已完成日期调用现有 CLI，会反复计算历史滚动特征，并覆盖此前的面板，不适合直接作为持续流水程序。[面板脚本第 113–130 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/build_grouped_calibration_precheck_panel.py:113>)

更合适的分工是提前准备一次全期日线与市场特征；米筐逐日完成后，可以发布独立日期面板。最后对全部日期合并、核对唯一键、股票日数、计数守恒、输入哈希和缺失覆盖，再生成正式全期面板。是否值得提前拼日面板，要结合面板阶段的实测耗时；只重叠 L2 和米筐就可以消除主要的串行等待。

## 5. 为什么完整分析不能按日期分块后拼接

| 分析 | 全期依赖 | 分块结果不能直接合并的原因 |
|---|---|---|
| 预测中心中位数回归 | 全池股票的固定 5 折、全训练折的均值和标准差、全期有效训练样本与股票权重 | 提前拟合会改变折成员、标准化、训练抽样与系数；以后补日期不能只补预测行 |
| 惩罚强度选择 | 每个候选 alpha 的全期外层 OOF 拟合度 | 分块最优 alpha 不等于全期最优 alpha |
| 等频、预测中心等距与 2×3 网格边界 | 全部有效股票日、每只股票总权重为 1 | 每块的 `n_i` 和分位点不同；中位数、分位点通常不能由各块的中位数或分位点恢复 |
| 分组全期中心与股票留一 | 先每组每天跨股票中位数，再跨日中位数；同一股票要从其全部日期和分组中删去 | 分块只删局部日期会改变估计器和回退共用中心 |
| 股票误差与中位位置指标 | 全期逐股 `e_i`、`G<`、`G≤`，再跨股票等权汇总 | 简单平均各块曲线不保留逐股中位数、有效日数和全期中心 |
| 单股参照与年度中心 | 冻结 601 日序号奇偶分半；年度结果沿用全期分档 | 各块自行编号、拟定边界会改变参照划分和年度组成员 |
| 市场层季度留一 | 每次以其余所有季度重新估边界和组中心 | 在当前块内做季度留一，会减少训练季度并改变曲线 |
| 方差分解 | 全期逐股效应、股票有效日数权重、均值与方差 | 分块方差之和或均值没有包含全期间的变化和相应权重 |
| 交叉单元支持与误差 | 全期股票层、市场层边界；完整 eligible 日期集合与留一中心 | 后续日期可能改变单元、支持中位数、无支持日数和评价中心 |

预测程序以完整面板的所有股票构造固定折；对训练折先计算标准化，再按全期有效样本权重抽最多 60,000 行，抽样后重新使训练股票总权重相同。[分析核心第 266–303 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/grouped_calibration_precheck.py:266>)、[第 306–347 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/grouped_calibration_precheck.py:306>)。alpha 的选择来自完整 OOF 分数。[分析脚本第 90–108 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_grouped_calibration_precheck_analysis.py:90>)

分位点和留一中心的全期依赖分别在 `bucket_boundaries()` 与 `hierarchical_centers()` 中实现；回退中心也基于全期股票留一。[分析核心第 80–118 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/grouped_calibration_precheck.py:80>)、[第 131–196 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/grouped_calibration_precheck.py:131>)。逐股误差和方差分解实现见[第 199–234 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/grouped_calibration_precheck.py:199>)。

单股参照使用冻结日期序号奇偶；年度中心是在全期分组之后切年度。[分析脚本第 49–70 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_grouped_calibration_precheck_analysis.py:49>)、[第 163–180 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_grouped_calibration_precheck_analysis.py:163>)。季度留一每次以其他季度作训练，[分析核心第 238–255 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/因子/algobench/src/algobench/grouped_calibration_precheck.py:238>)；交叉单元从全期股票和日期特征确定边界，并计入符合该市场档的无支持日，[分析脚本第 245–284 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_grouped_calibration_precheck_analysis.py:245>)。

可按日先生成的科学中间结果包括：L2 股票日中心和计数、当日日级中心、单日输入覆盖、日期和哈希检查、逐日原始支持量。它们可以帮助发现缺失或日期错误，但不能提前标成完整的分档曲线、预测系数或全期支持评价。全期数据齐备后，现有分析程序已经能把不同核、不同方案和回归折并行计算；这是同一份完整输入上的任务并行。[分析脚本第 141–148 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_grouped_calibration_precheck_analysis.py:141>)、[第 187–189 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_grouped_calibration_precheck_analysis.py:187>)、[第 288–298 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_grouped_calibration_precheck_analysis.py:288>)。

## 6. 当前脚本还缺哪些并行运行能力

1. **等待日期就绪。** 米筐 `for day in days` 直接读该日 Parquet；文件尚未产生时会失败，没有回执轮询和生产者失败识别。直接传全部日期、现在就运行现有程序，不能自然跟随 L2。[米筐脚本第 60–65 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/fetch_grouped_calibration_precheck_rqdata.py:60>)
2. **跨调用保存全期 manifest。** 每次启动都是 `receipts=[]`；每完成一天及最后结束时都覆盖同一个 `rq_fetch_manifest.json`。对几个日期调用成功，`status=complete` 也只表示这一批完成。连续运行多个批次不会自动累计成 601 日验收 manifest。[米筐脚本第 59 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/fetch_grouped_calibration_precheck_rqdata.py:59>)、[第 102–113 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/fetch_grouped_calibration_precheck_rqdata.py:102>)
3. **可靠断点复用。** 米筐脚本没有检查已有日期回执和文件哈希后跳过的逻辑；重新调用会重取并覆盖相同 API 与规范化文件。当前控制器同样没有“发现完整米筐输入后直接采用”的分支，L2 结束后仍会再次取全部日期。[米筐脚本第 81–85 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/fetch_grouped_calibration_precheck_rqdata.py:81>)、[控制器第 282–289 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/continue_grouped_calibration_precheck.py:282>)
4. **单一写入者与原子米筐回执。** 米筐 API 文件、`normalized.parquet` 与 manifest 目前直接写最终路径；并没有 L2 的临时文件发布与完整日回执协议。两份现有 fetch 会覆盖同一个全局 manifest；相同日期还会覆盖同一数据文件。控制器的锁按本地 `state` 文件名创建，不是按 `RUN_ROOT` 锁定全部消费者，换一个 state 路径仍可能重复运行。[米筐脚本第 81–113 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/fetch_grouped_calibration_precheck_rqdata.py:81>)、[控制器第 337–356 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/continue_grouped_calibration_precheck.py:337>)
5. **面板独立分区。** 现有 CLI 没有“特征缓存”“发布日期分区”“最终合并”三个入口，每次构造子集会覆盖全局面板与 manifest。[面板脚本第 121–130 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/build_grouped_calibration_precheck_panel.py:121>)
6. **并发资源与计时证据。** L2、正式面板和分析都用 `heavy_task` guard 锁；同名锁被占用会失败。米筐前台 SSH 不经过这个 guard，因此源码没有阻止它和 L2 同时运行，也没有证明同时运行后的 CPU、内存、S3FS 和网络竞争可忽略。[控制器第 174–195 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/continue_grouped_calibration_precheck.py:174>)、[米筐脚本第 128–141 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/fetch_grouped_calibration_precheck_rqdata.py:128>)、[guard 第 815–833 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_guarded.py:815>)

因此，“现在另开一个现有 fetch，把已完成日期传进去”虽然能产生那一批输入，仍需要可靠的阶段交接和 manifest 整合。若原控制器继续按原逻辑运行，提前取数可能在 L2 结束后被再次请求，节省的时间会丢失。

## 7. 可选并行方案与选择依据

| 方案 | 做法 | 优点 | 必需实现与限制 |
|---|---|---|---|
| 单一米筐进程追随 L2 日回执 | 初始化一次；轮询完整日期回执；验收后取对应 t−1；单日回执持久化，最终汇总 | 直接沿用 runner 的准确股票池；可消费当前已完成日期；保留一次初始化和现有单日 API 参数 | 增加日期等待、增量恢复、单写入者锁、原子发布、控制器采用已有结果的逻辑 |
| 独立重建准确股票池后，全米筐与 L2 并行 | 复用 accepted 点时股票池函数与同一冻结配置；预先取全部 601 个 t−1，随后逐日和 L2 核对 | 不依赖 L2 日回执；两个阶段完全独立推进 | 当前 fetch 无独立股票池入口；必须核对源 manifest 与每日期的精确池/哈希；本轮未执行等价验收 |
| 对已就绪日期分批取数 | 每批串行调用现有四 API；保存批次 manifest，最后严格合并 | 可用现有单日请求方式，便于观察小批资源 | 每批重新初始化；需要防止全局 manifest 覆盖、重复日期、旧控制器重取；不能裸用多份现有脚本 |
| 扩大股票池取数，再按准确 L2 左连接 | 提前请求覆盖全期的较大代码集，最终仅保留 L2 股票日 | 不必等 L2 输出 | 增加请求量；必须检验准确池覆盖和缺失；不能默认现成证券行数就等价；收益未实测 |
| 同时做 L2 和全期分析 | 用部分面板先跑模型和曲线，后续合并 | 可作临时诊断 | 无法作为正式全期结果；会改变多项科学定义，不建议用于本次正式交付 |

源码证据支持优先实现“**一个米筐前台进程追随验收通过的 L2 日期，正式分析保持全期输入**”。这减少股票池重建的不确定性，也能复用已经完成的日期。若还要提前准备日线特征，应单独测量资源与耗时，避免在 L2 期间重复运行整份面板构造。

凭据仍须按当前实现经 SSH 标准输入进入前台进程内存；不要为并行把米筐凭据写入服务器 launcher、文件、命令行或日志。现有 transport 将凭据放在 SSH 的 JSON 标准输入，stdout/stderr 保留在本地内存，输出仅写经过筛选的 transport 回执。[米筐脚本第 124–153 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/fetch_grouped_calibration_precheck_rqdata.py:124>)

## 8. 资源观察与节约时间

### 8.1 现有测量支持单一取数进程重叠，但还缺组合实测

2026-10-09 08:44:29–08:45:29（北京时间），只读采样当前剩余 L2 scope 三次，每次相隔约 30 秒。账户 CPU 配额为 16 核；这一分钟 L2 的平均有效 CPU 为 **8.87 核**，scope 累计内存峰值 **8.54 GiB**。账户 `memory.high=120 GiB`、`memory.max=128 GiB`。三次采样的 `high/max/oom/oom_kill` 均为 0，已有 `sock_throttled` 累计值未增长。两天计时门槛中，极端日的历史峰值为 **17.03 GiB**。这些是 L2 单独运行的观察，不能据此声称始终有固定数量的空闲核心，也没有测出米筐并发时的峰值内存或磁盘竞争。[本轮资源与推算证据](2026-10-09-grouped-calibration-pipeline-concurrency-evidence/observations.json)、[既有计时门槛](2026-10-09-grouped-calibration-601d-timing-evidence/timing_gate.json)

同版本两日米筐试算的初始化为 **34.11 秒**，单日分别为 **11.48 秒**和 **9.73 秒**，平均 **10.60 秒**。当前 L2 近期日耗时约 20–25 秒，因此一个持续取数进程在无明显竞争时有望追上 L2，之后等待新日期即可。两日共 10 份原始与规范化 Parquet 为 13,063,198 字节；这只能说明保存文件规模，不能作为实际网络流量或许可证配额证据。单日米筐墙钟包含 API、规范化、写入与哈希，不能全部解释为网络等待。[米筐两日回执](2026-10-09-grouped-calibration-601d-timing-evidence/rq_fetch_manifest.json)、[本轮观察](2026-10-09-grouped-calibration-pipeline-concurrency-evidence/observations.json)

米筐当前未占用 `heavy_task`，可以研究将它作为受监控的单一取数进程与 L2 重叠。正式面板和分析继续遵守重型任务互斥。不能给两个重型 guard 都申请 100G 后仅改锁名：账户内存上限仍是 128 GiB，CPU 仍共用 16 核。并发取数应观察实际资源，再决定是否限速；一次成功请求不等于组合资源已验收。

### 8.2 全期理想收益约 107 分钟，尚未经过同时运行验证

沿用已保存的同版本外推，L2 约 **5.27 小时**，初始化一次的米筐约 **1.78 小时**，分析约 **4.77 小时**。三个阶段串行合计约 **11.82 小时**；理想重叠后约 **10.04 小时**，差约 **106.77 分钟（15.05%）**。此表没有单列面板、最终验收与交付耗时，也不是 guard 的授权时间上限。[外推原始依据](2026-10-09-grouped-calibration-601d-timing-evidence/timing-review.json)、[本轮计算公式与数值](2026-10-09-grouped-calibration-pipeline-concurrency-evidence/observations.json)

| 执行安排 | L2 与米筐耗时 | 后续完整分析 | 三阶段理想合计 |
|---|---:|---:|---:|
| 全量串行 | 5.27 + 1.78 小时 | 4.77 小时 | 11.82 小时 |
| 两阶段重叠 | max(5.27, 1.78) 小时 | 4.77 小时 | 10.04 小时 |

这是从全期起点比较的理想值。当前已有完成日期，可先消费积压；现在切换是否能获得接近这一收益，还取决于剩余 L2 时间、实现及交接时间、组合运行后的速度。日期流水还会留下末日请求和轮询尾部，CPU、S3FS 或网络竞争也可能使 L2 变慢。

若把剩余 L2、米筐、面板和分析的独立耗时分别记为 `L`、`R`、`P`、`A`，当前串行耗时约为 `L + R + P + A`。在输入立即可用、并发无资源竞争且忽略交接开销的理想情况下，前两阶段完全并行可接近 `max(L, R) + P + A`，可重叠的时间最多约为 `min(L, R)`。这只是理想估算，不能直接作为本次完工承诺。

追随日期回执时更准确的模型是：第 i 个日期的 L2 就绪时刻为 `p_i`、米筐耗时为 `r_i`，单一取数进程完成时刻满足 `F_i = max(p_i, F_(i−1)) + r_i`。已经完成的 L2 日期形成可立即消费的积压；随后是否追得上，要看米筐单日速度、L2 单日速度和并发资源竞争。取数在末日通常仍有一个尾部；全期面板、完整分析、最终验收和回传耗时仍需另计。

实施前应保存小段同时运行的证据：L2 各日墙钟与 CPU、米筐 API 分项和初始化耗时、并发时账户内存与 S3FS 读写情况、重复请求与原始数据覆盖，以及串行/并发读取相同日期的日期与科学字段一致性。没有这组测量，不能承诺省去整个米筐阶段，更不能把既有串行外推直接改成确定的新完工时间。

### 8.3 米筐自身还能怎样优化

本次四个接口 `get_factor_exposure`、`get_descriptor_exposure`、`get_specific_risk`、`get_stock_beta` 均接受证券列表与起止日期；区间批量取数有官方接口依据。其参数不包含本项目的 L2 核中心。后一项是结合接口签名与当前调用代码得到的依赖判断。[米筐风险因子官方文档](https://www.ricequant.com/doc/rqdata/python/risk-factors-mod)

当前 601 日、每天四 API，合计 **2,404 次业务调用**。若准确股票池已经冻结，可研究按目标日期所属月分批取区间、再逐日按准确池筛选：2024-01 至 2026-06 共 30 个目标月份，每批起止映射至 t−1，首批须覆盖 2023-12-29，名义请求数约 **120 次**。证券分块、失败重试会增加调用数。请求次数减少不保证墙钟按相同比例降低；区间会增大单次响应，而且当前规范化器严格接受单一 t−1，需增加逐日拆分、日期与覆盖验收。直接把全部股票与 601 日塞入四个大请求，缺少内存和响应上限证据，不宜作为本轮首选。

优先重叠 L2 和单一米筐进程，再考虑区间批量。现有单进程已可能快于 L2；本轮没有验证客户端线程安全、同账户并发连接或服务端请求速率限制，不建议先扩大为四个或十六个米筐进程。初始化一次与账户流量检查分别有 `rqdatac.init()` 和 `rqdatac.user.get_quota()` 的官方说明；本轮没有重新登录或查询账户配额，不能推断当前额度足够或不限额。[米筐使用说明](https://www.ricequant.com/doc/rqdata/python/manual)

## 9. 实施时必须保住的验收条件

- 不修改当前 L2 的业务 revision、冻结科学配置、worker 与 guard 内存上限；运行依赖尚在时保持原服务器检出。新的本地接续逻辑和业务代码版本分别记录。
- 每个日期只有一个米筐写入者；完成回执绑定目标日期、t−1、准确代码集合、四个 API 参数和文件哈希。失败只留下未完成状态，不能被后续面板当作完整输入。
- 完整 601 日 manifest 按冻结清单排序，日期不重复、不缺失；日期、四 API、t−1、原始与规范化文件哈希全部核验。
- 面板保留全部 L2 股票日，米筐缺失单独报告；不依缺失删样本，不把原始描述子中的禁用收益字段带进面板。
- 分析继续使用完整同版本 601 日面板；全池股票折、全期股票等权、留一删除、季度留一和全期边界均按原实现执行。
- 所有生产者和消费者结束后才验收、封存；不让取数进程在封存之后继续写 `RUN_ROOT`。

这些条件延续现行全期控制器对 L2、米筐和面板的核验，以及原计划的全期分析与封存要求。[控制器第 206–242 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/continue_grouped_calibration_precheck.py:206>)、[第 288–334 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/continue_grouped_calibration_precheck.py:288>)、[计划第 331–337 行](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/PLAN/2026-10-08-grouped-calibration-bucket-precheck.md:331>)

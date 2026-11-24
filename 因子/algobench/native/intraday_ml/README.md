# C1 日内模型训练与月度评估

## 实现依据

| 现有实现 | 本入口的用途 |
| --- | --- |
| `native/adaboost_presort.cpp` 的 `algobench_fit_adaboost_tree`、`algobench_predict_adaboost_tree` | 直接链接原有浅树拟合和预测。每次月度拟合稳定预排序一次，各轮共享。保留双精度阈值训练和单精度阈值预测。 |
| `adaboost_native.py`、`adaboost_cuda.py` 的 `fit`、`predict_checkpoint` | 以现役 native CPU 浅树后端为参考，迁移 NumPy RandomState 加权有放回抽样、线性损失、终止规则和加权中位数。 |
| `open5m_330_data.py` 的 `build_feature_plan`、`join_day_panel`、`robust_scale`、`history_sample_weights` | 用有序列合同直接对接规范化面板。330 列原始路径重现同股日连接、同日稳健缩放及历史权重。 |
| `open5m_330_contract.py` 的 `monthly_test_refit_schedule`、`open5m_330_runtime.py` 的 `load_day_block`、`assemble_training_block`、`run_test_month_refit` | 保留候选集合、当月冻结、方向筛选和完整历史或固定窗口。仅将截止前已可用的标签送入拟合。 |
| `open5m_330_ranking.py` 的 `relevance_levels`、`build_dataset`、`fit_candidate` 和 `open5m_330_evaluation.py` 的日度指标 | 使用官方 C API 的连续日查询组、尾部 gain、按指定轮数拟合、原始分数预测。评估沿用同分扩展、不补位、原始选中席位分母和双边重合净额。 |
| `development.py` 的 `fit_data`、`_daily_prediction_values` 和 `random_forest_canary.py` 的冻结输入、逐日指标、计时边界 | 复用输入与模型矩阵分离、逐日核对的工作方式。330 研究与去 RF 生命周期属于不同合同，后者显式排除了 AdaBoost 和 RF，其审批与发布状态机由原入口管理。 |

同一进程一次读入选定样本，按日保存模型矩阵。每月只复制本次获准训练的矩阵，一次训练一个模型。AdaBoost 各轮有权重依赖，浅树排序可在线程预算内按特征独立进行，之后各轮共用排序。LightGBM 的线程数由调用方指定。当前交付验证边界为有界本地样本。

## 输入与时间边界

- 列合同是有序 CSV，表头为 `source,source_column,model_column`。330 列可使用已合并的单源 `panel`，也可按 258 / 24 / 24 / 24 的合同输入四源。老因子源接受已经去除 30 列的版本，或带完整排除项的 288 列版本。四源按 `trade_date,stock_code` 一对一取交集，保留模型列序。
- 340 列合同从沪市正式产出 manifest 的 `features[].model_column` 取得。344 列合同从深圳研究输入文件的 `columns` 或同版本正式 manifest 取得。CSV 使用列合同中的确切名称与顺序。两者接收已按相应市场规则处理的面板，因子和标签股日键必须完全一致。合成回归覆盖两种列宽的读取、拟合与键验证，实际市场面板仍需单独验证。
- 因子 CSV 以 `trade_date,stock_code,available_at` 开头，后接该来源的因子列。标签 CSV 表头为 `trade_date,stock_code,common_universe,entry_trade_present,no_long,no_short,label_valid,raw_return,label_available_at`。股号按字符串保留，布尔用 `0/1`，缺失数值用空字段或 `NaN`。文件采用 UTF-8 无引号字段，时间统一为北京时间 `YYYY-MM-DDTHH:MM:SS`。
- 每只股票使用其开盘 09:35 时可用的特征。晚到或无可用时间的来源行按缺失处理。330 原始面板在当日候选集合上做稳健标准化，接近常量的有效值归零。LightGBM 保持缺失值，AdaBoost 将缺失特征填零后以 float32 输入浅树。
- 月度重拟合截至当月第一天零点之前。学习只接纳此前可用且通过有效性检查的标签。历史年龄按输入中有候选的交易日计算，面板应连续覆盖所需训练交易日。`--evaluate-asof` 决定评估可见标签，仍有标签未到的预测日保留分数并标记 `pit_pending`。排名样本由 `common_universe` 决定。

## 执行示例

```bash
intraday_ml --backend ada --width 330 --contract columns.csv \
  --source panel=features.csv --labels labels.csv \
  --from 2024-02-01 --through 2024-03-04 --evaluate-asof 2024-03-04T18:00:00 \
  --rounds 8 --threads 1 --half-life 8 --date-weight-alpha 0.5 \
  --ada-depth 2 --ada-learning-rate 0.2 --ada-seed 42 --output run-ada
```

- `--target robust|percentile|relevance` 对应稳健标准化收益、日内收益百分位和 LambdaRank 100 档标签。`--side short` 供空头 LambdaRank 使用。`--history-days` 选择滚动交易日数，默认扩展历史。`--half-life` 默认 0，表示不衰减。`--transform prepared` 可直接接收已按冻结合同转换的面板。
- LightGBM 使用 `--backend lightgbm --lightgbm-library /绝对路径/lib_lightgbm.so`。候选参数与种子通过重复的 `--param key=value` 从冻结候选传入。CPU 确定性、查询组和自动停止约束由程序设置。模型数不足请求轮数时报告失败，训练成功后写模型并回读，以回读模型生成分数。
- AdaBoost 默认每 10 轮保存原子检查点，终止时再保存一次。`--ada-max-new-rounds 3` 可有界执行并以状态码 `75` 暂停。使用同一组训练参数和输出目录加 `--resume` 继续，移除该选项可一次训练完剩余轮次。恢复校验训练矩阵、目标、权重、拟合参数和检查点完整性，恢复内容包含抽样随机状态、树和样本权重。检查点用于同平台继跑。
- 每次运行使用专属本地文件系统输出目录。月度模型为 `YYYY-MM.ada` 或 `YYYY-MM.lgbm`，股日分数为 `predictions.csv`，完成凭据为最后写入的 `audit.json`。同一输出目录的写入由文件锁串行化。审计包含月度训练截止、有效行数、延迟标签数、逐日 IC、RankIC、NDCG、三类组合收益及席位计数。

## 构建与回归

Linux 服务器可使用已登记的 LightGBM 4.6.0 库与相同版本头文件。在获准的本地构建目录执行下列命令。引擎采用规范化 CSV 合同，Arrow 和 Parquet 包只在上游 Parquet 转换工具使用时另行检查。

```bash
set -euo pipefail
src='因子/algobench/native/intraday_ml'
build="$PWD/.local-build/c1-linux"
: "${LGBM_INCLUDE:?指向包含 LightGBM/c_api.h 的 include 目录}"
: "${LGBM_SO:?指向已登记的 lib_lightgbm.so}"
mkdir -p "$build/tmp" "$build/empty-path"
export TMPDIR="$build/tmp"
cmake -S "$src" -B "$build" -DCMAKE_BUILD_TYPE=Release \
  -DC1_LIGHTGBM_INCLUDE_DIR="$LGBM_INCLUDE" -DC1_LIGHTGBM_LIBRARY="$LGBM_SO"
cmake --build "$build" --parallel 2
dependencies=$(ldd "$build/intraday_ml" "$LGBM_SO")
printf '%s\n' "$dependencies"
if grep -Ei 'libpython|not found' <<<"$dependencies"; then exit 1; fi
ctest_bin=$(command -v ctest)
PATH="$build/empty-path" "$ctest_bin" --test-dir "$build" -V --output-on-failure
```

如上游提供 Arrow C++，可用 `pkg-config --modversion arrow parquet` 检查其版本。C1 的构建无须安装 Arrow 和 Python。LightGBM 头文件用于在编译期间检查动态加载签名，CMake 可省略 `C1_LIGHTGBM_INCLUDE_DIR`。省略 `C1_LIGHTGBM_LIBRARY` 时 CTest 只跑 AdaBoost 与面板测试。官方 ABI 以 [LightGBM 4.6.0 C API](https://lightgbm.readthedocs.io/en/v4.6.0/C-API.html) 为准。

Windows 已在 Visual Studio 2019 x64 Release 下以官方 4.6.0 头文件和 DLL 实测。使用该安装的 `cmake.exe`、`ctest.exe` 和 `dumpbin.exe` 绝对路径运行即可。构建和临时文件统一放在 worktree 的 `.local-build/`。

```powershell
New-Item -ItemType Directory -Force .local-build/tmp,.local-build/empty-path | Out-Null
$env:TEMP = $env:TMP = (Resolve-Path .local-build/tmp).Path
cmake -S '因子/algobench/native/intraday_ml' -B .local-build/build -G 'Visual Studio 16 2019' -A x64 `
  "-DC1_LIGHTGBM_INCLUDE_DIR=$C1_LGBM_INCLUDE" "-DC1_LIGHTGBM_LIBRARY=$C1_LGBM_DLL"
cmake --build .local-build/build --config Release --parallel 2
dumpbin /DEPENDENTS .local-build/build/Release/intraday_ml.exe
dumpbin /DEPENDENTS $C1_LGBM_DLL
$ctest = (Get-Command ctest.exe).Source
$env:PATH = (Resolve-Path .local-build/empty-path).Path
& $ctest --test-dir .local-build/build -C Release -V --output-on-failure
```

## 冻结对照

冻结 Python 参考为研究库 `f9a2335dadce1fccc28468ba7ad60ab28b92233a` 中的 330 列合同、装配、LightGBM 和指标函数，及 `NativePresortedAdaBoostRegressor`。参考与运行时分别执行。生成器使用 6 个交易日、32 个合成证券、4 个因子来源、一个晚到因子行及一个跨月晚到标签。两次重拟合后共 124 个预测股日，三个后端各自的预测和每日指标在 `reference_predictions.csv` 和 `reference_metrics.csv`。

Python 参考使用 `build_feature_plan`、`join_day_panel` 和 `standardize_day_features`，按 `monthly_test_refit_schedule` 和每月标签可用性筛选后调用 `assemble_training_block`。LightGBM 调用冻结的 `build_dataset`、`fit_candidate`，AdaBoost 通过 `c1_ada_oracle` 构建目标对应的原有浅树动态库运行。日度收益组、RankIC 和 NDCG 均由冻结评估函数生成，IC 使用 NumPy Pearson 相关。参数以 `selftest.cmake` 为准。

Windows 无 Python `PATH` 回归中，每个后端的 124 条预测均逐值一致。逐日 IC、RankIC、NDCG 和组合收益的最大绝对误差为 `4.44e-16`，席位、同分计数和重合净额完全一致。AdaBoost 第 3 轮暂停后继续训练，预测文件与最终检查点逐字节等同于连续训练，损坏及训练身份变化均能拒绝恢复。程序和 4.6.0 原生 DLL 的 `dumpbin /DEPENDENTS` 输出均无 Python DLL。

两次完整有界样本 CTest 分别用时 1.14 和 1.05 秒。AdaBoost、LightGBM 回归和空头排序三条入口从读 CSV 至生成审计内容的单次墙钟分别为 0.025、0.067、0.094 秒。冻结 Python 对照在同一进程中累计耗时 0.670 秒，含一次共享 CSV 读取与装配、三模型训练及对照表生成。两种计时口径用于记录当前验收规模。生产全池性能、公司 Linux 实机和业务生命周期接入分别留待对应验收。

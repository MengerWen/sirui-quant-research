# 同折预测到连续账户

## 函数级复用评核

| 入口 | 用途和边界 |
| --- | --- |
| model.comparison.compare_fold、align_frozen | 直接消费同折预测和分层审计，复用全键冻结匹配。test_model 覆盖成熟日清洗。早盘简键分数只诊断。 |
| factor.features、screen、project | 消费前两者产物，用 project 对同方向同决策槽投影。test_frozen_projection_to_settlement 验证残差，未提供残差转 bp 的交易系数。选单回调分别接收 T 和单个残差。 |
| capacity.compare | 各账户各批独立核成分、整手、库存和含费预算。按分向上取整只用于冻结上限。measure_depth 的共享范围限同批开仓，不能视为撮合回报。 |
| ledger.account.begin、finish，ledger.events.validate、submit、execution、confirm | 直接复用前后估值、真实冻结、成交和回报处理。settle_day 预排固定股数，不能按前序回报动态生成平仓与下一批申请。按其顺序推进队列，以同订单 settle_day 复验。test_budget_reservation_before_partial_fill_and_ack 覆盖解冻时点。 |
| ledger.run.digest、publish | 复用日末原子发布与回读。paired 只有两臂，扩为同一原子文件内全部账户和持仓来源。 |

仅作本机工程验收。Python 单线程编排，内存随单折模型面板与当日申请增长，逐批核对持仓，热点和全期容量待同参实测。合成回执与断点在本目录 outputs 内供主控复核，预计小于 50 MiB，签收后由主控按工作树规约处理。真实持仓及逐股断点须保留在公司内。

## 接入

1. 对每个 87/30/22 日历窗口调用 `prepare_fold(days, fold, predictions, audits, verified=proof, projection=p)`。predictions 和 audits 取同一次 `model.comparison.compare_fold` 的返回值。目标默认 absolute_bp，relative_bp 另开目录。折号保留整数 0，传给容量和账簿时编码为字符串。B/D 用 align_frozen 的逐事件 verified 表，旧简键只传 legacy。缺少实收或成熟证据的旧分数留在审计，不能进入选单。
2. F 每次只加入一个来源。传 `Projection(panel, rows, name, source_sha256, mature_max, tree_target)`。panel 是 factor.features 结果，model_id 为 F，方向 1 买、−1 卖，板块 main、star、chinext。rows 来自 factor.screen，须使用相同 T 目标的内层折外历史，附已用标签最晚成熟日与原件摘要。按同折事件复原 B0、D4b、T 和最晚时钟，inner_pass 未通过或基座缺失时 F 不交易。残差与 T 分数分列，交易规则由上游冻结。
3. `paired(seed, calendar, load_day, select, root=..., revision=..., source_hashes=..., index="CSI2000")` 的 calendar 是完整折外交易日表。所有日期在首次调用 load_day 前校验。调用方只读获准单日分区，核对实收独立性、状态、换码、权重和覆盖。revision 绑定代码与选单规则，每日 SHA256 绑定预测、证据、行情、调仓、执行与费率配置。每组底仓与实验使用独立单写目录。seed 为 ledger.account.Seed。
4. load_day 返回 `Session(day, signals, quotes, releases, new_executor, flatten, base)`。day 为 ledger.account.Day，signals 取 prepare_fold 返回的当日列表，无事件传空。quotes 按日内纳秒、(交易所, 六位代码) 两层索引，Quote 的价格为分，须覆盖当时持仓。releases 为 capacity.Release 元组。flatten 为计划平仓时刻，按已确认余额回补，base 为统一的账簿调仓意图。场内时钟使用北京时间日内纳秒。
5. select 是无状态函数，只接收同一臂同一时刻可用的全市场 Signal 元组，按优先级返回 (原 Signal, 正整数申请股数) 序列。未选和容量拒绝的申请均留痕。new_executor() 为每账户每日新建独立执行器，接收已冻结的 ledger.events.Intent 并返回该单终态 Report 或 None。执行器负责首个有效实收十档、逐档消耗和队列凭证。共享盘口只在账户内扣减。无回报不补成交。价格为元，费用只由账簿按成交金额计提。
6. 返回逐日 metrics、覆盖数、固定本金 vs_C、vs_D、F_minus_T（bp）。自首个信号缺证日起相关差额置空，单臂路径仍供诊断。common_model_events 统计五个非因子模型均有证据的事件，common_events 另要求 F。日文件按账户保存 intents、batches、orders、state，按链和摘要验签重入。保留完整原始输入清单供日文件追溯。

## 本机复现

在仓库根目录使用已缓存的 Windows Python 3.14 依赖。输出目录使用新名称，第二次以相同路径运行入口会校验日文件。示例只使用合成订单、模拟盘口和固定申请量，不估计历史策略表现。

```powershell
$py='D:/DevEnv/Miniconda3/python.exe'
$j='research/t0_index_alpha/join'
$o="$PWD/$j/outputs"
$v="$o/$([guid]::NewGuid())"
$env:PYTHONPATH=".;因子/algobench/src;scripts;$o/locked"
$env:PYTHONDONTWRITEBYTECODE='1'
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD='1'
$env:OMP_NUM_THREADS=$env:OPENBLAS_NUM_THREADS=$env:MKL_NUM_THREADS=$env:NUMEXPR_NUM_THREADS=$env:NUMBA_NUM_THREADS='1'
if (!(Test-Path -LiteralPath "$o/locked/pytest")) {
  uv pip install --offline --python $py --target "$o/locked" lightgbm==4.7.0 numpy==2.4.6 pandas==2.3.3 pyarrow==25.0.0 scipy==1.18.0 threadpoolctl==3.6.0 psutil==7.2.2 pytest==9.1.1 scikit-learn==1.9.0 joblib==1.6.0 cloudpickle==3.1.3 PyYAML==6.0.5
}
& $py -B -X utf8 scripts/run_windows_pytest.py --log "$v/test.log" --timeout 180 -- research/t0_index_alpha -p no:cacheprovider -q --tb=short --basetemp "$v/tmp"
& $py -B -X utf8 -m research.t0_index_alpha.join --root "$v/probe"
```

`probe/receipt.json` 含整组代码摘要、日文件哈希、覆盖、配对差额、T 账簿分项和最大守恒误差。合成回放仅用于校验接口。接真实执行器时需另核首档选择、状态覆盖与逐笔实收来源。单日内同股同方向活跃腿重叠时按账簿拒单，原有开仓保留。

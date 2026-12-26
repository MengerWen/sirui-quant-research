# 沪深 T0 分源增量

## 函数复用与边界

| 入口 | 证据与决定 |
| --- | --- |
| t0_eval_fixture.execution.dev | 沿用开发日边界，分区读入前核对日期及行组统计。 |
| t0_track_b.snap_v3_runner._eval_etf_ret_bp | test_snap_v3.py 覆盖缓存，沿用按可用时刻向后查找的收益核。另核两端实收、事件顺序、日内时段与上一交易日行业映射。十档股数恢复需要三个时点和双侧量，另算回补比例。 |
| t0_eval_fixture.factor_factory.fit_ridge_orthogonal_projector、_daily_hac_stats_ex_ante、benjamini_hochberg_fdr | test_track_c_xshe.py 覆盖跨折未成熟拦截。按市场、板块、方向与决策槽隔离。admit_orthogonal_factors_ex_ante 在同段拟合与打分，本入口分开拟合段和内层折外段。 |
| factor_factory.FactorScreenLedger、eval_kernel.TrialLedger | 前者按峰值期限累计，后者按单市场策略累计。12 月 25 日五模块报告中因子累计 471，主矩阵另计 20。本入口分账继承，以完整尝试身份去重，复用 wave2_c_bridge_exporter._write_json_atomic 发布无证券标识回执。 |
| t0_modular.m4_unified_ledger.LedgerRunResult | 消费独立结算结果，按不含模型的事件键配对，计入未成与挤出。整户差含跨日和对冲，交易贡献不替代整户净值。 |

本机低频探针由 Python 组织 NumPy 批量查找和线性代数，单进程单原生线程。日内查找按源排序，折内面板常驻，内存随样本行数增长。未做服务器速度、容量或原生迁移验收。合成单测和无证券标识回执仅供主控核验，短命检出内保留至签收，预算低于 50 MiB。

## 入口与数据契约

在仓库根目录设置 PYTHONPATH 包含仓库和 因子/algobench/src。Windows 本机合成测试示例使用新的运行目录。

```powershell
$py = 'D:/DevEnv/Miniconda3/envs/mg_anaconda3/python.exe'
$f = 'research/t0_index_alpha/factor'
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONPATH = "$PWD;$PWD/因子/algobench/src;D:/DevCache/tmp/sirui/factor-1221-deps"
$v = "$PWD/$f/.verify/$([guid]::NewGuid().ToString('N'))"
& $py -B scripts/run_windows_pytest.py --log "$v/test.log" --timeout 150 -- "$f/test_factor.py" -p no:cacheprovider -v --tb=short --basetemp "$v/tmp"
$src = "$v/tmp/test_day_entry_and_recovery0/source"
& $py -B -m research.t0_index_alpha.factor --root $src --out "$v/day" --machine synthetic --day 2024-07-01 --previous-day 2024-06-28 --step-ns 10000000000
```

- 单日目录为 root/YYYY-MM-DD，含 intents.parquet、book.parquet、etf.parquet，列名见 sources.COLUMNS。date 为 ISO 字符串。只读已签收的不可变单日平表。生产调用方按官方交易日历提供前一交易日、当天已知状态、当日确证的 ETF 映射和事前固定的锚点间隔。示例的 10 秒仅用于合成验算。
- features 对全意图按交易所和六位代码分别查找。side 取 1 或 -1。源端按事件序号归并相同可用时刻，提供独立实收证明 independent_r、覆盖证明 covered，以及已包含计算延迟的 feature_available_ns。各锚点采用该刻已可见的最后一条，事件年龄严格小于一步，禁止跨午休。缺证保留空值。
- recovery 用决策前两步、前一步、决策时的双侧十档总股数。每侧先算恢复量除以先前损失量，无损失计零，比例限于零至一，最后买侧减卖侧。sector_bp 为同期映射行业 ETF 的中价变化 bp，只用于特征。成交和方向标签另由统一执行模块提供。每个因子分列最大实收和可用时刻。
- 输出 out/YYYY-MM-DD 下的 factors.parquet 及 receipt.json。单写者以回执为完成标记，核对输入哈希、参数、源码与输出，保留证券级文件及物理路径在原机。未签收分区可以原参重算。
- screen(history, days, first_day) 消费折前 117 日全市场面板。调用方按 22 日步长切折。基座列 B0、D4b、T 为逐行内层折外分数，fit_through 为其最晚训练及标签成熟日，base_received_ns 和 base_available_ns 是三者各自时间的最大值。direction、cost、lock 为事后方向、实际双端成本和锁板二值标签。使用各自的 <列名>_maturity，省略时沿用保守的共同 maturity。未成熟标签置空。禁止用入场后的成交与否回筛事前意图。
- 前 87 日拟合带截距投影，后 30 日按日计算双残差秩相关，沿用每截面至少 10 对观测，少于 17 个有效日不筛选。按折内全部分层和三类目标一起做 HAC(5) 和 BH，内层标记采用 q≤0.05 且 |t|≥1.96。project(panel, rows, forecast_days, target) 按同折同槽应用系数，返回残差、可见时钟与标记。标记仅供内层诊断。战略采纳由整段开发期账户检验决定。
- compare(base, augmented, accounts) 输入 T、F 两份同键全意图和完整日历的整户 daily_total_net_bp 两列 T、F。requested、filled 为申请和实成股数。gross 为含实际冲击的人民币毛额，net 扣除 entry_fee 和 exit_fee 各一次。零申请和未成显式保留。返回新增、挤出、共同成交变化、整户差与其他账户损益。跨日估值和对冲等留在整户差中。
- record(path, lane, attempt, p=..., inherited_ids=...) 按 accounting.SPEC 中完整身份记账。main 不传 p，factor 传检验 p。历史复现传相应账本签收的 fingerprint 集合。历史只有计数时不能推定身份或重算历史 q，新增集合的 q 单列。合成测试使用独立临时账本。

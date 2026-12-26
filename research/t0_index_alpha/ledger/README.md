# 指数底仓逐股结算

## 函数复用评核

- 沿用 因子/algobench/native/w5_three_engine/sim.cpp 中 Account::old_trade、run 的整户共享老股、隔夜偏离和前后 NAV 恒等式。D5 调用的 trade 以时窗和金额估成交，不能给出逐单实收与回执。历史口径见 reports/2026-12/2026-12-21-t0-live.md，历史复现由基线入口负责。
- 直接调用 research/t0_relay_ledger/dynamic_t1_ledger.py 的 DynamicT1RelayLedger.submit_*、on_*_fill、on_*_ack、mark_stock_price、mark_futures_and_settle_variation、end_of_day_rollover、assert_exact_spot_mv_audit。原 tests/test_dynamic_t1_ledger.py 的 test_03、test_04 覆盖备款和接力。新入口分开触发这些事件，不调用预查后续行情的整段回放。apply_monthly_pit_base_rebalance 会立即改变可卖额，调仓改走同一笔委托、冻结和回报流程，回报后归入底仓。
- research/t0_wave4_joint_oof/continuous_sizing.py 的 legal_close_quantity 统一上限、科创与零股。沿用 test_wave4_continuous_engine.py 的 137 股例。contracts.write_checkpoint_manifest 的整批文件校验不保存开口股数，改用单日原子 JSON 和来源哈希。
- Python 低频订单适配层，单账户单线程串行，盘口逐笔计算由执行层承担。单日排序 O(n log n)，日末按持仓和未平腿核对。独立账户可并行，合计不超过 16 核。未做正式速度门或原生迁移验收。单日断点限内部研究，按账户独立目录保存，含持仓，禁止外传。运行前按日历估算全期大小并登记，主控签收后按波次规约复查。

## 入口和数据范围

在仓库根目录运行。工作树中的 outputs 由版本库忽略。Windows 工程探针采用本机已有 numpy 和 pyarrow 的 Python，加离线缓存中的锁定版 pytest。

```powershell
$py='D:/DevEnv/Miniconda3/envs/mg_anaconda3/python.exe'
$d='research/t0_index_alpha/ledger'
$o=Join-Path (Get-Location) "$d/outputs"
$id=Get-Date -Format yyyyMMdd-HHmmssfff
$env:PYTHONPATH=".;因子/algobench/src;scripts;$o/deps"
$env:PYTHONDONTWRITEBYTECODE='1'
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD='1'
if (!(Test-Path -LiteralPath "$o/deps/pytest")) { uv pip install --offline --python $py --target "$o/deps" pytest==9.1.1 }
& $py -X utf8 -m research.t0_index_alpha.ledger
& $py -X utf8 scripts/run_windows_pytest.py --log "$o/$id.log" --timeout 120 -- "$d/tests" -q -p no:cacheprovider --tb=short --basetemp "$o/tmp-$id"
```

- account.initial(Seed) 接受首日已除权的真实老股整数、前收价、自由现金和期指头寸。units 是已乘合约乘数的有符号敞口。首日保证金、变动保证金、现货和自由现金合计一亿元。Day 传开盘前已知上下限、除权参数、开盘净外流入与日末现货和期指结算价、期指费用。现有入口维持期指数量，调仓目标和次日风险回补申请由上游产生。
- events.settle_day(state, day, intents, execute, enabled=True) 返回下一日状态、指标、全申请审计。Intent 用实际买卖方向、六位代码、XSHG 或 XSHE、日内北京纳秒。开平同 leg_id，同日 order_id 和规格七元组各自唯一。kind 顺序为 repair、close、base、open。回补须提交当日合法股数，余股继续挂账。旧账簿同股同方向只允许一条活跃腿。
- execute 仅接收通过预算的申请。每子单一份终态 Report，含实际成交股数、成交均价、交易事件、实收、成交和回执时刻。执行层负责首个合规十档、队列证据、分配共享深度及跨时点拆单。零成交给有时间的零量报告。缺报告返回 None，按未成交保留到收市，审计保留空报告。成交价已含冲击，D_plus、D_minus 只报未平股数相对调整开仓价的板价毛损压力。
- run.paired(seed, calendar, load_day, root=..., revision=..., source_hashes=...) 从完整开发日历按日取数，含无申请日。load_day(date) 必须在读取端限单日，返回 Day、意图和执行器工厂。独立构建关 T 和开 T 执行器，分别递推。传实际代码版本和逐日覆盖行情、意图、执行配置的源哈希。目录限单写者，按日原子发布并校验前链、哈希，重入跳过已签收分区。每组开关独立目录，返回日表 C、X 和固定本金 increment_bp。

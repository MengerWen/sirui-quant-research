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

- account.initial(Seed) 接受首日已除权的真实老股整数、前收价、自由现金和期指头寸。units 是已乘合约乘数的有符号敞口。首日保证金、变动保证金、现货和自由现金合计一亿元。Day 传开盘前已知上下限、除权参数、开盘净外流入与日末现货和期指结算价、期指费用。未传 Day.im 时维持固定期指数量，调仓目标和次日风险回补申请由上游产生。
- events.settle_day(state, day, intents, execute, enabled=True) 返回下一日状态、指标、全申请审计。Intent 用实际买卖方向、六位代码、XSHG 或 XSHE、日内北京纳秒。开平同 leg_id，同日 order_id 和规格七元组各自唯一。kind 顺序为 repair、close、base、open。回补须提交当日合法股数，余股继续挂账。旧账簿同股同方向只允许一条活跃腿。
- execute 仅接收通过预算的申请。每子单一份终态 Report，含实际成交股数、成交均价、交易事件、实收、成交和回执时刻。执行层负责首个合规十档、队列证据、分配共享深度及跨时点拆单。零成交给有时间的零量报告。缺报告返回 None，按未成交保留到收市，审计保留空报告。成交价已含冲击，D_plus、D_minus 只报未平股数相对调整开仓价的板价毛损压力。
- run.paired(seed, calendar, load_day, root=..., revision=..., source_hashes=...) 从完整开发日历按日取数，含无申请日。load_day(date) 必须在读取端限单日，返回 Day、意图和执行器工厂。独立构建关 T 和开 T 执行器，分别递推。传实际代码版本和逐日覆盖行情、意图、执行配置的源哈希。目录限单写者，按日原子发布并校验前链、哈希，重入跳过已签收分区。每组开关独立目录，返回日表 C、X 和固定本金 increment_bp。

## IM 逐日结算复用评核

- 沿用 305adb265 的 w5_three_engine/sim.cpp 中 Account::settle_futures 的剩余现金替代、整手约束、双边费用、换月重合名义金额与中证 1000 方向分解。sz_native/prepare_sz.py 的 futures_data 按合约到期表选近月，n1_prepare.py 的 im_data 取该合约前结算价。原输入跨期且 W5 按当日结算后现金反推手数，本入口只用决策时已确认现金和前结算价定手数。
- 直接调用 research/t0_eval_fixture/dev_catalog.py 的 DevSealedCatalog.read_sealed_slice，复用其路径、SHA、元数据和实值门禁。stages234._load_futures_signals_and_daily 的前持仓量排序只作诊断，选约池严格取前一交易日。旧 data_loader.load_dominant_futures_and_intraday 支持重建切片，本入口只认已封存清单。
- DynamicT1RelayLedger.mark_futures_and_settle_variation 负责原固定头寸路径。其 test_05 覆盖逆向盯市追保。换月涉及当天不同持仓、逐腿成交价和释放旧保证金，新增日终净额核算，复用原持仓、保证金和权益校验。沿用 run.paired 分户递推、publish 原子日结和内容校验。单线程对已封存小表一次建索引，按日处理，四日工程探针不评估收益。

### 四日命令

仅由主控在完成资源准入的 wangly 独立检出运行。下列参数使用 97% 恒值合成现货、3% 现金和一亿元账户。两臂均没有股票申请。日线仅验源、选约、盯市价覆盖和断点，禁止用本诊断评价策略。输出目录按版本独占。

```bash
rev=$(git rev-parse HEAD)
PYTHONPATH=".:因子/algobench/src:scripts" python -B -m research.t0_index_alpha.ledger.im_gate \
  --manifest /tmp/wangly-t0fp-stage01/dev_sealed_inputs/catalog_manifest.json \
  --dates 2024-09-30 2024-10-08 2024-10-09 2024-10-10 \
  --revision "$rev" --root "/tmp/t0ia-im-$rev"
```

只读已固定清单和切片 SHA 的 futures_daily。无本地切片即失败。聚合回执 im-receipt.json 可查前日键、合约覆盖、选约变化、结算价与收盘价差异、零成交及重入。按日断点含合约信息，仅在内网使用。本机测试用生成的合成 Parquet 和对应测试哈希穿透相同入口。

### 换月和配对

1. im_gate.panel(manifest, dates) 返回按日索引的 im.Session。分配端把逐日前日已发布的完整 last_trade 映射、schedule_asof 和当日中证 1000 收益率 csi1000_return 注入 Session，传给 Day.im，保留原 run.paired API。不得混用固定头寸的 futures_close 或 futures_fee。断点源哈希须覆盖日线、到期表、执行证据、指数和参数。
2. 14:57 用到账后的自由现金、原保证金及变动保证金定整数手。以昨日已列且最后交易日晚于今天的最近合约为目标。缺到期表时只按前日持仓量做诊断。乘数 200，保证金率 15%，单边费率 0.0000115，移仓重合金额另计 2 bp。预估资金按前结算价核对，当日结算后余额不足即停止该账户。
3. 各臂独立执行器可实现 im(plan)，按 plan.orders 返回带来源的 im.Fill 序列，delta 为带符号手数，每合约至多一份终态回报。只接受决策后至 15:00 前成交，平旧确认且至少 50ms 后才可开新。无证据返回空序列。实际成交、收盘持仓、盘后结算分列。缺成交只盯原仓，过期未平标记 expired_unrepaired，须补交割凭证才能继续。日线 close 不生成交易。
4. 日结将旧仓盯市和成交至结算的价差合计，对照期初期末名义金额及实际买卖额验算，重算保证金，余款隔日可用。沿用 W5 净基差等于期指净损益减期初名义敞口乘中证 1000 收益率。缺指数时净基差和 prev_nav_ex_basis_bp 留空。主比较仍用含基差的 daily_total_net_bp。

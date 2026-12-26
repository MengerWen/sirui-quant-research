# 同一时点的指数底仓与单边开仓容量

本模块是低频单批诊断。上游先冻结全市场预测与申请，再传入各指数各自的真实持仓快照。一次调用只比较同日同刻、同一模型的申请。跨时点需由连续账簿推进，不能累加独立快照充当每日可成交金额。

## 函数复用评核

| 入口 | 验证依据与决定 |
|---|---|
| `scripts/audit_csi2000_weight_recovery.py::weight_coverage` | 沿用逐日成分差集与总权重核验。其审计结果明确缺发布时间，需独立核发布、接收、生效和覆盖期。 |
| `research/t0_modular/run_modular_dev_experiments.py::_build_dynamic_weights_by_date` | `test_longitudinal_horizon_identity_and_dynamic_pit_weights` 覆盖分折。普通模板按只数分配，无法证明历史指数权重，改以完整批次为单位取值。 |
| `research/t0_relay_ledger/dynamic_t1_ledger.py::uncommitted_sellable_shares` | 直接消费该接口口径的可卖余额，已扣在途和买先退出预占，见 `test_06_t1_inventory_cap_csi2000_small_cap_real_sellable_limit_and_intraday_lock`。只扣本批新增占用。 |
| `research/t0_modular/m4_unified_ledger.py::_apply_board_lot` | 沿用科创板 200+1 和其他百股口径，用整数股数和分计算，限价单上限按 `docs/trading-rules.md`。 |
| `research/t0_exec_model/maker_exit_queue_replay.py::sweep_book_ladder_shares` | 深度不足整笔返回零，容量需要保留部分股数与同盘余量。这里只测限价内开仓深度，不代替执行引擎或结算。 |

[连续账户实证](../../../reports/2026-12/2026-12-21-t0-live.md#L201)记录了同窗冻结和路径分化。单核逐批执行，按申请序号排序，账户内串行扣减，内存只保留当前批及对照结果。未做全期测速。

## 输入和结果

- `known_weights(index, at, releases)` 选取生效时间最新的完整发布版本，同生效日时点按发布、接收时间排序。时点是交易日与北京时间日内纳秒。成分与十亿分之一整数权重须来自同一已核批次，逐股为正且总和恰好十亿。有效截止日需有当时可知的覆盖依据。缺批或过期保留全部申请，指数容量为零，跟踪偏离为空。矛盾证据抛错。
- `compare(at, intents, accounts, releases, marks, buy_ppm=…, sell_ppm=…)` 按冻结序号和唯一键分配。上游负责在读取前限定开发期、核验原件哈希与覆盖、交易状态和申报价有效性。本模块只接收内存对象，校验哈希格式和时间顺序。证券键用交易所及六位代码，估值用当日每股价格（分）及实收纳秒。账户由账簿提供同刻净值、真实持仓、扣除预占后的老股和已释放现金。目标金额按权重向下取分，仅供比较。
- `tracking` 给出持股及剩余净资产相对满仓指数、目标现货比例的权重差绝对值之和的一半，单位 bp。时间序列收益跟踪误差需另接连续账户。
- `measure_depth(frozen, books)` 输入单批冻结结果及对手侧各档（分、股）。取到达至其后 3 秒内首个事件晚于决策的新鲜实收快照，收盘或午休即停。有效空侧、停牌或状态未知均按零。每个账户独立消耗同股同侧余量。
- `rows` 按股记录申请、证据合格、成分、整手老股、含费资金、可扫深度。后两层分别记录冻结额与按扫到股数测算的费用和备款，费用按单向上取分。`totals_fen` 和 `loss_fen` 按同一事前估值对账。`sweep_fen` 是逐档价格对应的单边毛额。结果只说明指定优先级和限价下的开仓容量，不能证明双边成交或净收益。

## 本机复现

从仓库根目录执行。使用独立输出目录，重复执行会核对相同回执。测试环境需 pytest 与 psutil。

```powershell
$task = "D:/DevCache/tmp/sirui/t0ia-capacity-$([guid]::NewGuid())"
$env:PYTHONPATH = (Get-Location).Path
python -B -m research.t0_index_alpha.capacity --output $task
uv run --no-project --with pytest==9.2.0 --with psutil==7.2.2 python -B -c "import sys,os,subprocess;os.environ['PYTHONPATH']=os.pathsep.join(sys.path);sys.exit(subprocess.call([sys._base_executable,*sys.argv[1:]]))" scripts/run_windows_pytest.py --log "$task/test.log" --timeout 300 -- research/t0_index_alpha/capacity -p no:cacheprovider -q --tb=short --basetemp "$task/work"
```

# 修复与底仓净申报

| 入口 | 复用决定和证据 |
| --- | --- |
| capacity.stream.adapt、capacity._lot | test_stream 验证已结清现货目标、停牌、整手与单笔上限。只取已核目标 target_shares，不从单笔 delta 反推目标。未平账户不转换成 Carry |
| ledger.continuous.Continuous.run_day、events.SettlementQueue | test_continuous 验证开盘可卖、未平腿、备款、逐笔确认及日末签收。沿用唯一账簿与日末断点，不额外发布账户 |
| join.session.AccountDay.send、join.prints.fill | 前者按传入数量送单且自己创建队列，不能接管已有日队列。后者直接生成合成逐笔确认，费用按买 0.9、卖 5.9 bp |
| join.obligations.TargetOrders | 在 drive 内接管同一个队列，仅增加底仓净缺口限制。每次底仓申请扫描未平腿和在途底仓单，单账户串行，内存按当日未终结订单有界。用合成逐笔、撤余及断点验证，不能据此外推全期速度 |

在当日第一笔申请前传入队列与冻结的 (交易所, 代码) 到目标股数的映射。全部送单、时钟推进和盘中停牌经过同一个实例。传入的 base 意图包含方向及本笔申请上限，返回实际送出量与拒因。缺目标不得推定为清仓。仍由上游绑定目标、行情和执行源到 run_day 的 source_sha256，并按修复、平仓、调仓、开仓顺序调用。

净缺口等于目标减确认持股，减卖先未回补，加买先未卖出，再减在途底仓净买入。未平腿在修复回报确认之前保留全量，撤余也不解除义务。在途修复包含在未平腿中。停牌、资金、备款、时钟和交易所限制由原队列最终裁决。

## 本机复验

在仓库根目录使用项目 Python 3.14 依赖。两个提交必须已在本机。测试将 ledger@7127e1d0f、capacity@55b8ce273 的 Python 源码从 Git 对象导出至本次测试目录，在独立解释器中核验实际加载位置。只构造合成开盘、权重、持仓和回报，冻结目标用于校验数量，未接入实际目标发布或真实撮合。

```powershell
$py = 'D:/DevEnv/Miniconda3/python.exe'
$j = 'research/t0_index_alpha/join'
$v = "$PWD/$j/outputs/w13-$(Get-Date -Format yyyyMMdd-HHmmssfff)"
$env:PYTHONPATH = ".;因子/algobench/src;scripts;$PWD/$j/outputs/locked;$env:PYTHONPATH"
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:OMP_NUM_THREADS = $env:OPENBLAS_NUM_THREADS = $env:MKL_NUM_THREADS = '1'
$env:NUMEXPR_NUM_THREADS = $env:NUMBA_NUM_THREADS = '1'
& $py -B -X utf8 scripts/run_windows_pytest.py --log "$v/test.log" --timeout 180 -- "$j/obligations/test_pinned.py" -p no:cacheprovider -q --tb=short --basetemp "$v/tmp"
if ($LASTEXITCODE) { throw 'synthetic check failed' }
Get-Content -Raw "$v/tmp/test_continuous_targets0/receipt.json"
```

验收须同时查看 receipt.json 的 blockers。raw_gap_control 直接发送两个各自合规的买单，核实重复买入的风险。full、partial 核对同一个目标在回报分叉前的决策摘要、持股、剩余备款和两次重入。order_cap 核对经 join 与直接发单的整份日账摘要相同。若全成终结后第二笔仍被方向锁拒绝，保留实际余额和缺口，禁止通过释放私有锁或假设成交消除差异。

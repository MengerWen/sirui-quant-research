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
- events.settle_day(state, day, intents, execute, enabled=True) 返回下一日状态、指标、全申请审计。Intent 用实际买卖方向、六位代码、XSHG 或 XSHE、日内北京纳秒。开平同 leg_id，同日 order_id 和规格七元组各自唯一。kind 顺序为 repair、close、base、open。回补须提交当日合法股数，余股继续挂账。默认同股同方向只允许一条活跃腿。经独立分配深度的多腿场景显式设置执行器属性 parallel_legs=True。
- execute 仅接收通过预算的申请。单笔回报仍可返回 Report，含实际成交股数、成交价格、交易事件、实收、成交和回执时刻。多笔成交返回 Tape。执行层负责首个合规十档、队列证据、分配共享深度及跨时点拆单。零成交给有时间的零量报告。缺报告返回 None，按未成交保留到收市，审计保留空报告。成交价已含冲击，D_plus、D_minus 只报未平股数相对调整开仓价的板价毛损压力。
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

## 逐次成交复用评核

- 对照 exec 版本 efaef8732 的 receipts.hpp::emit、replay.hpp::Leg::add 和 check_sample.verify。成交和回报各按时钟逐笔入账，费用用千万分之一元核验，汇总列只核对。执行器预设退出和估值不参与账户平仓。
- 复用 events.submit 的老股及资金冻结、execution 的单次时窗、DynamicT1RelayLedger 的逐笔 fill/ack。原引擎的每个 pending order 只能收到一次成交，按确认数量从原冻结中分出等量委托，余款余股保留至终态。合并同一腿时只用当时已确认且未平的股数和成本。交易发生时登记独立的实物股数与净现金，和已回报账簿加在途差额逐事件核验。
- 复用 account.finish 的整户恒等式及 run.paired 的日断点。队列按当日在途规模增长，单线程按时序推进。中断从前收状态重放未签收日。仅本机合成验证。

### 单日队列与执行回执

1. 用 events.SettlementQueue(state, day, parallel_legs=True) 创建独立账户队列。同日申请按 events.priority 排序。先调 q.advance(ns) 取截至该时刻新到的逐笔回报及终态撤余，再调 q.view(code, leg_id) 取已确认数量、可申请平仓上限、未占用老股、自由现金和冻结额。相同时间依次处理成交、回报、终态、决策，同阶段按 sequence、order_id、成交序号排序。重复推进到同一时间返回空列表，禁止倒退。
2. q.send(intent, execute) 返回准入或拒绝结果。它会自动推进到决策时刻，依赖回报做决策时应先显式推进。source_received_ns 或 feature_available_ns 为零或缺失会保留 missing_evidence 拒单。通过准入后由 execute 返回 Tape，fills 逐笔提供 Print(event_ns, received_ns, ack_ns, qty, cents, fee_1e7)，成交按实收时刻登记，回报至少滞后 50 ms。零成交给空元组和有效 terminal_ack_ns。q.finish() 仅调用一次，返回值同 settle_day。
3. w3.open_tape(intent, row, queue_proof=...) 只接收冻结的开仓申请和对应的 CSV 字典行。sequence 为数值父单号，order_id 为路径子单号，passive 区分两条独立路径。被动成交须附深市队列证据标识，沪市未核实时钟的路径不可用于成交。调用方负责核验证据来源和已准入申请的共享深度。执行器的退出、未平与估值列不作为账户输入。每一笔平仓都要另发 close 或 repair 申请并提供独立成交证据。平仓按申请时已确认的持仓单位成本配对，同一腿的在途平仓终态前不再接受第二笔平仓。
4. 固定合成探针使用上述 Windows 环境。只接受与指定样例长度和 SHA-256 均一致的 sample.csv，输出 JSON 中的 receipts、open_shares、cancelled、fee_1e7 和 max_error 可逐项复验。

```powershell
& $py -X utf8 -m research.t0_index_alpha.ledger.w3 D:/Staging/sirui-worktrees/t0ia-exec/.local-output/t0ia-exec/w3/sample.csv
```

## 四日指数参照与账户复核

### 函数级复用评核

- 复用 be15b33bd 的 base.ledger.FILES 首组摘要、base.history.SIZES 和 rates 的前收分母。base.ledger.packet 的日期不同，history.load 解析整段账户，均不调用。对已签收的纯开发期匿名日报先流式核签，只取目标日期的 index2000_bp，按三表逐值相等验收。历史 305adb265 的 cashbridge_report、cashfive_report 和 headfirst_report 复用同源指数。三表一致只能确认历史参照，不能充当独立指数源。
- 消费 account.finish 现有 metrics，与 95dca38ee 的 join._summary 和 agreement.diagnose 同口径。只做日终算术，不初始化、推进或重跑账户。用 account.CAPITAL、EPS 和 run.digest、publish 复用金额尺度、摘要与原子发布。历史三表、主控签收和上游程序只读。本机单进程，常量规模输出，按一行缓冲。
- 沿用 im_gate.MANIFEST、SLICE 与 im.prepare、settle 的证据要求。旧 im_gate.panel 会读完整开发期封存片，本次只核清单和签收摘要。未读日线、分钟行情或跨期原表。

### 复验和输入边界

沿用本页 Windows 环境，从仓库根执行下列命令。单独指定测试文件，避免触发账户回放。输出 w5-reference.json 采用 run.publish 的 body 和 sha256 格式。再次执行只接受相同内容。

```powershell
& $py -B -X utf8 -m research.t0_index_alpha.ledger.reference_gate
$r=(Get-Content -Raw -Encoding utf8 "$o/w5-reference.json" | ConvertFrom-Json).body
$r.prior_pair.days | ForEach-Object {
  [pscustomobject]@{day=$_.date; index_bp=$_.index2000_bp; off_rel=$_.off.relative_bp; on_rel=$_.on_derived.relative_bp; nav_gap=$_.on_minus_off.relative_gap_bp; fixed_gap=$_.on_minus_off.fixed_gap_bp}
} | Format-Table
$id=Get-Date -Format yyyyMMdd-HHmmssfff
& $py -X utf8 scripts/run_windows_pytest.py --log "$o/$id.log" --timeout 120 -- "$d/tests/test_reference.py" -q -p no:cacheprovider --tb=short --basetemp "$o/tmp-$id"
```

- 本机固定读取任务目录的 wave_spec、base-w8-verified、ledger-w3-verified、join-w8-verified、join-w8-handoff、capacity-w10-verified 和已封存目录清单。三表在 t0-live-20261221/wangly 下的 cashbridge、cashfive、headfirst 子目录。逐日只解析四个日期的指数列。未读旧账户损益。输出仅供内部算术核对，禁止扩样或据此挑选策略。
- prior_pair 是独立的 agreement_flow_account_am_v1 旧实验。用 capacity 逐分核过的固定股数关 T 净值和 join 已签收的每日损益差，在首日同一亿元、零外部流量假设下推算 on_derived 的净值。该假设来自 95dca38ee 的 agreement_feed.reference 使用 Day 默认外部流量。该实验无分红、调仓或对冲，保留原价估值。仅可据此验证公式，不能填入新三户。
- target 保留三户待签收空值。实际使用时向 reference.compare_score(index2000_bp, receipt) 传入上述 body 的指数映射和 join@3319e65f5 的 score_accounts.paired 已验摘要本体。外部文件签名和同一版本、期初股数、执行器身份由调用方先核对。off 映射到 C，D 和 T 直接沿用，核对 bridge 的 new_off、old_off、new_old。缺臂留空，停掉的路径不能重启，native_unpaired 单独标记。无需载入订单。若只核单日，调用 reference.compare_day(date, index2000_bp, metrics)，各户传 account.finish 原指标。
- 现金净流入为正、净流出为负。损益 P = 期末净值 − 前收净值 V − 净流入 F。相对收益为 P/V × 10000 − 同日指数 bp，两个账户相减后指数抵消。固定本金差为 (P左 − P右)/10000 bp。写 r=P/V，则损益差等于 V左 × (r左 − r右) + (V左 − V右) × r右。期末净值差另加前收净值差和净流入差。未知流量不补零，非零流量沿用前收分母，未推断日内资金时点或时间加权收益。缺 CSI1000 及逐日基差时不提供剔基差收益。

### 期指与调仓的最短补证路径

| 项目 | 本机可复核的边界 | 获准后在同机核对 |
|---|---|---|
| IM 结算 | ledger-w3 的 9 月 30 日以 27 日为前日。25、26 日只有开发期封存目录范围。回执没有各合约的结算原值。 | 先在 wangly 核原目录 d2d954d7 和 futures_daily 7b438163。用源端按日过滤的只读切片核合约、结算、收盘、前持仓及首日昨结凭证。首日所需前日证据若未获准则留空。 |
| 到期表 | 305adb265 的 sz_native/prepare_sz.futures_data 指向 TRANSFER_MANIFEST 121199cd 下的 contract_information.json。现有目录未签收该表。 | 仅验事前发布的 listed_date、last_trading_date 与版本日期，传 im.Session.last_trade 和 schedule_asof。无证仅能按前持仓诊断。 |
| IM 成交 | im.prepare 接受独立 im.Fill。w3 无成交，分钟分区统计不含回报。 | 核 14:57 后、15:00 前的实际成交、数量、合约、方向、回报时刻及来源。缺证不成交。日线结算只做盯市，收盘价不补成交。 |
| CSI1000 | 旧 prepare_sz.index_close 指向 indices/日.parquet 的 000852.XSHG 15:00 收盘，目录仅有 CSI300 基准。 | 核四日收盘和昨收凭证后按小数日收益传 csi1000_return，仅供 im.settle 分离基差。CSI2000 另需独立签收指数序列才能升级基准。 |
| 调仓与公司行动 | capacity-w10 的四日申报前收有差异，w11 名册只证代码覆盖。价格差和复权因子都不能证明分红、送转或调仓成交。 | 在 wenjie 原库存机核事前生效权重、调仓申请和回执、除权日及到账凭证。用 Intent(kind="base") 和 Day.actions 接原账簿。缺证保留无调仓无分红假设。 |

两机证据分别就地核对。先拿到同机同版本的四日匿名摘要再做配对。未签收前不搬运明细，不重跑账户。

## 逐日可卖凭证接线

### 函数级复用评核

- 对照 capacity@55b8ce273 的 projection.sources、document、projected 和 stream._release、_stock、_check、_settle。复用原签收轴、列、日期、权重、价格、交易所、手数与凭证检查。stream.adapt 分列交收凭证与停牌后可卖量，随后用已结清的现货净变动推进。完整账户从原始签收日片接线，单独核首日已交收持股，停牌只影响可交易数量。简化现货变动仅限无未平和锁款的独立对账。
- 直接调用 account.initial、begin、finish 与 events.SettlementQueue，沿用 DynamicT1RelayLedger 结转、备款、冻结、逐次回报及日终守恒。可卖上限只收紧准入，不向账簿注入模拟卖单。run.publish、digest 负责单写者原子日断点和重入。每账户独立目录，单线程保留签收轴、一个交易日和连续状态。

### 入口

```python
from research.t0_index_alpha.ledger.continuous import Continuous

book = Continuous(root, manifest_sha256, ownership=ownership, ownership_pin=ownership_pin,
                  output=account_directory, revision=revision)
for day in calendar:
    result = book.run_day(day, first_decision_ns, source_hashes[day], executor_for_day(day))
```

- root、manifest_sha256 使用 capacity.projection.sources 的只读日片目录和独立清单签收。day 为 datetime.date，按 projection.DAYS 的前缀逐日传入。首日为 2024-07-01。每个账户独立提供匹配实际库存的实收可卖凭证。revision 固定联合代码和配置。source_hashes 每日绑定行情、决策、执行、停牌回执、收盘估值和可选期指输入。调用方在进入账簿前核实原件身份与时点。
- ownership 是独立首日交收清单的规范化字典，previous 为前交易日 ISO 字符串，source_sha256 对应 proofs.settlement，settled 包含整数分 cash_fen 和交易所原码股数对 shares，结构与首日 ledger 一致。ownership_pin 是由上游独立签收的 run.digest(ownership)。拒绝用待验首日库存自签或拿可卖量代替交收。两份清单逐股逐分核对后按一亿元初始化。签名绑定不代替对原始凭证的审查。
- 从第二日起完整路径的日片省略 ledger 或传 null，proofs 仍须完整。若提供 capacity 简化现货 changes，则要求前次开盘与收盘均为完整结清的现货，逐股核对且现金须能精确到分。该变化不产生交易。持仓全部卖出但仍欠回补时继续检查该股的限价、停牌及公司行动。沿用容量日片仅支持 action 为 none 的范围，遇公司行动、缺证、前收差异时停止该户，不猜测分红或换码。
- executor_for_day(day) 返回 drive(queue, release)。先按事件时钟调 queue.advance，再用 queue.open_legs() 取已确认腿的代码、方向和开仓日，queue.view(code, leg_id) 取持股 held、剩余已交收股 settled、未占用可卖股 old、已确认可申请平仓量和资金。再按决策顺序调 queue.send。收盘才返回六位代码到收盘价的字典，不以估值模拟成交。可选 im 与 im_execute 直接交给原日结入口。
- 首日和此后每日均以上游实收 sellable 为上限，扣除已卖、待报卖单及买先预留。停牌使新申请与平仓均不可执行。盘中确认停牌时，在同刻决策前调用 queue.halt(code, received_ns, source_sha256)，返回推进至该刻的新回报。停牌前成交照常等回执，停牌期间冲突成交阻断日结。当日不推定复牌，次日重新核证。
- run_day 返回 date、sha256、reused、metrics。断点含完整收盘状态、未平腿、现金补偿余量与委托审计，仅供内部使用。重启使用相同配置从首日顺序调用，已签收前缀只读，未完成日从前收重放。drive 内部应每次从当日原始深度开始。重复日期、跳日、改源或断链均拒绝。

### 本机合成复验

独立分支未合入 capacity 时，以本地 Git 对象只读提供原模块与合成夹具。沿用本页 Windows 的 py、d、o 与 pytest 环境。联合检出已有同版模块时可省略归档和 ZIP 搜索路径。

```powershell
$zip=Join-Path $o "capacity-55b8ce273.zip"
git archive --format=zip --output=$zip 55b8ce2739e333fd2820f07877f98047f14b30f0 research/t0_index_alpha/capacity
$env:PYTHONPATH="$zip;$o/deps;.;因子/algobench/src;scripts"
$env:OPENBLAS_NUM_THREADS='1'
$env:OMP_NUM_THREADS='1'
$env:MKL_NUM_THREADS='1'
$id=Get-Date -Format yyyyMMdd-HHmmssfff
& $py -X utf8 scripts/run_windows_pytest.py --log "$o/$id.log" --timeout 120 -- "$d/tests" -q -p no:cacheprovider --tb=short --basetemp "$o/tmp-$id"
Get-Content "$o/tmp-$id/test_signed_stream_budget0/ledger-budget.json"
```

test_signed_stream_budget 复用 capacity.test_stream 的 16 日合成文件、5000 证券轴、3000 行投影及 2000 持股。单账户按日开平一笔并回读全链。计时含读取签收、账簿、日结和断点，排除合成文件生成。峰值为本机测试进程工作集。该负载只核工程接线，未覆盖业务订单密度、服务器 guard 或正式全期准入。

### 逐笔委托与同向占用

复用评核与接口约定

- `Continuous.run_day` 复用逐日签收、首日所有权、T+1 结转和原子断点。每次运行通过 `revision` 绑定账簿版本，换版本使用独立输出目录。
- `SettlementQueue.send/advance/view` 复用原成交、确认、资金与可售逻辑。共享内核的方向锁只记证券和方向，队列按开仓腿记录待终态委托和真实未平。每次回报仅更新相应所有者，日终与未平清单对账。并行 T 腿仍受未终态底仓委托约束。
- `capacity.test_stream.inputs` 提供合成目标及单笔上限。调用方在 `advance(ns)` 后重算差额，扣除在途与修复需求，再以新订单号提交下一笔。买入增加持仓，日内可卖老股不会随之增加。


使用上面的本机命令可复算 `tests/test_lifecycle.py`。在同一临时目录下，`test_capped_base0/cap.json` 逐笔列出目标缺口、单笔可发量、成交确认与后续缺口。纵向测试 `test_three_rounds0/rounds.json` 记录三轮同股双向交叉、午休、隔夜回补及重入摘要。数量为股，金额为元，时间为当日纳秒。确认前挂单的股数和资金已冻结，下一笔还须满足手数、价格、方向占用和资金约束。

### 期末估值与跨日修复

复算范围和函数级复用

- `terminal_gate` 只读 successor21 的 ledger 前检和三份签收件指向的固定原件。模型 38373969e 的 prior_limits 按成交股数分摊买费。复核 2024-12-16、17、20、25 的 8/209 键，三臂交叠，按日和七个分组分别加总。未平成本沿用签收值，缺逐股原件时只核聚合恒等式。日期之间不递推。
- 复用 join d2d45dc43 的 2024-07-01 至 03 三户合成日结、ledger 605595283 与 capacity 55b8ce273。`Continuous.run_day` 和 `SettlementQueue` 负责结算，`account.finish` 已计实际成交费用、外流、冻结与持仓，读回时禁止重记。按 `run.digest` 核断点，`run.publish` 落脱敏回执。
- `terminal.mark_day` 以原始开仓剩余含费成本（卖先取负的净回款）为带符号成本。已实现净额等于当日 T 现金净变动加成本变化。期末净浮盈等于买先市值减卖先回补负债再减带符号成本。当日 T 损益等于已实现加净浮盈变化。独立列示涨停含费备款，持股估值已经反映卖出，禁止再扣负债。
- `terminal.compare_accounts` 复用 reference._returns 和 _difference，在同日同指数、同口径账户计算新减关、新减 D4b、新减 B0。固定本金 1 亿，按各户前收收益率另列产品相对指数。缺账户、日期、公司行动证据或估值时保留空值，不用样本收益选优。

在上面的 PowerShell 环境运行以下命令，输出使用新文件名。

```powershell
$a='E:/MG/_TaskRuntime/sirui/active/t0-index-alpha-20261226'
& $py -X utf8 -m research.t0_index_alpha.ledger.terminal_gate --task $a --output "$o/w8.json"
```


联调入口 `terminal.mark_day(date, checkpoint, pin, evidence, previous=previous)` 接收 ISO 交易日、原始 Continuous 日结 JSON、独立签收的日结 body 摘要和时点一致的证据。证据包含 date、arm、scope、predecessor、close、actions 和 limit_up。scope 由调用方绑定同一底仓、指数、证据层级及执行版本。predecessor 首日为 null，后续为前交易日和该户前日摘要的二元列表。previous 用上一日已核签的返回值。价格、公司行动、涨停价均按证券代码映射，收盘价需覆盖当日交易和未平证券。

本版仅对有明确 none 证据的公司行动日做归因。缺价或行动未核实返回 null，补证后从缺口日起按原日历依次重放。若账簿本身缺价，须先生成完整日结。错日、验签不符或守恒冲突报错。已实现和未平变化之和只反映 T 交易归因，整户差额含调仓挤占等影响。

`terminal.compare_accounts(date, accounts, index=index)` 接收按 T、C、D、B 分开的当日返回值和可选的同日指数记录（date、name 为 CSI2000、bp）。缺哪个账户只影响关联项。联调合成 baseline 单列，不充当 D4b 或 B0。W26 的四日汇总缺逐股映射和可验证的连续账户，不可直接作为此入口的日结。

### W28 独立日收盘取证

函数级复用与冻结范围

- 只读 successor27 的 ledger 前检及五份签收摘要。深市 2024-12-16、17、20、25 独立，顺序为 T、D4b、B0。固定 model 8feb69fb6 的 sealed_import.pinned、read_phase、fp 及原注册参数，先验证 manifest 和每日三臂 terminal 与 missing 的并集。105 份仓位预期去重 20、16、11、13。55 为待验的三组两两差量键并集，不能从总数推定。
- capacity 99af12709 的 close_pages.fetch_market、check_pages 和 valuation._end 绑定九月或全段范围。复用 COLUMNS 与 inventory._number、_tick。只用 l1_io.sql_l1_day_page 在内存检查单日期、单证券闭区间的窄投影，不调用 fetch_l1_day 或 read_l1_day_page。W28 已签缓存核查和 capacity-w17 的参考日期没有这四天可用的原价收盘。禁止以昨收、复权价、成交价或成本补值。
- W8 的 terminal.mark_day 要求签收连续账户。此处仅复用 reference.agree、run.publish。逐日保留模拟现金差、配对净额、余仓成本。先在同日同股按数量相减，再只对非零差量要求同源价格。无清算费假设，缺执行的现金流仅限有证部分，整户始终留空。

在上文 PowerShell 根目录环境准备固定依赖及本机复算。

```powershell
$m="$o/model-8feb69fb6.zip"
$c="$o/capacity-99af12709.zip"
git --no-replace-objects archive --format=zip --output=$m 8feb69fb6d97c06c7577be06434b12ff340c13cf research/t0_index_alpha/model/__init__.py research/t0_index_alpha/model/sealed_import.py
git --no-replace-objects archive --format=zip --output=$c 99af12709eb15693ee0f78d6b39ae312c32e69a7 research/t0_index_alpha/capacity
$env:PYTHONPATH="$m;$c;$o/deps;.;因子/algobench/src;scripts"
& $py -X utf8 -m research.t0_index_alpha.ledger.close_check --task $a --output "$o/w9.json"
```


原机最小复算命令（只读，无数据库请求）

在独立临时检出中使用本分支、项目 Python 环境和上面两份同版本 Git 归档。仓库根目录下运行，M 和 C 分别指向原机生成的模型与容量归档，OUT 是已获准的独立空输出目录。四日预检只打开签收的 manifest、4 份 missing 和 12 份 terminal。单日补价只打开当天的 missing、terminal 和价格包。

```bash
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$M:$C:.:因子/algobench/src:scripts"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
daily=/tmp/wangly-t0ia-model-w28/daily
python -m research.t0_index_alpha.ledger.close_check --daily "$daily" --output "$OUT/plan.json"
python -m research.t0_index_alpha.ledger.close_check --daily "$daily" --day "$DAY" --prices "$CACHE/$DAY.json" --pin "$PRICE_SHA256" --output "$OUT/$DAY.json"
```

固定 manifest SHA256 为 `5024ba35f2e33a0f6e111bad9ecfa24564519662e91ec6714fa3d49bb7bba32b`。plan 的 matches_55 以原件复算为准。合成测试中的 55 是预设反例。所有输入输出用绝对路径，输出放在输入树外。同名结果逐字节核对，补换价格、代码变化或预检与估值切换使用独立文件。上游 W28 缺交易或库存证据的部分不能由收盘价补齐，known_flow_marked_yuan 仅计已知模拟现金变动与余仓市值。

后续独立核源与预算

- 官方 L1 日线能表达单日、单市场、单代码上下界相同的页。未获准 fetch。核准后由原机独立采集阶段使用 l1_io.fetch_l1_day，按冻结键传单点 ranges 和 COLUMNS，reader 使用官方 read_l1_day_page，继承账户共享槽、保护窗口和超限单点停止。建议每页 2 行、4096 字节、8 秒，预期 0 或 1 行，重复键拒绝。60 页共 245760 字节预算，串行超时之和 480 秒，不含排队解析，不代表实测工期。无重试，超时、超限、来源未核或缺页停对应日。禁止用全市场缓存替代授权范围。只回传脱敏汇总。
- 价格包以签收的独立文件摘要 PRICE_SHA256 绑定，字段见 tests/test_close_mark.py 的 cache。含 date、manifest、provider=DorisL1、table=daily_bar、exchange=XSHE、fields、fetched_at、source_review_sha256、currency=CNY、unit=yuan_per_share、adjustment=none、price_type=official_close、pages、records。fields 依次为 order_book_id、date、close、volume、total_turnover。pages 保留逐页官方遥测，包含零行完成页。records 只存五列原始值。单批缓存置于原机 anchors/raw/reference 下。执行前须独立核对源说明和单位并签收 source_review_sha256，消费端只校验该引用的格式与价格包摘要，字段名本身不能证明未经复权。
- 估值仅限事后，fetched_at 为带时区的采集时刻，不能作为历史实收或发布时钟。零量、缺量额、非正量额、无行及无效分位价格保留缺价。停牌需另有同日权威估值证据才可重开，禁止沿用上一日。相同股份可在两臂间抵销，同股不同数量仅按净数量估值。清算费和整户结果始终为空。

### 独立日终值差量

原机只读 W28、W24 和 W20 的签收结构件。模型 8feb69fb6、执行 d00a8e71e、联调 e3da14cc2、账簿 4e34b251b、容量 d0417ab50。2024-12-16、17、20、25 的 209 股日、381 个申请，三个账户独立。按原、D、D1、D2 固定四种时间口径，同股同日相减，任何两日不互抵。禁止按结果选择时间。

- 复用 sealed_import.read_phase 与 close_mark._arm 核既有终态和含费现金。直接验签并复算 exit_phase.marks 已有系数，用 join.after.compare 的已签日件核原版与严格退出。无撮合、无行情或数据库请求。
- 新增 phase_delta 逐对拆出固定数量、待证退出量、未知入场、同量抵销及估值需求。金额为左减右的现金差加净股数乘同股当日原价。未知退出假设尚未成交时的系数单列。只有全部相关回报已证且系数逐股全零，才报告可识别净差。否则打平所需净市值仅为条件恒等式，不能解释为清算或整户结果。
- 沿用 capacity W19 的单键预算，复查本地生产代码及原机已签来源元数据。生产入库版本、未复权人民币尺度、实际停牌和修订口径须另有独立证据。禁止利用估值补时钟或可卖库存。
- 运行前由 phase_gate 注册参数、版本、输入签名与输出目录。phase_run.sh 的 gate、verify、resume 运行相同四日和同一常驻内存模型，单写者独立目录原子落盘。详细系数与键清单只留原机。

复算在独立检出目录 `/tmp/wangly-t0ia-ledger-w10/repo` 运行。相邻 deps 仅含固定版本的 model/sealed_import.py、model/__init__.py 和 W9 锁定的 capacity@99af12709。预先核租约、双锁、容量、保护窗和 git 版本。依次调用 `bash research/t0_index_alpha/ledger/phase_run.sh STAGE "$(git rev-parse HEAD)"`，STAGE 依次为 stage、gate、verify、resume。每阶段需前序成功，保留原 guard 文件；复核已完成回执可直接对 receipt.json 的 body 使用 phase_gate.audit_day 逐日验证。

`pairs` 中 original/T-D 表示原口径 T 减 D4b，D/D1-D 表示 D4b 在 D1 时点减 D 时点。金额字段以 1e-7 元表示，带 yuan 的字段用元。common_shares 是按未证退出暂未卖出计算的同股抵销量，fixed_common_shares 只计已确定部分。difference 为全部条件差额并集，resolved_difference 为至少一组比较中该股两侧回报均齐且系数非零的并集。possible_after_reports 还包括待回报的键。一个键对应同一天同一股，预算沿用单键一页，实际取证需先补明确切来源和回报。

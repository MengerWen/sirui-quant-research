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
5. select 是无状态函数，只接收同一臂同一时刻可用的全市场 Signal 元组，按优先级返回 (原 Signal, 正整数申请股数) 序列。未选和容量拒绝的申请均留痕。new_executor() 为每账户每日新建独立执行器，接收已冻结的 ledger.events.Intent 并返回该单的 events.Tape、兼容单次成交的 events.Report 或缺回报的 None。执行器负责首个有效实收十档、逐档消耗和队列凭证。共享盘口只在账户内扣减。无回报不补成交。价格为元，费用只由账簿按成交金额计提。
6. 返回逐日 metrics、覆盖数、固定本金 vs_C、vs_D、F_minus_T（bp）。自首个信号缺证日起相关差额置空，单臂路径仍供诊断。common_model_events 统计五个非因子模型均有证据的事件，common_events 另要求 F。日文件按账户保存 intents、batches、orders、acknowledgements、state，按链和摘要验签重入。保留完整原始输入清单供日文件追溯。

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

## 历史选单规则的函数级评核

源码以 305adb265 的 因子/algobench/native 为准。按 2026-12-21 账户报告的补足对照，固定 3% 上限、前 2% 与前 5%，不作参数搜索。

| 来源 | 接入取舍 |
| --- | --- |
| d5_twoway_ledger/sim.cpp 的 ranks、w1_three_engine/panel.hpp 的 tail | 沿用降序、同分按原代码表序号、百分位向上取整。历史分母含成分过滤。此处按全域先排的约束延后成分检查，不能声称逐单复刻历史账户。 |
| w5_three_engine/sim.cpp 的 slot_budget、d5_twoway_ledger/prefund_plan.hpp 的 reserve_orders | 使用头部保额的原等分计划，按 headfirst_grid.py 及 headfirst_audit.hpp 的先头后尾对照逐手补齐。保留原计划和新增股数。旧 freeze_opening 以等权配仓并引用可执行标志，不能用于当前底仓与可见性契约。 |
| capacity.known_weights、_weights_at、_fund、_lot、_cash_terms、compare | 直接核权重、板块、卖先涨停差额和含费限额。先按冻结名次分配，再经 compare 与逐笔 submit 二次核对。盘口和参与率上限只接受事前证据。 |
| factor.adapter.model_view、model.comparison.compare_fold、ledger.im.prepare、factor.accounting.fingerprint | 复用双向共振输入、分折审计、14:57 期指结算准备及试验去重键。参照 test_adapter、test_im、test_shards。仅生成试验身份，不写正式试验账。 |

当前为单线程批次编排，排序按同刻事件数增长，内存保留单折输入、当日审计及账户状态。逐手补足只遍历入选槽，科创板按 200 起、之后单股，正式吞吐须另测。合成核验结果在本目录 outputs 下留至主控签收。

## 生产选单与回执

- `paired(..., select=HeadFirst(), attempt=...)` 默认先补头部再扩股。显式 `HeadFirst(False)` 保留原 priority2 的头部预算等分，不逐手补。两者一轮只运行一种策略，所有账户使用同一规则。每行同时给出同状态下 priority2 的申请股数，不能据此推算另一条跨日收益路径。传普通 select 函数可继续运行固定申请的独立对账。
- 同一时点按交易所与方向分别排全市场。只将有证据的分数排入分母。原 D/B 只用签收的深市买先早盘，09:35:00 和 09:35:05 分开处理。分数从高到低，同分时优先 Session.stock_ids 对应的原 joint-codes 序号，未提供则按六位代码，无法保证复现历史同分次序。同股同向同刻多事件只给最高者一个名次，其他事件保留原因。多市场竞争先头后尾，同档按相对名次、方向、交易所、事件键确定顺序。
- 名次按 ceil(2% × 样本数)、ceil(5% × 样本数) 截断。落在指数外、缺库存和缺限额的名额不向后替补。Quote 增加 history_fen（事前历史参与率限额）、depth_fen（事前双向深度限额）。两项均为该时点可用余额，单位分，必须由同一报价凭证及其最晚时钟覆盖。不得传成交窗内所见深度。先扣同刻平仓与调仓申报占用，剩余深度和老股在双向之间共享。每批使用上一净值 3% 和实际可用现金的较小值，买先按申报上限含费，卖先按涨停含费买回缺口。容量冻结费用上取分，实际成交按原账簿费率精算。
- `prepare_fold(..., depth_flow=frame, depth_sha256=source_hash)` 接 `window.depth_frame(windows)` 生成的同折双向事件表。单帧 `factor.adapter.candidates` 只能提供诊断。按 model_view 严格时钟和事件键匹配。F 在 T 分数上优先选择与方向一致且共振为正的事件，其余保留原因，分母仍含有效的非正事件。不把共振数值当 bp，不同时加入 projection。严格的 09:35:05 分数不能拼 09:35:00 盘口。model.run_folds 的事件表用 report.boards 作 audits，折号 f0 归一为整数 0。读取和验签由上游在日分区边界完成。
- `Session.new_executor()` 只接收通过资金冻结的真实申报，另可实现 im(plan) 接收 14:57 冻结的期指计划。每账户独立构造。盘口第一帧、逐档、同价排队和深度扣减由执行器负责。合成探针不作为成交证据。
- attempt 传 feature、label、execution、attempt_id。代码版本、完整源哈希、日历、选单规则、费率、底仓与账户共同确定 trial。日文件保留 budgets、intents.selection、orders 和 state。daily.audit 给出每户两方向开平股数、开仓价匹配金额、成交金额、双端费用与未平股数、估值和浮盈亏。new_requests 与 displaced_requests 比较下单申请，成交依 orders.report 单独查。整户人民币损益 = hold_pnl + trade_gross − stock_fees + futures_gross − futures_fee = close_nav − prev_nav − net_external_flow。两户之差除以 10,000 得固定本金日增量 bp。trade_gross 已含冲击，未平浮盈亏不再扣加。

### 选单工程复验

沿用上方 Python 3.14 环境和独立目录。全模块测试另需 zstandard，本机可在 PYTHONPATH 末尾加已有模型环境。单独入口如下。

```powershell
$env:PYTHONPATH += ";D:/Staging/sirui-worktrees/t0ia-model/research/t0_index_alpha/model/.local/venv/Lib/site-packages"
& $py -B -X utf8 -m research.t0_index_alpha.join.gate --root "$v/gate"
```

gate/receipt.json 记录 100 只合成标的的头部保额与补足反例、四日七账户及日文件摘要。相同命令核验重入。历史对照取 headfirst_audit.hpp 中 7 万元目标、第一只上限 100 股、第四只限价 50 元的样例。按该样例手算核对申请数量，不包含历史交易数据。

### 逐帧证据与复用范围

| 函数或实现 | 接口选择与验证 |
| --- | --- |
| `factor.adapter.candidates` | 保留单帧签收作反例。末帧价格、时钟匹配仍不足以证明整窗。 |
| `native/t0_stage0/panel.cpp` 的 `signed_flow` | 原面板只保留聚合量。窄窗校验按相同的上帧价差、累计量额差和末帧五档金额重算，仅接收有效双边十档。用逐笔金额手算、同刻冲突与缺帧复核。 |
| `factor.adapter._concordance`、`model.comparison.clock_proven`、`factor.adapter.model_view` | 复用共振和可见性筛选。在 join 核对原始窗口和派生量，按买卖方向只签一次。 |
| `factor.screen._visible`、`ledger.events.validate`、`capacity.known_weights` | 保留投影、委托和权重原校验。合并多个来源的时钟前逐个检查，避免较晚的证据掩盖零时钟。 |

`join.window.Window` 按日期、交易所、代码、决策时点、事件和板块接收单股完整输入。上游须独立提供截至决策时点的水位 `through_ns` 和筛选前的 `receipts`（连续源序号、实收纳秒）。从决策前 15 秒处或之前的最后一帧开始，保留至决策时点的每帧 `Snapshot`。成交额累计值与价格用分，数量用股。每帧必须满足 0 < 事件时刻 < 实收时刻 ≤ 可用时刻 ≤ 决策时刻。源序号、实收清单与快照须一一对应，同股同一实收时刻多帧时整窗无资格。上游未证明覆盖或缺独立实收的窗口不得补造清单。

`verified_view` 复算原始输入，与派生值、时钟和资格字段逐行比对。通过后，F 信号携带窗口 SHA256 和合并 T 后的最晚时钟。合成器 `gate.synthetic_window` 每股模拟六帧，`gate.single_frame` 单独验证单帧全拒。见 `gate/receipt.json` 的 `depth_proof`。真实源逐帧接入、来源验签和一单多报尚未验证。

### 逐笔结算函数复用评核

| 现有函数 | 用途和边界 |
| --- | --- |
| `events.SettlementQueue.advance/view` | 只消费已到确认，按委托更新持仓。买回准备金、冻结、自由现金、未占老股与可平股数由队列提供。用确认前一纳秒和确认当刻核验。 |
| `SettlementQueue.send/finish` | 复用逐笔价量、费用、终态撤余、早盘与跨日持仓配对及期指准备。保留旧 Report 和缺回报路径。 |
| `ledger.w3.open_tape` | 按主动或被动子单解码逐笔开仓。独立的平仓委托须匹配自己的回报。 |
| `account.begin`、`events.settle_day`、`run.encode` | 除权日用开盘快照还原日初股数。用相同委托重放逐日结算，按统一 JSON 语义比较全部字段。 |

#### 申报与回报

- `paired(..., passive=False)` 默认主动开仓。传 `passive=True` 在独立目录验证深市被动开仓，路径绑定试验身份与断点。每个账户独用执行器，按日给实际申请编正整数序号。开仓子单 ID 按 `ledger.w3.open_tape` 的日期、交易所、代码、序号和 AO 或 PO 组成。上游按该账户冻结申请验签、核限价和共享深度。被动成交必须有队列凭证。无证据的交易路径无法参与配对差额。
- `AccountDay.advance(ns)` 按日内纳秒返回新确认的逐笔明细及终态撤余。日文件的 acknowledgements 保存同一确认顺序、自由现金和备款。申请时冻结余量，确认时逐笔更新持股，终态才释放撤余部分。分配只读确认后的可用股数、买回准备金和自由现金。
- `Session.flatten` 只给出检查时刻。平仓和隔日修复各发独立主动子单，股数以本刻已确认、未被在途平仓冻结且符合板块下单规则的数量为限，同刻先处理回报。已有在途平仓时不重复发送。开仓回执中的预设退出列不用于结算。缺报告时保留未平仓和缺证记录，受影响的配对差额留空。
- `gate/receipt.json` 的 child_settlement 来自两个独立的合成账户组。各路径开仓申请每方向 500 股，主动同刻成交两笔，被动分时确认两笔。可逐笔复查 `gate/prints/{active,passive}/2024-07-01.json` 的 orders、acknowledgements 与 state。股价以分、费用以千万分之一元送入 Tape，账簿按元记录。回执只验证程序和记账，不证明真实队列、交易资格或收益。

### 主动十档单腿的函数复用评核

| 入口 | 选择与反例 |
| --- | --- |
| `exec/replay.hpp` 的 `execution::Tape`、`Tape::first` | 复用实收选帧、时段、乱序及无效深度筛查。执行器按日期与证券读取合成盘口，决策端只持有事前报价。 |
| `execution::Account::execute` | 原始 Request 没有限价字段。调用前只屏蔽该账户该方向超限价档的剩余量，结束即恢复。用第二单能否成交在上一单受限的档位检验。 |
| `exec/receipts.hpp::emit`、`ledger.events.Tape` | 只序列化实际单腿，无预置平仓。开仓、平仓、修复都须先通过 SettlementQueue 准入，核对完整订单号、时钟、价量、费用与撤余。 |
| `join.paired`、`AccountDay` | 复用账户隔离、确认时钟与日断点。合成两日验证跨日修复、未来价格不改变事前申请及原生实收成交后的账簿守恒。 |

#### 本机合成验收入口

在仓库根目录使用上文 Python 3.14 和完整依赖路径。Windows 调用本机 WSL 发行版 `sirui-dev-debian12` 的 g++，Linux 直接调用 g++。每个 worker 上下文编译一次，参数为 `-std=c++20 -pipe -O2 -Wall -Wextra -I lv2_snapshot_workspace/native`。单线程常驻进程通过标准输入输出顺序处理各账户申报。编译临时文件在 `join/outputs` 的独立子目录内，退出时自动回收。不需要连接数据服务。

```powershell
$v="$PWD/research/t0_index_alpha/join/outputs/$([guid]::NewGuid())"
& $py -B -X utf8 -m research.t0_index_alpha.join.native_gate --root "$v/native"
```

- `native_gate.probe(root, engine)` 运行两天七账户合成场景。工程申报按每个事件 4.2 万元和事前限价向下取整，成交股数只来自获准单的真实内核返回。预设的买卖限价分别为 1001 分和 999 分，买入费 0.9 bp，卖出费 5.9 bp。参数仅用于制造跨档、裁量不足、未平和跨日修复的反例。没有调参或比较策略收益。
- `receipt.json` 的 admitted 是两日累计准入单数，new_native_calls 只计本次重新送入内核的单数。首次用新目录，原目录重入时已签收日不重复申报。日文件按账户保存完整订单、回报、撤余、费用、资金、逐笔确认和留仓。编译产物摘要与代码摘要一起绑定断点。开平共用深度以交易日、账户、市场、股票、实收帧及盘口方向为界。
- 程序接入时，在 `with active.worker() as engine` 内运行 paired。按日调用一次 `engine.day(day, load)`，把返回的工厂交给当日 `Session.new_executor`。旧工厂在换日后失效。该工厂仅支持上述费率及主动交易，拒绝被动路径。首笔准入后执行器才调用 `load(day, exchange, code)`，按键返回当日 `active.Book` 序列。缺行情传空序列。时钟为北京日内纳秒，买卖各侧从最优价起排列，价格为整数分，数量和双侧总量为股。须有来源确认的 official 状态、逐帧独立事件和实收时钟。每侧可给 0 至 10 档，省略的尾档按空档处理。中间空档用 `(0,0)` 表示，禁止补造价量。
- `ActiveTape` 继承账簿 Tape，追加所选帧事件与实收时刻。每笔 Print 保留事件、实收、确认、股数、价格分及千万分之一元费用。账簿以决策加 3 秒为到达时刻，执行器在之后至决策加 6 秒以内按原生规则选首个合规帧，每笔实收加 50 毫秒确认。未平部分仅靠新的平仓或修复委托和对应回报减少。
- 接入真实源仍需上游逐日物理截断、来源验签、证券身份、独立实收与覆盖校验，并将日源摘要绑定 source_hashes。迁移状态为 `partial-kernel`，Python 负责按日取数接口、选单、结算、发布和恢复。内存随当日已请求证券的盘口及各账户已用深度增长。尚未做真实全池性能和容量准入。

#### 零股与空档的函数复用评核

| 入口 | 决定与验证 |
| --- | --- |
| `SettlementQueue.view`、`events.submit`、`legal_close_quantity` | 复用同一板块规则和单笔上限。可平上限来自本腿确认量与平仓冻结。全余额卖出条件用日初老股减已确认卖出，另验当日买入、卖出在途及跨日。 |
| `Book.wire`、`read_book`、`execution::valid` 和 `Account::execute` | 保留十档位置，明确空档终止该方向扫单，原生逻辑仍决定成交、价格优先和共享余量。坏量价逐帧隔离，不让晚到异常拦截此前有效申报。 |

按上面的本机环境运行 `python -m research.t0_index_alpha.join.edge_gate --root "$v/edge"`。合成探针在同一原生进程内分别验买先和卖先，覆盖当日平仓与次日修复。每个场景文件保存两日账簿，`receipt.json` 汇总摘要、备款、余股、守恒误差和未来报价扰动结果。

- `AccountDay.close` 只申报合法股数。不能申报的部分在 `intents` 单列 `residual_shares` 和 `reject`，不计入已申报撤余，也不解除该部分备款。实际留仓以结算后 `state.legs` 为准。
- 扫单在交易对手侧的首个空档停止。非空档必须同时有正整数价量。载入时保留坏量价帧的原时钟，原生选中该帧才报 `InvalidDepth`，禁止跳到下一帧成交。分区、时钟和来源状态仍在入口校验。

### agreement_flow_account_am_v1 四日方向账户诊断

本入口只用 2024 年 9 月 25、26、27、30 日。前日名册和当日参考价假设已知，计算窗口截至决策前一秒。没有发布时间、就绪、停牌、实际可售、交割和公司行动证明。原价连续持仓，无分红、对冲或调仓。所有结果仅研究用，禁止推断交易资格。

| 函数 | 复用边界 |
| --- | --- |
| prior_session_reference.universe、valuation.load_initial/load_reference/load_end | 独立核对盘前名册、首日股数、各日参考和收盘。关 T 与固定股数估值逐分复核。 |
| selector.split、Slot、capacity._lot、events.legal_close_quantity | 按市场和方向对全名册非零有效信号分组，绝对值降序，代码破同分。分母在持仓和报价过滤前锁定。两个分位向上取整，先补前 2%，再把剩余预算补至前 5%。缺历史容量，仅按模拟可用老股和可见深度裁剪。 |
| SettlementQueue.advance/view/finish、events.submit、events._schedule | 研究单无模型折和就绪时钟，独立冻结申报、接收逐笔回报，沿用账簿资金、T+1、确认及撤余规则。正式 send 的凭证校验保持独立。 |
| active.worker、Tape.first、LimitMask、sweep_levels、emit | 研究单由独立命令使用共享深度和扫单算术，不给 Account.execute 传入假凭证。两时点的成交窗口互不重叠，各自在冻结后加载。同一时点同账户共用余量。 |

固定申报规则为对手最优价再让一分，买价不超过涨停，卖价不低于跌停。只统计到首个空档前限价内的对手量。开仓资金上限取前收净值的 3% 和当时自由现金的较小值，卖先按含买费涨停回购额减去限价净卖款占用预算。买费 0.9 bp，卖费 5.9 bp。09:35:05 先修复隔夜腿并排除这些股票，11:20 仅对当日开仓腿退出一次，余股进入下一日。收盘只用于估值。

#### 复现实验与签收

在上文 Python 和 WSL 环境运行以下指令。合成入口生成四日只读样本，信号强度是注入的测试值，未验证真实快照或因子窗口。输入盘口和估值价格均为分，账簿委托价和资金为元，数量为股，时刻为北京日内纳秒。估值源保留原有 schema 头，样本另标 synthetic。

```powershell
$v="$PWD/research/t0_index_alpha/join/outputs/$([guid]::NewGuid())"
& $py -B -X utf8 scripts/run_windows_pytest.py --log "$v/test.log" --timeout 180 -- research/t0_index_alpha/join/test_agreement.py -p no:cacheprovider -q --basetemp "$v/tmp"
& $py -B -X utf8 -m research.t0_index_alpha.join.agreement_gate --root "$v/diagnostic"
```

- `agreement_feed.Inputs(valuation_root, roster_root, feed_root, initial_sha256, days, synthetic)` 的三个根目录均为 Path。roster_root 直接包含日期命名的盘前 JSON。days 用 ISO 日期作键，每日独立提供 roster、reference、end、pre、post 的外部 SHA-256。pre 和 post 必须由读取器分别验签，禁止由当日文件自行生成期望值。名册用 prior_session_reference 的日期、前日、来源摘要、范围和有序代码验签。两个时点都逐行匹配完整名册。
- 将上述 Inputs 与合格名单根路径、每日合格名单摘要及完整外部双表签收组合为 `score_feed.BoundInputs(market, usable_root, usable_pins, pair_pins)`。在 `with active.worker() as engine` 内调用 `agreement.diagnose(bound, output, engine)`。自定义迭代器只供合成测试。非合成入口固定对接 exec.account_feed，两个迭代器参数依次为根路径、ISO 日期和独立签收摘要。每批严格按名册长度消费。申报完成冻结才打开事后源，第二批前不预取 11:20 的行。上游负责按 assumed.signal 生成有符号强度和窗口摘要，验证同一实收时刻的唯一性，以及截点前的最后一帧。这里不从单帧推算 15 秒因子。
- 返回四日汇总和本次重算日期。每日文件含冻结申请、各证券选择或拒绝原因、事后覆盖、逐笔回报、关 T 和开 T 的状态及对账。increment_bp 以当日开 T 净损益减关 T 净损益再除以一万元，cumulative_increment_bp 以两账户收盘净值差除以一万元。未平市值按方向单列。首日以后不读取任何新库存。签收、代码或断点变化时拒绝复用。
- `Worker.excluded_clocks` 分别计数缺失与异常时钟，按实际加载的帧累计。错日、错市场和错股仍中止。研究入口在两批输入上另记每个时点的隔离数。独立研究单不提供正式模型证据，依赖账簿内部的逐笔调度接口，账簿升级后需复跑纵向测试。

### score-v1 同执行器账户对照

四日限定为 2024 年 9 月 25、26、27、30 日。原 D4b 使用 D 列，新候选预先固定 T 列。只开深市 09:35:05 买先，11:20 平当日腿，隔日先修复。R、TR 和 B 单列原生覆盖与相对 D 的交集，不能替代 D 或 T。研究诊断不具备实盘资格。

| 复用函数 | 边界 |
| --- | --- |
| prior.universe、capacity.roster.load_usable、coverage、bind_batch | 独立签收母名单及子名单，全流逐时刻验键。原始行保留原身份，错期代码不能承接或转交分数。 |
| exec.account_feed.verify_pair、read_pre、read_post | 验证双表和外部生成身份。两账户全部冻结后才读取当刻事后帧。仅合成测试允许注入。 |
| agreement.opening、exits、ResearchQueue 和 active.worker | 保留共同池确定的分日分板名额，复用原预算分配、限价、整手、冻结、回报、撤余和修复。每个账户分别实例化执行器。 |
| agreement_feed.initialize、reference、mark 与 ledger.run.publish | 仅首日初始化，同一套价格逐日估值，独立递推三户。每个日断点绑定源件、实际读者、动态账簿、整手函数、原生构建和前一日摘要。 |

传入 `score_feed.ScoreInputs(market, usable_root, score_root, usable_pins, score_pins, pair_pins)`。market 是上述 `agreement_feed.Inputs`。三个 pins 都按 ISO 日索引，前两项为外部文件 SHA-256，最后一项为 `exec.account_feed.verify_pair` 要求的完整字典。评分文件是 `score_root/YYYY-MM-DD.json`。联合版本需含 capacity.roster 和 exec.account_feed.verify_pair。在 `with active.worker() as engine` 内调用 `score_accounts.paired(inputs, output, engine)`，返回四日回执和本次新算的日期。输出目录必须单写、独立，按日记录签收、完整原分、排名、计划、成交、到账、状态、来源与拒因，receipt.json 汇总三组比较。合成复验用 `python -m research.t0_index_alpha.join.score_gate --root research/t0_index_alpha/join/outputs/score-check`，新建独立目录，运行两次账户核对重入。

00、30 各自在当日 D 与 T 有效交集按分数降序、代码升序取前 2% 并补到 5%，均向上取整。锁名额后才裁剪老仓、事前限价内深度和 3% 现金。未知就绪时点只可历史诊断，已知迟到退出该日交集。错期码没有签收分数，真实修正前交集须留空。合成探针另列含错期码的独立排名反例，不对错期证券发单。

缺整片须由上游显式传日 pin 为 null。单臂整日无分后，其连续路径中止，相关比较及四日总计留空。仍可运行的一臂仅按自身覆盖对关 T，另标 native_unpaired 和共同池天数。分数为零保留。累计使用含零成交日的逐日净损益，扣除外流后，以一万元折合固定一亿账户 1 bp。另报各自前收收益率和两项分解，收益率差乘左户前收，前收差乘右户收益率，逐日舍入差记在第二项并单列。合计金额按每日对账后的分值相加。

### D 头部与 T 新增的独立对照

独立登记 `score-v1-d-head-t-extension`，继承原试验账并另列一个候选。复用 score_feed.order 的板内顺序、score_accounts.settle 的双时点冻结与撮合、bridge 的前收分解。只读取已签收的三户原件。第四户只用同一初始底仓、评分和行情独立递推。复用各户完整订单及未平腿，按开仓名额的原始板块和层次归属当日与跨日现金流。

在同一版本、同一组日签收下调用 `extension.compare.compare(inputs, primary, expected_sha256, output, engine)`。primary 为原三户输出目录，expected_sha256 为独立签收的原 receipt.json 内层 body 摘要，output 为新的独立目录。入口验证原件、输入和代码摘要，不调用原三户重新撮合。固定 D、T 共同池，先取 D 的板内头部，再按 T 的全池排名跳过头部，取到板内 5% 名额为止。开盘后不替换未成或被拒的名额。各户独立使用可用老仓和自由现金。首日头部申报逐字段核等，后续逐日列出状态导致的申报差异。缺任一臂即中止混合户连续路径，比较留空。

每日文件另存 H 的全部计划、订单及回报。汇总中的 mixed_old 是 H 减 D，new_mixed 是 T 减 H。groups 按账户、00 或 30、head 或 tail 列示。slot_budget_fen 是按本层实际可分预算均分后向下取整的单槽额度之和，planned_fen 是补足后按限价计算的目标金额，frozen_fen 含买费。below_lot_shares 计老仓和深度取小后的整手余量，budget_shortfall_shares 是可申报整手上限减最终计划。未检查的老股和深度列未知名额，部分成交的余量如无明确原因计 unknown。成交金额与估值单位为分，费用和净损益带 1e7 后缀的单位为千万分之一元。每组按期初余股加买入减卖出核对期末数量，再以净现金流加未平市值变动核对相对关 T 的净损益。

合成复验命令为 `python -m research.t0_index_alpha.join.extension.gate --root research/t0_index_alpha/join/outputs/extension-check`。使用专用合成评分构造次日持仓分歧，在此新目录内生成三户签收件和独立第四户。

### 按日期签收的双账户回放

| 已有入口 | 复用与验证范围 |
| --- | --- |
| score_feed.verify、exec.account_feed.verify_pair、capacity.roster.load_usable 和 coverage | 双表与盘前母名单按外部摘要核身份。按日验证有效子集和所有初始行，含零股行。合成验证混入异版、错期及缺席。 |
| capacity.roster.bind_batch、agreement_feed.batch、snapshot 和 candidates | 原流完整验键，逐时点过滤，不挪用代码。开单冻结后才消费对应事后行。结束显式耗尽，验证尾部和流摘要。 |
| agreement.rank、opening、exits、ResearchQueue、active.worker | 双户保持交易所与方向分池。评分实验保持日板分池。按时点持有一批行情，单线程原生撮合；四日仅用于工程验证。 |
| ledger.run.digest、publish、native_gate.revision | 扩展源清单、模式与签收绑定。日账逐字段对照已签收旧回放，原件只读。既有摘要未列全计算依赖，新增逐文件版本清单和匿名差异回执。 |

四日工程复核入口为 `python -m research.t0_index_alpha.join.reconcile`，仅供签收件指定的原机和独立控制目录。由项目 guard 分阶段执行。gate 全量核验两张表的键流、日名单和独立排序摘要，编译并初始化原生执行器，零发单。核对同版工程门回执后 account 仅回放修正名单的双户，并直接读取外部锁定的旧日账。resume 只接受四份日断点齐全的现场，核零重复。输出 gate.json、comparison.json、reentry.json 和 paired/。逐股日账仅原机留存。比较时只单列版本、签收元数据与原始双表中移出的错期行，其余逐字段检查。回执不解除隔离。

source_manifest 记录本机实际文件与统一换行后的两套摘要、原生构建参数。断点同时绑定执行器二进制、读者、数据模式、外部身份、逐日输入和上日摘要。主控为验收消费者，原机只保留该四日账、差异回执与受控原件到独立复验。没有全期外推或封存样本许可。

### 四日历史评分与指数资格对照

函数级复用范围

- `score_feed.verify/load_scores/bound_batch` 签收当日有效名册、双表和全板评分。另用 `capacity.prior.load_for_join` 的前日正权重确定成分，`agreement_feed.reference` 校验参考价格，库存仅在发单时生效。
- `score_feed.order/ranking`、`extension.compare.ranking` 共用降序、代码破同分、向上取整、跳过头部。分板沿用 score-v1，交易所合排按深市一个池计算名额。
- `score_accounts.settle` 在首批事后表读取前冻结各户全部申报，复用 `agreement.opening/exits`、`selector.split`、`active.worker` 及 `SettlementQueue`。交易所合排按原头部预留金额扣减预算、禁补量，分板维持原分配。每个独立账户单独消耗盘口。
- `extension.attribution.detail` 按开仓日分层归集，`score_accounts.bridge` 分离收益率和前日净值基数，`ledger.run.publish` 原子落盘。增量实现只负责签收联接、策略池隔离、共同与挤出归因及加法核验。


| 305adb2654cceff868eed57108dac061fd320843 的 D4b 规则 | 四日对照中的处理 |
| --- | --- |
| `d5_twoway_ledger/sim.cpp::ranks` 与面板成员 | 以决策日前一交易日 CSI2000 正权重、交易所代码、正参考前收和有效评分入池。持股和盘口均不参与排序。原面板可观测、可执行、正因子和非退市标记缺证 |
| 原始 D4b channel 0，单向深市早盘，无共识、前日正常和 09:34 清除过滤 | 用签收 D 日片，不启用上述额外过滤。盘前就绪、历史风险状态未证。原名册适配器 09:35:00，账户决策 09:35:05 |
| 交易所内降序，同分按面板编号，2% 和 5% 均上取整 | 代码升序代理面板顺序。仅 09-30 有旧前 5% 有序摘要，逐项报告人数与摘要。头部单独旧摘要缺证 |
| `prefund_plan.hpp::reserve_orders` 和 `slot_budget` | 交易所合排从自由现金与前净值 3% 取小，按可用容量留足头部，分层等额，整手余额不再分配。历史容量、原底仓构建及 IM 缺证。沿用分板实验的老股、盘前截点可见深度和含费用分取整 |
| 历史成交、仓位与修复 | 两组均用签收四日首日一次初始化、现有主动执行器和账簿。决策前最优对手价外一跳并限于涨跌停，实收 3–6 秒，11:20 独立平仓，次日优先修复。未平按原价估值。缺原等权底仓、公司行动与期指数据 |

`proxy_D` 用原生 D 评分覆盖，`venue_D/M/T` 用指数资格内 D/T 交集，`board_D/M/T` 用分板全池交集。M 保留 D 头部，T 跳过 D 头部补足名额。整户净增按收盘净值日变动扣外流，固定一亿基点和前收收益率拆开。挤出按开仓日及代码归属，含隔夜修复。库存高于深度与深度高于库存是方向性缺口，未观测联合上限单列，不能作为可赚金额。每腿一跳是保持股数和费用固定的压力扣减。

在 wenjie 独立目录内使用 `python -B -m research.t0_index_alpha.join.signed_replacement gate`，随后同版本 `account` 一次，`resume` 只读核验。各阶段须置于项目资源守卫内。控制文件在 `control/`，每日详单在 `paired/YYYY-MM-DD.json`，汇总在 `paired/receipt.json`。真实历史规则差额和指数期指收益均留空，结果限历史工程诊断。

评分和执行各自绑定原机名册文件。按 `base/reference.py`、`base/gate.py::publish` 在 e65f2a3913fe 的编码，用已签收的评分端来源摘要和执行端完整有序名册验算评分端原始文件摘要。再核有效深市代码逐行相同。只在内存核对，两个来源的提取时间和文件身份仍分开保留。`frozen.json` 在读取独立排名摘要前封存，`gate.json` 按日、评分和字段列出差异。

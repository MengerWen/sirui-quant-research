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


### 代码身份、权重批次与盘口复用评核

- `research/t0_track_b/snap_v4_l2_v3_runner.py::build_snap_v4_day_request` 和 `test_xshe_302_prefix_accepted_and_invalid_rejected` 支持深市六位 30 前缀。源请求允许历史规范码，交易日代码另按[换码证据](../../../reports/2026-11/2026-11-04-model-szse344-labels-v2b-v3.md#L119)核对。旧标签保持缺失。
- `scripts/audit_csi2000_pit.py::schedule` 按上日候选快照做成分覆盖，`scripts/audit_base_position_events.py::verified_weights` 校验原始响应。沿用行数、成员差集和原始字节哈希校验，改由调用方逐批提供已裁剪数据，逐个决策核实发布时间、实收、生效和覆盖，不加载跨期归档。
- `measure_depth` 已按单批共享盘口。跨决策按同一账户和当日唯一盘口身份延续余量，复用同一撮合及费用计算。

## 历史权重接入

意图、账簿、盘口都用当日交易所代码。深市创业板按六位 30 前缀识别，实际上市与可交易状态由当日清单证明。300114 自 2025-02-17 起改用 302132。仅在估值或权重原件确实按新码统一存储时，分别显式传入 `marks_space="rq_normalized"` 或 `code_space="rq_normalized"`。同一批禁止混用。换码前的权重在覆盖期内可按同一证券衔接，交易所报价仍须按当日代码独立提供。

`coverage.audit_coverage(requests, lookup)` 逐个消费预期的 `(index, (date, ns))`，包括零申请日。每项返回覆盖记录与可直接传给同刻 `compare` 的 Release。仅 `covered` 有权重。其余状态为缺凭证 `missing`、超出可用期 `unavailable` 或证据无效 `invalid`。缺批不能从别的时点回填。

`lookup(index, at)` 返回该时点对应批次的签收元数据或 None。接口样例见 [合成交接](./__main__.py) 和 [审计用例](./test_coverage.py)。上游在源端限定开发期并证明批次选择、时间戳和来源，审计器验证这些字段的完整性、时序以及单批载荷与哈希的一致性。

| 字段 | 约定 |
|---|---|
| machine、path、sha256、read | 本机或服务器标识、物理路径、独立签收的单批 JSON 字节摘要、无参数读取函数。日期及清单核对通过后才调用。路径和逐证券记录留在原机。 |
| index、snapshot、expected_count | 指数标识、快照日期、由成分凭证独立给出的预期只数 |
| published、received、effective、valid_through | 成分和权重共同可用的发布、实收、生效时点，以及当时已知的有效截止日。日期使用 Python date，时点使用日期和日内纳秒组成的元组。 |
| code_space、weight_unit | exchange 或 rq_normalized，fraction 或 percent |

单批 JSON 包含 `index`、ISO 格式的 `date`、独立成分列表 `members` 和权重列表 `data`。名称形如 `300114.XSHE`，权重行含 `order_book_id` 和 `weight`。成分和权重须为同一代码口径。权重总和换算为比例后与 1 相差至多半个十亿分位，仅对量化尾差按最大余数分配。更大的舍入差异会标记无效，须另核来源精度。

## 跨决策盘口

同一场景使用一次 `measure_sequence([(frozen, books), ...])`。同刻申请合批，决策时间严格递增，模型和账户集合固定。每批给出时间窗内完整的候选盘口。不同账户独立消耗，以交易日、交易所、代码、方向和事件纳秒识别同一侧深度。重传沿用余量，事件键与档位冲突或同一实收键对应多个事件时拒绝继续。调用方须保证该事件键唯一。

连续账簿在每批提供当时已扣除在途申请的余额。后续盘口的测算结果不得提前写入账簿。断点按当日首批重放，逐批独立调用 `measure_depth` 会重置余量。合成回执的 `handoff` 同时记录权重覆盖和两次决策对 235 股深度的分配。


## 日切取证的函数复用评核

| 入口 | 复用决定 |
|---|---|
| `scripts/audit_csi2000_pit.py::schedule` | 复用上个交易日截止、完整新名单才允许跟随的规则。新入口独立记录严格凭证和假设结果，逐日核对生效和候选替换日期。 |
| `scripts/audit_base_position_events.py::events/verified_weights` | 逐日对照新增、剔除、权重错配。历史事件文件是单日字典，按受限日期和 Git 对象校验，不能证明发布、接收及字典生成前的唯一性。跨期汇总不进入读取路径。 |
| `scripts/probe_baseline_base_position.py::main`、`scripts/freeze_n05_membership.py::freeze` | 使用日频 index_weights_ex 表。独立成分名单只接受签收日片。仅发单日查询，不加载混期成分、月表或调用旧脚本。源端创建时间单列。 |
| `algobench.anchors.rqdata_network::load_paced_client`、`rqdata_minute_dataset::quota_remaining` | 复用 quota_remaining，按项目日历限制请求。load_paced_client 会替换 SDK 套接字工厂，单日入口只用公开初始化和非交易时段串行预算。 |
| `coverage._weights`、`_exchange_stock` | 复用带总和门槛的精度转换和日期代码核对。诊断假设永不合成 Release 时间戳。 |

### 单日覆盖核对的复用决定

| 入口 | 复用范围 |
|---|---|
| `day_source._guard/_legacy/read_day` | 对锁定的单日档逐份先验日期与对象身份。原值用十进制累加，字典去重前的情况无法追溯。 |
| `daily._identity/_match`、`audit_csi2000_weight_recovery.weight_coverage` | 沿用跨日证券身份与沪深集合差。按市场分别列出原值和缺失，不把沪深齐备推断为全指数齐备。 |
| `daily.run_window/_clocks`、`coverage._weights` | 两条决策路径共用名单和原值检查。只在通过后量化，原值摘要在量化前独立生成。 |
| `day_source.rq_slice/commit_bytes` | 保留等起止日请求及原子回读。匿名摘要仅保留核对所需的结构、日期、统计和摘要。单日验证沿用单进程 Python，无面板或计算热循环。 |

### 单日接口复用评核

| 函数 | 复用范围与边界 |
|---|---|
| `day_source.read_day/_legacy/commit_bytes` | 按种类优先使用锁定单日档与独立分区。按日、按类记请求状态，已签收的响应重入时直接回读。 |
| `day_source.rq_slice/RQSource` | 复用权重表日期与字段核验。成分范围接口依赖全量交易日历，排除该路径。单日参数和公共初始化、代码解析、配额调用分别核对。 |
| `daily.run_window/anonymous`、`quality._match` | 复用原值、独立名单、严格及前日目标的判断。一个来源受阻时另一个来源仍单独核对。仅统计零值证券在相邻已知日片中的状态，不以权重键推定成分。 |

### 三日取证入口

`daily.run_window(window, load)` 核对中证 2000，使用相邻四个交易日。首日提供成分差分和前一交易日权重，后三天逐日检查。每个窗口从独立初始化开始。已有单日文件的时间和来源完整性由上游签收，运行结果只覆盖所列日期。

| window | 预热日 | 三个核对日 |
|---|---|---|
| rename | 2025-02-13 | 02-14、02-17、02-18 |
| june | 2025-06-12 | 06-13、06-16、06-17 |
| december | 2024-12-12 | 12-13、12-16、12-17 |

从仓库根目录执行合成检查。相同命令重入时，读取已签收的日片并逐字节比对汇总。

```powershell
python -B -m research.t0_index_alpha.capacity.daily --mode synthetic --window june --output D:/DevCache/tmp/sirui/t0ia-capacity-w3
```

后续真实核验在主控分配的服务器工作区运行，按项目 guard 和资源准入规约执行。设好独立的 CACHE、OUT 目录，使用已核实的研究环境。先用 offline 清点。rq 模式只对缺件取数，需要已有的授权配置和本轮分配的带宽，命令中的 RATE 为每秒字节数。两台机合计遵守交易时段限速。配置及证券级明细留在原机。

```bash
export PYTHONPATH="$PWD/因子/algobench/src:$PWD/lv2_snapshot_workspace/src:$PYTHONPATH"
python -B -m research.t0_index_alpha.capacity.daily --window june --mode offline --cache "$CACHE" --output "$OUT/preflight"
python -B -m research.t0_index_alpha.capacity.daily --window june --mode rq --rate "$RATE" --cache "$CACHE" --output "$OUT/probe"
```

- 先按 `CACHE/932000.INDX/YYYY-MM-DD/{members|weights}.<sha256>.json` 查单日文件。文件摘要覆盖原始字节。多个版本、错日、错指数或摘要冲突均停止。不同取证批次使用新的输出目录。临时文件不计入签收。
- 公共字段为 index、date、kind、provider、code_space。成分片提供 members。独立签收需给出 coverage_scope（shsz 或 full_index）、正整数 expected_count 和 coverage_proof_sha256，凭证必须独立于日片。缺项时只计观察值。权重片提供 weight_unit 和 data，格式同上。两类文件各自提供 published、received、effective、valid_through、clock_proof_sha256，时点为 ISO 日期与日内纳秒组成的数组。凭证摘要指向上游已核原件，入口校验摘要格式、单日文件身份和时序，不代替上游核证。
- 若无独立权重片，按开发期内 12 个明确日期和仓库锁定的 Git blob 标识查单日事件权重。只在命中指定交易日时解码。旧字典仅支持诊断。缺权重时，rq 模式仅用相同起止日请求 index_weights_ex。供应商日度权重可能含自算值。月频 index_weights 未接入这条日频分支。查询时间和成分创建时间单列，均不写入历史发布或实收字段。
- `sources` 记录每日响应与当日名单的事后核对。四日口径分别统计非空日、完整匹配日和不同权重值数量。三日 `coverage` 按严格版和假设版各自的可用天数统计，未通过的日期照列。缺失或不支持的证券、权重为零、合计不合格均不补值。
- `strict` 要求成分与权重分别有发布、实收、有效期和来源凭证。约定开盘集合竞价结束前（09:25 前）已收，09:30 已生效。当天快照时间证据不足时，只检查有凭证明示仍有效的前日快照。单日 SDK 回应本身缺少历史实收证明。
- `prior_day` 单列研究假设，当天生效的名单和前一交易日接口权重在开盘前已知。即使当日事后权重完整，也不得倒填到当日。换码按同一证券比较。成分变动与候选替换分别记在 effective_date 和 candidate_open。新权重未齐时保留上次目标身份，未解决的调样列入 pending_events。候选开盘仅表示证据条件满足，实际可执行性、股数和交割由账簿核对。


### 六月单日接口范围

仅在获准的 wenjie 机位执行上述 rq 命令。核对本人原生配置属主、普通文件和 0600 后，仅在受控子进程按服务器规约加载。先确认项目环境、任务锁和执行窗口。先验配额，每个请求至少保留 2 MiB，按该预算和 RATE 预留串行间隔。交易日 08:45 至 15:00 暂停此入口。SDK 或连接模块摘要改变时停止实取。

- 核验的 rqdatac 3.5.3.1 公开 `init(lazy=True, auto_load_plugins=False)` 不加载插件，不走非惰性初始化的全日历查询。许可证检查和 `user.get_quota` 只查询账户配额。标准线程连接转发公开接口的方法和参数。SDK 及连接模块身份随日片记录。
- `index_components` 的 date 和范围两条路径都经 ensure_order_book_id 到 all_obid_type_list，无日期条件。范围路径还经 get_trading_dates_in_type 到 get_all_trading_dates。月频 index_weights 也用全量代码解析。上述接口均不调用。成员和权重独立验收。
- `index_weights_ex` 使用本地 EX_WEIGHTS_INDEXES 和日期格式转换。date 路径将权重写入字典再返回序列。等起止日路径向服务端传入同一日期两次，返回按日期和证券索引的表，保留重复行。按日校验表后原样保存。接口说明以月末成分自算，并在调样阶段结合 ETF 申赎清单，不能据此证明某行的零值成因或官方权重。
- `weights.request` 在请求前独占登记。存在登记且缺有效日片时不自动补发。额度不足或预检失败保留缺证，已签收的日片仍可读取。相同缓存和输出目录重入时不重复请求已签收数据。
- `june16` 仅作事后核对，按同一证券统计 6 月 16 日零值在 12、13、17 日权重表中的原值状态。added_keys 和 removed_keys 均以 16 日相对参照日计算。没有独立名单或供应商解释时，新增键、零值与总量差额均不能证明调样原因。

### 原值、覆盖与匿名回执

```powershell
python -B -m research.t0_index_alpha.capacity.events --output "$task/events"
python -B -m research.t0_index_alpha.capacity.daily --window june --mode offline --cache "$task/cache" --output "$task/offline"
```

- `events.publish_events` 只查锁定的 12 个开发日，逐日读前检查，输出 `events-anonymous.json`。缺档仍保留该日。字典内可核重复键，生成字典之前的重复数未知。
- `daily_check` 不依赖成分片。rows、duplicates、positive、zero、negative、invalid、raw_sum 按原值统计。非有限值或缺值令原始合计与差额为空，finite_sum 单列。raw_gap 为单位目标减原值合计，fraction 对应 1，percent 对应 100。sum_within_tolerance 只检查合计与目标的相对偏差是否在半个十亿分位内。差额没有市场归属，不按占比补足。
- `roster_valid` 表示名单可解析、无重复且非空。独立范围由 `roster_check.scope` 表示。凭证必须来自上游独立核对的当日覆盖资料，不能指向名单或所比权重文件本身。此处只校验声明、摘要格式、文件身份及数量，凭证内容仍由上游签收。没有证明时即使名单与权重集合相等，完整性也为空。
- `markets.shsz` 和 `markets.other` 分别核对沪深和其他市场。缺名单时差集为空值。complete 与 full_index_complete 只表示范围内名单与权重键是否一一对应，原值质量和决策许可另判。即使其他市场齐全，本模块也不能给沪深账户分配其他市场权重。
- 两条目标路径都要求独立全指数凭证、可支持的证券、名单逐一匹配、单位有依据、权重全部为正且通过合计和精度检查。严格路径另核两类历史时点。前日路径只假设当日生效名单和前一交易日权重已知。单日旧字典只用于原值核对。

`probe_baseline_base_position.py` 的单日 date 调用以索引和值生成字典。等起止日调用使用 reset_index 后的 order_book_id 与 weight，日期字段按 `audit_csi2000_weight_recovery.indexed` 校验。成分按 `freeze_n05_membership.freeze` 的日期到名单及创建时间映射核对。入口校验返回日期、字段长度和行数，拒绝混日或无日期表。开发日字典合计接近 1，支持按 fraction 做诊断。原生接口与旧字典的单位依据默认标记为 project_assumption，不据合计自动切换单位。原生权重如经上游签收，应在独立日片中明确 weight_unit、weight_unit_basis=declared 和 unit_proof_sha256。

`publish_window` 保留原返回路径，同时写出 `<window>-<mode>-anonymous.json`。对外仅使用匿名汇总及其 SHA-256。响应结构、请求与返回日、数字版本号、创建时间是否存在、查询时刻、配额变化量、凭证摘要与历史时点分列。机器名、目录、配额余额及证券明细留在原机。空结果与未取到的单日档均只记缺证。


### 同日两种返回结构的对照

当锁定的 6 月 16 日字典缺其他市场、相邻日表却出现其他市场时，用独立输出目录在上述六月 rq 命令后增加 `--compare-archive`。复用原缓存内已经签收的等起止日日片，仅补缺失的同日表。按 `_legacy` 的锁定身份回读旧字典，用 `quality.compare_archive` 复用证券身份和原值解析，核对交集、差集、零值及按比例单位假设计算的残差。SDK 的 may_trim_bjse 对按证券索引的序列和按日期在前的双层索引表有不同过滤条件。逐项相符可解释两份响应的数值差异，仍需独立资料确认历史设置、调样名单和零权重原因。


### 前一交易日模拟金额的复用评核

| 函数 | 复用范围 |
|---|---|
| `day_source.read_day/RQSource/rq_slice` | 完整复用单日校验、同日请求、配额与限速、请求占位及缓存摘要。九月入口独立锁定四个权重日，不调用成分或日历接口。 |
| `quality._match/_identity/_value` 和 `daily._clocks` | 复用日期代码、原值分布、名单缺口和时点核查。正式资格保持关闭，前日可得和比例单位仅为模拟假设。 |
| `capacity._allocate/_lot` | 沿用整数分向下取整。原值直接乘现货预算，不通过要求齐全且总量合格的 Release。缺少已签收的前收盘价与账簿时不推股数或库存。 |
| `day_source.commit_bytes/encode` | 按决策日独立提交、摘要绑定和回读。单日接口只核指定日及对应前日，不读取未来日片。 |

仅适用 2024 年 9 月 24 至 30 日。按[上交所年度休市表](https://www.sse.com.cn/disclosure/dealinstruc/closed/c/c_20231226_5733941.shtml)及 9 月 19 日[沪市公告](https://www.sse.com.cn/disclosure/announcement/general/c/c_20240919_10762012.shtml)、[深市通知](https://www.szse.cn/disclosure/notice/t20240919_609420.html)核对，28、29 日均为周末休市。逐日回退并与固定日期对照。


### 九月前日权重金额与 join 读取

仅在已授权环境和项目 guard 内执行。先核查单日缓存。实取沿用公开 `index_weights_ex` 的双端同日请求、SDK 身份检查、非交易时段串行预算和逐次配额门槛。仅查询 932000.INDX 的 2024-09-24、25、26、27 日权重。重复使用同一输出目录会逐字节核对，缺件补齐后使用新输出目录。

```bash
python -B -m research.t0_index_alpha.capacity.prior --mode offline --cache "$R/cache" --output "$R/check"
python -B -m research.t0_index_alpha.capacity.prior --mode rq --cache "$R/cache" --rate 625000 --output "$R/prior"
```

- `prior.simulate_prior(decision, load)` 仅向 load 传入 T−1 交易日。25、26、27、30 日分别对应 24、25、26、27 日。按比例单位、前日权重开盘前已知进行研究模拟。无独立成分名单、正式发布与实收凭证时，`formal_eligible` 固定为 false。下载时间只证明本次取证时间。
- 1 亿元中现货预算 9,700 万元。保留原值，沪深每股目标按证券分别向下取整至分。未配置的其他市场金额、原值相对 1 的缺口或超额、取整尾差分别记录。现金等于 300 万元加其他市场金额、加缺口、减超额、加取整尾差。沪深原值合计超过 1 时整日不分配，保留诊断。零权重保留零金额。无可验证的单日前收盘价和实际交割记录，库存为 null。
- `prior-anonymous.json` 记录逐日分区摘要与市场级统计。逐股目标只保存在原机 `<output>/932000.INDX/<决策日>/amounts.json`。join 使用主控签收的当日 target_sha256，调用 `prior.load_for_join(output, decision, expected_sha256)`，decision 为 datetime.date。只读该日分区，返回 `amounts_fen[(交易所,六位证券码)]`、cash_fen、asof、weight_sha256、inventory 和 formal_eligible。摘要不符或当日分配不可用时拒绝读取。金额仅用于全市场信号冻结后的底仓诊断，不作为可卖库存。


### 前日未复权收盘与模拟股数的复用评核

| 函数 | 复用决定 |
|---|---|
| `prior.previous_day/load_for_join` | 只按已签收决策日摘要读取一片，并返回其中的原始权重。重验权重、目标分及现金。 |
| `algobench.anchors.l1_io.fetch_l1_day/read_l1_day_page` | 分日分市场，使用项目账户共享 SQL 工位、交易窗口、限行限字节及超预算二分。只投影 order_book_id、date、close、volume、total_turnover，按页核对身份和覆盖。 |
| `l1_fetch.build_daily_price/build_adjusted_daily` | 取前一交易日原始 close，复权计算为独立路径。保留零量和缺失诊断。用成交额除股数检查元价量级，不将成交均价代入。 |
| `capacity._board/_lot` | 按[交易规则](../../../docs/trading-rules.md)使用项目限价单最小数量、步长和单笔上限。股数表示单次模拟初始化可容纳的数量，未计成交与费用。 |
| `day_source.commit_bytes/encode` | 按前日与市场签收不可变日片，计算阶段仅复读缓存。部分作业失败时重用已签收页组。 |


### 前日库存快照与读取

仅在已核验的服务器临时检出、项目环境与单重 guard 内执行。R 是本次专属目录。工程门首次允许加 `--fetch`，复验和再次发布省略此参数即可强制离线。

```bash
python -B -m research.t0_index_alpha.capacity.inventory \
  --prior /tmp/wenjie-t0ia-capacity-w8/prior \
  --cache "$R/anchors/raw/reference" --output "$R/inventory"
```

- 只核对 2024 年 9 月 24、25、26、27 日。每市逐日检查请求区间覆盖、页内外日期与证券唯一性。区间内其他后缀不参与匹配。分页完整仅说明查询覆盖，不证明供应商已发布完整成分或历史时点已实收。批次时间仅用于追踪本次采集。
- `inventory-anonymous.json` 按决策日列出分市覆盖、现金、来源摘要和 `inventory_sha256`。机内调用 `inventory.load_inventory(output, decision, inventory_sha256, initialize=False)`，decision 为 datetime.date。只读对应决策日 `932000.INDX/<决策日>/inventory.json`，返回逐股 positions 与 cash_fen。仅 9 月 25 日可传 initialize=True，连续账户此后需从账簿承接，其他快照只供独立诊断。
- 以权重及该日收盘于下一交易日前可得为研究假设。收盘价须落在整分价位，保留原值，仅容许报价浮点表示的 2 ULP 尾差（最多 1e-8 分），逐市记录 tick_adjusted 数量。成交均价需在收盘价的 0.5 至 2 倍内，超出仅标记单位待核。缺价、零量、代码错市、成交数据不全、单位待核时，该项目标全留现金。每项模拟金额加残差等于原目标，整户模拟金额加现金等于 1 亿元。
- 零量不证明全天停牌，instrument_daily 的上市状态不能证明可交易。停牌、跨日公司行动、历史实收和真实可卖股数缺独立证据，分别保留未知，正式资格关闭。模拟库存不包含建仓成交、手续费或结算记录。


### 固定股数估值的函数复用评核

| 入口 | 取用范围 |
|---|---|
| `inventory.load_inventory`、`prior.previous_day` | 四份已锁库存各自做现金诊断，连续账户只读首份初始化。独立用整数除法核对限价单上限、起点、步长及金额。 |
| `close_pages.read_partition/check_pages`、`l1_io.fetch_l1_day` | 复用 25、26、27 日已签收的未复权收盘，30 日单独投影 close。四日分别投影 daily_bar 的 prev_close、limit_up、limit_down 与 adjustment_factor 的 ex_cum_factor。逐页检查完整性，分用途签收与重入。 |
| `inventory._tick`、`day_source.commit_bytes` | 元价整分校验、原子写入与原样回读。逐日保存分子金额与净值分母，避免权重取整损失。 |
| `l1_fetch.build_adjusted_daily`、`sse_reference` | 前者需要历史累计因子，后者以当日量识别停牌，两者均不用于事前参考或交易资格。单日因子仅作日终行动线索，缺行也不证明无行动。 |


在专属服务器目录用同一套 guard 参数运行，工程门给命令加 `--fetch` 并指定独立输出目录。后续复验只读已签收缓存。

```bash
R=/tmp/wenjie-t0ia-capacity-w10
python -B -m research.t0_index_alpha.capacity.valuation \
  --old /tmp/wenjie-t0ia-capacity-w9 \
  --cache "$R/anchors/raw/reference" --output "$R/valuation"
```

从独立签收的 `valuation-anonymous.json` 取得相应 SHA。root 指向输出目录，day 为 datetime.date。各接口只读指定的一个文件，按市场与六位代码关联，禁止用日终结果过滤当日预测或订单。

| 接口 | 内容 |
|---|---|
| `valuation.load_initial(root, initial_sha256)` | 仅 9 月 25 日启动。rows 包含 24 日模拟成本、原权重、股数与未配置项目，现金随账户继承。 |
| `valuation.load_reference(root, day, reference_sha256)` | 假设当日前收及涨跌停可见，valid_prices 仅检查价位顺序。没有实收时点，停牌和交易资格均未知。 |
| `valuation.load_end(root, day, end_sha256)` | 日终原价、股数、成本、收盘市值与前收差额。每股权重按 market_value_fen / nav_fen 表示，现金同分母。持股缺价时市值与净值留空，禁止回填。 |

逐股股数乘以申报前收减昨日原收的差额为 reference_gap_fen，乘以今收减申报前收的差额为 from_reference_fen。两项相加等于 price_change_fen。价格差不推定为公司行动或交易收益。缺独立凭证时始终关闭正式资格。snapshot_audits 的四份快照单独核对权重留现、整手残余、起点、上限与零量，不参与连续估值。

### 交易所代码生效日与名单复用评核

| 函数 | 决定 |
|---|---|
| `base.reference.reference`、`base.wenjie_roster` 的有序名单摘要 | 核对上游五字段、逐日文件、来源和原始有序数组的紧凑 JSON 摘要。不重新抽取证券主档。 |
| `exec.prior_session_reference.universe`、`join.agreement_feed.batch` | 保持全量原始流的日期、市场、代码、决策时刻和顺序约束。当前分支独立实现同等校验，避免引入成交回放依赖。子名单不能充当原始流校验模板。 |
| `capacity._exchange_stock`、`_board` | 复用交易所生效日校验。仅[有证据的同一证券换码](../../../reports/2026-11/2026-11-04-model-szse344-labels-v2b-v3.md#L119)允许排除同时出现的错期别名。保留有效码对应原行，不走源端规范化路径。 |
| `prior.previous_day`、`valuation.load_initial`、`day_source.commit_bytes` | 在读取前锁日期。独立核对首日底仓在子名单中的覆盖。不可变日片原子签收，重入逐字节核对。 |

### 四日原始名单与有效代码

- `capacity.usable_codes(day: datetime.date, codes: list[str] | tuple[str, ...]) -> tuple[str, ...]`。传入已验证交易日和升序唯一的六位 ASCII 代码。输入是交易所空间的原始序列。只在已知新旧码同时存在时去掉错期码。只出现错期码则报错。纯函数做日期范围、周末和结构校验，交易日映射及具体成员身份由签收层验证。
- `capacity.roster.load_usable(parent, root, day, expected_sha256) -> tuple[str, ...]`。parent 为 base 原始 universe 目录，root 为子名单目录。调用前从可信外部回执取得对应日期的子文件 sha256。只核当日父文件、来源身份、有序代码摘要及子文件，返回按原顺序保留的有效代码。
- join 保持 `prior.universe` 对父文件的校验，给 `agreement_feed.batch` 传父名单。用 `roster.bind_batch(day, parent_codes, decision_ns, rows) -> tuple[dict, ...]` 包住限于一个决策时刻的 batch。不得传跨时刻迭代器。先校验全部原始键，再交付子集原行供排名、分母或决策使用。后续成交核对仍按完整父键流读。factor/model 计算分位数和有效样本前应用同一有序子集。任何阶段都不得把错期码的行情、分数或库存转给有效码。
- 只读验收首日初始化的全部目标及正持股覆盖。无盘前实收证明，交易资格关闭。匿名回执 `roster-anonymous.json` 记录父子文件 SHA、代码数组 SHA、日期化 SHA、签收依据与异常计数。后者的日期化签名为 UTF-8 紧凑 JSON 数组 `[schema, date, prior_date, parent_sha256, codes]` 的 SHA-256。日片不能替换原始名单。

在专属临时检出及项目 guard 内运行，离线复验可重用输出目录。

```bash
python -B -m research.t0_index_alpha.capacity.roster \
 --parent /tmp/wenjie-t0ia-base-w7/reference-9e8a3b99ed87/universe \
 --valuation /tmp/wenjie-t0ia-capacity-w10/valuation \
 --output /tmp/wenjie-t0ia-capacity-w11/usable
```

## 开发期逐日库存输入

| 入口 | 复用决定和边界 |
|---|---|
| 305adb265 的 sz_native/prepare_sz.py 中 stock_days、day_project | 复用深市投影单日布局和键列摘要。stock_days 整读历史名单、沿用旧价并用成员标志生成等权，不能作为实收权重和可卖证明。禁止执行旧生产器。 |
| ed941d030907 的 model.factor_check.projected | 按同一轴和 NaN 口径验签。原入口固定四日并拼表，这里逐日只取 0、2、7、8、9 列，历史正权重仅计数。沪市必须另有独立日片。 |
| prior.previous_day、inventory.position、roster._select | 保持九月四日锁。新日历按原 308 日摘要校验。复用 usable_codes、_exchange_stock、inventory._tick、_lot，不用当日成交或收盘筛股。 |
| known_weights、Account、compare | 复用发布、实收、生效与独立名单校验以及整数分定仓口径。调仓差额只供账簿定单，只有签收结算能修改现金和股数。 |
| stream._settle、_check、Opening.seed | _settle 核对已结清的现货和父摘要，_check 核对当日原始凭证。首日 adapt 与 seed 用同一规则检查全部交收，再按停牌标志限制交易。完整未平仓、修复和备款由 ledger 独立维护。 |
| day_source.commit_bytes、_unique | 逐日原子提交匿名摘要，按原输入确定性重放已提交前缀并比对，不重复向账簿发单。 |

### 输入、缺件和交接

原日历取自 `base-w11-verified.json` 的 `calendar.txt`。起始日为 2024-07-01，首个前交易日为 2024-06-28，末日为 2025-09-30。按原文件日期加 LF 重建的 SHA-256 必须等于 `projection.CALENDAR`。不与四日入口共享日期白名单。

`projection.sources(root, pin)` 先验独立签收的 `manifest.json`。根字段为 `history`、`calendar_sha256`、`codes_sha256`、`days`，前三项分别锁定 `projection.HISTORY/CALENDAR/AXIS`。母轴 `codes.txt` 和 `joint-codes.txt` 必须同版。days 使用按序的 308 个 ISO 日期键，每项是原 `day_project` 的 day、rows、key_sha、column_sha 加 previous 和 opening_sha256。投影未获签收时该日写 null，只有开盘凭证缺失时 opening_sha256 写 null。不得拿待验文件自签或读取跨期表补缺。原版本入口位于 `因子/algobench/native/d5_twoway_ledger/sz_native/prepare_sz.py`，blob 为 `dc0d8b9c6013c38c5be366086bb809d7243a8159`。

| 本机未核的实物 | 对接约定与缺证处理 |
|---|---|
| 深市 `projection/YYYY-MM-DD.bin` 与 308 份按日列摘要 | 逐日检查 52 列头、严格递增索引、交易所原码及逐列 SHA。缺日记 projection。签收内容冲突直接终止。 |
| 两市 `opening/YYYY-MM-DD.json` | 每日独立事前包，含 day、previous、received、proofs、release、rows、ledger。received 是所有必需证据均已收到的当日时点。无包列出全套缺项。只有投影可报深市代理覆盖，不能推导正式名单。 |
| 独立成分与权重原件 | release 含 index、published、received、effective、valid_through、members 和 weights_ppb。只接受 932000.INDX 的交易所原码，成员与权重逐一相符，正整数十亿分比恰合十亿。拒绝零、缺口、等权代填和无证归一。 |
| 两市事前状态及价格依据 | rows 每行字段见 `stream.ROW`。上市日须早于当日，退市日为 null 或晚于当日。reference、previous_close 分别为当日前收和前交易日原收，价格均为元。因子必须为正。只接 action 为 none 且两价相符的情形，发生公司行动、未证换码结转或价差时报缺，不能猜测调整。已证停牌冻结需求。lot 为最小股数和步长，sellable 为停牌限制前独立签收的可卖股数。 |
| 首日持仓、后续净变动及真实可卖证明 | 首日 ledger 仅含 cash_fen 和 shares，按前收逐分核一亿元。初始持股须全部可交收。此后仅接前日已结清现货账簿的 parent_sha256、changes、cash_delta_fen。parent_sha256 是前次 `Carry.digest`，净变动须含成本。未结腿、锁款、保证金或公司行动待处理时不得签发该简化结算。断链后禁止重新初始化。 |

时点为 `[ISO日期, 北京时间午夜起纳秒]`，证券为 `[XSHG或XSHE, 六位代码字符串]`，权重与股数列表均按 `[证券, 整数]` 配对。proofs 按 `stream.PROOFS` 列出各原件 SHA-256。上游须逐日独立验真并签收单日包与清单，适配器验证签收绑定、字段和跨日恒等式，不能鉴定上游凭证真伪。完整合成结构见 `test_stream.opening`。

`stream.iter_inputs(root: Path, pin: str, days: int, ns: int)` 顺序返回 `(Opening, report)`。已持有签收单日材料的调用方也可逐日调用 `adapt(day, ns, packet, project, prior)`，project 由 `projection.projected` 提供，prior 只接上一日的 state。issues 非空不得交易。首日用 `ledger.account.Seed(**opening.seed())`，后续沿已有账簿结转。

- `state.held` 保留已结清账簿持股。`certified_sellable` 保留每日原始凭证。首日须逐股与持股完全相符，即使停牌也不能跳过部分交收和缺证检查。若来源只有停牌后的零可卖量，不能据此证明已全部交收。
- `account.sellable` 为当天实际可用于申请的股数。停牌时该股可卖量和 delta 均为零，持股、估值和现金照常结转。复牌重新验当日凭证。seed 只传所有权和估值，分配层必须另用 suspended 和 account.sellable 限制交易。

`price_limits()` 给出以六位代码为键的涨跌停价字典对，单位元。按日核对账簿与 state 股数、现金，不能再次入账净变动。

全市场信号冻结后才向分配层交付 account、release、marks 和 delta。marks 只有持仓与目标的前收参考，盘中调用 compare 时须另传覆盖全部申请和持仓的同期估值。`target_shares` 是净资产的 97% 按原权重分配后，以前收向下取整的目标股数，尚未应用整手和单笔上限。`delta` 是目标与持股差额经过整手、可卖余额、停牌及单笔上限约束后的单笔申请股数，买正卖负。账簿须再核现金、交易限制和成本。禁止把申请量写入持仓或视作成交。

### 复验和工程门

本机按仓库 Windows 测试规约运行。测试环境须含 pytest、psutil、numpy、pandas、pyarrow、pyyaml、scipy。合成负载输出在测试临时目录的 `test_synthetic_stream_budget0/synthetic-budget.json`，含测试进程峰值和 16 日适配耗时。首日停牌、复牌和重入验证另存于 `test_initial_suspension_resume0/suspension-receipt.json`。

```powershell
$env:PYTHONPATH = "$PWD;$PWD/因子/algobench/src"
$run = "D:/DevCache/tmp/sirui/capacity-" + [guid]::NewGuid().ToString('N')
python -B scripts/run_windows_pytest.py --log "$run/test.log" --timeout 300 -- research/t0_index_alpha/capacity -p no:cacheprovider -q --tb=short --basetemp "$run/work"
```

下列命令留给已获机位且完成环境、锁与容量核验的主控。ROOT 为只读单日材料目录，PIN 为独立清单摘要，OUT 为本轮新目录，NS 为锁定决策时点，TARGET 为预先确定的全期墙钟秒数目标。

```bash
python -B scripts/run_guarded.py --repo-root "$PWD" --name capacity-stream \
  --cpu-quota 1600% --memory-max 100G --memory-swap-max 0 \
  --manifest-out "$OUT/guard.json" --log "$OUT/gate.log" -- \
  python -B -m research.t0_index_alpha.capacity.stream --root "$ROOT" \
  --manifest-sha256 "$PIN" --output "$OUT/audit" --days 16 --decision-ns "$NS"
python -B scripts/verify_guard_efficiency.py --guard-json "$OUT/guard.json" \
  --mode pure_cpu --workers 1 --threads-per-worker 1 --memory-scaling streaming_bounded \
  --gate-memory-units 16 --full-memory-units 308 --gate-train-units 16 --full-train-units 308 \
  --target-wall-seconds "$TARGET" --has-stage-checkpoint --max-memory-gib 85 --out-json "$OUT/efficiency.json"
```

同参重入保留 audit，另给新的 guard 和 log 路径。日摘要含来源、父摘要、缺件计数和可用时的状态摘要。summary-16.json 中 ready 必须等于 16，缺证退出码 2。工程门与同版独立审阅通过后，全期只将天数改为 308 并使用新输出目录。工作集为固定大小的签收清单、代码轴、一日材料及结转状态。按实际 guard 另核含 tmpfs 的峰值和零 swap，超过三分钟交项目守护。

## 分时容量与已确认库存

| 固定入口 | 实际复用和边界 |
|---|---|
| ledger 7127e1d0f 的 Continuous.run_day、SettlementQueue.advance、view | 由账簿在 drive 内推进至决策刻。容量只读已确认账簿与可卖证明，交叉核对 view.old，不推进时间、不接触未来回报堆。 |
| DynamicT1RelayLedger.uncommitted_sellable_shares、_conservation_lhs_rhs | 按原股余额、待卖和买先退出预留核账。卖先备款取未平腿及待回报补差。自由现金已扣冻结，不再扣第二遍。 |
| capacity.known_weights、compare、measure_sequence | 仅接独立签收的有效权重及完整决策批。复用同批现金竞争、整手与跨批次盘口共享。历史等权代理、模拟股数、调仓申请均不能证明可成交量。 |
| ledger.run.digest、day_source.commit_bytes | 日终独立验签账簿订单和剩余腿，逐日按同一标价对账并原子重放。 |

### 签收与调用契约

`python -B -m research.t0_index_alpha.capacity.evidence --receipts "$R" --output "$OUT/evidence.json"` 只读锁定的匿名回执，R 为 t0-index-alpha-20261226 任务目录。逐项验摘要，按发布源单日请求的起止日和响应日复核，输出原机坐标、签名、原码对应检查、权重原值合计、前收差异和缺项。原机位置来自此前签收记录，未核当前可访问性。

原日历含 308 个决策日。前日轴的 12 个旧事件日和 8 个 SDK 日重合 1 日。仅按日期找候选片，缺 289 日。只接受同版 SDK 单日片时缺 300 日。配额估算按八次历史计数器差额均值乘 300，含零值和延迟归集，不能用作可用额度或上限。6 月 16 日两源在共同证券上也有差异。日片无法证明日频连续覆盖。汇总中代码格式合格不能证明历史原码，前收变动也不能证明公司行动。

1. 调用方逐日验签，先由 Continuous.run_day 校验开盘包和前一交易日承接。另需独立确认原码、原始单位、权重转换精确性、盘前发布实收以及持股和可卖凭证。proofs 包含 stream.PROOFS 及 opening、weight_unit、original_codes、clock、marks 的 SHA-256。opening 对应当日 opening_sha256。摘要只绑定已经验真的凭证，禁止由待测输入自签补资格。
2. 在 drive 内，调用方处理 `queue.advance(ns)` 的全部可见回报及同刻高优先级修复、平仓和底仓订单。全市场信号冻结后、发送同刻首笔开仓前调用一次 `intraday.freeze(queue, release, (day, ns), intents, marks, proofs)`。day 为 date，ns 为北京时间午夜起纳秒。使用 capacity.Intent 和 compare 的分价标记，source_sha256 与 ledger.Intent.source_hash 一致。同账户同刻全部开仓需求合批。返回帧仅留原机。逐股 stocks 给出本批指数内申请的真实输入权重（十亿分比）、已卖、待卖、买先退出预留、双向未平、卖先备款及剩余老股。未平股数用于解释，不能再从剩余老股扣除。缺逐股可卖证明只冻结受影响的申请。
3. 剩余股数按签收上限减累计卖出、待卖和买先预留，最低为零。停牌归零。另核期初股数等于累计卖出加仍在账老股。回补冻结包括已确认卖先腿和在途卖先补差，金额与账簿冻结总数一致。现金用可见自由余额向下取分，不计未回报卖款。申请受单笔手数和资金竞争约束，账户执行仍由 ledger 唯一负责。
4. 收盘后按日调用 `intraday.report(day, frames, books, body, expected, output)`。frames 按决策顺序，books 为对应的逐批 Book 列表，body 为同一账户当日 Continuous 的签收正文。expected 是上游独立锁定的 ledger、frames、books 摘要，序列化口径见 pins。空交易日也提供已签收正文和空列表。单账户单场景使用独立目录，重放时逐字节比对。禁止把日终报告用于该日分配。
5. 以开仓决策归属 11:20 前、11:20 起至午休、下午，按买先卖先分别计算需求、合规、成分、库存、资金、扫单、确认开仓、同日确认退出。各级股数乘同一决策标价计分，损失是相邻容量差额。退出缺口必须与日终同腿余股相符。缺资格或盘口证据的金额另列。全链损失加已退出金额等于需求。此前跨日腿仅在可用余额和冻结中体现，后续修复不冒充今日回转。时段峰值只描述采样时点。peak_old 只含本批有申请且签收齐全的成分，已卖、挂单、退出预留和 outstanding 未平腿覆盖整户，禁止跨时刻累加为可成交量。该报告不计算收益，也不证明全局上限。
6. 仅支持现行主动扫单。日终的被动订单、同键替换、超额成交或账簿与盘口不一致会拒绝该日核对。退出损失衡量未退出敞口。实际成交金额、损益、费用与尾部损失由账簿独立计量。

### 本机合成复验

在前述 Windows 测试依赖上加入 scikit-learn。固定版账簿只作只读导入，仓库未合并时必须提供该依赖，确认 test_intraday 全部运行且无跳过。以下命令在仓库根目录运行。

```powershell
$run = "D:/DevCache/tmp/sirui/capacity-" + [guid]::NewGuid().ToString('N')
New-Item -ItemType Directory -Path $run
git archive --format=zip --output "$run/ledger.zip" 7127e1d0f46e95e719b8ce94ccf3b6403ef911ec -- research/t0_index_alpha/ledger
$env:PYTHONPATH = "$PWD;$PWD/因子/algobench/src;$run/ledger.zip"
python -B scripts/run_windows_pytest.py --log "$run/test.log" --timeout 300 -- research/t0_index_alpha/capacity -p no:cacheprovider -q --tb=short --basetemp "$run/work"
python -B -m research.t0_index_alpha.capacity.evidence --receipts "$R" --output "$run/evidence.json"
```

预算样本为每日三个时段各 2,000 个合成申请，16 日逐日释放。仅测 freeze、report 与输出，未发送订单，不含源端生产、训练和交易回放。估算按相同批次数及行数外推，真实日内批次数、盘口量和未平腿数变化需重新实测。容量工作集随单日申请和盘口数量增长，不跨日累计。接入主控时按整条管线的实际内存模型和同版工程门验收。

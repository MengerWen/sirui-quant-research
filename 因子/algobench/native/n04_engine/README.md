# N04 离线结算引擎

本入口读取已签名的价格日、候选、规范化 L2 快照及 R02 固定母单，原生生成事件、母单、收盘持仓、日汇总和市场快照五张 Parquet 表。另有逐笔费用表及 SHA-256 收据。构建依赖 C++20、Apache Arrow 和 Parquet C++、OpenSSL Crypto、nlohmann JSON。仓库内自动查找现有 JSON 头文件，独立检出可用 `-DN04_JSON_INCLUDE_DIR` 指定安装位置。

## 构建和运行

```sh
cmake -S 因子/algobench/native/n04_engine -B .local-build/c2 -DCMAKE_BUILD_TYPE=Release
cmake --build .local-build/c2 --parallel 4
N04_ASSERT_NO_PYTHON=1 ctest --test-dir .local-build/c2 -V
.local-build/c2/n04_engine replay INPUT/manifest.json EXPECTED_MANIFEST_SHA256 NEW_OUTPUT
.local-build/c2/n04_engine verify NEW_OUTPUT EXPECTED_RECEIPT_SHA256
```

Windows 使用 `-G "Visual Studio 16 2019" -A x64` 配置 MSVC，通过 `--config Release` 构建及 `-C Release` 测试。Arrow 未安装 CMake 包时，可用 `-DN04_ARROW_ROOT` 指定原生库和头文件前缀，用 `-DOPENSSL_ROOT_DIR` 指定 OpenSSL。运行时的 `PATH` 只需系统目录和原生 DLL 所在目录。离线验收时设置 `N04_ASSERT_NO_PYTHON=1`，测试会检查 `PATH` 并执行回放、读回对账、重复回放和破坏性输入检测。

## 离线输入

`manifest.json` 使用 UTF-8 JSON。调用方从签收方取得清单 SHA-256，作为独立参数传入。清单中 `schema` 为 `n04-offline-input-v1`，`stock_pct` 为互不重复的股票配比数组，`exit_days` 为信号日至下一交易日的映射。信号日与前一信号的退出日使用独立窗口。清单 `artifacts` 对每个输入键记录 `bytes` 和 `sha256`。各文件与清单同目录，文件名固定。

| 输入键 | Parquet 内容 |
| --- | --- |
| `days` | 完整的 `date, code` 有序网格。所有日期的股票集合和顺序相同。两个键为字符串。 `factor, open, close, weight, reference, prev_close, morning_score, close_score` 为浮点。 `executable, member, retired` 为布尔。 |
| `market` | 按 `date` 分组的已规范化快照。 `date, code` 为字符串，`clock` 为北京时间日内纳秒的 int64。回放读取 `bid_price_1, bid_qty_1, ask_price_1, ask_qty_1, last_price, total_volume, total_turnover`。保留输入其余字段和行序。 |
| `r02` | 有信号日时提供。按 `date` 分组的已签 R02 上午 50 万元固定母单。包含字符串 `date, code, order_id, scenario`，int64 `side, start_ns, end_ns, target_shares, filled_shares`，浮点 `sizing_price, fill_amount`。每张单含三个 R02 成交情景。 |

`days` 的开收盘标记和调仓 `reference` 使用复权经济单位，`prev_close` 是策略的未复权前收，缺失时回退到当日开盘标记除以因子。调仓日的 `weight` 每股都有值，含零权重，首日给出初次调仓目标。其他日期的 `weight` 全为空。候选得分只在签收的信号日和该轮入选股票上非空。停牌、缺失和退市标记沿用上游 PIT 价格日合同。公司行动由复权因子的日变化驱动。

规范化快照可沿用冻结运行的 `market.parquet`。价格日和 R02 母单投影由已签上游数据提供。旧 `n04-p1-legacy-ledger-v1` 清单指向原上游，缺少这份价格日网格和 R02 投影，须由上游制备并签收后交给这个入口。

## 逐笔回放和复核

底仓先卖后买。策略买单预留本金和费用，卖单锁定可卖旧仓，回款在成交时进入现金。当日新仓次日解锁。 `opposite_twap` 使用对手一档、可见深度、三秒切片及一秒到达延迟，`interval_vwap` 使用到达后完整可观察区间。两种情景均用 10% 成交量上限。相同股票、时点、账户的并发订单共享成交量和相应盘口深度。九秒以上时钟缺口切断量差。行情缺证保留未成交订单和对应原因。

额外的 `costs.parquet` 按账户和事件序号标识每笔成交。 `execution_fee` 为 0.9 bp 基础费，`stamp_duty` 为卖出 5 bp，二者合并为冻结台账的 `fee`。 `slippage` 为方向 × 股数 ×（成交价 − 母单参考价），已通过成交价格体现在现金中。

回放完成后，独立审计从落盘 Parquet 重算账户和母单预留、逐笔现金和费用、旧仓与锁定仓、时窗、共享成交量、股票日仓位与账户日汇总。收据绑定输入清单、全部六个输出的字节数与 SHA-256、独立审计计数和 R02 对账结果。输出先写同级暂存目录，审计和回读后才发布到新目录。复核已交付的文件时，传入交付方提供的收据 SHA-256。

## 复用依据及验收范围

| 已有规则 | 本引擎处理 |
| --- | --- |
| `baseline_base_position.target_units`、`market_value`、`intraday_n04_ledger.base_target` | 保留经济单位换算、调仓资本、停牌递延和有仓估值。 |
| `intraday_execution_scenarios.tape_buckets`、`_quote`、`_released`、`replay` | 共享原生量差、盘口和释放逻辑。R02 的固定母单复算覆盖原三个情景，动态结算覆盖 N04 的两个账户成交情景。 |
| `intraday_n04_ledger.Ledger`、`execute`、`closing_positions`、冻结入口 `run_ledger` | 原生实现准入、成交、撤单、两类隔夜仓和账户汇总。单日用有序队列合并候选股快照，价格量差同一交易日预计算一次。日历和同账户事件按因果顺序执行，事件、母单和持仓按日写出。 |
| 历史 `verify_intraday_n04_ledger.cpp`，Git 检查点 `e81a20a98` | 复用 Arrow 表读取、现金和股数核对、母单归约及审计计数，加上逐单余额、逐股收盘回读和成本检查。 |

回归的合成样本覆盖 8 个交易日、4 支股票和 6 个账户，其中 3 个信号日及其次日有快照。样本包含共享额度、现金裁剪、旧仓不足、停牌递延、公司行动、退市、缺快照、缺对手盘和行情断档。基准为 `f9a2335dadce1fccc28468ba7ad60ab28b92233a` 的 `scripts/run_intraday_n04_ledger.py::run_ledger` 及 `scripts/verify_intraday_n04_ledger.py::verify`。直接比较五张表时，离散列和空值精确一致，浮点使用绝对误差 `2e-6`。CTest 将同一冻结参考的逐列内容和审计计数固化在原生测试内，避免回归时依赖 Python。Parquet 文件的 SHA-256 以各自实际写出的字节为准。没有运行历史 309 交易日签收载荷或服务器性能验收。

## 六轴入口

```sh
n04_engine simulate INPUT/manifest.json EXPECTED_MANIFEST_SHA256 config.json NEW_OUTPUT
n04_engine verify-v2 NEW_OUTPUT EXPECTED_RECEIPT_SHA256
```

`manifest.json` 的 `schema` 为 `n04-six-axis-input-v2`。`artifacts.days` 和 `artifacts.signals` 必填，`artifacts.regime` 和 `artifacts.futures` 可选。每项记录 `bytes`、小写 `sha256` 和相对于清单的 `path`。单表记录省略 `path` 时使用 `<键>.parquet`。顶层 `market_shards` 是有序记录数组，每片必须写明 `path`。引擎逐片用固定大小缓冲校验 SHA-256，再从同一个文件句柄按 Parquet 批次读取。调用方在运行期间应保持输入对象不可变。

| 文件 | 行和字段约定 |
| --- | --- |
| `days` | 按 `(date, code)` 有序且唯一。`date, code` 为字符串，`factor, open, close, prev_close, weight, reference` 为数值，`executable, member, retired` 为布尔。可带 `limit_up, limit_down`。有底仓调仓时当日 `weight` 全部非空，包含零权重。每个仍持有的代码当日须提供价格行。`open, close` 采用复权经济单位，`prev_close` 为适用于当日的未复权前收。因子、交易资格、退市状态、权重及涨跌停须在相应决策前已知。 |
| `signals` | 按 `(date, decision_ns, code)` 有序。用 `horizon_id, role` 区分同键的信号。角色为 `entry`、`exit`、`gate` 或 `calibration`。`score` 必填，可带 `alpha_bp, gate_prob, limit_price, snapshot_clock`。已结算样本填写 `settled_return`（小数收益率）、`label_available_date` 和 `label_available_at_ns`。推荐用 `calibration` 行传递历史得分和对应收益，行时钟是引擎读取该观察的决策时钟。`snapshot_clock` 填写时须等于严格早于截点的最新快照时钟。 |
| `market_shards` | 跨片整体按 `(date, code, clock)` 排序，单股时钟严格递增。同一日可以跨片，同一片可以跨日。含 `last_price, total_volume, total_turnover` 和 `bid_price_N, bid_qty_N, ask_price_N, ask_qty_N`。每片 Arrow schema 连续提供 1、5 或 10 档，累计成交量按股，累计成交额按元。 |
| `regime` | 每个配置开启宏观缩放的交易日提供一行。`date, prior_date, activity, volatility, crowding, benchmark_close`。前三个指标数值已在上游定标到 `[0,1]`，事前预算比例为 `activity × (1 - volatility) × (1 - crowding)`。基准收盘值可空，作为收盘报告数据。 |
| `futures` | 每个开对冲的交易日提供当日主比较合约一行。`date, contract, close, settle, multiplier, margin_rate, roll_cost_bp, is_roll_day`。换约日另给 `old_settle`，是旧合约当日结算价。移仓贴水及滑点合计填 `roll_cost_bp`，引擎另按两腿成交额收配置手续费。 |

`clock`、`decision_ns`、`snapshot_clock` 和 `label_available_at_ns` 为北京时间日内纳秒（Arrow `int64`）。标签须满足 `(label_available_date, label_available_at_ns) < (date, decision_ns)`。旧输入省略整列 `label_available_date` 时沿用同日标签语义。开仓校准仅使用已到达的标签，按 `horizon_id` 分模型。上游填写外部 `alpha_bp` 时，签收方需验证其训练与可用时钟。

`days` 可提供 `weight_<id>`、`index_liquidity_weight`、`market_liquidity_weight`。签名风险与容量字段包括 `risk_date, industry_id, log_mcap, adv_20d_yuan, barra_0..K, beta, historical_depth_shares, historical_participation`。其中 `industry_id` 支持 Arrow int32 或 int64，风格列从 0 连续编号。可选的签名清单 `trading_calendar` 从首个输入日前一交易日开始，覆盖所有应结算的交易日至最后可能到期日。提供日历时，风险和宏观数据的来源日期必须等于上一交易日，并据此记录 `expiry_date`。不提供日历时，`trading_day` 可显式给出市场交易日序号，否则按输入日期顺序编号。

### 配置与结算

```json
{
  "schema": "n04-six-axis-config-v2",
  "workers": 3,
  "emit_events": "full",
  "execution": {
    "window_ns": 60000000000,
    "latency_ns": 1000000000,
    "slice_ns": 3000000000,
    "participation": 0.10,
    "buy_lot": 100,
    "queue_level": 1,
    "limit_slippage_bp": 30
  },
  "accounts": [
    {"id": "cash", "capital": 100000000, "stock_pct": 0},
    {"id": "base50", "capital": 100000000, "stock_pct": 50, "base_decision_ns": 34200000000000}
  ]
}
```

`limit_slippage_bp` 默认不设，可叠加信号 `limit_price` 和交易所涨跌停。`accounts` 可覆盖公共 `execution` 并选择 `scenarios`；省略 `scenarios` 时运行全部三个情景。各账户情景是独立反事实，参与量和盘口按同账户情景内的股票、时点共享。日内订单以各决策为起点，按窗口和延迟撮合。决策时仍在执行的订单保留本金、费款与卖出股数的预留。卖出回款逐笔入账，新买入股票在下一价格日解锁。

- `pessimistic_sweep` 按对手盘价格优先次序逐档成交。`execution.level_depth_fraction` 默认 `1.0`，接受有限数值 `(0, 1]`。每档可成交深度为 `floor(displayed * level_depth_fraction)`。连续快照中，可成交余量随同价有效深度增加而补回，随有效深度下降而封顶。同价档位升降保留已消耗量。断档超过 9 秒后重新建盘。
- `neutral_vwap` 使用成交额与成交量之差计算桶 VWAP。三个情景共用逐股成交量桶与参与上限。区间桶左端须达到订单到达时刻，超过 9 秒的断档和超出相邻成交价 `[0.8, 1.2]` 包络的异常桶均无成交额度。
- `optimistic_queue` 在本方所选可用档挂单。仅价格方向相容的桶成交量可清除前排，再用剩余量和参与上限成交。首次挂单和价格切换后，等待起点晚于或等于挂单时刻的相容成交桶。

配置可在同一市场输入上声明多个对照账户。

| 轴 | 账户配置 |
| --- | --- |
| 1 底仓与期货 | `stock_pct` 从 0 到 100。`base_mode` 选 `index`、`index_liquidity` 或 `market_liquidity`。标准指数用 `index_weight_column` 选择签名权重列。流动性底仓优先采用对应签名权重，未提供时按上一交易日 ADV 取前 `liquidity_fraction` 并等权。各账户底仓基准按自身权重在调仓间漂移，日收益和累计净值写入 `daily`。`futures.hedge_ratio` 从 0 到 1，`futures.fee_bp` 按期货成交额收费。收盘使用签名结算价调对冲，次日盘中持续占用保证金。 |
| 2 横截面 | `allocation.mode` 选 `equal_weight`、`score_weight` 或 `residual_return_parity`。分数权重可选 `rank`、`softmax` 或 `power`，由 `temperature`、`exponent` 控制尺度。剩余收益率平价使用 100 股手数、`max_name_yuan`、`max_adv_fraction` 和 `min_net_bp`。佣金和卖出印花税分别由 `commission_bp` 和 `stamp_duty_bp` 配置，默认双边合计 6.8 bp。 |
| 3 日内资金 | `cash_pool` 选 `single_shot`、`round_quota` 或 `dynamic_pool`。轮配额 `round_quotas` 相对于已缩放机动袖套。`dynamic_pool` 以校准预期扣成本过阈值准入，逐笔卖出回款随后可用。`weak_to_strong` 需要旧股已可卖、原持股有最近已见预期收益，并且强弱增益覆盖买卖两侧摩擦。 |
| 4 撮合 | `scenarios` 选定上述三种撮合方式，可独立调整到达延迟、窗口长度、参与率、切片、挂单档与限价。 |
| 5 退出 | `exit_mode` 选 `same_stock_t0`、`cross_stock_replace`、`natural_multiday` 或 `active_reverse_exit`。`exit_decision_ns` 提供每日计划退出时钟。`holding_days` 决定多日到期日期，`exit_score_min` 控制对应 `horizon_id` 反向信号的提前退出。T0 使用同股旧底仓，余量挂到次日。跨股对冲优先同行业及同市值档，卖单先成交，再用已释放的净回款提交买单。 |
| 6 风控 | `risk.regime` 开启事前宏观缩放。`risk.industry_deviation` 和 `risk.barra_deviation` 使用以初始资本为分母的线性暴露，且对仍在途母单保留部分成交余量。以 `risk.drawdown_lookback` 和 `risk.drawdown_tiers` 配置滚动峰值和缩放阶梯，输入为上一收盘及更早账户净值。 |

剩余收益率平价优先使用决策时刻之前的最新盘口。`allocation.level_depth_fraction` 对事前冲击曲线的可见深度逐档折价并向下取整。省略或设为 `null` 时继承账户的 `execution.level_depth_fraction`，显式取值须为有限数值 `(0, 1]`。可用深度叠加由上一交易日画像上限截断的估算补充深度。通过 `historical_capacity_fraction`、`historical_marginal_bp` 设置额外深度和溢价。分配只看这一曲线，未来执行窗成交量只进入撮合。校准可配置 `buckets`、`min_samples`、`isotonic`。设置正数 `half_life_days` 开启日历日 EWMA，零代表扩张窗。水填充按边际价值排序，现金连续松弛给出上界，整数分支定界处理异价格手数和暴露约束。超过 `allocation.search_nodes` 就中止并报告未能证明最优，适合先在代表日检查搜索规模。

校准买单可配置 `allocation.alpha_limit_fraction`。它默认省略或为 `null`，显式取值须为有限数值 `(0, 1]`。引擎按事前买卖一中间价 `mid` 和门控后的预期收益计算净空间 `net_room_bp = alpha_bp * gate - fees_bp`，再用 `slip_bp = min(net_room_bp - min_net_bp, alpha_limit_fraction * net_room_bp)` 给出允许的滑点。买一与卖一须为正且买一低于卖一。允许滑点须为有限正数。`mid * (1 + slip_bp / 10000)` 与涨停价、`execution.limit_slippage_bp` 和信号 `limit_price` 共同限制买单最高价。冲击曲线按该上限截断可见档位和补充深度，资金预留覆盖该价格，撮合按同一订单限价执行。跨股替换和弱转强的校准买入腿沿用该规则。

输出采用同级 `.staging` 暂存、独立复核后原子发布。收据绑定输入清单、配置和产物字节，含复核结果及 Parquet 行数。`full` 写 `events`、`orders`、`positions`、`daily`、`lots`、`pit`。复核按 Parquet 批次串读，逐单重算本金、手续费、印花税及旧股/新股，使用逐笔盘口与量桶见证核对档位、共享深度及排队，按日重算保证金、期货盯市及已实现卖款支持的跨股买单。扫单事件的 `displayed` 保存原始显示量，`depth_before` 保存撮合前的折价余量。`verify-v2` 核对 `0 <= depth_before <= floor(displayed * execution.level_depth_fraction)`、成交股数及同侧同档共享深度扣减，并用 `orders` 中的上下限检查逐笔成交价。标签证据与原始行情的来源身份由签名输入负责。传入签收方的收据 SHA-256 可验证工件未被一并改写。`summary_only` 只写 `daily`，复核的粒度为账户日、净值与期货汇总。

### 四列统一标准成绩单

同一份签名输入声明四个账户。示例把事前可见深度折价固定为 50%，并对四列应用同一动态限价比例。四组 `daily` 汇总和 `orders`、`events` 明细可按账户对照。

| 参数 | 极端抢单 | 基准扫单 | 中性 VWAP | 乐观排队 |
| --- | --- | --- | --- | --- |
| 撮合 | `pessimistic_sweep` | `pessimistic_sweep` | `neutral_vwap` | `optimistic_queue` |
| 每档可吃比例 | 30% | 50% | — | — |
| 桶成交量参与率 | 5% | 10% | 10% | 10% |
| 事前可见深度比例 | 50% | 50% | 50% | 50% |
| 净空间让渡比例 | 50% | 50% | 50% | 50% |

```json
{
  "execution": {"participation": 0.10},
  "accounts": [
    {
      "id": "extreme", "scenarios": ["pessimistic_sweep"],
      "execution": {"level_depth_fraction": 0.30, "participation": 0.05},
      "allocation": {"mode": "residual_return_parity", "level_depth_fraction": 0.50, "alpha_limit_fraction": 0.50}
    },
    {
      "id": "baseline", "scenarios": ["pessimistic_sweep"],
      "execution": {"level_depth_fraction": 0.50},
      "allocation": {"mode": "residual_return_parity", "level_depth_fraction": 0.50, "alpha_limit_fraction": 0.50}
    },
    {
      "id": "vwap", "scenarios": ["neutral_vwap"],
      "allocation": {"mode": "residual_return_parity", "level_depth_fraction": 0.50, "alpha_limit_fraction": 0.50}
    },
    {
      "id": "queue", "scenarios": ["optimistic_queue"],
      "allocation": {"mode": "residual_return_parity", "level_depth_fraction": 0.50, "alpha_limit_fraction": 0.50}
    }
  ]
}
```

### 复用与接入

| 函数或入口 | M1 + M2 用法 |
| --- | --- |
| `tape_bucket`、`refresh`、`released_shares` | 复用 v1 的量差与整数切片。v2 调用 `refresh` 的折价重载，保存原始盘口并按价格继承余量。 |
| `impact_curve`、`prepare_entry` | 事前冲击曲线使用账户的分配深度比例。校准买单和替换买入腿经同一入口计算限价并预留资金。 |
| `queue_flow` | 从 v1 `fixed_orders` 共享 `ahead` 清除和 `ready` 检查。v2 匹配器为同一档位的并发订单维护共享排队。 |
| `Sum`、`TableWriter`、`publish` | 复用 v1 审计的补偿求和、原生落盘与原子发布。v2 使用批次刷盘和独立收据协议。 |
| `DayStreamReader::next`、`MarketDay::before`、`SettledLabel::before` | 扩展签名日读器和原生 PIT 边界，校准器与成交层分别访问事前快照和执行量桶。 |
| `OrderIntent`、`Matcher`、`AccountBook` | 分配器提交母单。撮合器管理有效时窗、档位、排队和共享成交量，账簿负责准入、成交及释放。 |
| `BatchStream::next`、`TableWriter::flush` | 复用有界 Parquet 读写，将独立账簿复核状态限制在当日母单和逐账户持仓。 |

### 60–80 代表日接入

从上游已签收输入选取研究日，在连续价格日历上标出这 60–80 天的入场信号。补齐持仓跨日区间的价格、到期和平仓行情、每日盯市及校准热身标签。持续持仓和期货盯市需要中间交易日，单独跳日的文件只适合独立日试算。准备一份 `accounts` 对照配置，以共用账户参数为基线，每个账户只变动一个待比较轴。用以下命令执行和验收完整账簿。

```json
{
  "workers": 4,
  "emit_events": "full",
  "accounts": [
    {
      "id": "equal",
      "stock_pct": 50,
      "cash_pool": "dynamic_pool",
      "exit_mode": "natural_multiday",
      "holding_days": 2,
      "allocation": {"mode": "equal_weight", "max_adv_fraction": 0.01}
    },
    {
      "id": "parity",
      "stock_pct": 50,
      "cash_pool": "dynamic_pool",
      "exit_mode": "natural_multiday",
      "holding_days": 2,
      "allocation": {"mode": "residual_return_parity", "max_adv_fraction": 0.01}
    }
  ]
}
```

这份 `comparison.json` 同时运行三种撮合情景，对比相同入场门槛下的等权和剩余收益率平价。参数值用于演示启动，研究值由各轴的对照实验确定。

```sh
n04_engine simulate signed-70d/manifest.json "$MANIFEST_SHA256" comparison.json run-70d
n04_engine verify-v2 run-70d "$RECEIPT_SHA256"
```

从 `simulate` 的 JSON 输出取得 `RECEIPT_SHA256`。按 `account, scenario, date` 对齐 `daily.parquet` 的账户净值、基准净值、成交与对冲数据。CTest 使用合成样本核对业务逻辑，真实样本吞吐、峰值内存和搜索规模在代表日独立验收。

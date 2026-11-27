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

## 六轴入口 M1 + M2

```sh
n04_engine simulate INPUT/manifest.json EXPECTED_MANIFEST_SHA256 config.json NEW_OUTPUT
```

`manifest.json` 的 `schema` 为 `n04-six-axis-input-v2`。`artifacts.days` 和 `artifacts.signals` 必填，`artifacts.regime` 和 `artifacts.futures` 可选。每项记录 `bytes`、小写 `sha256` 和相对于清单的 `path`。单表记录省略 `path` 时使用 `<键>.parquet`。顶层 `market_shards` 是有序记录数组，每片必须写明 `path`。引擎逐片用固定大小缓冲校验 SHA-256，再从同一个文件句柄按 Parquet 批次读取。调用方在运行期间应保持输入对象不可变。

| 文件 | 行和字段约定 |
| --- | --- |
| `days` | 按 `(date, code)` 有序且唯一。`date, code` 为字符串，`factor, open, close, prev_close, weight, reference` 为数值，`executable, member, retired` 为布尔。可带 `limit_up, limit_down`。有底仓调仓时当日 `weight` 全部非空，包含零权重。每个仍持有的代码当日须提供价格行。`open, close` 采用复权经济单位，`prev_close` 为适用于当日的未复权前收。因子、交易资格、退市状态、权重及涨跌停须在相应决策前已知。 |
| `signals` | 按 `(date, decision_ns, code)` 有序。`horizon_id, role` 区分同键的信号，`role` 为 `entry`、`exit` 或 `gate`。`score` 必填。可带 `alpha_bp, gate_prob, limit_price, snapshot_clock`。`settled_return, label_available_at_ns` 成对存在或为空。`snapshot_clock` 是调用方提供的 PIT 盘口证据，填写时须等于严格早于截点的最新快照时钟。`gate` 和校准字段已解析，留给后续分配器。 |
| `market_shards` | 跨片整体按 `(date, code, clock)` 排序，单股时钟严格递增。同一日可以跨片，同一片可以跨日。含 `last_price, total_volume, total_turnover` 和 `bid_price_N, bid_qty_N, ask_price_N, ask_qty_N`。每片 Arrow schema 连续提供 1、5 或 10 档，累计成交量按股，累计成交额按元。 |
| `regime`、`futures` | 可选签名 Parquet。M1 + M2 验证文件身份，对应的配置和业务计算留待后续里程碑。 |

`clock`、`decision_ns`、`snapshot_clock` 和 `label_available_at_ns` 均为同一交易日北京时间日内纳秒（Arrow `int64`）。决策读取 `clock < decision_ns` 的盘口和已经入账的成交回款。可用标签必须满足 `label_available_at_ns < decision_ns`。事前成交价缺失时允许用 `prev_close`。开收盘标记和执行窗量价不进入订单尺寸。跨日标签校准需在后续阶段引入带交易日期的结算时间。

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

- `pessimistic_sweep` 按对手盘价格优先次序逐档成交。在连续快照中，已吃掉的深度仅随同价档显示量增量补回。超过 9 秒时重新建盘。
- `neutral_vwap` 使用成交额与成交量之差计算桶 VWAP。三个情景共用逐股成交量桶与参与上限。区间桶左端须达到订单到达时刻，超过 9 秒的断档和超出相邻成交价 `[0.8, 1.2]` 包络的异常桶均无成交额度。
- `optimistic_queue` 在本方所选可用档挂单。仅价格方向相容的桶成交量可清除前排，再用剩余量和参与上限成交。首次挂单和价格切换后，等待起点晚于或等于挂单时刻的相容成交桶。

M1 + M2 使用等权现金预算和 `exit` 信号显式卖出可卖旧股。买单按交易手数准入，卖清可卖整股时允许零股尾单。非零 `stock_pct` 使用签名 `weight` 建仓及调仓，目标按配置本金计算，同截点先安排底仓。`stock_pct=0` 可直接用无调仓权重的日历启动。换日先按因子比例换算，再解锁及处理退市。已有持仓按调整后股数除以因子乘收盘标记估值，成交成本包括 0.9 bp 佣金和卖出 5 bp 印花税。

输出采用 `.staging` 暂存及目录原子改名。`n04-six-axis-receipt-v2` 收据包含输入与配置 SHA-256、输出大小与 SHA-256、Parquet 行数回读和运行计数。`full` 写 `events`、`orders`、`positions`、`daily` 四张表，`summary_only` 只写 `daily`。写表按固定批次刷出，市场行情保留在已签名源中。两种模式均执行盘中及日末账簿检查。持久化产物的独立逐笔复核由后续 `verify-v2` 实现。v1 仍使用自己的收据和逐笔审计。

### 复用与接入

| 函数或入口 | M1 + M2 用法 |
| --- | --- |
| `tape_bucket`、`refresh`、`released_shares` | 从 v1 `market_day` 和撮合器共享同一套量差、深度、整数切片函数。 |
| `queue_flow` | 从 v1 `fixed_orders` 共享 `ahead` 清除和 `ready` 检查。v2 匹配器为同一档位的并发订单维护共享排队。 |
| `Sum`、`TableWriter`、`publish` | 复用 v1 审计的补偿求和、原生落盘与原子发布。v2 使用批次刷盘和独立收据协议。 |
| `DayStreamReader`、`MarketDay::before`、`SettledLabel::before` | 分别提供有序单日输入、仅含事前字段的盘口、严格 PIT 标签读取。 |
| `OrderIntent`、`Matcher`、`AccountBook` | 分配器提交母单。撮合器管理有效时窗、档位、排队和共享成交量，账簿负责准入、成交及释放。 |

后续可以沿以上接口接入剩余收益率平价、跨股替换、期货对冲和风险限制。新增 CTest 样例覆盖签名与原子失败、逐日和分片回放、三情景成本与额度、PIT、现金与 T+1，以及大于 256 MiB 的输入对象。大对象样例使用扩展 Parquet 文件验证字节上限，真实全池内存、利用率和吞吐需用代表日另行验收。

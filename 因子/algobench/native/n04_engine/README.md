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

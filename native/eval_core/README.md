# eval_core v1

纯 C++20、Arrow/Parquet 原生评估库和命令行工具。没有 Python 运行时、Doris 客户端、旧 09:35 或 344 列模块依赖。设计前复用评核见 [PREFLIGHT](PREFLIGHT.md)。

## 编译与运行

```sh
cmake -S native/eval_core -B /tmp/eval-build -DCMAKE_BUILD_TYPE=Release -DSIRUI_ARROW_ROOT=/path/to/arrow-sdk
cmake --build /tmp/eval-build -j4
env -i PATH=/usr/bin:/bin ctest --test-dir /tmp/eval-build --output-on-failure
ldd /tmp/eval-build/eval_core
ldd /tmp/eval-build/eval_core_tests
# ONLY synthetic fixture, no market data:
env -i PATH=/usr/bin:/bin /tmp/eval-build/eval_core_tests fixture /tmp/eval-fixture "$(git rev-parse HEAD)"
env -i PATH=/usr/bin:/bin /tmp/eval-build/eval_core /tmp/eval-fixture/manifest.json /tmp/eval-fixture/sample_evidence_card.json
```

未传 SDK 根目录时使用已安装 CMake Arrow / ArrowCompute / Parquet 配置。SDK 可来自事先部署的原生共享库分发；配置和运行不查找 Python，不链接 libarrow_python。本库的运行接口为 `eval.hpp`，CLI 的输入契约为下面的显式分区清单。输出已存在时拒绝覆写。CLI 退出码 0 为通过工程门禁的诊断卡，1 为门禁拒收卡，2 为输入/运行错误。

## 输入契约

调用方必须先生成 **严格 Dev 单日分区**，禁止把混合 Dev/非 Dev 容器交给本工具。清单与数据放同个目录，必须提供：

```json
{
  "calendar":["2025-09-26","2025-09-29","2025-09-30"],
  "style_columns":["size","beta","momentum"],
  "partitions":[{"date":"2025-09-29","label_date_max":"2025-09-30",
    "signals":"2025-09-29.signals.parquet","panel":"2025-09-29.panel.arrow"}],
  "config":{"tail_window":true,"q_grid":[10000,100000,1000000,10000000],
    "tau_grid":[60,300,1800],"reference_tau":60},
  "metadata":{"experiment_id":"unique-run-id","hypothesis_id":"hypothesis-id",
    "created_at":"2026-12-07T16:00:00+08:00","git_sha":"<40 lowercase hex>",
    "universe":"explicit universe","trial_count":0,"rule_regime":"PIT regime rule",
    "valid_when":"conditions for interpretation",
    "coordinates":{"information_source":"composite","horizon_bucket":"intraday_session",
      "execution_channel":"twap_vwap","role":"structural_diagnostic","explore_exploit":"explore"}}
}
```

- 日历是完整、已核对的交易日日历（所需范围内，含首个决策日前一交易日、所有标签兑现日），不是自然日减一。所有声明日期及标签最晚日期在打开数据文件前检查，任一大于 2025-09-30 拒绝；仅允许指定的 `YYYY-MM-DD.signals.*`、`YYYY-MM-DD.panel.*` 本地文件名，不跟随单文件软链。所有分区先做日期列投影，核对内容日期、行业日期和标签上界，再解码数值字段。Arrow IPC stream 的传输层可能读取完整批缓冲区，因此必须在上游先保证单日纯 Dev 分区。上游要保证清单真实，不能用错名或混合容器绕过。
- 文件格式 `.parquet`、`.arrow`（Arrow IPC file）、`.arrows`（IPC stream）。固定列类型，不允许把 nullable bool 隐式转成 false。证券使用统一带市场身份的字符串，不做猜测式代码转换。主键 `(date,minute,second,code)` 必须唯一；信号缺少明确的面板行是输入错误，缺参考数据用空值行表示。
- SignalStream: `date:utf8`、`minute:int32`（HHMM）、可选 `second:int32`（0..59，默认 0）、`code:utf8`、`signal:float64 nullable`。
- Panel: 同主键；`label_date:utf8`、`label_minute:int32`、可选 `label_second:int32`（成熟时刻必须严格晚于决策，且同一决策横截面一致）；`bid,ask,bid_size,ask_size,limit_down,limit_up:float64 nullable`；`halted:bool nullable`；`industry_date,industry,regime:utf8 nullable`；`forward_return,volatility,liquidity,market_cap` 和清单指定的全部风格列为 `float64 nullable`。
- 价格、实际正盘口量、停牌、风格、流动性、波动率、市值、体制为决策时点可得值；流动性单位为 CNY 日成交额（事前估计而非当天全日未来总额），行业行须是上游选出的最近有效申万快照及真实快照日期。引擎按 T-1 日历检查，较新快照 fail-closed、该层剔除，不用自然日回填；没有历史快照仍可参与 Raw。标签是考虑真实可成交条件的持有期收益，不能用不可兑现的理论价格冒充（退出未能兑现须显式 NULL）。库不生成信号，也不重构原始行情或申万历史。
- Tail 模式只接受 14:28–14:57 的**决策报价/信号时间**；14:58 标签线不作报价/成交量输入。未来标签在其声明的观测时间才会兑现；可关闭 Tail 以评估其他时段。无需锁定 09:35。当前时间精度为秒，未实现逐笔队列。
- 仅 `twap_vwap` / `active_limit` 参数化容量诊断；IntentStream、被动排队、拍卖真实撮合、库存 T+0 与多轮状态机不塞入 v1。

## 核心数值口径

1. 按时间、证券稳定键排序；拒重。不以 SQL 顺序决定数值归约。未知停牌、真实空侧、无正量、无有效涨跌停边界、倒挂盘口、买在涨停/卖在跌停均拒相应方向（保守规则）。记录 `halt_known`、`buyable`、`sellable` 和各层零/非零权重。
2. Raw 为可交易截面信号去均值后按绝对值和归一；行业中性及全风险层要求双侧可交易，以确定性两遍正交化去掉行业哑变量及配置的所有风格暴露，秩不足/常数或缺暴露不生成伪信号。非零权重为相对收益诊断的**有符号单位总暴露**，不代表可在 A 股裸卖空或可真实同时持仓的资金。行业与全风险层 IC 是残差信号和同层残差收益的 Pearson 相关（只用已成熟有限值，至少 3 个样本），P&L 为该层实际权重与原始收益的内积。增量 t 值为两层按日配对的全风险-行业净收益差 / 标准误（非 HAC，诊断用）。
3. 收益缺失不改权重、不填 0；持有任一非零权重标签缺失的整个 cohort P&L 无效，当日任何 cohort 无效则日收益无效；IC 只用有效标签配对。日收益按标签兑现日对 cohort 等权平均（不将重叠持有期冒充实际资金组合），日期在日终完成。换手为相邻目标权重 L1 差；费率按换手乘费率扣除。年化算术均值 ×252，Sharpe 样本标准差 ×sqrt(252)，ICIR 为日 IC 均值/样本标准差，回撤用已观测日复利。无效日从 JSON 日序列剔除；卡备注给出缺失和有效标签数/省略日数。冻结 JSON 的不可定义聚合指标使用数值 0 哨兵，不得解释为实测零收益；无有效日/门禁失败不出绿卡。
4. 条件分层对每个事前横截面按波动率、流动性、市值排序分三组，等值按证券键确定性打破，不用未来全样本分位数，体制直接用 PIT 分类；桶收益为桶内 Raw 权重重新按总绝对暴露归一的毛收益，IC 同 Raw。体制衰减按兑现日相邻体制区间给出 Sharpe/IC，混合体制标未知，衰减斜率为日 IC 对公历年间隔的 OLS 斜率。
5. 容量是连续参数函数（非真实逐笔模拟）：可交易量估计 = PIT 日成交额 × tau/session_seconds；请求规模 = Q × |w|；成交比例 = min(1, 参与率上限 / 请求参与率)；净收益 = 填单比例 × [w×收益 - |w|×(双边手续费+impact×sqrt(实际参与率))]。无有效收益/流动性日严格剔除。每个 Q/tau 网格提供年化收益、Sharpe、成交率及中心差分导数（相对步长 1e-4）：边际收益 = d(Q×净年化收益)/dQ；边际 Sharpe = d(净 Sharpe)/dQ。拐点为**reference_tau** 上在 Q 网格相邻节点夹住的首次由正到非正穿越，二分 48 次；无夹住根以 0 明示，不外推、不将未见根伪造为根。网格应按拟定容量范围加密。
6. 因果门以全部输入观测/决策/收益成熟和日终事件及紧邻前一秒为截断点（区间内输出不变），逐一覆写严格未来的行情数值、信号、标签为 NaN/+1e9/-1e9，同时比较完整重跑前缀与显式 cutoff 执行。权重、信号、交易标志、cohort/日收益、IC、换手、缺失计数皆逐位比对。不可比较的 NaN/有效值或键差异用 max-double 表示非有限差异，失败必须拒收。单测注入故意读取末日未来信号的生成器并捕获失败。门检验的是本引擎及传入 evaluator 的行为；不证明外部预生成信号自身 PIT，外部生成器须独立接受相同覆写测试。
7. 双安慰剂使用固定 mt19937_64 种子和显式有界抽样，时间移位为同一非零横截面循环偏移、保留证券；截面置换在每个决策时点对有限信号作 Fisher-Yates。分别固定 32 次（可配置 16–256），每次至少 8 个有效日 IC，平均 IC 绝对值 ≤0.03 且重复均值的 |t|≤3，缺样/零方差 fail-closed。该阈值为工程可重复零附近判据，不是正式独立样本量或研究显著性。持久逐股泄漏反例必须失败。
8. 输出严格 evidence_card.v1 核心键。经 P1-C / 总控确认，仅合成工程夹具的 metadata.synthetic_fixture=true 触发额外标志 extra.synthetic_fixture=true，隔离正式研究账本。工程卡为 structural_diagnostic / diagnostic_only，trial_count=0，真实研究候选必须 >=1；card_id 由全局唯一 experiment_id、hypothesis_id 与 git_sha 定义。通过 CI 不代表研究可接受，不自动登记实验或资本投产。

## 验收范围

CTest 覆盖本地排序、限价空侧、NULL 收益、停牌、T-1 周末截断、尾盘、Dev、因果反例、双安慰剂反例、三层归因正交性、容量网格/根、原生多格式 IO、evidence_card。夹具 40 个合成交易日 ×30 个证券，不含真实行情。完整因果门是逐离散时点重跑、计算量随样本平方增长，当前用于有界 CI；生产 308 日全池须另做端到端性能验收，不能把本次合成用时当实际收益或吞吐证据。

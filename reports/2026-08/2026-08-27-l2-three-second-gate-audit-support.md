# L2 撤单—重挂 3 秒候选门：现有资产与真实数据审计支持

## 1. 结论

当前的 `3s + no event cap` 可以解释为一项工程限流措施，但没有被现有数据流程证明为经济边界。现有真实数据证据反而表明：三秒壁钟内仍可跨越极多市场事件，并为单个撤单产生大量数量相近的候选。因此，当前设定不宜直接作为 2024—2026Q2 新研究的正式、统一候选门冻结。

更准确地说：

- 不能据现有三秒内产物判断三秒是否遗漏门外真实重挂，因为所有已保存的候选都已经被三秒截断；
- 可以据现有产物否定“壁钟三秒本身足以保证候选局部、稀疏”的说法；
- 真正判断三秒，需要从原始 L2 重新生成宽于三秒的诊断候选，并同时测量壁钟距离、事件距离、候选拥挤度和机会背景；
- 宽窗审计应只保存不可逆的直方图和股票日汇总，不应物化全期宽窗逐边候选。

本报告只使用订单流结构，不读取收益、IC、标签或模型结果。

## 2. 当前三秒合同的精确语义

正式配置把 `pair_candidate_window_seconds` 固定为 `3.0`，把 `pair_candidate_window_events` 固定为 `null`，并对 `cancel_first` 与 `replace_first` 同时启用；数量硬门为 cancelled/residual 两种参考口径中较有利者的 10%，普通限价单没有价格距离硬门。[配置](../../因子/algobench/configs/formal_logic_intraday_open5m_2025_2026h1_v1.yaml#L28-L40)

候选生成器先在撤单时间前后按闭区间枚举订单；只有 `event_horizon` 非空时才与事件序号窗口取交集。当前事件门为空，所以事件差只被记录，不参与资格判断。[formal_pairing.py](../../因子/algobench/src/algobench/formal_pairing.py#L1594-L1629)

正式候选表本身已经保存 `abs_delta_t_seconds` 与 `abs_delta_event_count`，还保存两端订单标识、序号、时间、`sequence_mode`、数量距离和价格距离等字段。[formal_pairing.py](../../因子/algobench/src/algobench/formal_pairing.py#L94-L153) 三秒边界是包含式的；现有测试还明确锁定：事件门为空时，三秒内事件差超过十万的候选仍应被接受。[test_formal_pairing.py](../../因子/algobench/tests/test_formal_pairing.py#L231-L266)

同一个对称三秒窗承载两种不同关系：

- `cancel_first`：新订单在撤单之后申报；
- `replace_first`：新订单在旧单撤销前已经申报，并要求撤销时仍存活或已经发生交易。

二者的判定在同一候选批次中完成，最终才写入 `sequence_mode`。[formal_pairing.py](../../因子/algobench/src/algobench/formal_pairing.py#L3095-L3112) 这意味着当前三秒并不只表示“撤单后的响应延迟”，还同时表示“先报后撤的重叠期”。

## 3. 三秒的来源不是数据定标

参数语义配置把这个参数的 calibrator 直接声明为 `fixed_three_seconds`，固定值为 `3.0`；事件距离则声明为仅审计、不设事件门。[formal_parameter_semantics_intraday_2026q2_v4.yaml](../../因子/algobench/configs/formal_parameter_semantics_intraday_2026q2_v4.yaml#L63-L82)

历史实施计划给出的理由是把旧 300 秒候选窗缩到前后 3 秒，在均匀事件密度假设下机械减少约 30 倍候选，从而减少 overlap、Arrow、score、reducer 和 Response 成本。[历史性能计划](../../PLAN/2026-07-27-开盘前三分钟连续评分可行性重构实施计划.md#L2944-L2958) 这构成明确的性能理由，但不是行为识别证据。

旧的候选门校准脚本在读取研究配置后，先强制要求时间窗必须恰好三秒、事件门必须为空，才继续运行。[calibrate_candidate_gates.py](../../scripts/calibrate_candidate_gates.py#L145-L166) 旧 structural quality 又使用硬编码的 `exp(-wall/3 - event/1000 - ...)`。[formal_candidate_gate_calibration.py](../../因子/algobench/src/algobench/formal_candidate_gate_calibration.py#L1789-L1807) 因而旧校准结果不能反过来证明三秒正确，否则会形成“先假设三秒，再用三秒截断和三秒尺度的数据确认三秒”的循环。

## 4. 服务器现有真实数据证据

### 4.1 已确认的历史结果入口

服务器正式索引存在五日开盘五分钟校准结果：

```text
/home/wenjie/hdd-store/outputs/sirui/formal-results/02_required_dependencies/
  5m_calibration_20260323_20260327__required
  -> /home/wenjie/hdd-store/outputs/sirui/open5m-calibration/
     open5m_calibration_20260323_20260327_20260806T190000Z_493ee169
```

该结果约 3.3 GiB，含五个交易日的：

```text
algobench/derived_day_buckets/formal_derived_day_buckets_v1/
  win_0930_0935/date=<DATE>/generations/<GENERATION>/
    calibration_sufficient/bucket=*.parquet
    gate_calibration_candidates/bucket=*.parquet
```

`GateCalibrationCandidateSink` 的设计目标就是保存候选门研究需要的因果字段，并在元数据中登记 `return_labels_read: false`。[formal_derived_fragments.py](../../因子/algobench/src/algobench/formal_derived_fragments.py#L172-L228) 写出描述还登记来源 pair schema、fingerprint 与实际持久化列。[formal_derived_fragments.py](../../因子/algobench/src/algobench/formal_derived_fragments.py#L300-L315)

### 4.2 五日总体漏斗

只读检查服务器的 `fixed_candidate_policy_report.json` 得到：

| 统计 | 数值 |
|---|---:|
| 股票日 | 14,423 |
| 有证据股票日 | 14,399 |
| 三秒内初始枚举 pair | 3,830,267,500 |
| 10% 数量距离拒绝 | 1,877,695,709 |
| basic reject | 1,663,330,665 |
| overlap 检查 | 285,679,623 |
| overlap 拒绝 | 4,796,648 |
| 最终候选 | 280,882,975 |
| 平均每个有证据股票日最终候选 | 约 19,507 |

证据文件：

```text
/home/wenjie/hdd-store/outputs/sirui/open5m-calibration/
open5m_calibration_20260323_20260327_20260806T190000Z_493ee169/
fixed_candidate_policy_report.json
```

同一结果的 `kernel_scales.json` 显示，三秒截断后的合格候选中：

- 正 wall gap 的中位数为 `1.39s`；
- 正 event gap 的中位数为 `23,332`；
- 当时得到的 wall scale 为 `2.0053s`；
- event scale 为 `33,660.96`。

这两个中位数是被三秒门条件化之后的描述统计，不能用于估计门外尾部；尤其 wall 中位数接近 1.5 秒这一截断区间中点，已经提示候选总体可能被大量机会碰撞主导。

### 4.3 一个 bucket 的只读抽查

为核对文件语义，抽查以下一个 Parquet：

```text
/home/wenjie/hdd-store/outputs/sirui/open5m-calibration/
open5m_calibration_20260323_20260327_20260806T190000Z_493ee169/
algobench/derived_day_buckets/formal_derived_day_buckets_v1/
win_0930_0935/date=2026-03-27/generations/f4ef34917b22/
gate_calibration_candidates/bucket=000.parquet
```

该 bucket 含 49 只股票、1,011,410 条候选。只读统计如下：

| 指标 | all | `cancel_first` | `replace_first` |
|---|---:|---:|---:|
| 候选行 | 1,011,410 | 531,493 | 479,917 |
| wall gap 中位数 | 1.35s | 1.37s | 1.33s |
| wall gap 90% 分位 | 2.68s | 2.69s | 2.67s |
| wall gap ≥2.5s | 152,223 | 81,929 | 70,294 |
| event gap 中位数 | 20,441 | 21,017 | 19,805 |
| event gap 99% 分位 | 211,049 | 240,403 | 143,779 |
| event gap 最大值 | 406,047 | 406,047 | 392,956 |

按 `(code, cancel_order_id)` 统计候选拥挤度：

| 指标 | 数值 |
|---|---:|
| 唯一撤单 anchor | 35,999 |
| 每 anchor 候选均值 | 28.10 |
| 中位数 | 10 |
| 90% 分位 | 72.2 |
| 95% 分位 | 116.1 |
| 99% 分位 | 270 |
| 最大值 | 1,039 |

这个 bucket 不是从全期随机抽样得出的独立样本，不能据此估计 2024—2026Q2 总体比例；但它足以完成一个逻辑反证：**三秒壁钟门并没有把候选约束成少量、事件局部的关系。**

## 5. 哪些产物能够复用

### 5.1 可以直接复用

1. **三秒内候选结构描述。** `gate_calibration_candidates` 已含 `sequence_mode`、wall/event gap、数量/价格距离、anchor 和 replacement 标识，可直接统计三秒内分布、候选拥挤度以及股票活动度异质性；这些列的投影定义见 [formal_calibration_sufficient.py](../../因子/algobench/src/algobench/formal_calibration_sufficient.py#L78-L147)。

2. **候选生成和流式执行模块。** `formal_pairing.py` 已参数化支持 wall limit 与非空 event limit，不必重写配对因果语义。正式持久化路径也有清晰的 `code/date/components.parquet` 结构。[paths.py](../../因子/algobench/src/algobench/paths.py#L375-L404)

3. **训练期紧凑产物基础设施。** execution plan 已区分 full、shadow、sufficient，后两者可创建 calibration sink 而不必长期保留全量 pair。[formal_pair_execution.py](../../因子/algobench/src/algobench/formal_pair_execution.py#L34-L75)

4. **完整日期、窗口和日级运行框架。** 现有 cancel-lag 研究已经固定 `2024-01-02—2026-06-30`、`[09:30,09:35)` 和 10ms bin。[open5m_cancel_lag_szse_2024_2026q2_v1.yaml](../../因子/algobench/configs/open5m_cancel_lag_szse_2024_2026q2_v1.yaml#L1-L12) 对应 runner 已校验 601 个交易日及 `242/243/116` 年度计数，并实现日级 universe、Doris 日循环、resume 与进度证据。[run_open5m_cancel_lag_szse_history.py](../../scripts/run_open5m_cancel_lag_szse_history.py#L48-L106) [run_open5m_cancel_lag_szse_history.py](../../scripts/run_open5m_cancel_lag_szse_history.py#L309-L370)

### 5.2 不能用于判断三秒边界

1. **任何现有三秒候选表或充分统计。** 它们看不到 `abs_delta_t_seconds > 3`，故无法估计漏失量、门外超额关联或三秒处的真实断点。

2. **全历史 490 因子结果。** 正式 stream/sufficient 设计有意要求全量 pair 目录不存在。[历史性能计划](../../PLAN/2026-07-27-开盘前三分钟连续评分可行性重构实施计划.md#L2935-L2938) 服务器正式入口：

   ```text
   /home/wenjie/hdd-store/outputs/sirui/formal-results/01_formal_results/
   5m_20250102_20260630__490_factors
   -> /home/wenjie/hdd-store/outputs/sirui/open5m_count_proxy_bank/
      open5m_full_history_20250102_20260630_20260808T205904CST_f80a443
   ```

   只读盘点没有发现 `pair_candidates`、`components.parquet` 或 gate-calibration fragment；而且其日期从 2025 年开始，不覆盖本次完整区间。

3. **submit→cancel lag 结果。** 它研究原订单寿命，不是 cancel→另一订单 repost 的连接延迟；可以复用调度基础设施，不能复用该统计来证明三秒。

## 6. 判断三秒的最小真实数据审计

### 6.1 固定不变的输入合同

- 日期：`2024-01-02—2026-06-30`，601 个交易日；
- 证据窗：`[09:30,09:35)`；
- 股票池：必须使用随后正式研究确定的 point-in-time 可行股票池；在股票池尚未冻结前，只能做诊断样本，不能冻结最终门；
- 关系语义：保持当前 same stock/day/channel/side/segment、不同 order ID、因果顺序、10% best-of(cancelled/residual) 数量门和现有 overlap 规则；
- 分开统计 `cancel_first` 和 `replace_first`；
- 禁止读取 return、label、target、future、forward、IC 或模型输出。

### 6.2 宽窗只作为审计支持

要检验三秒，诊断支持必须大于三秒。推荐采用足够宽、但不被解释为正式参数的 `30s` 外层搜索支持，并只输出聚合统计。三十秒不是备选正式门，只是让三秒外存在可观测对照区；如在 30 秒边界仍有明显结构性超额，审计应声明支持不足，不得机械冻结 30 秒。

全期宽窗不得逐边落盘。已有五日三秒候选已达到 2.81 亿行，宽窗全期物化会造成不必要的 I/O 与存储风险。应增加一个 streaming diagnostic sink，在候选生成时直接归约下列充分统计：

1. `sequence_mode × wall_gap_bin × event_gap_bin` 二维计数；
2. 同维度下数量距离、价格距离、marketability lane 的计数；
3. 每个 `(date, code, cancel anchor, sequence_mode)` 的候选数；
4. 每个 anchor 的最近候选 wall/event gap；
5. 当前 edge scorer 下 local-best 第一名、第二名分数与 margin；
6. 股票日订单数、撤单数、合格 anchor 数以及按活动度分组后的同套统计；
7. 三秒内、三秒边界邻域和三秒外的候选份额。

壁钟 histogram 应沿用 L2 已有的 10ms 时间精度：`0—5s` 使用 10ms bin，`5—30s` 可使用 100ms bin；事件距离使用预注册的对数式区间，同时保存足够的 exact small-count bins。

### 6.3 机会背景

仅观察实际候选 lag 分布仍不能区分真实重挂与“订单越多，碰巧遇到同方向、相近数量订单越多”。最小审计应同时生成确定性的无关联背景：

- 在同一个 `stock-day/channel/side/segment` 内，只对 replacement stream 作固定 block rotation；
- 旋转距离必须大于 30 秒，保留订单数量、时间段活动强度、离散数量分布和方向组成，但破坏具体 cancel—replacement 邻接；
- 不使用随机种子；旋转规则、wrap 处理和排除边界写入 manifest；
- actual 与 background 必须经过完全相同的数量、价格、overlap 和聚合逻辑。

对每种 sequence 单独计算：

\[
R_s(\Delta t,\Delta n)
=\frac{f_{\text{actual},s}(\Delta t,\Delta n)}
{f_{\text{background},s}(\Delta t,\Delta n)}.
\]

这里的核心问题不是“三秒内累计覆盖多少”，而是：

- 三秒附近 `R_s` 是否已经回到机会背景；
- 三秒外是否仍存在与原点连通的实际超额区域；
- 相同三秒在不同活动度股票上，对应的 event gap 是否完全不同；
- `cancel_first` 与 `replace_first` 是否呈现不同的局部结构。

### 6.4 结果解释

- 若实际超额在明显早于三秒处已经消失，而三秒内后段近似背景，三秒作为普遍经济门过宽；
- 若三秒边界仍有连续超额且三秒外继续存在，三秒过短；
- 若 wall gap 相同但 event gap 异质性极强，应加入 wall/event 联合门，而不是继续 wall-only；
- 若两种 sequence 的超额边界不同，应分别冻结，不应继续共享一个对称数值；
- 即使三秒大致覆盖超额区域，它也只能被解释为外层候选支持；门内仍需要连续核与匹配歧义处理。

## 7. 正确性门禁

以下是运行正确性门禁，不是收益验收阈值，也不用于挑选表现最好参数。

1. **revision 与配置身份**：launcher、manifest、result JSON 均登记同一业务 revision、完整配置 SHA-256、601 日期 hash、股票池 hash、bin 定义和 rotation 规则。
2. **数据范围**：日期必须精确为 601 日、年度计数为 `242/243/116`；每个日期的 point-in-time universe 与实际完成股票日必须对账。
3. **零标签读取**：代码列名拒绝器覆盖 `return|label|target|forward|future|收益|IC`；result 明确登记 `return_labels_read=false`，命令不得构建 labels。
4. **pair 因果不变量**：所有边同 stock/day/channel/side/segment、order ID 不同；`cancel_first` 与 `replace_first` 的序号/时间/live/traded 条件逐条成立。
5. **边界精确性**：用真实时间分辨率验证 3.000s 包含、紧邻下一 tick 排除；宽窗 histogram 总数必须与生成器计数守恒。
6. **流式与 reference 精确一致**：选择少量真实股票日，用现有 materialized reference 与新 streaming sink 比较二维 histogram、anchor 候选数、winner 和 margin 的 exact hash。
7. **actual/background 同构**：二者除 replacement stream rotation 外，使用完全一致的 universe、gate、bin、overlap 和 scorer；background 不得读取另一套数据列。
8. **分项守恒**：`raw enumerated = basic rejected + quantity rejected + overlap checked`，`overlap checked = overlap rejected + accepted`；sequence、side、lane、活动度分层合计回到总体。
9. **无逐边泄漏**：正式审计只保存 histogram、anchor-level compact summary 与 manifest；禁止保存可重建完整原始 L2 的逐笔行，遵守 [storage-boundary.md](../../docs/storage-boundary.md#L29-L37)。
10. **资源与退出**：guard exit code 为 0、无 OOM/watchdog、launcher 与业务进程退出、server checkout clean、scratch 无未提交 generation。

## 8. 对下一步实现的最小建议

不要直接把 formal frozen evaluation 的 `3.0` 改成另一个数字。建议新增独立的 `l2_pair_gate_audit` 诊断入口：

1. 复用 601 日日历、point-in-time universe、日级 Doris 查询和 guarded/resume 框架；
2. 复用 formal lifecycle/prestate/pair causal semantics；
3. 增加宽窗 streaming histogram sink 与确定性 background sink；
4. 先用少量分层真实股票日完成 exactness canary；
5. 再运行完整 2024—2026Q2；
6. 根据 actual/background 的结构边界生成一套冻结 gate bundle；
7. 冻结后，所有适用老因子与新因子统一读取该 bundle。

现有服务器五日结果可以作为三秒内 baseline 和实现对账证据，但不能被登记为三秒边界的科学定标结果。

# 修正计划 01：米筐校验闭环（交给 Codex 执行）

> 本文件针对当前 `初实现：100ms快照` 这一版（commit 923783c）。
> 已由人工 + 数据复核确认问题所在。请**严格按本文件执行**，重点是修"验证与对齐"，**不要改重建引擎逻辑**。

---

## ⚠️ 范围与算力护栏（最高优先级，先读）

本次是**修校验逻辑**，不是产数据。**严禁任何全量/扩量计算**：

- ❌ **不要扩到全部 595 天**。当前只有约 26 天已构建（`outputs/snapshots/code=000001/` 下已存在的分区）。本次只在**这些已存在的天**上工作，主要用 `000001/2024-01-02` 证明正确性。
- ❌ **不要运行裸 `build-range`**（不带日期界限）。它会遍历整个 manifest（595 天），`--skip-existing` 只会快速跳过已建的 26 天，其余 ~569 天会**从零重建（每天 ~1 分钟 → 约 9–11 小时）**，纯属浪费。
- ❌ **不要重建已存在的快照 parquet**。重建引擎已证明正确，产物无需重生成。修复校验后，**只重新跑"对比 + 报告"**，不重新 `build_day_snapshots`。
- ✅ 任何需要跑批的命令，必须用 `--skip-existing` 且用 `--max-days <已存在天数>` 或 `--end-date <最后一个已建日期>` **把范围钉死在已存在的天**（这些天读 parquet + 重比对，每天 < 1s）。
- ✅ 证明正确性的硬指标只需 `000001/2024-01-02` 单日（FIX-2），不需要任何批量。

---

## 0. 先读：最重要的结论

**重建引擎本身是正确的，已被独立证明，禁止以"修引擎"的方式去改。**

证据（在 `000001 / 2024-01-02` 上用事件级回放对齐米筐实测）：
- **连续竞价：米筐每一条快照都能在我们的重建过程中找到一个事件切点，使买卖五档（价+量）与米筐完全一致 = 4741/4741 = 100.00%。**
- 开盘集合竞价指示性（价+可成交量）：64/65 ≈ 98.5%；收盘集合竞价：20/20 = 100%。

也就是说：`orderbook.py` / `events.py` / `auction.py` / `sessions.py` / `snapshot.py` 的**重建逻辑零错误**。当前看起来"对不上米筐"的现象，**全部来自校验代码的 bug 与对齐方式**，不是重建错误。

**真正要修的是：校验函数有 bug（根本没在比对盘口）、对齐方式是写死的创可贴、报告结论因此是空的/误导的。**

---

## 1. 根因（带证据，三条）

### 1A. `compare_to_ref` 列名碰撞 → 盘口档位从未被比较（致命）
`src/snapshot/validate.py` 的 `compare_to_ref`：
```python
aligned = pd.merge_asof(rice, ours, on="dt", direction="backward", suffixes=("_ref", "_ours"))
...
ref_px_col = f"{side}{i}_i"   # 'a1_i'
ours_px_col = f"{side}{i}"    # 'a1'
ref_sz_col = f"{side}{i}_v"   # 'a1_v'
ours_sz_col = f"{side}{i}_v"  # 'a1_v'
```
`rice` 和 `ours` **同时**含有 `a1..a5,b1..b5`（价）和 `a1_v..b5_v`（量）。`merge_asof` 后这些重叠列被改名成 `a1_ref/a1_ours`、`a1_v_ref/a1_v_ours`。但循环里仍找裸名 `a1`、`a1_v` —— 这些键在合并后**不存在**，于是 `if ref_px_col in row and ours_px_col in row` 永远为假，**所有买卖档（价和量）的比较都是死代码，从不执行**。

实测确认：`compare_to_ref` 实际只 flag 了 `cum_vol / last_px / n_trades` 三个字段，**从未比对任何一档盘口**。

后果：`build-range` 汇总里每天 `book_diff_rows=0`、报告头条 `Ricequant top-5 book diff rows: 0`、README 里 "no top-5 book diffs" —— **全是空的**：不是"盘口对上了"，而是"盘口压根没比"。这是当前最严重的问题：首要验收标准（逐档对齐米筐）实际从未被验证过。

### 1B. 写死的 `ref_offset_ms=100` 是创可贴，不是诊断
真实机制（已挖出）：**米筐"标注在 T 的 3 秒快照"实际反映的是 T 之后约 100ms 的状态，且有抖动（可到 ~150ms），因为快照有生成延迟。**
证据：开盘后第一批连续成交时间戳是 `09:30:00.030 / .040`；米筐 `09:30:00` 的 `volume=691665`，而我们的 `cum_vol` 在 `09:30:00.100` 精确等于 691665。固定 +100ms 只能凑合部分点，残留几百行"统计差异"，被一句"非固定毫秒窗口"含糊带过。

正确做法不是固定墙钟偏移，而是**按"快照瞬间"对齐**（见 FIX-2）。

### 1C. 报告/README 结论不可信
`outputs/reports/000001_validation_report.md` 与 `README.md` 因 1A 而声称"无盘口差异 / 已对齐"，这是基于死代码的假信心，会误导 mentor。必须改为给出**真实**的逐档匹配率。

---

## 2. 必须修复项

### FIX-1：重写 `compare_to_ref`，让它真正逐档比对盘口
要求：
1. **彻底避免列名碰撞**：合并前把 `ours` 或 `rice` 的列显式加前缀（如 `ours` 全部加 `o_`，或只 rename 需要比较的列），不要依赖 `merge_asof` 的 `suffixes`。
2. **比对全部**：连续段比 `a1..a5 / b1..b5`（价，整数 tick 精确相等）、`a1_v..a5_v / b1_v..b5_v`（量，整数精确相等）、`last/open/high/low`（tick 精确）、`cum_vol`（精确）、`num_trades`（精确）、`total_turnover`（浮点容差，如 |Δ|≤1 元）。
3. **竞价段**比 `indic_px==a1==b1`、`indic_matched_vol==a1_v==b1_v`、不平衡量编码（`imbalance>0→b2_v`，`<0→a2_v`）。
4. 输出**结构化结果**：每个对齐点 + 每个字段是否一致；并返回汇总（总点数、各字段不一致数、整体匹配率）。
5. 增加一个**自检断言**：函数内部确认"被比较的字段集合里确实包含至少 10 个盘口档位列"，否则 raise——防止再次出现"静默不比"的回归。

### FIX-2：用"事件级瞬间对齐"做权威校验（替代固定偏移）
新增校验路径（建议放 `validate.py` 的新函数，如 `validate_against_ref_eventwise(events, ref)`），逻辑：

事件级回放一次，记录"每个候选快照瞬间"的盘口签名，再去匹配米筐：
```
book = OrderBook(strict=False); cum_vol = 0; n_trades = 0
ref_vols = set(ref.volume)                  # 连续段
captures = []                               # (cum_vol, ts, top5_signature)
for each event in events (已按 channel_no,seq 排序):
    apply event to book; if trade: cum_vol += qty; n_trades += 1
    if cum_vol in ref_vols:
        captures.append( (cum_vol, event.ts, top5_signature(book)) )   # 五档价+量
对每条米筐连续快照 r(T, volume=V, ref_sig):
    命中 = 存在 capture (V, ts, sig) 满足 sig==ref_sig 且 ts ∈ [T-ε, T+window]
          （建议 ε=0、window≈300ms；用时间窗防止"同量不同时刻"的误判）
    记录命中/未命中
```
- 竞价段同理：事件级回放，竞价网格瞬间重算 `indicative_auction`，记录 `(indic_px, indic_matched_vol, imbalance, ts)`，在 `[T, T+window]` 内匹配米筐 `a1 / a1_v / 不平衡编码`。
- 这条路径的产出（**连续段命中率应 = 100%**）就是给 mentor 看的"做对了"的硬证据。

> 说明：100ms 网格采样 + 米筐 3s 抖动，会让"按网格点直接采样"天然损失一部分匹配（这是测量对齐问题，不是重建错误）。FIX-2 的事件级存在性检验绕开网格量化，直接证明重建正确。FIX-1 的网格采样对比作为**辅助指标**保留（用瞬间对齐：先按 `cum_vol==volume` 在 `[T, T+window]` 内定位我们的状态，再逐档比），并明确标注其残差来自网格/抖动。

### FIX-3：修报告与 README 措辞，给真实匹配率
- `report-range` / `03_validation_report.ipynb` 必须输出：
  - 连续段**事件级命中率**（FIX-2，目标 100%）。
  - 连续段**网格采样逐档匹配率**（FIX-1 + 瞬间对齐，辅助指标，注明残差来源）。
  - 竞价段指示性命中率。
  - 各字段不一致明细（真正比过盘口之后的）。
- 删除/改写 README 第 46 行与报告里 "no top-5 book diffs / 已对齐" 这类基于死代码的结论。改为陈述真实数字与对齐口径。

### FIX-4：补回归测试，防止 1A 复发
在 `tests/` 增加：
1. `test_compare_to_ref_actually_compares_book`：构造一个 ours 与 rice，故意让某一档价/量不同，断言 `compare_to_ref` **能 flag 到该盘口字段**（旧实现会漏报 → 测试失败 → 证明能抓住 bug）。
2. `test_eventwise_match_known_day`（可选，需要米筐/缓存）：对 `000001/2024-01-02`，断言连续段事件级命中率 == 100%。若 CI 无米筐，可用已缓存的 `outputs/ref/000001_2024-01-02.parquet`。

---

## 3. 次要 / 可延后（不阻塞本次验收）
- **性能**：`build_day_snapshots` 用 `events.at[i,col]` 逐行 + 每个网格点 `sorted()` 整簿，单日 ~55–70s。单票 595 天可接受；**扩展到多票/全市场前必须改**（用 numpy 数组遍历事件、用 `SortedDict` 增量维护 top-N、或 Numba）。本次不要求做，但在 README/PLAN 标注为 Phase 5 前置。
- **`prev_close` 自动化**：`build-day` 现在要手填 `--prev-close 9.39`；可直接从米筐 ref 的 `prev_close` 列取，减少手工出错。
- 清理 `events.py` 里 `pd.to_datetime(...).dt.tz_localize(None)` 触发的 `timedelta generic unit` DeprecationWarning（非功能问题）。

---

## 4. 验收标准（硬指标，必须达成）
1. `compare_to_ref` 重写后，**确实比对买卖各 5 档价与量**（有测试证明）。
2. `000001/2024-01-02`：**连续段事件级命中率 = 100%**（FIX-2）；开盘竞价 ≥ 98%、收盘竞价 = 100%。
3. 报告与 README **不再出现**基于死代码的 "book diff = 0 / 已对齐" 表述；改为给出真实命中率与对齐口径说明。
4. `pytest` 全绿，且新增的"防回归"测试在旧实现下会失败、新实现下通过。
5. 全深度 parquet 产物不变（仍保留每一档）。
6. **天数覆盖维持现状（约 26 天）即可，不要求也不允许本次扩到 595 天**。报告里 "Manifest coverage: 26/595" 是预期值、不是缺陷。是否跑满全历史是 mentor 决定的后续事项，与本次修复无关。

---

## 5. 禁止事项
- ❌ 不要改 `orderbook.py / auction.py / events.py / sessions.py` 的重建逻辑去"凑"米筐——引擎已证明正确，改了只会引入错误。
- ❌ 不要再用"调一个固定 offset / 容差"的方式把差异藏掉。差异要么用瞬间对齐消除，要么如实报告并归因。
- ❌ 不要把"盘口没比"伪装成"盘口无差异"。

---

## 6. 建议执行顺序
1. FIX-4 的第 1 个测试先写（红）——它会暴露 1A。
2. FIX-1 重写 `compare_to_ref`（让测试转绿，且真正比盘口）。
3. FIX-2 加事件级瞬间对齐校验，在 `000001/2024-01-02` 上验出连续段 100%。
4. FIX-3 重生成报告、改 README 措辞。
5. **只在已存在的天上刷新对比与报告，不重建快照、不扩量**（见顶部护栏）：
   - 先确定已存在的天数 `N`（数 `outputs/snapshots/code=000001/date=*/` 分区数）。
   - 重新对比（读已存在 parquet + 用修好的 `compare_to_ref` 重算 diffs，写回 summary）：
     `build-range --code 000001 --compare-ref --skip-existing --max-days N --replace-summary`
     （`--skip-existing` 保证已建天只读不重建；`--max-days N` 把范围钉死在已建天；这些天每天 < 1s。）
   - 重生成报告：`report-range --code 000001`。
   - 头条"做对了"的证据用 FIX-2 在 `000001/2024-01-02` 单日产出，不依赖批量。
6. 自检全部"第 4 节验收标准"，逐条确认。

> 注：当前 `outputs/reports/` 下的 `diffs.csv` 与 summary 里的 `book_diff_rows/stat_diff_rows` 是用有 bug 的 `compare_to_ref` 生成的（盘口从未比），属**陈旧/无效数据**，需按上面第 5 步在已存在天上重算覆盖；但**不要**借机重建快照或扩到新日期。

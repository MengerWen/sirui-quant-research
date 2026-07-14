# 修正计划 02：沪市墙钟对齐(c2=0.0) + 竞价零成交编码 + 展示口径（交给 Codex 执行）

> 沪深各 7 天的**核心正确性已验证**：每个 (票×日)
> `c1_exact_rate=1.0`、`cont_volume_keyed_hit_rate=1.0`（连续段按成交量不变量对齐米筐，已人工独立复核）。
> 本次只修两处**非核心**问题（一处展示误导、一处竞价边界 tick），**不要动重建状态机的撮合/扣减逻辑**。

---

## ⚠️ 范围与算力护栏（最高优先级，先读）
- ❌ 不跑全 595 天 / 不裸 `build-range`。
- ✅ 只在**已构建的 7 天 × 2 票**（`600000`、`000001`，`available_dates()[:7]`）范围内工作。
- ✅ Fix A 只改对比/展示代码，**不需要重建任何快照**（读现有 parquet 即可）。
- ✅ Fix B 改了竞价编码，**需要重建这 14 个 (票×日) 的 100ms+3s 快照**（每天几十秒，总计 ~10 分钟，可接受）；**仅限这 14 天**，不得外扩。
- ✅ 米筐取数全部走 `outputs/ref/` 缓存。

---

## 0. 两个已查清的根因（带证据，照此修，不要重新推断）

### 根因 A：沪市 `c2_wallclock_match_rate = 0.0` 是**对齐假象**，不是重建错误
- 实测：**米筐沪市(SSE) tick 时间戳带 ~0.7 秒亚秒偏移**（如 `09:15:00.747`、末点 `15:00:03.746`），而我方 3s 快照网格是**整秒** `09:15:00.000`。两者**共享时间戳 = 0 个**。
- `compare_to_ref` 里 `_align_snapshot_row` 用的是**前向窗口** `[T, T+align_window_ms(=300)]`。沪市 ref 的 `T=09:15:00.747`，离它最近的我方点是 `09:15:00.000`（在 T 之前 0.747s，落在前向窗外）→ 每行都对齐失败 → 全部记为 `__alignment__` 差异 → `match_rate=0.0`。
- 佐证：把 `align_window_ms` 放宽到 3000ms，沪市 `match_rate` 立刻回到 **0.859**。深市米筐 tick 恰在整 3 秒上 → 对齐正常 → c2≈0.95。
- **结论**：纯属"米筐沪深打标方式不同 + 前向窗太窄"的对齐口径问题。权威指标 `cont_volume_keyed_hit_rate` 已是 100%，与此无关。

### 根因 B：竞价边界 tick `auction_hit 97–99%` —— 无交叉时应编码为 (0,0,0)
- 实测：每天差的 1–2 个点都是**竞价首刻**（`09:15:00` 或 `14:57:00`）。此刻累积簿**未交叉**（无重叠成交），最大可成交量 `matched_vol == 0`，米筐报 `indic=(price 0, vol 0, imbalance 0)`。
- 但我方 `auction.indicative_auction` 在 `matched==0` 时仍返回一个 tie-break 的**非零价**（带非零 imbalance）→ 签名 `(px, matched, imb)` 与米筐 `(0,0,0)` 不一致。
- **结论**：是我方竞价编码在"无交叉"这一退化情形下的小瑕疵；应让"无可成交量"时输出 `(0,0,0)`，与交易所/米筐口径一致。

---

## Fix A（必做）：沪市墙钟对齐 + 给 mentor 的展示口径

### A1. 让 `compare_to_ref` 的墙钟对齐对"不在我方网格上的米筐时间戳"鲁棒
- 把 `_align_snapshot_row` 的**前向窗口**改为**就近对齐（容差内取最近，向后兜底）**：
  - 在 `[T - tol, T + tol]` 内找候选（建议 `tol = 1600ms`，即 3s 步长的一半多一点，足以跨过沪市 ~0.7s 偏移）；
  - 连续段优先选 `cum_vol == ref.volume` 的我方点，否则取**离 T 最近**的我方点（等价于把米筐 T 归到它所属的 3s 桶）。
  - 兼容深市（偏移 0，最近点即精确点，结果不变 ~0.95）与沪市（偏移 ~0.7s，归到整秒点）。
- 这是**辅助指标的对齐修复**，**不得**借此放宽字段比较容差或制造虚高；修完沪市 c2 应落在和深市同量级（~0.85–0.95），残差仍是真实的"米筐标签滞后/偏移"，如实保留。
- 加注释说明：米筐沪市 tick 带亚秒偏移，故用就近对齐。

### A2. 展示口径：头条用权威指标，c2 降级为诊断指标并加脚注
在 `render-sz-sh`（`summary_sz_vs_sh.{csv,png}`）、`notebooks/05_sz_sh.ipynb`、README 中：
- **把 `c1_exact_rate`、`cont_volume_keyed_hit_rate`、`auction_hit_rate` 作为头条正确性列**（放在前面、醒目）；这三列才是"做对了"的判据。
- `c2_wallclock_match_rate` **明确标注为"辅助/诊断指标"**，并加一行脚注（中文）：
  > "墙钟对齐为诊断用途，受米筐快照打标时刻与逐笔事件时间的差异影响（深市标签滞后约 0.1–1s；**沪市时间戳带约 0.7s 亚秒偏移**），故数值偏低且沪深不可直接横比；**正确性以"成交量对齐命中率"列为准**。"
- 目的：mentor 看表时一眼看到 100% 的权威列，不会被 c2 的数字误导。

---

## Fix B（推荐，含重建）：竞价无交叉时编码为 (0,0,0)
- 改 `auction.indicative_auction`：当算出的 `matched == 0`（簿未交叉、无可成交量）时，**返回 `IndicativeAuction(price_i=0, matched_vol=0, imbalance=0)`**。其余（`matched>0`）逻辑保持不变。
- 影响面：`snapshot.py` 建簿时会把竞价编码写进 parquet（`indic_*` 与宽表 `a1/b1`），故**需重建这 14 个 (票×日) 的 100ms+3s**；`eventwise-ref` 在回放时实时调用 `indicative_auction`，自动反映修复。
- **残留处理（重要）**：重建后若仍有竞价点不命中，需逐个判别：
  - 若米筐 `(0,0,0)` 而我方 `matched>0`（簿确有交叉）→ 这是**米筐首刻占位**，属口径差异，**如实排除并在报告注明**，**不得强行造相等**；
  - 其余应已被本修复解决（auction_hit 趋近 100%）。

---

## 测试（`tests/`）
1. `test_indicative_auction_uncrossed_book_is_zero`：构造一个**未交叉**的簿（最高买价 < 最低卖价），断言 `indicative_auction(...) == IndicativeAuction(0,0,0)`。
2. `test_indicative_auction_crossed_unchanged`：已有的"246000/9.80/-9600"用例仍通过（确认 `matched>0` 行为未变）。
3. `test_align_to_ref_with_subsecond_offset`：构造 ref 时间戳带 ~0.7s 偏移、我方 3s 在整秒，断言 `compare_to_ref` 能对齐（不再全是 `__alignment__`），且深市(偏移0)结果不变。
4. `pytest` 全绿。

---

## 重新验证与验收（硬指标）
对 `{600000, 000001} × 前 7 个交易日`，重跑 compare3 / eventwise-ref / render-sz-sh（Fix B 后先重建这 14 天的 100ms+3s），确认：
1. **回归不变**：`c1_exact_rate=1.0`、`c1_mismatch=0`、`cont_volume_keyed_hit_rate=1.0`，全部 14 天**保持 100%**（Fix A/B 绝不能破坏核心）。
2. **Fix B 生效**：`auction_hit_rate` 每天 = 100%（或仅剩"米筐首刻占位"类残留，且已如实排除/注明）。
3. **Fix A 生效**：沪市 `c2_wallclock_match_rate` 不再是 0.0，落到与深市同量级（~0.85–0.95），且其成因已脚注。
4. `summary_sz_vs_sh.{csv,png}` 头条为权威指标、c2 降级带脚注；notebook/README 同步。
5. 新增测试在旧实现下会失败、新实现下通过；`pytest` 全绿。
6. 覆盖严格维持这 7 天 × 2 票；**绝不**外扩、**绝不**裸 `build-range`。

---

## 禁止事项
- ❌ 不改 `orderbook.py / events.py / snapshot.py / sessions.py` 的撮合/扣减/网格逻辑（核心已验证正确）。`auction.py` 仅做 Fix B 这一处"matched==0→(0,0,0)"的明确修改。
- ❌ 不用调 offset / 加容差 / 改判据把 c2 或 auction 的差异"做高"；残差一律如实报告并归因。
- ❌ 不重建 7 天以外的任何产物；不跑全 595 天。

---

## 建议执行顺序
1. Fix A1（对齐鲁棒化）+ 测试 3；重跑 compare3 看沪市 c2 由 0.0 变为正常量级。
2. Fix B（auction 编码）+ 测试 1/2；重建这 14 天的 100ms+3s。
3. 重跑 eventwise-ref / compare3 / render-sz-sh；核对 §"重新验证与验收"。
4. A2 展示口径 + 文档同步（头条权威指标、c2 脚注）。
5. 逐条对照验收自检；如有残留竞价点，按"残留处理"如实归因。

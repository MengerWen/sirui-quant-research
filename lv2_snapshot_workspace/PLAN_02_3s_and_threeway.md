# 计划 02：构建 3s 快照 + 三方对比验证（交给 Codex 执行）

> 当前 100ms 快照引擎已验证正确
> （`000001/2024-01-02` 连续段按成交量不变量对齐米筐 4743/4743 = 100%）。
> 本次目标：**额外构建一份"3 秒快照"**，并把
> **① 我方 100ms 快照 ② 我方 3s 快照 ③ 米筐 3s 快照** 三者放在一起对比，证明构建正确性。
> **大量复用已有 100ms 的代码**，新增代码要最小化。**不要改重建引擎逻辑**。

---

## ⚠️ 范围与算力护栏（最高优先级，先读）

- ❌ **不要跑全 595 天**；不要运行裸 `build-range`（会遍历整个 manifest）。
- ❌ **不要重建已有的 100ms 产物**（`outputs/snapshots/` 下已有 26 天）。100ms 已正确，无需重生成。
- ✅ 本次核心交付只需 **`000001 / 2024-01-02` 单日**：100ms（已存在/可单日重建）+ 3s（新建，单日）+ 米筐 3s（已缓存 `outputs/ref/`）。
- ✅ 3s 网格点数是 100ms 的 1/30（单日约 ~5000 → ~160 点……实为 ~4800 点 vs 100ms 的 ~150000 点），**3s 构建很快**（几秒/天）。即便扩到已有的 26 天也廉价，但**仅限这 26 天**，且必须 `--skip-existing` + `--max-days 26`。
- ✅ 需要米筐取数时用已缓存的 `outputs/ref/000001_2024-01-02.parquet`，不要反复联网拉取。

---

## 0. 背景：为什么三方对比能证明正确性

- **米筐没有 100ms 快照，最高只有 3 秒**（已实测：相邻间隔最小 3.0s、锁定整 3 秒网格、API 拒绝 `1s/100ms`）。所以 100ms 是我们自己合成的，**无法在 100ms 粒度上直接对真值**。
- 三方对比把链条补全：
  - **C1：我方 3s ＝ 我方 100ms 在 3s 时间戳上的取样** → 证明 3s 与 100ms 是同一套重建、3s 路径没引入新错误（应**逐字段完全相等**）。
  - **C2：我方 3s ＝ 米筐 3s** → 证明我们的重建 ＝ 官方真值（用成交量不变量对齐时 100%；墙钟对齐有可解释的小残差）。
  - 二者结合 ⇒ 我方 100ms 在 3s 真值点上正确，且 100ms 的细帧是同一引擎的自然加密 ⇒ 整体可信。

---

## 1. 关键设计决定（务必照此，消除歧义）

### 1.1 "3s 快照"的定义：同一引擎、同一规则、只换网格步长
3s 快照 = 用**完全相同的 `build_snapshots` 引擎**，把网格步长从 100ms 换成 **3000ms**，其余一切（"≤t 最后状态"规则、集合竞价指示性编码、全深度+5档宽表+统计字段、phase 判定）**全部复用**。

**关键事实（已核对 `sessions.iter_time_grid`）**：现有 `iter_time_grid(day, grid_ms=3000)` 产出的点恰好就是米筐的 3 秒标签：
```
09:15:00,09:15:03,…,09:24:57 | 09:25:00 | 09:30:00,…,11:30:00 | 13:00:00,…,14:56:57 | 14:57:00,…,14:59:57 | 15:00:00
```
端点与米筐一致（米筐连续段 13:00–15:00 不在 14:57 断开，我们靠 phase 在 14:57:00 起切到 `close_call` 指示性编码即可，已验证米筐 14:57:00 起也是指示性）。因此 **3s 构建几乎零新代码**：`build_day_snapshots(code, date, grid_ms=3000, ...)` 直接可用（`grid_ms` 参数已存在）。

> 米筐当天会比满 3s 网格少 ~80 个点（生成/网络丢点）。我方 3s 网格是**超集**，对比时按 `dt` 取**交集**（只在米筐有点处比）。

### 1.2 C1 必须是"完全相等"，不是"近似"
3000ms 是 100ms 的整数倍，3s 网格点 ⊂ 100ms 网格点；同一引擎、同一"≤t"规则，在同一时间戳处理的事件集合完全相同 ⇒ **我方 3s 与 我方 100ms 在共享 3s 时间戳上必须逐字段（全深度 + 5档 + 统计 + 竞价编码）完全相等**。这是一个**硬不变量**：若出现任何不等，是 bug，必须定位修复，**不得用容差掩盖**。

### 1.3 与米筐对齐的两种口径（复用已有结论，二者都要报）
- **成交量/成交笔数不变量对齐（权威，目标 100%）**：复用 `validate_against_ref_eventwise`（已实现），它按累计成交量匹配，给出连续段命中率（`000001/2024-01-02` 已验 100%）。这是"做对了"的判定。
- **墙钟对齐（≤T，辅助）**：复用 `compare_to_ref`（已实现，`ref_offset_ms=0`、`align_window_ms=300`）。会有 ~0.7% 小残差，**如实报告并标注成因**：米筐 3s 快照的时间戳标签滞后逐笔事件时间 0~~1s（已实测），属对齐口径问题，非重建错误。

---

## 2. 需要做的改动（最小化，按文件列出）

### 2.1 `cli.py`
- 给 `build-day` 与 `build-range` 增 `--grid-ms`（默认 100）。透传到 `build_day_snapshots(..., grid_ms=...)`。
- **输出路径按 grid 区分，且不覆盖已有 100ms 产物**：
  - `build-day`：写 `outputs/sample/{code}_{date}_{grid_label}.parquet`，其中 `grid_label ∈ {100ms,3s}`（如 `grid_ms>=1000` 用 `f"{grid_ms//1000}s"`，否则 `f"{grid_ms}ms"`）。
  - `build-range`：写 `outputs/snapshots/code={code}/grid={grid_label}/date={date}/snapshots.parquet`。
    （已有的 100ms 文件在 `…/code=000001/date=…/`，**不要动**；新 3s 走带 `grid=` 的新路径。可在 README 注明历史 100ms 路径未带 grid 分区，后续统一时再迁移；本次不迁移。）
- 新增子命令 `compare3`（三方对比，见 2.3）：参数 `--code --date --grid-ms-fine 100 --grid-ms-coarse 3000 --align-window-ms 300`，产出对比表与汇总（见 §4）。

### 2.2 `sessions.py` / `snapshot.py`
- 基本无需改：`grid_ms=3000` 已能正确产出 3s 网格与各 phase。**只做一件事**：确认/补一个轻量断言或单测，保证 `iter_time_grid(day, grid_ms=3000)` 的点都落在整 3 秒、且 ⊆ `iter_time_grid(day, grid_ms=100)`（防回归）。

### 2.3 `validate.py`：新增 `compare_three_way(...)`
签名建议：
```python
def compare_three_way(fine: pd.DataFrame, coarse: pd.DataFrame, ref: pd.DataFrame,
                      *, top_n: int = 5, align_window_ms: int = 300) -> tuple[pd.DataFrame, dict]:
```
逻辑：
1. **C1（coarse vs fine）**：把 `fine`（100ms）筛到 3s 时间戳，与 `coarse`（3s）按 `dt` 内连接，逐字段（全深度列 + `a1..b5`/`*_v` + `last/open/high/low/cum_vol/cum_amt/n_trades` + `phase` + `indic_*`）比较。**要求完全相等**；返回不等清单（应为空）。
2. **C2（coarse vs 米筐）**：复用 `compare_to_ref(coarse, ref, ...)` 得到墙钟逐档对比（含匹配率与差异明细）。
3. 组装一张**三方并排宽表**（每行一个米筐 3s 时间戳）：
   `dt, phase, [fine: a1..a5,b1..b5,a*_v,b*_v,last,cum_vol], [coarse: 同], [rice: a1..a5,...,volume,num_trades], c1_equal(bool), c2_match(bool)`。
4. 返回 `(并排表, summary)`，`summary` 含：`c1_exact_rate`（目标 1.0）、`c1_mismatch_count`、`c2_wallclock_match_rate`、对比点数、各字段差异计数。
5. 自检断言：C1 比较的字段集合必须含 ≥10 个盘口档位列（沿用 `compare_to_ref` 的防回归思路），否则 raise。
> 权威的 100% 用 `validate_against_ref_eventwise` 单独给（事件级、成交量对齐），在报告里引用；`compare_three_way` 负责"三方并排 + C1 完全相等 + C2 墙钟"。

---

## 3. 产出（写到 `outputs/`，已 gitignore）

针对 `000001 / 2024-01-02`：
1. `outputs/sample/000001_2024-01-02_100ms.parquet`（已有/可单日重建）。
2. `outputs/sample/000001_2024-01-02_3s.parquet`（新建：`build-day --grid-ms 3000`）。
3. `outputs/reports/threeway/code=000001/date=2024-01-02/`：
   - `sidebyside.csv`（三方并排表，§2.3 第 3 点）。
   - `summary.csv`（C1/C2 指标 + 事件级 100% 引用）。
4. notebook 新增一节（建议放 `notebooks/03_validation_report.ipynb` 或新建 `04_threeway_3s.ipynb`）：
   - 打印 summary：C1 完全相等率（应 100%）、C2 墙钟匹配率、事件级成交量对齐命中率（应 100%）。
   - 展示并排表的若干代表行：①一个连续点三方全等；②一个集合竞价点（指示性编码三方一致）；③一个开盘后高强度点（墙钟下我方 3s 与米筐有小差、但事件级对齐一致）。
   - 画图：把 `bid1/ask1`（或 `last`）随时间画出 100ms（细线）、我方 3s（点）、米筐 3s（点）三条，直观显示 3s 是 100ms 的取样、且与米筐重合；可加一张"我方3s − 米筐3s"的差异时间线。

---

## 4. 测试（`tests/`）
1. `test_3s_grid_is_subset_of_100ms_and_on_3s`：`iter_time_grid(day,3000)` 全部落在整 3 秒，且是 `iter_time_grid(day,100)` 的子集。
2. `test_coarse_equals_fine_on_shared_timestamps`：用一段小合成事件流，分别 `build_snapshots(grid_ms=100)` 与 `grid_ms=3000)`，断言在共享 3s 时间戳上**逐字段完全相等**。
3. `test_compare_three_way_flags_c1_mismatch`：构造 coarse 与 fine 在某档故意不同，断言 `compare_three_way` 的 C1 能 flag 到（防回归）。
4. `pytest` 全绿。

---

## 5. 验收标准（硬指标）
1. 能用 `build-day --grid-ms 3000` 产出 3s 快照，schema 与 100ms 一致，路径不覆盖 100ms 产物。
2. **C1：我方 3s 与 我方 100ms 在 3s 时间戳上逐字段完全相等（mismatch = 0）**。这是必须达成的硬不变量。
3. **C2/事件级：`000001/2024-01-02` 连续段按成交量对齐米筐 = 100%**（`validate_against_ref_eventwise`）；墙钟对比如实报告（~99% + 成因说明），不得用容差掩盖。
4. 三方并排表 + 汇总 + notebook 展示齐全，能一眼看出"100ms ⊃ 3s ＝ 米筐 3s"。
5. 新增测试在旧实现下能失败、新实现下通过；`pytest` 全绿。
6. 覆盖维持单日（或最多已有 26 天），**绝不**扩到 595 天，**绝不**重建已有 100ms。

---

## 6. 禁止事项
- ❌ 不改 `orderbook.py / auction.py / events.py / snapshot.py` 的重建逻辑。
- ❌ 不跑全 595 天 / 不跑裸 `build-range` / 不重建已有 100ms 产物。
- ❌ 不用"调 offset / 加容差"把 C1 或 C2 的差异藏掉。C1 必须真相等；C2 残差必须如实报告并归因。

---

## 7. 建议执行顺序
1. CLI 加 `--grid-ms` + 区分输出路径；`build-day --code 000001 --date 2024-01-02 --grid-ms 3000 --prev-close 9.39` 产出 3s。
2. 写测试 1/2（红→绿），确认 3s ＝ 100ms 取样这一不变量成立。
3. 实现 `compare_three_way` + 测试 3；`compare3 --code 000001 --date 2024-01-02` 产出并排表与汇总。
4. 跑 `eventwise-ref --code 000001 --date 2024-01-02`（已存在）拿权威 100%。
5. notebook 出三方对比的表与图。
6. 逐条对照"第 5 节验收标准"自检。

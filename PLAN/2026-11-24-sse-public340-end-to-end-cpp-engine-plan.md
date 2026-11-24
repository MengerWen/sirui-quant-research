# 沪市开盘五分钟 340 列端到端 C++ 引擎重构与 C++ 硬门禁实施计划（总纲子计划 B1）

- **所属总纲**：[思瑞项目全栈 C++ 底座迁移总纲（Master Plan）](2026-11-24-project-wide-cpp-migration-master-plan.md)（本文件对应总纲 **Layer 0 + Phase B1**，其他业务线如 Phase A 公共底座、B2 深市去壳、B3 两市定参、C 训练/回测/N04、D `dashboard` 与存量清单清零见总纲及各自独立子轨道）
- **制定日期**：2026-11-24
- **基准代码版本**：`sirui-quant-research` `main`（参考 `8c29cc1ae` 及 `01a20b70` 暂停交接点 `082e2035b`）
- **责任范围**：
  1. **主线**：参照深市 `因子/algobench/experiments/szse344_cpp/` 的端到端一体化 C++ 架构，在独立目录 `因子/algobench/experiments/sse340_cpp/` 建设沪市 340 列正式因子端到端 C++ 引擎，彻底替换当前 Python/Pandas 逐股主路径（`FormalFactorEngine`）。
  2. **同步门禁**：补强 `AGENTS.md` 与 `sirui-quant-research/docs/agents/cpp-migration.md` 中的 C++ 迁移与性能提速硬约束，堵住“在 Python 主框架里做局部微调、写 3 倍于 C++ 的 Python 补丁”的跑偏通道。
- **不纳入本次范围**：不对 `2026-11-22-project-python-migration-inventory.csv` 中 3,600+ 历史脚本逐一迁仓；M1 期间不修改已签收的 `因子/algobench/experiments/szse344_cpp/` 源码（零回归影响深市 N02-p1）；不启动未授权的 601/683 日全历史正式重算。

---

## 1. 问题诊断与立项依据（为什么必须换路线）

2026-11-24 会话 `01a20b70` 持续 9 小时、提交 53 次核心修改（其中 **42 次纯改 Python、未碰一行 C++**，`.py` 新增 `+2,274/-687` 行 vs `.cpp/.hpp` `+623/-185` 行），P75 完整冷读墙钟仅从基线 `233.659s` 波动到最好 `194.299s`、末轮 `232.021s`。实测根因明确：

| 对比维度 | 深市 N02-p1（`1e202ef4a`） | 沪市现行入口（`run_sse_public340_factor_production.py`） | 关键差距 |
| --- | --- | --- | --- |
| P75 数据量 | 2026-03-19：2,884 股，2,422 万行，344 列 | 2024-10-29：2,266 股，1,520 万行，340 列 | 沪市行数少 37% |
| 核心执行架构 | `szse344_cpp` 单进程端到端 C++ 二进制 + `opening-stock-stream` 内部多线程，零 Pandas、零跨语言往返 | 16 个 Python `ProcessPoolExecutor` 进程跑 3 万+ 行 Python/Pandas 引擎，零碎 ctypes 调 `.so` | **架构代差** |
| P75 CPU 核秒 | **214.1–217.3 核秒**（0.075 核秒/股） | **1,921–2,758 核秒**（去最慢 3 股后普通股仍耗 **1,368–2,049 核秒**，0.63–0.90 核秒/股） | **高 ~10×** |
| P75 峰值内存 | **5.16–5.33 GiB** | **32.89–44.76 GiB** | **高 7–8×** |
| P75 最快完整墙钟 | **23.10 秒** | **194.30 秒** | **慢 ~9×** |
| 极端日完整签收 | `001391`（1.99 亿 BBO 边）：**140.90 秒 / 1,062.6 核秒 / 26.87 GiB** | `600930`（5.60 亿 BBO 边）：**12,384.37 秒 / 16,455.6 核秒 / 92.36 GiB** | **慢 88×** |

**三本硬账**：
1. **普通股 Python 税（P75 总 CPU 的 70%+）**：2,168 只普通股留在 Python/Pandas 里烧掉 ~1,500–2,000 核秒，即使 16 核 100% 满载、重股耗时为 0，算术下限仍在 95–125 秒，永远不可能进入深市 20–30 秒量级。
2. **重股与极端股尾延迟**：P75 的 `600839` 单股 96–142 秒；极端日 `600930` 本侧卖单 BBO 扫 542.53 亿乘积仅产出 2.30 亿唯一边（前 7% 乘积生成 81% 边），F40 含 69.87 亿候选 / 27.03 亿正边。
3. **频道时钟与对象发布固定开销**：P75 建 6 路频道时钟 + 序列化发布占 **15–38 秒**，四来源发布验入占 **4–40 秒**。不解决这一段，即使计算时间为 0 也无法达到 10 秒目标。

---

## 2. 防跑偏红线（Hard Guardrails — 全程强制执行）

本计划执行期间，以下红线具有最高优先级，**违反任一条即视为路线偏离，必须立即停止并回退修正**：

1. **禁止继续在 Python 因子主路径里微优化**
   - 禁止以“提速”为由修改 `formal_engine.py`、`formal_scorers.py`、`formal_response_engine.py`、`formal_pairing.py`、`formal_pair_reducers.py`、`formal_response_templates.py`、`formal_bbo_matching.py`、`sse_public_adapter.py`、`formal_sse_depth.py` 的 Python 计算逻辑（仅允许在必要时修复已证实的参考 bug 或暴露只读校验钩子）。
   - **禁止纯 Python 提速提交**：除 Stage 0 规则文档和极薄的 CLI/协议胶水层（如调用 `sse340_page_probe` 的流式封包与解包）外，新写计算代码、测试夹具和主执行路径一律使用 C++。
2. **禁止用“局部合成加速比”替代架构进度**
   - 合成样本仅用于证明正确性（逐位一致）和单内核回归；**绝不将“某函数从 40ms 降到 2ms”计作本计划里程碑进展**。
   - 每次阶段报告必须同时列明：全池观测 CPU 核秒、普通股核秒（剔除最慢 3 股）、峰值内存 GiB、端到端冷读墙钟、以及本阶段 `.cpp/.hpp` 与 `.py` 的新增行数比。
3. **零改动影响深市 `szse344_cpp`**
   - M1 期间不得修改 `因子/algobench/experiments/szse344_cpp/` 中任何已签收源码；沪市在 `因子/algobench/experiments/sse340_cpp/` 独立演进。只有通过 M1 全池签收后，才在后续专项中评估抽公共 `opening_cpp`。
4. **科学口径与精确度零妥协**
   - 冻结正式参数（601 日参数包 `runtime_sha256 = 36a3f59383eaabe00e088cc4eca9d50b7bc30ca1c1cbe1a29ff34d873b1dffb9`、340 列清单 `old=272, cancel_buy=24, cancel_sell=24, depth=20`）与历史签收基线逐位对齐（浮点位型、符号零、缺失位置、四来源面板字节、逐单科学审计、六频道时钟）。
   - 复用与 `szse344_cpp` 相同的冻结数学依赖（NumPy SVML 汇编、PocketFFT + OpenBLAS、SciPy `rectangular_lsap.cpp`、OpenSSL `libcrypto`、Arrow C++），确保跨语言零 ULP 漂移。
5. **严守仓库并发与工作区卫生**
   - 启动前先核对 `git status`，当前主工作目录存在其他任务的未提交改动与未跟踪文件（如 `scripts/run_intraday_n04_ledger.py`、`因子/algobench/native/Makefile` 等），**严禁暂存、覆盖或顺带提交非本任务文件**。
   - 服务器运行继续遵守 16 核、100 GiB、零 swap 与共享 guard 锁规约，不中断其他运行中任务。

---

## 3. 分阶段性能目标与核秒预算

所有全池计时统一按 **16 核、100 GiB、零 swap**，边界为**从冷读首条取数到四来源/合并 340 列、逐单审计与频道时钟独立持久回读签收**。

### 里程碑 M1（P0 — 消除 10× 架构代差，对齐深市量级）

| 指标（P75 `2024-10-29`，2,266 股） | 当前基线（`58d934e60` / `6209a88c6`） | M1 验收硬门 |
| --- | ---: | ---: |
| 全池逐股计算 CPU（剔除最慢 3 股） | 1,700–2,260 核秒 | **≤ 200 核秒**（对标深市 214 核秒全池） |
| 全池总 CPU 核秒（含 600839） | 2,086–2,758 核秒 | **≤ 320 核秒** |
| 单股 `600839` 计算墙钟 | 95.9–144.3 秒 | **≤ 25 秒**（C++ 内部多线程借核） |
| 峰值内存 | 32.9–44.8 GiB | **≤ 12 GiB**（零 swap） |
| P75 端到端冷读墙钟（含建钟与发布） | 194.3–233.7 秒 | **≤ 35 秒**（纯计算窗口 ≤ 22 秒） |
| 正确性 | 参考基准 | 2,266 股 × 340 列逐位一致、四来源/审计/六时钟独立回读通过 |

### 里程碑 M2（P1 — 压平建钟/发布固定开销 + 攻克极端日 `600930`，冲刺终极门）

| 指标 | M1 预期状态 | M2 终极目标 | 止损 / 上报触发条件 |
| --- | --- | --- | --- |
| P75 `2024-10-29` 端到端冷读 | ≤ 35 秒 | **≤ 10 秒** | 若建钟+Doris 取数+S3 持久回读的纯 I/O 下限已超过 6–7 秒，给出精确 I/O 拆账与方案取舍（如对象协议/时钟格式/流式重叠）后上报 |
| 极端日 `2025-07-16`（含 `600930`） | 首次全 C++ 完整签收基准 | **≤ 60 秒**（16 核、≤ 100 GiB、零 swap） | 若在零近似前提下完成精确覆盖剪枝与全 C++ 多线程并行后仍证明存在物理下限（> 60 秒），连续 2 轮真行情无量级突破时停止空转，提交数学下界与可选方案交用户决策 |
| 连续两日（`2025-02-10`–`11`）& 留出日（`2024-10-31`） | 同步验签 | 同版全通过、零退步 | — |

---

## 4. 目标架构：`sse340_cpp` 与 `szse344_cpp` 逐模块映射

目录位置：`因子/algobench/experiments/sse340_cpp/`
构建产物：`libsse340_page_core.so` + 独立可执行文件 `sse340_page_probe`（支持单股模式与 `opening-stock-stream` 长驻多线程二进制管道模式，无 `libpython` 依赖）。

### 4.1 沪市特异层（需按沪市严格合同在 `sse340_cpp` 中实现）

| 模块 | 输入与职责 | 现有可复用的 C++ / 合同源 |
| --- | --- | --- |
| `sse_page_envelope` / `page_core.cpp` | 读取沪市三表 Arrow IPC 页（`SHPAGES1`）+ 该股所属频道的 `ChannelSequenceIndex` 紧凑切片（或通道映射表）+ 冻结参数配置；输出与深市同构的单包 Arrow IPC（`factors`, `proxies`, `order_maxima`, `matching`, `f40_matching_edges`, `cancel`, `depth`, `audits`） | 参照 `szse344_cpp/page_core.cpp`、`page_cli.cpp`、`page_stock_stream.cpp` |
| `sse_clock_map.cpp/.hpp` | 频道时钟序映射（`EQUITY_CLOCK`），在 C++ 内直接完成源序列检验、09:30–09:35 窗口切分与频道序号对齐，淘汰 Python 侧逐股加载/拷贝 | 已有 `因子/algobench/native/sse_clock_support.cpp`、`sse_event_order.cpp`、`sse_phase_status.cpp` |
| `sse_opening_replay.cpp/.hpp` | 沪市原生账本 `sse-native-resting-v2` + 公开订单事实投影 + 公开价位深度（`public_level_before`）+ FIFO 队列前态 + `substitute_public_input` 逻辑事件/前后态/生命周期数组构造，**全部留在 C++ 结构体/连续数组，不物化 Pandas DataFrame** | 已有 `因子/algobench/native/sse_order_ledger.cpp`、`sse_public_levels.cpp`；精确对齐 `sse_public_adapter.py` 与 `sse_visible_input.py` |
| `sse_opening_depth.cpp/.hpp` | 沪市公开深度 **20 列**（`score_public_depth` + `aggregate_depth_match` 的纯数值路径，`requires_identified_aggregate=True`），直接消费 `sse_opening_replay` 检查点与 `public_excess_cancel` | 对齐 `formal_sse_depth.py` 与 `depth_match_factors.py` |

### 4.2 两市高度同构层（按 `szse344_cpp` 对应模块迁移至 `sse340_cpp`，保持零 Pandas）

| 模块（`sse340_cpp/`） | 对应 `szse344_cpp/` 蓝本 | 覆盖因子 / 职责 | 需核对的沪市差异点 |
| --- | --- | --- | --- |
| `opening_impacts.cpp/.hpp` | `szse344_cpp/opening_impacts.cpp` | 市场冲击前态与成对冲击事件 | 核对沪市公开前后态列与不可观测掩码 |
| `opening_window_states.cpp/.hpp` | `szse344_cpp/opening_window_states.cpp` | 窗口状态与价格/收益率序列 | 核对沪市事件坐标与 `win_0930_0935` 边界 |
| `opening_cancel_lifecycle.cpp/.hpp` | `szse344_cpp/opening_cancel_lifecycle.cpp` | 撤单基础因子（F02–F07）与生命周期 | 核对沪市 `public.lifecycle` 可见性与右删失口径 |
| `opening_cancel_phase.cpp/.hpp` | `szse344_cpp/opening_cancel_phase.cpp` | `cancel_buy` 24 列 + `cancel_sell` 24 列（PocketFFT） | 已有 `formal_cancel_phase_native.py` 在沪市逐位验证通过，可直接复用同一 Fourier 归约内核 |
| `opening_aggressive.cpp/.hpp` | `szse344_cpp/opening_aggressive.cpp` | F26/F27 激进簇与子序列 | 核对沪市公开初始量与成交腿方向恢复 |
| `opening_candidates.cpp/.hpp` | `szse344_cpp/opening_candidates.cpp` | 候选窗口扫描、重报（F10–F19）、冲击响应（F43–F47）、BBO（F42）与 `OpeningBboWindow` 覆盖证明 | 重点接入深市已验证的**序号前缀剪枝**与**实际报价窗覆盖证明**，支持单股重负载动态借核（`std::counting_semaphore<16>`） |
| `opening_chains.cpp/.hpp` | `szse344_cpp/opening_chains.cpp` | 订单链与 F28–F38、F51 | 对齐沪市 F51 公开五环与 `opening_math.hpp` 补偿求和 |
| `opening_f40.cpp` + `opening_f40_matching.cpp` | `szse344_cpp/opening_f40*.cpp` + `native/calibration_assignment.cpp` | F40 冰山片段、分组构图与稀疏/稠密精确指派（SciPy LSAP） | 支持买卖双侧 C++ 线程并行与有界图内存准入 |
| `opening_response_templates.cpp/.hpp` | `szse344_cpp/opening_response_templates.cpp` | 21 组响应模板与事件赢家 | 核对沪市 21 模板冻结谓词 |
| `opening_scored_orders.cpp/.hpp` | `szse344_cpp/opening_scored_orders.cpp` | 272 列 `old` 来源汇总（base + consensus + context + window + purpose） | 核对沪市 `scope_manifest(method_version=3)` 272 列精确顺序与空值口径 |
| `opening_attribution.cpp/.hpp` | `szse344_cpp/opening_attribution.cpp` | 四类逐单科学审计（`raw_consensus_orders`, `f63_scale_comparison`, `response_template_winners`, `f40_matching_edges`）与 OpenSSL SHA-256 | 必须与 `verify_in_memory_order_audits` 的 `content_sha256` 完全一致 |
| `page_stock_stream.cpp/.hpp` | `szse344_cpp/page_stock_stream.cpp` | C++ 长驻进程多线程池、内存准入与重股动态借核 | 替换 Python 16 进程 `ProcessPoolExecutor` |

---

## 5. 分阶段实施路线（严格按序推进，不得跳关）

### Stage 0：补强全项目 C++ 硬门禁（预计最短前置）
- **目标**：先立规矩，杜绝后续会话继续滑回 Python 微调。
- **改动文件**：
  1. `D:\MG\！Internship\26 Summer\❗思瑞投资\AGENTS.md`
  2. `sirui-quant-research/docs/agents/cpp-migration.md`
- **新增硬条款**：
  - **架构先于微调**：对端到端与目标差距 > 3× 的 Python 主路径，禁止在 Python 引擎内继续做逐函数微优化，必须先做核秒预算拆解并立项端到端 C++ 引擎替换。
  - **新建代码语言门禁**：新增自研计算模块、CLI、调度或提速实现默认用 C++；若在性能/迁移任务中提交纯 Python 代码改动，必须在提交说明和报告中逐条证明为何不能在 C++ 中完成，否则拒收。
  - **独立验证与代码占比审计**：每个阶段汇报必须附 `git diff --numstat` 的 `.cpp/.hpp` vs `.py` 行数统计，以及真实全池核秒/内存/墙钟，不再以合成微基准作为主进展指标。
- **验收**：规则文件更新完成、语义清晰且不与现有 `compute-efficiency.md` / `storage-lifecycle.md` 冲突，独立 commit 并 push。

### Stage 1：搭建 `sse340_cpp` 骨架与沪市输入/回放/辅助源闭环（68 列：`depth` 20 + `cancel_buy` 24 + `cancel_sell` 24）
- **交付物**：
  - `因子/algobench/experiments/sse340_cpp/` 构建脚本与最小 CLI/共享库（`libsse340_page_core.so`、`sse340_page_probe`），绑定冻结 Arrow + SVML + PocketFFT + OpenBLAS + SciPy LSAP + OpenSSL，确认 `ldd` 无 `libpython`。
  - 实现 `sse_clock_map` + `sse_opening_replay` + `sse_opening_depth` + `opening_cancel_phase`。
- **验收门（6 股真实 P75 样本：`600000`, `601318`, `601069`, `600580`, `600520`, `600839`）**：
  - 公开订单事实、盘口前后态、生命周期、20 列深度因子、48 列撤单相位因子与历史冻结参考**逐位一致**。
  - 单股 `sse_opening_replay + depth + cancel_phase` 耗时记录在案（零 Pandas 构造）。

### Stage 2：打通 `sse340_cpp` 全 340 列单股端到端计算与逐单审计（核心攻坚）
- **交付物**：
  - 分批次补齐 `sse340_cpp` 全部主引擎模块（每补完一个子家族立刻在 6 股真实 P75 样本上与冻结参考逐位对账，不等全部写完再调）：
    - **2a**：`opening_impacts` + `opening_window_states` + `opening_cancel_lifecycle`（F02–F07）+ `opening_aggressive`（F26–F27）
    - **2b**：`opening_candidates`（重报 F10–F19、冲击响应 F43–F47）+ `opening_chains`（F28–F38、F51）+ `opening_response_templates`（21 模板）
    - **2c**：`opening_f40` + `opening_f40_matching`（含买卖双侧 C++ 线程并行）+ `opening_candidates` BBO（F42，直接接入深市已验的有序序号前缀剪枝 + `OpeningBboWindow` 实际报价窗覆盖证明 + 动态借核）
    - **2d**：`opening_scored_orders`（272 列 `old`）+ `opening_attribution`（四类逐单审计 SHA-256 精确对齐）
- **验收门**：
  - 6 股真行情样本（含重股 `600839` 与中等股 `600520`）**全部 340 列、缺失位置、符号零、候选计数、四类逐单审计 SHA-256 逐位一致**。
  - `600839` 单股计算墙钟降到 **≤ 25 秒**（对比原 Python 路径 96–142 秒），单股峰值内存显著低于原 14.6 GiB。
  - 普通股（如 `600000` / `601318`）单股端到端 C++ 计算耗时降到 **≤ 50–150 毫秒**（对比原 Python 路径 ~1–4 秒）。

### Stage 3：全池 `opening-stock-stream` 替换 Python `ProcessPoolExecutor` —— 完成 M1 签收
- **交付物**：
  - 在 `sse340_cpp` 启用 `opening-stock-stream`（C++ 单进程内 16 线程 + 内存预算控制 + 重股动态借核，参考 `szse344_cpp/page_stock_stream.cpp`）。
  - 接入沪市正式生产入口（极薄驱动层：Doris 页取数 → 频道时钟 → 喂给 `sse340_page_probe opening-stock-stream` → 四来源合并 `merge_factor_panels` → 发布与持久回读），淘汰 16 个重型 Python scoring worker 进程。
- **验收门（M1 正式签收）**：
  - **P75 `2024-10-29` 全池 2,266 股冷读**：
    - 340 列逐位一致、四来源 Parquet 与历史签收对齐、逐股审计 & 月内方法审计 & 六频道时钟全部独立持久回读通过；
    - **普通股 CPU ≤ 200 核秒，全池总 CPU ≤ 320 核秒，峰值内存 ≤ 12 GiB（零 swap），P75 端到端墙钟 ≤ 35 秒**。
  - **同版补验**：连续两日（`2025-02-10`–`11`）与留出日（`2024-10-31`）全池独立回读通过。
  - **摸底极端日 `2025-07-16`（`600930`）**：在 M1 全 C++ 引擎下先跑出单股 `600930` 的精确分阶段计时（BBO 四侧枚举/构图/匹配、F40 枚举/构图/匹配、内存峰值），建立 M2 的真实 C++ 基线。

### Stage 4（M2）：建钟/取数/发布 C++ 化与流水线重叠 + 极端股 `600930` 算法级减量
仅在 M1 签收通过后进入本阶段，分两条清晰子线推进：
1. **子线 4A — 消灭 P75 非计算固定税（把 35s 往 ≤10s 压）**：
   - 将沪市 6 路频道时钟构建（当前 15–38 秒）移入 C++ 取数/归约管线：一次 Doris 预处理流式读取直接同时产出 C++ 内存股票页 + 6 路频道时钟（零 Pandas、零重复分组），时钟间隔编码（`878f376b9` 已验 27.4 MB → 3.76 MB）与后台异步发布和 C++ 股票评分完全重叠（保持“时钟全部远端回读签收成功后才签收日 COMMIT”的原子契约）。
   - 用已有 C++ `merge_factor_panels` + 原生对象传输压缩四来源落盘与回读开销。
   - **止损检查**：若实测 Doris 网络读盘 + S3 持久回读的纯外部 I/O 物理耗时已占 6–7 秒以上导致总墙钟卡在 10–15 秒，停止无效微调，出具分毫秒 I/O 证据表交用户确认是否放宽外部存储回读口径或保留当前最佳值。
2. **子线 4B — 极端日 `600930` BBO（542 亿乘积）与 F40（69.8 亿候选）精确算法减量（往 ≤60s 压）**：
   - 基于 Stage 3 测出的 `sse340_cpp` 下 `600930` 真实剖面，针对**重复事件×替换单乘积（236 乘积/唯一边）**设计精确等价的算法剪枝（不改变单条入选边、浮点位型或同分决胜键）：
     1. 检验 `OpeningBboWindow` 区间覆盖证明 + 同替换动作支配关系在 `600930` 完整本侧卖单上的真实跳过比例；
     2. 探索“按事件/替换单维度提前按幅度上界排序 + 严格上界截断（Branch-and-Bound）”及四侧 BBO + F40 在 C++ 单进程 16 核内的无拷贝并行调度。
   - **止损检查**：若在**严格零近似**合同下连续 2 种精确剪枝算法仍无法将 `600930` 单股压进 55 秒内，且理论算力测算证实剩余必算乘积数在 16 核上存在 > 60 秒物理下限，**立刻停止死磕**，向用户汇报：当前 M2 全 C++ 极端日实测成绩、剩余必算乘积下界、以及“保持精确放宽极端日时限 vs 经授权调整极端日候选窗口/口径”的量化取舍。

### Stage 5（后续可选，不阻塞 M1/M2）：抽公共 `opening_cpp`
- 待沪市 `sse340_cpp` 稳定交付后，另开专项把 `szse344_cpp` 与 `sse340_cpp` 的公共因子模块合并为共享 C++ 核心库，彻底消除两市维护分叉。

---

## 6. 每次汇报与交接的强制格式

执行本计划的 Codex 会话在每次阶段里程碑或暂停交接时，必须提供以下硬字段（缺一不可）：
1. **当前阶段与里程碑状态**：Stage 0–4 进度，M1 / M2 门禁通过/未通过清单。
2. **代码语言占比审计**：本阶段 `git diff --numstat` 的 `.cpp/.hpp` vs `.py` 净增行数与提交列表（证明未回退到 Python 微调）。
3. **真实全池四项核心指标**（16 核、100 GiB、零 swap）：普通股 CPU 核秒、全池总 CPU 核秒、峰值内存 GiB、端到端冷读墙钟（含建钟与发布分项）。
4. **独立验签凭证**：Git commit SHA、对象存储独立回读 SHA-256、340 列 / 四来源 / 审计 / 六时钟一致性结论。
5. **下一个决定性瓶颈与是否触发止损上报**。

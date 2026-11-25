# 思瑞项目全栈 C++ 底座迁移总纲（Master Plan）

- **制定日期**：2026-11-24
- **适用仓库**：
  1. 研究仓库 `sirui-quant-research`（现存 `.py` 3,222 文件 / 647,002 行 vs 自研 `.cpp/.hpp` 87 文件 / 23,645 行，占比 3.5%）
  2. 项目根目录 `D:\MG\！Internship\26 Summer\❗思瑞投资`（除子仓外现存 `.py` 277 文件 / 50,382 行 vs `.cpp/.hpp` 9 文件 / 1,214 行）
  3. 汇报看板 `D:\MG\！Internship\BUILD\汇报`（现存 `.py` 1,674 文件 / 353,382 行 vs `.cpp/.hpp` 19 文件 / 5,285 行）
- **终态定义（Definition of Done）**：
  1. **全部 8 条核心业务主线**（Doris 取数调度、guard 守护、沪市正式因子、深市正式因子、沪市定参、深市定参、日内研究/训练/回测/N04、dashboard 发布）均拥有**无 Python 解释器依赖的独立 C++ 主入口**（在清空 `PATH` 中的 Python 且二进制 `ldd` 无 `libpython` 的环境下跑通全链）。
  2. **所有新增自研功能默认使用 C++**，杜绝“保留 Python 主框架 + 外挂零碎 `.so` + 持续往 Python 写业务/微优化”的假迁移模式。
  3. **3,659 份存量 Python/Notebook 清单（`2026-11-22-project-python-migration-inventory.csv`）100% 清零 `requires review`**：每一份文件明确归入「现役迁 C++」「冻结对照（Oracle）隔离」「历史封存退役」三类之一。

---

## 1. 全项目现状诊断：为什么过去两天 C++ 迁移流于表面？

截至 2026-11-24 20:15 的仓库实测暴露出三个结构性漏洞：
1. **顶层外壳全是 Python**：8 条主线业务中 **0 条**脱离了 Python 顶层入口。哪怕计算核心最强的深市 N02-p1（`szse344_cpp`）仍靠 `run_szse344_cpp_aux_day.py` 在外层做取数、封包、对账和发布；沪市定参、深市定参、沪市正式因子更是重型 Python/Pandas 主框架。
2. **新写代码仍在扩大 Python 债**：2026-11-22 规约发布后，研究仓库新增 `.py` `+16,346/-3,606` 行 vs `.cpp/.hpp` `+10,766/-2,275` 行；2026-11-24 当日 `.py` 新增是 C++ 的 **2.75 倍**；`01a20b70` 沪市提速会话 53 个核心提交中 **42 个（79.2%）纯改 Python**。
3. **存量清单 98.3% 悬置**：3,659 份登记文件中 3,598 份标为 `requires review`，把“现役生产主线”和“851 份历史一次性 Notebook / 旧报告脚本”混在一起，导致执行时要么挑边缘小工具刷迁移数，要么完全不敢动主干。

---

## 2. 全局防跑偏硬门禁（Layer 0 — 所有子会话共同遵守）

启动任何子计划前，先由首个执行会话完成 **Stage 0 规则加固**（更新根目录 `AGENTS.md` 与 `sirui-quant-research/docs/agents/cpp-migration.md`），写入以下不可绕过的硬约束：

1. **禁止“Python 套壳 + 零碎 `.so`”冒充迁移完成**：只要顶层编排、数据整理、调度、发布或恢复仍需启动 Python 进程，该业务状态只能标为 `partial-kernel`，不得记为“已迁移”。
2. **架构替换先于局部微调**：对端到端耗时与目标差距超过 3× 的 Python 主链（如沪市正式因子、两市定参），**禁止在 Python 引擎内继续做逐函数微优化**，必须直接迁入端到端 C++ 引擎。
3. **新建代码 C++ 默认铁律**：所有新增业务计算、取数、调度、发布、验证和 CLI 工具一律用 C++ 编写；如在迁移/提速任务中提交纯 Python 代码改动，必须逐条说明不可在 C++ 中完成的技术阻塞，否则拒收。
4. **每次里程碑必须提交语言占比审计**：所有阶段汇报必须附 `git diff --numstat` 的 `.cpp/.hpp` vs `.py` 净增行数，以及“无 Python `PATH` 独立运行”验收凭证和真实全池核秒/内存/墙钟数据。
5. **多会话并行与工作区隔离纪律**：不同轨道可并行开独立 Codex 会话，但对共享控制文件（`AGENTS.md`、`cpp-migration.md`、`Makefile` / `CMakeLists.txt`、迁移总表 CSV）的修改与 `git commit / push` 必须串行协调，严禁暂存其他任务的未提交文件。

---

## 3. 全项目四层迁移路线图（Phase A → Phase D）

```text
Layer 0：制度硬门禁 + 统一 C++ 构建与第三方依赖基线
   │
   ├──► Phase A：公共运行底座 C++ 化（打掉全部 8 条业务顶层的 Python 外壳）
   │       ├── A1  Doris 原生取数与流式 Arrow 页管（替换 QueryPlan / DailyScheduler）
   │       ├── A2  S3/对象存储发布、持久回读与收据库（替换 ObjectPublication / ReceiptStore）
   │       └── A3  资源护栏与交易窗口守护二进制（替换 run_guarded.py）
   │
   ├──► Phase B：核心因子与定参主引擎 C++ 化（最高算力 ROI，高度复用同一套 C++ 核心）
   │       ├── B1  沪市正式因子 340 列端到端 C++ 引擎（sse340_cpp）  ◄── 已有独立子 PLAN
   │       ├── B2  深市正式因子 344 列去 Python 外壳收口（接 A1/A2/A3）
   │       ├── B3  沪市 & 深市定标定参全流程 C++ 化（复用 sse340_cpp / szse344_cpp 内核）
   │       └── B4  抽取两市共享核心库 opening_cpp（消除双份 C++ 分叉）
   │
   ├──► Phase C：研究、训练、回测与台账主线 C++ 化
   │       ├── C1  日内 ML 特征装配、训练与月度重拟合（LightGBM C API + 自研 AdaBoost C++）
   │       ├── C2  回测与 N04 结算台账（整合 verify_intraday_n04_ledger.cpp）
   │       └── C3  现役研究包核心 CLI（factor_lab / lowlat / clusterlob / snapshot）
   │
   └──► Phase D：外围工程收口与 3,659 份存量清单强制三分类清零
           ├── D1  dashboard 构建与发布全 C++ 化（替代 build.py --release）
           ├── D2  项目根目录现役工具迁移
           └── D3  3,598 份待审文件三分类审计（现役必迁 / 冻结 Oracle 隔离 / 历史封存退役）
```

---

## 4. 各阶段详细范围、复用关系与验收门

### Phase A：公共运行底座 C++ 化（拔掉全项目顶层 Python 尾巴）

| 子项 | 替换目标（现行 Python） | 复用既有 C++ 基础 | 终态验收门（无 Python `PATH`） |
| --- | --- | --- | --- |
| **A1 取数与流式页管** | `snapshot/query_plan.py`、`snapshot/io.py`、`snapshot/page_processing.py`、`snapshot/scheduler.py`、`snapshot/resource_ledger.py` | `doris_select.cpp`、`doris_prepared_mysql.cpp`、`doris_research_page.cpp`、`code_page_groups.cpp` | 独立 C++ 库 + CLI 完成共享 SQL 工位门控、有界页读取、失败二分重试与按股有序 Arrow IPC 输出；同输入 SHA-256 与冻结 Python 100% 一致，耗时不退步 |
| **A2 对象发布与收据库** | `algobench/artifact_io.py`、`formal_model328_sources.py`、`formal_factor_run_schedule.py`、`durable_control.py` | `merge_factor_panels.cpp`、`append_jsonl.cpp`、`exact_object_hash.cpp` | 独立 C++ 实现单 PUT/分片上传、完整 GET/HEAD 独立回读校验、四来源合并、日级 `COMMIT` 与中断断点恢复 |
| **A3 资源护栏与守护** | `scripts/run_guarded.py`、`scripts/_guard_sentinel.py`、`scripts/_trading_window.py` | `trading_window.cpp`、`append_jsonl.cpp` | 独立 C++ 二进制 `sirui_guard` 封装 `systemd-run` / cgroup（16 核、100 GiB、零 swap）、交易静默窗口冻结/解冻、守护收据 JSON 落盘 |

---

### Phase B：核心因子生产与两市定标定参 C++ 化

| 子项 | 负责业务与替换目标 | 架构要点与跨任务复用 | 性能与正确性验收门 |
| --- | --- | --- | --- |
| **B1 沪市正式因子 340 列** | `scripts/run_sse_public340_factor_production.py` 及 `FormalFactorEngine` 沪市路径 | **详见独立子计划**：`PLAN/2026-11-24-sse-public340-end-to-end-cpp-engine-plan.md`。新建 `sse340_cpp/` 复刻 `szse344_cpp/` 端到端单进程流式架构 | **M1**：P75 普通股 ≤200 核秒、总 CPU ≤320 核秒、600839 ≤25s、峰值 ≤12 GiB、墙钟 ≤35s；**M2**：冲 P75 ≤10s、极端日 ≤60s（触及物理下限时带证据上报） |
| **B2 深市正式因子 344 列去壳** | `scripts/run_szse344_cpp_aux_day.py`、`scripts/run_corrected344_factor_production.sh` | 直接对接 **A1 + A2 + A3**，去掉外层 Python 取数/封包/发布壳；保持 `szse344_cpp` 已签核心不动 | 无 Python 环境跑通深市 344 列代表日/极端日/连续日，344 列与 F40 审计逐位一致，墙钟优于或持平既有 `1e202ef4a`（23.1s / 140.9s）并持续向 10s / 60s 推进 |
| **B3 两市定标定参全流程** | 沪市 `run_sse_public340_calibration.py`；深市 `run_open5m_kernel_calibration_szse_history.py`、`run_open5m_real_data_calibration.py`、`calibrate_open5m_f40_stages.py` | **关键复用**：严禁另起炉灶，直接把 **B1（`sse340_cpp`）与 `szse344_cpp` 的盘口/候选/BBO/F40 C++ 模块** 接入定参，整合已有 `calibrate_szse_interval.cpp`、`fit_open5m_kernel_scales.cpp`、`calibration_stock_support.cpp`、`calibration_merge_support.cpp`、`calibration_assignment.cpp`、`stock_structural_scales.cpp`，实现“单遍流式取数 → 内存直供六核与结构 → C++ 编排 F40 四阶段 → C++ 校验运行包” | 沪深两市分别在无 Python 环境验收：① 固定上游 P75；② 含普通日与已知极端日的连续区间均摊。两项对齐 `cpp-migration.md` 目标（≤8 秒/交易日且 ≥15× 旧实现；若含极端股大连通块精确指派触及物理下限，带下界证据上报），且正式因子入口读取新参数包逐位通过 |
| **B4 抽公共 `opening_cpp`** | `szse344_cpp/` + `sse340_cpp/` 合并共享层 | 在 B1/B2/B3 签收后统一抽取两市公共盘口算法、候选/BBO、F40、响应模板与归约核心库，只保留极薄市场适配层 | 两市共用单一 C++ 核心编译并通过全量回归，零科学差异 |

---

### Phase C：研究、训练、回测与台账主线 C++ 化

| 子项 | 替换目标（现行 Python） | 技术路线 | 验收门 |
| --- | --- | --- | --- |
| **C1 日内 ML 训练与评估** | `scripts/run_intraday_ml_open5m_330_study.py`、`run_intraday_ml_full_lifecycle_controller.py`、`algobench/ml/development.py`、`open5m_330_contract.py`、`random_forest_canary.py` | 用 C++ + Arrow/Parquet 读 330/340/344 列面板与 PIT 标签；LightGBM 直接链接官方 C API（`lib_lightgbm`）；AdaBoost.R2 在现有 `adaboost_presort.cpp` 基础上补齐抽样、权重更新、检查点与评估全闭环 | 无 Python 环境完成有界月度重拟合、排序预测与审计摘要，与冻结 Python 参考在允许数值契约内逐项对齐，端到端耗时不退步（按 `cpp-migration.md` 对耗时重任务提出实测目标并确认） |
| **C2 回测与 N04 结算台账** | `scripts/run_intraday_n04_ledger.py`、`baseline_fill_*`、`baseline_base_*` | 在现有 `verify_intraday_n04_ledger.cpp` 基础上将成交回放、持仓/成本结算与独立审计整体迁入独立 C++ 引擎 | 无 Python 环境离线回放已签行情并输出结算台账与审计收据，与冻结参考逐笔一致 |
| **C3 现役研究包核心 CLI** | `factor_lab`、`lowlat`、`clusterlob`、`snapshot` 仍在役的主命令与公共计算库 | 整合已有 `ofi_l1.cpp`、`ofi_snapshot_parquet.cpp`、`indicative_auction.cpp`、`snapshot_grid.cpp`、`collect_szse_intraday_workload.cpp`，将现役入口迁为无 Python CLI | 现役 CLI 均在无 Python `PATH` 下通过契约与代表负载验收 |

---

### Phase D：外围工程收口与 3,659 份存量清单强制三分类清零

| 子项 | 范围 | 执行规则与验收门 |
| --- | --- | --- |
| **D1 `dashboard` 全 C++ 发布** | `D:\MG\！Internship\BUILD\汇报` 的 `build.py --release`、`npm run deploy` 链条 | 在已有 `page_renderer` / `workspace:audit` / `nav` / `journal` C++ 工具基础上，将内容扫描、Markdown 转 HTML/场景切片、索引与下载页清单构造整体并入独立 C++ `dashboard_builder`，移除 `publish-site.ps1` 对 `python build.py` 的依赖；输出站点与冻结参考逐页字节核对一致 |
| **D2 根仓库现役工具** | `D:\MG\！Internship\26 Summer\❗思瑞投资` 非子仓的现役脚本 | 盘点仍在日常调用的自研工具迁为 C++；其余按 D3 分类归档 |
| **D3 3,659 份清单强制三分类清零** | `reports/2026-11/2026-11-22-project-python-migration-inventory.csv` 全部 3,659 条记录 | 逐条（按目录与角色批量审计 + 核验引用关系）清空 `requires review`，强制归入以下三类之一：<br>1. **`active-migrate`**（现役必迁）：绑定到 Phase A/B/C/D 具体编号，迁移完成且在无 Python 环境验签后改为 `migrated-cpp` 并下线旧入口；<br>2. **`frozen-oracle`**（冻结对照隔离）：仅用于 C++ 正确性回归核验的参考代码，标记只读、严禁追加新业务功能；<br>3. **`archived-legacy`**（历史封存退役）：一次性历史报告证据脚本、已结束实验、851 份历史 Notebook 与旧测试，明确标为封存不重写、不维护。 |

---

## 5. 多 Codex 会话并行编排与依赖关系

为避免单个 Codex 会话因范围过大陷入上下文失焦，建议按以下 **5 条独立会话轨道** 推进，每条轨道只改自己的代码边界：

| 轨道 | 对应阶段 | 可否立即启动 | 依赖与接口约定 |
| --- | --- | --- | --- |
| **轨道 1（最高优先）** | **Layer 0 规则加固 + B1 沪市正式因子 `sse340_cpp`** | **立即可启动** | 直接执行子计划 `PLAN/2026-11-24-sse-public340-end-to-end-cpp-engine-plan.md`；先落 Stage 0 规则，再攻 M1/M2 |
| **轨道 2（可并行）** | **Phase A 公共底座（A1 Doris 流式取数 + A2 对象发布收据 + A3 `sirui_guard`）** | **立即可启动**（等轨道 1 完成 Stage 0 提交后） | 输出稳定 C++ 库与 CLI 协议，供 B1(M2)、B2、B3、C1 统一接入 |
| **轨道 3（可并行）** | **Phase D（D3 存量清单三分类清零 + D1 `dashboard` 去 `build.py`）** | **立即可启动** | `dashboard` 独立仓库零冲突；D3 只审计分类与更新 CSV，不干扰计算主线 |
| **轨道 4（接力启动）** | **B2 深市去壳 + B3 沪市/深市定标定参全 C++ 化** | **等 B1(M1) 盘口/候选模块稳定 + A1/A2 就绪后启动** | 严禁在 B1 尚未稳定前另写一套重复的沪市盘口/候选 C++ 代码；直接复用 `sse340_cpp` + `szse344_cpp` + Phase A |
| **轨道 5（接力启动）** | **Phase C（C1 日内 ML 训练 + C2 N04 台账/回测 + C3 研究包 CLI）** | **等 Phase A 就绪或按算力空闲错峰启动** | 不与轨道 1/4 争抢同一服务器 guard 锁，本地可先行完成 C++ 编译与有界合成/历史样本逐位回归 |

---

## 6. 总纲级里程碑追踪台账（每次子会话交接同步回填）

> 更新于 2026-11-25 18:15（北京时间）。原始全栈迁移 DAG（`22 / 22`）与 Phase E（双机对等 sysroot + A2 OpenSSL SigV4 + `E2-A1` + `E2-B2` + GCC 15 修复）已 100% 合入 `origin/main`（三仓累计 `.cpp/.hpp` `+40,633 / -3,327`，净 `+37,306` 行；`.py +0 / -0`）。`wenjie` 与 `wangly` 均已部署对等用户态 sysroot 并同步至 `ac953f80c` 完成 GCC 15.2.0 原生编译与空 `PATH` 验签；真机实数单日/跨日一跑四验（`2026-03-19` P75 + `2024-12-30` 极端日 `001391`）待 Track S `S4d` 合入后合并执行一次 `campaign --mode production-fast` 终审。

| 编号 | 模块 | 所属子 PLAN / 负责人会话 | 迁移状态 | 无 Python 独立运行 | 关键性能实测 | 最新签收 Commit |
| --- | --- | --- | --- | --- | --- | --- |
| L0 | `AGENTS.md` + `cpp-migration.md` 硬门禁 | 轨道 1（Stage 0） | 已合入 | N/A | 规则门禁 + D 盘工作区铁律生效 | `research:f9a2335da` / `root:bd704e01d` |
| A1 | Doris 原生取数与 Arrow 页管（含 `E2-A1` 重构） | 轨道 2 / Phase E | 已合入 + 双机 `LIVE=ON` 验签 | 是（`ldd` 洁净 + 空 `PATH` 3/3） | 消 2 工位表屏障（400→314ms）；持久 Oracle 池（6 查询→2 连接 + 08:48 预排空）；二进制直写 Arrow 400k 行 1.91×、峰值内存 -57.6%（0-ULP） | `e8d9d6d9c` → `9930cead7` |
| A2 | S3 对象发布、回读与收据库（含 OpenSSL SigV4） | 轨道 2 / Phase E | 已合入 + 双机验签 | 是（`ldd` 洁净 + 空 `PATH` 1/1） | 原生 OpenSSL HMAC-SHA256 SigV4 + `CURLOPT_PATH_AS_IS`；Debian 12（9.38s）与 `wenjie`/`wangly`（0.55s/0.49s）均 1,278/1,278 S3 请求 0 失败 | `40f72a094` → `7e2af778c` |
| A3 | `sirui_guard` 守护与交易窗口 | 轨道 2 | 已合入 + 双机验签 | 是（`ldd` 洁净 + 空 `PATH` 3/3） | 实测真 systemd 16c/100GiB/0-swap、OOM/watchdog/信号清理与交易静默窗冻结解冻 | `cdf0b6d2f` |
| B1 | 沪市正式因子 340 列（`sse340_cpp`） | 轨道 1（[子计划](2026-11-24-sse-public340-end-to-end-cpp-engine-plan.md)） | 代码与离线全链已合入（B1-1..4B-M2）；双机编译 7/7 过；真机全池实测待合流 | 是（`ldd` 洁净 + 空 `PATH` 8/8） | 集成 Track S S2c Tier-E 0-ULP（BBO 1.28× / 弹性重报 6.51× / 8T F40 1.87×）+ 单遍流式六时钟异步重叠（29.01s→12.57s） | `11a759f7e` / `42ec13f24` / `23243398d` |
| B2 | 深市正式因子 344 列去壳（含 `E2-B2` 快路径与 `campaign`） | 轨道 4 / Phase E | 代码已合入 + 双机 `LIVE=ON` 验签；真机一跑四验待 `S4d` 合流 | 是（`ldd` 洁净 + 空 `PATH` 2/2） | `--mode production-fast` 进程内 `dlopen` 与真探针 0-ULP 逐位一致；夹具墙钟 17.324s→0.644s（26.9×），管道 122,850→0 B，对象 48→2；跨日 16 槽 `campaign` + `<=75 GiB` 准入通过 | `c3bc37a6d` → `134b8a135` → `ac953f80c` |
| B3 | 沪市 & 深市定标定参全流程 | 轨道 4 | 沪深纯 C++ 引擎已合入；真机连续区间实测待安排 | 是（`ldd` 洁净 + 空 `PATH` 1/1） | 沪市 `sse-calibration` 1,058 F40 边 0-ULP + 340 列消费回读（12.56s）；深市 `szse-calibration` 6 核/7 尺度/F40 4 阶段 0-ULP（2.86s） | `a89d81f0d` / `93ea2d41e` |
| B4 | 两市共享核心库 `opening_cpp` | 终局收口 | 已合入 | 是（39 ELF `ldd` 洁净 + 4 消费方全过） | 抽取公共核心库，净删生产 C++ 386 行；S2c 38.16M 字段与两市/定参 0-ULP 零退步 | `a1775aa09` |
| C1 | 日内 ML 330 列训练与重拟合 | 轨道 5 | 已合入 | 是（无 Python `PATH` 全过） | 纯 C++ Arrow/Parquet + LightGBM C API + AdaBoost.R2 全闭环逐项对齐 | `cc502ea8a` |
| C2 | 回测与 N04 结算台账 | 轨道 5 | 已合入 | 是（无 Python `PATH` 全过） | 独立 C++ 回放、持仓成本结算与审计收据逐笔一致 | `822684e1e` |
| C3 | `factor_lab` / `lowlat` / `clusterlob` / `snapshot` | 轨道 5 | 已合入 | 是（无 Python `PATH` 全过） | 现役研究包核心 CLI 统一迁入独立 C++ 入口并通过契约验收 | `4c78cd8fa` |
| D1 | `dashboard` 全 C++ 构建发布 | 轨道 3（汇报仓） | 已合入（未触发线上 `deploy`） | 是（无 Python/Node `PATH`） | 9,136 文件 / 2.37 GB 逐字节一致；冷构 89.90s→22.97s，增量 54.03s→6.87s | `dashboard:8bf92deff` |
| D2 | 根仓库现役工具 | 轨道 3（根仓） | 已合入 | 是（无 Python `PATH` 全过） | 根仓库现役工具全量盘点并迁移独立 C++ CLI | `root:638767e57` |
| D3 | 3,659 份清单三分类清零 | 轨道 3 | 已合入 | N/A | `requires review`: 3,598 → **0**（`active-migrate` 572 / `frozen-oracle` 158 / `archived-legacy` 2,929） | `1605de092` |
| E1 | `wenjie` 与 `wangly` 对等用户态 C++ sysroot | Phase E | 已合入 + 双机部署验收 | 是（零 root / 零 IT） | 22 包锁版对等安装（`wenjie` 93.57 MiB 余 1.70 GiB；`wangly` 88.05 MiB 余 3.10 GiB），Oracle `libmysqlclient.so.24` + Arrow 25 SDK + 五目标 GCC 15.2.0 实编通过 | `1a1aad48b` |

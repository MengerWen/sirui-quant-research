# 2026-10-26 两市场定参与因子生产交接

本文件是 [总 PLAN](../../PLAN/2026-10-26-factor-computation.md) 的分线交接。方法、通过条件和停止条件仍以总 PLAN 为准。本会话按用户要求完成 H1 收尾，保留深市 Z2 运行；不启动 Z2 第 4、5 步、Z3、Z4 或 H2。新会话需要决定的事项集中在第 8 节。本文件只使用已有记录、代码和只读现场；没有为交接新增测试、基准、回放或 Doris 查询。H1 三日查询属于用户明确要求完成的原验收。

## 1. 阶段总表

以下路径均指公司服务器；本机源码位置为 `D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资\sirui-quant-research`。机器证据位于 [本计划证据目录](2026-10-26-factor-computation-evidence/)。短 SHA 的完整值可从所链接启动、结果收据或 Git 历史定位。

| 阶段 | 状态与依据 | 关键版本、产物 | 下一入口 |
|---|---|---|---|
| Z0 | 已完成；[报告](2026-10-26-factor-computation-z0.md) | r05 `5fe63b58b5b1652d4394b97fe504831686657f99`；323 日，末日 2025-05-08；原身份 SHA `30d0b81a63428702e66d40cd50c272c9d1ad012aa55b4fcc636bb2440c840ef8` | Z5 前保持原基线只读 |
| Z1 | 已完成；[报告](2026-10-26-factor-computation-z1-implementation.md)、[退役来源](2026-10-26-factor-computation-z1-source-gate.md) | `5a388b9392642116e6c9793d49dbb062b9fbf9f3`；2024-10-08、2024-10-30、2026-03-19；8,538 股票日，1,285 正 gap 股票日、31,246 边；仅 f31 的 26 股票日支持变化 | `run_open5m_t1_structural_check.py`；签收结论继续有效 |
| Z2 | 601 日采集与自动归约在运行；[报告](2026-10-26-factor-computation-z2-implementation.md) | `8fef5cad8105686ffdc02f7dd115d626cabb4962`；`/home/wangly/hdd-store/outputs/sirui/szse-t1-structural-20261026/structural-601-v8-r01` | 完成后先验两份终态文件，再做 PLAN 第 4、5 步；`formal_t1_structural_binding` 和 `build_open5m_runtime_parameters.py` |
| Z3 | 真实 B/C/D 未运行；A 已只读回验 | [A 原件核验](2026-10-26-factor-computation-evidence/z3-r08-artifact-readback.json)；r08 `0cede02f`、旧运行包 SHA `7e086abb8abf3f33a1e97228c8cc9e6ba115e9a9c5a0de2fcfa6ab604d59dd25` | `benchmark_corrected344_factors.py` 的 prepare/run/accept；`compare_factor_computation_panels.compare_abcd` |
| Z4 | 未启动；D4/D9 公共能力已提交并测验，v3 启动器尚有未完成改动 | [生产审计](2026-10-26-factor-computation-production-audit.md)、[未完成清单](2026-10-26-factor-computation-evidence/handoff-unfinished-v3.json)；97 项 Linux 回归版本 `a51a8c0110023a6b7abab90b6ea642b689cd6620` | 先接完启动器、验 Z3-D，再做容量准入；当前保守准入不通过 |
| Z5 | 未启动；比较函数已提交，真实跨日汇总与退役未做 | r05 根见第 6 节；比较诊断上限 64 MiB | `compare_factor_computation_panels.compare_overlap/aggregate_column_statistics`；删除 plan/apply 尚须按具体对象实施 |
| H0 | 已完成；[报告](2026-10-26-factor-computation-h0.md) | 旧 IDE 1.143.0、1.142.0 归档恢复通过并删除，当前 1.143.1 保留；删除执行 `8832e10ff8385db51d8b7391b71b5edf0d41ae0e` | H2/H3/H5 启动前重新准入，不复用旧可用量 |
| H1 | 已完成；601 日阶段码、13 日 Q1、三认证日九表全部通过；[H1 报告](2026-10-26-factor-computation-h1.md) | 阶段码执行 `0444528daa485b7ff13799d77756f95e80701ca1`；三表执行 `daff35ccaea893dac3e7a471ff9d9ae75418bbee`；凭证 SHA 见第 4 节 | `factor_computation_sse_phases.py`、`verify_factor_computation_sse_inputs.py`、`formal_sse_inputs.load_memory_day` |
| H2 | 未启动，601 日沪市协调入口尚未实现 | 目标六核根 `/home/wenjie/hdd-store/outputs/sirui/sse-public340-calibration-20261026/` | `run_open5m_kernel_campaign.Campaign` / `run_open5m_kernel_calibration_szse_history` 提供恢复框架，单股复用 `collect_kernels` 与 `collect_public_marketability` |
| H3 | 未启动，沪市全期结构协调与最终运行包尚未实现 | 与 H2 同一结果根；必须等 H2 全期冻结六核 | `formal_sse_calibration.collect_structural`、`calibrate_f40_stages`、正式参数来源校验 |
| H4 | 未启动；沪市生产启动器尚不存在 | `scripts/run_sse_public340_factor_production.py` 是待建入口，不能当作可执行程序 | 复用 `ReceiptStore`、来源适配、正式评分及发布框架；先等 H3 包，再做 P75 验收 |
| H5 | 未启动 | 目标 `/home/wenjie/hdd-store/outputs/sirui/published/sse-public340-factor-bank/` 下独立运行目录，具体身份待冻结 | H4 验收后的同一启动器；D9 使用 Q_equity，特殊通道正 gap 必须为 0 |

Z1 各日源 SHA 和来源路径保留在 `z1-r02-launch.json`、`z1-20241030-r01-launch.json`、`z1-20260319-r01-launch.json` 及对应 summary。不把旧范围测试通过等同于当前范围真实生产签收。H2–H5 的表中入口是已核实的复用函数和待建协调入口，尚无可直接运行的完整沪市 601 日命令。

Z2 后续组合源已经核验：旧核心文件 `/home/wangly/hdd-store/outputs/sirui/corrected-replay-344-recalibration-20261020/structural-601-v7-r01/FROZEN_STRUCTURAL_CORE_BUNDLE.json`，SHA `86af476daffd7609c89c98b6a8285b2bf012c3bff1b041dfc98ff02867f63a19`；F40 文件 `/home/wangly/hdd-store/outputs/sirui/f40-full-period-20261024/calibration/calibration_bundle.json`，SHA `82a5cf2d7171da74bd19d9df3a53879e6bb7c7697304399b707a92195518b4e6`。`formal_t1_structural_binding.compose_t1_structural` 接受 core/f40/t1 三个精确来源引用；`build_open5m_runtime_parameters.py` 读取结构根的 `calibration_bundle.json`，不会直接把两组核心文件当成八组包。

## 2. 服务器现场与 Z2 接管

交付前补查至 **17:38:38**：已签收 **240/601 日**，最后为 **2024-12-27**；scope 仍 active/running、HEAD 仍为 8fef5cad。最后签收日容量外推 **9.529 GB <20 GB**。按当时实际墙钟估算剩余约 5.1 小时，采集约 **22:45**，全期归约另计。见 [末次进度证据](2026-10-26-factor-computation-evidence/handoff-z2-last-check.json)。以下保留 17:32 两账户完整现场与容量快照，时点不混用。

北京时间 **2026-10-26 17:32:22** 的只读现场：Z2 已签收 **235/601 日**，最后为 **2024-12-20**，r03 新算 230 日、复用前五日。12 月 20 日容量收据时间为 17:32:12，外推留存 **9,519,928,234.84 字节（9.52 GB）<20 GB**，scope 正常运行。原始证据见 [wangly 现场](2026-10-26-factor-computation-evidence/handoff-wangly-final.json) 与 [wenjie 现场](2026-10-26-factor-computation-evidence/handoff-wenjie-final.json)。

从 r03 创建到观察点约 11,508.6 秒，除以 230 个新算日约 50.04 秒/日；剩余 366 日约 5.09 小时，采集估计在北京时间 **10 月 26 日 22:37 左右**结束，排程可按 **22:30–23:30** 观察。该估计包含此前恢复校验、日边界盘点等实际开销，但未来长尾不确定；**全期自动归约耗时尚未实测，最终完成时间还要加上它**。此前前十日约 7.0 小时估计采用较窄的采集、发布和核验边界，不能直接比较。

wenjie 为 main `daff35ccaea893dac3e7a471ff9d9ae75418bbee`，工作区清洁；H1 阶段码和三表任务均已退出，本任务没有活动 guard scope 或 trading timer。账户仍列有 2026-07-17 的历史 failed OOM 测试 scope，本次未处理，不能当作当前 H1 失败。

wangly 检出 `/home/wangly/src/sirui-quant-research` 保持 `8fef5cad8105686ffdc02f7dd115d626cabb4962`。活动 scope 是 `guard-z2-t1-601-r03-e289cd99.scope`，16 核、100 GiB、swap 0、`heavy_task` 锁。启动于北京时间 2026-10-26 14:20:34。冻结与解冻定时器分别为 `trading-freeze-guard-z2-t1-601-r03-e289cd99.timer`、`trading-thaw-guard-z2-t1-601-r03-e289cd99.timer`，下次窗口为 10 月 27 日 08:50 / 09:35。不得为提速暂停此 attempt，也不得在它依赖检出时同步 wangly。

- 控制根：`/home/wangly/.local/state/sirui/szse-t1-structural-20261026/z2-r03`，包含 `progress.json`、`business.log`、`launcher.log`；`guard.path` 在 guard 退出后才写入，运行时缺失不代表失败。
- 结果根：上表 Z2 的 `structural-601-v8-r01`；`daily_supports/date=YYYY-MM-DD/{day_pack.arrow,receipt.json,input_receipt.json,day_summary.json}`、`daily_evidence/date=YYYY-MM-DD/collection_timing.json`、`capacity_checks/YYYY-MM-DD.json` 是签收、计时与容量依据。
- 热根：`/tmp/wangly-szse-t1-structural-20261026/z2-r01`。旧 attempt 控制与失败现场继续保留。
- 生效兼容声明：`/home/wangly/.local/state/sirui/szse-t1-structural-20261026/z2-progress-archive-r01/bound-kernel-resume/compatibility.json`，文件 SHA `a4c372120a10f0985524b62187b6d5eeb598d381633cd5b6089dae9db3295ae2`；目标计算合同 `3c106dd176ffedd5c5899e388c2a771f947758213edf9f16841300786218c6c2`，包含冻结六核依赖。仅复用已核验的前五日。

已核对 [r03 启动参数](2026-10-26-factor-computation-evidence/z2-601-r03-launch.json)：`--expected-date-count 601 --stop-after-collection`，没有 `--collection-only-date` 或 `--collection-only-dates`，日期文件 SHA `1f270570e942e41441d6182a68bb0122703fbffcf6052255e440f90c8c1a68b1`。当前代码 `run_open5m_selected_date_calibration.run` 在 `collection_date is None` 的分支调用 `build_selected_date_bundle(... structural_only=True)`，沿用精确归约，自动写 `FROZEN_STRUCTURAL_CORE_BUNDLE.json` 和 `STRUCTURAL_COLLECTION_COMPLETE.json`。前者只有当前 active groups 两组，不能当作已组装的八组 `structural-601-v8`。`progress.phase=collection_complete` 写在归约之前；最终验收必须同时核对完成凭证、bundle SHA、归约 acceptance 和 guard 成功退出。

只读查看命令（本机 PowerShell 可直接调用）：

```powershell
ssh sirui-server-wangly 'cat /home/wangly/.local/state/sirui/szse-t1-structural-20261026/z2-r03/progress.json'
ssh sirui-server-wangly 'tail -5 /home/wangly/.local/state/sirui/szse-t1-structural-20261026/z2-r03/business.log'
ssh sirui-server-wangly 'systemctl --user show guard-z2-t1-601-r03-e289cd99.scope --property=ActiveState,SubState,ControlGroup,CPUUsageNSec,MemoryCurrent'
ssh sirui-server-wangly 'systemctl --user list-timers --all --no-pager "trading-*z2-t1-601-r03*"'
```

容量收据通过 `ObjectPublication.for_path(result_root).read_json(...)` 原生读取，避免 S3FS 负缓存；不要用账户摘要单独代替保守用量。原生读取模块路径为仓库 `scripts` 和 `因子/algobench/src`，解释器沿用 `server-env.sh` 指定环境。

以后若获准在日边界停 Z2，沿用 Z0：先确认该日包、输入收据、manifest 和容量收据完整，再停止该 scope 及其 freeze/thaw timer、helper service；下一日若已启动也直接停止并登记未签收对象。检查 scope、timer、helper 和进程 cwd/cmdline/maps/fd 全部退出，保留现场，不先杀 scope 外 guard。当前会话没有执行这些停止命令。群内紧急停止另按 AGENT.md 的强制停止规则。

换代码续跑不能只改 `--expected-revision`。先保存旧身份，核对新配置、scope、回放合同、输入和科学代码清单；复用 `_load_context`、`_expected_day_identity`、`bind_calibration_dependencies` 构造包含六核的真实目标身份。声明绑定源/目标科学代码 SHA、源/目标合同、配置、范围、回放选项及逻辑、实测证明，逐个已签收日按 `_validate_completed_day` 复核，再重新准入。今天 r02 使用的旧声明 `2f5914e8…` 缺六核合同绑定，真实启动已拒绝，不能复用为成功凭证；r03 的 `bound-kernel-resume` 才是生效证据。详见 Z2 报告和 `prepare_t1_progress_archives.py`。

## 3. 代码、分发与未完成改动

本机 main 与 GitHub `refs/heads/main` 已核对 H1 验收提交 `48572f9c561332d4567c11fd05c4e514a0ad8a49`；交接文件和 PLAN 是紧随其后的独立文档提交，最终 SHA 由交付消息和本文件 Git 历史定位。机器索引记录这一提交前基点，避免将尚未产生的自身 commit 写成已推送。

服务器检出均已只读核对：wangly `8fef5cad8105686ffdc02f7dd115d626cabb4962`；wenjie `daff35ccaea893dac3e7a471ff9d9ae75418bbee`。两者 main 和工作区清洁，各自 `origin/main` 仍为上述同步时版本；它们不是 GitHub 当前分支的实时读数。H1 阶段码运行在 `0444528d…`、三表运行在 `daff35cc…`。H1 报告和交接文档提交均不向服务器同步。

以下五个文件的工作区改动未验收、未提交、未推送，也未部署；保留供深市线接手，完整路径、字节 SHA 和差异快照见 [清单](2026-10-26-factor-computation-evidence/handoff-unfinished-v3.json) 与 [patch](2026-10-26-factor-computation-evidence/handoff-unfinished-v3.patch)。不要直接套用 patch 覆盖当前工作区，它已经含这些修改。

| 文件 | 已做到 | 还差什么 |
|---|---|---|
| `scripts/run_corrected344_factor_production.py` | 新增 v3 输入/完整 D 样本身份检查、prepare 分支、容量外推参数、fresh attempt registry 支持 | `run()` 和 CLI 尚未接入 v3；空根检查、源缺口全 601 日调度、日/月收据和全局可变开销计量、控制/热暂存、10 日工期、回归与真实 D 验收待做 |
| `formal_accepted_detail_retention.py` | 动态 v3 精确日期根匹配与分类 helper | 路径拒绝和旧路径兼容回归未做；仍是 wangly 范围 |
| `scripts/compact_accepted_day_details.py` | 改用 approved-bank helper | 随上述策略验证；未签收 |
| `scripts/release_model328_order_audits.py` | 新 v3 根接入摘要和 S3 保留分类 | wangly UID/挂载等仍固定；沪市账户泛化未做，不能用于 H4/H5 |
| `reports/2026-10/2026-10-26-factor-computation-production-audit.md` | 增加本项函数级复用评核 | 随最终实现、验证补齐；当前新增段落不表示生产启动器已完成 |

本任务今天留下的其他未跟踪状态 JSON、测试失败日志及本地 `.artifacts` 均保留；[本机材料清单](2026-10-26-factor-computation-evidence/handoff-local-materials.json) 列出 26 份未跟踪诊断（641,820 字节）的路径、SHA 和保留状态，以及本任务暂存目录大小。它们只用于恢复和核对，未签为新结果。open5m_330、ML 配置、`formal_f40_streaming.py`、`test_formal_response_audit.py` 等其他任务修改没有动，不暂存它们。后续同一 main 上修改共享文件、暂存、commit 和 push 必须串行协调。

已知平台/基线差异：Windows 没有 numba 的实际引擎测试不能签为通过，相关 Linux 91/38/64/97 项批次已分别补验，见阶段报告，不能累加为独立测试总数。scope v1 旧依赖清单测试在未改动基线 `808b54bb06212bef3669766410e15c2d39b025cc` 上同样失败：138 项输出动态清单多 `definition_version` 和 `registration_identity`。原冻结清单未改，证据为 `z2-regression-baseline.json`、`z2-baseline-scope-r01.log`；不是本次新增失败，也不是整套测试通过。

## 4. H1 收尾与既有性能证据

H1 全部四项已完成。时点参考覆盖 601 日、1,370,521 股票日；阶段码 601 日均有非空日来源，共 132,752,103 行，投影载荷 49,022,516 字节；13 日 Q1 的原页 SHA、内容和重复计数一致。阶段码完成凭证 SHA `a3ec954eefd4c72526f3aca9e06c02abcd407aaa4739baf0e95b090468af564e`，目录 SHA `cb1509ca339ae6a7d72f6d8ba4437b9309936df4d0e4b80bb038dfa1e3f3f908`。证据见 [阶段码签收](2026-10-26-factor-computation-evidence/h1-phases-complete.json)。日级来源齐全不代表股票级齐全：458 日中的 2,525 个请求股票日没有阶段码行，另有 798 股票日按既有阶段合同排除。缺失逐项保留，未填默认码；下游继续传递 `PhaseStatus.present=False`，按既有事件兜底和质量合同处理。本次没有签收这些股票的回放推断结果。

三认证日九表内容 SHA、dtype、缺失掩码和逐行比较全部相等，共 48,360,281 行；每表最重 7 股的单进程/16 进程比较也通过。输入合同 SHA `e11e35aef292f6dc522e42a59da364c147f1e4a8c6b40deb752e1dc8ed8a7116`，完成凭证 SHA `7c96ccd3d68a9b4558acdc389c2bda87f5eded129f63ccfa3cd5e43660545c19`；均已回读。持久根为 `/home/wenjie/hdd-store/outputs/sirui/sse-public340-calibration-20261026/{phases,input-equality}`。阶段码 r02 与三日输入 guard/sentinel 均退出 0，三日输入于 17:27:12 完成。完整证据见 [H1 报告](2026-10-26-factor-computation-h1.md)、[三日原始记录](2026-10-26-factor-computation-evidence/h1-inputs-complete.json)。

| H1 日期 | SQL / 成功页 / 二分 | 传输行 / 保留行 | 字节 | 取数墙钟秒 | CPU 秒 / 有效核 | 等待 SQL 锁秒 |
|---|---:|---:|---:|---:|---:|---:|
| 2024-10-08 | 72 / 72 / 0 | 19,013,520 / 19,013,520 | 1,242,483,322 | 45.446 | 31.983 / 0.704 | 0.318 |
| 2025-07-01 | 60 / 60 / 0 | 10,393,041 / 10,393,041 | 669,732,954 | 52.462 | 19.449 / 0.371 | 0.307 |
| 2026-06-30 | 71 / 70 / 1 | 19,961,945 / 18,953,720 | 1,289,416,288 | 65.785 | 30.539 / 0.464 | 0.277 |

第四步直接使用第三步同次取数记录，没有另查。CPU 来自同一 guard 的 cgroup 前后差；有效核为 CPU 秒/取数墙钟，含查询子进程、解析与分组。SQL 锁等待来自 `QueryTelemetry.sql_lock_wait_seconds`，SQL/页/二分来自该次 `query-budget/queries.jsonl`。P75 日一次超页预算按既有二分完成，多传输的 1,008,225 行不计入最终保留行。适配器三日内部墙钟合计 163.691086 秒，`163.691086 / 3 × 601 × 3 = 98,378.343 秒 ≈ 27.327 小时`；只含取数、解析和分组，不含阶段码读取、回放、结构、评分、发布等。完整三日验收为 321.006 秒、CPU 422.368 秒、1.314 有效核、峰值 8,328,527,872 字节、swap 0，含参考恢复、比较及临时参考副本处置，须与取数边界分开。

Z2 截至北京时间 17:04:57 已签收 202 日，r03 新算 197 日。完整逐日数据、原 JSON SHA 和日志身份见 [Z2 性能记录](2026-10-26-factor-computation-evidence/handoff-z2-performance.json)，汇总见 [性能摘要](2026-10-26-factor-computation-evidence/handoff-performance-summary.json)。新算日业务主体累计 6,765.747 秒，均值 34.344、中位数 31.037、最大 155.951 秒；外层子命令累计 6,968.967 秒；采集至发布验证、manifest 累计 7,585.209 秒。后两者差 616.242 秒，日均 3.128 秒，包含发布、回读、清理和 manifest，不能只称上传耗时。

同批三表 telemetry 累计 3,633.472 秒，日均 18.444 秒；SQL 锁等待累计 11.421 秒。取数和 worker 计算有重叠，不能直接把这些秒数相加当端到端。逐日 `stage_telemetry` 保留规范化/回放 worker 累计时间、结构采集 worker 累计时间、源读取与调度时间；worker 时间不是 cgroup CPU 秒。例 2024-11-01：主体 142.598 秒，源读取与调度 139.113 秒，规范化/回放 worker 合计 613.354 秒，结构收集合计 5.893 秒；日包提交 1.898 秒、receipt 绑定 0.511 秒、支持归并 0.342 秒。原轨迹仍在 gzip，示例只读摘要见 `handoff-z2-log-sample.json`。

196 个连续日的“前日容量收据时间→次日子命令启动”累计 57.137 秒，中位数 0.219、最大 2.302 秒。**前日签收→次日实际开始取数的完整空档未记录**：缺首条 SQL 的绝对开始时间；容量盘点自身也无独立起止计时。上面的间隔不包括容量盘点，不能代替用户所指完整空档。容量盘点和启动身份校验等差额保留为未细分时间。17:02:41 的活动 cgroup 累计 CPU 74,500.916 秒；从 scope 创建到观察点 9,727.116 秒，平均有效核 7.659，`nr_periods=74,550`、`nr_throttled=13,690`、`throttled_usec=90,569,568`；这是累计快照，不能把节流次数比例当作 CPU 损失比例。17:32:22 收尾快照累计 CPU 92,121.397 秒、scope 墙钟约 11,508.6 秒、平均有效核约 8.005；nr_periods=91,040、nr_throttled=16,700、throttled_usec=106,297,735。这些仍是活动 scope 快照，不是最终 guard。

r05 的已有 289 个 fresh 日记录：主体累计 109,838.623 秒、CPU 950,714.736 秒、加权有效核 8.656；中位数 307.981 秒、P75 346.222、P95 460.615，2024-12-30 最大 13,494.078 秒（约 3.75 小时）。这是 305 日时点的快照，不冒充最终 323 日全量摘要。最后签收日 2025-05-08 为 355.612 秒、CPU 3,313.443 秒、9.318 核。见 `2026-10-26-corrected344-production-timing-snapshot.json`、Z0 报告。r08 P75 2026-03-19 完整单日 388.554 秒，见 [r08 报告](2026-10-24-corrected344-p75-factor-benchmark.md) 和 `selected-r08-complete-process.json`。

沪市 P75 的已签收结果为 [定参性能报告](2026-10-25-sse-p75-calibration-performance.md)：`c56482f843cb2c7ff6e68b63cb807fa47491c525` 的 r19/r20 完整命令 172.326/172.818 秒，原版 509.217 秒。前提是原始认证热页、预热 Numba、按输入 SHA/日期/频道/截止及 payload SHA 核验的 Q_equity 索引；冷取数、首次编译和首次 Q 索引构建不在计时内。第一遍 71.156/69.655 秒、约 15.91 核；第二遍 56.196/56.845 秒、约 15.84 核；F40 四阶段 25.787/24.500 秒；峰值约 32.8–33.0 GiB。单日两遍 RAM 交接不能直接用于跨 601 日冻结，不能用 172 秒乘 601 作为本 PLAN 承诺。

实际代码入口与共用关系（只读代码，未运行）：

| 阶段 | 调用链和共用部分 |
|---|---|
| Z4 | `run_corrected344_factor_production.run` → `source_adapters` / `ModelSources` 四来源 → `merge_day` → `ReceiptStore.accept_completed_day` → `finalize_accepted_day` → `release_day` / `compact_day` → `registered_day_inventory`；`ProductionAuditJournal.record` 执行 D9。启动器 v3 分支尚未接完 |
| H2 | 待建日级协调入口 → `formal_sse_inputs.load_memory_day` → 原生事件/Q_equity/阶段码 → `build_public_input` → `formal_sse_calibration.collect_kernels`、`formal_public_marketability_calibration.collect_public_marketability` → `calibrate_hierarchical_kernel_scales` / `bind_marketability`；日收据恢复参考两个深市 kernel runner，不能直接把深市脚本换账户运行 |
| H3 | 待建同根协调入口 → 同一内存取数/公开输入 → `collect_structural` → `build_open5m_selected_date_calibration_result.build_selected_date_bundle` 所用精确归约 → `calibrate_open5m_f40_stages.calibrate_f40_stages`（episode→anchor→cost→match_1）→ 运行包来源校验。`verify_sse_calibration_pilot.collect_stock/worker/checked_pool` 是单日已测调用链，未接成 601 日生产 |
| H4/H5 | 待建 `run_sse_public340_factor_production.py` → H1 内存三表和已签收阶段码、Q_equity、`build_public_input` → 当前 scope v3 正式评分；复用 Z4 的签收、发布、盘点与审计框架，账户/340 列/源适配须显式接入 |

取数网关、公共回放/配对/评分、`formal_sse_calibration.py`、资源池及 ReceiptStore 是多线共享点。此表仅定位代码与现有证据，不提出优化方案。

## 5. 本会话授权的范围

以下授权只在本 PLAN 内有效，已签收的结论和原始历史继续保留。[机器索引](2026-10-26-factor-computation-evidence/handoff-index.json) 的 authorizations 字段保留对应原始提问 ID，可回到本会话用户回复逐项核对。

| 授权 | 内容及边界 | 原始记录位置 |
|---|---|---|
| Z1 换日 | 2024-07-01 退役后从 2024-10-08 之后向后找，跳过两固定日；原料/输入完整、SHA 通过、本次有正 gap；向后无结果再向前最近，仍无结果退回两日，不重建基线；其他固定日缺基线同规则。实际 2024-10-30 | 用户两次回复；PLAN Z1 修订；Z1 来源报告、实施报告、逐日筛选和退役证据 |
| 容量停止的无损压缩 | 仅日志或证据；原字节 SHA 回读、科学身份不变、重新外推回原上限；原件释放前无引用、身份核对、If-Match、缺失及压缩回读。其他容量问题仍按第 6 节。当前收尾不再执行清理 | 用户五日释放回复；PLAN 第 6 节授权；Z2 压缩/释放报告及 `z2-progress-release-result.json`；H1 合成证据归档另有回执 |
| H0 两份 IDE | 允许删除已归档的 1.143.0、1.142.0，保留完整可恢复包和当前 1.143.1；不包括其他环境、CLI 或用户状态 | 用户明确批准；H0 报告、`h0-release-result.json`、S3 `release-receipt.json` |
| 阶段码来源例外 | 只用于沪市阶段码投影，允许 `l2.official_snapshot_history_raw` 三字段；先 13 日 Q1，再 601 日覆盖；其他快照仍 `l2.snapshot`，分页、单日、容量、停止条件不变 | 用户明确批准；PLAN H1 授权；H1 报告、`h1-phase-probe-result.json`、阶段码原始收据 |
| 本次分线收尾 | Z2 保持运行；若自行停止只留现场，不修复续跑；做完 H1，不启动后续阶段；不再提出授权问题，未决定项留交接 | 本会话 2026-10-26 分线指令；本文件 |

## 6. 存储与材料保留

17:32 只读账户摘要：wangly **247,979,761,888 字节 / 262,621 对象**，硬配额 500,000,000,000 字节；wenjie **141,856,490,182 字节 / 213,250 对象**，硬配额 644,245,094,400 字节。API 没有给摘要自身的刷新时刻，不能将读取时刻当作刷新时刻；两个摘要与 17:06 相同。wangly 最新日边界按已知写入算得保守量 **431,119,249,385 字节**，不能用 247.98 GB 直接准入。wenjie H0 归档加当前 H1 持久根共 **1,410,755,705 字节**，作为已知写入下界；未排除其他任务新增写入。

最新两账户现场见 `handoff-{wangly,wenjie}-final.json`，本任务持久前缀的有界原生分页见 `handoff-{wangly,wenjie}-materials-final.json`；17:06 较完整的本地材料与热目录清单仍保留。系统盘个人 quota 实测可用分别为 **3,685,191,680 / 4,142,546,944 字节**，wenjie 本任务控制已存 43,305,338 字节，剩余控制预算须从总 900 MiB 扣除已存部分。完整 S3 公式仍为“最新账户摘要 + 摘要时点之后各已知任务的实际写入 + 本阶段包络 + 待验收峰值 8 GB + 故障余量 ≤ 硬配额”。以下沪市算式仅用已识别材料，启动前必须纳入其他任务实际写入，不能当作已批准的准入。

| 阶段 | 按当前保守量的准入算式 | 判定与后续要求 |
|---|---|---|
| Z4 | 原约 430 + 60 + 8 + 20 已超过 500；最新为 431.119249385 + 60 + 8 + 20 = **519.119249385 GB > 500 GB** | 当前不通过；Z2 还在增长。先核对摘要滞后及全部已知写入，形成可释放材料方案；r05 要等 Z4/Z5 验收才能退役，不能先删它来满足 Z4 |
| H2 | 141.856490182 + 已知 H0/H1 1.410755705 + 5 + 8 + 64 = **220.267245887 GB < 644.2450944 GB** | 只说明已识别账面有余量；启动时重新读数，系统盘还须保留 3 GiB 加未写控制预算 |
| H3 | 若 H2 全部占满 5 GB：141.856490182 + H0/H1 1.410755705 + H2 5 + 320 + 8 + 64 = **540.267245887 GB < 644.2450944 GB** | 此保守示例尚未扣 H1 中已计入 H2 的阶段码，真实账须按对象去重；按 H3 实际五日外推再验 320 GB 包络 |
| H5 | 若 H2 5 GB、H3 320 GB 全保留：141.856490182 + H0/H1 1.410755705 + 5 + 320 + 60 + 8 + 64 = **600.267245887 GB < 644.2450944 GB**（阶段码仍重复保守计入） | 仍须计入其间其他任务写入、H3 实测留存和临时峰值；这不是提前签发 H5 准入 |

各遍前五日仍执行 `已写 + 实际日均 × 剩余日数 × 1.25`，Z4/H5 ≤60 GB，H2 ≤5 GB，H3 ≤320 GB；控制分别 600/600/100/200 MiB，热暂存分别 8/8/4/16 GiB。实际未开始的阶段没有日均样本，不能填写“外推已通过”。系统 quota 和 S3 配额分开，热暂存计入 scope 内存。

Z4 可能的处理方向仅作待办：更新有时点依据的实际账户账；寻找确无恢复/消费者义务的材料并提交清理方案；对符合已授权条件的日志证据评估无损压缩；若仍不够，由用户决定存储安排或向 IT 申请容量。不得减少科学产物、提前删除 r05、放宽 500 GB 或新增目录规避统计。本会话不执行这些处理。

今日材料（运行中数值为快照，不作删除授权）：

| 位置 | 17:32 实测字节；未重读热目录注明 17:06 | 消费者与可处理时点 |
|---|---:|---|
| wangly `szse-t1-structural-20261026/structural-601-v8-r01` | 2,943,370,268，继续增长 | Z2 自动归约、Z2-4/5、Z3/Z4 和复查；运行中保留 |
| 同根三个 `z1-check-*-r0*` 有效目录 | 297,556,615 / 268,789,760 / 263,935,440 | Z1 已签收证明和 Z2 两组复核；按原保留计划，最迟 2026-11-09 复查 |
| 同根三个 `z2-subset-*` | 18,866,163 / 17,104,490 / 18,615,704 | 两组模式逐股等价依据；复查后再判断 |
| wangly 本任务 `.local/state` | 3,487,635；89 文件 | 当前 guard、兼容证明、失败现场、恢复；不能删除生效声明 |
| wangly `/tmp/wangly-szse-t1-structural-20261026` | 17:06 边界快照 452；运行中变化 | 当日日任务；只由现有签收流程管理 |
| wenjie `sse-public340-calibration-20261026/phases` | 82,507,113；605 对象，含 49,022,516 字节投影、目录和收据 | H2–H5 唯一阶段码来源，按 SHA 复用至全计划验收和复查 |
| 同根 `input-equality` | 111,730；10 对象 | 三日等价与取数性能原证据，H2–H5 复用契约和来源，保留至全计划验收和复查 |
| 同根 `h1-inventory` / `test-evidence` | 645,373 / 2,975,008 | 参考/来源证据、103 文件可恢复归档；保留验收依据 |
| wenjie `system-disk-archive/2026-10-26/h0-ide-rollback-r01` | 1,324,516,481 | 两旧 IDE 恢复义务；保留完整归档 |
| wenjie 本任务 `.local/state` | 43,305,338；84 文件 | H1 签收证据；后续归档须先完整回读 |
| `/tmp/wenjie-factor-computation-test-evidence-20261026` | 17:06 为 11,446,028；4 包 | 已有持久来源的重复恢复副本；将来先核身份/引用再处理，本会话保留 |
| `/tmp/wenjie-factor-computation-tests-*` | 每目录大小、文件及链接见机器材料清单 | 本任务合成回归现场；将来核验归档、用途、边界和链接后处理，不因 tmp 名称直接删 |
| 本机证据目录、`.artifacts` 和五个未完成文件 | 见本机清单及 SHA | 新会话恢复开发和核对；其他任务文件不动 |

r05 原根 `/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/corrected344-production-20261024T1547Z/factor-bank` 的 323 日载荷 20,122,985,327 字节属于历史基线，今天没有重建；Z0 登记的 2025-05-09 未签收对象 473,549 字节、热副本 39,897,712 字节也保留。Z5 条件满足后才能按 plan/apply 退役。r08、原 v7 六组与旧六核同样有后续消费者。

## 7. 五条线的接手边界

| 线 | 入口条件与依赖 | 账户、文件与冲突 | 第一件事 |
|---|---|---|---|
| a 深市 | Z2 两份终态和 guard 通过后，依次 Z2-4/5→Z3→Z4 准入→Z4→Z5；若 Z2 自停，先读失败现场 | wangly；运行包构造、benchmark、比较器、`run_corrected344_factor_production.py`、retention/审计公共文件；与 b 共享代码，与 e 共享容量证据 | 只读当前进度与终态，接收未完成 patch 的实际工作区，不中断 r03 |
| b 提速 | 先接已有性能证据和最终调用链；Z2 r03 不改；任何新真实运行仍须原正确性/容量/16 核要求 | H2/H3 在 wenjie，Z4 在 wangly；共享 `formal_sse_calibration`、kernel/day runner、ModelSources、回放/配对、发布与资源框架 | 阅读第 4 节和机器证据，与 a/c/d 明确文件负责人和代码冻结点，再开展该线授权工作 |
| c 沪市定参 | H1 各必需项通过、H0/阶段准入重新通过；H2 全期冻结后才能 H3 | wenjie，`heavy_task`；新 H2/H3 协调器、配置、public input、`formal_sse_calibration` 与 runtime；与 b/d 争用同账户重任务和共享模块 | 读取 H1 最终收据，核 601 日投影/三表等价，接好 v2 六核配置和日级恢复入口 |
| d 沪市生产 | H4 可先做获授权的框架实现，但真实 P75 必须等 H3 正式包；H5 必须等 H4 全部验收与准入 | wenjie，`heavy_task`；待建沪市启动器、ReceiptStore、retention/发布、正式评分、D9；与 a/b 共用框架，与 c 共用账户/数据契约 | 核 H3 依赖尚未满足及 wangly 固定假设，先做函数级复用评核，不拿 pilot 数值包冒充全期包 |
| e 存储盘点 | 仅两账户只读盘点和清理方案；删除另按现有授权边界或用户决定 | 两账户；原生对象分页、quota、材料消费者和恢复凭证；不停止 scope，不同步活动检出，不做全桶递归扫描 | 复核摘要时点、已知写入和 Z4 缺口，按材料消费者列候选，不提前删 r05 |

这五条线的主要依赖不能完全并行：b 若改共享科学代码，会影响 a/c/d 的运行身份和续跑校验；必须在新阶段启动前合并、验证并固定 commit，不能在运行中改同一检出。c 与 d 的真实重任务在 wenjie 共用 `heavy_task` 锁；同一账户只有一份常规研究检出。a 的 Z3-D 应在最终生产代码和资源冻结后运行，否则样本的代码身份可能不再对应 Z4。e 的只读摘要可以并行，实际清理不能碰运行引用和未验收产物。所有线共用本机 main，commit/push 及同文件修改须串行协调。

## 8. 待决定与收尾状态

Z4 按 17:32 保守账约超硬配额 19.12 GB，且 Z2 继续增长。需要先由存储线提交有依据的账目与处理方案；超出本 PLAN 既有日志/证据无损压缩授权的删除、扩容或容量规则变化，交由用户决定。本会话不再发起授权提问。

H1 各项已完成，没有新增待授权项；阶段码缺失股票日按既有合同显式保留，后续回放不得默认为正常状态。五个未完成 v3 文件留给深市线继续，不在本会话补做。后续会话的创建和分派由用户安排，本会话没有代建会话或发送跨会话消息。

四项交付状态：本机 H1 收尾已提交为 `48572f9c…`；GitHub 同一 SHA 已读回核对，本交接及 PLAN 随后作为一个文档集合提交推送；服务器保持 wangly `8fef5cad…`、wenjie `daff35cc…`，不分发文档；业务状态为 H1 全部完成、Z2 r03 保持运行。最终文档 SHA 见本文件的 Git 提交和会话交付消息。

本会话完成文档推送核对后停止，不启动任何新阶段。Z2 自动任务独立继续，结束后的第 4、5 步留给深市线；若交付前自行停止，只记录原因和现场，不修复、不续跑。

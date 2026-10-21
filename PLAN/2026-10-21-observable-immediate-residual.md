# 可观测即时撤余合同与六核续跑实施计划

> **执行者：** 按 `executing-plans` 逐项实施；模型固定 `gpt-6.1-sol / xhigh`，本地 main 修改、验证、分项提交并推送，服务器从 GitHub 快进同步。

**Goal:** 将公开消息中的干净即时全撤定义为不留余量的申报，以同一可观测合同完成六核与后续结构定参。旧签收 29 日按新身份重新计算；重启前报告性能结论和预计用时。

**Architecture:** 扩展公共 `snapshot.replay.visible.szse_visible_tables`，发布 `szse-matching-episodes-v6` / `szse-observable-immediate-residual-v1`。参考、编译、快照和定参继续共享同一计划、数值内核、范围页、scheduler 与对象发布。显式历史 v3/v4/v5 保留原语义，当前采集链移除来源双情景及歧义准入。

**Tech Stack:** Python、pandas、NumPy、Numba、pytest、DailyScheduler、ObjectPublication、run_guarded.py。

## 合同与边界

M 单的初始撮合块连续，首笔撤单与该块末尾同刻且原生序号加一，并全额撤销余量时，定义为 `immediate_no_residual`。其可见数量为已成交量，余量不入盘口，撤单不计入投资者撤单。零成交同形态申报不进入可见委托。该定义覆盖原 R_a/R_b/R_c 和 v4 规则情形，无需推断撤单来源或价格笼子。

未知引用、数量或参考簿不符、终端未闭合、部分撤余、R_d、多档成交缺撤单和非连续块仍失败。已有 M/U 正常留簿、限价价格闭合、窗口截止和原生顺序合同保留。资源、存储或查询故障仍须保护成果，不能以业务停止规则绕过基础设施限制。

删除 `source_scenario` 选项、两类 consumer 的情景分支、双情景脚本和 source_ambiguous/冻结上下界准入文字。历史结果和证据保持原身份。

## 函数级复用评核

| 函数与调用链 | 已有能力、测试和实测 | 决定 |
|---|---|---|
| `szse_initial_processing` → `szse_visible_tables` → `ReplayPlan.from_events/from_tables` | 保留初始块原生连续性、时刻、成交量及撤余量；可见流、参考簿和 v4/v5 反例测试已有覆盖。父计划与可见变换各执行一遍相同初始汇总，规范化是普通日最大累计CPU阶段 | 父计划将同次同源汇总直接传给可见变换，省去重复聚合；在既有 M/Z 分支增加可观测合同，不新增状态机 |
| `ReplayOptions` → `event_prestate` / 编译回放 / snapshot | 版本控制、前态后态、截止及合同匹配；显式历史版本保留 | v6 成为 XSHE 当前版本；新增身份与计数沿 metadata 和 worker lineage 传递 |
| `VisibleCandidatePolicy` 与 `szse_replay` 研究适配、`_prepare_direct_pair_inputs`、`build_formal_lifecycle` | 已有可见投影还包含价格类型可识别性及评分分组，不能直接激活为本次即时撤余定义；原生回放本身不会改写下游申报量和撤单列表 | 复用现有研究适配位置，增加统一稀疏公开投影；在原始回放核验后传给前态、生命周期、直接候选和窗口支持，保留原生序号和event_pos，不另跑状态机 |
| `raw_ledger`、`classification_evidence`、参考簿 | 独立数量账本、前缀全深度比较和不可逆证明；2024-02-08 八股账本已通过 | 复用并输出即时撤余的参考核对；不为成功日重复取数 |
| `CalibrationStockDayConsumer`、`_ParallelCalibrationContext`、`_run_calibration_candidate_shard`、`_StreamingCalibrationSummarySink` | 正式六核充分统计；同压力输入 4/8/16 进程逐项相同，v5 16 进程实际 15.24 核 | 原估计器与分片直接复用；移除来源情景，指定版本仅用于一次性历史比较 |
| `iter_channel_closed_inputs`、`replay_plan_for_input`、`DailyScheduler` | 单日范围页、parser4、计算12、共享字节预算、同频道窗口内闭合 | 直接复用；以所选合同构造计划，不调整 SQL 并发或股票池 |
| `run_open5m_kernel_calibration_szse_history.run`、原行政派发器 | 日级 receipt、内容哈希恢复、失败后停止；原 progress 未覆盖退出路径 | 统一终态写入；正式派发提取为已提交入口，复用原日调用及容量检查 |
| `benchmark_open5m_kernel_shards`、`ObjectPublication`、guard | 同输入4/8/16、资源与完整日签收、100G/1600%/heavy_task/交易冻结 | 测 v6 普通日、压力日、失败日与同身份恢复，再核算 601 日工期 |

## 实施步骤

1. 在 `scripts/tests/test_szse_observable_immediate_residual.py` 写合成与反例：买卖两侧、单档/多档/唯一对侧/笼外/第一档未吃空/零成交、部分撤余、序号/时刻不邻、未知引用、未闭合和历史 v5；先运行并确认失败。
2. 修改公共 visible/options/szse/inputs、lineage、核与结构 consumer；移除双情景脚本和专用测试，保留历史分类 fixture 的公共位置。更新两份 corrected_344 配置及原定参 PLAN 的当前合同。运行相关 Windows 测试，独立提交推送。
3. 为任何正常、异常、信号或 guard 退出写 progress 终态，包含退出码、错误、已签收日期与恢复入口；不可捕获的 SIGKILL/OOM 由 scope 外收尾进程补写。补相应退出测试，独立提交推送。
4. 服务器先核对无运行引用及脏文件，快进已发布提交；Linux 相关回归、指定九股一次性影响比较、完整普通日/压力日/失败日、4/8/16 和零重复取数恢复共同验收。v5 拒绝的股票日没有有效充分统计，报告该状态，不能填零或把未签收内部投影当成正式 v5 结果。
5. 分别报告取数、前态、候选、发布的实际耗时与核利用率，结合 601 日真实负载给出名义及较慢情形工期。报告先于正式重启。通过资源及容量条件后，新身份从全期开始，旧 29 日不导入；v6 准入日按同身份内容验证复用。

## 验证入口

Windows 使用 `python scripts/run_windows_pytest.py --log .artifacts/recalibration344/observable-v6/<唯一日志>.log --timeout 300 -- <明确测试文件> -q --tb=short -p no:cacheprovider`，一次一批。Linux 使用同提交、默认 Python 环境及 guard。

## 存储、恢复与权限

wangly 持久前缀沿用 `/home/wangly/hdd-store/outputs/sirui/corrected-replay-344-recalibration-20261020/`，v6 使用独立身份目录。六核完整新增预算 16 GiB、热暂存8 GiB、系统盘50 MiB，并保留64 GiB故障及计量余量；旧v5计入已有占用。准入和影响比较只保留必要充分统计、身份、计数与资源证据，不落原始行或可逆逐笔序列。2026-10-28复查诊断材料；阶段验收后按生命周期规约核对暂存。

不创建定时监控。早盘交易窗口保护继续属于运行 guard。六核冻结后才放行结构/F40实际参数性能准入；不扩大到因子全期生产、标签、模型或部署。

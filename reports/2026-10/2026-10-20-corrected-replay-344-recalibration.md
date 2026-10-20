# 正确盘口 344 列重新定参

执行日期：2026-10-20（Asia/Shanghai）。执行计划为 `PLAN/2026-10-20-corrected-replay-344-recalibration.md`。目标为六个全局共享核及八组结构参数各 601 日定标，止于冻结参数和有界消费者验收。

## 版本与执行范围

起始业务提交为 `11fb8761d55b2800c1040044069dd370c993a3cb`，本地 `main` 与 GitHub main 一致。工作区既有 ML、proxy、raw-bank 修改另存基线清单，不纳入本任务提交。主会话配置及原始运行记录均为 `gpt-6.1-sol / xhigh`。本任务没有授权收益标签读取、全期因子生产、训练或部署。

## 开发前函数级复用评核

| 入口 | 已核对的合同与限制 | 决定 |
| --- | --- | --- |
| `formal_model328_manifest.build_feature_manifest/validate_feature_manifest/source_columns` | 精确验证 328 列顺序、四来源、方向、v5 注册表和旧模型权威；该身份不能扩为 344 | 保留旧校验，公共列校验供独立 344 身份复用 |
| `formal_feature_scope.dependency_inventory/scoped_registry` | 输出读取 v5 行，保留完整内部 scorer 和诊断；状态和 purpose 可裁剪，原测试覆盖保留值相等 | 扩展为 272 个 old 输出和八组消费者，沿用公共状态选择 |
| `collect_structural_calibration_observations/StructuralCalibrationConsumer` | 单次公共回放、正支持及股票日归约；旧开关将 RV 与 Z12 同时跳过 | 扩展 active groups，保留 RV、跳过 Z12；估计量不变 |
| `build_selected_date_bundle/_global_support/_depth_statistics` | 精确右连续分位数、事件→股票日→日期等权，F85 中位数及 50 股票日回退 | 复用数学归约，扩展八组独立来源 |
| `formal_structural_binding/formal_runtime_v2` | 旧 v1 要求九组 200 日，v2 要求分组股票日核及混合来源 | 新身份单独校验 601 日全局六核、八组和实际回放来源；保留旧规则 |
| `build_window_states_v2/目的聚合` | `state_ids` 和 `compute_illiquidity` 已接入真实引擎，深度解析仍要求 Z12 | 复用选择路径，按消费者解析尺度 |
| `QueryPlan.for_research/DailyScheduler/ObjectPublication/日级恢复` | 单日有界页、账户 SQL 锁、内存准入、对象回读与身份恢复 | 直接复用，真实验收核对实际调用 |
| 六核层级归约、`formal_f40_stages` | 复用中位数层级与精确阶段匹配；历史全期平均有效核数约 3.98，压力日匹配仍有长尾 | 不改科学算法；全期前重新测量并发、吞吐、空间与长尾 |

旧性能只作规划依据：三股试算不证明全日吞吐；旧 601 日结构结果不证明本次工期或内存上界。任务按 parser4+最多12个单线程 worker 起步；纯计算在总16核内比较4/8/16。当前未通过完整普通日、压力日和实时存储准入，尚未启动全期任务。

## 任务状态

| 任务 | 状态 |
| --- | --- |
| 1：344 清单及八组消费者 | 本地检查通过，版本分发见执行记录 |
| 2：八组采集、归约、运行准入 | 实施中 |
| 3：观测和复用证据 | 待执行 |
| 4：有界真实与完整日准入 | 待执行 |
| 5：601 日六核 | 待执行 |
| 6：601 日八组结构 | 待执行 |
| 7：冻结与交接 | 待执行 |

本地合成验证日志及原工作区身份保存于 `.artifacts/recalibration344/`；服务器材料按计划区分 S3、热暂存、系统盘预算。最终参数和必要支持只保留一个规范来源，F40 暂存按最后消费者及恢复验收到期；原始 L2 行仅驻留公司服务器内存。

## 344 列范围验收

清单内容 SHA-256：`fec3279a3b98e2db66602d77b2f89093b97a40665dae7cf698383e9b2cf51a18`；依赖清单 SHA-256：`698b3b57d5ebde7e4172ecd34aea42a5455e5d419d2260f0797713ba91759c2c`。原 328 清单的全部字段和身份保持不变，恢复 16 列由 v5 注册表精确展开，以 buy、sell 顺序追加。新候选清单不读取模型分裂次数，也不声明绑定旧模型。

Windows 无窗口入口在 `C:/Python313/python.exe` 执行范围、公共选择和旧模型权威三文件，42 项通过，57.98 秒，无失败或跳过；日志为 `.artifacts/recalibration344/scope-py313-r01.log`，启动器记录墙钟 60.46 秒。此前 Python 3.12 批次为 41 项通过、1 项因缺少 Numba 失败，原日志保留；该批不计为完整通过。Linux 和真实数据验收尚未执行。

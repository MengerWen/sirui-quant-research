# 2026-10-26 Z1 实施与函数复用

Z1 按原八组支持、F40 紧凑事实、原输入收据和逐股票日不变量验收。2024-07-01 的两项原料已退役，原 SHA 与正式退役凭证保留在 `2026-10-26-factor-computation-evidence/z1-source-gate.json`。替代日期按用户要求，从该日后的交易日依次检查：日包、八组支持、F40 事实及输入收据完整且 SHA 通过，并由本次 Z1 运行确认至少一个股票日存在特殊通道正 gap 边；不符合则顺延。2024-10-08 和 2026-03-19 保留，其他缺失基线也沿用同一替换规则。实际选日以完整签收记录为准。

## 编码前的函数级评核

| 入口 | 现有契约、测试和实测依据 | 决定 |
| --- | --- | --- |
| `run_open5m_real_data_calibration._run`、`structural_query_plan`、`structural_streaming_loader` | 单日 `QueryPlan.for_research`；三表只驻留内存；12→16 worker；原 2024-07-01 51 条 SQL、10,681,430 行、65.389098 秒。已有真实日级收据和 runner 测试。 | 直接复用取数、回放、调度、精确归约、F40 发布及回读，不另写采集器。 |
| `StructuralCalibrationConsumer._consume`、`StructuralCalibrationWorker`、初始化入口 | 单股一次因果回放，返回紧凑支持；继承冻结六核和 v7 回放合同。`test_structural_calibration_worker` 覆盖初始化、fork/spawn、紧凑任务和范围绑定。 | 在专用 Z1 执行入口扩展观察与比较，不修改生产消费者的默认行为。 |
| `pre_factor_special_lane_checks.prepare_historical`、`historical_prices` | 从固定历史提交解析实际评分函数，只在显式上下文中复现 T1 前评分。已有正/零 gap、赢家变化和公开轴测试。 | 直接复用历史评分上下文；同次内存输入生成逐股参考支持，再将其日级归约与原 v7 日包逐位核对。原基线不覆盖、不重建。 |
| `PairCandidateBatchView` | 已有流式列投影；正 gap 条件为特殊通道且 `special_marketability_tick_gap > 0`。既有 T1 真实核验逐股计数。 | 增加只保留计数的 sink，不保留候选边或原始行。 |
| `merge_worker_payloads`、`WeightedSupportRun`、`load_reusable_day_pack` | 精确值、权重、计数、空支持；多数支持日级归约，仅 grouped 支持保留逐股数组。读取校验原包 SHA 和退役登记。 | 直接复用归约及基线读取。逐股比较来自同流历史函数复现，须先通过原包归约锚点；不能把日级汇总比较冒充逐股比较。 |
| `write_f40_source`、`validate_f40_sources`、F40 四阶段的日级收据 | 每股紧凑事实具有独立 SHA、股日身份及计数；原四阶段的支持和审计仍保留。601 日 F40 已有独立完整验收。 | 复用事实与阶段 SHA 校验。逐股事实不变且阶段科学函数一致时沿用原阶段支持，不重复跑四阶段。 |
| `Objects.head`、`Objects.hash`、`ObjectPublication` | 精确对象键、身份约束、完整 SHA 与发布回读；现有存储测试和生产签收使用。 | 直接复用候选筛选、来源读取和新审计发布。 |

## 资源、保留与验证

整个任务运行在 wangly 的 16 核、100G、swap 0、`heavy_task` 和交易冻结 guard 内。同账户只有一条 SQL。复用 4 线程解析和 12→16 个股票 worker；Z1 的历史/当前同流对照在同一股票 worker 中顺序进行，避免重复取数及并发超额。该对照的耗时按实测记录，不沿用旧单遍耗时当作本次性能。

Z1 与 Z2 共用计划的 20 GB 持久预算、50 MiB 系统盘控制预算和 8 GiB 热暂存上限。原日包与 F40 归档只有有界热读取，不新增历史原料永久副本；当前支持及 F40 事实供 Z1 验收和 Z2 合法复用。逐股比较仅保存支持身份、正 gap 计数、变化项及异常，不保存原始三表或完整候选边。审计和支持保留至 Z2 复用及报告复查完成，最迟复查日为 2026-11-09；不得因 Z1 签收而提前删除原 v7 基准。

验证覆盖正 gap 支持变化、零 gap 全支持一致、权重/计数/缺失变化拒绝、事实身份变化拒绝、基线 SHA 与输入收据完整性及选日顺序。Windows 使用仓库测试入口；服务器真实验收保留配置、代码 SHA、输入收据、阶段计时和 guard 资源证据。任一原定不变量失败即停止，不将失败改作候选日期不合格后绕过。

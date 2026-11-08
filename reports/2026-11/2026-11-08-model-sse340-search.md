# 沪市 340 两段搜索、选优与 test

## 7922939b 续跑及 P1 检查

L3 已按更新授权在 wenjie 运行；L1 和 L2 三日收据直接复用。P1 开发前继续核对函数级复用表：`sse340_search.prepared_design` 直接消费 `szse344_b6.build_design` 的树、方法和五折；`fullmarket_l5` 直接调用 D20 `evaluate_checkpoint`，每个方法的分数头分别取全市场前 5%；`l5_points` 复用 `checkpoint_summary`，H5/H6/H7 只增加结果消费函数；H9 调用原 `select_szse344_d19.best_checkpoint`。这些函数不拟合模型，不改深市源码，不发布可运行合同。其本机成本只有小型清单生成和合成累计量归约，训练性能仍需服务器正式原库验证。

核对发现 D8 和 D20 的接口冲突：D8 回归跟踪 L5/A5/L20/A20，LONG10/SHORT10 配对跟踪 A10；D20 的 A 两腿股数不等时 `A_pending=true`，其 `total.n=0`。原 `StandardErrorStopper.standard_errors` 必须有至少两个实际 OOF 日，因此拒绝该累计量。深市历史训练显式使用 `evaluate_excess_checkpoint`，其完整原值需要保留，但 D20 已将超额 L 限定为事后统计；不能直接用于沪市新训练。将 A 改成忽略不等股数日、补零、只取相等日或仅跟踪 L，均需要用户审定。已提出该决定问题，标签和独立 P1 检查继续；不以代码例外或任意默认规则替代决定。

接口现场检查复用 D20 `evaluate_checkpoint` 和原 `tracked_lanes/StandardErrorStopper`。只用两个已签收 Development 日，给不可买股票较高的确定性诊断分数，以检查合同是否对合法分数输入有定义；这些分数不是模型预测，不构成模型成绩，训练调用为 0，不读取 test 预测。检查来源和两腿股数绑定到 `labels/search-admission.json`。

下文首次 L2 停止状态为历史记录，本轮最终状态以续跑交付节为准。

本次停在前置标签 L2：三日全期外推 4.0202 小时，超过 3 小时；另有 `688615/2024-10-08` 双侧无报价窗口待审。L3 未放行，因此本 PLAN 的业务开始条件尚未满足。已完成函数级复用评核；未发布沪市模型合同或搜索清单，P1 的业务实现和服务器原库补验尚未完成，P2–P5 未启动。

授权范围为 P1–P6，依据 H1–H11 及深市 D6–D8、D12–D14、D16、D18–D21。标签 L3 签收是业务启动前提。Development、seen test、unseen test 必须分别保存并报告；看过 test 后成员、轮数、种子不可修改。

## 开发前函数级复用评核

| 代码与函数 | 复用决定 | 契约、测试及性能依据 |
|---|---|---|
| `open5m_330_contract`、`szse344_contract.Szse344Contract.folds` | 复用目标、历史窗口、折和原生参数；沪市另绑定市场、340 列及标签 SHA | 原实现严格核对 425 个 Development 日、15 折和 308 个 OOF 日；深市合同 `2d813985066d575f231032f8d25379eafcea45b88a2e9962ea668b16c4b21527` 的源码保持原字节 |
| `szse344_b6.build_design`、`szse344_search.tree_catalog/training_units` | 直接复用两套第一段树、31 套第二段树、35 回归和 28 排序候选的生成及分组 | 深市冻结第一段为每周期 98 个模型候选、91 个共同停止单元；LONG10/SHORT10 配对训练。第一段五折索引 `(2,5,8,11,14)` |
| `szse344_search.build_stage_manifest/validate_stage_manifest`、`szse344_stage1.verify_unit`、`summarize_development` | 复用签收验证；沪市清单独立绑定 H5/H6/H7 和来源 | 通用旧入口要求 133 方法或旧 S5 比例，不能直接发布沪市 63 方法清单；复用 B6 已有候选生成后绑定新身份，不改旧验证分支 |
| `szse344_runtime.NativePath/run_cohort/training_spec`、`szse344_dataset_cache.DatasetCache` | 复用原生拟合、随机种子、训练集装配、分箱和共同检查点 | 原生线程固定 1；公共分箱缓存以合同、输入和训练行身份绑定；`restore_current_weights` 恢复当前训练权重 |
| `cohort_scheduler.run_cohort_queue/EvaluationWorkers` | 通过已有 `runner/evaluation_function` 接口复用共享调度 | 训练、分箱、评价共用 16 个 CPU 槽。深市 W5 已验证 3 个常驻 cohort、8 个分箱槽、45 个 OOF 折模型；按沪市行数重新做内存准入 |
| `szse344_stopping.make_stopper/StandardErrorStopper`、`szse344_evaluation` | D8 原语保持；H5/H6/H7/H9 的比较只用 D20 绝对 L5 | 深市调用中显式 `evaluate_excess_checkpoint` 属于历史重放身份，不得改写其默认值。A 两侧股数不等的数值不得用于新选优，报告保留两腿及股数并标待定 |
| `run_szse344_w5.Run.phase`、`halving` | 复用共同轮次、前缀恢复及累计量签收流程；H7 排名适配为 L5 | 原 `halving` 使用 S5 四序列排名，不符合 H7；只替换排名消费函数，不复制训练引擎；树数依次 31/16/8/4/2 |
| `select_szse344_d19.best_checkpoint`、`run_szse344_d19.fixed_cohort/verify_replay/prediction_table` | 复用同检查点 Sharpe≥3、冻结轮数、原种子逐位核对及 float32 OOF | 原种子 `20260918` 先完成重放，之后运行 `20260919`–`20260922`；深市已有完整重放和 50 份 OOF 证据 |
| `report_szse344_d19`、`finish_szse344_d19.final_jobs`、`common_test_end` | 复用 OOF 键核对、25 模型等权、风格残差、最终重训及独立日历 test 缺口检查 | D20 报告入口优先使用 `recompute_szse344_absolute_returns` 的绝对收益；全市场同期收益、超额 L、中间价 L 只作事后列。子集只报告 |

## 资源及保留

搜索在 wenjie 独占 16 核，guard 100 GiB、swap 0；派发采用 80 GiB 线并保留账户及 tmpfs 余量。第一段前约 10% 单元外推第一段、第二段、选优、test 总业务墙钟，阈值 20 小时；超出先优化并保留断点，优化后仍超出才停止。

持久预算 4 GiB，包含第一、二段累计量、成员清单、50 份 OOF、50 个最终模型、test 预测、失败与恢复收据；不保存每轮完整预测。标签另预留 2 GiB，其他任务保守预留 110 GB、故障余量 20 GB。热分箱及有界输入暂存预算 8 GiB，控制记录 128 MiB。正式结果消费者为本报告、基准复核和后续获授权的新因子比较；热副本在阶段最后消费者及持久回读结束后释放。

## 执行状态

标签 L3 尚未签收，搜索业务未启动；未生成成员或读取 test 预测。两个周期均没有第一段方法排名、H6 方法、减半记录或 H9 成员/轮数。没有启动训练来填补这些空项；H10 的前约 10% 单元速度门尚未执行，搜索业务墙钟与训练调用均为 0。

| 阶段 | 状态 | scope 墙钟/CPU/内存 | 速度门 |
|---|---|---|---|
| 第一段 | 未启动 | 不适用 | H10 未测 |
| 第二段 | 未启动 | 不适用 | 无 H6 输入 |
| 选优及五种子 OOF | 未启动 | 不适用 | 无第二段累计量，未进行原种子重放 |
| 最终重训及 test | 未启动 | 不适用 | 无冻结成员和模型 |

## 与深市基准并列

下表仅抄录已签收 [D20 更正报告](2026-11-08-model-szse344-absolute-returns.md)的全市场绝对 L5；每格为 bp / 年化 Sharpe / t。沪市没有模型结果，不作比较判断。只读取已提交的深市报告，没有读取沪市 test 预测，也没有重训深市。

| 阶段 | 周期 | 深市基准日数 | 深市绝对 L5 | 沪市绝对 L5 |
|---|---|---:|---|---|
| Development OOF | 11:30 | 308 | 38.25 / 5.07 / 5.60 | 未运行 |
| Development OOF | 收盘 | 308 | 34.02 / 3.25 / 3.59 | 未运行 |
| test 已看段 | 11:30 | 176 | 17.18 / 2.50 / 2.09 | 未运行 |
| test 已看段 | 收盘 | 176 | 21.87 / 2.46 / 2.05 | 未运行 |
| test 未看段 | 11:30 | 82 | -14.23 / -1.65 / -0.94 | 未运行 |
| test 未看段 | 收盘 | 82 | -16.37 / -1.19 / -0.68 | 未运行 |

A 继续标“待定口径”，没有决定两侧股数不等的处理，也没有单列纯空 S。沪市 q=1%、10%、20%、行业/市值中性化和中证 500/1000 子集均未运行；详细结果表需在标签放行后按 P1–P5 取得，不能用深市数值填入。

## 版本、状态及遗留

全部代码完整 SHA、标签审计、资源累计、Windows 检查及保留源见 [标签报告](2026-11-08-model-sse340-labels.md)和[证据](2026-11-08-model-sse340-labels-evidence.json)。本次本地代码提交、GitHub 推送及 wenjie 对应运行版本同步已分别核对；业务状态为“标签 L2 停止，搜索未启动”。报告与证据进入 main 并推送后交付。

深市合同 SHA `2d813985066d575f231032f8d25379eafcea45b88a2e9962ea668b16c4b21527` 保持不变；测试逐字节核对 `d20cb2d9` 中深市标签集合、W5 累计量引用、选优/test 及 D20 结果清单。SSE 入口只写 wenjie 的本任务前缀，没有改写深市签收结果。

本次没有搜索热缓存或模型需要清理。标签诊断保留在 wenjie S3 的 19 个对象中；Windows 测试目录及服务器专属空热目录已释放，小型停止与恢复控制记录保留。协调目录记录服务器释放；当前未完成项为报价口径审定、L2 速度门、L3 全期签收及其后的 P1–P5。

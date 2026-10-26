# 2026-10-26 Z2 实施与函数复用

Z2 只重估 `f31_bottleneck_threshold` 和 `lambda42`，使用原冻结六核，在全部 601 日上按原精确右连续加权归约冻结。其余六组从已签收 v7 来源逐位复制；参数相同或不同均是合法结果。Z1 的 2024-10-08、2024-10-30、2026-03-19 已完整通过，详见 Z1 报告。

## 编码前的函数级评核

| 入口 | 已有能力与限制 | 实施决定 |
| --- | --- | --- |
| `formal_calibration_scope.validated_parameter_groups`、`configured_parameter_groups`、`corrected344_scope_identity` | 原九组及 v7 八组清单有严格校验，v7 绑定 scope v1；未支持两组或 scope v3。 | 增加独立 v8 运行 schema，只允许固定两组、scope v3 和 T1 合同；原 schema 的组数与范围校验保持原义。 |
| `collect_structural_calibration_observations`、`StructuralCalibrationConsumer` | 已有 f31 local-best、BBO λ42 支持及回放、分组、缺口处理；当前除 RV/Z12 外仍会生成其他支持，并以 F40 暂存根决定是否做 F40。 | 复用现有数值函数；按 active groups 选择输出及 F40 消费。两组模式不生成没有消费者的 F40 事实、episode 或其他支持，不更改阈值、公式、权重与缺口合同。 |
| `run_open5m_real_data_calibration._run`、`run_open5m_selected_date_calibration.run` | 现有网关、12→16 worker、日级包、输入收据、失败保留及同身份续跑已用于 v7；支持 schema 和 F40 捕获尚固定于完整八组。 | 扩展版本与实际 F40 消费判断，复用全部取数、签收、恢复及调度入口。先做与 Z1 支持逐位相同的有界两组实测，再续跑完整日期。 |
| `build_open5m_selected_date_calibration_result.build_selected_date_bundle`、`_global_support`、`right_continuous_quantiles`、`_group_result` | 精确全期归约及原方法定义已签收；部分组工厂仍无条件取 f16/f85/RV/p03。 | 让组工厂遵循 active groups，直接复用全期归约和两组既有工厂，新增两组 bundle 身份，不另写分位数或股票日权重算法。 |
| `formal_runtime_corrected344` 与 `_verify_sources` | 原运行包严格绑定八组、601 日、scope v1 与两个完整来源；尚无 v8 的两组新来源加六组复用来源。 | 增加显式 v8 组合及 v3 运行包校验，核对新旧来源、逐组复制、全期覆盖与参数消费者。保留旧包字节及旧版本读取。 |
| `Objects`、既有容量准入与日级清单 | 单对象 SHA、原子发布回读、账户摘要和任务留存已存在；旧 r05 容量固定 60 GB。 | 复用存储接口，按本计划 20 GB 包络和 8 GB 待验收峰值登记；第五日做容量外推、第十日做工期外推，超包络停止新日期。 |

原 v7 末九日中位数 94 秒/日及 Z1 的 12→16 worker、单路取数和完整回读只作为成本依据。Z1 为双评分对照，不能作为 Z2 单遍正式速度。新增两组模式须给出真实输入、输出逐位等价、16 核实际利用率、吞吐和端到端耗时。

## 保存与验收边界

配置由原 v7 派生，仅改变 schema、active groups、scope v3 绑定及 T1 合同，附完整 diff。`f40_staged_calibration` 的配置值保留；该项只在存在 F40 消费组时生效。两组模式没有 F40 消费者，因此不产生其大型原料，这也是遵守 Z1+Z2 20 GB 包络的必要条件。

结果根为 `/home/wangly/hdd-store/outputs/sirui/szse-t1-structural-20261026/`。原始三表只在内存，支持按日持久发布并回读；同身份的已签收日复用。原六核、v7 八组来源、旧运行包和 r05 基线保留。系统盘控制不超过 50 MiB，热暂存不超过 8 GiB，运行资源沿用计划；支持和冻结产物保留供运行包、Z3/Z4 及复查使用，最迟 2026-11-09 核对保留状态。

正确性检查覆盖旧九/八组行为、v8 的两组和 v3/T1 身份、无额外支持或 F40 载荷、原精确归约、合法缺口、来源校验和六组逐位复用。正式启动条件仍包括 Z1、真实两组支持对照、完整容量准入与当前运行引用检查。当前阶段尚未启动正式 601 日计算。

## 两组采集与归约入口验收

v8 配置、两组采集、日级入口及精确归约已实现。Windows 定向回归为 88 项通过、2 项平台跳过；新增的 8 项全部通过。范围包括原八组行为、两组模式跳过无消费者计算、v3/T1 身份拒绝、消费者绑定与两组精确分位数。

两项检查单列处理：旧 scope v1 的依赖清单测试在未修改的 `808b54bb06212bef3669766410e15c2d39b025cc` 上同样失败，138 项输出的动态清单多出 `definition_version` 与 `registration_identity` 字段，未改动冻结清单。实际引擎测试因 Windows 环境没有 `numba` 无法执行，须在服务器补验。原始运行及隔离基线日志见证据目录的 `z2-unit-r01.log`、`z2-baseline-scope-r01.log` 与 `z2-regression-baseline.json`。临时 detached worktree 已确认无未保存成果和进程引用后正常移除，凭证为 `z2-baseline-cleanup.json`。

此处只签收采集与归约代码；服务器实测、601 日结果、六组复制及新运行包均须分别验收。

真实两组实测复用 Z1 的 `support_identity`、已签收逐股身份、日包读取与原单日 `_run`。独立核对入口只负责逐股及归约断言，不增加采集或数值实现；容量检查从 Z1 提取为共享函数，两处采用同一准入公式。输入收据和 Z1 审计先核对 SHA，计算中逐股拒绝任何支持、权重、计数或覆盖差异，发布后再比对日级锚点。

服务器在 `507ce7670663a1dfc88214b7039ea5e337caf14b` 上完成 91 项定向回归，包括 Windows 缺少 `numba` 而未运行的实际引擎路径，guard 退出码为 0；只排除已证明在基线上失败的旧清单测试。逐股实测核对入口另有 28 项 Windows 回归通过，覆盖值、权重、计数、覆盖、额外支持、F40 载荷和股票身份的拒绝条件。分发及运行凭证为 `z2-wangly-sync.json`、`z2-linux-tests-launch.json`、`z2-linux-tests-result.json` 和 `z2-subset-unit-r02.log.json`。wenjie 本阶段尚未同步。

全期容量控制复用 `Objects.account/page`、原子控制发布及原 selected runner 的日级签收边界。原生产入口的 `capacity` 固定为 60 GB，不能直接用于本阶段；两组入口增加 20 GB 的专用检查，包含 Z1、实测与正式支持的全部任务前缀，不只计算 Arrow 包。每个已签收日重新核对账户、系统盘、控制文件和热暂存；从第 5 日起按计划公式外推，第 10 日起给出实测工期。检查在下一日派发前完成，两组模式只允许单日并发及显式结构冻结。该控制不改变采集或归约数值。

容量控制及其关联归约、日包和续跑回归在 Windows 上共 27 项通过，凭证为 `z2-storage-unit-r01.log.json`。容量拒绝覆盖实际占用超额、第五日外推超额、账户摘要滞后及配额不足。

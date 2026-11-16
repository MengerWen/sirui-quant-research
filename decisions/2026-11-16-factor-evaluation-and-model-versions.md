# 2026-11-16 固定基准、因子评测与模型版本

## 比较合同

按 [实施计划](../PLAN/2026-11-16-factor-evaluation-and-strategy-comparison.md) 执行。B0 指沪市 sse340 与深市 szse344 已登记的冻结模型组合；简称不替换原模型 ID。B0 不随候选特征、比较页或训练代码更新。归档显示日期为 2026-11-13，计算与发布时间保留原记录。

比较固定两种底仓、两种排序、两个周期、L/A、四档 q 和三档做 T，共 192 配置。配置从 `baseline_base_evaluation.CONFIGURATIONS` 和已登记比例产生。新增版本唯一实验变量为预注册特征集合；不重新搜索超参数，不改标签、股票池、成员、轮数、费用、F1–F9 或底仓可得时点合同。

设初始金额 N、纯底仓金额 B、版本做 T 增量 A：绝对收益为 `(B+A)/N-1`，同底仓超额为 `A/N`，相对 B0 增量为 `(A-A_B0)/N`。合计先加沪深金额再除合计初始金额。金额沿既有连续账簿计算，分期评价不重置持仓，也不把后续退出现金流计入前一期。

Development 输入 425 日，OOF 308 日；历史 Test 为 176+82 日，策略共 566 日；因子输入诊断 683 日。已使用的 Test 标为研发历史，不能称为新的独立盲测。缺口保留缺失和原因，不补零或拼入 B0。

## 输入定位与当前核对

2026-11-16 初查：研究 main 为 `d01516f3b1da28edfd1c85ec7125837b870801bc`，dashboard main 为 `9b0e558fa35073fc3612bfbe795c68ff80d1d16c`。研究两个 Windows 路径返回同一个 absolute Git dir；dashboard 是独立仓库。研究未跟踪材料属于其他任务，保留且不暂存。dashboard 工作区干净。两台服务器 main 均为 `9eab1f3d280ca37bf5614dc4cd8b174f12cdc185`；首次进程清单无业务计算，完整引用检查和同步另记执行证据。

| 输入 | 权威来源与约束 |
| --- | --- |
| B0 模型、成员和原预测 | `reports/2026-11/2026-11-08-model-szse344-baseline-registration.json` 与 `2026-11-09-model-sse340-baseline-registration.json`；由各自 objects 和 provenance 绑定完整哈希 |
| B0 192 配置金额 | wangly `outputs/sirui/wangly-csi2000-base-position-20261116-ratios-01a1e3a7/market-comparison.json`，SHA-256 `cccc7033c09e85bd4e4f1a5c7d1712d3acbb8bd04a2cb836f537b6a3217ecb4c` |
| 两市准备数据 | `2026-11-16-baseline-g2-comparison-evidence/config-wangly.json` 绑定准备 aggregate `31c47dec036a2db434ce69377e3e415db5e957ef3e6b2c18784e36887e435074`、沪市 manifest `fa64e1089c5b3ca5aa2aabbe7aa65e0bb7c35a64379cbeb98a03aa63f38a35a6` |
| G2 OOF | D24 JSON 的 `signed_oof_inventory.receipts`；50 成员、每周期 876565 行；`input_hash=55e1018f523939f6838d537d520335d32e57bc9e636e5fa1997414248e6be93d`；9 族 34 列，加原 344 列 |
| G2 旧账簿 | wangly `outputs/sirui/wangly-baseline-g2-20261116-01a1e3d6/comparison.json`，SHA-256 `4b88a81eb861cd09870d8940817c0ac6501d04590a2080abeb05c6d33454e0c6`；仅 308 日 |

上述历史收据是读取入口；本轮运行须再次完整验签、核对行键和日期，不能用本表替代回读。G2 最终训练和 Test 使用独立新签收，原 D24 收据不变。G2 名称明确为“沪市原模型＋深市 G2”；合并排序可能改变沪市入选。

## 函数级复用决定

开发前已读取下列实现、调用路径及对应测试；测试存在不代表本轮已通过，实测范围在运行报告中单列。

| 函数或模块 | 已核对行为、测试与限制 | 决定 |
| --- | --- | --- |
| `prepare_szse344_d24.load_candidates` / `szse344_d24_inventory.read_development` | 原生对象 SHA 核对、跨账户投影核对、日期分片不重叠、类别字典和 infinity 拒绝；后者显式只允许到 2025-09-30。`test_prepare_szse344_d24` 覆盖拼接和因果边界 | 复用签收加载与 append_features；增加显式阶段的读取适配，Test 不绕过原 Dev-only 门 |
| `coverage` / `prefix_probe` | 分别以股票日或市场日计覆盖；通过删未来和扰动未来核对当日拼接。旧实现将基列起点写死为 344 | 扩展列起点与区间参数，保留市场广播语义；不改变旧入口默认行为 |
| `run_szse344_d24.scheme_jobs` / `dispatch` / `train` | 原七方案列投影、冻结成员与轮数、16 worker 队列、独立分箱、签收恢复；train 依赖 D24 的 replay 和 prior-member 凭证，含历史种子筛选 | 复用调度、分箱和成员结构；新编排不执行旧七方案与种子筛选。已有 G2 OOF 直接验签复用 |
| `szse344_d24_bins.IsolatedBins` | float64 mmap 共享输入、子进程分箱、单模型单线程载入；共享及在途热预算 8 GiB，单 bin 1 GiB | 直接复用，按实际矩阵与并发重新准入；不把原生 LightGBM 分箱放入长寿命线程 |
| `finish_szse344_d19.final_jobs` / `final_refits` | 全 425 日拟合，5 配置×5 种子×2 周期；保存、回读及 frozen 身份；冻结后缺模型拒绝重训。已有测试核对最终任务无验证折、固定种子 | 通过现有 `sse340_evaluation.bind` 绑定 store、路径和输入，复用内核；新增特征身份进入 member_hash |
| `prepare_test` / `test_predictions` / `test_segment` | 单日标签/特征键、缺口拒绝；16 路单线程预测；模型 actual_trees 回读；原 test_inventory 来源固定为 344 列 | 复用预测和保存；以有签收的版本输入适配器替代固定库存入口，不修改旧签收 |
| `sse340_model_inputs.MarketInputs` / `run_sse340_search.finish_model` | 沪市 683 日集合、258 日 Test 与 176/82 分期核验；固定拟合段已复用深市公共队列与 refit。搜索和淘汰另有独立函数 | 沪市 B0/G2 直接复用原预测；新增高频时只复用固定成员拟合路径，不进入 search 分支 |
| `evaluate_szse_model328_factors.daily_arrays` / `factor_worker` | outer 一对一键核对、共同有效样本 IC、10/40 分组、合法零/缺失/常数区分、日度统计和聚合密度；旧 LABEL、NW lag1、固定原库 metadata 不能直接作为当前合同 | 复用统计原语，新增有周期/区间/池/类型合同的薄适配；不复制收益账或把 pooled OLS 当独立样本推断 |
| `formal_event_replay.build_formal_event_replay` / `event_prestate.build_event_prestate` | legacy/fused/shadow、top_n、列投影和 capture_post；同一轴产出 prestate 与 lifecycle；成交存在双 action leg | C3 共用一次回放，只添加必要归约。H01 快照版另立输入身份，不能称事件精确版 |
| `formal_lifecycle` / `formal_recovery` | 原始委托身份、数量守恒和实际新增恢复；最终 lifecycle 主要是窗口新单，不能代表开盘存量及中间库存 | 复用身份和冲击；队列年龄/在险量需要从共享事件消费归约，未验收前不生产正式列 |
| `run_baseline_g2_comparison.read_g2` / `replace_scores` / `baseline_gate` | 25 成员网格、迭代与输入身份、float32 与日股键、float64 均值；缺预测拒绝；金额容差与离散选股/成交分别核验。现 run 将 END/308 和 G2 名称写死 | 扩展显式版本与覆盖；保留旧入口；新结果仍逐配置通过 B0 gate |
| `baseline_base_sources.schedule_inputs` / `model_days` | 566 日、21 次调整、历史权重与公司行动签收、现成执行准备与延期退出 | 直接复用；各阶段共用日历与账簿，不重新写选股或成交引擎 |
| `baseline_base_evaluation.base_path` / `evaluate` / `verify_rows` | 固定持股数、分市场金额、当日/延期退出、期末盯市、实际费用；交易明细与账户增量分开 | 直接复用全部 192 配置，分期仅切评价窗口，持续仓位不重置 |
| `szse344_comparison_metrics.paired_hac` / `holm` | 日度配对、有缺口保留原滞后间距、lag5/1/10、Holm 保留全族分母 | 直接复用；预注册固定候选与主配置范围 |
| dashboard `build_20261116_base_position.pack` / `render` | 566 日分期、两市初始金额、192 配置、费用与交易金额核对；模板渲染依赖冻结历史 Git 版本 | 迁移一次后固定 B0 路径与依赖哈希；新页构建先验冻结清单，禁止写入 |
| dashboard `build_20261116_g2_comparison.pack` / `append_section` / `csi2000_g2_comparison.js` | 旧适配固定 308 日、G2 专区；曲线按两市实际资本归一，已有样式、SVG 与筛选 | 复用金额公式、编码和交互基础；以版本清单和共同控制器替代固定专区 |

## 实验与审核

预注册 G2 一个补全方案，H01–H04 四个独立增量及一个联合方案。高频两市全部准入时为 8000 次新拟合；G2 复用 750 次 OOF，仅新增 50 最终拟合。不存在入模所需的高频审核时，只推进定义、数据验收和独立接口，不将 idea 写成 reviewed。

Claude 审核按候选 README 的角色分工，保留真实 reviewer、模型、时间和原始返回；Codex 不自行签 pass。当前 8 个高频族及 2 个辅助族均未完成数据准入。辅助族不采购新数据，不以当前财务或持仓回填。

首次 Claude CLI 静态审核调用退出 1，返回 `403 Request not allowed`，input/output tokens 均为 0、modelUsage 为空，没有产生审核结论。8 个高频族继续为 idea，不能推进正式生产；错误原文在本任务 evidence 的 `claude-review-r01.json`。审核入口恢复前，继续独立的 B0、G2 和版本接口任务。

16 项主配置固定 q5、T10。六个候选各 16 项，主检验族最多 96 项，缺结果仍保留该分母；Development 是研发主要比较段，两个历史 Test 与全期为分期描述。每段均报告 HAC5、敏感性 lag1/10 和其全族 Holm，不能按结果缩小候选族。

## 资源、产物与验收

运行前逐账户填入实时 S3、个人 quota、热文件系统、其他任务待写量和实际对象大小。初查个人系统盘约剩 wangly 1.66 GiB、wenjie 1.27 GiB，尚须按字节核对；不是全期容量通过。模型历史耗时只作计划依据：D19 最终拟合 523.92 秒、Test 272.83 秒；新高频全流程的生产、连续稳定性、恢复和实际工期未验证。

本地临时根为 `D:/MG/_TaskRuntime/sirui/factor-strategy-comparison-20261116/` 与 dashboard `.local/runs/factor-strategy-comparison/`，合计初始预算 1 GiB，复查 2026-11-23。正式源码、合同和报告在 Git；模型、float32 成员预测、因子列式面板与日度账簿在各账户 S3 规范根，页面只含聚合结果。临时原始逐笔不落盘。每个阶段签收后释放无消费者热载荷；证据日志与必要恢复点保留到相应验收结束。

本轮原生账户摘要：wangly S3 已用 302224363009 / 500000000000 字节，系统盘可用 1782628352 字节，/tmp 可用 228530270208 字节；wenjie S3 已用 241334928519 / 644245094400 字节，系统盘可用 1368752128 字节，/tmp 可用 397410680832 字节。两账户完整进程引用检查通过，无其他活动业务的待写量。该快照只证明检查时容量；G2 及高频全期新增模型、面板、预测和在途峰值仍须按各阶段实际对象规模准入。

用户已授权实施与发布。分项检查、commit、push 并核对远端；服务器同步、业务执行和 dashboard `npm run deploy` 分别记录。展示按用户要求执行静态合同、纯 JS 和构建检查，不操作浏览器或做发布后页面测试。

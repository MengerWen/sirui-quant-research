# 深市 344 共线性与分组 SHAP：执行合同与复用评核

授权依据为 PLAN `ba666fc7` 的 S1、S2。只用 wangly，16 核、100 GiB、swap 0，业务上限 5 小时。当前接受的合同指纹为 `2d813985066d575f231032f8d25379eafcea45b88a2e9962ea668b16c4b21527`；输入及成员身份仍按正式登记校验。诊断源码不进入旧合同的字节指纹范围。

## 函数级复用决定

开发前已阅读各入口、调用链和测试，初始评核记录于本机 `D:/MG/_TaskRuntime/sirui/szse344-collinearity-shap-20261108-r02/reuse.md`。

| 入口 | 本次用途与决定 | 验证及限制 |
| --- | --- | --- |
| `load_contract(V2_CONFIG)`、`contract_hash()`、`contract.folds()` | 直接复用合同与折定义 | 指纹必须保持接受值；425 天、15 折、308 个 OOF 日仍由原入口检查 |
| `measure_szse344_learning_rates.prepare(full_development=True)`、`prepare_subsets` | 直接复用 Development 数据和历史子集 | SHA 校验、日期上限、`day_block`、周期间数组共享均沿用；不读 test |
| `prepare_szse344_model_inputs.read_frame` | 直接复用日包和 OOF 的有界原生读取 | 完整 SHA、64 MiB 单包上限、临时文件随读取释放 |
| `run_szse344_d19.member_jobs`、`fixed_cohort`、`prediction_table` | 复用 T2 入口，在派发前过滤种子 `20260918` | 固定候选和轮数；不调用会枚举五种子的原 `main`；旧测试覆盖种子、固定轮数及原种子精确累计量 |
| `cohort_scheduler.run_cohort_queue`、`CpuLedger.path_factory` | 直接复用共享执行池、原生训练与释放 | 16 CPU 槽、8 分箱槽、3 cohort、45 驻留模型；相关测试覆盖数值一致、并发、取消与释放 |
| `DatasetCache`、`restore_current_weights` | 直接复用分箱、身份绑定与字段恢复 | 4 GiB 分箱预算、8 GiB 临时预算；不改训练参数 |
| `report_szse344_d19.keys_for_blocks`、`read_oof` | 直接复用 OOF 日股键和 float32 读取 | 新比较使用 uint32 位表示，保留正负零；另用原 `verify_replay` 核对签收累计量 |
| `formal_style_evaluation._uniform_rank`、`_standardise` | 直接复用完整截面的秩与标准化原语 | NaN 仍保留；不改特征预处理。缺失情况下用 pandas 的成对完整 Spearman |
| `rank_open5m_factor_contribution` | 只参考其谱统计公式，不运行旧 launcher | 旧脚本把矩阵和 PCA 写在主流程内，绑定旧 490 列、旧标签、风格分析及选择任务，不能满足本任务范围 |
| `ObjectPublication`、`Store`、`admission`、`Monitor`、`ActiveTimer` | 复用签收、回读、容量、资源及交易冻结扣时 | 正式入口单独绑定新身份规则及 S1/S2 范围；存储限额按本任务设置，仍保留既有保守账户基数 |

新增 `_market_diagnostics.py` 统一处理市场参数、列名前缀分组、相关聚类、谱统计、固定抽样和有符号 SHAP 归约；新增 launcher 组织已授权阶段。没有新增或修改 `szse344_*.py`、`open5m_330_*.py` 或其他指纹覆盖文件。

## 数值与执行顺序

S1 使用模型看到的 Development 入场候选及标准化特征。每日常数列或缺失导致未定义的相关保留为缺失，每对列对其有定义的日子取均值，并保存有效天数；从未定义的对置零。PCA 保存原始特征值；若成对缺失使矩阵不半正定，报告负特征值个数与质量，方差份额仅对正部归一。IC 使用模型对手价 `raw_return`，不做风格中性化。

基础因子按 `fNN`、`cphNN`、`dmNN` 标识归组，同一标识的方向及变体合并。相关簇按 `1-|rho|` 平均连接、0.9/0.8/0.7 阈值切分，与大类及基础分组共同冻结在一张表中。

S2 先重训 150 个折模型，10 份 OOF 的完整 float32 位表示全部一致后，才计算 SHAP。训练期间的模型在释放数据集后以文本保留在内存，不落盘。先测两个偏重的完整折模型（各周期一个），将已完成的训练时间与按树轮数、叶数、验证行数外推的 SHAP 成本、30 分钟归约/发布及外推误差预留合并。超过 3 小时则按日期等额、SHA256(`20260918|market|date|code`) 取样，继续执行；OOF 比较始终使用全部行。抽样策略冻结并支持续跑校验。

同一周期五套树先按行平均 SHAP，再对组内列有符号加总，最后取绝对值并求行均值。月度份额按同一顺序独立归约。SHAP 并行预算为两个 worker，每个预测使用 8 个原生线程；训练单模型单线程不变。

## 资源、恢复与存储预算

S1 按日期并行 16 路，BLAS 每路 1 线程。输入特征约 3 GiB，共享周期特征；训练沿用已验收的三组驻留调度。内存主动停止线 80 GiB，guard 100 GiB，swap 0。新 S1/SHAP 阶段的稳定性和吞吐以本次正式运行记录为准，不把旧 T2 的结果当成本次实测。

结果唯一来源为 `/home/wangly/hdd-store/outputs/sirui/szse344-collinearity-shap-20261108`。持久总包络 128 MiB，控制盘 32 MiB，热分箱及暂存最多约 12 GiB；输入、在途模型和 tmpfs 同时计入 guard。个人 ext4 保留至少 1 GiB。S3 采用当前摘要与既有保守基数两者较大值，并加本任务包络、其他待写量及 1 GiB 故障余量；未通过不启动。

保留分组、均值矩阵及有效天数、聚类、两张 IC 表、逐折压缩的逐日逐列 mean absolute SHAP 和逐日分组绝对和、份额/月度表、签收与身份。逐折归约文件是逐日结果的唯一分片来源，供汇总、复核和恢复，不另复制完整逐日表。逐行 SHAP 和 150 个折模型均不保存。模型内存丢失后若仍需未完成 SHAP，必须重新获得对应模型；已有签收的诊断及 SHAP 归约分片只验证、不重算。

结束时完整回读保留源，释放本任务热缓存和 Windows 测试载荷，保留小型运行日志与验收计数。复查日期 2026-11-15。正式启动前检查清洁 wangly 检出、GitHub SHA、动态库、解释器、线程、配额和实际 guard；停止条件严格采用 PLAN 第 4 节。

## 本地检查

使用 `scripts/run_windows_pytest.py`、任务专属日志及 `--basetemp`：首轮 **14 passed，1 skipped**。覆盖新诊断数值、分组、抽样、正负零比较、有符号抵消，以及原 T2 和共享队列回归。未改训练实现，没有为测速额外启动研究训练。

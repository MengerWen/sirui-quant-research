# F40 P75 代表日提速与冻结

验收对象为2024-10-30、2833只有证据股票。固定原四日基线逐阶段参数，完整日调用与持久结果回读累计32.734141秒；保留这一已验收实现及复现材料。

## 合同与复用

保持完整候选资格、权重位模式、同分规则、股票日与日期等权、精确分位数、匹配身份和全股票科学审计。复用现有阶段入口、原始日包、紧凑事实、8GiB验证输入缓存、公共匹配核和支持归约，不新增SQL或601日计算。

| 函数 | 调用与复用决定 |
|---|---|
| `_day_stage/stage_parameters` | 保留来源签收及阶段依赖，作为完整日计时边界 |
| `_prepared_day/prepare_f40_source_and_anchor/_collect_f40_frames` | 一次读取事实并加工episode，复用相同帧计算anchor，保持原核绑定 |
| `StreamingF40Archive` | prepared模式逐项核对成员、schema、数量、SHA；远端完整回读后签收 |
| `_bounded_map` | 有界任务；重股优先，按股票代码固定归约顺序 |
| `_CandidateMemoryReplay/weighted_file_slots` | 复用只读缓存及现有文件锁，按字节约束候选和并发图 |
| `_linear_features/linear_candidate_blocks` | 完整资格计数不变，上界筛选后仍由NumPy计算保留项精确权重；复用F42近同分复核经验 |
| `publish_file/ObjectPublication` | 原生发布、完整SHA回读；不在S3FS改名大文件 |
| `verify_day_output/compare_stage` | 对照值、权重、dtype、形状、计数、匹配SHA及全部科学审计 |

已阅读并评核用户指定九篇日报中的相关优化。正确性使用Windows候选检查55通过1跳过、Linux真实Numba检查91通过及不可变真实日结果对照验证；冻结文件与实测版本逐项相同。

## 资源与存储

公司账户wangly，16核、100G guard。anchor最多15worker，为归档预留1核；cost和match最多16worker，component_workers=1。并发图总预算48GiB、候选缓存最多8GiB、输入缓存8GiB，其他解释器与工作空间保留余量。实际峰值7.81GiB，匹配平均12.98核。

本轮S3新增峰值上限12GiB、最终保留上限4GiB；现场清理前2.53GB，清理后约0.93GB。8份到期试跑加工归档清除，完整阶段支持、审计、收据和控制记录保留。已验收运行保留唯一完整加工归档。原始601日结构来源、日包、冻结核与前一任务基线均受保护。控制归档完整持久回读后释放本任务热暂存及本地pytest材料；复查日2026-11-23。

完整命令、逐阶段计时、资源、清理字节和代码分发状态见`reports/2026-10/2026-10-24-f40-p75-performance.md`及其证据目录。实测dee94631，冻结c63c921e；主目录main实施、GitHub分发、wangly同步，无临时分支或worktree。

模型配置及实际turn_context均核对为gpt-6.1-sol / xhigh，无辅助模型调用。

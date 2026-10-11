# F40 后续定参优化与续跑验收

正式计算在 wangly 续跑。原运行的 601 日日观测、episode、anchor，以及 283 个已发布 cost 日期均保留。续跑只完成剩余 cost、精确匹配、结构参数合并和正式 v2 发布；两日就绪试算已取消。

代码执行版本为 `0c468105d805a572b0667a7da16ac9831b28fe5e`，对照版本为 `3efd51f8b62ad304a797ae20cb9ce2b84251228e`。所有源代码改动均已在本地 main 提交、推送 GitHub，并同步到服务器 main。本文及验收记录属于运行后的审计文档，不改变服务器执行版本。

归档消费时，一次完整读取同时计算归档哈希、校验成员和解包；缓存按字节预算准入，不同日期的解包可以并行。同一输入的重复加载共享准备结果。损坏归档仍会拒绝。

cost 的块内最大权重通过单次扫描取得，保留原 NumPy 权重值与同分顺序。按 episode 数和订单数的乘积优先调度较大股票，结果依股票代码归约。精确匹配共用候选图的列索引，在构造求解目标时转换局部列编号；原求解器、节点顺序、float64 和同分处理均保留。

参数合并复用成员及顺序完全相同的分组归约，保留逐日期板块归属、股票日计数、日期等权和精确分位数。发布及续跑验证中，日包完整哈希只计算一次；元数据仍与已验证的文件哈希绑定。续跑验证每 16 日更新进度。

真实数据验收使用已封存事实，交换新旧实现的执行顺序，复用相同的加载缓存。下表为两轮平均墙钟耗时，包含各阶段的输入读取、计算与结果写入。

| 环节与样本范围 | 对照版本 | 执行版本 | 耗时变化 |
| --- | ---: | ---: | ---: |
| cost：完整压力日 2837 只股票 | 21.62 秒 | 21.16 秒 | -2.2% |
| 精确匹配：3 只固定股票 | 1.25 秒 | 1.21 秒 | -2.9% |
| 参数合并：2 日日包 F85 分组 | 3.63 秒 | 1.84 秒 | -49.3% |
| 发布校验：2 日日包 | 0.388 秒 | 0.387 秒 | -0.2% |

参数合并的收益较稳定，样本耗时约减半。cost、精确匹配和发布校验未证明稳定显著提速；减少数组复制或完整读取次数，不能直接换算成 601 日的总耗时收益。压力日里 001391 占约 68% 的候选对，单股票计算约 18 秒，说明 cost 仍受单股票长尾限制。

cost 支持数组的 float64 位模式、候选数、有效样本数及科学审计全部一致。精确匹配的身份哈希、路径支持数组和科学审计一致。F85 分组参数及质量统计的规范化哈希一致。匹配验收固定使用 R19 的 λ40，配合正式运行新 episode/search 门限及逐股票内核参数；尚未覆盖 601 日重估后的新 λ40 和完整匹配阶段耗时。

Linux 相关检查 174 项通过；最终受影响检查 23 项通过。Windows cost、结构定参相关检查 76 项通过，最终 cost 检查 10 项、续跑及发布检查 13 项通过。两轮真实数据 guard 均正常退出，100G 内存上限、1600% CPU 配额，无 OOM、CPU 节流或看门狗触发；整体峰值内存约 3.9 GiB。这些资源数据属于本次性能样本。

原不可变结果根目录：`/home/wangly/hdd-store/outputs/sirui/published/structural-calibration-grouped-v1/full-601d-20261010T1330Z/calibration`。暂停时最后已发布 cost 日期为 2025-03-07；已发布 283 日，尚余 318 日。原运行根目录保留暂停与续跑身份记录。

续跑根目录：`/home/wangly/hdd-store/outputs/sirui/published/structural-calibration-grouped-v1/full-601d-remaining-20261011T0927Z`。启动器为 [run_open5m_structural_resume.sh](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/scripts/run_open5m_structural_resume.sh>)，执行身份在该目录的 `resume_identity.json`，运行日志为 `formal.log`。先验证已完成日包，再复用前序阶段与已发布 cost；不启动原始日观测采集，也不启动两日就绪试算。正式参数发布仍以完整日期、科学正确性和 guard 验收通过为条件。

北京时间 17:32 的启动核验确认 launcher 存活、guard 已运行且未冻结，内存上限为 100G、CPU 配额为 1600%。已有 64 个日期通过只读复用验证，没有新建日观测子任务。此时正式定参和参数发布尚未完成。

性能验收摘要：[acceptance_summary.json](<D:/MG/_GitLinked/Quant_Research-Trading/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-10/2026-10-11-f40-remaining-stage-optimization-evidence/acceptance_summary.json>)。完整科学样本与 guard 记录保留在服务器 `/home/wangly/hdd-store/outputs/sirui/published/structural-calibration-grouped-v1/remaining-stage-acceptance-20261011T0910Z`。

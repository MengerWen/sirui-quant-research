# 第3b批：计算容量准入与验收状态

本轮第14轮PLAN F6停在容量准入，未启动取数速度门或全期计算。新增因子值0列；四族九列均保持reviewed。米筐工作属于F2，仍按用户要求等待wenjie现有scope释放资源后推进，进度见本轮checks报告。本报告的容量结论不代表F2已经完成。

## 容量准入

独立检查账户wangly，服务器dataserver-2，代码`16d9c484af016fb410a79286135e58ea21c70f79`。本机两项容量边界测试通过后提交、推送，服务器核对GitHub main包含目标SHA，再在detached临时检出运行。常规main没有被本会话切换。

容量入口复用`run_factor_candidates_batch2.capacity_admission`与`prepare_szse344_model_inputs.capacity`，保留原有固定账户基数、退役抵扣和模型清单凭证，另加本批4GiB峰值：导入2.5GiB、最终列/统计512MiB、验收恢复余量1GiB。没有以较低账户摘要重置基数。

读取`outputs/sirui/storage-cleanup/2026-10-30-z3-retirement/`的原生分页清单时返回`StorageError: HTTP 0，TimeoutError`。完整容量凭证没有取得，剩余空间和最终峰值准入结论未知。按PLAN“运行前验收或容量准入不通过：不运行”，本轮停止依赖该项凭证的wangly导入和F6计算，不绕过原有清单，不循环重试，也不清理其他任务腾空间。F3依赖已签收ETF分钟线，当前没有导入数据，1条Doris预算仍未使用。

服务器原始北京时间13:17:07.777–13:17:38.290，函数墙钟30.512940秒、CPU 0.339106秒。服务器比本机约快79秒，约校正时段13:15:49–13:16:19；时长由同一原始时钟测量。guard限1核、8GiB、memory.high 6GiB、swap 0，检查是IO和凭证核验，未启动CPU重计算。guard CPU 1.505532秒、资源墙钟32.057403秒、平均0.046964有效核、内存峰值183386112字节、swap 0，退出1。退出后scope为inactive，无本会话业务进程存活。

|保留证据|身份|
|---|---|
|`/home/wangly/.local/state/sirui/fc-round14-batch3b-20261104-01a1a09c/capacity-result-r01.json`|SHA `33509434f64288734ef142595cfcb5fd2a13109d79d0f4ea9850164d5db274b7`|
|同控制根下`algobench/reports/guard/fc-round14-batch3b-capacity_20261104T051706Z_2ce5e669888a47e9a1462f0afec04bf6.json`|SHA `540f20d295376ef60ce0f3fbbafcabffff50185aee707b69aaa6854dafe1e6ff`|
|`checkout-cleanup-r02-prepared.json`、`checkout-cleanup-r02-complete.json`|删除前逐文件SHA、运行引用核验及删除后缺失/保留源复核|

预期正式输出位置为`/home/wangly/hdd-store/outputs/sirui/factor-candidates/batch3b/fc-batch3b-20261104-r01/`；本轮未在该处生成因子面板。容量检查自身不发Doris，不调用米筐，不计算候选因子。

## 九列验收状态

所有条目的正式计算状态为未启动，以下指标均未测量，不能将缺失率写成0或100%，也不能把“没有检查失败”写成验收通过。

|变体|状态|独立前缀复算|缺失率、未来信息检查、相关性|
|---|---|---:|---|
|VAR-ETF-PRESSURE-001-01|未计算，reviewed|0/10|未执行|
|VAR-ETF-PRESSURE-001-02|未计算，reviewed|0/10|未执行|
|VAR-ETF-PRESSURE-001-03|未计算，reviewed|0/10|未执行|
|VAR-ETF-LEAD-001-01|未计算，reviewed|0/10|未执行|
|VAR-ETF-LEAD-001-02|未计算，reviewed|0/10|未执行|
|VAR-ETF-LEAD-001-03|未计算，reviewed|0/10|未执行|
|VAR-EVENT-AGE-001-01|未计算，reviewed|0/10|未执行|
|VAR-EVENT-CONGESTION-001-01|未计算，reviewed|0/10|未执行|
|VAR-EVENT-CONGESTION-001-02|未计算，reviewed|0/10|未执行|

取数、计算下限、串行开销、长尾、验证、发布、收尾及全期外推均为null，未判断是否≤6小时；正式全期实际耗时为null。逐列逐年、逐市场缺失率、09:35以后成交/09:36以后分钟线/截止后公告/未来日期变动测试均未运行。批内以及与第2批、第3a批已签收列的|r|>0.95配对未测量；market每日同值未验收，`measured_max_abs_corr`未填。没有输出全NaN占位列。

## 登记与可复用结果

九列登记版本为`2a1c79861b0450d50f78ef4b738a5b01f96e62f4`；预注册和计算PLAN提交`8d5cb70c1cc6fccba533e50d40cbee2ab744b20d`。预注册9条definition与对应登记Git blob逐字一致，公共加载器回读通过；后续数据的SHA不预填。ETF数值函数已通过10项本机契约测试；分钟前缀入口2项测试通过，包括沪2023版2.4.2、4.1.3对应的基金14:59非零成交量情形。这些测试不替代真实F3或九列生产验收。

已签收池的元信息导出独立完成，代码`20d71b49971595fdc42c82b7330ada187cd38ca4`，输出同控制根`input-metadata.json`，367823字节，SHA `0626201218ede8af676cf008d92cbef27d42222a17ff3eb62e9c198d91e3f0ae`。正式池683日、3517578股票日，研究日764，公告代码并集5328，39个月末日历；未新增日线查询或米筐调用。函数墙钟11.620502秒，guard墙钟12.531801秒、CPU 10.784152秒、内存峰值1332723712字节。元信息导出不算本批因子计算。

本会话两份先后使用的wangly临时检出均在最后消费者退出、无未提交成果或独有提交、无进程引用后移除，删除后核对路径不存在且worktree注销。两次分别1754文件/40408467逻辑字节、2114文件/46780266逻辑字节，合计87188733字节；没有测量实际分配块变化，不将Git公共对象库计作已释放。元信息、容量错误及guard唯一证据在检出之外保留，供本轮审核。F2后续资源等待与其他本机暂存收尾另在checks报告记实际结果。

当前全目录校验通过：72维度、64族。状态数：computed 22、idea 2、in_model 8、parked 1、rejected 1、reviewed 30。本会话没有把未计算族提升为computed。

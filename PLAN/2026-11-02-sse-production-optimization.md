# 沪市生产回收与重股调度优化执行计划

**目标：** 补齐已确认的回收阈值及重股调度遗漏，在冻结参数和340列逐位一致的前提下测量完整端到端收益，保存后续会话续算所需的版本、签收与恢复证据。

**实现方式：** 回收使用既有 `reclaim_worker_memory`，在股票临时对象退出作用域后按配置阈值执行，并记录包含回收的完整股票计时。沪市评分接入深市 `DailyScheduler` 的现有堆回填和大任务准入，保持原 `SharedCompute`、`ResourceLedger`、公共配对分片及规范日签收。主目录main实施，不建立功能分支；用户已授权必要时暂停原生产，本次只做有界验收，不启动剩余全期计算。

**环境：** Python、NumPy、pandas、Arrow、Numba，16核、100GiB guard、80GiB共享账本，原共享SQL配置和交易冻结保持实际现场状态。

## 函数级复用评核

| 现有入口 | 复用决定 | 合同和验证 |
| --- | --- | --- |
| `formal_worker_memory.reclaim_worker_memory`、`FormalPanelConsumer.__call__` | 复用阈值、作用域外回收和逐股生命周期计量；不另写GC或allocator实现 | 原回收边界、RSS未知处理、数值存活检查；补沪市阈值及异常路径回归 |
| `DailyScheduler._consume_code_stream/fill_pending` | 直接复用深市完整调度；为逐股phase和实测尾部字节提供小型输入适配接口 | 同一原始DataFrame、股票键和行数；验证重股等待时普通股票先完成、字节不超限、取消与异常释放 |
| `SharedCompute.dispatch_class_available`、`ResourceLedger` | 复用父派发前重股许可；等待重股不占worker和股票预约 | 解析4核与全部股内分片共用16核；尾部预测大于共享预算时继续拒绝 |
| `PairShardExecution`、`heavy_production_slot` | 使用深市现有重股串行借核，不改匹配、归约或候选覆盖 | 并行结果逐位比较，记录实际申请/获准分片及等待 |
| `CanonicalFactorPipeline`、`ReceiptStore`、`publish_source/merge_factor_sources` | 保持两日在途、规范签收、四来源和完整发布回读 | 股票覆盖、340列、NaN及IEEE位、四类审计、候选、D9和特殊正gap |
| 现有沪市benchmark的 `exact_values`、`source_panel_frame`、生产收据 | 复用正式结果读取和逐位比较，不新建评分参考算法 | 基线与候选独立输出，实际L2及建钟两遍、发布/回读和工作池收尾均计时 |

## 执行步骤

1. 核对原生产实际版本、进度、共享资源和参数身份；协调原会话保存暂停凭证并停止自有scope/helper/timer，不动其他任务。
2. 写能够捕获阈值漏传及回收前对象仍存活的回归；修复、运行定向Windows测试后单独提交推送。
3. 核对深市调度调用和测试，接入同一调度器及大任务许可；保持沪市尾部准入，增加普通股回填、异常和资源释放回归。通过检查后单独提交推送。
4. 在wenjie原运行版本下对三个明确日期生成独立基线；确认无运行引用后同步已发布候选版本，以相同日期、参数、共享SQL、线程和容量预算运行候选。候选更改资源策略时记录差异，不能把原配置中的未生效字段称为已启用。
5. 完整比较原生面板与诊断，保留输入、运行、科学及数值身份；测量业务/guard墙钟、CPU、实际核数、吞吐、峰值、分片准入和回收成本。没有稳定收益时继续做能改变决定的最小诊断，不以局部计时宣布通过。
6. 验证新版本对旧签收的接续方法及必要缓存身份；不修改原签收对象。保存已完成与剩余精确清单、A/B分区、参数/断点和恢复命令供新会话验收后启动。

## 样本与预算

首选日期为2024-02-22、2024-10-29、2026-03-12，分别覆盖既有低负载、冻结P75及本次确认分片不足的日期；最多三日基线加三日候选。已有科学验收沿用，仅补本次工程变动的检查；不重跑全历史、极端四小时基准或进程数矩阵。若准备/检查超过一小时或重复测量不能改变取舍，先缩为最小等价范围并登记原因。

本地任务根 `D:/MG/_TaskRuntime/sirui/sse-optimization-01a19b08/`，预算256MiB，消费者为定向测试、差分和本轮验收；测试载荷通过后按清单普通删除，保留小型日志及收据，2026-11-09复查。正式报告和小型证据放在 `reports/2026-11/2026-11-02-sse-production-optimization*`，以GitHub已推送源码和证据为唯一规范来源。

服务器控制根 `/home/wenjie/.local/state/sirui/sse-optimization-20261102-01a19b08`，上限600MiB；热根 `/tmp/wenjie-sse-optimization-20261102-01a19b08`，上限8GiB；持久根 `/home/wenjie/hdd-store/outputs/sirui/sse-optimization-20261102-01a19b08`，本轮输出上限2GiB。已有正式成果、参数和BBO/F40断点留在原位置，原始三表不落盘。启动前读账户和系统盘配额，计入其他活动任务待写量；逐日验收后释放无消费者热副本，最终保留量及遗留项写入报告。

本次参考：shuorenhua、Code、writing-plans、brainstorming、diagnosing-bugs、session-logs。

## 阶段验收

回收阈值与股票对象作用域检查已在Windows通过36项定向回归，包含原生产入口测试；正常返回时临时数组已释放，异常路径恢复GC状态，配置阈值1536MiB进入既有回收函数。运行记录为本地任务根 `reclaim-green-r02.log` 及同名JSON；实际业务逐位和端到端收益留待服务器对照，不以本地检查代替。

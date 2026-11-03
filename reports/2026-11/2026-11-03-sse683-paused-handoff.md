# 沪市340列生产暂停交接

**状态：按用户要求暂停，等待新会话明确接续。** 本会话不再计算或监控。原601日已经完整验收；2026-07-01至2026-10-30的新增82日尚未准备输入，也未开始描述符、资格批次或正式生产。目标仍为683日、340列，参数保持冻结。

当前会话为`01a19b6a-1740-7280-b882-62c2817f331f`，原参考会话为`01a19b08-f8dd-7240-955e-0d6ec702b147`。如使用会话内容，新会话须通过正式`read_thread`读取。操作前先读仓库`AGENT.md`及其引用的计算、存储、环境和本地产物规约；实施与函数级复用决定见`PLAN/2026-11-02-sse683-factor-production.md`。

## 已停止及保存的状态

已SIGKILL当前历史复核scope的全部进程，停止其scope及交易冻结/解冻的两个timer、两个service，再结束对应guard监督进程。服务器针对本任务新旧控制根、热根、持久根的进程引用检查通过，相关活动unit为零；本地没有本任务的活动消费者。没有创建定时监控。

服务器原任务和新增任务的`continuation.json`、`campaign-progress.json`均已写入`status=paused_by_user`、`do_not_resume=true`，并移除下一次人工检查时间。新会话获得接续授权后再变更所有权和恢复状态，保留本次暂停凭证，不直接重跑已经启动过的请求。

新增控制根的`PAUSED_HANDOFF.json`原字节SHA256为`727c65ebb03662cfd08abdaf17158f1f6baf810b9c8cd2769b615165333d2c79`。本地证据位于本报告同月的`2026-11-03-sse683-factor-production-evidence/`：

- `paused-handoff.json`：服务器暂停状态、真实退出、签收日期、Linux检查及后续阶段。
- `pause-stop.json`：被停止的scope、PID、计时器与监督进程；原字节SHA256为`4ca45c063a4300405c19c2cbaa8b78a2c565c5a8994177d4ad232d5ffa34b15f`。
- `linux-unit-r02.json`：当前修复版本154项Linux检查正常退出的完整命令及环境。
- `historical-count-review.json`：前一历史批次的实际kernel/F40计数交叉核对。
- `source-sync-r02.json`：服务器无运行引用后的精确版本同步记录。
- `local-retention-at-pause.json`：本地保留量、消费者和临时检出。

## 原601日已完成

2024-01-02至2026-06-30共601日、1370521个股票日、340列，缺口为零。A为564日、1285699个股票日；B为37日、84822个股票日。完整回读四来源及合并面板、逐股浮点位和NaN、冻结候选数、订单科学审计、D9月度汇总和特殊通道正gap门通过。

保留源为`/home/wenjie/hdd-store/outputs/sirui/sse-factor-production-20261101-01a192e5`。最终凭证为该根下`final-acceptance.json`，原字节SHA256为`a41adac49a6b9e8678dd97dea0047fcfdfdefec9a07ba738eebb5eb00c400cd6`。接续及最终回读版本为`a70ccd0e6d475a487e6b62e0424a9ac09629a334`；历史日保留各自真实执行版本。完整报告为`2026-11-03-sse601-factor-production.md`，证据和报告已提交并推送，不能因新增期尚未完成而重算原601日。

## 当前代码与历史复核断点

wenjie服务器运行仓库为`/home/wenjie/src/sirui-quant-research`，分支main，暂停时干净，精确版本为`fc16917b2995176ca14b0b40da9df33f82cb23cd`。它已在GitHub main；实际解释器为`/tmp/wenjie-sirui-server-environment/ca84a8498b019bf0/venv/bin/python`，Python3.14.4、pandas2.3.3、numpy2.4.6、Arrow25.0.0，详见运行环境记录。接续时回读核对实际环境，不按本地Windows环境推断。

读取入口分别负责初始化专用暂存目录；描述符验收按生产预检读取正式`.json.gz`或有界验证`.json`诊断。这两项修复分别在`a5683738`、`fc16917b`，不改变评分入口、数学源码和冻结参数。Windows29项相关检查通过，修复版本Linux154项检查通过。

第一轮历史批次位于新增根的`qualification/`，执行版本`bb6794c06ac0983892de380fa8055c0d81a1114f`。三个完整日的6836个股票日、340列及科学字段与原29f2edf9基准逐位一致；描述符的kernel候选数、F40候选数、正边数及最大侧边数也已用实际评分证据核对一致。检查入口的读取问题修复后，第二轮从独立新根重新执行完整流程。

暂停发生在`qualification-r02/`的全新历史生产过程中。其规范三日为`2024-02-22`、`2024-10-29`、`2026-03-12`；前两日已签收，第三日因用户暂停而中止。`historical-run-r01.exit.json`真实退出码为`[-9]`，没有该轮成功的全流程验收。不能把这一轮或两个已签收历史复核日计入新增82日，也不能将人为停止称为科学或内存失败。所有未完成派生物和日志保留。

新会话建议使用`qualification-r03/`等独立路径，绑定实际已发布执行版本，重新完成三日全新生产、逐位比较、描述符生成和描述符验收。可以参考`qualification-r02/*.request.json`中的完整guard和业务命令，但须更换所有控制、热、输出和启动/退出路径，不复用已启动请求。三个日期合计6836股票日；用于正式生产的兼容凭证应来自正常退出的完整对照。

旧基准保留源为`/home/wenjie/hdd-store/outputs/sirui/sse-optimization-20261102-01a19b08/baseline`，其guard指针为`/home/wenjie/.local/state/sirui/sse-optimization-20261102-01a19b08/baseline-run-guard.json`。比较入口为`compare_sse_production_runs.py`，描述符入口为`inspect_sse_factor_admission.py inspect`，计数验收入口为`verify_sse_admission_descriptors.py`。

## 根目录与后续顺序

| 用途 | 绝对路径 |
| --- | --- |
| 原控制根 | `/home/wenjie/.local/state/sirui/sse-factor-production-20261101-01a192e5` |
| 原热根 | `/tmp/wenjie-sse-factor-production-20261101-01a192e5` |
| 新控制根 | `/home/wenjie/.local/state/sirui/sse-incremental-production-20261103-01a19b6a` |
| 新热根 | `/tmp/wenjie-sse-incremental-production-20261103-01a19b6a` |
| 新持久根 | `/home/wenjie/hdd-store/outputs/sirui/sse-incremental-production-20261103-01a19b6a` |

1. 完成当前版本的历史资格验收，确认340列、NaN、科学字段、时钟来源和全部候选计数一致，guard正常退出。已有154项Linux检查可按代码差异复用，不用重建相同锁文件的环境。
2. 使用`verify_sse_factor_bank.py`将原A/B规范化验收，分别发布到新持久根`acceptances/original-A.json`和`original-B.json`。A预检在原控制根`A-optimized-r09/preflight.json`；最后guard和退出记录通过`resume-20261102-01a19b6a/A-r09-handoff.json`的末个请求定位。B预检在`B-r09/B/preflight.json`；最后guard及控制器退出记录通过`B-r09/progress.json`的末个stage定位。`--guard-manifest`传指针文件中记录的原生路径；验收脚本的当前版本与原生产预检中的真实执行版本分别保留。
3. 运行`prepare_sse_incremental_inputs.py`。`--campaign-output`为新持久根，`--output`为其`inputs`；`--parent-output`为原持久根，`--parent-preflight`为原`A-optimized-r09/preflight.json`，`--parent-acceptance`为原`final-acceptance.json`，传入上述原字节SHA。起止日期为2026-07-01、2026-10-30，精确82日。该阶段尚未启动，也没有封存新容量基数或`INPUTS_COMPLETE.json`。
4. 使用`run_sse_incremental_factor_campaign.py describe`完整生成82日实际输入描述，再审查全期股票日、尾部、F40最大图、内存和工期。`--incremental-inputs`为新`inputs/INPUTS_COMPLETE.json`；`--parent-tail-inventory`为原`tail-inventory.json`，原字节SHA须现场读取；`--native-build`复用原热根`native-bbo/BUILD.json`并核对库哈希；`--execution-compatibility`使用完整历史资格批次的兼容凭证。新controller的control/hot/output保持独立完整任务根，银行位于output/A。
5. 审核全期准入后运行`qualify`，覆盖首日、最大实际工作量日期及可行Main/STAR新股，最多4日。检查真实同输入reference/matrix逐位对照、资源及完整签收，再运行`run`。描述符进程最多4日，正式生产进程最多2日；规范日历始终为全部82日。控制器复用单股准备、完整BBO/F40路径和已有签收，不重新定参。
6. 完成82日月度科学审计重封存、全银行验收，使用`build_factor_result_collection.py`和公共集合能力合并原A564+B37+新增A82，验证精确683日并实际读取2026-10-30。集合引用原生面板，不复制原601日。完成后保存报告、提交和推送，再处理到期临时载荷。

冻结参数SHA256为`36a3f59383eaabe00e088cc4eca9d50b7bc30ca1c1cbe1a29ff34d873b1dffb9`，原phase catalog SHA256为`cb1509ca339ae6a7d72f6d8ba4437b9309936df4d0e4b80bb038dfa1e3f3f908`。新增股票仅补充冻结规则下的元数据；不得用原601日尾部标签替代新增期实际候选规模。

## 资源、恢复与产物

计算仍使用wenjie的16核、100GiB、swap0、共享SQL并发3及既有交易窗口冻结；不增加SQL配额。长任务逐项执行正式运行前验收，失败后保留首因，不自动循环重试。用户要求稳定后每半小时人工检查，不设定时监控；交易窗口冻结和guard失活保护沿用公司规约。

原固定账户基数为350198229072字节，保留60GB原成果包络、110GB其他任务预留、8589934592字节迁移峰值及64GB故障预留。最后原生产盘点为34023对象、25101522276字节，保守峰值609094357606字节；这不是接续时实时容量。新增期另有12GB成果、256MiB输入和1GiB控制/迁移预算，输入准备会重新盘点并继承原`K-C`恢复材料，不能按较低账户摘要重置基数。原生盘点保持100对象页、120秒超时及三次瞬时故障重试，不放大到1000对象页。

服务器本任务热根、已签收结果、输入来源、当前未完成复核派生物、请求、原始日志和退出记录全部保留，没有在暂停时删除。原始L2三表不落盘。原低频SIGSEGV根因仍未闭合；原A/B的有界进程已完整通过，不能据此称原生库根因已修复。

本地任务根为`D:/MG/_TaskRuntime/sirui/sse683-production-01a19b6a/`，保留1872个普通文件、37113570逻辑字节，低于256MiB预算；本次暂停释放量为0。本任务detached检出`text-fix-runtime/`仍在a70ccd0e，连同测试载荷、成功/失败日志及释放清单保留给新会话，复查日期2026-11-09。其他任务worktree不属于本任务清理范围。

本地主仓库已被其他会话推进，且存在其他任务未提交修改；保持原状，不夹带进本次提交，不覆盖、不清理。服务器运行版本仍固定为fc16917b。接续前分别核对本地、GitHub、服务器和实际运行状态；不要在有运行引用时同步代码。

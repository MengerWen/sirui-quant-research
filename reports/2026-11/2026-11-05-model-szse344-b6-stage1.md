# SZSE344 B6 第一段正式运行

执行依据为 `PLAN/2026-11-05-model-szse344-b6.md`（`0103fc25`）及设计决定 D15、D17。本次用户明确批准 W4，仅限第一段；原库4项全部通过才进入W4。速度门只外推第一段加1小时预留，超过12小时停止；第一段结束后报告实测成本、D15名额、S5方法结果和排名及保护A。第二段、10分钟补算、选优、重训和模型test不在范围内。

用户随后明确：“你不用管这个，这个是claude方的任务。你就继续你需要干的活就行了”。总控协调由Claude方处理，本会话按当前现场核对继续，不恢复或改动已归档总控会话。首次只读现场无计算任务；wangly主检出为干净main `5e70c71fac34070ba66c35965b4cc8382a32318c`，同步前仍需完整引用核对。

## 复用与本轮产物登记

沿用W1–W3的[函数级评核和54单元等价证据](2026-11-05-model-szse344-b6-preparation.md)。原库补验直接执行已提交的 `test_native_scheduler_equivalence_with_synthetic_inputs` 及3项 `test_native_b6_r0_reference_and_d8_share_model_predictions_and_selection`，不用新库或重编译。单次guard独占16核、100GiB、swap 0，总上限1800秒；验证只用有界合成样本，不读取test或新增服务器成本训练。

本机任务根 `D:/MG/_TaskRuntime/sirui/szse344-b6-stage1-20261105-01a1a9ba/`，预算256MiB，消费者为本轮测试、发布及报告。服务器控制根 `/home/wangly/.local/state/sirui/szse344-b6-stage1-20261105-01a1a9ba/`，预算128MiB；热根 `/tmp/wangly-szse344-b6-stage1-20261105-01a1a9ba/`，预算8GiB；正式结果根 `/home/wangly/hdd-store/outputs/sirui/szse344-b6-stage1-20261105-01a1a9ba/`。原库补验热载荷上限256MiB，S3新增0；第一段持久累计量、汇总和最小恢复材料暂按3GiB载荷、256MiB控制日志、1GiB未计重试余量核对，写入前以当前配额、账户摘要、其他任务待写和实际源对象重新准入。

Development不保存逐轮完整预测。正式累计量和签收摘要供S5、D15、D8复核；模型与临时预测在对应阶段验收、签收回读及恢复义务结束后释放。原始标签和特征保留原有义务。证据保留在本报告日期目录及正式S3根，合成测试载荷和重复控制副本在验收后按明确清单释放。复查日期2026-11-12。配置及本会话运行记录已核对为`gpt-6.1-sol / xhigh`。

## 当前状态

待同步wangly、执行4项原库补验；尚未发布v2、未启动第一段。

# 第4轮因子候选整合说明

审核依据：`e7c51cc4f36aa6c75defd6b915d75e0d5c62ce24`（本轮PLAN与第3轮审核意见合并提交）。README及用户确认的审核意见未修改。

## A：变体核对与停止位置

A1完成。A2已逐项写入参数、历史窗口、对数变换和删除原因；全部66个原ID保留，17个带`dropped_reason`，49个未删除。逐族核对如下：

| 族 | 原登记 | 审核表要求 | 按逐项规则未删除 | 结论 |
| --- | ---: | ---: | ---: | --- |
| FAM-ACTIVITY-CAPACITY-001 | 7 | 5 | 5 | 一致 |
| FAM-ACTIVITY-ATTENTION-001 | 4 | 4 | 4 | 一致 |
| FAM-ACTIVITY-GRAIN-001 | 6 | 6 | 6 | 一致 |
| FAM-PREV-PATH-001 | 7 | 6 | 6 | 一致 |
| FAM-PREV-LIMIT-001 | 3 | 2 | 2 | 一致 |
| FAM-GAP-STATE-001 | 3 | 3 | 3 | 一致 |
| FAM-MARKET-GAP-001 | 4 | 3 | 3 | 一致 |
| FAM-VOL-STATE-001 | 5 | 4 | 4 | 一致 |
| FAM-EXEC-CROSSDAY-001 | 7 | 4 | 4 | 一致 |
| FAM-CROWD-WITHDRAWAL-001 | 3 | 3 | 2 | 不一致 |
| FAM-CROWD-COMMONFLOW-001 | 9 | 6 | 6 | 一致 |
| FAM-CROWD-SYNC-001 | 6 | 2 | 2 | 一致 |
| FAM-INDUSTRY-ALGOFLOW-001 | 2 | 2 | 2 | 一致 |
| 合计 | 66 | 50 | 49 | 不一致 |

`market`层实际13个，审核表要求14个。差异只在FAM-CROWD-WITHDRAWAL-001：审核第2.1节第4条及第2.2节P15要求不登记逐日变化，删除原-03后只剩-01、-02；同节末尾表却仍要求3个。未新增变体，也未保留应删除的-03来凑数。需用户明确此处规则或数量；本轮不修改已定审核意见。

按PLAN停止在A第2步。A3–A7的主定义修改、MKTOPEN-REGIME合并、派生元数据补齐和状态推进未执行；B独立继续。没有主定义前后差异可列，现有各族`logic`与审核依据commit相同。FAM-BASIS-IM-001的第3轮pass尚未写入；后续应使用上述完整审核SHA。

族目录仍为44个：22个`reviewed`、14个`idea`、8个参照族`in_model`。仍为`idea`的族：

| 族 | 当前未完成内容 |
| --- | --- |
| FAM-AUCTION-WITHDRAWAL-001 | 完整事件回放状态缺history_from；A2数量门未过，未推进状态 |
| FAM-BASIS-IM-001 | 基差换月规则及第3轮审核记录待A3/A6写入；A2数量门未过，未推进状态 |
| FAM-BASIS-LEAD-002 | RQData 指数与股指期货 1m缺frequency,history_from,coverage,point_in_time；RQData 期货合约属性缺frequency,history_from,coverage,point_in_time；A2数量门未过，未推进状态 |
| FAM-ETF-ARB-002 | 公司/RQData ETF IOPV缺frequency,history_from,coverage,point_in_time；公司 ETF 成分缺frequency,history_from,coverage,point_in_time；A2数量门未过，未推进状态 |
| FAM-ETF-PRESSURE-001 | 公司 ETF 成分缺frequency,history_from,coverage,point_in_time；A2数量门未过，未推进状态 |
| FAM-EVENT-AGE-001 | RQData get_announcement 与PIT财务缺history_from；公告首次公开/首次到达核验层（目前缺少已验收历史）缺history_from；公司交易日历与停复牌参考缺history_from；RQData PIT 财务缺frequency,history_from,coverage,point_in_time；RQData get_announcement 元信息缺frequency,history_from,coverage,point_in_time；公司交易日历与停复牌参考数据缺frequency,history_from,coverage,point_in_time；RQData get_announcement 的分钟级首次公开时间字段缺frequency,history_from,coverage,point_in_time；A2数量门未过，未推进状态 |
| FAM-EVENT-CONGESTION-001 | RQData get_announcement / PIT财务缺history_from；首次公开/首次到达和完整性核验层（目前待补）缺history_from；RQData get_announcement 的分钟级首次公开时间字段缺frequency,history_from,coverage,point_in_time；A2数量门未过，未推进状态 |
| FAM-EXEC-CROSSDAY-001 | 公司历史 L2 与现有算法结果缺frequency,history_from,coverage,point_in_time；A2数量门未过，未推进状态 |
| FAM-GAP-REJECTION-001 | RQData 指数 1m 与历史行业映射缺frequency,history_from,coverage,point_in_time；A2数量门未过，未推进状态 |
| FAM-INDUSTRY-ALGOFLOW-001 | 公司/RQData 历史行业映射缺frequency,history_from,coverage,point_in_time；公司全市场 L2 与现有算法输出缺frequency,history_from,coverage,point_in_time；A2数量门未过，未推进状态 |
| FAM-MKTOPEN-REGIME-001 | RQData 指数 1m缺frequency,history_from,coverage,point_in_time；公司股票 L2 或 RQData 股票 1m缺frequency,history_from,coverage,point_in_time；A2数量门未过，未推进状态 |
| FAM-RESPONSE-SLOPE-001 | RQData 指数 1m 与行业映射缺frequency,history_from,coverage,point_in_time；A2数量门未过，未推进状态 |
| FAM-VOL-STATE-001 | 公司股票参考数据缺frequency,history_from,coverage,point_in_time；A2数量门未过，未推进状态 |
| FAM-XDAY-RETENTION-002 | 历史现有算法因子结果缺frequency,history_from,coverage,point_in_time；A2数量门未过，未推进状态 |

## A的验证与复用

直接复用`scripts/validate_factor_candidates.py::load_catalog`及CandidateLoader：核对ID、枚举、数据元数据和审核记录；`render_factor_candidates.py --check`确认总览与现有族状态一致。A2没有改变族数或状态，现有总览无需内容修改。临时编辑脚本仅处理13族的`variants`，不新增校验器或正式引擎实现。逐族计数另按审核表核对，不把YAML格式通过当成数量门通过。

Windows测试由`scripts/run_windows_pytest.py`隔离运行，208项通过（9.68秒测试时间，11.578秒入口墙钟）。首次测试因共享默认临时目录拒绝访问而在fixture setup失败；改用本任务独立`--basetemp`后通过，未修改共享目录或权限。原测试没有需要调整的44族断言。

## B：开算前核对

已完成30个股票日竞价、300只股票三个财报季单日公告和两张快照表结构核对，见[单日核对](2026-10-31-round4-checks.md)及同名JSON。竞价末帧17/30不等于最终价，三个快照输入保持to_check；公告下一日09:35前入库比例99.11%/100%/98.99%；本轮Doris路径缺已确认IOPV，限定路径记unavailable，建议ETF-ARB转parked，状态待用户决定。

## C：预注册和计算PLAN

[计算PLAN草稿](../../../PLAN/2026-10-31-factor-candidates-batch1-compute.md)已写入函数级复用、日期/热身期、缺口、资源与三类存储预算、验收和恢复要求。27个函数的定位与源码SHA及两份存量manifest原SHA见[复用凭证](2026-10-31-round4-compute-reuse.json)。A2数量门阻塞50变体定稿，预注册文件未生成、族preregistration链接未写入，未运行计算。待定：WITHDRAWAL数量规则、账户/时段、两市实际签收截止、行业/参考/指数是否补取、实测耗时/内存/容量余量及Claude审核和用户运行授权。

## 本地产物

任务工作目录：`D:/MG/_TaskRuntime/sirui/factor-candidates-round4-20261031/`，独立于其他会话；预算20 MiB、少于2,000个文件，仅用于本轮编辑、查询凭证和指定测试。正式保留源为GitHub main中的本报告、检查Markdown/JSON及计算PLAN；验收后释放可重建pytest目录和重复临时载荷，必要凭证供下一轮审核读取，复查日期2026-11-07。没有创建worktree、下载全历史或写服务器业务文件。收尾已普通删除本任务临时目录及外部准备回执，共435文件、1,464,547逻辑字节，412个目录（含任务根）；未新增归档，已核对路径缺失，临时遗留0。物理分配变化未独立计量，不把逻辑字节写成卷实际释放量。保留源为本报告/JSON、checks Markdown/JSON、compute-reuse JSON及计算PLAN；查询控制器源码保存在checks JSON，测试两轮执行回执和日志身份在integration JSON。服务器未同步，因子计算未启动。

## 受阻事项

1. A2：WITHDRAWAL的P15删除规则与族计数表冲突，49/13与50/14不符；A后续步骤及C预注册依赖此决定。
2. 计算PLAN中的账户、缺失输入新取数和完整运行授权由用户决定；本任务不启动计算。

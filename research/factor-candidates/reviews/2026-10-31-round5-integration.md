# 第5轮因子候选整合说明

依据：第3轮审核 `e7c51cc4f36aa6c75defd6b915d75e0d5c62ce24`；第4轮审核与运行范围 `8885b1986a0235dd56831899edb2a76b6ebd6076`。README 与审核意见中的用户决定保持不变。

## 本地产物与复用

任务目录 `D:/MG/_TaskRuntime/sirui/factor-candidates-round5-20261031/`，供本轮编辑、指定测试和单日核对使用，预算20 MiB、2,000个文件。正式保留源是本报告及同名JSON、round5-checks Markdown/JSON、预注册与计算PLAN，在GitHub main保存。阶段验收后删除可重建测试载荷和重复临时脚本；复查日2026-11-07。未创建本地worktree，不保留服务器原始L2行。

直接复用 `validate_factor_candidates.py::CandidateLoader/load_catalog` 的ID、枚举、数据元数据及审核检查，和 `render_factor_candidates.py::render_overview` 的确定性总览。既有 `test_factor_candidates.py` 覆盖各状态、缺项、枚举、重复ID、参照列和真实目录；本轮只改目录数据，无须另写同类校验器。逐族计数另按审核表核对。服务器核对的函数级复用评核随C部分凭证保存。

## A：定稿

族目录43个：34个`reviewed`、1个`parked`（ETF-ARB）、8个参照族`in_model`，无`idea`。66个原变体ID全部保留，17个标记删除，49个有效，其中13个market层。逐族核对全部一致：

| 族 | 有效变体 |
| --- | ---: |
| FAM-ACTIVITY-ATTENTION-001 | 4 |
| FAM-ACTIVITY-CAPACITY-001 | 5 |
| FAM-ACTIVITY-GRAIN-001 | 6 |
| FAM-CROWD-COMMONFLOW-001 | 6 |
| FAM-CROWD-SYNC-001 | 2 |
| FAM-CROWD-WITHDRAWAL-001 | 2 |
| FAM-EXEC-CROSSDAY-001 | 4 |
| FAM-GAP-STATE-001 | 3 |
| FAM-INDUSTRY-ALGOFLOW-001 | 2 |
| FAM-MARKET-GAP-001 | 3 |
| FAM-PREV-LIMIT-001 | 2 |
| FAM-PREV-PATH-001 | 6 |
| FAM-VOL-STATE-001 | 4 |

MKTOPEN-REGIME完整并入MARKET-GAP，Q3/Q4取并集，报告b六段文字及来源保留，原族文件已移除；共同收益引用MARKET-ABSORB，不新增列。主定义原文与修改后文本按PLAN要求保存在同名JSON的`main_definition_audit`，族文件中主定义为`logic.observation`，不新增README字段。

竞价3673帧只签收撮合前字段格式；末帧与最终价30例中17例不同，保留为最后几秒新委托的研究线索，不新建族。IM距到期不足5交易日换下一合约；三个ETF族用M−2月末指数权重、当前跟踪映射和2024年前上市ETF，具体主要名单留第3批。公告用info_date交易日年龄、create_tm严格早于09:35，分钟级首发年龄不可得。

派生元数据区分计划范围、已有签收范围和待核字段：两市因子库合同2024-01-02至2026-06-30；米筐分钟全期PLAN从2024-01-02起；既有行业来源只证明176日深市，月末历史映射缺口另核。已有第2轮pass保留，IM新增第3轮pass使用`e7c51cc4`；本轮三个竞价族、两个公告族和ETF-ARB新增第4轮记录使用`8885b198`。

校验与总览检查通过，Windows隔离测试208项通过，入口墙钟10.375秒。仅把已有基差测试中“换月天数待定”的断言更新为审核确定的5交易日规则；族数测试无需改。运行前未发现其他pytest。模型配置及本会话turn_context均核对为gpt-6.1-sol/xhigh，无辅助模型调用。

## B：预注册与计算PLAN

预注册49条：1a 33、1b 16，market 13（1a 3、1b 10）；深沪输出名分别唯一，definition与族文件逐字相同，已用公共load_preregister_document回读。输入版本区分来源/规范合同与运行时必须补齐的实际载荷身份。

计算PLAN采用最新完整交易日截止、同规则逐日PIT池、D−1之前最近月末申万历史分类和沪深300指数日线open；3日首分钟对照失败只暂停-04。取数/计算/写出三阶段可重跑，不做速度门、多配置测速、恢复矩阵、每日S3发布或日收据。预计最终1 GB以内，实际容量和其他活动任务预算仍须运行前核对。

## C：两项小核对

[检查报告](2026-10-31-round5-checks.md)及同名JSON：两市6/6股票日日线笔数等于全天L2成交行数，含开收盘竞价；沪深300三日开盘3/3相等。GRAIN/CAPACITY笔数定义及预注册已同步，指数-04开算口径通过。公告样本发布日按第4轮原始记录核正；未修改用户决定。

## D：等待用户通知

12:14现场wangly深市生产仍活动，wenjie沪市H4极端样本scope保留16核/100GiB，尚无确实可共享预算。按用户要求到A–C收尾即停下；1a未运行，完整运行前验收未执行，未创建服务器临时检出或数值结果。资源证据与未验证项见检查JSON，不另占用其他任务资源。

## 收尾

A1 `8885b198`、A `a6877aad`、B `d2a0dafb`、C `fbb21c89`已提交推送，并核对均在GitHub main历史中。只暂存本任务路径，用git commit --明确路径提交；其他会话的提交和未保存文件保持各自归属。README及第4轮审核决定与A1版本一致。C使用服务器已发布13faca1e的公共源码，未同步活动运行检出；本任务没有运行D。

普通删除任务目录435个文件、324,919逻辑字节、412个目录（含根），无链接/只读/隐藏项、无活动Python引用，删除后路径缺失。未新增归档，临时遗留0；未独立测量卷物理分配变化，不将逻辑字节作为实际卷释放量。保留源为已推送的checks/integration Markdown/JSON、预注册、计算PLAN和族目录；查询编排源码可从checks JSON完整恢复，测试载荷由208项测试重建，普通成功临时字节无恢复义务。服务器未产生本任务临时检出、业务输出或原始L2缓存，无服务器清理项。

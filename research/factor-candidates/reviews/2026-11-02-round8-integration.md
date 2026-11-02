# 第8轮整合说明（2026-11-02）

依据第8轮PLAN和用户确认的第7轮审核，审核commit `6bbc82033fd0901a8e00ba7022b805ffa474e477`；README和冻结1a/1b/1c预注册不改，1c r01输出只读。

## A：族与变体

| 变体 | dropped_reason |
|---|---|
| VAR-REGIME-LISTINGAGE-001-02 | 1c 已计算；正式期缺失 95% 以上，与 01 全期相关 0.99998，不进模型（用户 2026-11-02） |
| VAR-REGIME-RULESET-001-04 | 退市整理状态没有可核实的按时点来源；退市整理期的涨跌幅由 06 按实际涨跌停价覆盖（用户 2026-11-02） |
| VAR-FLOAT-SUPPLY-001-06 | 自由流通股本的历史口径不能确认按当时可知；规模和流通比例由 01、04 覆盖（用户 2026-11-02） |
| VAR-FLOAT-SUPPLY-001-07 | 自由流通股本的历史口径不能确认按当时可知；规模和流通比例由 01、04 覆盖（用户 2026-11-02） |

FLOAT-SUPPLY、TICK-DISCRETENESS、REGIME-LISTINGAGE改为computed；链接既有冻结1c预注册，数值与预注册不重写。REGIME-RULESET保持reviewed，待B验收；REGIME-REOPEN保持reviewed，待C验收。4族均加round7/Claude/pass审核记录，引用审核commit。A阶段64族：computed 11、rejected 1、reviewed 41、parked 1、idea 2、in_model 8。

## B、C、D

按项执行并填入结果。B只重算RULESET-06；C先查Doris字段，必要时wenjie单连接取全天停牌，签收并经传输合同到wangly；D仅两个单日单证券的15:00–15:35逐笔成交查询。运行资源按账户合计，08:50–09:35不查询/计算/下载；各部分验收后停止，不算1c-2、不进模型。

## 本地产物

本任务目录 `D:/MG/_TaskRuntime/sirui/factor-candidates-round8-20261102-01a1901d`，预算64MiB、3000文件，测试与小核对回执供本轮验收，正式源在Git/S3；测试载荷验收后释放，回执保留到审核，2026-11-03复查。不处理第7轮留待审核的原件和r01输出。

## 受阻事项

逐项记录；不以未核输入生成占位值，不改已定用户决定。

## A校验

72维度/64族目录校验与总览生成通过；候选目录测试209项通过，Windows wrapper 9.484秒。启动前单独检查无pytest，保留隔离控制台和退出回执。

B部分已通过：[RULESET-06验收](2026-11-02-batch1c-ruleset06-acceptance.md)。上市第1–5交易日1,397个原未知改为无涨跌幅限制，其他3,927,105个逐值相同；RULESET族改为computed。5%描述统计见[核对报告](2026-11-02-round8-checks.md)。

D部分已完成：[盘后成交核对](2026-11-02-round8-checks.md)。两股票日均无15:05–15:30成交记录，数量差0；TPLUSONE只补有界样本说明，暂不补入、不改计算。

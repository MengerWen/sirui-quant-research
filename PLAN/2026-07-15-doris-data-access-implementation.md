# Superseded: Batched Doris Server Execution Plan

> **状态：已废止，不得继续执行。** 本文件曾要求默认 32 只 code batch、2 个查询 worker、
> 12 个计算 worker、RSS 背压和 batch-size benchmark；这些要求与服务器实测及当前实现冲突。

唯一有效的任务清单、验收口径和审批门禁位于：

- [`PLAN/服务器迁移与Doris数据访问重构总计划_2026-07-15.md`](../../PLAN/服务器迁移与Doris数据访问重构总计划_2026-07-15.md)
- [`PLAN/服务器Doris实测结果_2026-07-15.md`](../../PLAN/服务器Doris实测结果_2026-07-15.md)

后续不得从本草稿恢复任何固定 code 分批、日期范围 SQL、数据库背压或机器资源探测逻辑。

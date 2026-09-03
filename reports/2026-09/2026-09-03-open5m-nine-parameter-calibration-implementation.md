# Open5m 九参数定标实施记录

## 工作区基线

- 初始 HEAD：`b614e887b158bfc6fa777e90cc9b68e633d90940`
- 初始分支：`main`
- 远端：`origin https://github.com/MengerWen/sirui-quant-research.git`
- 初始未提交内容：`CONTEXT.md`、两份既有 PLAN、五份既有报告、`scripts/audit_open5m_consensus_dominance.py`、`因子/algobench/tests/test_audit_open5m_consensus_dominance.py`
- 处理原则：上述内容不属于本任务，不修改、不暂存、不提交。

## v2 合同

活动参数组固定为：

1. `f16_priority_scales`
2. `f31_bottleneck_threshold`
3. `f40_matching_gates`
4. `lambda40`
5. `lambda42`
6. `f85_depth_scale`
7. `lambda_RV`
8. `z12_depth_scales`
9. `p03_depletion_scale`

v2 不读取或生成 scorer 映射、族级映射、依赖矩阵、noisy-OR 参数和近似直方图。单日 benchmark 只生成 `benchmark_candidate`，不能作为正式全时期 bundle。

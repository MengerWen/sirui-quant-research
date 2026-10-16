# G1可见口径v4交付清单

2026-10-17，数据日2026-06-30。活跃G1为270列；356列总表另含沿用的80列G0及停用的6列。全部计算仅使用认证缓存，无新增Doris查询。

|工作项|状态|范围与证据|
|---|---|---|
|W1三值定义v2|完成|57成员及dm09/dm10共238分支；[270列定义与SHA](2026-10-16-sse-visible-g1-v2-definitions.csv)、[正文与v1保持不变核验](2026-10-17-sse-g1-overnight-evidence/definitions270-validation.json)|
|W2评分与归约|完成|57成员、63成员可见union、114基础投影、152活跃上层、dm09/dm10双方向4列；f91双方向停用|
|执行优化逐位对照|完成|13层v2与ef5ae7fe科学模块基准的评分、observable、订单轴、270列及计数相同；[最终逐位证明](2026-10-17-sse-g1-overnight-evidence/f63-audit-equivalence.json.gz)|
|270列联合冻结退化|通过|含dm09/dm10；[完整证明](2026-10-17-sse-g1-overnight-evidence/f63-audit-degen.json.gz)|
|50股合法限价/类型扰动|通过|270列、57成员及计数逐位一致；[验收摘要](2026-10-17-sse-g1-overnight-evidence/perturbation50-verified/complete.json.gz)|
|逐成员真值|通过|2887股，57成员加dm09/dm10共59项，矛盾0；条件、资格、正分和候选摘要单位分别登记|
|W3全市场v2定义差|完成|270列均比较取值或缺失状态；262列有有限值幅度，8列原值全缺失，幅度留空；[原始汇总](2026-10-17-sse-g1-overnight-evidence/v2-full/complete.json.gz)|
|v1同股对照|完成|仅认证50股；v1→v2混合纯成交参与与A二值/连续可成交性差异；[v1收据](2026-10-17-sse-g1-overnight-evidence/v1-sample50/complete.json.gz)|
|深度Z/R/A来源|完成|2887股，20列，八组合，终值与G0/G1收据逐位相同；[汇总](2026-10-17-sse-g1-overnight-evidence/attribution-depth/complete.json.gz)|
|G1 Z/R/A来源|完成|认证50股、270列，八组合；[完整汇总](2026-10-17-sse-g1-overnight-evidence/attribution-g1/complete.json.gz)|
|速度与资源|通过|16层4/8/16进程跑完，含最活跃三层；16核外推3210.23秒，全市场实测guard 882.59秒、峰值44.88GB；未启用退路|
|Linux默认路径|失败集合不变|116项通过，既有11项失败相同；[逐名比较](2026-10-17-sse-g1-overnight-evidence/delivery-linux-failure-comparison.json)|
|Windows默认路径|失败集合不变|既有13项失败相同；[逐名比较](2026-10-17-sse-g1-overnight-evidence/f63-context-windows-failure-comparison.json)|
|W4 v4表与有界面板|完成|[最终v4](2026-10-16-sse-factor-decisions-v4.csv)、16个有界分片、[交付摘要](2026-10-17-sse-g1-overnight-evidence/delivery-summary.json.gz)、[核验](2026-10-17-sse-g1-overnight-evidence/v4-delivery-validation.json)；未测幅度留空|

详细热点、优化前后耗时、计数口径、来源解释及版本状态见[验收报告](2026-10-17-sse-g1-overnight.md)。[三值决定](../../decisions/2026-10-16-sse-visible-three-valued-g1.md)及[可见口径决定](../../decisions/2026-10-16-sse-visible-order-factor-contract.md)保持沪市生产未启用。

8列原值全缺失：f94、f95、f129、f130的买卖双方向。它们的“已实现”不代表已有可测的原值幅度；不以0填补。缺失状态变化与有限值误差分别报告。深度来源和G1来源的幅度为有限配对上的有符号Shapley贡献，再按G0尺度汇总绝对值，分位数与受影响占比不能相加。

存储收尾通过，指定前缀约55.00 MiB/64 MiB，六个服务器合成暂存目录已清理，活动scope与遗留timer均为0。[存储凭据](2026-10-17-sse-g1-overnight-evidence/storage-closeout-final.json.gz)、[版本快照](2026-10-17-sse-g1-overnight-evidence/final-version-snapshot.json)。最终版本与五项状态见验收报告及交付消息。

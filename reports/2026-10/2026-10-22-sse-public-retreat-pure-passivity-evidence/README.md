# 验收证据入口

正式向量保存在 wenjie 的 `/home/wenjie/hdd-store/outputs/sirui/sse-public-retreat-pure-passivity-20261022/market/full.json.gz` 及其分片。本目录只包含派生统计、有界订单例子和执行凭证，不包含原始逐笔或完整订单评分数组。

深市全市场向量复用 r2，头文件 SHA-256 为 `620cbf9350f04c0aa59dc1f67e981ae55f18a82d8891ca72480fab458d06e05d`。本轮固定 2026-06-30、v6 回放和 R19 参数，排除 302132。

- `delivery/summary.json`：2,888 股覆盖、178 个版本化源列、174 个未影响列、30 股原生复核及运行次数。
- `delivery/source-comparisons.csv`：每个源列、px/act 两版的 r2 对深市、新定义对深市、新定义对 r2 三种比较。`bitwise_changed_share` 使用有限 float64 位模式，双方 NaN 等价。
- `delivery/member-before-after.csv`：经典响应和五组纯成交计入分量的逐项绝对差对照；买卖两列和全部股票日相加。
- `delivery/class3-attribution-required.csv` 与 `delivery/column-attribution.csv`：18 个触发项及其订单级解释。字段差别分组不等于唯一因果证明，`unattributed` 行独立保留。
- `delivery/directional-order-decomposition.csv.gz`：三股的具体列、方向、订单数及归一化贡献差。闭合检查见 `directional-order-closure.csv`；例子每组最多三条。
- `delivery/order-score-differences.csv.gz`：30 股有效源得分的补充证据。`pure-contributions.csv` 位于生命周期和观察期处理之后、最终count_base、方向与分母归约之前，订单数在聚合订单轴统计；f36 为完整分量。
- `delivery/union.json`：相同 30 股的新旧订单相关、族赢家变化，新定义 L/P/C/R 族内成员赢家变化，以及旧全市场基线。新全市场订单级 union 未验证；r2 逐订单热数组已退役，股票日向量和充分统计不能恢复所需交叉乘积。
- `delivery/pure-execution-branches.csv`：公开路径中纯成交过滤、改分、保留规则及四个经典调用入口的逐条位置审计。`source-audit.json` 和 `execution-source-equivalence.json` 给出禁改文件、原生分支与执行版本的核对。
- `delivery/historical-v3-columns.csv`、`historical-identity-check.csv`：显式历史 v3 的 540 个注册身份核对。
- `delivery/verification-receipt.json`：30 股、原 27 股的逐股检查，以及规范分片和检查点回读。
- `delivery/resources.json`、`engine-timings.csv`、`scope-resource-tail.csv`、`dispatch-order.json`：墙钟、CPU、内存峰值、尾段采样和调度次序。
- `delivery/guards/` 与 `guard-status.json`：所有 guard 原始清单、规范路径和日志。当前 103 项单测及 186 项回归通过；其他单测执行记录不重复计入通过数。正常退出的 guard 未触发清理时，`scope_empty_after_cleanup` 可为 null；当前 scope 是否仍存在另行检查。
- `delivery/cleanup-plan.json`、`storage-closeout.json`：本任务重复检查点的删除前清单、删除后路径、保留字节与配额读数。原始缓存和 r2 未清理。
- `model-audit.json`：可控模型配置及真实主会话记录；不将应用内部不可控辅助调用称为强制白名单。

两张当前登记表和报告放在上一级 `reports/2026-10/`，避免在本目录再保存同一份交付文本。`artifact-layout.json` 登记其与 wenjie 导出包的路径映射。`delivery/manifest.json` 证明服务器冻结导出的字节；`artifact-manifest.json` 证明最终本地交付文件，报告的发布说明以最终文件为准。提交、推送和 wenjie 同步状态见 `publication-receipt.json`。

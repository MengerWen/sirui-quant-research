# 旧因子正式交付的库存验收

源码核对基于 `938be782ea895fba380f194f29ddc5806a9f543c`。当前 raw-bank v5 注册表展开为 284 个正式列和 4 个诊断列，不包含控制 scorer；该入口的已完成单日数值比较不能代替 idea 第 23.7 节的全仓删除验收。

全仓删除验收仍未通过。以下保留项需按实际调用依赖清理，并与使用历史产物的读取路径区分；不得将共享聚类、配对或生命周期设施一并删除。

| 位置 | 当前仍存在的内容 | 对交付的影响 |
|---|---|---|
| `因子/algobench/src/algobench/formal_scorers.py` | 五个 ctrl scorer 的函数、逻辑清单和注册项 | 通用评分入口仍可解析控制逻辑 |
| `因子/algobench/src/algobench/formal_proxy_bank.py` | 旧机制族的 c01-c03 成员 | 旧注册表仍保留控制依赖 |
| `因子/algobench/src/algobench/algorithm_purpose_factors.py` | 非 raw-bank 分支的 c03 child 输入 | 目的因子的旧分支仍有控制依赖 |
| `PLAN/factor_preregister.yaml` 及旧窗口/可行性/count-proxy 注册表 | ctrl 正式记录、别名、Notebook 与计数 | 不能将 raw-bank 库存通过解释为全仓记录归零 |
| `因子/algobench/src/algobench/ml/contracts.py`、`configs/intraday_ml_open5m_total127_v1.yaml` | 旧 490/5/495 输入身份和控制元数据断言 | 需核对历史产物读取和可执行生产入口，不能套用到新 284/4 库存 |
| `因子/algobench/research/新factors/对照_ctrl` | 控制因子 Notebook | 尚未完成规定的删除和索引一致性检查 |
| 相关旧研究脚本和测试 | ctrl 字段、期望数量与旧产物验证 | 清理后须保留非控制 scorer 的独立数学与历史来源验证 |

除库存清理外，最终交付仍需最终 revision 的主日与压力日各三次完整 300 秒/资源验收、601 日因子和标签完整性、全部收益与形状统计、L3/L4/L5 真实版本比较、开发窗 f84/f85 依赖及条件增量、年度机制分布与来源权重、正式结果索引。当前公司服务器运行的是压力股票诊断，尚未启动 601 日正式生产。

数学合同、日期、冻结参数、字段与代码来源继续按执行合同和运行身份记录；不得用历史回归数量或典型日正确性覆盖上述未通过项。

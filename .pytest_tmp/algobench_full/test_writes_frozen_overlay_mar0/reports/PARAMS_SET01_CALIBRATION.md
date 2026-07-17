# params_set01_frozen 订单流核尺度定标报告

- 固定训练期：2020-01-02 ~ 2022-12-31
- 数据边界：只读 formal pairing 的尺度无关候选分量；未读取任何收益标签、target 或 IC。
- 训练候选边：8；结构性 local pair：4；训练期外剔除：1。
- 候选内容哈希：`a021e768c6b1a0a1bb37b44b1a9f87edf02fa34f49d1acd206107cb4ae7746fe`；置换 seed：`11`。

![定标分布](calibration/distributions.png)

## 冻结数值

| parameter | short | mid (本批冻结) | long |
| --- | ---: | ---: | ---: |
| wall seconds | 1.75 | 2.5 | 3.25 |
| event count | 17.5 | 25 | 32.5 |

- `theta_q=1.442695e-06`：真实对 vs 时点置换对最大 CDF 分离度 `0.75`，分离 cutoff `1e-06` 对应 `K_q=0.5`。
- `theta_p=1`：按 `|Δprice ticks| / max(1, spread_pre ticks)` 的正值中位结构冻结。
- `theta_bbo=1.5` ticks：按撤单动作前 spread 的正值中位结构冻结，下限 1 tick。

## 条件时间分布抽样（code × 撤单分钟 × pre-spread 桶）

| code | minute | spread bucket | n | median |
| --- | --- | --- | ---: | ---: |
| 000001 | 09:31 | (1,2] | 1 | 1 |
| 000001 | 09:32 | <=1 | 1 | 2 |
| 000001 | 09:33 | (1,2] | 1 | 3 |
| 000001 | 09:34 | <=1 | 1 | 4 |

## 审计结论

本脚本只冻结 `scale_mid`；short/long 仅写入审计元数据，未注册为本批正式列。所有参数来自订单流结构，未进行任何收益择优。

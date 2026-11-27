# 沪市五连日深度对照

| 日期 | strict 有限率 | public_qv 有限率 | 纯 T 订单数 | 耗尽率 |
| --- | ---: | ---: | ---: | ---: |
| 2024-10-25 | 4.98% | 100.00% | 1,652,869 | 4.63% |
| 2024-10-28 | 4.67% | 100.00% | 2,199,017 | 3.81% |
| 2024-10-29 | 4.36% | 100.00% | 2,495,713 | 3.09% |
| 2024-10-30 | 3.19% | 100.00% | 2,401,746 | 3.66% |
| 2024-10-31 | 3.70% | 100.00% | 2,357,275 | 3.43% |
| 五日合计 | 4.18% | 100.00% | 11,106,620 | 3.66% |

## 五日汇总

strict 无非零观测的列共 14 列。
dm01_exact_buy、dm01_exact_sell、dm02_confirmed_buy、dm02_confirmed_sell、dm07_fresh_match_buy、dm07_fresh_match_sell、dm08_adaptive_repeat_buy、dm08_adaptive_repeat_sell、dm09_two_level_buy、dm09_two_level_sell、dm11_recent_buy、dm11_recent_sell、dm12_persistent_buy、dm12_persistent_sell
strict 的五个面板与 Wave 14 字节签名全部相同为 True。

| 模式 | 活跃墙钟（秒） | 核秒 | 峰值内存（GiB） |
| --- | ---: | ---: | ---: |
| strict | 96.640 | 891.967 | 15.783 |
| public_qv | 95.097 | 872.976 | 15.395 |
| public_qv_minus_strict | -1.544 | -18.991 | -0.387 |

逐日墙钟含跨日重叠和发布等待。核秒与峰值内存由各模式的五日 guard 计量。
耗时差包含公开数量及纯 T 诊断的开销。

| 方向 | 订单 | 未闭合 | 扫两档及以上占比 | 一档消耗均值 | 两档消耗均值 | 腿数均值 | 价差均值（tick） |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| buy | 5,957,759 | 1,406 | 0.0704 | 0.8059 | 0.1252 | 1.6709 | 0.2164 |
| sell | 5,148,861 | 1,161 | 0.0820 | 0.9846 | 0.1510 | 1.9421 | 0.2508 |

## m10 收益标签

| 因子列 | strict 五日平均 RankIC | public_qv 五日平均 RankIC |
| --- | ---: | ---: |
| dm01_exact_buy | — | 0.00972 |
| dm01_exact_sell | — | 0.00026 |
| dm02_confirmed_buy | — | 0.00972 |
| dm02_confirmed_sell | — | 0.00026 |
| dm07_fresh_match_buy | — | 0.02782 |
| dm07_fresh_match_sell | — | 0.00182 |
| dm08_adaptive_repeat_buy | — | 0.01318 |
| dm08_adaptive_repeat_sell | — | 0.01403 |
| dm11_recent_buy | — | 0.01327 |
| dm11_recent_sell | — | 0.00571 |
| dm12_persistent_buy | — | 0.02049 |
| dm12_persistent_sell | — | 0.01179 |

## morning 收益标签

| 因子列 | strict 五日平均 RankIC | public_qv 五日平均 RankIC |
| --- | ---: | ---: |
| dm01_exact_buy | — | 0.02383 |
| dm01_exact_sell | — | 0.03060 |
| dm02_confirmed_buy | — | 0.02383 |
| dm02_confirmed_sell | — | 0.03060 |
| dm07_fresh_match_buy | — | -0.01164 |
| dm07_fresh_match_sell | — | -0.00709 |
| dm08_adaptive_repeat_buy | — | 0.02218 |
| dm08_adaptive_repeat_sell | — | 0.04221 |
| dm11_recent_buy | — | 0.03320 |
| dm11_recent_sell | — | 0.03842 |
| dm12_persistent_buy | — | 0.03084 |
| dm12_persistent_sell | — | 0.03789 |

## close 收益标签

| 因子列 | strict 五日平均 RankIC | public_qv 五日平均 RankIC |
| --- | ---: | ---: |
| dm01_exact_buy | — | -0.01858 |
| dm01_exact_sell | — | -0.02760 |
| dm02_confirmed_buy | — | -0.01858 |
| dm02_confirmed_sell | — | -0.02760 |
| dm07_fresh_match_buy | — | -0.00411 |
| dm07_fresh_match_sell | — | -0.01330 |
| dm08_adaptive_repeat_buy | — | 0.00991 |
| dm08_adaptive_repeat_sell | — | 0.00944 |
| dm11_recent_buy | — | -0.00576 |
| dm11_recent_sell | — | -0.01753 |
| dm12_persistent_buy | — | -0.01192 |
| dm12_persistent_sell | — | -0.01672 |

逐列非零率、分位数、均值、标准差及共同覆盖股票的 IC 见 JSON。

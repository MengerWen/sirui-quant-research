# Open5m L1 市场状态选定 200 日定标完成报告

Open5m 九组参数已在权威清单的 200 个交易日上全部完成。最终状态为 `complete`，日期完成数为 **200/200**；清单外日期为 0。业务正确性、两轮确定性复核、独立审计和最终验收均通过。

## 版本与范围

正式业务版本为 `e18dbf8e76fb1bc04960dd715d263a452b387b88`，服务器目录为 `/home/wenjie/src/sirui-quant-research-merge-handles`。完成后 checkout 保持干净，HEAD 与业务版本一致。

r29 数值内核版本为 `f983496e0f60ae4045495ee386692ae54a0fae06`。业务版本在该数值内核之上增加选定日期续跑、精确合并的有界暂存和性能优化；九参数的采样、日期等权、ties 合并、右连续广义逆精确分位数及分组回退定义未改变。

权威日期文件为 `因子/algobench/configs/open5m_calibration_dates_l1_regime_2024_2026q2_v1.txt`，SHA-256 为 `1ec2a1bfb58b51d02d8b3a707dad761ff56c505201bd85d9abec5f7a0b0cbf39`。文件包含 200 个唯一日期，首日为 2024-01-03，末日为 2026-06-30。配置 SHA-256 为 `f796f9cac97e65219226ab2b467bef6f3a5a072e24ddcccbf48685e20eb04b17`。

日期分布如下：

| 年份 | 合计 | 各月完成数 |
| --- | ---: | --- |
| 2024 | 80 | 01: 7，02: 5，03: 7，04: 7，05: 7，06: 6，07: 8，08: 7，09: 6，10: 6，11: 7，12: 7 |
| 2025 | 81 | 01: 6，02: 6，03: 7，04: 7，05: 6，06: 7，07: 8，08: 7，09: 7，10: 6，11: 7，12: 7 |
| 2026 | 39 | 01: 7，02: 5，03: 7，04: 7，05: 6，06: 7 |

日包来源版本分别为 `d4ab0ca83b2280d45af9f250b89a72e4b45e64b0` 162 日、`c99f7ac5246f72c140797b05e33c42201d1a365c` 36 日、`47e6df94d8353f15ec136713b72a67f4596558e2` 2 日。每个日包均通过授权版本、配置、合同、日期、universe、输入收据、内容哈希和完整性检查。

## 数据规模

200 日共包含 572,264 个股票日，其中 570,599 个有证据，1,665 个无证据。09:30:00 至 09:35:00 窗口共读取 4,027,108,137 行事件：

| 类型 | 行数 |
| --- | ---: |
| 委托 | 2,366,382,997 |
| 成交 | 1,255,671,818 |
| 撤单 | 405,053,322 |
| 合计 | 4,027,108,137 |

所有股票日按正式 universe 逐日入账。输入策略记录确认没有读取收益、标签或未来信息，没有使用合成数据，也没有生成 scorer CDF、依赖分组或 noisy-OR。

## 九组定标结果

| 参数组 | 最终值 |
| --- | --- |
| `f16_priority_scales` | `c_priceprio = 4.328085122666891`；`c_queue = 0.57990683016125`；`q0 = 0` |
| `f31_bottleneck_threshold` | `tau_hc = 0.6121891263695717`；遥测 `p50 = 0.3711119264430064`，`p90 = 0.8092297262327272` |
| `f40_matching_gates` | `episode_event_gate = 350734`；`episode_wall_seconds = 40.92`；`search_event_gate = 62638`；`search_wall_seconds = 3.09`；`price_upper_ticks = 93000`；`merge_rounds = 2`；`provisional_theta40_L = 1.4426950408889634`；`theta40_L = 1.0` |
| `lambda40` | `lambda40 = 3.736801981855939e-15`；遥测 `p01 = 3.89754818622972e-63`，`p10 = 1.6197894194513655e-08` |
| `lambda42` | `lambda42 = 0.009471987289188688`；遥测 `p01 = 5.697119970902444e-06`，`p10 = 0.033414981227417276` |
| `f85_depth_scale` | `XSHE|GEM|global = 5100.0`；`XSHE|MainBoard|global = 20000.0` |
| `lambda_RV` | `lambda_RV = 1280.2277179974044` |
| `z12_depth_scales` | 2,948 只股票分别给出 bid/ask。bid：最小 1,600，中位数 36,400，最大 35,166,100；ask：最小 1,600，中位数 31,500，最大 34,621,958。逐股精确值见最终 bundle |
| `p03_depletion_scale` | `theta_D_p03 = 11500.0` |

各采集器均覆盖 200 个日期。股票日覆盖率以 572,264 个股票日为分母：

| 支持集 | 有效股票日 | 缺失股票日 | 覆盖率 | 有效观测 | 精确支持点 |
| --- | ---: | ---: | ---: | ---: | ---: |
| `f16.price_priority_ticks` | 566,660 | 5,604 | 99.021% | 233,483,414 | 12,119 |
| `f16.queue_improvement_ratio` | 487,811 | 84,453 | 85.242% | 5,681,074 | 1,138,783 |
| `f31.bottleneck_quality` | 511,896 | 60,368 | 89.451% | 3,208,682 | 2,328,054 |
| `f40.episode_gap_events` | 568,228 | 4,036 | 99.295% | 475,470,526 | 1,194,304 |
| `f40.episode_gap_seconds` | 568,220 | 4,044 | 99.293% | 340,318,124 | 28,575 |
| `f40.path_transitions` | 568,098 | 4,166 | 99.272% | 288,312,182 | 64 |
| `f40.price_distance_ticks` | 568,070 | 4,194 | 99.267% | 503,985,175 | 11,308 |
| `f40.search_gap_events` | 568,165 | 4,099 | 99.284% | 650,335,233 | 146,524 |
| `f40.search_gap_seconds` | 568,165 | 4,099 | 99.284% | 650,335,233 | 311 |
| `lambda40.best_W` | 568,165 | 4,099 | 99.284% | 649,944,291 | 251,607,316 |
| `lambda42.best_R` | 566,337 | 5,927 | 98.964% | 2,046,166,808 | 510,917,717 |
| `f85` 全局支持 | 570,599 | 1,665 | 99.709% | 1,913,582,302 | 15,217,150 |
| `lambda_RV.v32` | 570,208 | 2,056 | 99.641% | 151,668,148 | 137,869,441 |
| `z12` ask | 570,599 | 1,665 | 99.709% | 3,457,847,727 | 18,021,991 |
| `z12` bid | 570,599 | 1,665 | 99.709% | 3,473,155,001 | 19,412,495 |
| `p03.depletion` | 570,585 | 1,679 | 99.707% | 846,272,159 | 1,322,233 |

`f85` 的最小分组股票日阈值为 50，两个板块流动性分组都在 `exchange_board_liquidity` 层取值。`z12` 的逐股阈值为 20 个股票日，分组阈值为 50；bid 与 ask 各有 2,931 只股票使用自身支持集，17 只回退到 `exchange_board_liquidity`。两侧独立判断回退层级。

## 耗时与资源

可逐项核验的成功业务阶段合计 42,696.359 秒，约 11 小时 51 分 36 秒。其中 200 个有效日包记录的业务墙钟合计 31,073.383 秒，约 8 小时 37 分 53 秒；复用 200 个日包并完成九组精确合并、两轮确定性复核和最终验收耗时 11,622.975 秒，约 3 小时 13 分 43 秒。该合计不含失败尝试和人工暂停时间。

逐日业务墙钟分布为：最小 45.714 秒，P50 93.802 秒，均值 155.367 秒，P90 276.752 秒，P95 422.526 秒，最大 2,235.728 秒。

正式合并由 100G cgroup 保护，cgroup 峰值内存为 56,677,683,200 字节，约 52.785 GiB；父进程峰值 RSS 为 42,184,593,408 字节，约 39.287 GiB；单日 worker 峰值 RSS 为 5,097,848,832 字节，约 4.748 GiB。监控采样到的 tmpfs 最高使用量为 38,658,072,576 字节，约 36.003 GiB。

已发布日包占 29,710,287,944 字节，约 27.670 GiB。清理后的整个 RUN_ROOT 为 29,712,661,498 字节，`du` 显示约 28 GiB。持久 scratch 和专用合并 `/tmp` 目录均已删除。

## 重试、清理与最终验收

重试日期为 2025-08-29、2026-01-07、2026-01-13 和 2026-01-15。四日最终日包均通过 receipt、identity、内容哈希和完整性检查，并计入 200/200。`retries/` 保留 10 份简短错误摘要；最终审计通过后，详细热进度、逐日诊断日志和进度快照已删除。

已清理本次任务的未发布 staging、完成后的 scheduler 临时文件、checkpoint、worker 缓存、旧轮次 launcher/guard/run identity、19 份旧 guard 报告、持久 scratch 和六个专用 Open5m `/tmp` 目录。服务器共删除 16,372,008 字节冗余文件；隔离 worktree 的 Python 和 pytest 缓存也已清空。最终检查没有 launcher、guard 或业务进程仍在运行。

`business_correctness.json` 通过。两个确定性重复结果的逻辑 SHA-256 均为 `4d6aa3d5fb6e157e9ff240bc39e3115835c468077c026661e57a6a9998a60971`。`lambda42.best_R` 的完整支持集 SHA-256 为 `1b39dab9c63b34d288ad30b6255253d0a290dc532086a031cc6bf5c346c2acf7`，与独立完成的 200 日规模验证一致。

最终 bundle 的文件 SHA-256 为 `9f0119581be06c5fbb58c4df72989c55df7e9aafc6fffec0a4d0f585e41eb3e2`，累计日包 manifest 的 SHA-256 为 `27975936cb9026de13d74e8a6a8fc8d4d39daefaa2a0e4d20d34cbce3f477a73`。独立审计重新读取并核对了 200 个 day pack、receipt、输入收据、universe、来源版本、股票日统计和事件行数，结果为通过。

guard 退出码为 0，watchdog 没有触发。任务 cgroup 与父 slice 的 OOM、OOM kill、memory max 和 group kill 增量均为 0。最终验收文件 `final_acceptance.json` 的 `passed` 为 `true`，失败项为空。

## 证据路径

证据根目录：

`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/calibration-nine-l1regime200-d4ab0ca-r01`

关键文件：

- 最终 bundle：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/calibration-nine-l1regime200-d4ab0ca-r01/calibration_bundle.json`
- 累计 manifest：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/calibration-nine-l1regime200-d4ab0ca-r01/daily_supports/manifest.json`
- 业务正确性：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/calibration-nine-l1regime200-d4ab0ca-r01/business_correctness.json`
- 确定性复核：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/calibration-nine-l1regime200-d4ab0ca-r01/determinism_check.json`
- 最终验收：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/calibration-nine-l1regime200-d4ab0ca-r01/final_acceptance.json`
- 独立审计：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/calibration-nine-l1regime200-d4ab0ca-r01/independent_audit.json`
- 正式日志：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/calibration-nine-l1regime200-d4ab0ca-r01/formal-optimized-e18dbf8.log`
- 监控记录：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/calibration-nine-l1regime200-d4ab0ca-r01/monitor-optimized-e18dbf8.jsonl`
- guard 指针：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/calibration-nine-l1regime200-d4ab0ca-r01/guard_manifest-optimized-e18dbf8.json`
- 已删除的持久 scratch：`/home/wenjie/hdd-store/scratch/sirui/calibration-benchmarks/calibration-nine-l1regime200-d4ab0ca-r01`
- 最终校验清单：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/calibration-nine-l1regime200-d4ab0ca-r01/SHA256SUMS-final`

`SHA256SUMS-final` 覆盖清理后保留的 832 个关键文件，包括全部日包及收据、最终结果、日志、guard、重试摘要、日期文件和配置。清单自身 SHA-256 为 `9170bfef974482efa28198db46a60e83328d698afec0d065c80f3ed26162d2b3`，全量回验通过。

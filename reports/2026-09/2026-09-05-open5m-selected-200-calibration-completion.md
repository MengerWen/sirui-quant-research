# 2026-09-05 open5m 200 日期定标完成（优化后）

## 监控结论
- 继续监控到位：当前无运行进程，任务在 `RUN_ROOT` 下已进入 `complete`。
- 200/200 日期全部完成。
- 合并未继续报错，验收链路完整。

## 关键路径
- `RUN_ROOT`：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/calibration-nine-l1regime200-d4ab0ca-r01`
- `scratch_root`：`/tmp/sirui-open5m-selected200-e18dbf8`
- 日包清单：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/calibration-nine-l1regime200-d4ab0ca-r01/daily_supports/manifest.json`
- 进度快照：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/calibration-nine-l1regime200-d4ab0ca-r01/progress.json`
- 当日中断快照：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/calibration-nine-l1regime200-d4ab0ca-r01/progress-paused-r16.json`
- 校验日志：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/calibration-nine-l1regime200-d4ab0ca-r01/final_acceptance.json`
- SHA：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/calibration-nine-l1regime200-d4ab0ca-r01/SHA256SUMS`
- Guard 指南：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/calibration-nine-l1regime200-d4ab0ca-r01/guard_manifest-optimized-e18dbf8.json`
- Guard 码：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/calibration-nine-l1regime200-d4ab0ca-r01/guard.exit_code-optimized-e18dbf8`

## 版本与关系
- 最终业务版本：`e18dbf8e76fb1bc04960dd715d263a452b387b88`
- 与 `r29` 数值内核约定一致（基线语义）：`f983496e0f60ae4045495ee386692ae54a0fae06`
- 本次优化要求中的 `required_reuse_count=200` 已满足。

## 结果完整性
- `run_summary`：`status=complete`
- 日期完成数：`200/200`
- 选择日期数：`200`
- 年度分布：`2024:80`，`2025:81`，`2026:39`
- 月度分布：
  - 2024-01:7, 02:5, 03:7, 04:7, 05:7, 06:6, 07:8, 08:7, 09:6, 10:6, 11:7, 12:7
  - 2025-01:6, 02:6, 03:7, 04:7, 05:6, 06:7, 07:8, 08:7, 09:7, 10:6, 11:7, 12:7
  - 2026-01:7, 02:5, 03:7, 04:7, 05:6, 06:7

## 指标与规模
- 总股票日：`572264`
- 有效股票日：`570599`
- 无 evidence 股票日：`1665`
- 事件行数（trade/order/cancel/events）：
  - `trade=1255671818`
  - `order=2366382997`
  - `cancel=405053322`
  - `events=4027108137`

## 计算效率与资源
- 总 wall-seconds：`11622.9754`
- 每日 wall-seconds（单位秒）
  - `count=200`
  - `mean=155.3669`
  - `min=45.7144`
  - `max=2235.7283`
  - `p50=93.8024`
  - `p90=276.7519`
  - `p95=422.5264`
- 峰值 RSS：`4.217e+10`（约 `42.18GiB`）
- 进程 `memory_peak`（父）：`~56.68GiB`
- Scratch 峰值/现状：`0` 文件（已清空）

## 重试与修复
- 重试日期：`2025-08-29`, `2026-01-07`, `2026-01-13`, `2026-01-15`
- 重试均记录成功重算并纳入最终结果。

## 验收结论
- `business_correctness.passed = true`
- `independent_audit.passed = true`
- `determinism_check`：通过
- `final_acceptance`：
  - `passed=true`
  - `guard_exit_code=0`
  - `watchdog_triggered=false`
  - `oom=0`
  - `oom_kill=0`

## 九组参数最终值与回退
- `f16_priority_scales`
  - `c_priceprio=4.328085122666891`
  - `c_queue=0.57990683016125`
  - `q0=0`
  - fallback: `{}`
- `f31_bottleneck_threshold`
  - `tau_hc=0.6121891263695717`
  - `telemetry_quantiles p50=0.3711119264430064, p90=0.8092297262327272`
  - fallback: `{}`
- `f40_matching_gates`
  - `episode_event_gate=350734`
  - `search_event_gate=62638`
  - `merge_rounds=2`
  - `price_upper_ticks=93000`
  - `theta40_L=1.0`
  - `provisional_theta40_L=1.4426950408889634`
  - fallback: `{}`
- `f85_depth_scale`
  - `minimum_group_stock_days=50`
  - `theta_D_f85[XSHE|GEM|global]=5100`
  - `theta_D_f85[XSHE|MainBoard|global]=20000`
  - fallback: `{"exchange_board_liquidity":2}`
- `lambda40`
  - `lambda40=3.736801981855939e-15`
  - `telemetry p01=3.89754818622972e-63`, `p10=1.6197894194513655e-8`
  - fallback: `{}`
- `lambda42`
  - `lambda42=0.009471987289188688`
  - `telemetry p01=0.000005697119970902444`, `p10=0.033414981227417276`
  - fallback: `{}`
- `lambda_RV`
  - `lambda_RV=1280.2277179974044`
  - fallback: `{}`
- `p03_depletion_scale`
  - `theta_D_p03=11500`
  - fallback: `{}`
- `z12_depth_scales`
  - `minimum_stock_days=20`
  - `minimum_group_stock_days=50`
  - fallback: `{"ask.exchange_board_liquidity":17,"ask.stock":2931,"bid.exchange_board_liquidity":17,"bid.stock":2931}`

## 清理与中间产物
- 旧的 r16 进行中间接单 `merge-first` 未发布 spool 已删除。
- 当前 scratch 目录为空（`file_count=0`）。
- 未发现正在运行的 `launcher` / `guard` / 业务进程。
- `heavy_task` 锁未占用。

## 当前监控状态
- 任务处于“可复验、可归档”状态，未发现进行中任务。
- 需要执行可持续追踪的命令建议如下（无新动作时）：
  - `read_thread`（本任务）查看日志进度节点
  - `sha256sum -c /home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/calibration-nine-l1regime200-d4ab0ca-r01/SHA256SUMS`

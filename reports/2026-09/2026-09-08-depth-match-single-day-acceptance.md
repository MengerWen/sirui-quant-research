# 2026-09-08 盘口深度匹配 24 列单日验收

2026-04-01 全股票池 2,886 行、24 列完整计算，实测 `panel_command_wall_seconds=27.162803735`，达到 ≤30 秒门槛。业务、正确性、性能均通过，已封存为 `awaiting_human_approval`。601 日面板、真实标签、全历史评价和报告尚未运行，等待人工批准。

[单日面板](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-09/2026-09-08-depth-match-single-day-evidence/panel/days/2026-04-01/factors.parquet>) · [逐股诊断](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-09/2026-09-08-depth-match-single-day-evidence/panel/days/2026-04-01/diagnostics.parquet>) · [验收摘要](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-09/2026-09-08-depth-match-single-day-evidence/acceptance_summary.json>) · [性能轮次与逐值差分](<D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-09/2026-09-08-depth-match-single-day-evidence/PERFORMANCE_COMPARISON.json>)

## 1. 业务版本与合同

业务 revision：`147ab55c38939f3754ced42576c1b82c0b2d60f0`。全部 12 个定义的 buy/sell 实现、单日及 601 日入口、标签复用/生成、评价、独立复算、离线 HTML 和 24 notebook 生成代码均已提交并推送。

注册表 hash：`ea355191f1bfc677fab7191df8f01d3c2a9534c0acd414e6b988dd797144819d`；配置 hash：`ef5020fda92c7febfe055025662dadd8559cf0d5f40bfcfedb69525fb7dc952e`；运行配置 hash：`4b6ee57f99378561a5978e28e9dc306658891914396f0d66ba54d6042d49e019`。

## 2. wangly 状态

检查时刻：`2026-09-08T09:58:20.079841+00:00`（UTC）。HEAD：`147ab55c38939f3754ced42576c1b82c0b2d60f0`；branch：`main`；checkout clean。launcher PID `1747135` 已退出，退出码 0；guard 已结束，scope inactive，最终 guard 校验通过。

## 3. 本地状态与提交

审核包生成前本地 HEAD：`cb2b22ace536f6a3dd6cc1ed1e0a9367b2e91b8b`，branch `main`，本任务业务代码已 push。审核包另作文档提交，不改变已验收业务 revision。交付时的当前 HEAD 在聊天回复单列。

原有 CONTEXT.md、未跟踪 PLAN/报告/审计脚本，以及同时进行的其他任务改动均保留；只暂存本任务的明确路径。没有执行 reset、stash、clean 或跨账户代码复制，没有创建额外 worktree。

## 4. 正确性和覆盖

当日分母合计 N=13,165,606，买单 5,964,172，卖单 7,201,434，满足 N=buy+sell。每个方向因子都除以该股票的双边 N。5 只无订单股票仍保留：`000959、002357、002686、002718、301309`，N=0 时因子为 NaN。其余 2,881 只股票的 24 列均为有限值。

第四轮与第五轮输入哈希、股票键、研究合同一致；24 列和全部诊断最大绝对差 0，NaN 掩码、整数计数、平均秩完全一致。两轮 factors.parquet 和 diagnostics.parquet 的 SHA-256 也分别相同。此差分证明优化前后一致，不替代独立机制测试。

测试覆盖数量守恒、同序列冲突、双边分母、未知依赖、单边盘口、严格 1 秒滞后、相邻订单、主动成交及撤余量、09:35 截止不变性；随机有效事件与已知盘口参考、数组/表格投影差分、1,000 行独立标量因子参考均通过。

下表可观测率按当日该方向订单总数计算；分子含软权重、时间权重和熵权重，不能全部解释为命中笔数。

| 正式列 | 有限股票 | 非零股票 | 可观测订单 | 未知订单 | 可观测率 | 分子合计 |
|---|---:|---:|---:|---:|---:|---:|
| `dm01_exact_buy` | 2881 | 2782 | 5,964,172 | 0 | 100.000000% | 120127 |
| `dm01_exact_sell` | 2881 | 2820 | 7,201,434 | 0 | 100.000000% | 123130 |
| `dm02_confirmed_buy` | 2881 | 2782 | 5,964,172 | 0 | 100.000000% | 120038 |
| `dm02_confirmed_sell` | 2881 | 2820 | 7,201,434 | 0 | 100.000000% | 123053 |
| `dm03_price_room_buy` | 2881 | 2293 | 5,963,419 | 753 | 99.987375% | 41989 |
| `dm03_price_room_sell` | 2881 | 2384 | 7,200,831 | 603 | 99.991627% | 41750 |
| `dm04_price_cap_buy` | 2881 | 2775 | 5,963,419 | 753 | 99.987375% | 77385 |
| `dm04_price_cap_sell` | 2881 | 2812 | 7,200,831 | 603 | 99.991627% | 80777 |
| `dm05_lot_floor_buy` | 2881 | 2785 | 5,964,172 | 0 | 100.000000% | 121268 |
| `dm05_lot_floor_sell` | 2881 | 2822 | 7,201,434 | 0 | 100.000000% | 124299 |
| `dm06_soft_under_buy` | 2881 | 2785 | 5,964,172 | 0 | 100.000000% | 120328.78 |
| `dm06_soft_under_sell` | 2881 | 2824 | 7,201,434 | 0 | 100.000000% | 123329.64 |
| `dm07_fresh_match_buy` | 2881 | 2667 | 5,964,172 | 0 | 100.000000% | 22999 |
| `dm07_fresh_match_sell` | 2881 | 2743 | 7,201,434 | 0 | 100.000000% | 25602 |
| `dm08_adaptive_repeat_buy` | 2881 | 1943 | 5,964,172 | 0 | 100.000000% | 13158 |
| `dm08_adaptive_repeat_sell` | 2881 | 1929 | 7,201,434 | 0 | 100.000000% | 13593 |
| `dm09_two_level_buy` | 2881 | 1371 | 5,964,062 | 110 | 99.998156% | 6478 |
| `dm09_two_level_sell` | 2881 | 1382 | 7,201,338 | 96 | 99.998667% | 6403 |
| `dm10_excess_cancel_buy` | 2881 | 378 | 5,963,942 | 230 | 99.996144% | 476 |
| `dm10_excess_cancel_sell` | 2881 | 256 | 7,201,150 | 284 | 99.996056% | 293 |
| `dm11_recent_buy` | 2881 | 2782 | 5,964,172 | 0 | 100.000000% | 30715.147 |
| `dm11_recent_sell` | 2881 | 2820 | 7,201,434 | 0 | 100.000000% | 29984.153 |
| `dm12_persistent_buy` | 2881 | 2683 | 5,964,172 | 0 | 100.000000% | 110316.13 |
| `dm12_persistent_sell` | 2881 | 2722 | 7,201,434 | 0 | 100.000000% | 112866.96 |

未知原因的逐列笔数见 acceptance_summary.json 与 diagnostics.parquet。混合未知时用可观测证据分子/N；该方向有订单但全部未知时为 NaN；方向无订单而 N>0 时为 0。

## 5. 实测性能

| 轮次 | 业务短 SHA | 完整命令 wall（秒） | 业务/正确性 | 门槛状态 |
|---|---|---:|---|---|
| 1 | `ed50592` | 29.710029 | 未完成 | business_failed |
| 2 | `ca250fa` | 44.865165 | 完整且正确 | performance_failed |
| 3 | `63948f2` | 45.111377 | 完整且正确 | performance_failed |
| 4 | `9ad04ab` | 39.363653 | 完整且正确 | performance_failed |
| 5 | `147ab55` | 27.162804 | 完整且正确 | awaiting_human_approval |

第一轮未完成，29.71 秒不能用于性能验收。第二至第五轮均为全股票池、全部 24 列的 fresh 计算。第四轮将委托/成交/撤单分片从 2/2/1 调整为 4/3/1；第五轮保持第四轮运行配置。所有轮次正式证据均保留，完整路径见验收摘要中的 rounds。

第五轮 guard wall=30.180001 秒；CPU=142.075614 CPU 秒，平均有效核数=4.7076；cgroup 峰值=7,019,532,288 bytes（6.537 GiB），swap=0、CPU 限流=0、OOM/oom_kill/high/max 事件增量均为 0。guard wall 还包含其启动/收尾；30 秒门槛使用完整 panel 子进程的 27.16 秒。

读取并交付所有原始股票切片（包含生产队列等待）wall=21.457072 秒；写面板前日内 wall=23.433891 秒；工作进程累计业务 CPU=102.453482 秒；签名编译/加载累计 CPU=11.884951 秒。I/O、JIT 和计算有重叠，这些量不能相加当作总 wall。股票级归一化、回放、归约、等待及慢股票记录保存在 telemetry.json。

| 表 | 查询分片 | 行数 | 字节数 | 最慢分片 wall（秒） |
|---|---:|---:|---:|---:|
| order | 4 | 15,815,871 | 1,070,007,843 | 5.663961 |
| trade | 3 | 8,594,944 | 615,659,008 | 5.354358 |
| cancel | 1 | 2,893,612 | 162,326,650 | 5.359431 |

限制保持 100G，账户 memory.high=120 GiB，CPU 配额 16 核；16 个回放 worker，每批 32 只，至多 32 个计算任务在途，内部线程均为 1。行情读取保留当日开盘前上下文，严格排除 09:35 及之后。没有复用旧行情、盘口或因子，也没有在计时前查询当天行情预热；不声称数据库物理冷缓存。新建的本轮 JIT 缓存编译/加载全部位于计时内，内容 hash 和路径已封存。

## 6. 验证范围与未执行项

- 225 项 DM/C7 深度/执行几何/事件预状态/撤余量相关测试通过；标签相关回归 17 项通过。
- 读取/查询/调度回归 79 项通过；补充小块管道读测试后读取模块 34 项通过。
- 9 个 CLI 的 help、launcher Bash 语法、精确部署/环境依赖/只读 DB/100G guard 检查通过。
- 合成 40 股票样例已生成全部评价文件、离线 HTML、120 张图和 24 notebooks；执行过 notebook 单元及一个真实 notebook kernel 冒烟测试。这些是合成数据验证。
- 601 日真实面板、真实标签、14,424 个因子日独立 IC 审计、全历史评价/HTML/24 notebooks 均未运行，需先取得本次人工批准。
- 未声称浏览器交互验证已完成；合成图仅做本地渲染及图像检查。实际全历史图表、离线下载/检索/日期筛选及真实 notebooks 仍须在批准后验收。当前自选日期区间筛选日度表，静态图明确展示全历史范围。
- 未运行整个仓库的全部测试；回归范围如上。没有以独立 IC 审计的合成验证替代真实 601 日审计。

## 7. 时间外推

未给出 601 日耗时外推。27.16 秒仅证明本次 2026-04-01 完整单日达标，不保证每个日期或不同数据库负载下均 ≤30 秒。

## 8. 待人工确认的默认值

数量网格 100 股；软匹配容差 1%；深度滞后严格 1 秒；相邻可成交订单间隔 ≤1 秒；撤余量 ≤100 毫秒；时间衰减半衰期 60 秒；持续性使用 5 个一分钟箱。混合未知聚合、上述基准日及 16 worker、4/3/1 读取分片等均按计划执行，尚未逐项人工批准用于全历史研究。`default_parameter_approval=awaiting_human_review`。

## 9. 结果和证据路径

RUN_ROOT：`/home/wangly/hdd-store/outputs/sirui/published/open5m-depth-match/20260908T095616Z-single-day-i05-147ab55`。以下都是该目录内已存在的文件：

```text
launcher.sh / launcher.pid / launcher_exit_code.txt / launcher.log / formal.log
guard_manifest.json / guard_finalized.json / progress_final.json / storage.txt
config.json / registry.json / cache_identity.json / cache_artifact_hashes.json
orphan_inventory.json / approval/hot_path_approval.json
panel/run_manifest.json
panel/days/2026-04-01/{factors.parquet,diagnostics.parquet,telemetry.json,manifest.json,COMPLETE.json}
DM_RESULT.json / PERFORMANCE_GATE.json / PERFORMANCE_COMPARISON.json
evidence/SHA256SUMS / RUN_SEAL.json
```

实际临时目录：`/tmp/sirui-wangly/open5m-depth-match/20260908T095616Z-single-day-i05-147ab55`；进度：该目录的 `progress/heartbeat.json`；JIT：`numba/147ab55c38939f3754ced42576c1b82c0b2d60f0`；编译及计算临时文件：`tmp/`。用户已明确要求不用 s3fs，热路径经核实采用 /tmp 的 tmpfs。原计划 scratch 路径仅留独立空目录，未承载进度或计算缓存。正式结果和 launcher/log 按计划保留在 RUN_ROOT。

本地审核副本：`D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/reports/2026-09/2026-09-08-depth-match-single-day-evidence`；已按远程 seal 和 SHA256SUMS 核验所复制文件。副本只包含审核所需文件，完整封存目录仍在 wangly；acceptance_summary.json 是本地只读汇总，不属于远程 seal。测试日志与合成展示：`D:/MG/！Internship/26 Summer/❗思瑞投资/sirui-quant-research/.local-output/depth-match-implementation/`。

本轮没有 labels/、evaluation/、report/、notebooks/ 的真实数据产物，也没有为其虚构已存在路径。批准后它们将在全新的 full-history RUN_ROOT 中生成。

## 10. 封存、审批与同步

业务结果写定、进程退出、资源核验后生成证据 hash，最后写 RUN_SEAL.json；远程本轮目录只读使用。orphan inventory 已保存，未清理任何运行输出或临时证据。没有自动同步至 wenjie。

待批准动作：以业务 revision `147ab55c38939f3754ced42576c1b82c0b2d60f0`、本报告所列注册表/配置/资源合同，运行 2024-01-02—2026-06-30 共 601 日，再完成标签核验/生成、评价、14,424 项独立审计、离线 HTML 与 24 notebooks 的真实验收。

停止依据为用户指定计划第 1.1(4) 条：“单日完整且正确、实测耗时 ≤30 秒……封存本轮验收证据并停止。”全历史批准是独立授权点。

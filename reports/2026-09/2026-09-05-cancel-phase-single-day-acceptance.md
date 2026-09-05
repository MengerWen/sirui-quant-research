# 24 个撤单相位因子：单日门禁验收

固定日期 `2026-06-30` 的完整合资格深市股票池共 2,894 只，24 列因子全部计算完成。正式 guard wall time 为 **52.249375 秒**，通过 `<=60.000` 秒门禁。业务正确性校验通过，guard exit code 为 0，无 OOM、watchdog 终止或 swap 使用。

**2026H1 尚未执行。** 本次完成计划的第一次验收，停止在 Task 11。没有创建 H1 launcher 或人工批准文件，没有启动 116 日计算、标签对齐或正式 H1 评价。

## Revision 与仓库状态

| 项目 | 状态 |
|---|---|
| 业务运行 revision | `16f3b1e20dd842bd5c70615e44a07be2f7415021` |
| 验收时 wangly HEAD | `16f3b1e20dd842bd5c70615e44a07be2f7415021`，`main`，clean |
| 本地实施 HEAD | `16f3b1e20dd842bd5c70615e44a07be2f7415021`，`main`，已 push |
| 本地任务起点 | `4505f0cc40721eaba7c377afa1e691b6ed1fd220`，`main` |
| 报告提交 | 单独提交本报告与证据副本，不改变业务代码；最终聊天汇报提供该提交的 HEAD |
| 本地原有修改 | 基线中的所有文件 SHA-256 保持一致，未暂存、覆盖或删除 |
| 并发产生的无关文件 | `reports/2026-09/2026-09-05-open5m-selected-200-calibration-completion.md` 未纳入本任务提交 |

基线清单见 [local-baseline.json](2026-09-05-cancel-phase-benchmark-evidence/local-baseline.json)。未创建临时 worktree，未在服务器编辑或提交代码；部署均通过 `fetch`、`pull --ff-only` 和完整 revision 校验。

## 实现与验证

- 独立 phase-only registry 只展开冻结的 24 列，与 520 列 overlay 中的相位列逐列相同。
- 股票日入口只装载相位核心和最小依赖；导入审计未发现 `formal_engine`、旧 scorer、旧 registry loader 或 consensus bank。
- 每只股票构建一次相位事件表，一次调用 `compute_cancel_phase_bank`。生命周期使用原有订单回放和共用的质量判断，仅输出相位需要的字段。
- SQL 保留当日开盘前上下文，并把 `<09:35:00` 边界下推到三张源表；因子计算不读取标签或窗口后的事件。
- 日分片以临时目录原子提交，保存因子列、diagnostics、telemetry、manifest 和完成标记。恢复必须匹配 revision、registry、配置、输入和 universe 指纹。
- 评价入口直接调用 `daily_cross_sectional_ics` 与 `summarise_daily_ics`，主表字段及统计与旧评价兼容；支持 H1、Q1/Q2、逐月和独立覆盖率、分组收益、冗余文件。
- notebook builder 支持显式 `cancel_phase` 选择，产生 24 本；H1 launcher 要求单独的明确批准文件。封存工具在 launcher 退出后校验结果与哈希，H1 成功时生成 `RUN_SEAL.json` 和正式结果链接。

最终相关回归：**139 passed，13 warnings，58.10 秒**。警告来自有意构造的常数/缺失值相关测试及 parser 的空值表示对照，测试没有失败。覆盖 registry、核心公式、最小生命周期与完整生命周期对照、边界和离网格事件、原子分片、兼容评价、notebook、结果验收、阶段隔离及服务器环境合同。完整日志见 [local-tests.txt](2026-09-05-cancel-phase-benchmark-evidence/local-tests.txt)。

真实数据共读取 **28,772,925 行、2,236,398,916 字节**。面板恰有 `date`、`code` 和 24 列；股票日唯一，股票集合符合 accepted L1 universe。24 列共 69,162 个有限值、294 个缺失值，没有全空列。缺失诊断包含撤单事件、合资格订单、订单间/周期间有效配对、有效样本量及非空相位格/周期数。

三轮完整运行使用相同日期、universe、输入内容指纹和资源配置。因子矩阵通过 `assert_frame_equal(check_exact=True)`：有限值逐值相同、NaN 位置相同，最大绝对差为 0。

H1 日历已从 accepted L1 合同验证：116 日，首日 `2026-01-05`，末日 `2026-06-30`，包含 `2026-03-23` 至 `2026-03-27`；完整清单和哈希已写入单日 run manifest。此项是日历预检，不代表 H1 因子计算已开始。

## 实测性能

| 业务 revision | Guard wall time | 峰值内存（bytes） | 正确性 | 门禁 |
|---|---:|---:|---|---|
| `6257c2aa82ef940612e0f387633ff4de97829733` | 65.260609 秒 | 13,514,330,112 | 通过 | 未通过 |
| `db405a9cd117e5a7849d324f8ac3109bba5a2140` | 61.198786 秒 | 15,734,673,408 | 通过 | 未通过 |
| `16f3b1e20dd842bd5c70615e44a07be2f7415021` | **52.249375 秒** | **14,038,421,504** | 通过 | **通过** |

这是跨 revision 的观察性比较，不是受控因果 A/B。另一次 `b55d89e2d1b3b283ba6980bcdc7449296d145e1d` 启动因 guard 名称长度限制退出，业务未运行，无有效 wall time；启动日志和失败 JSON 保留在原 RUN_ROOT。

accepted run 的业务程序 total 为 49.304715 秒，guard 包装差额为 2.944660 秒。门禁只使用完整 guard 时间。

| 阶段 | 时间 | 口径 |
|---|---:|---|
| 查询/传输 | 13.770474 秒 | 单日 wall time |
| 解析 | 6.465518 秒 | 单日 wall time |
| 标准化/窗口过滤 | 132.415041 worker 秒 | 股票 worker 累计，存在并行 |
| 生命周期 | 175.230561 worker 秒 | 股票 worker 累计，存在并行 |
| 撤单相位事件表 | 27.664087 worker 秒 | 股票 worker 累计，存在并行 |
| 24 列共享计算 | 2.558269 worker 秒 | 股票 worker 累计，存在并行 |
| 分片序列化 | 0.336086 秒 | 程序记录的序列化阶段；原子目录提交等开销计入业务 total |

worker 秒不能与查询 wall time直接相加来替代端到端门禁。guard 记录 CPU 使用 371.411969 秒，平均有效核数 7.108448；峰值内存约 13.07 GiB。CPU 瞬时峰值没有独立采样证据，不以平均核数冒充峰值。本报告不对 H1 完成时间作线性外推。

## 未经人工逐项批准的默认运行参数

| 参数 | 本次值 |
|---|---|
| 股票 worker | 14 个长期进程 |
| 内部线程 | 1 |
| 有界任务队列 | 最多 28 个在途股票任务 |
| 调度 | 重股票优先 |
| 查询 | 一个只读 SQL，合并 order/trade/cancel，按 code/channel/seq/etype 排序 |
| parser | Arrow，单线程 |
| 股票分片 | 每任务一只股票；结果按交易日原子提交 |
| Guard 内存 | `100G`；用户 cgroup `memory.high=120 GiB` |
| Watchdog | timeout 900 秒，check interval 30 秒，文件与 CPU 进度 |
| benchmark resume/cache | 禁用，全部运行使用新 output/scratch |
| 热目录 | 独占 `/tmp/open5m-cancel-phase.*`；退出时清理 |
| JIT 预热 | 无额外预热步骤 |

以上数值是实施默认值，本次通过不代表用户逐项批准了这些参数。

## 结果与证据位置

accepted RUN_ROOT：

```text
/home/wangly/hdd-store/outputs/sirui/open5m-cancel-phase-benchmark-20260630-16f3b1e20dd8-20260905T114244Z
```

该目录下：

```text
panel/run_manifest.json
panel/days/2026-06-30/factors.parquet
panel/days/2026-06-30/diagnostics.parquet
panel/days/2026-06-30/manifest.json
panel/days/2026-06-30/telemetry.json
panel/days/2026-06-30/COMPLETE.json
launcher.sh
launcher.pid
launcher.log
formal.log
progress.json
guard_manifest.path
guard_manifest.json
CANCEL_PHASE_BENCHMARK_RESULT.json
benchmark_comparison.json
evidence/SHA256SUMS
```

scratch：

```text
/home/wangly/hdd-store/scratch/sirui/open5m-cancel-phase-benchmark-20260630-16f3b1e20dd8-20260905T114244Z
```

scratch 保留且为空，无未登记 orphan；热目录已清理。launcher PID `3569038` 和业务重任务已退出。accepted RUN_ROOT 的 16 个证据文件均通过最终 `sha256sum --check`。

另外三次 RUN_ROOT 均保留，父目录同为 `/home/wangly/hdd-store/outputs/sirui/`：

```text
open5m-cancel-phase-benchmark-20260630-b55d89e2d1b3-20260905T113108Z
open5m-cancel-phase-benchmark-20260630-6257c2aa82ef-20260905T113259Z
open5m-cancel-phase-benchmark-20260630-db405a9cd117-20260905T113735Z
```

本地证据副本：[结果 JSON](2026-09-05-cancel-phase-benchmark-evidence/CANCEL_PHASE_BENCHMARK_RESULT.json)、[性能比较](2026-09-05-cancel-phase-benchmark-evidence/benchmark_comparison.json)。原始证据和 SHA-256 清单以服务器 RUN_ROOT 为准。

## 第二次验收的边界

计划 Task 11 明确规定：“人工批准必须是后续明确指令。单日 `<=60s`、用户查看报告或计划本身均不等同于批准。”

因此 Task 12 的 H1 真实运行及 Task 13 的 H1 最终验收尚未执行。尚无 H1 `daily_ic`、`period_summary`、真实评价 notebook、报告、`CANCEL_PHASE_2026H1_RESULT.json`、published RUN_ROOT、`RUN_SEAL.json` 或 `formal-results` 链接。合成测试和已实现的生成器不能作为这些真实产物的替代证据。

收到后续明确批准后，需复核 accepted business revision、完整日期合同、标签来源与可用性、无其他重任务以及独立 published output/scratch，再启动 H1。H1 结果只能表述为冻结定义在设计参考区间内的小规模有效性筛查，不能表述为盲样本、最终样本外确认或可交易性证明。

没有执行向 `wenjie` 的同步；单日阶段不生成 H1 封存标记。

# 交易日早盘自动冻结验收

## 运行范围

用户确认仅使用 wenjie 开展本次服务器验证，运行期间保留 wangly 的任务和旧检出，任务结束且无引用后再同步源码。本次不训练、不跑全历史，不改系统设置或 linger；冻结、停止和 kill 只针对本任务新建的测试 scope。

业务小样本在启动前选定如下：已有 `scripts/benchmark_doris_research_plan.py`，只用 `QueryPlan.for_research` 的 adaptive 模式；2026-06-30 单日，股票池 `000001`、`000002`、`000003`、`000004`、`000005`、`000006`，共 6 个股票代码，取 order/trade/cancel 当日 `[09:30,09:35)`。每页使用标准字段、单日条件和连续代码区间，解析 4 线程。每个股票消费后测试延迟 3 秒，确保可以在运行中冻结；测试覆盖冻结 210 秒。对照只比较确定性的科学输出 JSON，计时、代码 SHA 和运行状态保存在各自报告、guard manifest 中。单次运行上限 15 分钟。

## 版本与日历

- 日历与网关：`f31ffdd4927d51ab2c304137e227539eedf14ed7`，已推送并通过 `git ls-remote origin refs/heads/main` 核对。
- helper、guard、共享超时与验证入口：`696d26003930549f5d2b761ed15886150b42e524`，已推送并核对。六场景集成在最终实现上复验。
- 默认本地控制日志与 systemd 探测前等待：`c5353d9b9aa783e162d7226b99a4881d64edef46`，已推送并核对；最终 Linux 回归和业务冻结样本基于该 SHA。
- 操作文档：`991ad771953f305be998152e98e426736e107d85`，已推送并核对。

日历只从沪深交易所年度公告录入，运行时判断执行当天和未来日期。2025 年用于历史交叉核对，2026 年已覆盖全年。未录入年份按每个工作日交易处理并警告。本次未取得可核验的 2027 年沪深年度公告，不录入推测休市日；新年度公告发布后按操作文档更新并分发。

官方来源：[上交所 2025](https://www.sse.com.cn/disclosure/announcement/general/c/c_20241223_10767108.shtml)、[深交所 2025](https://www.szse.cn/disclosure/notice/t20241223_611283.html)、[上交所 2026](https://www.sse.com.cn/disclosure/announcement/general/c/c_20251222_10802507.shtml)、[深交所 2026](https://www.szse.cn/disclosure/notice/t20251222_618087.html)。2025-01-02 至 2026-06-30 与已验收的 `open5m_calibration_dates_full_2024_2026q2_v1.txt` 逐日比对，双方均为 **359 日，差异集合为空**；提示词中的 354 不是该文件当前的数量。本次没有为日历发 Doris SQL。

## 只读盘点

2026-10-09 19:39 北京时间快照；完整命令、进程参数、工作目录、映射及文件引用见 [wenjie 清单](2026-10-09-trading-window-freeze-evidence/wenjie-inventory.json) 和 [wangly 清单](2026-10-09-trading-window-freeze-evidence/wangly-inventory.json)。

| 账户 | guard scope | 状态与启动时间 | 看门狗 | 冻结预约 |
| --- | --- | --- | --- | --- |
| wenjie | `guard-guard_oom_20260717T093947Z-c807687bf901-guard-oom-1424815e.scope` | failed；2026-07-17 17:39:47；ControlGroup 为空 | 历史 guard 已退出，无法从存活进程确认；sentinel 的 `--timeout 600` 是退出后等待 release 的预算 | 无 `trading-*` timer 或 unit file |
| wangly | `guard-gc-analysis-optimized-01c7e85b-6a45e440.scope` | active/running；2026-10-09 19:04:50；`frozen 0` | 7200 秒，检查间隔 30 秒，监控 progress.json 并启用 cgroup CPU 进度 | 无 `trading-*` timer 或 unit file |

wenjie 历史失败 scope 的业务命令为内存分配 OOM 测试：`python -c "import time; chunks=[]; while True: ...bytearray(16 * 1024 * 1024)..."`，完整原参数见清单。没有清理该历史 unit。

wangly guard 命令参数是 `--name gc-analysis-optimized-01c7e85b --memory-max 100G --lock-name heavy_task --watchdog-timeout 7200 --watchdog-check-interval 30 --watchdog-path <run-root>/progress.json --watchdog-cpu-progress`；业务命令为 `python scripts/run_grouped_calibration_precheck_analysis.py --run-root <run-root> --config 因子/algobench/configs/grouped_calibration_precheck_szse_601_v1.yaml --revision 01c7e85b812f94605ccfca32a641f56ad6354008 --acceptance <run-root>/performance/analysis-optimized-acceptance.json`，其中 run-root 是 `/home/wangly/hdd-store/outputs/sirui/published/grouped-calibration-precheck/szse-601d-01c7e85b-p8-20261008T174326Z`。运行 guard PID 410352、业务主进程 PID 410459 及 worker 均引用 `/home/wangly/src/sirui-quant-research`，所以运行期间保留该检出 `05fae1d155e53fd8e4fc943447f15c711bd1fec5`。任务结束后的只读复查和同步见证据目录的 wangly-final-inventory.json、wangly-sync-final-code.json。

## 本地与服务器验证

Windows 使用 `scripts/run_windows_pytest.py` 的独立无窗口进程，明确指定 5 个文件：`test_run_guarded.py`、`test_trading_freeze.py`、`test_trading_window.py`、`test_doris_io.py`、`test_bounded_page_io.py`。结果 **124 passed, 6 skipped**，日志保存在本任务证据目录。覆盖交易日、周末、公告休市日、未知年份、窗口边界、启动等待、mysql 排空/TERM/KILL、冻结未完成、解冻幂等、看门狗暂停/恢复、嵌套区间合并、重复定时器命令和冻结态清理。

wenjie 在已发布版本上运行同一批文件，通过资源 guard：`--memory-max 2G --cpu-quota 400% --watchdog-timeout 120 --watchdog-check-interval 5`，结果 **130 passed**。manifest：`/home/wenjie/hdd-store/outputs/sirui/algobench/reports/guard/twf-linux-final_20261009T121652Z_485da77b50064b4d989c0dd1a92ee923.json`。

最终服务器集成入口：`python scripts/validate_trading_window_integration.py --output /home/wenjie/hdd-store/outputs/sirui/trading-window-freeze-20261009T120200Z/final-integration`，2026-10-09 20:20:32–20:22:12 北京时间执行。未设置 `SIRUI_GUARD_RUNTIME_ROOT`，验证默认控制日志确实位于本地 `/run/user/1005/sirui-trading-events`；输出、日志及 manifest 指针留在 S3。每个 case 使用唯一 scope、锁名和测试覆盖时间，真实早盘窗口检查仍生效。

| 场景 | 冻结前后相隔 2 秒的 usage_usec | 结果 |
| --- | --- | --- |
| CPU 命令 | 3594507 → 3594507 | 解冻后继续，预设退出码 7；冻结 10.000 秒，8 秒看门狗未误触发 |
| 在途 mysql 模拟进程 | 9604681 → 9604681 | `comm=mysql`，忽略 TERM；helper 等待测试排空期限后 TERM、5 秒后 KILL，再冻结；业务退出码 7 |
| 冻结后 SIGKILL guard | 3710252 → 3710252 | guard 返回 -9；独立定时器解冻，业务/sentinel 退出，helper 记录 scope_missing 并清理定时器 |
| 冻结后 systemctl stop | 4675971 → 4675971 | stop 返回 0，scope 无存活进程；guard 返回 4，表示 scope 被外部停止 |
| 冻结后 cgroup.kill | 3814906 → 3814906 | 写入成功，scope 无存活进程；guard 返回 4 |
| 嵌套 guard | 103983 → 103983 | 外层、内层退出码均为 7，各自冻结区间约 10 秒，看门狗恢复计时 |

所有 case 结束后，其 `trading-*` timer 清单均为空。完整命令、scope 路径、manifest 内容和清理结果见 [wenjie 测试证据](2026-10-09-trading-window-freeze-evidence/wenjie-tests.json)，helper 事件见 [控制日志](2026-10-09-trading-window-freeze-evidence/helper-journals.json)。SIGKILL guard 无法写最终 manifest，使用独立 helper 日志和测试控制器的退出/清理记录作证据。stop/kill 的 manifest 指针及日志留在 `final-integration` 目录。

`systemd-analyze calendar --iterations=2 'Mon..Fri 08:50:00 Asia/Shanghai'` 和对应 09:35 表达式均返回 0；下一次分别为 2026-10-12 08:50、09:35，第二次为 2026-10-13 同时刻。重复表达式验收与测试覆盖的真实定时触发分别记录在测试证据中。

嵌套 guard 的用户 systemd scope 在 `app.slice` 下各自创建，不假定内层业务自然属于外层 cgroup。每层建立自己的定时器，继承祖先控制日志；运行时间时钟合并重叠区间，避免重复扣时。独立用户 systemd 服务执行冻结/解冻，因此位于外层 scope 内的内层 guard 暂停时，定时器仍可操作其业务 scope。

本地完整命令：

```powershell
python scripts/run_windows_pytest.py --log .artifacts/trading-window-final-20261009-2.log --timeout 300 -- 因子/algobench/tests/test_run_guarded.py 因子/algobench/tests/test_trading_freeze.py lv2_snapshot_workspace/tests/test_trading_window.py lv2_snapshot_workspace/tests/test_doris_io.py lv2_snapshot_workspace/tests/test_bounded_page_io.py -q --tb=short
```

wenjie 激活环境后运行 `python scripts/run_guarded.py --name twf-linux-final --memory-max 2G --cpu-quota 400% --watchdog-timeout 120 --watchdog-check-interval 5 --log <output-root>/linux-final.log --manifest-out <output-root>/linux-final.pointer -- python -m pytest`，pytest 后接上述同一组文件和 `-q --tb=short`。`output-root` 是 `/home/wenjie/hdd-store/outputs/sirui/trading-window-freeze-20261009T120200Z`；线程环境 `OMP_NUM_THREADS`、`OPENBLAS_NUM_THREADS`、`MKL_NUM_THREADS`、`NUMEXPR_NUM_THREADS` 均为 1。wangly 仅运行只读盘点及 Git 同步，没有业务或集成测试命令。

## 业务小样本结果

对照和冻结运行各发 3 条查询、读取 20171 行，退出码均为 0；选择的股票池为 6 个代码，每个表实际返回数据的代码数为 4。科学输出包含原始行与解析事件的确定性多集摘要，与计时遥测分开保存。两个科学输出各为 2117 字节，逐字节一致，SHA-256 为 `12363492921bf0c8589a6980ba53d37f8a0c53c2e5abcc24b2560a005bbc0147`。

| 运行 | 代码 SHA | 流水线墙钟 | guard 墙钟 | 冻结 | 扣除冻结的 guard 墙钟 |
| --- | --- | --- | --- | --- | --- |
| 对照 | `696d2600` | 18.219 秒 | 21.023 秒 | 0 秒 | 21.023 秒 |
| 冻结 | `c5353d9b` | 226.843 秒 | 229.299 秒 | 210.009 秒 | 19.290 秒 |

对照与冻结版本之间仅有 guard 控制日志和启动等待修正，科学计算路径相同。冻结时看门狗预算为 120 秒，解冻进度来源为 `trading_window_thaw`，未触发看门狗；两次均无 scope 内存事件增量。测试覆盖计划时间为 2026-10-09 20:17:21.784795 / 20:20:51.784795 北京时间，manifest 明确记录 `test_override`。业务使用本地热运行目录 `/tmp/wenjie-trading-window-20261009T120200Z/runtime`，没有修改服务器默认设置。

业务命令是 `python scripts/benchmark_doris_research_plan.py --date 2026-06-30 --codes 000001 000002 000003 000004 000005 000006 --modes adaptive --test-step-delay-seconds 3 --output <output-root>/business-final.json --science-output <output-root>/science-final.json`。guard 参数为 `--name twf-business-final --memory-max 2G --cpu-quota 400% --lock-name twf-business --watchdog-timeout 120 --watchdog-check-interval 5 --watchdog-cpu-progress --trading-test-window <上述计划时间>`；对照使用 `--trading-window off`。

对照 manifest：`/home/wenjie/hdd-store/outputs/sirui/algobench/reports/guard/twf-business-baseline_20261009T120639Z_cd7f8512ba6b46dd9a77e29892075511.json`。冻结 manifest：`/home/wenjie/hdd-store/outputs/sirui/algobench/reports/guard/twf-business-final_20261009T121711Z_64830708821f4e56920264b07a18e157.json`。完整报告、摘要、manifest 副本见 [业务对比证据](2026-10-09-trading-window-freeze-evidence/business-comparison.json)，服务器原始文件和比较记录位于上述 output-root。

## 内部超时排查

| 位置 | 解冻后的影响 | 处理 |
| --- | --- | --- |
| `run_guarded.ProgressWatchdog` | 45 分钟空闲与 CPU 无增量可能误杀任务 | 冻结时跳过 watchdog 与 CPU 判定；解冻 mark；嵌套 guard 使用继承的暂停日志和合并区间时钟 |
| `run_guarded` scope 发现、ready 等待、ManagedProcess 等待 | guard 自身被外层冻结时，短截止时间可能失效 | 用运行时间时钟；进程等待分片检查，保留清理路径的墙钟上限 |
| `_guard_sentinel` start 30 秒、release 600 秒 | 冻结跨过握手等待会退出 | 使用运行时间；业务结束且 guard PID 消失时不再等待 release |
| `snapshot.bounded_page_io` 查询 Timer | 冻结后 timer 会立刻触发 120 秒预算 | 用 ActiveTimer；仍保留查询硬预算及 mysql 排空 |
| `snapshot.scheduler` | monotonic 用于 checkpoint 发布间隔；time.time 用于提交、worker 起止证据；join(1) 和 heartbeat wait 用于通知/退出 | 未发现把时钟跳变当业务超时的截止时间；冻结会扩大原有计时证据，未更改原字段语义 |
| ML development controller | `child.wait(timeout=30)` 捕获后继续轮询；wall_seconds 包含冻结 | 不会据此宣判失败；墙钟证据仍含冻结，研究代码未修改 |
| ML `resource_scheduler` | 心跳间隔、重试退避、耗时记录使用 monotonic；`wait(timeout=poll_seconds)` 返回后继续；worker 死亡宽限仅在 PID 已消失时生效 | 存活 worker 不会因冻结超时；解冻后重试可能立即到期，耗时仍含冻结；研究调度器未修改 |
| ML `stage_runtime` | 单元 wall_seconds、ETA 与输出大小扫描间隔使用 monotonic | 未发现失败截止时间；冻结会抬高耗时与 ETA，解冻时可触发一次大小扫描；计时遥测未修改 |
| `benchmark_intraday_ml_compute` | `subprocess.run` 的 per-task 300 秒、context 600 秒可在解冻后超时 | 研究入口残留风险，未改变研究预算 |
| `benchmark_doris_research_plan` 与 page-processing benchmark | 720 秒墙钟截止时间可被真实 45 分钟冻结跨过 | 本次小样本冻结约 210 秒，验证限定于该范围；研究 deadline 未迁移 |

## 状态与风险

本地实现、文档提交与 GitHub 推送已核对。两台均已同步最终实现代码 `c5353d9b`：wangly 于 20:18 复查时任务已结束，检出干净且无运行引用，随后安全快进；wenjie 完成全部业务和集成验证，wangly 没有开展业务或集成计算。同步使用 `git fetch origin main`、确认目标 commit 为远端祖先、`git merge --ff-only <目标完整 SHA>`，保留账户原有 Git 传输配置；前后状态见证据目录的 `*-sync-final-code.json`。报告发布后以报告 commit 再验收两台 main，发布回执另存本地 `.artifacts/trading-window-final-sync-<account>.json`，最终答复记录实际 SHA。

未完成的验证边界：没有在真实 08:50–09:35 运行测试，真实 45 分钟冻结未实测；2700 秒时钟跳变由单元测试覆盖。D 状态导致的冻结未完成采用假 cgroup 测试，没有制造真实 S3FS 故障；没有 GPU 计算或显存保持验证。没有调整 Linger=no，最后登录会话结束后用户 systemd 管理器的生命周期仍由现有系统设置决定。缺失新年度公告时采用工作日保守冻结；研究入口自身的墙钟截止时间和 ETA 保留上述风险。POSIX fallback 的解冻依赖 guard 存活；独立 systemd 解冻保证适用于标准 systemd 模式。

证据文件内容校验见 [SHA256SUMS](2026-10-09-trading-window-freeze-evidence/SHA256SUMS)，只涵盖该目录内的验收材料。

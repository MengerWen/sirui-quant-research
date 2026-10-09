# 早盘自动冻结容错验收

本轮补充 guard 线程兜底、外部解冻观察和计时上限。业务运行状态为 **未启动**；只在 wenjie 上运行资源受限的合成测试，未查 Doris、未训练、未跑业务流水线。没有修改系统设置或 linger，没有操作其他任务的 scope。上一轮验收报告保留原结论。

## 代码与分发

| SHA | 内容 |
| --- | --- |
| `2542199649f0624c730470e97078f4d0e01fdde2` | 基础解释器隔离、helper 开始事件、guard 冻结/解冻线程兜底和重试 |
| `81f32dc37ccb1293648412940b41fcf3f1376b58` | 请求状态观察、计划解冻和计时上限、并发区间合并、合成验收入口 |
| `ac5634bb89b4837de82d868cdf65febc251730db` | 操作说明和带日志路径的手动解冻命令 |
| `64af5cf9170bd73e7743e8c39ce0dba9ec3d8bf3` | 合成探针使用独立多行 Python 程序，实际子进程验证 |
| `67c5376cdef0d139eae90c95940cf581b5011d28` | 分别采样的时钟字段验证 |
| `49c000772e5c4a3448517739f6e94cdfb4cf3cc3` | 验收入口等待 timer service 注册后读取 ExecStart |
| `d2f6004e445e3b24d9de80f4919bed77b2a9a58f` | guard 事件保留公共时间、排空和时长元数据，兼容原有事件读取契约 |
| `2f93e708bd492c9afd57771a322837ec6cc3143f` | 长资源轮询等待中的交易控制检查、按失败时刻计算重试延迟 |

以上均在 main 独立提交、推送，并逐次用 `git ls-remote origin refs/heads/main` 核对。最终服务器集成与 Linux 回归使用 `2f93e708`。只暂存本任务文件，保留 open5m_330 等其他任务的未提交修改。

guard 和 helper 仍只依赖标准库。定时器和立即冻结服务调用解析后的基础解释器加 `-I`；路径不存在、不可执行或仍含 hdd-store 时，guard 拒绝启动并在 manifest 中记录实际路径。helper 在 scope 解析和 mysql 排空之前写 `freeze_started`。交易日的兜底检查点为 08:52、08:57 和 09:36，失败重试间隔 30 秒；没有本机制区间的手动冻结不被解冻，已结束的当天区间不再次冻结。

冻结和解冻使用独立线程调用同一套 helper 函数，不另起 Python 进程，内存监控继续轮询。较长的资源采样等待中，交易控制仍每秒检查，资源采样间隔保持配置；失败后的下一次尝试从失败时刻加 30 秒计算。mysql 排空时限、TERM/KILL 间隔、08:58 未完成提示、定时器命名、交易日判断、窗口内启动等待和冻结态停止路径保持原契约。重复 helper 的 append-only 事件通过单次 O_APPEND 写入，区间合并后只扣一次。观察和兜底事件保留原有公共元数据；没有排空操作的事件使用空的 seen/terminated/killed 列表。

`cgroup.freeze=0` 且机制区间未结束时，guard 追加 `source=guard` 的 `thaw_observed`。判断不使用 `cgroup.events` 的 frozen 值。冻结请求写入 1 后再记录 `freeze_requested`，避免 guard 在写入前误记解冻。请求仍为 1 的 `freeze_incomplete` 不触发观察解冻。观察覆盖跨日和休市日。

helper 冻结事件记录 `planned_thaw_at` 和 `pause_grace_seconds`。共享计时最多扣到计划解冻加 15 分钟，旧日志最多扣到开始加 60 分钟；迟到的结束事件不会让已恢复的计时倒退。guard manifest 的已确认冻结区间使用实际结束时间，原有资源字段语义保持不变。计时上限不负责实际解冻。

## 本地验证

Windows 均使用 `scripts/run_windows_pytest.py` 的独立无窗口进程，明确选择文件。完整回归命令：

```powershell
python scripts/run_windows_pytest.py --log .artifacts/trading-hardening-latency-final-20261009.log --timeout 300 -- 因子/algobench/tests/test_run_guarded.py 因子/algobench/tests/test_trading_freeze.py 因子/algobench/tests/test_trading_window_hardening.py lv2_snapshot_workspace/tests/test_trading_window.py lv2_snapshot_workspace/tests/test_doris_io.py lv2_snapshot_workspace/tests/test_bounded_page_io.py -q --tb=short
```

最终完整回归 **153 passed, 6 skipped**；新增测试文件的针对性回归 **28 passed**。第一处容错批次为 **141 passed, 6 skipped**，第二处为 **151 passed, 6 skipped**，以随附日志为准。覆盖两个冻结检查点、健康 helper、休市日、已结束区间、解冻所有权、重试、请求状态观察、旧日志和计划上限、并发 helper、跨日、迟到事件、基础解释器拒绝和 `-I` 命令构造，以及 60 秒资源轮询内的 08:52 检查点。

日志及独立进程 PID、退出码、控制台隔离记录见 [证据目录](2026-10-09-trading-window-freeze-hardening-evidence/)。

## wenjie 服务器验收

初始只读盘点：两台均为 `6bd5d8dd`、main、检出干净、无运行引用及 `trading-*` timer。wenjie 留有历史 failed OOM scope，ControlGroup 为空且无存活进程，未操作该 unit。基础解释器解析为 `/usr/bin/python3.14`，可执行且 `stat -fc %T` 为 ext2/ext3，不是 hdd-store 的 fuseblk。清单见 `initial-wenjie.json`、`initial-wangly.json`、`previous-log-cleanup.json`。

测试前重新检查检出、进程引用、真实早盘窗口与远端目标版本，再快进到 `2f93e708`。操作命令使用 `cd /home/wenjie/src/sirui-quant-research`、`source scripts/server-env.sh`；四个原生线程环境变量均为 1。测试 hot root 为 `/tmp/wenjie-trading-hardening-20261009T135300Z`，属主 wenjie、权限 700；scratch 位于其下，未设置 `SIRUI_GUARD_RUNTIME_ROOT`，控制日志使用默认 `/run/user/1005/sirui-trading-events`。临时文件限制为 `ulimit -f 32768`。

持久证据根目录：`/home/wenjie/hdd-store/outputs/sirui/trading-window-hardening-20261009T135300Z`。准确命令保存在随附 `server-test-command.sh`。新增场景在 2026-10-09 21:52:10–21:54:01 北京时间执行，原有场景在 21:54:01–21:55:36 执行，均避开真实早盘窗口。

Linux 对同一批 6 个文件运行 `python -m pytest ... -q --tb=short`，通过 guard 设置 `--memory-max 2G --cpu-quota 400% --watchdog-timeout 120 --watchdog-check-interval 5`：**159 passed in 5.26s**。manifest：`/home/wenjie/hdd-store/outputs/sirui/algobench/reports/guard/twfh-linux-tests_20261009T135156Z_4ee99367cbb34d3e847886a536586ede.json`。

新增集成命令：`python scripts/validate_trading_window_hardening.py --output <hot-root>/hardening`。仅创建 `guard-twfh-*` 测试 scope，测试覆盖的检查点为冻结加 2 秒、加 4 秒、解冻加 2 秒，重试间隔 2 秒；跳过的定时器和缩短的上限均记录在 manifest。每个正常子进程 CPU 预算 18 秒、scope 内存上限 128M。

| 场景 | 冻结状态相隔 2 秒的 usage_usec | 结果 |
| --- | --- | --- |
| 冻结定时器缺失 | 6721098 → 6721098 | `guard_backup` 冻结，定时器解冻，任务退出 0 |
| 解冻定时器缺失 | 4400498 → 4400498 | `guard_backup` 解冻，任务退出 0 |
| 直接 systemctl thaw | 4187038 → 4187038 | 出现 `thaw_observed`；随后约 1 秒内 active_monotonic 增长 1.0279 秒；兜底尝试为空，任务退出 0 |
| SIGKILL guard 后手动 thaw | 4226464 → 4226464 | guard 返回 -9，无结束事件；覆盖解冻加 3 秒的上限后，探针计时增长 0.4500 秒；scope 完成退出 |

service 实际 `ExecStart` 包含 `/usr/bin/python3.14 -I`，完整输出见 [wenjie 集成证据](2026-10-09-trading-window-freeze-hardening-evidence/wenjie-hardening.json)。其中同时保存覆盖时间、helper 事件、时钟采样、manifest 路径及副本。guard 被 SIGKILL 的场景没有最终 guard manifest，以 helper 计划事件、探针和控制器记录验收。

原有六场景回归命令：`python scripts/validate_trading_window_integration.py --output <hot-root>/original`，六项全部通过。CPU/mysql/nested 为预设退出码 7；guard SIGKILL 为 -9；冻结态 stop、cgroup.kill 为外部停止后的 guard 退出码 4。stop 返回 0，kill 清空 scope；两者均无存活进程。六项冻结状态的 CPU 计数分别为 4457510、10588360、4246601、4666067、4826884、139049，相隔 2 秒均保持不变。重复 Mon..Fri 表达式由 systemd-analyze calendar 核对，下两次为 2026-10-12、2026-10-13 的 08:50 / 09:35。完整原有结果、manifest 副本和独立 helper 日志也保存在 wenjie-hardening.json。

测试控制器只清理各自创建的 scope 和对应定时器。guard 被 SIGKILL 且跳过解冻定时器的场景，由控制器在 scope 结束后显式清理定时器。所有场景的剩余 timer 清单为空。没有对其他任务预约冻结。

上一轮 `/run/user/1005/sirui-trading-events` 的 7 个日志，逐一验证不是符号链接、属主正确、对应 unit 为 `LoadState=not-found`、ControlGroup 为空，再核对内容 SHA-256 并删除。完整路径和逐项结果见 [删除清单](2026-10-09-trading-window-freeze-hardening-evidence/previous-log-cleanup.json)。本轮新日志作为验收材料保留。

## 2027 日历与剩余风险

2026-10-09 检索沪深官方年度公告及[上交所休市安排目录](https://www.sse.com.cn/disclosure/dealinstruc/closed/list/)，未找到可核验的 2027 年公告。可核验年度安排仍为 [上交所 2026](https://www.sse.com.cn/disclosure/announcement/general/c/c_20251222_10802507.shtml) 和 [深交所 2026](https://www.szse.cn/disclosure/notice/t20251222_618087.html)。检索和获取状态见 `calendar-2027-check.json`。**2027 官方休市日录入未完成**，没有把推测日期写入日历；现有规则继续把未知年份的工作日当作交易日并警告，周末仍休市。

兜底需要 guard 运行；guard 自身被外层 scope 冻结或阻塞时，线程兜底也会暂停，仍依赖独立 systemd 定时器。guard 已死且独立 systemd 解冻也未执行时，上限只恢复计时，不能解除实际冻结。没有修改 Linger=no，用户管理器生命周期仍由现有设置决定。没有实测真实 45 分钟早盘、GPU 显存保持或真实 S3FS D 状态；这些延续上一轮适用边界。显式 runtime root 应选本地文件系统，控制日志不可读会影响观察和兜底。各研究入口自身的墙钟 deadline 尚未迁移，本轮没有启动业务验证。

## 最终状态

本地代码、文档提交及 GitHub 推送均已逐项核对。两台服务器均已同步代码 SHA `2f93e708bd492c9afd57771a322837ec6cc3143f`：main、检出干净、无运行引用、无 `trading-*` 定时器；基础解释器为 ext4 上的 `/usr/bin/python3.14`，隔离启动不读取 hdd-store。回执见 `code-sync-wenjie.json` 和 `code-sync-wangly.json`。报告和证据单独提交；报告提交自身的最终 SHA 与同步回执另存本地 `.artifacts/trading-hardening-final-sync-<account>.json`，最终答复记录实际结果。业务运行为 **未启动**。

随附 [SHA256SUMS](2026-10-09-trading-window-freeze-hardening-evidence/SHA256SUMS) 校验该证据目录文件，使用局部 `.gitattributes` 保留原始字节。

# sirui_guard

A3 的独立 guard 入口。正式运行需要 Linux cgroup v2 和用户 systemd，二进制内置交易日历，运行时直接启动业务命令和原生辅助进程。

## 构建与离线验收

```sh
build="$PWD/.local-build/sirui-guard"
mkdir -p "$build/tmp"
export TMPDIR="$build/tmp" TMP="$build/tmp" TEMP="$build/tmp"
cmake -S lv2_snapshot_workspace/native/sirui_guard -B "$build" -DCMAKE_BUILD_TYPE=Release \
  -DGUARD_ORACLE_PYTHON=/usr/bin/python3
cmake --build "$build" --parallel 2
ctest --test-dir "$build" --output-on-failure
ldd "$build/sirui_guard"
```

也可在本目录执行 `make test`。构建以本仓库的 `trading_holidays.json`、`trading_window_core.hpp`、`append_jsonl.cpp` 和 nlohmann JSON 头文件为输入。交易日历更新后重新构建二进制。Linux 可用 `cmake --install … --prefix …` 安装。生产构建可以设置 `-DBUILD_TESTING=OFF`。构建环境没有 Git 时，可通过 `-DGUARD_SOURCE_REVISION=<完整提交号>` 给收据记录源码版本。

`native-contract` 从空 `PATH` 启动二进制，覆盖参数隔离、额度、日历、锁、并发 JSONL 写入和冻结计时。在 Linux 上还运行真实子进程，检查 sentinel 的就绪、启动、退出和释放、慢速控制台以及合成 cgroup 文件的资源计数与终止判定。Windows 可以构建并运行离线合同测试。

配置时显式传入 `-DGUARD_ORACLE_PYTHON=/absolute/path/to/python3` 可启用 `frozen-python-contract`。A3 的参考版本为 `f9a2335dadce1fccc28468ba7ad60ab28b92233a` 中的 `scripts/run_guarded.py`、`scripts/_guard_sentinel.py`、`scripts/_trading_window.py` 及其交易日历模块。测试对照窗口、锁竞争、scope 和定时器参数。在 Linux 上还对照 sentinel 启动门、超时、退出状态、OOM 优先级、冻结计时及 scope 消失时的事件和清理命令。Python 只由参考测试使用。C++ 对照进程使用空 `PATH`，scope 消失试验的 `PATH` 仅包含测试用的 `systemctl`。

在隔离的 Linux 测试账户和已配置内存限额的 user slice 内，可启用 `-DGUARD_SYSTEMD_TEST=ON`，以 `ctest -R systemd-contract` 验证 1 核、64 MiB scope。它覆盖实际额度、业务退出、看门狗、OOM、信号清理、真实定时冻结与解冻、缺失定时器的兜底，以及显式 fallback 的 POSIX 进程组暂停与恢复。可给 CTest 提供只包含 `systemctl` 和 `systemd-run` 的 `PATH`。

## B2 / B3 调用

```sh
/opt/sirui/bin/sirui_guard run \
  --name b2-szse344 \
  --cpu-quota 1600% --memory-max 100G --memory-high 90G --memory-swap-max 0 \
  --manifest-out /absolute/run/guard.pointer --log /absolute/run/guard.log \
  --watchdog-path /absolute/run/progress.json --watchdog-cpu-progress \
  -- /absolute/bin/szse344_driver --date YYYY-MM-DD
```

- B2 与 B3 使用同一 `SIRUI_SCRATCH_ROOT` 和默认锁名 `heavy_task`，以便与原 Python guard 互斥。到账户正式调度器分配较小 CPU 预算时，传对应的 `--cpu-quota`。该值上限为 `1600%`，内存硬限上限为 `100G`，swap 只接受 `0`。缺省值为这三项上限。旧版 `--name … -- COMMAND …` 可直接作为参数传给二进制，`run` 可省略。
- 正式额度沿用 user slice 的内存准入。申请 `100G` 时，父 slice 的有效 `memory.high` / `memory.max` 至少为 120 GiB，留出 20 GiB 余量。scope 会在释放 sentinel 的启动门前回读 CPU、内存硬限和 swap 额度。
- `--manifest-out` 是一行 UTF-8 路径。实际 JSON 收据写入 `$SIRUI_OUTPUT_ROOT/algobench/reports/guard/`。调用方读取指针再打开收据，其中包含业务退出码、guard 退出码、资源计数、看门狗、交易窗口、业务计时及清理状态。已有指针或日志路径会被拒绝，请按轮次使用不同路径。
- `--watchdog-timeout` 默认为 7200 秒，`--watchdog-check-interval` 默认为 60 秒。`--log` 落盘完整业务输出并尽量同步转发，控制台积压时以落盘日志为准。输出可记录看门狗进度。可重复传 `--watchdog-path`，也可用 `--watchdog-cpu-progress` 按 cgroup CPU 增量记录进度，默认阈值为 `--watchdog-cpu-min-delta-seconds 1`。无进展终止返回 124。资源违规或 guard 内部故障返回 4。参数、预检或 systemd 探测失败返回 2。锁忙返回 3。其余正常完成的运行透传业务退出码。业务也可返回相同数字，需结合收据判读。
- 默认 `--trading-window freeze`。交易日北京时间 08:50–09:35 等待启动，运行中的 scope 由独立定时器冻结和解冻。guard 同时检查定时器是否缺失或卡住，并记录兜底动作。交易事件日志沿用 `SIRUI_TRADING_EVENT_LOGS` 交接给子进程。`--trading-window off` 保留显式关闭选项。`--trading-test-window FREEZE_ISO THAW_ISO` 及其 drain、skip-timer、pause-grace 选项只用于有界测试。
- 将可执行文件安装在 `hdd-store` 之外的稳定路径。也可用 `--helper-binary /absolute/path/to/sirui_guard` 指定供 systemd 定时器和 sentinel 执行的同版本二进制。冻结和解冻服务使用该路径独立运行。启用冻结时，guard 拒绝解析后仍位于 `hdd-store` 的辅助程序。
- `--allow-fallback` 沿用旧版显式应急开关。只有 systemd 探测失败时进入 fallback，仍需先通过父 cgroup 预检。fallback 用 POSIX 进程组暂停和恢复，以采样的业务主进程 RSS 作为停止条件，阈值为 `--fallback-kill-gib`（默认 90）与 `--memory-max` 中更小的一项。正式 B2/B3 调用保持 systemd 模式。
- 从研究仓库内调用时，未设置的 `SIRUI_SCRATCH_ROOT` 和 `SIRUI_OUTPUT_ROOT` 沿用仓库 `.local-output` 下的默认目录。独立部署时显式设置这两个环境变量以共享锁和收据位置。`SIRUI_GUARD_RUNTIME_ROOT` 可指定握手目录及交易日志根。未指定时，握手文件在 scratch，Linux 交易日志在 `$XDG_RUNTIME_DIR/sirui-trading-events` 或相应的 `/run/user/<uid>`。

## 检查与运维动作

```sh
sirui_guard --name b3-plan --dry-run -- /absolute/bin/calibration_driver
sirui_guard window --at 2026-11-24T08:50:00+08:00
sirui_guard lock-status --lock-name heavy_task
sirui_guard thaw --unit guard-verified-unit.scope --log /absolute/run/trading-events/guard-verified-unit.scope.jsonl
```

`--dry-run` 只打印 scope、sentinel 和定时器的 argv 计划。它不启动业务、调用 systemd 或获取 guard 锁。锁状态命令试取同一文件锁后立即释放，结果为 `available` 或 `busy`，调用方启动业务时仍应通过 guard 原子取锁。`freeze` 和 `thaw` 仅接受 `guard-*.scope`。使用收据中的 `scope_unit` 和 `trading_window.helper_event_log` 核对实际目标。

## 复用与证据范围

- `trading_window::evaluate` 和 `day_status` 提供交易日、休市和窗口判定。独立入口沿用这些函数，守护代码实现等待、systemd 定时器和 cgroup 控制。
- `sirui_jsonl_append` 直接编入二进制，沿用现有旁路文件锁和追加顺序，供并发 freeze/thaw 进程共写日志。各次运行的 JSON 收据及指针在共享 guard 锁内同目录提交。S3FS 沿用旧版的存在性检查及 rename 发布方式。
- `scripts/run_guarded.py`、`scripts/_guard_sentinel.py`、`scripts/_trading_window.py` 和现有 guard、交易窗口硬化测试作为冻结参考。A3 的独立入口供下游接入，调用方脚本由对应节点迁移。

## 2026-11-24 本地验收

- Debian 12 / GNU C++ 12.2 / systemd 252，WSL2 临时测试环境。空 `PATH` 原生自测、冻结 Python 对照和真实 systemd scope 测试通过。真实 64 MiB scope 触发 cgroup OOM，guard 返回 4，业务退出记录为 137。定时器和缺失定时器的兜底各记录一次约 6 秒的冻结。
- `BUILD_TESTING=OFF` 独立 Release 构建通过。`ldd` 无 `libpython`。仅提供 systemd 工具的 `PATH` 上执行默认额度探针，实读 `cpu.max=1600000 100000`、`memory.max=107374182400`、`memory.swap.max=0`。原生入口与冻结 Python 入口均透传业务退出码 17，收据字段结构和计时边界一致。重复使用收据指针返回 2，原收据和指针的字节保持一致。
- 以上运行使用短命令、合成负载及本地 user slice。构建、测试日志和临时工具保存在工单 worktree 的 `.local-build/`，用于总指挥官复核，合入后随 worktree 回收。

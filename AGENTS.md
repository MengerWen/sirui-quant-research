## 公司服务器、Doris、环境与代码分发

在公司服务器上运行计算、查询 Doris，或涉及代码位置、GitHub 分发、服务器同步、归档、清理时，执行根目录 [AGENT.md](AGENT.md)；激活/部署服务器 Python 环境及核对双机 `run_guarded.py` / partial clone / S3FS 暗礁时，执行 [服务器环境规约](docs/agents/server-environment.md)。

## 自动化研究与人机协作

日常研究默认直接在对话中按需派活探索；仅当组建批量并发/跨夜调度、挂无人值守 Watchdog、执行冷启动对抗审计或核对生产端质量门禁与会话回收时，执行 [自动化研究与协作规约](docs/agents/autonomous-research-sop.md)。

## 研究方法、数据口径与 PIT 契约

- 立项写 wave_spec、派发写码前盲审或评判回测口径前，逐条核对 [沪深 T0 研究硬不变量标尺](docs/agents/hard-invariants.md)。
- 制定实验方案、按需取数、撰写回测评估或起草执行 prompt 前，执行 [研究方法与口径规约](docs/agents/research-conventions.md)。
- 构造特征、标签、盘口撮合、行业中性化或接入沪深/Doris/米筐数据时，核对 [长期数据口径与 PIT 契约清单](docs/agents/data-contracts.md)。

## 存储生命周期

编写存储计划、修改产物写入、验收、恢复或清理前，执行 [存储生命周期规约](docs/agents/storage-lifecycle.md)；Windows 本地产物与 WSL2 自净见 [Windows 本地产物入口](docs/agents/local-artifacts.md)；本机盘位与 NDA 边界见 `~/.agents/docs/storage-governance.md`。

## 代码复用、效率与正式运行

- 新增自研重计算内核/高频热循环、迁移既有 Python 重算入口或接手跨任务公共实现时，执行 [C++ 迁移与跨任务复用规约](docs/agents/cpp-migration.md)（CLI、胶水脚本、轻台账与低频研究探针按可维护性选型，豁免强制 C++）。
- 新写或修改取数、回放、拟合、调度代码或接入 Doris 网关前，执行 [开发前评核与 Doris 共同方式](docs/agents/compute-preflight-and-doris.md)（先做函数级复用清单，16 核/100G 预算设计，正确性与端到端效率共同验收）。
- 启动、续跑或接管长期定参、因子生产、训练和批处理前，逐项执行 [正式运行前验收、内存准入与断点恢复](docs/agents/long-run-memory-recovery.md) 与 [存储规约容量核对](docs/agents/storage-lifecycle.md#容量核对与断点状态)。
- 设定提速目标、估算全期墙钟工期或缩减准备/验收检查时，执行 [速度门与比例原则](docs/agents/speed-gate-and-proportionality.md)（目标是全期墙钟，单日耗时只作诊断）。总路由见 [compute-efficiency.md](docs/agents/compute-efficiency.md)。
- 诊断性能瓶颈、核对 Python↔C++ 热点、排查卡顿长尾任务时，使用双机已部署的 `chronon-aid`（`scripts/chronon_workflow.py`），细则见 [C++ 迁移规约](docs/agents/cpp-migration.md#chronon-混合栈剖析与线上热诊断)。

## Windows 本地测试

Windows 运行 pytest 统一从仓库根目录调用 `scripts/run_windows_pytest.py`（独立无窗口隔离、限制原生线程并留日志）：

```powershell
python scripts/run_windows_pytest.py --log <唯一日志路径> --timeout 300 -- <测试文件或节点> -v --tb=short --basetemp D:/DevCache/tmp/sirui/<任务>
```

一次只跑一批含子进程或多线程的测试；进程存活探测用只读查询（如 `psutil.pid_exists`），Windows 不使用 `os.kill(pid, 0)`，也不向 Codex 共用控制台发测试信号。

## 分支与 worktree 规则

1. **`main` 基线**：只容纳已通过目标环境验收的改动；服务器正式运行副本只快进同步 `origin/main`。
2. **按风险分流**：低风险单点改动（文档、规则、本地可完验小改且无并发冲突）直接在主目录 `main` 推进；需 Linux 实测或多 agent 并行开发在 `D:/Staging/sirui-worktrees/<任务>` 建短命分支（如 `wip/<任务>` 或 `t3/<任务>`），推临时分支到服务器独立临时目录验证，不动正式运行副本的 `main`。
3. **收敛与清理**：验收通过整理为干净最小 commit 合入 `main` 推送，确认 `origin/main` 含目标 SHA 后删临时分支与 worktree；失败则留复盘直接删。删 worktree 前核对无未保存修改、无独有成果、无运行引用，有残留则报告不强删。
4. **并发与交付闭环**：触及共享文件（`AGENTS.md`、`Makefile`/`CMakeLists.txt` 等）串行协调并只暂存本项改动；源码一律经 GitHub 分发（见 `AGENT.md`），服务器交付分别核对本地提交、GitHub 推送、服务器同步与业务运行四态，同步前确认无在途任务依赖旧检出。

## 开发诊断、数据抽检与提交护栏

Parquet/原生 MinIO 秒查（`sirui-duckdb`）、提交前架构防呆（`scripts/check_guardrails.py`、`ast-grep`、`ruff`）、C++ 编译缓存与越界/堆剖析（`sccache`、`sirui-dev sanitize/tcmalloc`）以及混合期内存/多进程时间轴（`sirui-dev mem/trace/hang`），按需执行 [开发工具与诊断工作流](docs/agents/devtools-workflow.md)。

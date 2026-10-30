# 项目结构与使用入口

本仓库把研究定义、计算实现、命令行组装和产物验收分别放在已有的包与入口中。
模块选择依据现有调用关系和研究合同；文件名前缀不代表可独立替换的模块。
公共入口的来源和兼容约束见[运行入口决策](../decisions/2026-10-19-shared-runtime-interfaces.md)。

## 五个子项目

| 子项目 | 主要职责 | 常用入口 |
| --- | --- | --- |
| `lv2_snapshot_workspace/src/snapshot` | L2 分页取数、事件消费、原生订单簿回放、快照和按日调度 | `snapshot.query_plan`、`snapshot.replay`、`snapshot.scheduler`、`snapshot.cli` |
| `因子/lowlat/src/lowlat` | 低延迟与策略性订单流证据 | `lowlat.cli` 及被 algobench 复用的证据实现 |
| `因子/clusterlob/src/clusterlob` | 订单流聚类及其研究流水线 | `clusterlob.cli` |
| `因子/factor_lab/src/factor_lab` | 短周期因子评价 | 包内的因子与评价入口 |
| `因子/algobench/src/algobench` | 算法单行为代理、定标、正式因子评价、预测能力验证与审计 | `algobench.formal`、`algobench.ml`、`algobench.audits`、`algobench.cli` |

原生回放依赖从 algobench 单向指向 snapshot。`snapshot.replay.szse` 维护匹配计划、
频道闭合证据和状态机，`replay.visible` 维护可见委托分类，`replay.options` 维护版本与输入合同。
沪市原生订单簿、原始 OrderBook 和订单语义沿用 snapshot 内的实现。
快照不导入研究包；研究前态、Numba 加速、legacy/shadow/fused 比较和适配器留在 algobench。
旧 `szse_replay` 对象入口及 `replay_options`、`visible_order_flow` 模块名称仍可使用。

`sirui_jsonl` 提供标准库的跨进程日志锁和完整字节追加。scheduler 和冻结助手使用同一实现；
冻结助手可在不加载 pandas、snapshot 或研究包的环境中启动。

## 命令行、配置和实现

- `scripts/` 负责参数解析、冻结研究合同核对、运行依赖组装和启动。脚本共享的业务实现
  放在包内；已集中管理的审计脚本通过 `scripts/_bootstrap.py` 选择同一检出的源码。
  该入口同时支持直接执行和按文件路径加载。
- `algobench.formal.run_spec` 把资源、研究范围、执行选项和注入依赖分别表示为
  `FormalResources`、`FormalScope`、`FormalExecution`、`FormalDependencies`。
  `FormalPanelSpec` 与 `FormalRunSpec` 分别交给 `run_panel`、`run_windows`。
  `scripts/run_formal_panel.py` 和 `scripts/run_pilot.py` 使用这些配置。
- `algobench.formal.panel` 负责正式编排，复用 `FormalFactorEngine` 和已有 scheduler。
  `formal.evaluation`、`formal.reference`、`formal.labels`、`formal.intraday_labels`、
  `formal.preregister` 分别维护评价绑定、参考数据、标签和预注册合同。
- 正式编排每次创建独立的执行状态：单窗口依次准备配置、日期和股票池，再调度、归约与发布；
  多窗口先解析绑定和引擎，共享取数后按消费者顺序签收各窗口及标签，最后提交完整运行 manifest。
  单股引擎依次计划依赖、构建共享产物、准备并执行 scorer、归约并封装结果。
  `build_shared_artifacts` 的事件准备、惰性图构建、精确证据和结果封装分别维护。
  私有阶段保留原检查和副作用顺序，提前结束的结果直接向调用方传播，结束及异常时解除阶段状态与闭包的引用。
- `algobench.audits` 保存可见性和依赖审计实现。旧脚本与原 `formal_*` 模块仍提供兼容
  入口；需要模块全局状态的入口使用同一模块对象，旧 pickle 和字符串预载名称继续可解析。

`algobench.paths` 的通用配置与数据根目录支持环境变量；具体研究入口保留其冻结输入约束。
默认跨包源码依赖按实际导入的实现所在检出定位。
`SIRUI_REPO_ROOT` 的配置用途不授权混用另一份检出的 `snapshot` 或 `lowlat` 源码。
不要在业务代码中写入本地链接路径或服务器绝对路径。

## 文件协议与完整产物

`algobench.artifact_io` 提供已有文件哈希、JSON、Parquet、Git revision 和派生文件发布协议。
各 writer 保持自己的编码和临时文件合同。普通 `replace` 不提供 S3FS 原子发布保证，
固定临时名的 writer 要求调用方串行写同一目标。

对象发布通过 `ObjectPublication` 核对命名空间、上传和完整回读哈希；
`formal_artifact_commit` 负责正式产物的 generation、manifest 和完整提交检查，
持久控制文件沿用相应的控制入口。调用方按自己的持久化合同选择这些能力，
不能用一个普通 writer 代替完整产物验收。

## 保存、分发与运行

本地原仓库是修改、检查、提交和推送的来源。GitHub 保存正式代码历史，
公司服务器按精确提交运行；服务器的规范运行检出、环境、持久结果、恢复材料和
历史代码归档分别使用 [AGENT.md](../AGENT.md) 规定的位置。长期材料保留在 S3FS。

任务已有的热副本机制沿用自己的校验记录和预算：
`scripts/cache_structural_calibration_runtime.py` 按锁定版本及已安装包的 RECORD
校验依赖文件，再生成有界的任务缓存；生产 continuation 启动器指定依赖路径、
字节码与 Numba 缓存，并分别记录业务版本和启动器版本。
这些运行方式须按具体任务合同使用，不能只测默认 venv 启动就判定全部任务的执行路径。

新增或续跑任务使用已有 SQL 网关、调度、资源准入及 guard，遵守
[计算效率规约](agents/compute-efficiency.md)。科学身份和执行身份分别按各自合同验收，
目录调整不绕过 continuation 检查，也不授权重算。

快照的源码身份覆盖 snapshot 及其原生回放实现，文件来源是实际导入模块的 `__file__`
所在包。`SIRUI_REPO_ROOT` 可指定既有数据和配置根目录，不参与选择另一份快照源码计算身份。
研究运行仍按自己的完整科学源码合同计算身份。
旧模块转发层不代替实现文件参与身份计算。模块关系和阶段职责的决策见
[回放核心与执行阶段](../decisions/2026-10-19-replay-core-and-execution-stages.md)。

## 验证入口

| 合同 | 代表测试 |
| --- | --- |
| 当前检出和历史脚本启动 | `test_audit_checkout_bootstrap.py`、`test_sse_original_v2_scope.py`、`test_audit_package_compatibility.py` |
| 分组配置、CLI 参数和分段执行 | `test_formal_run_specs.py`、`test_run_formal_panel.py`、`test_run_pilot.py` |
| 文件字节、失败与发布 | `test_shared_io_contract.py`、`test_formal_artifact_commit.py` |
| 源码证据与兼容模块 | `test_refactored_source_provenance.py`、`test_formal_package_compatibility.py` |

上表中的测试位于 `因子/algobench/tests/`。Windows 使用
`scripts/run_windows_pytest.py` 的独立无窗口入口；Linux 和真实数据验证使用对应账户的
既有运行环境。局部测试、完整测试比较、加速路径及真实数据验收分别记录结果。
Windows 的恢复夹具含有长路径，运行时应显式指定较短的 `--basetemp`；日志与 JUnit
写入独立的证据目录。缩短测试目录不改变生产路径或系统的长路径设置。

服务器测试遵守资源与交易时段限制，按改动选择范围，例如
`python -m pytest <相关测试文件或节点> -m "not slow" -q`。
连接真实 Doris 的 smoke 或 benchmark 必须另行批准精确日期、表、universe 和运行窗口。
`scripts/benchmark_doris_streaming.py` 默认只做 dry-run，未通过显式审批门禁不会打开连接。

`scripts/tests/test_replay_package_compatibility.py` 另在禁止导入 algobench 的独立解释器中验证快照，
核对历史 pickle 对象及真实回放源文件的身份覆盖。
`scripts/tests/test_formal_execution_stages.py` 和面板 runner 测试覆盖禁用循环 GC 时的执行状态释放、
连续调用隔离、正常完成、静态跳过、空输入和观察器异常；返回结果须在执行状态释放后仍可使用。
面板既有测试继续覆盖恢复、发布顺序和失败时不提交完整运行。

`scripts/audit_sse_distance_contracts.py` 递归扫描 `formal/` 的实际实现，同时保留既有顶层模块范围；
迁入子包不应使距离和时序合同退出审计清单。

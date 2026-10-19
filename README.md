# Sirui Quant Research

这是思瑞 Level-2 快照重建与因子研究的源代码仓库。本地原仓库负责修改、检查、提交和
推送；公司计算服务器接收已发布的精确版本，再执行获授权的研究任务。

wenjie、wangly 的运行副本均位于 ext4 上的 `/home/<账户>/src/sirui-quant-research`。
`hdd-store` 是 S3FS，只用于持久结果、恢复材料和环境等规定用途，不作为运行仓库。
代码分发、服务器使用和存储操作以 [AGENT.md](AGENT.md) 为准；开发与验收先阅读
[代码复用与计算效率规约](docs/agents/compute-efficiency.md)。

本地开发时，本仓库是 `D:/MG/_GitLinked/Quant_Research-Trading` 超级仓库中的子模块，
当前工作区可通过实习目录的链接访问。远程仓库为
`https://github.com/MengerWen/sirui-quant-research.git`。不要在业务代码中写入本地链接路径
或服务器绝对路径。

## 项目结构

职责、公共模块、兼容入口和验证方式见[项目结构与使用入口](docs/project-architecture.md)。

- `lv2_snapshot_workspace`：Level-2 事件读取、订单簿回放与快照重建。
- `因子/lowlat`：低延迟与策略性订单流证据。
- `因子/clusterlob`：订单流聚类。
- `因子/factor_lab`：短周期因子评价。
- `因子/algobench`：统一算法足迹基准。

## 服务器环境

进入仓库后执行：

```bash
source scripts/server-env.sh
```

各账户使用自己已部署的 `/home/<账户>/hdd-store/.venvs/sirui` Python 3.14 环境；
`SIRUI_VENV` 可显式覆盖。本地开发机不要求安装完整 ML 依赖。获准首次部署或更新
requirements/pyproject 后，在对应服务器运行副本执行：

```bash
bash scripts/install-server-environment.sh
```

安装器只允许 `https://pypi.tuna.tsinghua.edu.cn/simple`，以进程锁串行修改统一环境，安装
`requirements/server-py314.lock` 后重新 editable 安装五个仓库子项目，并输出环境和
import/CPU smoke 证据。禁止在 smoke、stage launcher 或模型代码中临时 `pip install`。

Python 3.14 的清华 PyPI `torch` Linux wheel 是 CUDA 13 build，并声明 CUDA 用户态依赖；统一环境可以具备 CUDA 能力，但当前 Open5m ML 方法合同仍固定 CPU、单模型单线程。是否启用 GPU 必须在计算资源配置阶段单独决定，不得因 `torch.cuda.is_available()` 为真而自动切换。

关键设置为：

- `SIRUI_REPO_ROOT`：自动解析为当前仓库根目录。
- `SIRUI_DB_LOGIN_PATH=l2`：MySQL 客户端登录配置；其中应包含 Doris 端口 `9030`。
- `SIRUI_DB_NAME=l2`：Doris 数据库。
- `SIRUI_OUTPUT_ROOT`：默认 `$HOME/hdd-store/outputs/sirui`，保存持久结果与运行证据。
- `SIRUI_SCRATCH_ROOT`：默认 `$HOME/hdd-store/scratch/sirui`，保存有恢复用途的持久中间数据。
- 资源配置见 `scripts/server-env.sh` 和计算效率规约。账户配额、程序内存预算与 guard
  限额含义不同；并发应按该账户所有任务的实际占用设计，不能按整机资源设置。

真实凭据由 `mysql_config_editor` 维护在服务器用户目录的登录配置中，不写入 Git。
`RQDATAC_CONF` 同样只从仓库外、权限为 `600` 的文件载入。

如服务器尚未建立 `l2` 登录项，由本人在服务器终端交互式设置（主机名和密码不要写入
脚本或聊天记录）：

```bash
mysql_config_editor set --login-path=l2 --host='<Doris 主机>' --user='<只读用户>' --port=9030 --password
```

## Doris 查询红线

新增或续跑的 L2 任务使用 `QueryPlan.for_research` 和 `snapshot.io` 网关：单日条件、
必要字段、按 `code` 区间分页，并遵守账户 SQL 锁、页预算、超预算二分和内存准入。
过滤、排序、聚合在公司计算服务器上的 Python 中完成，原始公司数据留在服务器。
具体参数及接入示例见[计算效率规约](docs/agents/compute-efficiency.md)。

参考数据（交易日历、股票基础信息、日线、复权、ST）默认经
`因子/algobench/src/algobench/anchors/l1_io.py` 从同一 Doris 实例的 `l1` 库读取：
仅允许 SELECT、仅在 fetch 阶段使用、仅落入 `anchors/raw/reference/` 离线缓存，
下游评价代码只读缓存、不得直连。该网关不触碰 L2 三表；
米筐 rqdatac 保留为回退数据源。

reference cache 的每个 batch manifest 必须记录实际 provider；正式 Doris L1 值为
`DorisL1`。一次 fetch 为所有新 shard 冻结同一个 `fetched_at`，preflight 若发现跨生成日
混合即 fail-closed。provider 或 cache 目录变化不参与正式因子列命名。

服务器 Doris 的 naive `data_time` DATETIME 已实测为交易所北京时间裸值：naive 值原样
解释，tz-aware 值转换到 `Asia/Shanghai` 后去时区。`seq` 是 channel 内因果顺序，
`data_time` 仅用于交易窗口和自然时间差；禁止对 naive 北京时间再次做 UTC→上海转换。

```sql
SELECT seq, channel_no, code, qty, price
FROM `order`
WHERE date = '2024-01-02'
  AND code >= '000001' AND code < '000081';
```

这只是单页查询形状，不是完整调度入口。页宽须由网关按预算调整；非连续股票池在
Python 中筛选，不能直接把大股票池展开成 `IN`，也不用 `ORDER BY` 或 `OFFSET` 分页。

禁止 `SELECT *`、日期范围或日期列表查询、批量导出数据库，以及把 Doris 原始
`order`/`trade`/`cancel` 行缓存为 Parquet。快照、生命周期、因子面板、可用性清单和报告
属于可复用的中间产物，可以写入 `SIRUI_OUTPUT_ROOT`。

预取、解析与计算通过有界页和内存准入衔接，不能把整日数据全部读入内存后再启动
计算，也不能靠增加 Doris 查询并发提高吞吐。线程与进程是否同时占用 CPU 须按实际
调度检查，worker 数量相加不等于实际核占用。

仓库仍有 `QueryPlan.create`、formal priority_codes/三表并发及 L1 历史查询入口。
它们保留历史调用兼容性，不能原样用于新增或续跑计算；迁移范围和语义约束见
[历史入口说明](docs/agents/compute-efficiency.md#历史入口与其他数据族)。

## 交易时段与运行保护

执行当天是交易日时，08:50–09:35（北京时间）不发 SQL、不跑重计算。
`scripts/run_guarded.py` 默认等待或冻结自己 scope 内的任务，并在窗口结束后恢复。
直接执行任意 Python 命令不会自动获得保护；scope 外的进程须提前结束或保存进度后
停止。冻结不释放内存和显存。日历、helper 与恢复操作见
[AGENT.md](AGENT.md#交易时段) 和[计算效率规约](docs/agents/compute-efficiency.md)。

## 运行入口

主要入口包括 `snapshot.cli`、`lowlat.cli`、`clusterlob.cli`、`algobench.cli` 和
`scripts/run_pilot.py`。具体任务执行前先核对取数路径、研究配置、资源与存储预算，
再确定精确命令及 guard 配置；历史示例的 worker 参数不能直接视为现行推荐值。

### 正式双窗口因子评价索引

- 窗口、标签族与评价绑定：`因子/algobench/configs/formal_evaluation_windows_v1.yaml`
- 2026Q2 研究契约：`因子/algobench/configs/formal_logic_eval_2026q2.yaml`
- 2026Q2 registry overlay：`PLAN/factor_preregister_2026q2_logic.yaml`
- formal9 标签配置：`因子/algobench/configs/labels_d1_1030_2026q2.yaml`

`scripts/run_formal_panel.py` 读取双窗口配置，`scripts/evaluate_formal_factors.py`
按冻结 binding 评价，`scripts/compare_formal_window_outputs.py` 比较历史与候选输出。
`scripts/run_2026q2_logic_study.sh` 是 2026Q2 连续入口。以上入口均须先完成适用性核对，
再开展获授权的运行；入口存在不表示全部历史查询已迁移。

服务器运行身份、正确性与资源观察统一记录在
`PLAN/日内因子表现检验_服务器执行记录模板.md`；本地实现不填报未执行的服务器结果。

smoke 与 full 分别写入 `pilot_win0930_1030_v2/smoke` 和 `.../full`；旧时区错误、
历史中止和正式输出不得拼接。pilot 不提供股票日级 `--resume`，中断后整组选定日期重跑；
正式 panel runner 只按完整日 shard resume。

多日列表必须来自研究配置、RQData 或交易所日历，并在进入网关前展开为精确日期；不能从
Doris 发现日期。全历史、全产品运行在存储容量核算完成前保持禁用。

## 验证

Windows 本地测试须使用独立无窗口入口，并明确选择本次相关测试：

```powershell
python scripts/run_windows_pytest.py --log <本次唯一日志路径> --timeout 300 -- <测试文件或节点> -v --tb=short
```

服务器测试遵守资源与交易时段限制，按改动选择范围，例如：

```bash
python -m pytest <相关测试文件或节点> -m "not slow" -q
```

分别记录实际通过的测试、未执行的加速路径及仍需公司真实环境完成的验证。

连接真实 Doris 的 smoke 或 benchmark 必须另行批准精确日期、表、universe 和运行窗口。
`scripts/benchmark_doris_streaming.py` 默认只做 dry-run，未通过显式审批门禁不会打开连接。

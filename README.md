# Sirui Quant Research

这是思瑞 Level-2 快照重建与因子研究代码在远程服务器上的源代码仓库。服务器工作目录为
`/home/wenjie/hdd-store/sirui-quant-research`；代码本身不依赖这个绝对路径，仓库位置由
`scripts/server-env.sh` 动态识别。

本地开发时，本仓库是 `D:/MG/_GitLinked/Quant_Research-Trading` 超级仓库中的子模块，
当前工作区可通过实习目录的链接访问。远程仓库为
`https://github.com/MengerWen/sirui-quant-research.git`。不要在业务代码中写入本地链接路径
或服务器绝对路径。

## 项目结构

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

项目在服务器上只使用 `/home/wenjie/hdd-store/.venvs/sirui` 这一套 Python 3.14 环境；`SIRUI_VENV` 可显式覆盖，本地开发机不要求安装完整 ML 依赖。首次部署或 requirements/pyproject 变化后，在服务器当前 checkout 执行：

```bash
bash scripts/install-server-environment.sh
```

安装器只允许 `https://pypi.tuna.tsinghua.edu.cn/simple`，以进程锁串行修改统一环境，安装 `requirements/server-py314.in` 后重新 editable 安装五个仓库子项目，并输出 `pip check`、精确环境 lock、`pip list`、`pip inspect`、import/CPU smoke 和文件 hashes。禁止在 smoke、stage launcher 或模型代码中临时 `pip install`。

Python 3.14 的清华 PyPI `torch` Linux wheel 是 CUDA 13 build，并声明 CUDA 用户态依赖；统一环境可以具备 CUDA 能力，但当前 Open5m ML 方法合同仍固定 CPU、单模型单线程。是否启用 GPU 必须在计算资源配置阶段单独决定，不得因 `torch.cuda.is_available()` 为真而自动切换。

关键设置为：

- `SIRUI_REPO_ROOT`：自动解析为当前仓库根目录。
- `SIRUI_DB_LOGIN_PATH=l2`：MySQL 客户端登录配置；其中应包含 Doris 端口 `9030`。
- `SIRUI_DB_NAME=l2`：Doris 数据库。
- `SIRUI_OUTPUT_ROOT=/home/wenjie/hdd-store/outputs/sirui`：快照、因子与报告等中间产物。
- `SIRUI_SCRATCH_ROOT=/home/wenjie/hdd-store/scratch/sirui`：大体积研究临时目录。
- `SIRUI_CPU_QUOTA=16`、`SIRUI_MEM_QUOTA_GIB=128`：个人资源配额；程序不会探测整机资源。

真实凭据由 `mysql_config_editor` 维护在服务器用户目录的登录配置中，不写入 Git。
`RQDATAC_CONF` 同样只从仓库外、权限为 `600` 的文件载入。

如服务器尚未建立 `l2` 登录项，由本人在服务器终端交互式设置（主机名和密码不要写入
脚本或聊天记录）：

```bash
mysql_config_editor set --login-path=l2 --host='<Doris 主机>' --user='<只读用户>' --port=9030 --password
```

## Doris 查询红线

原始订单簿数据仅通过 `lv2_snapshot_workspace/src/snapshot/io.py` 查询 Apache Doris
4.0.6（MySQL 协议）。每条查询必须满足：明确字段、恰好一个交易日；全市场整日任务不加
股票谓词，子集任务使用完整、经过审核的 `code =` 或 `code IN (...)` universe；`order`
必须保留反引号。单个交易日、单张表始终只生成一条 SQL，不按股票数拆批。

参考数据（交易日历、股票基础信息、日线、复权、ST）默认经
`因子/algobench/src/algobench/anchors/l1_io.py` 从同一 Doris 实例的 `l1` 库读取：
仅允许 SELECT、仅在 fetch 阶段使用、仅落入 `anchors/raw/reference/` 离线缓存，
下游评价代码只读缓存、不得直连。该网关不触碰 L2 三表，不改变上文唯一网关约束；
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
  AND code IN ('000001', '000002', '002962')
ORDER BY code, channel_no, seq;
```

禁止 `SELECT *`、日期范围或日期列表查询、批量导出数据库，以及把 Doris 原始
`order`/`trade`/`cancel` 行缓存为 Parquet。快照、生命周期、因子面板、可用性清单和报告
属于可复用的中间产物，可以写入 `SIRUI_OUTPUT_ROOT`。

生产架构是“整日抽取、内存计算”：调度器以交易日为并发单位，上限为 16 个日期；
同一日期内三张表顺序、全速抽干，按 code 在内存中分发给 snapshot、lowlat、clusterlob
和 algobench 消费者。RUNBOOK 的 panel、labels 与 pilot 固定使用
`extract=4 / compute=8 / Arrow parser threads=8`。数据库读取端不设置背压，也不存在固定
code 批量或按数据量动态拆批。

## 运行入口

```bash
# 单日快照：显式子集；省略 --codes 表示全市场
python -m snapshot.cli build-day-universe --date 2024-01-02 --codes 000001,600000

# lowlat：不加 --execute 时只生成清单
python -m lowlat.cli batch-evidence --dates 2024-01-02,2024-01-03 \
  --codes 000001,600000 --execute --extract-workers 16 --compute-workers 16

# ClusterLOB：日期和 universe 来自配置
python -m clusterlob.cli --config configs/mvp_smoke.yaml mvp --save

# AlgoBench attention：--workers 表示日级抽取并发
python -m algobench.cli attention-panel --config configs/attention13_m202507.yaml \
  --date 2025-07-01 --workers 4 --compute-workers 8 --parser-threads 8

# 正式总装 smoke；默认代表年份各 1 日、最多 2 股、不执行 notebook
python scripts/run_pilot.py --smoke \
  --workers 4 --compute-workers 8 --parser-threads 8 --no-execute-notebook

# 默认 full pilot 保持 2020/2023/2026 各 5 日、最多 10 股
python scripts/run_pilot.py \
  --workers 4 --compute-workers 8 --parser-threads 8 --kernel rq
```

### 正式双窗口因子评价索引

- 窗口、标签族与评价绑定：`因子/algobench/configs/formal_evaluation_windows_v1.yaml`
- 2026Q2 研究契约：`因子/algobench/configs/formal_logic_eval_2026q2.yaml`
- 2026Q2 registry overlay：`PLAN/factor_preregister_2026q2_logic.yaml`
- formal9 标签配置：`因子/algobench/configs/labels_d1_1030_2026q2.yaml`

```bash
# 双窗口 panel；重复 --evaluation-id，共享一次每日 L2 抽取
python scripts/run_formal_panel.py \
  --evaluation-config 因子/algobench/configs/formal_evaluation_windows_v1.yaml \
  --evaluation-id interday_open1h_formal9_v1 \
  --evaluation-id intraday_open3m_vwap0944_0945_v1

# 按冻结 binding 评价全部因子
python scripts/evaluate_formal_factors.py \
  --evaluation-config 因子/algobench/configs/formal_evaluation_windows_v1.yaml

# 旧 1 小时产物与参数化产物的正确性比较
python scripts/compare_formal_window_outputs.py \
  --legacy-root <LEGACY_ROOT> --candidate-root <CANDIDATE_ROOT> \
  --date <YYYY-MM-DD> --json-output <REPORT_JSON>

# 2026Q2 连续总入口；服务器执行前先阅读执行记录模板
bash scripts/run_2026q2_logic_study.sh
```

服务器运行身份、正确性与资源观察统一记录在
`PLAN/日内因子表现检验_服务器执行记录模板.md`；本地实现不填报未执行的服务器结果。

smoke 与 full 分别写入 `pilot_win0930_1030_v2/smoke` 和 `.../full`；旧时区错误、
历史中止和正式输出不得拼接。pilot 不提供股票日级 `--resume`，中断后整组选定日期重跑；
正式 panel runner 只按完整日 shard resume。

多日列表必须来自研究配置、RQData 或交易所日历，并在进入网关前展开为精确日期；不能从
Doris 发现日期。全历史、全产品运行在存储容量核算完成前保持禁用。

## 验证

依赖安装完成后，可在服务器上执行非慢速测试：

```bash
python -m pytest \
  lv2_snapshot_workspace/tests \
  因子/lowlat/tests \
  因子/clusterlob/tests \
  因子/factor_lab/tests \
  因子/algobench/tests \
  -m "not slow" -q
```

连接真实 Doris 的 smoke 或 benchmark 必须另行批准精确日期、表、universe 和运行窗口。
`scripts/benchmark_doris_streaming.py` 默认只做 dry-run，未通过显式审批门禁不会打开连接。

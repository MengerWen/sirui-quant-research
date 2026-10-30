# 正式运行的分组配置

新代码通过 `algobench.formal.run_panel(spec)` 或 `run_windows(spec)` 调用正式编排。
历史 `algobench.formal_panel` 导入和关键字入口继续可用，内部转交同一实现。

配置分成四组：

| 配置 | 职责 |
| --- | --- |
| `FormalScope` | 日期、阶段、股票范围和优先顺序 |
| `FormalResources` | 抽取/计算 worker、解析线程、有界队列和回收设置 |
| `FormalExecution` | 回放/配对/响应执行模式、产物与诊断选项 |
| `FormalDependencies` | 注入 loader、scheduler、settings 和签收回调 |

单窗口使用 `FormalPanelSpec`；共享取数的多窗口使用 `FormalRunSpec`。例如，在已有
`cfg` 的调用方构造配置：

```python
from algobench.formal import FormalExecution, FormalResources, FormalRunSpec, FormalScope

spec = FormalRunSpec(
    cfg=cfg,
    scope=FormalScope(dates=("2026-06-30",), codes=("000001",)),
    resources=FormalResources(compute_workers=12, parser_threads_per_stream=4),
    execution=FormalExecution(research_queries=True),
    evaluation_ids=("intraday_open3m_vwap0944_0945_v1",),
)
```

构造时校验阶段/日期范围、正的抽取 worker 和执行模式，复制日期与股票等序列。
各配置的字段不可重新赋值；engine、loader、DataFrame、已有 `BenchConfig` 和映射等
外部对象继续由调用方管理，不提供深度冻结保证。依赖实际输入、引擎或产物的交叉校验
仍在运行入口执行。现行默认值为兼容历史保留，具体任务的资源分配另按
[计算效率规约](agents/compute-efficiency.md) 核对。

历史输入种类由活跃且有生产者的评分器推导。没有历史消费者时，训练阶段不构建历史观测，
准备命令只发布空清单及 omitted 状态，不读取观测或流动性表。历史定义仍可保留在冻结清单中；
定义数量不等于当前可执行评分器数量，缺失生产者的历史对照不能据此获得运行资格。

旧入口仍保留其明确签名，便于旧脚本、测试和调用方迁移；不要给旧兼容模块再放入新实现。
`formal` 子包当前承接编排、评价配置、产物图、参考数据、标签和预注册读取。
数值与回放内核继续使用现有模块。

模块移动会改变真实源码身份。旧结果和服务器旧运行版本保留；新版本部署前按原有
科学身份和 continuation/performance gate 验收，不固定旧哈希、不绕过拒收，也不自动
重算历史。Windows 的导入、pickle 和单元测试不能替代 Linux forkserver、Numba、真实
数据及 S3FS 验证。

## 正式双窗口因子评价索引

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
正式 panel runner 只按完整日 shard resume。全历史、全产品运行在存储容量核算完成前保持禁用。

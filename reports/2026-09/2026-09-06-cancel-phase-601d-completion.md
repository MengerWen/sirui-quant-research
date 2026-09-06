# 2024—2026Q2 撤单相位因子：601 日标签、评价与验收

最终状态：**accepted / sealed**。2024-01-02 至 2026-06-30 的 601 个交易日、24 个撤单相位因子已完成标签对齐、评价、报告和 notebook 生成。结果保存在 wangly 的 published 目录，正式入口为符号链接；尚未同步到 wenjie。

## 标签与日期合同

收益定义为：

`ret = VWAP([同日 09:44:00, 09:45:00)) / last_trade_price(同日时间 < 09:35:00) - 1`。

09:35:00 的成交不进入锚点，09:45:00 的成交不进入目标 VWAP。锚点查询保留当日更早的合法成交上下文。无成交、缺失或无效价格产生空值，不填 0，不删除对应股票日。字段沿用 `ret_intraday_vwap_0944_0945_from_d1_0935_last`；其中历史字段名的 `d1` 不表示使用下一交易日。

| 项目 | 验收结果 |
|---|---:|
| 2024 / 2025 / 2026H1 交易日 | 242 / 243 / 116 |
| 总交易日 | 601 |
| 因子列 | 24 |
| 因子股票日 / 标签股票日 | 1,719,612 / 1,719,612 |
| 股票日期键缺失 / 重复 | 0 / 0 |
| 有效收益标签 | 1,710,977（99.4979%） |
| 空收益标签 | 8,635 |
| 日度 IC 记录 | 14,424，重复键 0 |
| 分期统计 | 45 个区间、1,080 条记录 |
| notebook | 24 份 |
| 最终证据文件 | 4,905 个 |

日期合同包含 2026-03-23 至 2026-03-27；这五日已生成完整标签并参加评价。45 个统计区间包括全区间、年份、2026H1、10 个季度和 30 个月份。`2026` 是截至 Q2 的年度汇总，`2026H1` 是同一日期范围的明确半年入口。

逐日验证涵盖因子分片合同、标签完成标记、manifest 与 parquet 哈希、股票日期集合、收益公式及空值一致性。2026-06-30 的 2,894 行标签还与 wenjie 历史结果逐值对照：日期、股票、锚点价、目标价和收益规范化后 SHA-256 完全相同，2,881 行收益有效。

对照值 SHA-256：`4707f0d710a955d7b0db0d5aef13e2fc053ddadb575be4e5c25a9b2c97b5c961`。该对照只读取历史文件，没有执行跨账户同步。

## 评价结果

IC 与 Rank IC 使用每日横截面成对非缺失样本，每日每因子至少 30 只股票；ICIR 不年化，标准差使用 ddof=1。十分组收益是等权 top-minus-bottom 毛收益，未计交易成本。

| 因子定义（简写） | 平均 Rank IC | ICIR | Newey–West t，lag 1 |
|---|---:|---:|---:|
| cph06 sharp kernel，1000ms | 0.004559804 | 0.064760 | 1.604425 |
| cph07 cross-order sharp kernel，1000ms | 0.004559795 | 0.064760 | 1.604422 |
| cph07 cross-order sharp kernel，500ms | 0.004495386 | 0.068068 | 1.681357 |
| cph06 sharp kernel，500ms | 0.004495368 | 0.068068 | 1.681349 |

按全区间平均 Rank IC 的绝对值排序如上。24 列的最大绝对 Newey–West t 值为 1.681357，完整样本相关矩阵的有效秩为 3.4151，没有逐值完全重复的因子列。这批结果未显示强的全区间 Rank IC 证据，且因子间存在较高相关性。

本区间属于有效性筛查。因子定义曾参考截至 2026H1 的材料，因此不是盲样本或独立样本外确认；这些统计不能单独证明可交易性。

完整结果见 [分期统计 CSV](2026-09-06-cancel-phase-601d-completion-evidence/period_summary.csv) 和 [完整评价报告](2026-09-06-cancel-phase-601d-completion-evidence/2026-09-06-cancel-phase-2024-2026q2-evaluation.md)。

## 实测性能

| 阶段 | 实测时间 | 计时边界 |
|---|---:|---|
| 601 日因子计算 | 8,504.379 秒 | 原因子 guard wall；本次直接复用已完成且验证通过的分片 |
| 601 日日内标签 | 8,054.897 秒，约 2 小时 14 分 15 秒 | 本次处理 600 日、复用同 revision 的 1 日验证分片，包含提取、计算、提交及调度记录保存 |
| 601 日评价 | **136.188 秒，约 2 分 16 秒** | 读取及校验输入、IC、分期和补充统计、结果写出 |
| 报告和 24 份 notebook 生成 | 0.697 秒 | 报告/notebook builder |
| 报告恢复任务 | 27.299 秒 | 独立 guard wall，包含 601 日输入复核 |
| 2026-06-30 独立标签验证 | 25.757 秒 | 全 universe、真实数据、guard wall |

全量逐日标签提取中位数 / P95 / 最大值为 **13.146 / 18.679 / 25.325 秒**；计算中位数 / P95 / 最大值为 **3.134 / 3.456 / 7.908 秒**。提取和计算有流水线重叠，不能把各阶段总和当作全量 wall time，也不能用这些内部计时证明每个独立日端到端均不超过 30 秒。独立标签验证的 25.757 秒满足该次单日 30 秒要求。

因子 guard 内存峰值 5,551,869,952 bytes；标签与评价任务峰值 8,885,821,440 bytes；报告恢复任务峰值 828,559,360 bytes。上述任务的 OOM、OOM kill 和 swap 峰值均为 0，相关 scope 最终均为 inactive。

**评价本身只用了约两分钟。** 标签阶段耗时主要来自真实成交数据提取。高频调度记录在本地临时目录写入，每 300 秒持久化，避免对 S3FS 做逐股票同步追加。

没有用“单日耗时 × 601”估算完成时间；以上均为实际运行记录。本次也没有进行同配置多模式因果 A/B 性能实验。

## 分阶段运行证据

| 产物 / 当前状态 | 精确 revision |
|---|---|
| 601 日因子产物 | `e4f11f94037461d26be50554cebed2b7938f181c` |
| 日内标签及评价数值 | `9d2a97aeefaff710736a51ead5a01bf5d374f179` |
| 报告、恢复复核与最终验收 | `9ae33fc3414192bb66a5c7336731d1ceeb2ec555` |
| 验收时 wangly HEAD | `9ae33fc3414192bb66a5c7336731d1ceeb2ec555`，clean |
| 本地业务代码基线 | `9ae33fc3414192bb66a5c7336731d1ceeb2ec555`，main；最终文档及测试提交的精确 HEAD 见交付消息 |

因子 guard exit 0。标签与评价数值生成后，报告阶段曾因缺少 `tabulate` 退出，该次 guard exit 1，原始记录保存在 `completion/label_evaluation/`。这是已保留的失败记录，不被记作成功运行。

正式环境清单、锁文件、项目依赖及环境审计已纳入 `tabulate==0.9.0`。服务器只通过 `scripts/install-server-environment.sh` 和清华镜像安装；Python 3.14.4、pip check、环境审计和数据库 SELECT 1 均通过。恢复时验证评价实现未变化、601 日因子分片和全部标签输入哈希后复用评价，独立报告 guard exit 0，最终结果 accepted。

本地相关计算、标签、评价、恢复与结果测试 **30 passed**，环境合同测试 **4 passed**。服务器恢复测试 **1 passed**，真实 Markdown 表生成通过。原有 CONTEXT.md 改动和未跟踪文件均保留；未创建额外 worktree。

## 清理范围

- 错误的 D1 10:30 标签任务没有产出可复用数值分片。其旧目录、重复日志和诊断探针已清理，原始日志及检查点压缩保留为 2,567,364 bytes 的证据包；删除量 111,725,434 bytes。
- 本次任务的调度 JSONL 共 3,495,714,897 bytes，逐文件归档校验后删除原文件，证据包大小 323,988,004 bytes。
- 两部分合计净减少 **3,280,884,963 bytes，约 3.28 GB**。
- 因子、正确标签、评价、launcher、guard、失败现场证据包及共享参考数据均保留。原始 scratch 为空；本次临时 hot 目录由任务退出清理。

具体文件清单和哈希见 [旧任务清理记录](2026-09-06-cancel-phase-601d-completion-evidence/cleanup.json)、[调度明细清理记录](2026-09-06-cancel-phase-601d-completion-evidence/scheduler_cleanup.json)。

## 运行参数和边界

资源合同为 memory-max=100G，账户 memory.high=120 GiB。因子使用 14 个 worker、worker 内部线程 1、队列深度 28；标签使用 extract_workers=2、compute_workers=12、parser_threads=2。watchdog timeout=900 秒、检查间隔 30 秒并启用 CPU 进度；本地高频 progress 每 300 秒持久化。这些并行参数是实现默认值，没有逐项要求人工批准；日期、标签、全市场股票范围和全量执行已由用户明确指定。

24 份 notebook 已生成并通过结构及索引哈希校验，未逐本执行 notebook cell；其读取的评价表已实际计算并验收。未做交易成本后回测、独立样本外确认或跨账户同步。

## 结果与证据位置

SSH：`sirui-server-wangly`。

RUN_ROOT：

```text
/home/wangly/hdd-store/outputs/sirui/published/open5m-cancel-phase-2024-2026q2/open5m-cancel-phase-2024-2026q2-e4f11f940374-20260905T122117Z
```

以下路径均位于该 RUN_ROOT：

| 内容 | 相对路径 |
|---|---|
| 最终结果 JSON | `CANCEL_PHASE_2024_2026Q2_RESULT.json` |
| 封存标记 / 全文件哈希 | `RUN_SEAL.json` / `evidence/SHA256SUMS` |
| 因子分片 / 总清单 | `panel/days/` / `panel/run_manifest.json` |
| 标签 | `labels/intraday_labels/intraday_vwap_0944_0945_from_0935_v1/shards/` |
| 标签总结果 / 查询遥测 | `labels/label_result.json` / `labels/performance/query_telemetry.jsonl` |
| 评价及对齐 | `evaluation/`；`label_alignment.parquet`、`daily_ic.parquet`、`period_summary.parquet` 及对应 CSV |
| 补充评价 | `evaluation/coverage.*`、`stability.*`、`correlation.*`、`decile_spread.*`、`decile_spread_summary.*`、`redundancy.json` |
| 完整报告 | `report/2026-09-06-cancel-phase-2024-2026q2-evaluation.md` |
| notebook 与索引 | `notebooks/cph-01.ipynb` 至 `cph-24.ipynb`；`notebooks/NOTEBOOK_INDEX.json` |
| 因子 launcher / 日志 / guard | `launcher.sh`、`launcher.log`、`formal.log`、`guard_manifest.json` |
| 标签和评价 launcher / 日志 / guard | `completion/label_evaluation/` 下的 `launcher.sh`、`launcher.log`、`formal.log`、`guard_manifest.json` |
| 报告恢复 launcher / 日志 / guard | `completion/` 下的 `launcher.sh`、`launcher.log`、`formal.log`、`guard_manifest.json` |
| 阶段结果 / 复用核验 | `completion/business_result.json` / `completion/evaluation_reuse.json` |
| 单日验证 / wenjie 逐值比较 | `completion/canary-9d2a97a/` / `completion/canary_value_comparison.json` |
| 环境证据 | `completion/environment/` |
| 清理记录 / 压缩证据 | `completion/cleanup.json`、`scheduler_cleanup.json`、`obsolete-label-evidence.tar.gz`、`scheduler-evidence.tar.gz` |

正式符号链接：

`/home/wangly/hdd-store/outputs/sirui/formal-results/open5m-cancel-phase-2024-2026q2-e4f11f940374-20260905T122117Z`

因子 scratch：

`/home/wangly/hdd-store/scratch/sirui/open5m-cancel-phase-2024-2026q2-e4f11f940374-20260905T122117Z`

服务器 checkout：`/home/wangly/src/sirui-quant-research`。共享环境：`/home/wangly/hdd-store/.venvs/sirui`。正式环境原始审计目录：

`/home/wangly/hdd-store/outputs/sirui/environment/shared-py314/9ae33fc3414192bb66a5c7336731d1ceeb2ec555`

本地关键证据位于 [601 日验收证据目录](2026-09-06-cancel-phase-601d-completion-evidence/)，下载后的 13 个结果文件已与服务器 SHA256SUMS 逐项比对。服务器完整结果 JSON 的 SHA-256：

`9672e9e2830fe7fd19b41d283764e78214f61b1206502ebc08c71870fa198127`

封存后的 RUN_ROOT 未再修改。SHA-256 证明文件一致性，业务正确性由上述日期、股票集合、数值、评价及 guard 验收共同支持。

# 深市 344 共线性与分组 SHAP：合同身份预检停止

按 [S1–S2 PLAN](../../PLAN/2026-11-08-model-szse344-collinearity-shap.md) 第 4 节，在合同指纹不一致处停止。S1、S2 均未启动，没有生成诊断、重训预测或 SHAP。机器可读证据见[同名 evidence.json](2026-11-08-model-szse344-collinearity-shap-evidence.json)。

## 身份核对

2026-11-08 23:03 北京时间，在 wangly 使用现有默认环境和 `ObjectPublication.read_json(with_sha256=True)` 读取冻结成员，用 `load_contract(V2_CONFIG).contract_hash()` 核对当前合同。

| 检查 | 登记要求 | 本次读取 | 结果 |
| --- | --- | --- | --- |
| 合同版本 | `szse344_multih_v2` | `szse344_multih_v2` | 相同 |
| 合同指纹 | `55752d4523d31665b4160f367a17383b09497228fc90c9d8d24ceb5b9d8804d5` | `2d813985066d575f231032f8d25379eafcea45b88a2e9962ea668b16c4b21527` | **不同，停止** |
| 输入集合 SHA-256 | `75d55670c8f2feaea7e0a1f9a8b3b3df6deb96c7beb6b200bba9bc58e39941e5` | 完整读取校验相同 | 通过 |
| 成员文件 SHA-256 | `5b6aca09ab04e41f2fa0499e69935300aea67e33ad72ead97533a8419186999b` | 完整读取校验相同 | 通过 |
| 成员逻辑哈希 | `cc3d1008ec6814162967e6fa805a0083d17b808239ce37140e8cdfbe7dc82267` | 相同 | 通过 |

集合元数据标记完整，Development 为 2024-01-02 至 2025-09-30 的 425 天。只读取控制元数据，未读取 Development 或 test 数据载荷，未核验 10 份 OOF 预测正文。

## 合同指纹差异的来源

`Szse344Contract.contract_hash()` 同时纳入配置、旧科学合同和指定源码的字节哈希。D20 提交 `133346a063e541df2fee14c19a311253e6b0bb4e` 改动了下列三个被纳入指纹的文件：

- `scripts/run_szse344_multih.py`：历史入口改为显式调用超额评价函数。
- `因子/algobench/src/algobench/ml/szse344_evaluation.py`：实现 D20 绝对收益评价，并保留超额复现入口。
- `因子/algobench/src/algobench/ml/szse344_runtime.py`：历史训练入口改为显式调用超额评价函数。

本地当前代码与 wangly 当前代码均算出 `2d813985…b21527`。将指纹计算中的源码字节只读替换为登记的 T2 commit `cff61cabf9f047c9c6be9f89cb818ed17bcf92ba` 的 Git blob 后，按同一算法重建得到 `55752d45…8804d5`。逐文件 SHA-256 保存在证据中。该操作没有写回源码、替换运行模块或改变合同。

这证明当前代码身份与冻结训练身份不同；本次未验证新旧代码的训练数值等价性，也未发现输入集合或冻结成员文件改变。没有修改基准、D 系列决定、成员、轮数或任何已签收对象。

## 开发前函数级复用评核

本次已阅读以下实现、调用链及相关测试。因身份门未通过，未开发新代码。

| 入口 | 已有能力及证据 | 复用决定和边界 |
| --- | --- | --- |
| `szse344_contract.load_contract`、`Szse344Contract.contract_hash` | 读取受控配置并计算源码字节身份；冻结成员和登记提供对照 | 直接复用。当前身份核对未通过，不能跳过或重写登记值 |
| `Szse344Contract.folds`、`open5m_330_contract.monthly_expanding_folds` | 固定 425 天、15 折和 308 个 OOF 日 | 直接复用，不重写折定义 |
| `measure_szse344_learning_rates.prepare(full_development=True)` | 经 SHA 读取集合及逐日特征、标签，复用 `szse344_data.day_block`，拒绝 test 载荷，共享周期间特征数组 | 直接复用。调用会读完整 Development；本次未调用 |
| `prepare_szse344_model_inputs.read_frame` | 原生对象传输、完整 SHA、64 MiB 有界暂存、Parquet 解码 | 直接复用读取路径和缺失语义，不另建数据网关 |
| `run_szse344_d19.member_jobs`、`fixed_cohort`、`prediction_table` | 冻结候选、固定轮数、种子传递、原生预测及 float32 输出；`test_run_szse344_d19.py` 覆盖固定轮数与预测、原种子精确累计量 | 复用 T2 固定轮数训练。现有 `member_jobs` 会枚举五个种子，后续诊断必须在派发前限定为 `20260918`，不能直接运行原 `main` |
| `cohort_scheduler.run_cohort_queue`、`run_szse344_stage1.CpuLedger.path_factory` | 共享 16 CPU 槽、模型驻留限制、分箱/评价并发与释放；`test_measure_szse344_cohort_queue.py` 覆盖数值等价及并发、取消、释放 | 直接复用调度和原生训练。T2 原始实测见已签收 selection-test 报告；本次没有性能实测 |
| `report_szse344_d19.keys_for_blocks`、`read_oof` | SHA 校验后核对日股键、行数、float32 类型和有限值 | 直接复用；新增比较须按 float32 的位表示逐项核对，包含正负零 |
| `run_szse344_d19.execution`、`run_szse344_stage1.admission`、`DatasetCache` | wangly、清洁检出、原生库、分配器、guard、容量和驻留准入，签收及热缓存生命周期 | 优先复用；必须通过当前合同身份后才进入正式执行。本次未调用正式执行或容量准入入口 |
| 共线性诊断、因子分组、分组 SHAP 归约 | 现有 T2 不提供这些研究产物 | 尚未实现。新代码须按市场参数化，复用同一分组表；不能新增 `szse344_*.py` 文件而意外改变旧合同指纹 |

Windows 未运行 pytest：本次只新增停止报告和证据，没有代码变更。后续开发测试仍必须使用 `scripts/run_windows_pytest.py`。

## 运行、资源与停止状态

| 项目 | 本次事实 |
| --- | --- |
| S1 相关聚类、PCA、IC 同涨同跌 | 未启动，无结果表 |
| S2 种子 0 的 150 个折模型及逐位核对 | 未启动，不能声明逐位一致 |
| TreeSHAP、分组份额、月度稳定性 | 未启动，无结果表 |
| 两折测速、3 小时抽样切换 | 未进入，未触发抽样 |
| guard、scope CPU、有效核、内存峰值 | 未创建业务 guard，没有这些业务实测值 |
| 训练、模型预测、SQL、test 载荷读取 | 均为 0 |
| wenjie | 未连接、未同步、未运行；协调记录显示沪市任务占用 |

启动前协调记录均显示 wangly 已完成或释放；现场没有 guard 或交易定时器。完整引用检查 `cleanup_calibration_storage.no_references` 通过，重任务锁可取得。已在本机协调目录登记开始和停止后的释放记录。

只读容量快照：wangly S3 摘要占用 300,171,353,597 字节，硬配额 500,000,000,000 字节；ext4 `quota -w` 为已用 8,152,744 KiB、硬限 10,000,000 KiB；`/tmp` 为 tmpfs。未进行写入探针，未完成正式全期容量或内存准入，不能据这些快照宣称已通过准入。

## 代码、分发与保留

| 对象 | 完整 SHA / 状态 |
| --- | --- |
| 用户指定 PLAN commit | `75883913ac57130d216127c71bddd7f97425488d`，计划正文核对无差异 |
| 本地预检代码 | `25da5d1a4e865cf18941aa408a425ce8f0eb68e7`，当时已在 GitHub main |
| wangly 只读预检代码 | `d32792e40f9f620113aa3da33900636993c890d1`，保持原清洁 main |
| 冻结 T2 代码 | `cff61cabf9f047c9c6be9f89cb818ed17bcf92ba` |
| 本地提交与 GitHub 推送 | 本报告与证据同一 commit；完整提交 SHA 和远端核验结果登记于协调结束记录 |
| 服务器同步 | 未执行；身份门未通过，没有待运行的新代码 |
| 业务运行 | S1、S2 均未启动，按 PLAN 第 4 节停止 |

唯一保留源为 GitHub 中本报告和证据；本机协调目录保留开始及释放记录。没有创建 S3 结果根、折模型、逐行 SHAP、业务热缓存或临时 worktree。两份本地预检中间 JSON 合并入正式证据后释放；删除文件数和逻辑字节见协调结束记录。此后无本任务临时载荷待清理。报告及协调记录复查日期为 2026-11-15。

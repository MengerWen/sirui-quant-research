# 旧因子修补验证

## F40 单日真实事实复用验证

日期为 2026-04-22，日内股票池 2,889 只，其中 2,883 只有开盘五分钟证据。六个阶段完整执行，包含两次成本定标和两次全局匹配。该任务仅验证 F40，不代表全部因子单日计算已达到 300 秒，也不发布正式 200 日参数。

| 项目 | 实测 |
|---|---:|
| 成交 episode 门 | 26.48 秒 |
| 首个合法补单锚点与搜索门 | 23.06 秒 |
| 第一轮成本定标 | 65.87 秒 |
| 第一轮匹配 | 487.64 秒 |
| 第二轮成本定标 | 62.45 秒 |
| 第二轮匹配 | 504.82 秒 |
| 业务总耗时 | 1,174.44 秒 |
| guard 总耗时 | 1,180.28 秒 |
| guard 内存峰值 | 16,066,527,232 字节 |
| 平均有效 CPU 核数 | 1.845 |

guard 与业务进程退出码均为 0，未发生 OOM 或 watchdog 终止。launcher 和 scope 均已退出，任务 scratch 为空。各阶段收齐 2,883 只股票；输入、支持点、阶段记录和结果哈希均通过核验。

episode、anchor、cost 三阶段的支持点及其权重与基线逐元素完全相等。成本阶段保留全部 2,127,088,451 条候选的计算含义，耗时由基线 262.57 秒降到 65.87 秒。两个任务使用不同业务 revision，属于观察性比较，不是因果 A/B。

两轮均产生 3,897,180 条匹配，2,883 只股票的匹配哈希逐一一致。第一轮长度输入为 1/ln(2)，输出为 1；第二轮输入及输出均为 1。第二轮重新执行成本定标与匹配，未将第一轮结果复制为第二轮。

## 版本与证据

- 原始事实业务 revision：`453f46ef9a05d1b69f723a2965f7eddb8dff55ac`。
- 本次 F40 业务 revision：`72e5aaa8c39ed08fb9d228104da7a049f36cab75`。
- 验收时服务器 HEAD：`72e5aaa8c39ed08fb9d228104da7a049f36cab75`，checkout clean。
- RUN_ROOT / output：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/repair-f40-20260422-72e5aaa-r02`。
- scratch：`/home/wenjie/hdd-store/scratch/sirui/repair-f40-20260422-72e5aaa-r02`。
- 输入事实：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/repair-20260422-453f46e-r01/daily_supports/date=2026-04-22`。
- RUN_ROOT 内保留 `launcher.sh`、`launcher.log`、`formal.log`、`guard_manifest.json`、原 guard 路径 `guard_manifest.path`、`reuse.json`、`result.json`、`f40_stages.json`、`acceptance.json`、`comparison.json`、`f40_stages/` 和 `evidence/SHA256SUMS`。
- 逻辑阶段结果哈希：`45a7513761a74d9f86e9c92f55642060bd56078dd1f709f57841b5e4189303a1`。

SHA-256 用于文件完整性检查；业务正确性另由支持点逐元素对照、输入日期与股票池、阶段衔接和匹配约束检查支持。

## 验收范围

本结果尚不证明：修改后的九组参数已经完成正式 200 日定标、全部因子已接入最终参数、完整单日因子计算通过 300 秒门槛、601 日面板及收益评估已完成。上述任务仍需分别执行和验收。未作 200 日或 601 日耗时的机械外推。

工程默认值及其身份见 `decisions/2026-09-08-old-factor-bank-execution-contract.md`。它们是实现者根据任务确定的默认值，不表述为逐项经人工批准。

## F40 调度与整库接入验证

同一日期、股票池及原始事实下，业务 revision `cff3e62000de4cb55fd65da9349a45f002c77242` 完成六阶段验证，总耗时 432.50 秒，较上述 1,174.44 秒减少 63.17%。两次匹配分别为 162.08 秒、166.36 秒。guard 退出码为 0，无 OOM 和 watchdog 终止，内存峰值 27,921,412,096 字节，平均有效 CPU 核数 5.398。全部 2,883 只股票的第二轮匹配哈希与分数和均与上述结果完全一致；episode、anchor、cost 支持点及权重与原始基线逐元素相等。

此比较跨业务 revision，属于观察性比较。验收时服务器 HEAD 为该业务 revision，checkout clean；launcher 和重任务已退出，scratch 为空。结果及完整证据位于 `/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/repair-f40-20260422-cff3e62-r03`，scratch 位于 `/home/wenjie/hdd-store/scratch/sirui/repair-f40-20260422-cff3e62-r03`。文件清单与上述 r02 相同，均保留 `evidence/SHA256SUMS`；逻辑阶段哈希为 `5fc65557b89fc2455c5df78c012104fbd83bd38022827e5b93e966f15b48c35f`。

目标因子库的本地合成数据验证覆盖 288 个输出列及全部 scorer。F42 单独验证存活被动暴露、单边 BBO、响应变换后筛选、共同 penalty、replacement 唯一性、定标支持与评分候选一致，以及 F45 执行计划不变。合成数据检查用于代码正确性，不替代真实数据定标和性能验收。

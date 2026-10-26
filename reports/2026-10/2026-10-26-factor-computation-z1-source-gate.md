# 2026-10-26 Z1：验收基线缺失

Z1 的来源前置检查未通过，三日结构采集与数值比较尚未启动，Z2–Z5 未启动。缺失的是历史验收基线；本次没有得到对 D2 的数值反证，也没有把剩余两日当作三日验收通过。

## 当前来源证据

2026-10-26 在 wangly 通过 `cleanup_wangly_s3.Objects` 对六个精确键分别执行 HEAD，并读取本账户正式退役注册：

| 日期 | v7 `day_pack.arrow` | v7 `f40_sources.tar` | 正式读取门 |
| --- | --- | --- | --- |
| 2024-07-01 | HTTP 404 | HTTP 404 | 两者均为 `HistoricalArtifactRetiredError` |
| 2024-10-08 | 存在 | 存在 | 允许读取 |
| 2026-03-19 | 存在 | 存在 | 允许读取 |

根为 `/home/wangly/hdd-store/outputs/sirui/corrected-replay-344-recalibration-20261020/structural-601-v7-r01/daily_supports/`。2024-07-01 的原日包 SHA-256 为 `2c28d397997e3dc03c2644a15bf0b7ccd8d977a2b56f7f71913ce51521dc45d0`，原 F40 归档 SHA-256 为 `d3c44d71039a29562e67a8217b98a333ce641cfd4bba1abd59cb12102cc1758c`。当前缺失和退役身份由 [z1-source-gate.json](2026-10-26-factor-computation-evidence/z1-source-gate.json) 记录，未依据历史报告单独推断可用性。

退役凭证绑定计划 SHA `b3b00f125591f0440b65ddf531a9b196f2ce02038bf56f3e9ea009f35e691319`、执行提交 `6183dd4b66330074181b03f38e376c95718d90e2`。当时保留了 11 个完整来源日期，2024-07-01 不在其中；完整原料重放及原字节恢复义务已经结束。详见 [10 月 25 日清理报告](2026-10-25-expanded-s3-cleanup.md)。本次没有修改退役登记、恢复旧对象或重新生成旧基线。

该日的原 `receipt.json`、`input_receipt.json`、`day_summary.json` 当前仍可完整读取。原输入收据记录 order 6,323,208 行、trade 3,268,258 行、cancel 1,089,964 行，股票池 2,848 股，有证据 2,827 股。收据与有界目录清单保存在 [z1-v7-source-inventory.json](2026-10-26-factor-computation-evidence/z1-v7-source-inventory.json)。这些摘要不能代替支持数组的值、权重与缺失状态比较。

## 入口复用评核与恢复条件

已阅读 `run_open5m_real_data_calibration._run`、`StructuralCalibrationConsumer._consume`、`merge_worker_payloads`、`commit_day_pack`、`load_reusable_day_pack` 的调用链及既有真实记录。采集应复用 `_run` 的单日网关、内存回放、12→16 worker、F40 紧凑事实和签收流程；比较应使用既有 `WeightedSupportRun` 的值、权重及计数契约，不能用冻结标量相同代替支持相同。原 2024-07-01 记录为业务墙钟 65.389098 秒、51 条 SQL、原始三表合计 10,681,430 行；这是旧运行证据，不是本次实测性能。

`load_reusable_day_pack` 在读取前调用 `require_historical_artifact`；当前对 2024-07-01 会明确报退役。`merge_worker_payloads` 对多数支持执行日级归约，只对 grouped 支持保留 `stock_supports`。因此恢复方案还须明确逐股票日参考值的来源，不能把日级汇总比较写成逐股比较通过。现有入口不能仅凭改路径满足这两项要求，本阶段未新增实现。

继续执行需要先确定验收基线的恢复方式：保持原三日、按历史科学代码和冻结依赖重建缺失日的参考支持，并核对原收据和可复现身份；或正式修订 Z1 的参考日期。两种方式都会改变当前计划的实际执行前提，不能由本次来源检查替代数值验收。按实施计划第 6 节保留现场并报告，等待处理；未派发新的业务日期。

## 分发、资源与产物

本次检查使用已发布业务基线 `07a82b5941a5e0672af0511627466cd0d4056a00`，两账户已同步该版本；本地和 GitHub 的 Z0 交付提交为 `d47f0f0095b8b876aab32272b8a33d41117c20e7`。本报告与两份机器证据单独提交推送，提交号由 Git 历史定位，文档最终分发在收尾核对。

业务运行状态为未启动。没有新增 SQL、结构定参、F40 加工、生产、冻结参数、正式结果索引或删除；原六核、结构 bundle、旧运行包与 r05 基线均保留。本次只读来源检查没有新的 CPU 重阶段，未单独采样 CPU 与峰值内存，不将旧性能记录当作本次验收。

依据：[实施计划 Z1 与停止条件](../../PLAN/2026-10-26-factor-computation.md)。

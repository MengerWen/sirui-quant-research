# 沪市正式定参的共享内存准入

任务使用 `17e9a30313398c4799b308644e207b0b60343889` 完成 601 日核采集，核阶段墙钟 15,205.987826 秒、CPU 196,460.640825 秒，冻结耗时 127.327775 秒。结构阶段首批六日在途时退出，guard 退出码 1、原因 `command_nonzero_exit`，scope 内存峰值 81,610,199,040 字节，约 76.01 GiB。最终参数包尚未签收，已签收的核参数及 601 日收据保留。

原始入口 `run_sse_adapter_acceptance.pool_run` 在 scope 达到 76 GiB 时暂停派发；当本日没有在途 future 时直接抛出 `MemoryError`。多个日期共用 scope 时，本日没有 future 不代表账户没有其他计算可以释放内存。首批五份失败明细只有后续取消，未记录实际股票异常；第六日已经生成 1,488 份 F40 派生源，但没有日级失败收据。共享停止信号使后续取消消息掩盖了最先退出的日期。这些现场证据支持优先验证瞬时内存准入问题，不能仅凭峰值声称已完整捕获原始异常。

## 开发前复用评核

| 函数或接口 | 实现、调用及决定 |
| --- | --- |
| `run_sse_adapter_acceptance.pool_run` | `Calibration.collect_day` 和频道、身份计算共用的有界工作池；保留 76 GiB 派发线、预算与专用池拒绝规则，只修正借用共享池时的暂态处理 |
| `StockExecutor.shared` | 已有 `SharedCompute`，统一记录并限制 16 核、64 GiB 计算预留；继续复用，不增加另一套调度器 |
| `ResourceLedger.snapshot` | 当前任务所有日期使用同一账本；检查是否确有其他活动租约，作为等待可能释放内存的依据 |
| `SharedCompute.wait_change` | 已有有界条件等待；复用等待行为，预算继续由 `pool_run` 控制 |
| `Calibration.accepted / references` | 续跑逐份验证核收据和载荷，科学身份相同才允许复用；不得重算已通过的 601 日核采集 |

验收在实际 `pool_run → StockExecutor → SharedCompute → ResourceLedger` 调用边界构造 76 GiB 暂态，确认等待后继续完成；同时核对专用池在无可释放工作时仍拒绝、长期占用受原预算限制。科学函数、参数、股票池、76 GiB 派发线和 100 GiB guard 均不调整。真实恢复还需在原正式根核对身份与日级签收。

## 验证

实际调用链的暂态准入与预算检查在修正前分别触发 `MemoryError`；修正后四项定向回归通过。在 `17e9a303` 独立检出上，沪市校准、适配器和日流水线相关检查为 **77 项通过、4 项按平台跳过**。专用池或没有其他共享工作可释放内存时仍保留拒绝；共享等待受原阶段预算限制。日进程在设置共享停止信号前记录日期、原始异常和堆栈，便于按原始原因恢复。

业务库的科学源码 SHA 仍为 `b9d1dbf73ece562681f1ffada6ee2fef3effd4da3aa7355dd7b89cda5bc8c854`；同一 Python 解释器下，协调器科学 AST 与 `17e9a303` 相同。没有修改参数、打分或匹配选择规则。验收日志见 [定向失败复现](2026-10-30-sse-memory-admission-evidence/red.log) 和 [原版回归](2026-10-30-sse-memory-admission-evidence/regression.log)。跨 Python 版本的 AST 文本摘要由服务器当前解释器另行核对。

wenjie 的 Python 3.14 已确认科学源码身份不变，协调器科学 SHA 仍为 `845f8ea37ae1565ebf71b448bc0155288f446dd0b8f9d8f2c6f664e62d78ffff`。同组 Linux 验收为 81 项通过，测试 guard 正常退出。修正提交 `8d774eba2517932ce80c12e8e099429d56eb6831` 已从 GitHub 分发，并于 2026-10-30 04:49:37 在原正式目录续跑；核阶段使用既有签收材料恢复，验收详见 [续跑凭证](2026-10-29-sse-17e9a303-formal-calibration-evidence/resume-02-startup.json)。

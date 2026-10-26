# 2026-10-26 Z2 日边界存储读取与恢复

T1 准入和日边界盘点复用 `_storage_reads.storage_read`：仅对 HTTP 0、408、429、500、502、503、504 重试同一只读请求，最多三次，等待 1、2 秒；权限、身份、容量或重试耗尽仍直接拒绝。对象只在整页成功返回后计量，重试不会重复累加。写入、删除、容量公式和阈值保持原合同。

函数评核：现有正式生产入口已经使用该 helper；其四项测试覆盖原参数保留、第三次成功、重试耗尽、权限与身份错误不重试。T1 的 `T1StorageBudget.checkpoint` 原先直接读页和账户；本项接入同一 helper，并用两页中第二页暂时失败的案例核对计量、分页令牌及账户读取恢复。`wangly_storage_admission` 同样使用该 helper。没有新增取数、回放或归约实现。

为保持 r03 的科学清单与计算合同，本提交直接基于 `8fef5cad8105686ffdc02f7dd115d626cabb4962`；改动仅为上述两个控制文件、本测试和说明。临时 detached worktree 属于深市 Z2 收尾会话 `01a177ad-4c00-7f31-a8d7-e40b864f1616`，仅用于隔离版本。提交合入 main 并推送后，wangly/main 快进到这个已发布提交；不引入尚在验收的提速实现。

恢复前核对科学文件逐字节相同、原 r03 兼容声明及其完整六核合同；原 selected runner 对全部已签收日调用 `_validate_completed_day`，只有全部经过原日包、输入、来源与合同检查才继续新日期。原 attempt 的失败记录保持真实；不改写历史。第 4、5 步继续等待全期归约和成功 guard。

## 实际恢复

r03 在北京时间 18:16:02 因日边界 `ListObjectsV2` 的 HTTP 0 TimeoutError 退出；已签收 266 日，末日为 2025-02-12。guard 退出 1，没有 OOM、swap 或 guard 强杀。运行墙钟 14,128.281 秒，cgroup CPU 106,586.618 秒，平均 7.544 核，峰值内存 18,008,412,160 字节。完整原现场见 `2026-10-26-factor-computation-evidence/z2-r03-storage-read-failure.json`。

兼容修复提交 `a97302885873fc96730357799e04dec3a279f3bb` 已通过 `9413a64fc902912758c9bcde491fdbf7e69458dc` 合入 main，GitHub 已读回核验。服务器清洁、无运行引用后，wangly/main 从 `8fef5cad…` 快进到 `a9730288…`；没有引入其他科学文件变化。Windows 11 项检查通过，Linux 同组 11 项通过（pytest 0.05 秒、完整子命令 0.189 秒）；Linux guard/sentinel 均为 0，使用同账户 `heavy_task`、100G、1600%、swap 0。

实际科学清单 SHA 为 `598b5fa351db71eb3ab3c560d53936f6c7f384dda54bb0f8b7c8c2bd63e553c3`，与 r03 相同。原兼容声明文件 SHA `a4c372120a10f0985524b62187b6d5eeb598d381633cd5b6089dae9db3295ae2` 保持不变。原运行身份文件 SHA `671880d30e2b0c934c55117ca6219a9bf7f9846f82f17a933d9ef66bd85b83f8` 已在新控制根留存副本。

r04 于北京时间 18:27:24 启动，scope 为 `guard-z2-t1-601-r04-d4b37b15.scope`，控制根为 `/home/wangly/.local/state/sirui/szse-t1-structural-20261026/z2-r04`。输出根、热目录、601 日期清单、六核、配置和容量门不变，保留 r03 全部失败证据。18:31:15 的进度记录确认 `completed_date_count=266`、`reused_date_count=266`，阶段进入 `computing_dates`。启动参数、Linux 原 guard、同步和恢复进度见证据目录的 `z2-601-r04-launch.json`、`z2-storage-retry-sync.json`、`z2-r04-resume-observation.json`。

本机临时 worktree 已核对 clean、无独有提交、无链接和活动进程引用；仅含可再生 pytest/Python 缓存。普通 `git worktree remove` 成功，随后确认路径缺失，登记仅剩 main；检查记录为 `z2-local-worktree-cleanup-precheck.json`。没有删除服务器业务材料。

四项分发状态：本机修复已提交；GitHub 已包含修复；wangly 已同步到兼容提交；r04 已实际启动并复用 266 日。参数收尾入口 `f58cbc02…` 已提交推送，尚未同步或执行，仍等待 Z2 全期终态。

## 运行环境与已发布日的恢复

r04 启动时漏带了原任务的 `SIRUI_STRUCTURAL_CHILD_RUNS_IN_SCRATCH=1`。原 r01 启动记录和留存的 r03 `run_identity.json` 均证明子任务控制应位于热目录。r04 的 2025-02-13 已完成计算、日包发布、完整回读及输入绑定，随后在 S3FS `.day_runs/date=2025-02-13/daily_supports` 的普通清理中遇到 PermissionError，于 18:32:03 退出。没有改变权限或强制删除。

通过原 `_validate_completed_day(read_only=True)` 重验，该日 pack SHA 为 `93d24f0608733954f15a464bdcf8972ccc5069a9ccca6a8b51a65f12339c7d8c`，输入 SHA 和完整计算合同均通过，科学 SHA 未变。未写出的计时记录用原 child 日志的开始、成功退出和原失败 guard 的结束时间补录：子命令 44.895841613 秒，启动到失败 guard 退出的可观测区间 48.184549 秒。明确登记 `timing_kind=recovered_observed_interval`，包含发布和失败清理，不含后续 manifest 恢复；没有把它称作普通成功日端到端耗时。新计时文件 SHA `2ad80ea5bbb3dbef14b27f1f321bb993615950efea41dc3f118d3956188b7127` 已回读。

热目录三份日志共 26,883,515 字节，与已持久化 manifest 和 gzip 解压原字节逐一核 SHA 后，核对属主、链接、文件系统、路径边界和无引用，按原日级生命周期普通释放并确认缺失。S3FS 残留 `.../structural-601-v8-r01/.day_runs/date=2025-02-13/daily_supports/manifest.json` 为 507 字节，继续保留并计入任务盘点。没有借更换工具重试被拒绝的删除，也未把残留当作已清理。

r05 于北京时间 18:38:45 启动，scope 为 `guard-z2-t1-601-r05-2f854e35.scope`；启动凭证显式保存 `SIRUI_STRUCTURAL_CHILD_RUNS_IN_SCRATCH=1`。代码仍为 `a9730288…`，保持 100G、1600%、swap 0、`heavy_task` 和全部科学身份。18:45:32 已复用 267 日，签收 269 日，末日 2025-02-17；一次 HTTP 0 TimeoutError 在原三次重试内恢复。完整错误、恢复前核验、环境与实际进度分别见 `z2-r04-cleanup-failure.json`、`z2-r04-recovery-precheck.json`、`z2-601-r05-launch.json`、`z2-r05-resume-observation.json`。

当前分发状态更新为：修复和参数入口已本机提交并推送；wangly 保持兼容修复版本；r05 正在采集；参数收尾入口仍未分发或运行。Z3、Z4 未启动。

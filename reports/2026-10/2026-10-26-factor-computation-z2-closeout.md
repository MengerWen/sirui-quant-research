**2026-10-26 23:58状态：第500日全量对账通过，任务8.59GB，全期预测10.49GB；一次读取超时经既有有界重试恢复。第501日随后签收，继续剩余100日采集，尚未进入最终归约和参数发布。**

**2026-10-26 23:17状态：第450日全量对账成功，6,108对象、任务7.59GB，全期预测10.32GB；第440至450日签收间隔平均46.59秒。计算继续，尚未完成601日归约和参数发布。**

**2026-10-26 22:48状态：r08已签收412/601日，末日2025-09-11。恢复后首十日受取数及发布等待影响，签收间隔均值95.36秒，末四个间隔65.74秒；同输入优化验收仍为墙钟缩短15.9%。无OOM，继续原双日16核配置。**

**2026-10-26 22:28状态：第400日全量对账和第401日恢复发布均已签收，无重新计算；r08已启动并完整回读401个历史日包，随后继续第402日。执行main为95c977fb，双日共享16核，完成601日精确归约后才进入参数发布。**

**2026-10-26 22:24状态：r07在第400日全量存储对账超时后退出；399日完成容量签收，第400日日包已发布，第401日完整本地结果待恢复。未启动参数发布。正在复用已有结果补齐签收。**

# 2026-10-26 深市 Z2 参数收尾

本轮范围为接续Z2提效、监看并执行总PLAN的Z2第4、5步，以及核算Z4存储；Z3、Z4不启动。**2026-10-26 21:55，北京时间，计算提效验收完成，r07完整复用370日后已签收第371日2025-07-16；全期归约及第4、5步尚未完成。** wangly清洁main为 `b99d192169e471cccada15311c27a828f5f2a98f`，scope为 `guard-z2-t1-601-r07-5bc6a3d9.scope`。完整两日采集发布墙钟缩短15.9%，三认证日8,538股票日结果一致，见 [计算提效](2026-10-26-z2-compute-pipeline-performance.md)。顺序执行命令在采集guard正常退出后才运行参数收尾，未创建定时监控。存储账目已完成并推送，仍不能据现有摘要证明Z4正式容量准入。

## 函数级复用评核

| 既有入口 | 已核对的能力、证据与本轮用法 |
| --- | --- |
| `build_open5m_selected_date_calibration_result.resolve_guard_report`、`canonical_bytes` | 复用 guard 指针解析和归约逻辑 SHA；既有全流程后验收要求完整生产阶段，不能直接用于仅采集两组的 Z2。增加仅适用于两组终态的门，检查 601 日、bundle 文件/逻辑 SHA、归约检查及原 guard 成功退出。 |
| `formal_t1_structural_binding.compose_t1_structural` | 已检查三个源的完整 SHA、范围、日期、六核和回放身份，逐组深复制。直接调用，不新增归约。`test_formal_t1_runtime.py` 已覆盖六组复制、两组替换、来源变化拒绝和实际构造命令。 |
| `build_open5m_runtime_parameters.read_document/publish_document/main` | 复用原生对象读取、原子发布、完整运行包构造、注册规格与已知/未见股票尺度验收。新入口仅编排，原包 SHA 在发布前后核对。 |
| `formal_runtime_corrected344._verify_sources`、`validate_runtime_parameters_corrected344` | 直接调用实际来源和 v3/T1 校验；复用现有参数消费者、合同及六组来源检查。 |

源文件均为有界 JSON，新增材料为八组组合包、运行包、conformance 和来源/数值比较收据，预计合计不超过 20 MiB，包含于既定 Z1+Z2 20 GB 包络。消费者为 Z3、Z4 及后续复核；原六核、v7/F40、两组归约、旧运行包和 r05 保留。复查日期沿用 2026-11-09。操作以读取与验证为主，无新增 Doris 查询，不重算日支持；记录实际端到端与 guard CPU/内存。

## 当前状态

2026-10-26 18:16:02，北京时间：r03 在签收 266/601 日后退出，最后签收 2025-02-12。日边界对象分页发生 HTTP 0 TimeoutError，guard 退出 1，无 OOM、swap 或 guard 强杀。已接入既有三次有界只读重试；r04 于 18:27:24 启动，18:31:15 完成全部 266 日核验与复用，进入剩余日期采集。科学清单和完整计算合同保持 r03 身份，沿用原兼容声明。见 [恢复报告](2026-10-26-z2-storage-read-recovery.md)。全期归约及第 4、5 步尚未完成，冻结值和新包 SHA 尚不存在。

r04 的启动环境漏带原 `SIRUI_STRUCTURAL_CHILD_RUNS_IN_SCRATCH=1`，于 18:32:03 在第 267 日发布后的 S3FS 临时目录清理中退出。该日输入、日包和日志完整核验通过；恢复原暂存设置、补录有原日志和 guard 时间依据的计时区间后，r05 于 18:38:45 启动。18:45:32 观察到已复用 267 日、累计签收 269 日，末日 2025-02-17；一次暂时存储超时已重试成功。两次失败 guard 保留，新完整终态仍待运行完成。该日计时标记为恢复区间，包含失败清理，不与普通日端到端计时混称。

`finalize_open5m_t1_parameters.py` 和现有 v3/T1 运行包的 Windows 定向检查共 21 项通过，pytest 116.67 秒、完整隔离入口 119.375 秒；日志见证据目录 `z2-closeout-unit-r01.log` 及其运行收据。包括成功发布、原包 SHA 保留、幂等回读、失败 guard/sentinel、OOM、来源字节与逻辑 SHA、归约检查和日期覆盖拒绝。服务器真实参数生成仍待采集完成。

本轮主会话配置和实际 `turn_context` 为 `gpt-6-astra / xhigh`，符合本轮用户“允许使用 astra”的授权。没有子代理或翻译调用。

## 暂停现场与续跑入口

用户要求先暂停当前计算，再由另一个会话处理计算效率。2026-10-26 20:32:17.860391（北京时间）已对 `guard-z2-t1-601-r05-2f854e35.scope` 全部进程发送 SIGKILL，并停止对应 freeze/thaw timer；两个 helper service 当时未加载。后续独立核对 scope、两个 timer 和两个 service 全部为 inactive/dead，guard 父进程 2342952 已退出；对仓库、输出根、热目录和控制根检查进程参数、cwd、映射与打开文件，没有运行引用。wangly/main 工作区清洁，本次没有同步代码、删除业务材料或启动其他计算。

`progress.json` 与持久 `daily_supports/manifest.json` 均记录 355 日，最后为 2025-06-24。manifest 文件 SHA 为 `3455cfc7564664b53253838ed921774d93d5df6eb26e50fd7cc15b1ea91fd442`。最后一日日包、receipt、输入和完整日总结已通过原生对象回读核对；日包 SHA 为 `16a7348c7e88042da190d36c8a8d7d98ce24bdb0f6a198c402d7ec28f0173070`，输入 SHA 为 `c3a70a0730c1f77841bb4bc8d04f97d07a5d0fcc13cdfd34b8eb5cecbe3b90e7`。该日子命令 41.574908 秒，采集至发布及 manifest 43.444640 秒。这里核对了末日材料与 manifest，未把暂停验读称作全部 355 日的重新续跑验收。

停止发生在第 355 日发布后的容量检查期间，`capacity_checks/2025-06-24.json` 尚未生成；最新完整容量记录为 2025-06-23、第 354 日：4,704 对象，任务 5,643,151,226 字节，正式采集 4,758,283,054 字节，原公式外推 9,793,207,420.696 字节，系统盘可用 3,682,512,896 字节，热边界为 0。停止后本任务热目录没有文件。恢复前须重新准入，不能把第 354 日的容量记录冒充第 355 日完成检查。

原 guard 已落盘，路径为 `/home/wangly/hdd-store/outputs/sirui/algobench/reports/guard/z2-t1-601-r05_20261026T103845Z_52715c8333fc4102925a7d4321898c8f.json`，SHA `adb54d1eac9b45e54809cce74c00bae8aed26abc37da94838b66e16846d815bc`。外部停止移除了 cgroup，guard 随后读取 `memory.events` 失败，实际记录为 exit 4、`guard_infrastructure_error`、sentinel exit null；资源终态字段为 null，不能称作成功退出，也不补造最终 CPU 或内存指标。停止前 cgroup 快照记录 CPU 40,171.759202 秒、峰值内存 14,196,944,896 字节，只作为停止前观察值。

恢复所需位置保持不变：

- 输出根：`/home/wangly/hdd-store/outputs/sirui/szse-t1-structural-20261026/structural-601-v8-r01`；下一待计算日为 **2025-06-25**，尚余 246 日。
- 控制根：`/home/wangly/.local/state/sirui/szse-t1-structural-20261026/z2-r05`；保留原 launch、progress、business log、guard 指针和 `user-stop-20261026T1232Z.json`，新 attempt 另建控制根。
- 热目录：`/tmp/wangly-szse-t1-structural-20261026/z2-r01`；续跑仍需 `SIRUI_STRUCTURAL_CHILD_RUNS_IN_SCRATCH=1`。
- 原完整六核绑定兼容声明：`z2-progress-archive-r01/bound-kernel-resume/compatibility.json`，SHA `a4c372120a10f0985524b62187b6d5eeb598d381633cd5b6089dae9db3295ae2`。提速改动若改变科学清单，须按原规约重新建立兼容证明并重验，不能直接复用旧声明假定通过。
- 完整停止动作、原 guard、最后日收据、manifest SHA、容量记录及无引用核验见 [暂停证据](2026-10-26-factor-computation-evidence/z2-r05-user-stop.json)。两份全期终态文件尚不存在，f31/λ42 新冻结值与新运行包 SHA 尚未生成；原包保留要求继续有效。

## r06 恢复与收尾准备

`ecd0fba5…` 已在本地提交、核对 GitHub 包含并同步至 wangly 清洁 `main`，包括参数收尾入口。r06 于 20:55:19 启动；20:59:25 全部 355 日恢复核验完成，21:00:07 容量准入通过。兼容声明 SHA 为 `5de55f2e58efb998f7ae2621f065b9e2a4d11b0ea88cd4455058103203801acb`，绑定本次三日 8,538 股票日实测、原 manifest 和两个历史来源身份，历史 receipt 保持原值。原 r05 停止凭证继续保留。

2025-06-25 是 r06 首个新增签收日，21:00:54 发布；采集至 manifest 为 46.121671 秒，日边界容量检查在收据发布前为 0.143833 秒。控制根 `/home/wangly/.local/state/sirui/szse-t1-structural-20261026/z2-r06`，scope `guard-z2-t1-601-r06-e972eaa0.scope`，输出根与热目录沿用原位置。证据为 [启动凭证](2026-10-26-factor-computation-evidence/z2-601-r06-launch.json) 和 [恢复验收](2026-10-26-factor-computation-evidence/z2-601-r06-startup-status.json)。

21:01 已重新从实际来源核对旧核心、F40、六核及旧运行包完整 SHA，见 [收尾来源预检](2026-10-26-factor-computation-evidence/z2-finalizer-source-preflight.json)。后续顺序为：剩余采集和自动全期归约 → 两份终态、bundle SHA、acceptance 与成功 guard 核验 → Z2 第 4、5 步。运行检出不随报告提交更新。Z3、Z4 另行接续。

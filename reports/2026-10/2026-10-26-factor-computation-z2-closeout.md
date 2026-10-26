# 2026-10-26 深市 Z2 参数收尾

本轮监看 Z2、执行总 PLAN 的 Z2 第 4、5 步，并单独核算 Z4 存储；Z3、Z4 不启动。Z2 r05 使用 `a97302885873fc96730357799e04dec3a279f3bb`，运行期间不更新 wangly 检出。终态和原 guard 通过后，检查同账户其他任务的检出引用，再同步已发布 main，使用 `heavy_task` 串行生成参数包。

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

# 沪市原始委托 v2 完成后缓存清理

仅检查 wenjie 的本次研究与测速临时目录。原始输入、模型、最终估计、逐股收据和 guard 记录保留；持久存储仍受原 30 GB 上限约束。

## 函数级复用决定

|函数|决定与理由|
|---|---|
|`cleanup_calibration_storage.checked_stat`、`digest`、`verify_row`、`write_json`|直接复用路径、属主、文件系统、内容哈希和清单检查|
|`cleanup_calibration_storage.no_references`|复用 `/proc` 命令、cwd、映射和 fd 检查；登录角色增加明确账户参数及 pts 会话核对，原 wangly 默认保持|
|`sse_original_v2_inputs.save_payload`|直接复用 30 GB 预算、持久登记、SHA 和原子发布，不新建绕过预算的归档入口|
|`sse_original_v2_forward_arrow.prepare_page`|作为 Arrow 重建入口；保存来源 SHA、投影列、股票集合、schema 和源码版本|
|`cleanup_completed_calibration_hot` 的正式结果证明及目录列表|属于 wangly 六核定标，不能套用；本次核对 SSE v2 的完整状态、25 组合同及三日前向|

## 执行与验收

1. 只读清点两个精确白名单目录。保留 Python 环境与保护记录。
2. 从任务登记与原始页 manifest 建立持久来源索引。副本逐文件核对实际 SHA；Arrow 另核对重建收据。
3. 八线程进行有界哈希读取；不启动 SQL、训练或重新还原。诊断与恢复清单压缩保存到任务持久目录，逐成员回读验收。
4. 删除前再次检查运行引用、文件身份和哈希；逐文件 unlink，拒绝符号链接、跨文件系统或其他属主。
5. 保存逐项清理收据，确认删除目标均不存在、持久来源未变、环境和验收记录可读。分别记录 tmpfs 实际分配字节、逻辑字节与 ext4 quota。

## 对象存储来源验收

订单号审计的 16 项已登记持久对象缺少 POSIX 权限元数据。wenjie 挂载中的文件显示为 root:640，2026-06-30 父目录显示为 root:750；同账户的 `mc stat`、两个摘要的 `mc cat` 和 SHA 验收通过。S3FS 1.95 的缺省映射与现象一致。正式原件仍有研究和恢复用途，只清除验收后的 `/tmp` 重复副本。

|函数|复用决定、已有验证与限制|
|---|---|
|`sse_original_v2_cancel_ids.verified_first_stage`|直接复用同账户对象恢复、120 秒超时、登记大小和 SHA 核验；已有测试覆盖有效缓存、对象恢复及错误哈希。清理要求实际回读对象，故提供空缓存位置，并为本次验收使用独立临时目录。函数只在单独调用时导入，普通清理保持原依赖。|
|`cleanup_calibration_storage.checked_stat`、`verify_row`、`no_references`|直接复用本地删除目标的账户、设备、符号链接、哈希及运行引用检查，另核对链接数为 1。持久对象按固定账户与精确对象键验收，不改变公共文件属主检查。|
|`cleanup_sse_original_v2_hot.source_index`、`proof`、`idle`|直接复用持久登记、25 组合同及三日前向终态、两个 hot 根的无引用检查；目标限定于原收据中保留的 16 项，不扩大扫描范围。|
|`sse_original_v2_inputs.save_payload`|直接复用 30 GB 预算及 SHA 回读登记，只发布小型计划和逐项删除收据，不复制整套正式结果。|

验收只读已登记对象，不发 SQL、不计算研究结果。两线程恢复限制同时进行的对象读取和临时占用；工作集约 1.15 GB，主要成本为存储 IO，16 核业务计算配置不适用。计划、删除前和删除后都实际回读全部对象并核对 SHA；每轮记录耗时。保留完整结果、元数据状态、对象键、ETag、恢复说明和逐项收据。完成后清除本次验收产生的恢复副本，正式对象和共享挂载配置保持原状。

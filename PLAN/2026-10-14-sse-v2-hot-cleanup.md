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

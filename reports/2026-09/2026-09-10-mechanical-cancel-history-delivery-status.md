# 机械撤单全历史预检交付状态

**本轮计划范围内全部完成。**最终只读回验于北京时间 **2026-09-11 01:10:41** 结束，601 日计算、独立验收、研究报告、封存、整包哈希回验和正式结果入口均已完成。

## 交付内容

- 日期为 2024-01-02 至 2026-06-30，共 601 日、1,719,612 个股票日；118 个复用日完整归档，483 日由恢复运行计算。
- 72 个原始因子列全部覆盖；每个 Total、Buy、Sell 方向共 106 个描述符，三种块长各 128 次重采样及条件收益诊断均保留。
- 独立日验收覆盖全部 601 日，含 41,445 次显式订单副本参考比较。
- 跨日复核覆盖 3,027,360 行因子期间汇总、61,056 行模型期间汇总；5,088 组模型预处理参数核对通过，并完成预先固定的 480 组独立拟合参考。
- 真实研究结论、四张图、原 72 列年度结果及其他附表见[全历史研究报告](2026-09-11-mechanical-cancel-report-bundle/2026-09-11-mechanical-cancel-prescreen-research.md)。
- 17,629 个文件、2,419 个目录、71,987,979,480 字节已封存并全部回验。正式结果入口为下列符号链接，目标与已回验根目录一致。

`/home/wangly/hdd-store/outputs/sirui/formal-results/mechanical-cancel-prescreen-2024-2026q2`

运行根目录：

`/home/wangly/hdd-store/outputs/sirui/published/mechanical-cancel-prescreen/history-20240102-20260630-5c17a7db6b54-20260910T031937Z`

清单 SHA-256：`c88e8f39c70027aac03eabb10b75ce3a64e5e5c44148babf49c28a1cf0fb1d42`。

## 完成证据与版本

[最终回验收据](2026-09-11-mechanical-cancel-final-evidence/seal_receipt.json)、[保护器终态](2026-09-11-mechanical-cancel-final-evidence/final_guard_manifest.json)、[服务器终态](2026-09-11-mechanical-cancel-final-evidence/server_final_state.json)、[业务结果](2026-09-11-mechanical-cancel-final-evidence/PRESCREEN_RESULT.json)、[清单身份](2026-09-11-mechanical-cancel-final-evidence/manifest_identity.json)已保存本地。

最终回验退出码为 0，未发生 OOM 或看门狗触发，scope 为 inactive，launcher 已退出。回验 guard 墙钟 478.124 秒，峰值内存 62.059 GiB，低于 100G 上限。服务器 checkout clean，核验时版本为 `bdb3661ba43f69607915959cf8912facbc7c7716`。

业务恢复版本为 `5c17a7db6b54f008f6c1b3299c38e829b0788167`；118 日业务来源版本为 `8e448a69d12ca0e4b23b2dba27903c70b5bdd8df`；封存版本为 `57625944ba617c82c9b4341c62d1e26c953d12af`；最终只读回验版本为 `bdb3661ba43f69607915959cf8912facbc7c7716`。业务、验收和交付版本分别记录，不混称同一版本。

`PRESCREEN_RESULT.json` 中业务完成、正确性通过、性能通过、审核就绪、研究完成和全历史授权均为 true；性能通过限定于已批准的完整单日基准，23.971386 秒，不代表所有历史日都小于 30 秒。完整历史日实测平均 35.576 秒；[完整计时分析](2026-09-11-mechanical-cancel-final-evidence/business_timing_analysis.json)保留分布及日间开销。

封存发布后的首轮回验遇到清单排序兼容问题，修复后通过只读回验，已封存文件保持不变。原失败和停止证据继续保留，详情见[延迟与性能诊断](2026-09-11-mechanical-cancel-delivery-delay-diagnosis.md)。当前最终尝试为根目录外 `acceptance/mechanical-cancel-history/<RUN_ID>/attempts/r04/`；不能将较早尝试的 FAILED 状态当作最终状态。

## 研究结论与边界

整秒年龄峰和部分非单调分组结构存在；控制市场状态后，许多幅度关系明显减弱。模型增量较小、跨方向和跨期变化，现有证据不支持直接冻结稳定的新正式收益因子。全部历史已被查看，结果属于历史诊断。

本轮没有剩余计算或交付任务。新正式因子构造、可靠性收缩和交易验证属于下一步工作。本次没有向 wenjie 同步。持续跟进在会话内完成，定时心跳 `601` 保持 PAUSED。

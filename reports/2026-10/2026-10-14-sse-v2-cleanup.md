# 2026-10-14 沪市原始委托 v2 运算缓存清理

清除 wenjie 本次研究与测速的 **11,948 个文件**，逻辑字节 **64,413,801,159**，释放分配字节 **64,439,848,960（60.01 GiB）**。对象均位于 `/tmp`，这是 tmpfs 释放量。ext4 账户占用约 7,550 MiB、硬配额 9,766 MiB，清理没有释放这部分系统盘配额。

|类别|文件数|逻辑字节|
|---|---:|---:|
|持久 SHA 一致的重复页|4,083|31,544,145,095|
|有来源和重建收据的 Arrow|1,437|32,749,460,842|
|可再生成的字节码|1,520|41,615,151|
|已归档验收的测速诊断和 Arrow 索引副本|4,908|78,580,071|

完整日期、逐股顺序、原模型、固定种子及二十组抽样没有改变；清理不发 SQL、不训练、不重新还原。

## 删除边界与验证

只使用 `/tmp/wenjie-sse-original-v2-20261013` 和 `/tmp/wenjie-sse-v2-performance-20261014` 的逐文件白名单。属主为 wenjie（UID 1005），文件系统设备 37。全部主删除目标的链接数为 1，分配字节可归于本次删除；不跟随输入目录别名、不跨文件系统。

删除前后核对 **2,199 个持久来源**，源码和数据 SHA、文件大小一致。恢复包包含 **4,949 个成员**，从 S3 回读整个包及各成员哈希后才删除诊断副本。主清理和诊断清理都确认全部白名单文件不存在，保留的终态证明 SHA 不变，运行引用检查通过。

主清理源码为 `d151be38c90b507931db6c3e559bedcaf7fdc815`；诊断清理源码为 `b99a7adf79407f6719f28012be7bb5310b907c70`。两者均已在本地 main 提交、GitHub main 确认，并在无运行引用、工作区清洁的 wenjie main 快进同步后执行。Windows 公共边界检查 9 项通过、10 项 Linux 专项跳过；最终任务检查 7 项通过。Linux 上实际执行了属主、设备、链接、进程引用、内容哈希与归档回读检查，不能把 Windows 跳过项计为通过。

## 保留材料

原始输入、拟合模型、持久估计、官方快照、前向明细、合同断点、逐股收据、环境及独有投影和定位样本保留。16 个订单号审计对象未通过持久文件身份或读取权限检查：8 个身份检查失败、8 个读取权限失败；这些对象对应的本地材料保留，未将它们计为可删副本。

各临时根保留 `HOT-CACHE-CLEANUP-20261014.json`，指向恢复包、清单和逐项收据。恢复到新目录前先核对包 SHA 与成员 SHA；重复页从清单里的持久路径恢复，Arrow 用原 `prepare_page`、列投影、股票集合、schema 和来源 SHA 重建。

|材料|持久路径及 SHA|
|---|---|
|恢复包|`/home/wenjie/hdd-store/outputs/sirui/sse-original-v2-20261013/evidence/hot-cleanup-20261014/recovery-6617295ee683d1e927029b6254d31309efb4effc0dbf24d4dd2758ec7543aca0.tar.gz`，`6617295ee683d1e927029b6254d31309efb4effc0dbf24d4dd2758ec7543aca0`|
|逐文件计划|`/home/wenjie/hdd-store/outputs/sirui/sse-original-v2-20261013/evidence/hot-cleanup-20261014/plan-7203a9394db809d27bb1aec75bebf3d5eba11d87fbd4e35d5bfdd75949ef28d0.json`，`7203a9394db809d27bb1aec75bebf3d5eba11d87fbd4e35d5bfdd75949ef28d0`|
|主删除收据|`/home/wenjie/hdd-store/outputs/sirui/sse-original-v2-20261013/evidence/hot-cleanup-20261014/receipt-cdc1ed2dcf311e8259bf0d75f70f5b8a553a30934e93455a4357afa236baa8c7.json`，`cdc1ed2dcf311e8259bf0d75f70f5b8a553a30934e93455a4357afa236baa8c7`|
|诊断删除收据|`/home/wenjie/hdd-store/outputs/sirui/sse-original-v2-20261013/evidence/hot-cleanup-20261014/metadata-70d4b4d77b54b5bd601c46502599a579d531a79d18649614ea437e23f8e59b3e.json`，`70d4b4d77b54b5bd601c46502599a579d531a79d18649614ea437e23f8e59b3e`|
|最终状态|`/home/wenjie/hdd-store/outputs/sirui/sse-original-v2-20261013/evidence/hot-cleanup-20261014/final-112a092a01757d3f917250fe5a7f74c33134754eedc4f5a231e091e31eb7d1c4.json`，`112a092a01757d3f917250fe5a7f74c33134754eedc4f5a231e091e31eb7d1c4`|

持久登记量为 **27,630,043,123 字节（十进制 27.630 GB）**，仍在原 30 GB 上限内。清理自身产生的临时文件及执行日志共 23 个也已归档并清除，临时清理工作目录已不存在。本机报告生成临时目录与中间测试日志已清除，最终测试记录及必要生成材料保存在本报告证据目录。

- [主清理与资源证据](2026-10-14-sse-v2-cleanup-evidence/server-summary.json)
- [诊断清理证据](2026-10-14-sse-v2-cleanup-evidence/metadata-summary.json)
- [最终状态](2026-10-14-sse-v2-cleanup-evidence/final-summary.json)
- [本机清理与恢复材料](2026-10-14-sse-v2-cleanup-evidence/local-cleanup.json)

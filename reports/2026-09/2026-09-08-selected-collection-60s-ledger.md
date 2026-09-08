# Open5m 单日采集 60 秒测试台账

本任务只执行阶段 A。相同最终业务 revision 的两次独立完整采集均不超过 60.000 秒，并通过业务、覆盖、依赖、产物与资源检查后，提交人工审核。200 日补算、跨日定标和正式参数发布等待明确批准；完整因子计算的 300 秒验收另行执行。

## 交接核验

本地原仓库、origin/main、服务器 checkout 初始 HEAD 均为 `ba447868cbaf53935d4d7e8cac6020b87b3bcd30`，本地分支 main。已有 `CONTEXT.md` 修改及其他任务未跟踪文件保留。服务器 GitHub 认证通过，checkout clean，未见相关业务/guard 进程。

R12 的 SHA256SUMS 中全部文件验证通过。2024-01-03、2024-01-08 两个封存日包经当前数学合同、参数依赖、日包内容和 F40 来源校验仍可复用，原 receipt 不修改。六通用核 SHA256 与用户指定值一致；深度源通过验收 bundle 哈希及数值 revision 验证。

服务器预检证据：`/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/selected-collection-60s-20260908-preflight`，包含 `fixed_contract.json`、`universe.json`、`sealed_daily_reuse_validation.json`。

## 固定口径

- 代表日 2026-04-22，是授权 200 日清单第 186 项。清单 SHA256 保持 `1ec2a1bfb58b51d02d8b3a707dad761ff56c505201bd85d9abec5f7a0b0cbf39`。
- 完整 universe 为 2,889 股票日，hash 为 `a5d59104dea6b1a72d62674bb39a6348f3d10b3ddf13f2240dd1bbf279e63960`。
- 证据窗口 `[09:30:00,09:35:00)`；查询保留当日开盘前上下文，三表时间上限均为 09:35:00，不增加下界。
- 预检计数：order 15,211,764；trade 8,008,649；cancel 2,631,192。源表投影和查询 hash 存于合同 JSON。数据库未提供不可变快照 token，不能将日期与行数指纹称为原始内容的密码学证明。
- 新采集 F16 两支持、F31、F40 原始 wall/event gap、F42、RV、p03 和 F40 必要事实。复用六通用核及 F85/Z12，读取与验证计入业务计时。
- CPU 配额 `1600000/100000`（16 核）；extract16、compute16、queue64、parser每流2、worker内部1、materialized_day_limit1。guard 为 memory-max100G、heavy_task、watchdog600秒/check30秒及 CPU progress。
- 每轮新业务进程、新 output/scratch、新空任务内 Numba 缓存，不预热；本轮编译计入。OS/数据库缓存不可控，预检已读取元数据和计数，不声称完全冷缓存。
- output/scratch 为正式根下独立目录，文件系统 fuse.s3fs；现有进度/F40 热文件位于 tmpfs，内存计入 guard。JIT 热目录逐轮记录。
- 独立单调时钟从业务 Popen 前计时，直到全部日级发布与校验完成、业务进程和存活计算子进程退出。guard 与外层总时间另外记录；worker 累计耗时不与重叠阶段相加。

## 正式入口与证据

`run_open5m_selected_date_calibration.py --collection-only-date` 在完整授权清单验证后限制执行日期，复用正式采集和日包发布代码，日级验证后停止。日 manifest 仍保留 200 日授权规模及实际 1 日完成记录。采集范围结果与正式冻结参数交付使用不同 schema。

`time_open5m_selected_collection.py` 在导入业务模块之前启动完整业务子进程，并等待同进程组存活子进程退出。`build_open5m_selected_collection_result.py` 单独检查采集范围、guard 与完整计时，业务正确但超时返回 2。正式 200 日结果构建器保持原要求。

各轮调度 manifest/progress 保存在 `daily_evidence/date=<date>`；日包、输入收据、F40 事实和校验保存在 `daily_supports/date=<date>`。

## 未覆盖阶段

F40 跨日 episode 门、搜索门、成本尺度、一次精确匹配、链长尺度、九参数最终汇总、runtime 发布和正式参数验收均未执行。当前没有 200 日运行批准记录。单日性能结果也不代表完整因子计算性能。

## 实测记录

基线尚未运行。性能门槛尚未验收。

# 深市 328 列因子计算的 Doris 服务恢复与续跑验收

截至北京时间 2026-10-13 03:15，已验收 21/601 日，正在计算 2024-01-24。五个压力日和其余已完成日期均保留。全期验收、封存及正式入口发布仍待完成。

## 服务状态与计算退出

`production-r01` 在北京时间 02:56:32 退出，退出码 1。2024-01-23 的老因子来源缺少完整日面板，撤单来源明确记录 Doris `192.168.204.21:9030` 连接被拒绝。该次尝试已经验收的 20 日保留。

02:58 的 TCP 检查显示两个前端端口均已恢复。03:00:59–03:01:09 连续三轮检查中，两个前端均通过 bootstrap 和 `SELECT 1`，`SHOW FRONTENDS` 显示两个节点均 Alive、Join 为 true；`.22` 为 master，`.21` 的 `LastStartTime` 为 02:56:45。现有证据确认服务重新启动并恢复可读，未确定启动原因。

该次生产 guard 内存峰值 76.3 GiB，swap 峰值 0；业务运行 15,958.70 秒。故障、guard 退出、前端健康检查及恢复后的来源身份见[恢复证据](2026-10-13-szse-model328-service-recovery-evidence/recovery.json)。

## 续跑身份与验证

| 项目 | 已验证状态 |
| --- | --- |
| 运行目录 | `/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/full-601d-20261012T1420Z` |
| 业务版本 | `023b2bb288030c18ffa63586d3e14539e5a927f7`，wangly 的清洁 `main` |
| 续跑入口版本 | `aaaa00d404d1151948186f17f47031a502fc50e7`，已推送 GitHub 并由 wangly fetch |
| 入口文件 | `.git/sirui-run-launchers/aaaa00d404d1151948186f17f47031a502fc50e7/continue_szse_model328_factor_recompute.sh`，字节与该 Git 对象一致 |
| 运行身份 | `8175a4c6a964a93744c0437c5052ecc158dd2975d6e2d210b878e0f8238ea023` |
| 新尝试 | `production-r02`；业务配置、输入、正式参数及列合同沿用原运行身份 |

续跑入口通过 Windows 和 Linux 的 Bash 语法检查。实际运行保留 `production-r01` 的 20 个完整耗时回执，从未完成的 2024-01-23 接续。该日四个来源与合并结果均绑定 `production-r02`，完整耗时 311.000223 秒；五个来源回执、COMMIT 与完整耗时记录已通过对象存储独立读回，哈希和运行身份一致。性能策略为 `record_only`，该日超过 300 秒的指标如实保留。

入口在剩余生产通过后执行全期验收、封存和正式链接发布。日局部失败可追加一次指定的 `production-r03`；数据库或 guard 失败仍停止并保留证据。最终验收覆盖全部生产尝试，要求每个失败来源由后续已验收回执解决。当前尚未满足全期完成条件。

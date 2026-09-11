# 2026-09-11 旧因子优化暂停交接

当前任务按用户要求暂停；BBO 循环优化 d3950ebf3e5d12f20ffbc1f9b1326ba91c359f0c 已提交、推送、精确部署，并完成公司 Linux 345 项回归，40.39 秒、无跳过，guard 退出 0。此源码未进行完整单日重跑，不能写成 300 秒验收通过。后续计算、优化及配置试验等待用户新指令。

完整单日实测的最佳普通日为 6482b8a2 的 480.602882 秒；最佳压力日为 b70c913b 的 1119.627632 秒。两者不是同 revision 最终复验。最新完整且精确比较通过的同 revision 两日基准保留在公司：

- /home/wenjie/hdd-store/outputs/sirui/old-factor-bank/full-6482b8a2-20260422-e8c16q24p1-m80k30-pub16-direct-gzip-r01
- /home/wenjie/hdd-store/outputs/sirui/old-factor-bank/full-6482b8a2-20260113-e8c16q24p1-m80k30-pub16-direct-gzip-r01

前者 2889 行面板、116,750,829 行审计；后者 2883 行面板、189,179,872 行审计，288 个注册输出列齐全。压力日该 revision 为 1149.592295 秒。纯因子业务计时未包含标签；601 日生产、标签和全期评价均未启动。

公司封存目录：/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/optimization-audit-20260911/pause-d3950ebf/。运行身份、回归、资源、诊断、清理清单及保留基准索引均在此。代码改动及逐项实测见同目录报告 2026-09-11-old-factor-300s-optimization.md。

压力日 002202 的函数诊断显示 BBO 事件候选累加仍为主要热点；其 294 个共有面板列、来源身份和订单审计与完整基准精确一致。原比较器因参考面板包含 1932 个该股票全为空的辅助列而失败，原日志保留，另存限定范围对照证明。该诊断不能代替全市场性能验证，也不能当作 d3950ebf 的实测。

本次清理公司服务器冗余 payload 33,271,254,722 字节，5886 个文件；另有部署传输包单列退役清单。保留 R19、完整两日基准、其他旧轮次最终面板、可复用 F40 匹配缓存、来源身份、manifest、日志及剖析。旧目录的 payload_retirement.json 明确其非完整恢复入口；不能按原 manifest 直接 resume。此前暂停的 bb832b7e 压力日临时检查点已由完整验收结果替代并退役。

资源边界不变：实际用户 CPU 配额 16 核；100 GiB guard、重任务互斥、无交换及原 watchdog。公司 /tmp 是计入内存保护的 tmpfs，ext4 热目录有独立用户配额。不得将远程挂载显示的 64P 当作可用空间。未创建 Codex 定时监控或 automation。

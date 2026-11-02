# 1a运行与验收记录

用户2026-11-02授权继续D：米筐参考签收、wenjie→wangly合同传输、wangly一个月核对后全区间33列，截止2026-10-30；仅当该日日线/参考不完整才前推。1b、模型和族状态不变。运行约每分钟检查；米筐连接被占时每10分钟检查，不开第二连接。

## 身份、复用及预算

09:50现场wenjie无米筐进程，wangly无计算进程。wenjie账户摘要218,848,659,186 B/644,245,094,400 B；原并发准入保守基数及全期/其他任务/故障包络投影仍低于配额。系统盘quota使用6,641,924 KiB/10,000,000 KiB，保留至少1 GiB；账户内存16,659,210,240 B。wangly系统盘6,507,220 KiB/10,000,000 KiB，S3传输前另核。完整容量凭证随本报告JSON保存。

参考复用入口`fetch_factor_candidates_references.py`、`normalize_industry`、`RQDataRequests`、`SocketBudget`和原子Parquet/SHA；截止读取直接用全期脚本`signed_json`，先验证冻结内容SHA。原入口在接入米筐前发现签名包装结构不同，未发数据请求；该项修正不改变参考口径。限速625,000 B/s（5 Mbit/s），原生及Arrow线程各1；共享连接先检查，无第二连接。

运行唯一源：wenjie参考`outputs/sirui/factor-candidates/reference/fc-batch1a-rq-20261102-r01`；拟wangly输入`outputs/sirui/factor-candidates/batch1a/fc-batch1a-20261102-r01`，最终两市面板+共用market表+manifest。参考预算32 MiB，计算输入初始2 GiB、最终1 GB以内、热暂存2 GiB，按阶段实际核对。取数、计算、写出可重跑；不铺速度门、多配置测速、恢复矩阵、日收据。首次正式计算前逐项登记科学、执行、全期规模、稳定性、恢复/容量和工期状态。

本地任务目录`D:/MG/_TaskRuntime/sirui/fc-batch1a-20261102/`，预算20 MiB，供代码验证及有界证据使用；服务器两个任务专属detached检出与pycache只服务本次运行。源码、报告和必要摘要入Git；数值留公司服务器。阶段/任务验收后清理无消费者暂存，保留输入身份和恢复源，复查2026-11-09。普通删除前核对路径、链接、未保存成果及进程引用，物理分配未测时只报告逻辑字节。

## 当前状态

参考数据进行中，33列计算尚未启动；完整数值验收未完成。

# 1a运行与验收记录

用户2026-11-02授权继续D：米筐参考签收、wenjie→wangly合同传输、wangly一个月核对后全区间33列，截止2026-10-30；仅当该日日线/参考不完整才前推。1b、模型和族状态不变。运行约每分钟检查；米筐连接被占时每10分钟检查，不开第二连接。

## 身份、复用及预算

09:50现场wenjie无米筐进程，wangly无计算进程。wenjie账户摘要218,848,659,186 B/644,245,094,400 B；原并发准入保守基数及全期/其他任务/故障包络投影仍低于配额。系统盘quota使用6,641,924 KiB/10,000,000 KiB，保留至少1 GiB；账户内存16,659,210,240 B。wangly系统盘6,507,220 KiB/10,000,000 KiB，S3传输前另核。完整容量凭证随本报告JSON保存。

参考复用入口`fetch_factor_candidates_references.py`、`normalize_industry`、`RQDataRequests`、`SocketBudget`和原子Parquet/SHA；截止读取直接用全期脚本`signed_json`，先验证冻结内容SHA。原入口在接入米筐前发现签名包装结构不同，未发数据请求；该项修正不改变参考口径。限速625,000 B/s（5 Mbit/s），原生及Arrow线程各1；共享连接先检查，无第二连接。

运行唯一源：wenjie参考`outputs/sirui/factor-candidates/reference/fc-batch1a-rq-20261102-r01`；拟wangly输入`outputs/sirui/factor-candidates/batch1a/fc-batch1a-20261102-r01`，最终两市面板+共用market表+manifest。参考预算32 MiB，计算输入初始2 GiB、最终1 GB以内、热暂存2 GiB，按阶段实际核对。取数、计算、写出可重跑；不铺速度门、多配置测速、恢复矩阵、日收据。首次正式计算前逐项登记科学、执行、全期规模、稳定性、恢复/容量和工期状态。

本地任务目录`D:/MG/_TaskRuntime/sirui/fc-batch1a-20261102/`，预算20 MiB，供代码验证及有界证据使用；服务器两个任务专属detached检出与pycache只服务本次运行。源码、报告和必要摘要入Git；数值留公司服务器。阶段/任务验收后清理无消费者暂存，保留输入身份和恢复源，复查2026-11-09。普通删除前核对路径、链接、未保存成果及进程引用，物理分配未测时只报告逻辑字节。

## 当前状态

参考数据进行中，33列计算尚未启动；完整数值验收未完成。

## 计算实现的函数级复用决定

`l1_io.fetch_l1_day`直接复用单日范围页及共享SQL/字节预算，读取instrument_daily、daily_bar、st_status、share_structure、adjustment_factor；按月阶段落盘，2个取数进程、每页4解析线程，无额外名额。`build_attention_universe`和`sse_reference.build_day`的上市/退市日包含、普通A股范围及ST/停牌只作注释的合同保持；二者分别限制市场或依赖固定参考布局，本批用一个两市适配函数执行同一上市区间合同，并在已有生产日期对照股票键。不会用T日高低收量筛掉股票。

`signal_horizon.stock_daily_features`的交易日日历重排/shift顺序复用；它固定20个有效日且列集不足，本批依冻结定义用20/15、60/40和GRAIN的20/15，独立窄模块只消费离线L1。`l1_fetch.build_turnover_rate`的volume/circulation_a公式、非正分母缺失直接沿用；其代码校验限制XSHE，不能直接用于两市。历史可比收益采用当日已生效的daily_bar.prev_close参考，连乘形成3/5交易日可比收益，避免用全期最终复权锚回填。稀疏股本只向前as-of填充，无未来回填，左端无锚仍缺失并验收。

行业相对复用`grouped_calibration_precheck._deletion_medians`的精确逐元素删除中位数；外层只按(date,industry)组织，保留有符号值，正规模量先log。新增适配是因为原`hierarchical_centers`还做跨日分层且过滤非正值，不能代替本批行业横截面。每股历史运算按股票块在16个单线程进程执行，跨股行业/market归约在父阶段独立完成，避免嵌套线程超额。

冻结33列逐条来源、缺失、输入截止不变；新模块不调用正式因子引擎或模型。正确性验证使用独立原始窗口标量复算、未来字段扰动、逐列分年/市场缺失率及族内相关；已有格式/资源能力不算数值验收。既有实测仅用于复用取数/IO合同，本批端到端耗时和有效核从本次guard与阶段CPU日志记录，不做配置测速。

# 第7轮小核对入口（2026-11-02）

本入口先提交推送，再在已发布detached SHA上执行。只做第7轮B的小核对和1c上市日龄所需公共日历；不计算因子。

| 已有函数/合同 | 复用决定 | 证据/边界 |
|---|---|---|
| canonical_hash/_sha256_file + pq.read_table(filters) | 直接复用签收哈希、按单日单证券过滤；不实例化可回落下载/写缓存的SignedMinuteSourceClient | 第6轮8样本签收与本轮4项测试 |
| run_factor_candidates_batch1a.py::fetch_day/write_frame/read_checked | 复用既有DorisL1签收月片，仅读取所需24个股票日；不新发SQL、不复制原输入 | 1a输入manifest完整SHA与月片SHA |
| fetch_factor_candidates_references.py::active_rqdata_peers | 复用进程映射/实际TCP连接检查，连接存在即退出75，不初始化新客户端 | 本轮连接阻断测试；wenjie PID53944已有1个连接 |
| rqdata_network::SocketBudget/load_paced_client | 复用时段/收发节流/既有凭据入口，两个事件窗口的股本调用；一次1990起交易日历供上市日龄，1a日历仅从2023开始不足 | 最小请求预算1MiB，不下载行情；所有结果保持有界 |

分钟线：wenjie既有rq1m-full签收日，6股×2026-07-02、07-03、07-06、07-07；逐文件完整SHA，逐请求单日单股240行。日线：wangly只读1a已签收DorisL1月片，24个股票日，不新发SQL。股本：等待wenjie已有米筐连接释放后，同一连接最小读取300308、002594的公告/生效日前后窗口；不以数值随日变化直接证明PIT。上市交易日龄另复用一次1990-12-19起公共交易日历，1a的2023起日历无法给早期上市股票正确日龄。

单核亲和、nice 19、Arrow/IO单线程；早盘窗口拒绝启动。服务器不生成原始逐笔或分钟副本；stdout只含聚合、签收身份、两个短股本窗口和公共日历，本机证据预算64MiB/5000文件。测试及运行结果纳入round7-checks与integration凭证。

## 1c单日投影与输入准入

复用anchors/l1_io的sql_l1_day_page/read_l1_day_page/fetch_l1_day及其百万行、64MiB、120秒、账户SQL槽、超预算二分和Arrow解析。现有share_structure默认只含circulation_a，无法核对FLOAT-04所需total_a，因此仅增加可选白名单投影；默认SQL和旧reader签名保持不变。必须保留order_book_id/date，拒绝重复/未知/表达式列，不增加JOIN或聚合。新增inspect入口只发4股票日×2表的单日单证券查询，结果只用于确认原始字段及语义。

已有test_sse_formal_reference测试单日SQL、分页、历史池和签收身份；新增投影合同/注入拒绝/二分传参及旧调用兼容验证。Windows wrapper相关测试7项通过（见本机d-projection-pytest.log及JSON）。取数前仍按账户合计资源准入，16核基准任务存在时排队；本阶段不计算因子。

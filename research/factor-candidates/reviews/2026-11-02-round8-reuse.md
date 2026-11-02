# 第8轮函数级复用与运行预算

输入与定义沿冻结1c预注册和用户已确认第7轮审核，原预注册/r01不改。B只从r01读RULESET-06与已签收上市日龄，只写06新列；C只生产REOPEN四列，T日全天停牌仅作不给值掩码，数值仅消费T−1及以前状态；D只两次单日单证券15:00–15:35查询。

| 已有函数 | 评核与决定 | 既有证据 |
|---|---|---|
| run_factor_candidates_batch1a::read_checked/write_frame/load_inputs/lifecycle_grid | 直接复用完整SHA、原子Parquet回读、39月片和逐日PIT池；不修改1a入口。B按8个年片并行，C按股票并行。 | 第7轮111,942,082字节8年片原生SHA、3,928,502股票日、pool验证；全量78.934秒、逐股平均10.12核 |
| run_factor_candidates_batch1c::preregister | 冻结文档用公共load_preregister_document回读；族状态/dropped_reason已按审核变化，原函数检查当前族字节不适合复用；绑定r01冻结预注册SHA及原来源快照，冻结文件不改。 | 第7轮29记录与源身份回读，状态变化不能改写冻结科学合同 |
| anchors/l1_io::sql_l1_day_page/read_l1_day_page | 复用账户SQL槽、单日/代码区间、64MiB/百万行/120秒、4线程Arrow和安全错误；增加仅单证券允许的全字段检查，使用单日SELECT *读取表头，避免无日期元数据SQL。默认投影和旧调用保持。 | 既有单日/二分/投影测试；第7轮最大1705行/124402字节 |
| snapshot.query_plan::QueryPlan.for_research / snapshot.io::load_table_code_range | 直接复用D两次trade范围页；code单值、date等值、显式15:00–15:35区间，不持久化原始逐笔，仅有界摘要。 | 现有QueryPlan、共享账户2槽、完整页读取和超预算拒绝 |
| anchors.rqdata_fetch::normalize_suspension_status/BatchManifest.run | 直接复用全天停牌布尔规范化、主键/公共来源、严格缓存SHA与原子分片；MinuteDataset参考方法绑定分钟数据集，不能为独立状态补数调用整个方法而顺带下载行情。 | rqdata_minute_dataset逐256证券取状态的现有实现和已签收参考；不改MinuteDataset/market_minutes/window_check及其测试 |
| anchors.rqdata_network::SocketBudget/load_paced_client / active_rqdata_peers | 复用下载窗口和625000B/s合计限速、每批额度检查；只开单连接，连接前和请求边界核对其他已连接进程，busy时不初始化。 | 第7轮单连接2股本事件+日历核对；既有socket/窗口与busy测试 |
| result_transfer_contract::publish/verify / transfer_wangly_result | scope元数据wangly→wenjie和已签收停牌wenjie→wangly均沿内网固定公钥HTTPS/tar合同，目标_IMPORT_VERIFIED；本机只协调，不中继数据，不用scp回退，不改传输库。 | 米筐PLAN0/3/5/6及现有双向传输合同 |
| verify_factor_candidates_batch1c::equal/json_value / verify_factor_candidates_batch1a::verify_formal_pool | 复用数值容差/原生类别和正式池验证；C独立标量逐日前缀复算10股票日，不调用生产公式生成期望。名义类别不作整数Pearson。 | 第7轮110对照、未来检查、首月/全期及池身份通过 |

## 容量与保留

本机任务目录D:/MG/_TaskRuntime/sirui/factor-candidates-round8-20261102-01a1901d，64MiB/3000文件，测试载荷验收后释放、回执供审核。临时检出按PLAN的/tmp/<账户>-fc-round8-01a1901d，各1GiB包络，tmpfs计账户内存；guard控制2MiB，stderr/成功日志有界。B新年片和manifest128MiB、C数值256MiB、停牌及scope元数据各64MiB/副本，重试64MiB；两个账户新旧/迁移/临时并存按各自峰值核对，不复制r01行情。C恢复所需状态唯一源wenjie/published，wangly/imported带_IMPORT_VERIFIED；新数值在wangly/factor-candidates/batch1c独立RUN_ID。每阶段签收后释放无消费者热副本和检出；审核用数值/状态/回执保留，2026-11-03复查。

启动前分别读取原生桶摘要/硬配额、系统盘quota并保留1GiB、/tmp类型和同账户任务待写预算；摘要滞后保守计未知增量，故障余量单列。wangly纯计算scope最多16核/100GiB、native1；wenjie小下载scope最多1核/8GiB、nice19/ionice3，在父级16核/128GiB硬限内与现有任务合计核对，不修改其他scope。剩余正式计算<30分钟，记录全程，不做速度门或4/8/16多档测速。

C实现只消费is_suspended布尔列及历史日序。reopen_features用连续停牌段和最近已观察复牌事件的向量计算；scalar_prefix另以逐日前缀和逐段回溯复算，不调用生产函数。起点已早于上市日的全上市历史才允许“无历史停牌”；起点前未知不填0，左截停牌段的长度保留null，已观察复牌日龄可得。T日全天停牌只作用户授权的不给值掩码，不声称盘后标志在09:35可知。以当前布尔值为假判定候选可交易日是本轮离线样本选择，未验收实盘状态到达。状态覆盖与BatchManifest逐256证券签收；scope和状态根不包含运行中guard日志，封存后不再写入。

证券代码直接复用rqdata_minute_dataset::minute_stock_code，完整支持沪深A股；不改共享取数模块。恢复沿同一scope、manifest和BatchManifest逐片验SHA，已签收分片只回读不请求，发布者记录执行SHA列表。验收另对照第7轮签收的10个真实停牌样本，生产向量实现与独立逐日前缀在含左截段、多次停复牌的合成序列上对照。

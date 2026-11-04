# 第14轮第3b批：数据核对与下载

执行依据为第14轮PLAN的F部分与第13轮审核第4节。A部分提交为`37e54d9a50d047254a5de7214e6a3c62fff2db2d`，开始时远端main即为该提交。总控确认由用户在本会话转告：2026-11-04 11:31只读核对后，wenjie可执行F2。

## 约束与产物预算

- wangly的深市ETF核对至多4条单日查询，510300分钟前缀核对另1条；计算取数另走获准的单日分页入口、共享SQL名额。
- wenjie只调用米筐、保存和核验下载结果；现有`sse683-bbo-grid-last-side-tk17`的100G内存预算保留。下载guard拟用1核、8GiB、swap 0；以实际账户预检为准，不超过128G减去现有100G的余量。
- wenjie结果唯一保留源拟为`/home/wenjie/hdd-store/scratch/sirui/factor-candidates/round14-batch3b/fc-batch3b-inputs-20261104-r01/`，数据预算2.5GiB（公告最多2GiB、ETF分钟线256MiB、权重与控制证据64MiB），不在home系统盘写结果。公告先取一个月估量，超过2GiB不取全期；全部米筐调用共用每日10GiB额度计数，不足时保留断点分日续取。
- 两账户09:35–15:00全部下载合计限速5Mbit/s，复用`rqdata_network.SocketBudget`。经本机中转安排15:00后进行，源与目标内容SHA核对后才使用。
- 本机任务根拟为`D:/MG/_TaskRuntime/sirui/factor-candidates-round14-batch3b-20261104-01a1a09c/`；控制、测试与必要证据预算32MiB，下载中转峰值2.5GiB。中转最后消费者完成并确认wangly签收后清理；测试载荷在各轮结束后清理。源码与报告进Git。复查日期2026-11-11，不自动删除。
- 临时检出预算128MiB，本会话同时最多一份；服务器只运行已推送SHA。已有环境只读复用，不新装依赖。
- wangly小查询控制证据预算4MiB，保留于`/home/wangly/.local/state/sirui/fc-round14-batch3b-20261104-01a1a09c/`，不保存原始L2行，原始L2行不落盘。首轮guard默认在S3留下6447字节唯一审计JSON，保留；成功轮guard及其余控制证据位于该ext4控制根。

## 开发前复用评核

|能力与函数|复用决定、差异及证据|
|---|---|
|`check_factor_candidates_batch3b.CallLedger/trade_summary/announcement_summary/admit`|复用请求尝试计数、方向覆盖和公告全部字段及索引身份。第13轮13项测试通过；10条小查询10807行、1.04MB、guard墙钟3.513秒。第14轮另设入口和4+1查询预算；原入口要求沪市签收，不适合本轮“用户转告总控确认”的门禁，保持原入口不改。|
|`snapshot.query_plan.QueryPlan.for_research`、`snapshot.io.load_table_code_range`|直接复用单日代码范围、行数/字节准入和账户共享SQL名额。委托、成交使用其各自已定义字段，L2原始行只驻内存。|
|`check_factor_candidates_round12.ordered_trades/prefix_check`|复用按逐笔累计成交量精确定位分钟末笔及close的检验。ETF在2026-07-03适用沪2023版基金连续竞价至15:00，不能复用股票14:59量必为0的调用层断言；分别核09:31–09:35及14:5x。|
|`algobench.anchors.rqdata_minute_dataset.RQDataRequests/quota_remaining`|复用每次业务调用前后get_quota、额度消耗、耗时及QuotaWait记录；小调用、权重、分钟线和公告使用同一请求账。|
|`rqdata_network.SocketBudget/load_paced_client`|直接复用单连接、交易时段和字节节流；本轮不再使用原第13轮的沪市签收门禁。|
|`rqdata_fetch.normalize_price_bars/_atomic_write_parquet`|直接复用分钟身份、数值与重复键校验，ETF显式传入完整证券后缀；按月小分片控制单次驻留，旧全市场股票runner含未授权股票下载，不能整体调用。|
|`algobench.read_cache.set_read_cache_policy/release_read_cache/sha256_file`|下载进程显式启用drop_cache，哈希与回读后释放干净页；沿用全量分钟线runner的GC、Arrow池释放和malloc_trim，避免页缓存累计计入cgroup。|
|`result_transfer_contract.publish/verify`|复用不可变清单、完整哈希和目标签收；旧传输器的服务器间HTTP不符合本轮“经本机中转”，只复用签收合同，不照搬传输路径。|
|`algobench.formal.preregister.load_preregister_document`、族目录校验器和总览生成器|直接复用预注册和登记契约；总览按PLAN先pull再生成，不手工合并。|
|`algobench.factor_candidates_batch1a.history_z/industry_relative/positive`|直接复用此前60/至少40观测、样本标准差、剔除本股后的精确行业中位数及正分母。行业相对另按批准合同要求至少5名其他有效成员。ETF选择先于个股映射，历史标准化在ETF自身序列上做，才能固定本日ETF回看。|
|`run_factor_candidates_batch2.read_inputs`、`base.lifecycle_grid/attach_industry`、`SignedMinutes`|复用1a/1c原始日线、逐日股票池与严格滞后行业，以及已封存股票分钟线的完整身份。旧batch2的计算、字段选择和冻结注册表不适合本轮九列，不能整体调用。新数值入口只处理ETF压力、分钟收益差和日期公告。|

## F1：深市ETF位置与名单

2026-07-03全天、单代码核对结果如下。4条均通过公共研究网关成功返回，合计0行、0字节，不是查询错误或取时窗为空；结论只覆盖这两只产品、这一天和这两张表，不能外推为所有深市ETF全期不存在。

|代码|L2委托表|逐笔成交表|
|---|---:|---:|
|159915|0行|0行|
|159919|0行|0行|

按F1采用9只沪市ETF：510050、510300、510500、512100、588000、512800、512880、512480、512170。ETF-PRESSURE不含159915直接暴露，因此存在创业板ETF覆盖缺口；创业板股票仍在原PIT池，若属于其他ETF指数仍保留其映射。ETF-LEAD仍冻结10只，即上述名单加159915。159919只作为数据位置探针，不加入两族名单。名单冻结不等于当前跟踪指数、历史权重、分钟线或公告已经核实。

成功运行账户wangly、dataserver-2，代码`1efc11fb1638ca298f1284f9266a7ca3237da3e2`。服务器原始时间12:24:29.279–12:24:30.202，约比本机北京快79秒；只在同一时钟内计算耗时。业务墙钟0.921267秒、CPU 0.037216秒；guard墙钟1.516429秒、CPU 0.467368秒、平均0.308203有效核、内存峰值94035968字节、swap 0，退出0，无OOM或guard强杀。账户共享SQL上限2，四条串行，F1预算4/4已用完。F3的一条510300全天成交查询尚未用，不在分钟线到达前消耗该额度。

原始查询账在`/home/wangly/.local/state/sirui/fc-round14-batch3b-20261104-01a1a09c/doris-evidence-r2.json`，SHA `743d4eed4fdfcd9d9d6b7951650c97423142b7a8383e1b6040a622dad0a7a426`，9238字节。成功guard完整JSON SHA `83b550e4d1b6cf79d754d2a5ff1ac0a31257c3fe348588668b38570748b47930`，6461字节。首轮入口页面上限曾设为128MiB，被公共64MiB策略在SQL提交前拒绝，实际SQL尝试0；已修正为继承公共上限后完成上述4条。首轮真实错误及guard保留，未把失败入口计作已完成查询。

## F2、F3：待执行项

总控可用确认已收到，时间2026-11-04 11:31；它不替代实际资源准入。初始wenjie的`guard-sse683-bbo-grid-last-side-tk17-ffbe1b7b.scope`配置CPUQuotaPerSecUSec=16s、MemoryMax=100GiB，新增1核会超过账户16核。本会话未修改scope；用户随后明确“等待当前scope释放资源了再进行当前任务”。最近只读观察已见另一个实际活动scope `guard-sse683-bbo-grid-last-side-tk21-f8351e40.scope`，仍配额16核，故下载还未启动。不对其他会话续算的科学状态作判断，也不接管、恢复或终止其进程。

截至本版，米筐业务调用0：映射0/1、2023-06-30权重0/10、公告小调用0/5、后续月末权重0、ETF分钟下载0、公告样本月和全期下载0；SDK尚未初始化，供应商额度尚未查询，不能报告当天剩余额度。米筐数据下载0字节，wangly导入路径/SHA均null。F3实际查询0，分钟前缀结果未测量。等待资源后须重新验收，成功后再补本报告的实际调用、配额、网络量和签收身份。

## 登记、预注册和验证

四族九列均已登记，ETF-PRESSURE使用9只，其余采用用户批准的日期公告和分钟收益定义。登记提交`60f120db7757d3e101894ceb93e596894f34d1be`及`2a1c79861b0450d50f78ef4b738a5b01f96e62f4`，四族保持reviewed。预注册和计算PLAN提交`8d5cb70c1cc6fccba533e50d40cbee2ab744b20d`；公共加载器回读通过，9条definition与登记Git blob逐字一致，Git blob SHA逐一相同。输入内容SHA须待真实下载及导入后绑定，不将未取得的数据写成完成。

本机最终相关测试：位置核对7项、米筐小调用账6项、ETF数值10项、签收池元信息2项，均通过；每轮先检查无其他pytest，再用`run_windows_pytest.py`。这些是程序契约验证，不代表真实米筐核对、生产速度门或九列验收。元信息导出代码`20d71b49971595fdc42c82b7330ada187cd38ca4`已发布；服务器同步与业务运行状态另按实际进度补记。

本版为F1完成后的阶段记录。速度门尚未运行，未作全期≤6小时判断，未生成第3b批因子值。未完成项继续按第14轮PLAN逐项推进。

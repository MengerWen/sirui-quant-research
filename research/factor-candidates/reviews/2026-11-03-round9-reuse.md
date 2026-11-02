# 第9轮复用、运行前验收与产物预算

范围以第9轮PLAN和用户2026-11-03决定为准。A三个提交分别为bd23fce4、b17b549e、c1983c74。B只归类707个股票日；C另写120日窗口；D仅13个market列，不进模型。

| 函数与调用链 | 复用决定与依据 |
|---|---|
| round8::source_manifest/read_part；batch1a::read_checked/write_frame | 直接复用冻结r01、逐片SHA和Parquet完整回读。第8轮3,928,502股票日及8片验收可回读；B只筛异常键，C沿用池，不复制行情。 |
| factor_candidates_batch1c::stock_features/native_state/limit_category | 已读实现：RULESET-03仅将st_status.is_st的0/1映射为普通/ST或风险警示，不消费instrument_daily.special_type或名称。B回读原始is_st、special_type、status与真实限制价格，不改公式或输出。 |
| anchors.l1_io::read_l1_day_page/sql_l1_day_page | B证券名称缺少缓存，复用单日单证券白名单投影和账户共享SQL槽；最多2查询worker，Arrow每页4线程，总scope8核。已有单日、投影、预算及共享槽测试沿用。 |
| factor_candidates_round8::reopen_features；round8_reopen::load_states/scalar_prefix | 扩展可选固定窗口，保留旧默认行为；停牌段长度、复牌日龄及T日掩码复用。独立逐日前缀验证新窗口边界、左截段、上市不足120日与未来状态扰动。旧版端到端193.606秒、CPU62.456秒，主要耗时在S3读取/发布。 |
| formal.preregister::load_preregister_document | 直接读独立四记录修订文档。现有base_registry禁止替换records，故修订不用该overlay机制；文档明确替代v1同ID、用户决定和审核commit，不改加载器或v1。 |
| rqdata_futures_contracts::active_contracts；factor_candidates_batch1a::history_z | D复用事前listed_date/last_trading_date筛选，按到期日排序取实际近远月；复用滞后60日、至少40有效、样本标准差。原取数类负责下载，不能整类实例化；计算只读已签收daily.parquet和合约属性，不读分钟载荷、不建米筐连接。 |
| round8::native_readback；artifact_io::ObjectPublication；run_guarded | 直接复用原生对象完整SHA、guard资源/早盘冻结与遥测。每阶段新RUN_ID，源只读。 |

B输入为两版RULESET、1a日线/ST月片、1c参考月片和有界名称查询；C为签收停牌状态及r01/r02池；D为已签收期指日线、属性及1c交易日历。整数/类别精确相等，数值复算沿既有equal容差。C、D验收要求不缩减；预计各阶段少于30分钟，依计算效率规约直接运行记录全程，不增加4/8/16档测速。科学定义已由PLAN和审核确定，brainstorming只用于核对需求与边界，不重开用户决定。

本机任务目录`D:/MG/_TaskRuntime/sirui/factor-candidates-round9-20261103-01a19d0e`，预算64MiB/3000文件，消费者是明确节点测试和报告收集；测试载荷验收后释放，运行回执供审核，2026-11-04复查。正式源码、报告保留Git为唯一来源。

wangly临时detached检出`/tmp/wangly-fc-round9-01a19d0e`，源码包络1GiB；B报告8MiB，C数值256MiB，D数值/选择/验收16MiB，控制与失败余量64MiB。S3新增峰值不超过344MiB，沿用既有源不复制；tmpfs内存包含检出、输入、worker与发布缓冲，C按16核/100GiB上限、预计实际低于12GiB，B8核/16GiB，D小型向量1核/8GiB。各自guard串行，不叠加账户预算。阶段完整签收后删除无消费者的自有测试载荷和临时检出；源与新值供审核及后续离线读取，复查日期2026-11-04。

2026-11-03 00:23北京时间现场：wangly无业务scope；常规main干净，HEAD f3a20cf7；系统盘配额10,000,000KiB、已用5,791,072KiB；/tmp为tmpfs。00:25附近原生桶摘要293,241,196,533字节，硬限500,000,000,000字节。启动前刷新资源、容量和其他任务待写预算，并在各阶段回执记录准入；不能用此快照代替后续现场。wenjie不运行本轮计算。

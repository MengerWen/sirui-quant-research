# 第3b批：ETF与公告九列计算计划

本计划执行第14轮F部分。定义冻结于`factor_preregister_candidates_batch3b_v1.yaml`，逐字对应登记提交`2a1c79861b0450d50f78ef4b738a5b01f96e62f4`中的四族、九个变体。登记和预注册不表示输入已经签收或计算已经完成；实际输入、调用、速度门和验收分别见本轮checks与acceptance报告。全部列通过各自门禁后才可计算，不进入模型。

## 日期与信息截止

公共日历取第7轮B3已签收的8753日，规范内容SHA为`0c589f6cd9036f9d3f82389520f4ba5867366ebfbe28c0776ff118ca4b235066`。研究日期为2023-08-31至2026-10-30，共764日；前81日热身，正式683日从2024-01-02开始，逐日PIT池正式股票日3517578。上市、退市、停牌和ST标记沿用1a/1c签收结果，不能以流动性筛选改变池。

ETF-PRESSURE只消费逐笔成交`data_time`在[09:30,09:35)的记录；公司`side`只认B/S，P07未知方向和95%金额覆盖按冻结定义处理。ETF-LEAD只用09:31和09:35分钟线的close、volume，以及历史09:31–09:35五根线成交额作选择。规则中的阶段称为连续竞价（沪、深两版2.4.2/2.3.2，摘要第12.1节）；分钟线标签须通过510300/2026-07-03前缀检验。该日沪市基金13:00–15:00属于连续竞价，不能套用股票14:59量为零的断言（沪2023版2.4.2、4.1.3）。ETF价格精度为0.001元（两所两版3.3.11）。指数权重只代表披露暴露，不代表基金当日PCF或实际申赎（摘要第12.4节，沪ETF细则第十八、十九、三十条；深基金细则第二十八、三十条）。

公告只用`info_date≤T`且`create_tm<T日09:35`的记录。米筐没有as-of版本、历史记录可能改写，这是用户已接受的限制，不能将“无法证明永不改写”设为额外门禁。事件白名单、排除标题、可见报告期及去重合同按冻结definition；当前五次样本仍须核对真实字段和分类枚举，未知身份不得编造或按无事件填零。

## 输入和身份

|输入|保留源、冻结身份与准入|
|---|---|
|股票池、ADV日线|`batch1a/fc-batch1a-20261102-r01/inputs/manifest.json`，SHA `ce23363e5c81c91199224cc16feebacb5229064925168197ccb27dacbe654e4a`；逐月片SHA回读。ADV为T之前20日，至少15有效日，不再查询日线。|
|行业|已导入的`factor-candidates-reference/fc-batch1a-rq-20261102-r01`，manifest SHA `1abaae96ad2a2d604b84801a0468b77ceade80d0e4df2ce559534137ebdcc0db`；严格snapshot_date<D−1。|
|ETF逐笔|9只沪市ETF单日分页，[09:30,09:35)，研究网关、账户共享SQL名额；各日统计与查询身份SHA写入运行manifest，原始L2不落盘。F1四次深市查询均空，PRESSURE无159915直接暴露，创业板股票本身不剔除。|
|当前ETF映射|10只名单已锁定，`instruments`实际映射待本轮调用核实；当前映射不宣称历史PIT。|
|月末权重|10指数，2023-06至2026-08的39个月末最后交易日，390个唯一请求；2023-06-30十份小调用成功后直接复用，新增380份。保留接口小数比例。D在M月用M−2月末或更早最新一份；缺月不能当无成分。|
|ETF分钟线|10只，2023-12-01至2026-10-30，1m、不复权、OHLC/volume/total_turnover。月分片回读、哈希和导入签收后使用。|
|股票分钟线|已导入`rqdata-1m/rq1m-full-20261031-r01`，TRANSFER_MANIFEST SHA `1fdbbf7df987e24e99b07b9eafec37125f2d88bdb9a4aa518232fe56ccc8bc4f`；prior源`rq1m-szse-signal-20261029-r01`为`51bea75412779bda89d2752ceeaae7729a0a20969da188b45845f6939c7da3d2`。禁止新增股票分钟线下载。|
|公告|全字段元信息，回看2022-01-01至2026-10-30，覆盖首个热身日前的完整年度定期报告周期；股票代码取1a全期PIT池并集，不能只用2024年起分钟线并集。先取2026-04整月估量，以实际行数、落盘字节、RQ额度字节和网络接收字节分别外推，全期字节上界取各项最大值×全期自然日数/30。超过2GiB停止公告全期；不超过但超当天剩余额度时分日续取。|

新输入的内容SHA尚未产生，不能预填。下载manifest须逐对象绑定SHA、行数、字节、请求参数、代码版本及实际配额消耗；运行manifest引用完成的源清单和wangly `_IMPORT_VERIFIED`签收。没有签收的整项数据不生成伪完整列。

## 函数级复用

|公共能力|本轮调用及边界|
|---|---|
|`run_factor_candidates_batch1a.read_checked/lifecycle_grid`|逐月验证并投影上市元信息，沿用上市区间与沪市同日成员规则。元信息导出只保留四列，避免调用旧batch2全宽合并及无关停牌校验；正式面板仍核对签收池键。|
|`run_factor_candidates_batch2.read_inputs`、`base.attach_industry`|正式计算复用签收日线和严格滞后行业，原batch2整套计算与冻结注册表不复用。|
|`run_factor_candidates_batch2.capacity_admission`|复用既有账户固定基数、退役抵扣及模型清单凭证，额外预留本批4GiB；不会以较低账户摘要重置基数。容量单项检查不表示科学输入或正式运行已经放行。|
|`snapshot.QueryPlan/load_table_code_range`、账户SQL限额|按ETF代码、单日分页，64MiB/100万行的公共页面上限；归约与SQL槽分开，不以增加并发SQL绕过共享限额。|
|`factor_candidates_batch3b.trade_flows/lagged_weights/mapped_pressure/pressure_industry`|已实现冻结P07、整数千分元金额、原始比例权重和剔除自身后的行业中位数；复用公共`history_z`、`industry_relative`，不另造近似公式。|
|`factor_candidates_batch3b.minute_primitives/etf_lead/historical_etf_turnover/choose_etf/lead_histories`|端点有成交、95%覆盖和同一只ETF历史序列；先计算ETF历史，再按当日选中ETF映射个股。股票2023年分钟线缺失，LEAD热身缺失及正式初期不足40观测为结构性缺失。|
|`prepare_szse344_model_inputs.SealedImport/SignedMinutes`|复用封存源身份与小块读取，不重下载股票分钟线，不把同日其余235根线带入特征。|
|`RQDataRequests/SocketBudget`|每次业务调用前后get_quota，共用单请求账与每日10GiB额度；交易时段使用公共限速。只下载授权ETF及公告，不能调用股票全市场下载runner。|
|`rqdata_fetch.normalize_price_bars/_atomic_write_parquet`、`read_cache`|复用键校验和原子写入；本轮补完整回读与SHA，哈希、回读后fadvise释放干净页。按分片回收Arrow池与驻留内存，不以全局drop_caches操作其他任务。|
|`result_transfer_contract.publish/verify`|复用不可变发布与签收清单；字节必须wenjie→本机→wangly，旧服务器间HTTP传输器不适用。|
|`load_preregister_document`、catalog校验及overview渲染|公共加载器回读、逐字定义一致。更新总览前pull，基于已提交目录加本会话族文件重新生成。|

## 资源、存储和恢复

wenjie只做F2调用、下载及下载产物的序列化/完整性核验，不做因子计算、不查Doris。总控11:31确认已经收到；用户随后要求等现有scope释放资源再开始。下载前重新检查账户CPU总额≤16核、内存配额与可用空间。不得改变或终止现有沪市scope。下载guard拟1核、8GiB、swap 0，位于128GiB减100GiB预留内；如资源预检失败不启动。系统盘保留公共安全余量，结果只写`/home/wenjie/hdd-store/scratch/sirui/factor-candidates/round14-batch3b/fc-batch3b-inputs-20261104-r01/`。

下载源预算2.5GiB：公告≤2GiB、ETF分钟线256MiB、权重和控制证据64MiB，余量用于分片原子写与失败保留；超预算不擅自扩容。实际下载前同时核对S3账户用量、在途增长和安全余量。交易日08:50–09:35不查询、计算或下载；09:35–15:00两个账户全部下载合计≤5Mbit/s。中转安排15:00后，届时也要重新核对窗口和资源。

wangly输出为`/home/wangly/hdd-store/outputs/sirui/factor-candidates/batch3b/fc-batch3b-20261104-r01/`。新增导入预算2.5GiB、最终列与统计预算512MiB、验证和恢复余量1GiB；速度门测出超界时重新准入，不直接启动。只持久保存每日ETF净额/方向覆盖/成交额、分钟端点与历史选择所需五线成交额、公告身份元信息及每日时钟/审计统计、最终面板、验收清单，不保留L2原始行。阶段输出不可变，完成manifest、SHA和完整回读后才可续用；中断恢复逐对象复核，不覆盖已有RUN_ID或把部分阶段标complete。

CPU重阶段在其他任务已释放资源后使用最多16核；SQL仍共享2槽，Arrow/BLAS线程计入总额，进程池按实测驻留与内存上限准入。至少给出实际CPU秒/墙钟、有效核、吞吐、内存峰值、IO和输入/输出字节。温缓存、单日样本或末批成功不能代替全期稳定性证明。

本机控制与测试预算32MiB、中转峰值2.5GiB，任务根`D:/MG/_TaskRuntime/sirui/factor-candidates-round14-batch3b-20261104-01a1a09c/`。每次测试前检查pytest互斥，使用`run_windows_pytest.py`。中转在wangly签收后逐文件核对、用PowerShell原生命令删除；验证失败保留载荷。临时检出同时最多一份，最后消费者退出后核对引用、未提交文件与独有提交再移除。唯一下载源、签收结果和审计证据保留，2026-11-11复查，不自动删除。

## 速度门与逐列验收

先通过输入身份、F3分钟切分、内存/容量及独占测速准入。用已签收日线成交额分层选未取过的日期，覆盖高量日期及制度切换前后；冷读完整边界，计入取数、归约、历史列、回读、验收、发布和收尾。可并行CPU重阶段比较4/8/16核，选择实际端到端更快且内存合格的配置；SQL/网络串行瓶颈单列。记录实测日期、长尾、吞吐、CPU秒和内存，不将模块单测时间当生产外推。

全期外推≤6小时直接运行，超过则停止计算并报告瓶颈；输入或资源未就绪则报告“未测速、未外推”，不能填0小时。失败限定在相应列/族，其余具备输入的列照常执行，不能为凑九列输出全NaN占位结果。

每列独立选择10个前缀，从原始签收输入截断重算，覆盖新股、停牌、无端点成交、缺成分覆盖和高量日期；缺失与数值均须一致。另分别改动T日09:35:00及以后逐笔、09:36及以后分钟线、create_tm≥T日09:35公告，以及T之后全部数据，当前列不得变化。按列/年/市场报告缺失率与原因；market两列每天跨股同值。输出批内以及与第2批、第3a批已签收列的|r|>0.95配对，保留样本数，不自动删列。

列通过后才填族状态`computed`、预注册链接和实测最大绝对相关系数；未通过或受阻保持`reviewed`。checks报告记录F1–F3与调用/下载/导入证据，acceptance报告记录各列速度门和验收的实际完成状态。

# 第3b批：计算准入与验收状态

F1、F2下载和F3指定边界核对已完成，四族九列已登记、预注册。五日源原语试读完成后，九列端到端速度门r02正在运行；全期计算与逐列验收尚未执行，新增全期签收因子值0列。用户2026-11-04 16:59:44.807通知V4占15核后，本批保持等待；收到模型线明确释放通知并独立复核空scope、重新准入后继续。四族保持reviewed，不进入模型。

## 输入与运行身份

全部本轮米筐调用实际在wangly、dataserver-2，用户15:36:15.317授权该账户直接使用米筐；wenjie米筐调用0次，其沪市scope未修改、停止或接管。1712次业务调用完成390份权重、35份ETF分钟线、1281份公告分片。公告全期3728521行、153943911字节；完整下载源已发布回读签收，1715个载荷文件、209565345字节，清单SHA `56f819a216843acda8f70cce3be8e84e0376fef4fc08211765b1418178f137cf`。F3独立样本已签收，15/15指定边界通过，详见[checks](2026-11-04-round14-batch3b-checks.md)。

正式输出根为`/home/wangly/hdd-store/outputs/sirui/factor-candidates/batch3b/fc-batch3b-20261104-r01/`。其中保留`runs/etf-source-r01`和`runs/lead-source-r01`的已签收源原语、`work`中的测速原语及输入签收凭证；这些属于计算输入和恢复材料。最终列目录、COMPLETE和签收列均未生成。

登记冻结提交`2a1c79861b0450d50f78ef4b738a5b01f96e62f4`；预注册和计算PLAN首版`8d5cb70c1cc6fccba533e50d40cbee2ab744b20d`。9条definition与登记Git blob逐字相同。执行及核验代码已推送`d316b86d8aea6cfc9366d24972395810866c4a43`，远端main包含该提交；服务器本批detached检出已同步到`eac2c7a30577ffffab3b089665fd53f2de9f7e9d`，r02速度门按该SHA运行；常规main保持`02a223e70b7e84dfc290e89964720446b3056a33`，未被本会话切换。

## 容量准入

复用`run_factor_candidates_batch2.capacity_admission`，保留固定账户基数、完整模型包络和退役抵扣，另预留本批4GiB；没有用较低当前摘要重置原基数。

|轮次|服务器原始北京时间|代码|结果|
|---|---|---|---|
|r01|13:17:07.777–13:17:38.290|16d9c484af016fb410a79286135e58ea21c70f79|原生退役清单请求超时，未准入|
|r02|15:49:51.783–15:50:22.561|3d00a0d00d47ebff560cd6b63038f6286d8d155e|同一原生1000对象大页请求超时，未准入|
|r03|15:56:41.168–15:57:16.004|610cb64905326a2b58ece06112ce4a86440174eb|原生16对象小页完整翻页，容量单项通过|

r03完整验证516个退役对象仍不存在，保留固定接收基数433484498760字节、已有材料与完整模型包络、其他在途7516192768字节、失败余量20000000000字节。公共外推489081720087字节，加本批4GiB为493376687383字节，小于账户500000000000字节。函数墙钟34.835866秒、CPU0.467461秒；guard墙钟36.049654秒、CPU1.546025秒、平均0.042886有效核、内存峰值189059072字节、swap0，退出0。

容量结果`/home/wangly/.local/state/sirui/fc-round14-batch3b-20261104-01a1a09c/capacity-result-r03.json`，SHA `208e1799d0cd162dd5bd1e8da377109200c7168658de4d51b5a744590440f7de`；完整guard SHA `418c324f74cff248d2070fcd4bb937d7a081836c3d18c9496b167dacc660cbc7`。前两轮真实失败凭证继续保留，同名JSON列出三个结果的身份。r03只证明当时容量单项通过，不能替代科学输入和速度门；V4释放后已重新核资源并取得r04容量凭证，见释放后执行记录。

## 五日源原语试读

以下均在资源等待通知之前执行，代码`f0584ba15966de2d8148435002221cd3ee61b9d4`、账户wangly。只测源读取与每日充分统计，没有生成九列因子，没有作出全期运行准入。

|阶段|日期|业务时段、墙钟|实际与有限外推|
|---|---|---|---|
|9只ETF逐笔|2026-01-14、2024-08-13、2024-10-24、2026-10-22、2026-10-29|16:37:10.523–16:37:32.953；22.430063秒|45条单日查询；均值全期3104.655秒、单日长尾外推5015.556秒，仅取数|
|股票分钟源|2026-01-14、2024-08-13、2026-09-10、2026-10-22、2026-10-29|16:37:47.377–16:37:59.208；11.831675秒|五日源字节86579388，端点股票数5167/5089/5206/5218/5216；读取全期外推1616.200秒|

ETF逐日返回38291/11618/46435/41255/52722行，日墙钟10.5184/13.1297/10.0131/3.9280/3.0476秒，CPU0.1970/0.1459/0.1782/0.1716/0.2079秒。股票源各日墙钟6.7270/8.2804/8.1869/9.8950/8.6718秒，CPU0.6199/0.8660/0.9197/0.9217/0.9254秒。原始逐笔不落盘；复用已封存股票分钟片，逐源09:36以后改值不改变端点归约。S3缓存温度未验证，不能称为完整冷缓存测速。

ETF源guard墙钟46.571893秒、CPU22.922799秒、0.492202有效核、内存峰值4344299520字节；股票源guard26.050799秒、CPU16.989944秒、0.652185有效核、内存峰值4343762944字节，二者swap0、退出0。guard包含输入验签与启动，业务试读另计。源试读主要受查询与IO限制，不把16核配额称为16核实用。已验签原语将按文件SHA直接复用，完整速度门仍计入原始取数长尾。

## 九列验收状态

|变体|状态|独立前缀|缺失率、未来信息、相关性|
|---|---|---:|---|
|VAR-ETF-PRESSURE-001-01|未计算，reviewed|0/10|未执行|
|VAR-ETF-PRESSURE-001-02|未计算，reviewed|0/10|未执行|
|VAR-ETF-PRESSURE-001-03|未计算，reviewed|0/10|未执行|
|VAR-ETF-LEAD-001-01|未计算，reviewed|0/10|未执行|
|VAR-ETF-LEAD-001-02|未计算，reviewed|0/10|未执行|
|VAR-ETF-LEAD-001-03|未计算，reviewed|0/10|未执行|
|VAR-EVENT-AGE-001-01|未计算，reviewed|0/10|未执行|
|VAR-EVENT-CONGESTION-001-01|未计算，reviewed|0/10|未执行|
|VAR-EVENT-CONGESTION-001-02|未计算，reviewed|0/10|未执行|

完整端到端外推为null，未判断≤6小时，正式全期实际耗时为null。逐年、逐市场缺失率、高相关对、market每日同值和最大绝对相关系数均未验收。不将未运行的缺失率填0或100%，不输出全NaN占位列。

本机执行链9项测试通过，包括合成数据九列90个前缀、真实Parquet不可变写入、覆盖不足例、独立标量与相关系数分母、模型释放时间和保护窗时钟。随后执行器4项测试复跑通过。每次先核pytest互斥，再用`scripts/run_windows_pytest.py`，证据在同名JSON；这些测试不等于真实九列生产验收。

## 保留源和待完成项

已签收池元信息367823字节、SHA `0626201218ede8af676cf008d92cbef27d42222a17ff3eb62e9c198d91e3f0ae`；研究764日、热身81日、正式683日3517578股票日、公告代码并集5328。公共日历8753日与严格滞后行业身份沿用原签收源，未新增日线或股票分钟线下载。

本会话早期wangly临时检出两份已在无引用、无独有成果后移除，共3868文件、87188733逻辑字节；wenjie临时检出已移除，1550文件、20456744逻辑字节。当前唯一临时检出`/tmp/wangly-fc-round14-f-01a1a09c`留作后续运行。必要下载源、原语和审计证据保留至本轮审核，2026-11-11复查，不自动删除。本机已验证清理396文件、4981624逻辑字节，新增测试样本待收尾，日志和控制证据保留；没有测量分配块变化，不将逻辑字节称为实际释放空间。

模型线释放、重新预检和完整源封存签收已完成。当前执行完整热身加第一季度速度门，计入全部核验与发布收尾；外推≤6小时则直接全期并逐列验收，否则按PLAN停在速度门。单项受阻仍完成其余具备条件的列。最终更新四族状态、重新生成OVERVIEW、完成自有暂存清理及报告推送。

当前目录校验通过：72维度、64族；computed 22、in_model 8、reviewed 30、idea 2、parked 1、rejected 1。本会话未将未验收族提升为computed。

## 已推送提交

下列本会话第14轮提交均已核对为远端main祖先；运行阶段的实际SHA分别列在上文与checks，同名JSON保留完整身份。

|SHA|用途|
|---|---|
|`1f903e3599ab0edf02395933e916eb8b0285d520`|feat: add bounded round14 Shenzhen ETF location checks|
|`1efc11fb1638ca298f1284f9266a7ca3237da3e2`|fix: inherit shared page limits for batch3b ETF checks|
|`60f120db7757d3e101894ceb93e596894f34d1be`|feat: register ETF minute lead and date-based announcement variants|
|`1927f8a0444a4735126c14d0dcf7eddb712cad77`|feat: add quota-accounted batch3b RQData probes|
|`138273f28a926f3f1f318b94a4772e09a494eca2`|feat: implement approved batch3b ETF numerical contracts|
|`2a1c79861b0450d50f78ef4b738a5b01f96e62f4`|feat: register nine-ETF pressure variants after Shenzhen checks|
|`8d5cb70c1cc6fccba533e50d40cbee2ab744b20d`|feat: freeze batch3b nine-variant preregistration and compute plan|
|`20d71b49971595fdc42c82b7330ada187cd38ca4`|feat: derive batch3b announcement universe from signed PIT inputs|
|`e2e7bb6749155e6802ca143e1c02e0dc58cc060a`|feat: add resumable batch3b ETF weight and minute downloads|
|`5cd53ddc50c6b6a78d0370ffb0b9c98eb7a90c03`|docs: record four ETF location checks and pending batch3b inputs|
|`cc8ded119a7af74545c97b8be12c467fcbab53d7`|feat: check ETF minute prefixes with the approved single-query budget|
|`876b78063ecb84dec198e592bbed28a822ea07f7`|feat: retain complete batch3b announcement probe identities|
|`16d9c484af016fb410a79286135e58ea21c70f79`|feat: check batch3b storage against the signed account baseline|
|`9051fe825129de5896603af7b2c8e4403299d6d4`|docs: record batch3b capacity stop and unmeasured acceptance|
|`d7b8c561236b5c29317e710e24dce56c0bd0a31d`|fix: inspect batch3b instrument payloads without implicit SDK requests|
|`b58fb849edd1b75c0f4c56db57653bce53bd0d2e`|feat: gate batch3b announcement downloads with a quota-accounted sample month|
|`9bd1c625059ff3eafd83fed3fd1467c302107017`|fix: enforce batch3b download windows against the reference clock|
|`ae0233178c1a51bd8eeab3bf09c823025e864c16`|fix: cap batch3b requests at the authorized daily RQData allowance|
|`4df49e722eea2e1594a31c1c801d28b0630169b9`|fix: preserve undispatched batch3b probes across resource waits|
|`e562db72824a6ec8b932291c9b148df038d39835`|feat: sign a bounded ETF minute sample for independent batch3b prefix checks|
|`26cdd3737370c3ad24f11debafc818c9137264c5`|fix: preserve published batch3b input directories as immutable sources|
|`42811272d4ae8fbbb7d28dcad4fa772c62f88e12`|feat: export derived batch3b prefix decisions with server-side trade evidence|
|`3d00a0d00d47ebff560cd6b63038f6286d8d155e`|feat: enable authorized batch3b RQData acquisition on wangly|
|`b07f047ef4a722615c49798e5af28ec858ee502c`|feat: bound batch3b probes and one-day ETF input independently of bulk storage|
|`610cb64905326a2b58ece06112ce4a86440174eb`|fix: bound native object pages in batch3b capacity admission|
|`d7ba75a4a67a28f98234ae9e9f30bf0fef888829`|feat: measure complete batch3b ETF source windows before full computation|
|`e4ad0af0c5ff1d9d5971e7cc39e186ed0f01e9a7`|feat: assemble causal batch3b ETF pressure and lead panels|
|`b9aecd66187bf9e41ccd0f486696630048e81e44`|feat: measure signed stock-minute acquisition for batch3b LEAD|
|`f0584ba15966de2d8148435002221cd3ee61b9d4`|perf: size full announcement requests from signed batch3b sample memory|
|`ccbb1690a837ec0f7154157de252b90be7760f90`|feat: compute visible date-precision batch3b announcement clocks|
|`71582dbfb7e1f0af682870809d76fbfab8019323`|test: add independent scalar oracles for all nine batch3b forms|
|`4b4bb2b7a2d13ca39828b02eae866139377a37f3`|fix: preserve financial main-report versions and explicit ingestion time units|
|`ad141801325759bb716257aa4bec28a09f7844c3`|fix: retain batch3b ETF query attempts across source failures|
|`d316b86d8aea6cfc9366d24972395810866c4a43`|feat: execute and verify the nine frozen batch3b factors|
|`cdcf67960ed9870175201be2c659dcd9da37a0e6`|docs: record completed batch3b downloads and the model resource hold|
|`575b48408eb482b91e45787f173e5eca47a1d568`|fix: retain batch3b query attempts during independent checks|
|`c9e34dd0c0e1b8ab1158e60ae67e1b1bf7729ace`|fix: include batch3b source publication in the full runtime gate|
|`25d1e6a0a9f2dbbb0b4d831ff45e472188b30804`|fix: initialize batch3b query journals before cache release|
|`eac2c7a30577ffffab3b089665fd53f2de9f7e9d`|test: make batch3b future perturbations change event and basket inputs|

## 释放后执行记录

模型线直接通知15核已释放，原始释放收据为`reports/2026-11/2026-11-04-model-szse344-learning-rates-v4-evidence/final-release-state.json`；本会话另存消息来源和空scope复核。账户容量r04于服务器19:20:38.571–19:20:52.630通过，峰值外推仍为493376687383字节/500000000000字节；完整源发布与回读71.052787秒计入后续6小时门。

首轮c9e34dd0速度门在首次查询账创建前发生FileNotFoundError，SQL提交0；guard墙钟95.147238秒、CPU71.935102秒、内存峰值5425160192字节、swap0、退出1。没有产生新日原语或最终值。完整失败guard SHA为`1e8af68acdfccda717b39bf6e9cb24bd7765e983d38f1d221e43da81b21460c1`。修正版本已通过本机回归并发布；r02运行中，失败时间计入本轮累计成本，不能把它当已通过的端到端测量。

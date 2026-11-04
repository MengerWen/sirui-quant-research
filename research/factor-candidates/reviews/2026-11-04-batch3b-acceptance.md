# 第3b批：计算准入与验收状态

F1、F2下载与全源签收、F3指定边界核对已完成，四族九列已登记并预注册。r05速度门通过，全期计算已按同一发布SHA启动，新增全期签收因子值仍为0列。四族保持reviewed，不进入模型。

## 输入、授权和执行身份

用户11:31转告总控可用确认，15:36:15.317授权wangly直接使用米筐。全部1712次业务调用实际在wangly；wenjie米筐调用0次，其沪市scope未修改、停止或接管。下载调用为instruments 1、index_weights 390、ETF get_price 35、get_announcement 1286；公告全期1281份分片、3728521行、153943911字节。完整下载源1715个载荷文件、209565345字节，已发布、哈希并回读签收，清单SHA `56f819a216843acda8f70cce3be8e84e0376fef4fc08211765b1418178f137cf`。详细调用时间、额度和网络字节见[checks](2026-11-04-round14-batch3b-checks.md)及同名JSON。

F3使用唯一1条510300/2026-07-03全天逐笔查询，80382行；09:31–09:35和14:50–14:59的15个指定边界全部通过。全天描述结果239/240，15:00不属于门禁。沪2023版2.4.2、4.1.3规定基金13:00–15:00连续竞价，未套用股票14:59分钟量必为0的断言。

登记冻结提交`2a1c79861b0450d50f78ef4b738a5b01f96e62f4`；预注册和计算PLAN首版`8d5cb70c1cc6fccba533e50d40cbee2ab744b20d`。九条definition逐字一致。当前实际执行SHA `3cb703d32aab9b38b6d862e3504b05091dbf8428`，本会话detached检出`/tmp/wangly-fc-round14-f-01a1a09c`；常规main保持`02a223e70b7e84dfc290e89964720446b3056a33`。服务器只运行已推送SHA。

模型线明确通知V4进程、scope、交易定时器已于服务器19:14:24退出，15核释放；本会话独立复核空scope后重新准入。释放通知SHA `8321e49ffb354a79d620a86623d1f53dfe4b5af08618930deaba0f88214ec15e`。实际退出收据和本会话观察时间分别记录，不把预计5–7小时作为释放凭证。

## 容量和源读取

容量前两次原生1000对象清单超时，未准入；改用公共16对象完整翻页后通过，所有失败凭证保留。释放后r04和r05重新检查，保守峰值493376687383字节，小于500000000000字节配额；完整保留固定接收基数433484498760字节、模型包络、其他在途7516192768字节和失败余量20000000000字节，未以较低摘要重置基数。r05服务器21:24:17–21:24:37通过，guard墙钟20.534秒、CPU1.575秒、峰值191279104字节、swap0、退出0。容量凭证仅准入单项，完整身份见同名JSON。

五日ETF试读日期为2026-01-14、2024-08-13、2024-10-24、2026-10-22、2026-10-29，45条单日查询；单日长尾全期下界5015.556秒。股票分钟源试读为2026-01-14、2024-08-13、2026-09-10、2026-10-22、2026-10-29，全期读取下界1616.200秒。它们只证明源读取，原始逐笔不落盘。后续复用按原语合同、预注册和文件SHA验签，不重取已签收日期。

## 速度门

|轮次|实际结果|
|---|---|
|r01|首次查询账创建前报错，SQL提交0；guard95.147秒、CPU71.935秒、峰值5425160192字节，退出1。|
|r02|139个ETF日和58个股票端点日已签收，随后可空日期比较报错，未生成最终值；已有原语保留复用。|
|r03|程序执行结束；源审计发现未知广义分类被遗漏，公告结果未签收。|
|r04|90个前缀及未来信息检查通过；8列有有限值，公告拥挤度历史z在样本全缺失，待全期核对。外推12513.986秒，未据此运行旧SHA全期。|
|r05|同一发布SHA完成90个前缀与未来信息核验，外推12931.314秒（3.592小时），无核验失败；8列小样本有有限值，拥挤度历史z待全期有效历史。全期已启动。|

r04覆盖81日热身和一季度58个正式日、296111股票日。投影包含源发布71.053秒、输入读87.613秒、ETF取数5015.556秒、股票分钟1616.200秒、计算514.240秒、独立前缀302.901秒、原始源及未来复算3852.963秒、其他并发配置一次性299.356秒、相关性108.854秒、发布回读45.250秒、收尾恢复600秒，合计3.476小时。新代码必须取得自己的门禁，不能沿用旧SHA放行。

未来复算按决策日×独立族拆12个任务。4/8/16核预算实际3/7/12个worker，墙钟196.357/102.999/95.294秒，CPU414.580/438.980/448.080秒，结果完全一致，选择16核预算；相关性4核最快，0.429秒。r04整轮guard648.179秒、CPU1495.376秒、平均2.307有效核、峰值17995177984字节、swap0、无OOM。配额与实际有效核分别报告，不把16核预算称为用满16核。

## 九列验收与公告缺失

ETF-PRESSURE-01/02/03、ETF-LEAD-01/02/03、EVENT-AGE-01、EVENT-CONGESTION-01/02均已登记、预注册；全期缺失率、十例前缀、未来信息、跨批相关性和每日market同值尚未验收，不能将小样本结果写成全期完成。完整源已核7040个ETF日均240标签，缺组0。

公告原始info_type/category逐值审计。数值category保持原值，不自行命名；可见主文但分类未知的记录保留候选身份，可能改变最新年龄或窗口公司数时结果缺失。报告期未知不从后续版本回填。小样本拥挤度原值58日中52日缺失，历史z 58日全缺失；这些是r04的实际结果，不代表全期缺失率。全期仍全缺失的列不签收、不写占位列，其余列照常；族须全部变体签收才改computed。

本机新增标题身份11项、执行器5项测试通过，均先核pytest互斥再用`scripts/run_windows_pytest.py`。合成测试和程序能力不替代真实全期验收。

## 产物与收尾

输出根`/home/wangly/hdd-store/outputs/sirui/factor-candidates/batch3b/fc-batch3b-20261104-r01/`，保留唯一输入、按日原语、各轮真实运行证据和待审核小样本；无全期COMPLETE。下载源与审计证据2026-11-11复查，不自动删除。当前唯一临时检出留给运行中消费者，退出后按无引用、干净状态、已推送身份清理。

本机已验证清理396文件、4981624逻辑字节；后续测试样本仍待收尾，日志保留。早期wangly两次临时检出共3868文件、87188733逻辑字节和wenjie临时检出1550文件、20456744逻辑字节已移除。未测量分配块变化，不将逻辑字节称为实际释放空间。

目录校验72维度、64族：computed22、in_model8、reviewed30、idea2、parked1、rejected1。四族仍reviewed。后续完成全期与逐列签收、目录与生命周期收尾，最后推送报告。

## 已推送提交

下列提交均核对为远端main祖先；服务器阶段使用的实际SHA和原始北京时间单列保留，同名JSON含完整guard、容量与内容SHA。服务器目前约快78秒，原始时间照录，保护窗使用90秒保守上界，不平移历史行情或公告字段。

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
|`4efed4970b0e364278f72279360f21a6b45a7ffd`|docs: accept the full batch3b source and record the resumed runtime gate|
|`f4fc73f070e755f84d07c773c29969d7ca9120de`|fix: preserve nullable event dates and durable batch3b input audits|
|`ae0365ed120c737d037bc56a92ad408566d9c004`|fix: preserve unknown announcement classification in event clocks|
|`c4b1f1bf62fb1bc132ff0c495b31f5d6c883e41b`|perf: compare bounded parallel batch3b future checks|
|`9c39437c7ea908e438475f3964ff1c376b805407`|fix: recognize visible issuer report title forms in batch3b|
|`248622a098d1247973ecbc909397320e5994e5d4`|识别发行人报告年度写法并排除证券化受托报告|
|`3cb703d32aab9b38b6d862e3504b05091dbf8428`|将小样本全缺失历史列留待全期验收|

## 全期启动凭证

r05投影12931.314秒，包含完整读取、取数、核验、发布与600秒收尾余量；计入前期计算尝试仍低于6小时。新一轮4/8/16核预算未来复算墙钟185.402/103.040/103.960秒，CPU397.760/434.670/511.630秒，选择8核预算（7个worker加父进程），相关性选择4核。三种配置核验结果一致。

完整运行启动控制器时间（北京时间）为2026-11-04T21:37:03.100247+08:00，代码`3cb703d32aab9b38b6d862e3504b05091dbf8428`，账户wangly；guard为16核、100GiB硬限、96GiB高水位、swap0。原始服务器时钟领先78秒左右，启动前已重测，保护窗上界90秒。

内存准入以r05整轮物理峰值19362115584字节为基准，先按13到16个同时进程保守放大，再为额外3221467股票日按每进程每行1024字节计数组和面板私有副本，加8GiB分配器及IO余量，投影85200746023字节，低于96GiB；账户启动前memory.current13993795584字节、上限137438953472字节。该投影是准入模型，完整峰值待实测，不能写成已验证全期稳定。全期raw已在速度门载入，额外内存按新增面板行计，不重复复制原始字符串载荷。

本机本轮另清理92个合成测试文件、844636逻辑字节，全部目标已确认缺失，日志和收据保留；合计已验证清理488文件、5826260逻辑字节，未测分配块变化。

## 压力源空窗与其余六列

九列全期尝试r05在2026-06-30/510050的[09:30,09:35)源窗返回0行后停止，SQL实际1条、0流式字节，未扩大范围重查，也未把空窗改成0。三列ETF-PRESSURE不签收，族保持reviewed。该次guard服务器21:38:21–22:50:29，墙钟4327.860秒、CPU228.366秒、峰值6172860416字节、swap0、退出1；源码`3cb703d32aab9b38b6d862e3504b05091dbf8428`。首因与查询账SHA见同名JSON。已完成原语保持签收，未生成全期值。

其余六列不依赖该Doris压力源，已用`--families lead events`在相同发布SHA上独立启动r06速度门；本机隔离路径逐值一致，执行器6项测试通过。当前仍无全期签收列，先完成该六列门禁再按授权计算与验收。米筐请求与完整源签收SHA均未变化。

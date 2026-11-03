# 第 12 轮整合说明：会话一 A–E

A–D 完成；E 已签收 25 列，5 列按输入条件停止。1c 批结束。正式范围为用户本轮确认的 2024-01-02 至 2026-10-30、683 日、3,517,578 股票日。各部分已完成的改动分别提交并推送；本说明提交后停止，等审核。

本会话只处理 A–E，未修改会话二 F 的脚本、草稿或报告。第 11 轮审核开头的用户决定、审核人更正，以及本轮原 PLAN 均只提交，未改内容；README 和其他已冻结预注册、旧 RUN_ID 结果保留。

## A、B：提交与 1c 收尾

A 首个 commit 为 `dbd17402e1b2bf1fbdf2a5ba9e4dc4e2ecfb8c15`，包含本轮 PLAN 和第 11 轮审核意见，已先行推送。

RULESET 备注按用户确认原文加入：实施/撤销风险警示前的全天停牌日 76 例可能是新 is_st、旧限制价；有成交变化日 280 例一致；2026-07-06 以后主板风险警示限制也是 10%，不能据限制价核对。增加 round 11、verdict pass；RULESET-03 不重算，r01 保留，冻结预注册不修订。

交易规则摘要第 6 节只新增一条股票上市规则的停复牌说明。7 份第 11 轮官方原件沿用本机副本、逐份 SHA 一致，没有重新下载；条款包括沪 9.3.5、9.3.10、9.5.6、9.8.11，深各版 9.1.5 及相应撤销条款。沪 2023 年 8 月修订版原文未取得，2024-01-02 至 2024-04-29 的该项原文缺口保留，不再查找。

详见[核对报告](2026-11-03-round12-checks.md)及[JSON](2026-11-03-round12-checks.json)。1c 批在本轮 B 完成后结束。

## C：精确边界

|判定项|通过 / 总数|
|---|---:|
|09:31、09:32、09:33、09:34、09:35|各20/20，共100/100|
|14:56、14:57|各4/4，共8/8|
|14:58|20/20|
|14:59 线成交量为0，并核前缀|20/20|
|PREV-CLOSE 主定义末价|8/8|
|其中退到14:57线|3/3|

判定项目全部通过，无容差，按 C 第 4 步第一种结果处理：PREV-CLOSE 三列和 CLOSE-CONCENTRATION-06 保留原主定义，不挪第 4 批。T 日分钟列通过本轮边界准入。全天 240 边界只作诊断，为 4,780/4,800；20 个不通过全部在 15:00，收盘集合竞价逐笔事件不早于 15:00，不满足“早于标签”的严格条件，不改判定边界。

20 个固定股票日，走单日研究网关、账户 SQL 上限 2。签收轮 20 条查询；首轮完成同样 20 条后遇 NumPy 布尔值 JSON 序列化缺陷，修复后复核同一范围，累计 40 条，无日期或股票范围扩展。未持久保存全天逐笔，新米筐下载为 0。

## D：参数、规则和预注册

|项|冻结写法|
|---|---|
|P01，FUTLEAD 全6列|同交易日相邻 close 的 ln(close_t/close_t−1)；09:31 为基准，09:32–10:00 为29个收益、28对相邻收益；两侧30价点完整且正，不跨日，用逐日主力|
|P02，FUTLEAD-03/06|固定VAR(1)，20交易日内至少15个有效日，同日28对汇总；两条带截距OLS，增量R²为完整模型减仅自身滞后模型，再作期指→现货减现货→期指|
|P03，CLOSE-06|CLOSE-01比例×sign(PREV-CLOSE-01偏移)；偏移0取0，任一输入缺失则缺失|
|P04，CLOSE-04/05|基准止于T−2，前20交易日至少15个有效日；全天停牌剔除，不记0；04取全天分钟成交额均值，05取同一主比例中位数|

相关定义按原审核标“第 11 轮审核，用户 2026-11-03 确认”，并记录 round 11 pass。变体原文、输入和形式在状态更新前后逐项对照一致。

中金所仅使用交易所官网原文，原件 SHA 和适用期见[交易规则摘要第11节](../../../docs/trading-rules.md#11-中金所股指期货本研究用到的部分)。

|官方文件|本批条款与适用|链接|
|---|---|---|
|交易规则2026第六次修订版|第八十条，2026-04-10施行|[原文](http://www.cffex.com.cn/u/cms/www/202604/10191720ojys.pdf)|
|交易规则2024第五次修订版|第九十二条，2024-02-06施行；覆盖至2026-04-09|[原文](http://www.cffex.com.cn/u/cms/www/202402/061751219up7.pdf)|
|交易规则2018第四次修订版|第九十二条，2019-01-02施行；覆盖正式期至2024-02-05|[原文](http://www.cffex.com.cn/u/cms/www/202003/27155912c7m4.pdf)|
|交易细则2020第八次修订版|第18、38、39、41、42、70条；2020-03-09施行|[原文](http://www.cffex.com.cn/u/cms/www/202003/27161137hpr0.pdf)|
|中证1000股指期货合约交易细则|第11、23条；2022-07-22施行|[原文](http://www.cffex.com.cn/u/cms/www/202207/182020307zry.pdf)|
|中证500股指期货合约交易细则|第11、24条；2019-01-02施行|[原文](http://www.cffex.com.cn/u/cms/www/202003/271700129rcj.pdf)|

IC/IM 第十一条规定集合竞价9:25–9:30，其中9:25–9:29为指令申报时间，9:29–9:30为指令撮合时间；连续竞价9:30–11:30、13:00–15:00。原文未规定供应商分钟标签归属，不能据此断言09:31线包含哪些成交；未发现与P01共同价点冲突，不触发FUTLEAD停止条件。2025年官网未列单独修订版，按前后生效版本覆盖。

预注册 [factor_preregister_candidates_batch2_v1.yaml](../../../PLAN/factor_preregister_candidates_batch2_v1.yaml) 收录30列（market16、stock14、类别0），C无推迟列。公共读取器回读通过，市场专属名和共享列名共76个、全局唯一；source_family绑定运行前Git LF字节SHA。原PLAN的3,928,502含2023年81个热身日，已按用户确认在新预注册和[计算PLAN](../../../PLAN/2026-11-03-factor-candidates-batch2-compute.md)写正式3,517,578行，原PLAN不改。

## E：验收

[验收报告](2026-11-03-batch2-acceptance.md)及[JSON](2026-11-03-batch2-acceptance.json)保存逐列、逐年、逐市场缺失、全部300对Pearson有效n、250项独立复算和250项未来信息检查。25列全部通过，各10项；真实分钟后缀扰动209个分片，独立上一交易日分钟摘要7个股票日。market按日广播一致。

TPLUSONE-GAINMASS 01–05 未运行、未签收，保持 reviewed：深沪及旧深市签收分钟schema没有最后成交原事件时刻，无法逐股票日证明原60秒新鲜度。分钟结束标签不替代该条件，不放宽定义，不填全缺失占位。C的样本边界通过不替代此项全期输入条件。

|族|各列总体缺失率（按变体序号）|
|---|---|
|BREADTH-ONESIDED|01=0.000000%；02=5.856515%；03=0.000000%|
|BREADTH-SECTOR|01=0.000000%；02=5.856515%|
|STYLE-ROTATION|01=0.000000%；02=5.856515%；03=0.000000%；04=0.000000%；05=0.000000%|
|FUTLEAD-DOMINANCE|01=2.196193%；02=8.052709%；03=2.196193%；04=2.196193%；05=8.052709%；06=2.196193%|
|CLOSE-CONCENTRATION|01=0.397205%；02=0.461198%；03=6.479316%；04=2.808950%；05=2.808950%；06=0.397205%|
|PREV-CLOSE|01=0.397205%；02=0.461198%；03=6.479316%|
|TPLUSONE-GAINMASS|01–05未计算，无缺失率分母|

market总体分母683日；股票层总体分母3,517,578股票日。逐年、逐市场的分子和分母见验收报告。market历史标准化缺前40日，期指原量/VAR缺前15日、历史标准化缺前55日；股票层按历史长度、停牌、覆盖、行业成员数和零标准差等定义保留缺失。

|\|r\|>0.95|有效n|r|
|---|---:|---:|
|VAR-BREADTH-ONESIDED-001-01 / VAR-BREADTH-ONESIDED-001-02|643|0.9582897079|
|VAR-CLOSE-CONCENTRATION-001-01 / VAR-CLOSE-CONCENTRATION-001-02|3,501,355|0.9760444475|
|VAR-PREV-CLOSE-001-01 / VAR-PREV-CLOSE-001-02|3,501,355|0.9984465972|

只列示，不删列。BREADTH-ONESIDED-03与MARKET-GAP-01/02/04分别为0.0391145168、−0.0383837958、0.0698867062，n均683。FUTLEAD相关系数列及其历史标准化与VAR列的8对结果见验收表。模型算法因子相关留给评测线。

首轮E在首月/全期对照时因市场分片少2行退出，未签收正式结果。深市区间池中136个股票日缺当天原始参考行，原市场注释为空；复用1a/1c按股票代码范围分市场的合同修复，池键、总行数和科学定义不变。新attempt复用683日的全部月级原料，不再读取整期分钟载荷，不覆盖首轮输出。旧首月子集与最终结果逐键对照后已退役，失败guard及原SHA保留。

## 服务器执行和成本

所有运行在 wangly；模型独占测量结束、账户可用后才启动，账户合计不超过16核。E为16核guard、15worker、原生/Arrow线程各1，memory.max=100GiB、swap=0。没有访问wenjie，没有启动模型或其他批次。

|轮次|业务代码|原始北京时间起止（含解释器启动）|guard墙钟秒 / CPU秒|峰值字节|
|---|---|---|---:|---:|
|C首轮，退出1|d2dc741e61d787406b0ad385734f643a0a612d59|2026-11-03T17:38:01.777321+08:00 至 2026-11-03T17:38:16.918857+08:00|16.068 / 3.100|476,274,688|
|C签收，退出0|d40153039fc86c7d4471b79cc2fca16ef7c9762a|2026-11-03T18:27:09.450865+08:00 至 2026-11-03T18:27:15.107142+08:00|6.764 / 3.141|485,314,560|
|E首轮，退出1|6ca29aef673ef2b3a5a27ac3266f832e81c34cf8|2026-11-03T18:46:13.883689+08:00 至 2026-11-03T18:53:07.577600+08:00|414.344 / 612.283|10,663,407,616|
|E签收，退出0|26466dfe48d58871c6cf5664ed8064d5ff26354c|2026-11-03T19:15:41.702383+08:00 至 2026-11-03T19:18:41.962830+08:00|180.484 / 301.446|14,921,465,856|

E两轮累计guard墙钟594.828秒、CPU913.729秒，正式683日吞吐按累计scope为1.1482日/秒；scope外代码分发、排队、准备和清理不计入该吞吐。首轮/签收轮平均有效核分别1.477716、1.670209，占16核预算约9.24%、10.44%；IO和独立标量验收包含在端到端时间里，不宣称持续占满16核。并行历史/逐日计算用15worker，签收轮该部分CPU合计93.375秒；683日分钟提取worker CPU合计429.973秒。

首阶段实测63.798秒，原全期外推751.278秒，满足预计30分钟内直接计算的条件；实测外推未替代下游验收。E签收轮180.484秒使用已签收原料，不能当作无缓存全期耗时。两轮scope累计、失败原因和恢复成本均保留。服务器拉取main同期新增的约27MB压缩报告较慢；该分发间隔不算计算。仅对本次Git调用使用[GitHub官方支持的SSH 443入口](https://docs.github.com/en/authentication/troubleshooting-ssh/using-ssh-over-the-https-port)，未改全局Git或SSH配置。

时钟点测：C最近点测服务器快78.133秒、往返半幅±0.433秒；E最近点测快77.891秒、往返半幅±0.211秒。表中保留原始时戳；校正估计分别减上述偏差，准确度不超出点测范围，历史行情时刻不改。签收C脚本内部校正估计18:25:52.091至18:25:56.326；E脚本内部校正估计为2026-11-03T19:14:24.604925+08:00至2026-11-03T19:17:22.240965+08:00。

C输出 `/home/wangly/hdd-store/outputs/sirui/factor-candidates/round12/fc-round12-checks-20261103-r01/`，净保留163,623字节，其中签收结果150,923字节。E输出 `/home/wangly/hdd-store/outputs/sirui/factor-candidates/batch2/fc-batch2-20261103-r01/`，含最终封存后211,564,807字节；正式9个Parquet为203,249,102字节。4份guard在公共guard根，共26,619字节，未误算为零。

最终原始验收SHA `00625fc8e8d55a7321dbaeb9335e9ced2ff9bd90ec369d8b38c549274fd4c65b`；正式manifest SHA `93b466db4d76687fcaca60d68d9c81e660e6f12118bbd29672bb675f2f1c535d`；COMPLETE SHA `4781c8ae17bf75f837eaff471ba68c1a2b131731f9283f77c78acfcbd6bbff58`。全部原生完整回读，14,628条实际输入分片身份保存在原始验收中。

## 生命周期和最终状态

76个重复首月及月级原料对象已条件删除，150,576,625逻辑字节，逐项确认缺失。原路径/SHA、替代结果和失去原字节重放能力写入 retirement-plan.json；旧runner的COMPLETE读取路径在删除后实际通过，未重算。保留分钟原件仍为原签收源。

S3本任务净新增 **211,755,049字节**，共44个正文及凭证对象（已含4份guard）；另12个0字节目录标记保留。封存清单自身22,215字节已计入。所删150,576,625字节也是本任务生成，不能再从最终净新增里扣一次。封存后本任务不再追加S3对象。

封存路径为E根的 `storage-seal.json`，SHA `0d63a2fd66b9c689945950e3b83701c21a63580004350c98b341071baf5e79d9`；原生账户摘要、逐对象SHA/大小、删除凭证和运行引用检查可回读。其原生账户size是有时间差的摘要，不解释为精确可用空间；预检保守峰值491,296,312,599 / 500,000,000,000字节及其他任务预留继续保留。

唯一临时检出和热目录已删除，worktree注册已移除。删除前确认工作区含ignored项均清洁、无独有提交，检查cmdline/maps/cwd/exe/fd；用户管理器、PAM、SSH不可转储角色按公共helper核验。检出12,108文件、818,021,755逻辑字节，热目录4文件、9,324字节；合计释放846,315,520字节的tmpfs分配，不称为ext4释放。个人系统盘quota前后变化包含其他活动，不将差额归功于本任务。

本地6个测试目录28文件23,070字节，以及5个自有pyc和1个schema测试文件145,954字节已普通删除，合计34文件169,024逻辑字节；无归档新增，未测量物理分配变化。源代码由已发布Git保留，测试日志、6份中金所原件、紧凑运行凭证及报告生成输入在本任务目录保留供审核，2026-11-04复查，预算64MiB/3000文件；收尾盘点85文件、13,557,829字节。其他会话的文件、进程、未提交成果和常规运行仓库未清理。

服务器业务分别执行已推送的目标SHA；wangly临时检出最后清理代码为60d9f3a0。常规main保持原有`baaec1b0561e22ccc4cbab91352c1583a2163d05`，仅fetch对象和refs，未合入；wenjie未访问。推送、临时检出同步、业务运行、最终清理分别核实，不将推送等同运行。

|族目录状态|数量|
|---|---:|
|idea|2|
|specified|0|
|reviewed|30|
|computed|22|
|in_model|8|
|rejected|1|
|parked|1|

共64族。E通过的6族改computed并填本批相关对照的measured_max_abs_corr；TPLUSONE保持reviewed。总览重新生成，公共预注册读取及目录校验通过（72维度、64族）。本机测试用指定Windows runner，启动前检查其他pytest；22项独立测试在各自适用运行中通过，正式Linux执行与恢复另有上述真实结果。

剩余事项：TPLUSONE五列缺最后成交原事件时刻；沪2023年8月版股票上市规则原文缺口保留。没有触发中金所规则冲突；无未签收的其余25列。F由另一会话负责，本说明不判断其完成状态。模型算法因子相关及后续入模不在本轮范围。

## 提交与推送

以下22个本会话commit均已确认包含在远端main；整合说明自身的commit可由 `git log -- research/factor-candidates/reviews/2026-11-03-round12-integration.md` 核对，最终回复另报其SHA。

|SHA|目的|
|---|---|
|dbd17402e1b2bf1fbdf2a5ba9e4dc4e2ecfb8c15|docs: record round 12 plan and round 11 review decisions|
|006e3525b737ecbebd0b62b99d75da5bc28f70d1|docs: close batch 1c risk-warning review|
|bb1d1c41ae4f4ef76236fcb90e2b4d4b430bae18|feat: verify exact signed minute prefixes for round 12|
|d2dc741e61d787406b0ad385734f643a0a612d59|docs: freeze batch 2 parameters and CFFEX trading rules|
|d40153039fc86c7d4471b79cc2fca16ef7c9762a|fix: serialize exact minute price verdicts as JSON booleans|
|ef8bb03832568f22886fc52938639a8bd1e34216|feat: compute and independently verify frozen batch 2 candidates|
|78d1c64a3e3583f06291c74d6c2eea7e529dc05c|test: verify batch 2 partition recovery and corruption refusal|
|af97b81cd3458913c0f81e9f3e8a87bb55143394|fix: reuse completed batch 2 after pilot retirement|
|6f156dac67b29eef121a37046369b0dca990192b|feat: record batch 2 pilot overlap for artifact retirement|
|0c68d0a9ab696218dcbe64b237e9ed73a0ae3951|refactor: reuse the signed batch 1c comparison contract|
|90470c3a5446c401755afbc1cd2c09c3cefdebfa|docs: accept exact minute boundaries and batch 2 closing-price definitions|
|fa5d325fa9ebf5f69ded5b5b26ec045f22349797|docs: enable approved batch 2 closing-price and futures variants|
|89f345884964f8535a76b4844ccef59b454ee9e0|docs: freeze batch 2 preregistration and formal computation scope|
|0b677cc17f12ce1ea2846394eac4914841a4aa1d|fix: isolate batch 2 admission receipts and record source limitations|
|7591bc9758606430895a6cad9ad96b8a873e51e3|fix: reuse the sealed capacity inventory for batch 2 admission|
|7630be1f02e9ee13f5c424bd4e523062087a79a6|fix: admit early minute summaries from their own five-bar prefix|
|f5131b74f249ee7542977a7dd79ca52f614742bd|fix: verify local capacity control bytes before batch admission|
|6ca29aef673ef2b3a5a27ac3266f832e81c34cf8|fix: read signed source schemas without an empty Arrow value filter|
|2632e795819b8a1b793c114d0951c7baff858959|feat: retire accepted batch 2 pilot and primitive payloads|
|26466dfe48d58871c6cf5664ed8064d5ff26354c|fix: retain interval-pool rows in every market partition|
|60d9f3a0e9fecacb52b06fb1913e2a4bfc761572|fix: verify every pilot subset before batch 2 retirement|
|c648894b9f9c3f55d2b81e50a35850c6fd307fd4|docs: accept 25 batch 2 columns and record five source-dependent stops|

验收报告和本说明提交、推送后停止，等待审核。
